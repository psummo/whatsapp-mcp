"""Collegamento a WhatsApp con neonize (binding Python di whatsmeow).

Il client gira in un thread separato: riceve i messaggi, li salva nello
Store e offre send() al server MCP. L'API di neonize cambia tra le
versioni, quindi i campi opzionali sono letti in modo difensivo.
"""

from __future__ import annotations

import logging
import threading
import time

from .config import Config
from .store import Store

log = logging.getLogger("wamcp.whatsapp")

USER_SERVER = "s.whatsapp.net"
LID_SERVER = "lid"
GROUP_SERVER = "g.us"


def _get(obj, *names, default=None):
    """Primo attributo presente tra i nomi indicati (i proto cambiano maiuscole)."""
    for name in names:
        try:
            value = getattr(obj, name)
        except (AttributeError, ValueError):
            continue
        if value is not None:
            return value
    return default


def _has(msg, name: str) -> bool:
    try:
        return msg.HasField(name)
    except (ValueError, AttributeError):
        return False


def extract_text(m, depth: int = 0) -> str:
    """Testo di un messaggio waE2E.Message; segnaposto per i contenuti non testuali."""
    if m is None or depth > 3:
        return ""
    for wrapper in ("ephemeralMessage", "viewOnceMessage", "viewOnceMessageV2", "documentWithCaptionMessage"):
        if _has(m, wrapper):
            return extract_text(getattr(m, wrapper).message, depth + 1)
    if _get(m, "conversation"):
        return m.conversation
    if _has(m, "extendedTextMessage"):
        return m.extendedTextMessage.text
    if _has(m, "imageMessage"):
        return ("[immagine] " + m.imageMessage.caption).strip()
    if _has(m, "videoMessage"):
        return ("[video] " + m.videoMessage.caption).strip()
    if _has(m, "audioMessage"):
        return "[messaggio vocale]"
    if _has(m, "documentMessage"):
        return ("[documento] " + m.documentMessage.fileName).strip()
    if _has(m, "stickerMessage"):
        return "[sticker]"
    if _has(m, "locationMessage") or _has(m, "liveLocationMessage"):
        return "[posizione]"
    if _has(m, "contactMessage"):
        return "[contatto]"
    if _has(m, "pollCreationMessage") or _has(m, "pollCreationMessageV3"):
        return "[sondaggio]"
    return ""


def jid_str(jid) -> str:
    """JID neonize -> 'utente@server' senza suffisso di dispositivo."""
    user, server = _get(jid, "User", default=""), _get(jid, "Server", default="")
    return f"{user}@{server}" if user and server else ""


def _norm_ts(ts) -> int:
    try:
        ts = int(ts)
    except (TypeError, ValueError):
        return int(time.time())
    return ts // 1000 if ts > 10**12 else ts


class WhatsApp:
    def __init__(self, cfg: Config, store: Store):
        self.cfg = cfg
        self.store = store
        self._client = None
        self._connected = threading.Event()
        self._logged_out = False
        self._names: dict[str, str] = {}

    # ---------------------------------------------------------------- avvio

    def start(self) -> None:
        threading.Thread(target=self._run, name="whatsapp", daemon=True).start()

    def _run(self) -> None:
        from neonize import events as ev
        from neonize.client import NewClient

        self.cfg.data_dir.mkdir(parents=True, exist_ok=True)
        client = NewClient("whatsapp-mcp", database=str(self.cfg.session_db))
        self._client = client

        client.event(ev.ConnectedEv)(self._on_connected)
        client.event(ev.MessageEv)(self._on_message)
        for name, handler in (
            ("PairStatusEv", self._on_pair_status),
            ("LoggedOutEv", self._on_logged_out),
            ("DisconnectedEv", self._on_disconnected),
            ("HistorySyncEv", self._on_history_sync),
        ):
            event_type = getattr(ev, name, None)
            if event_type is not None:
                client.event(event_type)(handler)

        threading.Thread(target=self._pair_if_needed, name="pairing", daemon=True).start()
        while True:
            try:
                client.connect()  # bloccante
            except Exception:
                log.exception("Connessione a WhatsApp interrotta")
            if self._logged_out:
                return
            time.sleep(15)

    def _pair_if_needed(self) -> None:
        # Se la sessione è già abbinata, ConnectedEv arriva in pochi secondi.
        if self._connected.wait(12):
            return
        if not self.cfg.phone_number:
            log.warning("Non abbinato: inquadra il QR stampato nel log da WhatsApp > Dispositivi collegati.")
            return
        try:
            code = self._client.PairPhone(self.cfg.phone_number, show_push_notification=True)
        except Exception:
            log.exception("Impossibile ottenere il codice di abbinamento")
            return
        bar = "=" * 56
        log.warning(
            "\n%s\n  CODICE DI ABBINAMENTO: %s\n"
            "  WhatsApp > Dispositivi collegati > Collega un dispositivo\n"
            "  > Collega con numero di telefono, poi inserisci il codice\n%s",
            bar, code, bar,
        )

    # --------------------------------------------------------------- eventi

    def _on_connected(self, _client, _event) -> None:
        self._connected.set()
        self._logged_out = False
        log.info("Connesso a WhatsApp")

    def _on_disconnected(self, _client, _event) -> None:
        self._connected.clear()
        log.warning("Disconnesso da WhatsApp")

    def _on_pair_status(self, _client, _event) -> None:
        log.info("Abbinamento completato")

    def _on_logged_out(self, _client, _event) -> None:
        self._connected.clear()
        self._logged_out = True
        log.error(
            "Dispositivo scollegato dal telefono. Elimina %s e riavvia per abbinarlo di nuovo.",
            self.cfg.session_db,
        )

    def _on_message(self, _client, event) -> None:
        try:
            self._store_event(event)
        except Exception:
            log.exception("Messaggio non salvato")

    def _store_event(self, event) -> None:
        info = event.Info
        src = info.MessageSource
        chat = src.Chat
        if _get(chat, "Server") == "broadcast":
            return  # stati
        text = extract_text(event.Message)
        if not text:
            return
        is_group = bool(_get(src, "IsGroup", default=False))
        from_me = bool(_get(src, "IsFromMe", default=False))

        chat_jid = jid_str(chat)
        sender_jid = jid_str(src.Sender)
        # Con i LID (id anonimi) prova a ricavare il numero di telefono,
        # così la lista dei destinatari consentiti può usare i numeri.
        sender_alt = jid_str(_get(src, "SenderAlt")) if _get(src, "SenderAlt") is not None else ""
        if sender_jid.endswith("@" + LID_SERVER) and sender_alt.endswith("@" + USER_SERVER):
            sender_jid = sender_alt
        if not is_group and chat_jid.endswith("@" + LID_SERVER):
            alt = _get(src, "RecipientAlt" if from_me else "SenderAlt")
            alt_jid = jid_str(alt) if alt is not None else ""
            if alt_jid.endswith("@" + USER_SERVER):
                chat_jid = alt_jid

        push = "" if from_me else str(_get(info, "Pushname", "PushName", default="") or "")
        sender_name = "io" if from_me else self._contact_name(sender_jid, src.Sender, push)
        chat_name = self._group_name(chat_jid, chat) if is_group else self._contact_name(chat_jid, chat, push if not from_me else "")

        self.store.save_message(
            chat_jid=chat_jid,
            msg_id=str(info.ID),
            text=text,
            ts=_norm_ts(_get(info, "Timestamp", default=time.time())),
            from_me=from_me,
            sender=sender_jid,
            sender_name=sender_name,
            chat_name=chat_name,
            is_group=is_group,
        )

    def _on_history_sync(self, _client, event) -> None:
        """Messaggi recenti che WhatsApp rimanda al primo collegamento."""
        data = _get(event, "Data", "data")
        if data is None:
            return
        cutoff = int(time.time()) - self.cfg.retention_days * 86400
        saved = 0
        for conv in _get(data, "conversations", "Conversations", default=[]) or []:
            conv_id = str(_get(conv, "ID", "id", default="") or "")
            if not conv_id or conv_id.endswith("@broadcast"):
                continue
            is_group = conv_id.endswith("@" + GROUP_SERVER)
            name = str(_get(conv, "name", "Name", default="") or "")
            if name:
                self.store.upsert_chat(conv_id, name, is_group, 0)
            for hm in _get(conv, "messages", "Messages", default=[]) or []:
                wmi = _get(hm, "message", "Message")
                if wmi is None:
                    continue
                ts = _norm_ts(_get(wmi, "messageTimestamp", default=0))
                text = extract_text(_get(wmi, "message"))
                key = _get(wmi, "key")
                if ts < cutoff or not text or key is None:
                    continue
                from_me = bool(_get(key, "fromMe", default=False))
                sender = str(_get(key, "participant", default="") or "") or conv_id
                self.store.save_message(
                    chat_jid=conv_id,
                    msg_id=str(_get(key, "ID", "id", default="")),
                    text=text,
                    ts=ts,
                    from_me=from_me,
                    sender=sender,
                    sender_name="io" if from_me else str(_get(wmi, "pushName", default="") or sender.split("@")[0]),
                    chat_name=name,
                    is_group=is_group,
                )
                saved += 1
        if saved:
            log.info("Storico: salvati %d messaggi", saved)

    # ---------------------------------------------------------------- nomi

    def _contact_name(self, jid: str, jid_obj, fallback: str = "") -> str:
        if jid in self._names:
            return self._names[jid]
        name = ""
        try:
            info = self._client.contact.get_contact(jid_obj)
            for attr in ("FullName", "FirstName", "PushName", "BusinessName"):
                if _get(info, attr):
                    name = str(getattr(info, attr))
                    break
        except Exception:
            pass
        name = name or fallback
        if name:
            self._names[jid] = name
        return name or jid.split("@")[0]

    def _group_name(self, jid: str, jid_obj) -> str:
        if jid in self._names:
            return self._names[jid]
        name = ""
        try:
            info = self._client.get_group_info(jid_obj)
            name = str(_get(_get(info, "GroupName"), "Name", default="") or "")
        except Exception:
            pass
        if name:
            self._names[jid] = name
        return name

    # ---------------------------------------------------------------- invio

    def status(self) -> dict:
        return {"connected": self._connected.is_set(), "logged_out": self._logged_out}

    def send(self, to_jid: str, text: str) -> str:
        if not self._connected.is_set() or self._client is None:
            raise RuntimeError("non connesso a WhatsApp")
        from neonize.utils import build_jid

        user, server = to_jid.split("@", 1)
        resp = self._client.send_message(build_jid(user, server), text)
        msg_id = str(_get(resp, "ID", default="") or f"local-{time.time_ns()}")
        self.store.save_message(
            chat_jid=to_jid,
            msg_id=msg_id,
            text=text,
            ts=int(time.time()),
            from_me=True,
            sender="",
            sender_name="io",
            is_group=server == GROUP_SERVER,
        )
        return msg_id

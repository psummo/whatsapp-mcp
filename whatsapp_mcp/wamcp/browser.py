"""Motore alternativo: WhatsApp Web in Chromium headless, guidato da Playwright.

Usa il client web ufficiale invece di una libreria di protocollo.
- Lettura dal vivo, solo quando uno strumento viene chiamato: legge le
  collezioni interne di WhatsApp Web (le stesse usate da whatsapp-web.js)
  senza aprire chat, quindi nulla viene segnato come letto. Lo storico più
  vecchio viene caricato a richiesta. Il server non salva messaggi.
- Invio a numeri: apre l'URL pubblico web.whatsapp.com/send?phone=… e preme Invio.
- Invio ai gruppi: apre la chat dall'interno della pagina (o, se non riesce,
  cercandola per nome nella lista chat) e scrive nella casella di testo.
- Abbinamento: codice a 8 cifre (se c'è il numero) oppure QR nel log e
  in /data/qr.png.

I moduli interni di WhatsApp Web non sono pubblici e cambiano: questo
motore è più fragile e pesante (~400-700 MB di RAM) di quello neonize.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from urllib.parse import quote

from .config import Config, normalize_recipient, only_digits

log = logging.getLogger("wamcp.browser")

WA_URL = "https://web.whatsapp.com/"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
CHROMIUM_ARGS = [
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--disable-gpu",
    "--disable-extensions",
    "--no-first-run",
    "--js-flags=--max-old-space-size=256",
]
POLL_SECONDS = 4

# Vero quando WhatsApp Web ha effettuato l'accesso (non solo caricato la pagina).
READY_JS = r"""
() => {
  try {
    const C = window.require('WAWebCollections');
    if (!C || !C.Msg || !C.Chat) return false;
    return !document.querySelector('div[data-ref]') &&
      (!!document.querySelector('#pane-side') || !!(C.Conn && C.Conn.wid));
  } catch (e) { return false; }
}
"""

# Funzioni comuni agli script che leggono dal vivo (nessuna chat viene aperta,
# quindi niente viene segnato come letto).
_HELPERS_JS = r"""
  const C = window.require('WAWebCollections');
  const ser = (w) => !w ? '' : (w._serialized || (w.user && w.server ? w.user + '@' + w.server : String(w)));
  const chatIdOf = (chat) => {
    let id = ser(chat.id);
    if (id.endsWith('@lid') && chat.contact) {
      const pn = ser(chat.contact.phoneNumber);
      if (pn.endsWith('@c.us')) id = pn;
    }
    return id;
  };
  const findChat = (jid) => {
    const [user, server] = jid.split('@');
    const want = server === 's.whatsapp.net' ? user + '@c.us' : jid;
    const direct = C.Chat.get(want);
    if (direct) return direct;
    for (const ch of C.Chat.getModelsArray()) if (chatIdOf(ch) === want) return ch;
    return null;
  };
  const toObj = (m, chat) => {
    const s = m.senderObj || {};
    const chatId = chatIdOf(chat);
    return {
      id: m.id.id, chat: chatId, isGroup: chatId.endsWith('@g.us'), fromMe: !!m.id.fromMe,
      chatName: chat.name || chat.formattedTitle || '',
      sender: ser(s.phoneNumber) || ser(m.author || m.from),
      senderName: s.name || s.pushname || m.notifyName || '',
      t: m.t || 0, type: m.type || '', body: m.type === 'chat' ? (m.body || '') : (m.caption || ''),
      fileName: m.filename || ''
    };
  };
"""

# Apre una chat (gruppo o persona con chat esistente) dentro l'app, senza ricaricare
# la pagina, e dice quale chat risulta attiva davvero.
OPEN_CHAT_JS = "async (jid) => { try {" + _HELPERS_JS + r"""
  const chat = findChat(jid);
  if (!chat) return { ok: false };
  const cmd = window.require('WAWebCmd');
  const Cmd = cmd.Cmd || cmd;
  if (Cmd.openChatBottom) await Cmd.openChatBottom({ chat });
  else if (Cmd.openChatAt) await Cmd.openChatAt({ chat });
  else return { ok: false };
  let active = '';
  try { const a = C.Chat.getActive ? C.Chat.getActive() : null; active = a ? chatIdOf(a) : ''; } catch (e) {}
  return { ok: true, active, want: chatIdOf(chat) };
} catch (e) { return { ok: false }; } }
"""

# Aspetta che il messaggio appena scritto risulti inviato (spunta), fino a `ms` millisecondi.
SENT_JS = "async ([jid, text, ms]) => { try {" + _HELPERS_JS + r"""
  const chat = findChat(jid);
  if (!chat) return { found: false, ack: -1 };
  const norm = (x) => (x || '').replace(/\s+/g, '');
  const want = norm(text);
  const end = Date.now() + ms;
  let found = false, ack = -1;
  while (Date.now() < end) {
    const mine = chat.msgs.getModelsArray().filter(m => m && m.id && m.id.fromMe && m.type === 'chat');
    const m = mine.reverse().find(x => norm(x.body) === want);
    if (m) {
      found = true;
      ack = typeof m.ack === 'number' ? m.ack : -1;
      if (ack >= 1 || ack === -1) return { found, ack };
    }
    await new Promise(r => setTimeout(r, 300));
  }
  return { found, ack };
} catch (e) { return { found: false, ack: -1 }; } }
"""

# Messaggi di una chat: carica lo storico finché arriva a `days` giorni fa
# e (se minCount > 0) finché ha almeno minCount messaggi.
CHAT_MSGS_JS = "async ([jid, days, minCount]) => {" + _HELPERS_JS + r"""
  const chat = findChat(jid);
  if (!chat) return null;
  let L = null;
  try { L = window.require('WAWebChatLoadMessages'); } catch (e) {}
  const cutoff = Date.now() / 1000 - days * 86400;
  const oldest = () => { const h = chat.msgs.head && chat.msgs.head(); return h ? (h.t || 0) : 0; };
  let rounds = 0;
  while (L && L.loadEarlierMsgs && rounds < 300) {
    const o = oldest();
    if (o && o < cutoff) break;
    if (minCount > 0 && chat.msgs.length >= minCount) break;
    if ((chat.msgs.msgLoadState || {}).noEarlierMsgs) break;
    const before = chat.msgs.length;
    try { await L.loadEarlierMsgs({ chat, msgCollection: chat.msgs }); } catch (e) { break; }
    rounds++;
    if (chat.msgs.length <= before) break;
  }
  const out = [];
  for (const m of chat.msgs.getModelsArray()) {
    if (!m || !m.id || m.isNotification) continue;
    if (minCount === 0 && (m.t || 0) < cutoff) continue;
    out.push(toObj(m, chat));
  }
  return { msgs: out, oldest: oldest(), complete: !!(chat.msgs.msgLoadState || {}).noEarlierMsgs };
}
"""

# Chat con messaggi non letti (archiviate escluse) e i loro ultimi messaggi ricevuti.
UNREAD_JS = "async ([perChat]) => {" + _HELPERS_JS + r"""
  const out = [];
  for (const chat of C.Chat.getModelsArray()) {
    const n = chat.unreadCount;
    if (!n || chat.archive) continue;
    const want = n > 0 ? Math.min(n, perChat) : 1;   // -1 = segnata come da leggere
    const recv = chat.msgs.getModelsArray().filter(m => m && m.id && !m.id.fromMe && !m.isNotification);
    out.push({ unread: n, msgs: recv.slice(-want).map(m => toObj(m, chat)) });
  }
  return out;
}
"""

# Elenco delle chat (dalla più recente), senza aprirle.
CHATS_JS = "async () => {" + _HELPERS_JS + r"""
  return C.Chat.getModelsArray().map(ch => ({
    id: chatIdOf(ch), name: ch.name || ch.formattedTitle || '',
    t: ch.t || 0, unread: ch.unreadCount || 0, archive: !!ch.archive,
    // Persona salvata nella rubrica del telefono (non basta aver ricevuto un messaggio).
    known: !!(ch.contact && (ch.contact.isMyContact || ch.contact.isAddressBookContact)),
    g: (() => {
      const gm = ch.groupMetadata;
      if (!gm) return null;
      let n = 0;
      try { n = gm.participants ? (gm.participants.length || 0) : 0; } catch (e) {}
      return { n, parent: !!(gm.isParentGroup || gm.isParent), sub: !!(gm.parentGroup || gm.isSubgroup),
               announce: !!(gm.announce || gm.isAnnounce) };
    })()
  }));
}
"""

_TYPE_LABEL = {
    "image": "[immagine]",
    "video": "[video]",
    "ptt": "[messaggio vocale]",
    "audio": "[audio]",
    "document": "[documento]",
    "sticker": "[sticker]",
    "location": "[posizione]",
    "vcard": "[contatto]",
    "multi_vcard": "[contatti]",
    "poll_creation": "[sondaggio]",
}


def browser_text(d: dict) -> str:
    """Testo di un messaggio letto da WhatsApp Web ('' = da ignorare)."""
    t = d.get("type", "")
    if t == "chat":
        return d.get("body", "") or ""
    label = _TYPE_LABEL.get(t)
    if not label:
        return ""  # notifiche, messaggi eliminati, reazioni, ...
    extra = d.get("body") or (d.get("fileName") if t == "document" else "")
    return f"{label} {extra}".strip()


def describe_chats(cfg: Config, raw: list[dict], max_groups: int = 40) -> str:
    """Testo per il log: gruppi con id (da copiare in allowed_recipients) e contatti automatici."""
    chats = sorted((c for c in raw if c.get("id") and not str(c["id"]).startswith("status@")
                    and not str(c["id"]).endswith("@newsletter") and not c.get("archive")),
                   key=lambda c: c.get("t") or 0, reverse=True)
    all_groups = [c for c in chats if str(c["id"]).endswith("@g.us")]
    # Le "comunita'" hanno un gruppo contenitore (annunci) con lo stesso nome dei suoi sottogruppi.
    parents = [c for c in all_groups if (c.get("g") or {}).get("parent")]
    groups = [c for c in all_groups if c not in parents][:max_groups]
    dup = {}
    for c in groups:
        dup[c.get("name") or ""] = dup.get(c.get("name") or "", 0) + 1
    people = [c for c in chats if not str(c["id"]).endswith("@g.us") and c.get("known")]
    lines = ["Chat disponibili"]
    n = cfg.auto_allow_recent
    if n > 0:
        lines.append(f"Contatti consentiti in automatico (ultime {n} chat con persone in rubrica):")
        lines += [f"  - {c.get('name') or '?'}" for c in people[:n]] or [
            "  (nessuno: WhatsApp Web non indica quali chat sono in rubrica)"]
    else:
        lines.append("Consenso automatico dei contatti recenti: spento.")
    lines.append(f"Gruppi, dal più recente (max {max_groups}); per scrivere in uno copia l'id in allowed_recipients:")
    for c in groups:
        g = c.get("g") or {}
        info = []
        if g.get("n"):
            info.append(f"{g['n']} partecipanti")
        if g.get("sub"):
            info.append("sottogruppo di comunità")
        if g.get("announce"):
            info.append("solo admin scrivono")
        if c.get("t"):
            info.append("ultimo msg " + time.strftime("%d/%m %H:%M", time.localtime(c["t"])))
        if dup.get(c.get("name") or "", 0) > 1:
            info.append("NOME RIPETUTO: distingui da partecipanti e data")
        tail = f"  [{'; '.join(info)}]" if info else ""
        lines.append(f"  - {c.get('name') or '?'}  →  {c['id']}{tail}")
    if not groups:
        lines.append("  (nessun gruppo)")
    if parents:
        lines.append(f"Nascosti {len(parents)} gruppi contenitore di comunità (non servono per scrivere).")
    return "\n".join(lines)


class BrowserWhatsApp:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._loop: asyncio.AbstractEventLoop | None = None
        self._page = None
        self._ready = False
        self._overview_done = False
        self._send_lock: asyncio.Lock | None = None

    # ---------------------------------------------------------------- avvio

    def start(self) -> None:
        threading.Thread(target=self._thread, name="whatsapp-browser", daemon=True).start()

    def _thread(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        while True:
            try:
                self._loop.run_until_complete(self._main())
            except Exception:
                log.exception("Browser terminato, riavvio tra 30 secondi")
            self._ready = False
            time.sleep(30)

    async def _main(self) -> None:
        from playwright.async_api import async_playwright

        self._send_lock = asyncio.Lock()
        profile = self.cfg.data_dir / "browser"
        profile.mkdir(parents=True, exist_ok=True)
        async with async_playwright() as p:
            ctx = await p.chromium.launch_persistent_context(
                str(profile),
                headless=True,
                user_agent=USER_AGENT,
                locale="en-US",
                viewport={"width": 1280, "height": 900},
                args=CHROMIUM_ARGS,
            )
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            self._page = page
            await page.goto(WA_URL, wait_until="domcontentloaded")
            log.info("WhatsApp Web aperto, in attesa di collegamento...")
            await self._watch(page)

    async def _watch(self, page) -> None:
        """Gestisce l'abbinamento e controlla che la pagina resti viva."""
        last_qr = ""
        code_shown = False
        attempts = 0
        opened = time.time()
        while True:
            try:
                ready = bool(await page.evaluate(READY_JS))
            except Exception:  # noqa: BLE001  (pagina in navigazione)
                ready = False
            if ready != self._ready:
                self._ready = ready
                log.info("Connesso a WhatsApp Web" if ready else "WhatsApp Web non pronto")
                if ready and not self._overview_done:
                    self._overview_done = True
                    asyncio.create_task(self._log_overview(page))
            if not ready and not code_shown:
                if self.cfg.phone_number and attempts < 2 and await page.query_selector("div[data-ref]"):
                    attempts += 1
                    code_shown = await self._try_pair_with_code(page)
                if not code_shown:
                    last_qr = await self._show_qr(page, last_qr)
                if not last_qr and not code_shown and time.time() - opened > 30:
                    await self._debug_shot(page)
            await asyncio.sleep(POLL_SECONDS)

    async def _log_overview(self, page) -> None:
        """Scrive nel log i gruppi (nome e id) e i contatti consentiti in automatico."""
        try:
            await page.wait_for_timeout(8000)  # lascia caricare la lista chat
            raw = await page.evaluate(CHATS_JS)
            log.info(describe_chats(self.cfg, raw))
        except Exception as e:  # noqa: BLE001
            log.warning("Elenco chat non riuscito: %s", e)

    async def _debug_shot(self, page) -> None:
        now = time.time()
        if now - getattr(self, "_last_shot", 0) < 20:
            return
        self._last_shot = now
        try:
            path = self.cfg.data_dir / "debug.png"
            await page.screenshot(path=str(path))
            log.warning("Nessun QR e non collegato: guarda lo screenshot %s", path)
        except Exception:  # noqa: BLE001
            pass

    async def _show_qr(self, page, last: str) -> str:
        el = await page.query_selector("div[data-ref]")
        if not el:
            return last
        ref = await el.get_attribute("data-ref") or ""
        if ref and ref != last:
            await el.screenshot(path=str(self.cfg.data_dir / "qr.png"))
            log.warning("Inquadra il QR da WhatsApp > Dispositivi collegati (salvato anche in %s/qr.png)",
                        self.cfg.data_dir)
            try:
                import io

                import qrcode

                qr = qrcode.QRCode(border=1)
                qr.add_data(ref)
                buf = io.StringIO()
                qr.print_ascii(out=buf, invert=True)
                log.warning("\n%s", buf.getvalue())
            except ImportError:
                pass
        return ref

    async def _try_pair_with_code(self, page) -> bool:
        """Abbinamento con codice: segue l'interfaccia di WhatsApp Web (in inglese)."""
        try:
            link = page.get_by_text("Log in with phone number", exact=False)
            if not await link.count():
                return False
            await link.first.click()
            box = page.locator("input[type='text'], input[aria-label*='phone' i]").first
            await box.wait_for(timeout=15000)
            await box.fill("+" + self.cfg.phone_number)
            await page.get_by_role("button", name="Next").click()
            code_el = page.locator("[data-link-code]").first
            await code_el.wait_for(timeout=20000)
            raw = await code_el.get_attribute("data-link-code") or await code_el.inner_text()
            code = "".join(ch for ch in raw if ch.isalnum()).upper()
            if len(code) == 8:
                code = code[:4] + "-" + code[4:]
            try:
                await page.screenshot(path=str(self.cfg.data_dir / "code.png"))
            except Exception:  # noqa: BLE001
                pass
            bar = "=" * 56
            log.warning(
                "\n%s\n  CODICE DI ABBINAMENTO: %s\n"
                "  WhatsApp > Dispositivi collegati > Collega un dispositivo\n"
                "  > Collega con numero di telefono, poi inserisci il codice\n%s",
                bar, code, bar,
            )
            return True
        except Exception as e:  # noqa: BLE001
            log.warning("Abbinamento con codice non riuscito (%s): uso il QR", e)
            await page.goto(WA_URL, wait_until="domcontentloaded")
            return False

    # -------------------------------------------------------------- lettura

    @staticmethod
    def to_row(d: dict) -> dict | None:
        """Messaggio letto dalla pagina -> dizionario per il server (None = da ignorare)."""
        text = browser_text(d)
        if not text or str(d.get("chat", "")).startswith("status@"):
            return None
        from_me = bool(d.get("fromMe"))
        return {
            "chat_jid": normalize_recipient(d["chat"]),
            "chat_name": d.get("chatName", ""),
            "is_group": bool(d.get("isGroup")),
            "ts": int(d.get("t") or 0),
            "from_me": from_me,
            "sender": normalize_recipient(d.get("sender", "")),
            "sender_name": "io" if from_me else (d.get("senderName") or d.get("sender", "").split("@")[0]),
            "text": text,
        }

    def _run_js(self, js: str, arg=None, timeout: float = 90):
        if not self._ready or self._loop is None:
            raise RuntimeError("non connesso a WhatsApp Web")

        async def go():
            assert self._send_lock is not None
            async with self._send_lock:  # non leggere mentre una pagina di invio si sta caricando
                return await self._page.evaluate(js, arg)

        return asyncio.run_coroutine_threadsafe(go(), self._loop).result(timeout=timeout)

    def chats(self) -> list[dict]:
        """Tutte le chat, dalla più recente: jid, name, is_group, last_ts, unread."""
        out = []
        for c in self._run_js(CHATS_JS) or []:
            cid = str(c.get("id", ""))
            if not cid or cid.startswith("status@") or cid.endswith("@newsletter"):
                continue
            jid = normalize_recipient(cid)
            out.append({"jid": jid, "name": c.get("name") or "", "is_group": jid.endswith("@g.us"),
                        "last_ts": int(c.get("t") or 0), "unread": int(c.get("unread") or 0),
                        "archived": bool(c.get("archive")), "known": bool(c.get("known"))})
        out.sort(key=lambda c: c["last_ts"], reverse=True)
        return out

    def unread(self, per_chat: int = 10) -> list[dict]:
        """Chat con messaggi non letti: [{'unread': n, 'msgs': [messaggi]}]."""
        out = []
        for c in self._run_js(UNREAD_JS, [per_chat]) or []:
            rows = [r for r in (self.to_row(d) for d in c.get("msgs", [])) if r]
            if rows:
                out.append({"unread": c.get("unread", 0), "msgs": rows})
        return out

    def chat_messages(self, jid: str, days: int, min_count: int = 0) -> dict | None:
        """Messaggi di una chat: ultimi `days` giorni, oppure almeno `min_count` messaggi."""
        res = self._run_js(CHAT_MSGS_JS, [jid, days, min_count], timeout=180)
        if res is None:
            return None
        rows = [r for r in (self.to_row(d) for d in res.get("msgs", [])) if r]
        return {"msgs": rows, "oldest": int(res.get("oldest") or 0), "complete": bool(res.get("complete"))}

    # ---------------------------------------------------------------- invio

    def status(self) -> dict:
        return {"connected": self._ready, "logged_out": False}

    def send(self, to_jid: str, text: str) -> str:
        if self._loop is None or not self._ready:
            raise RuntimeError("non connesso a WhatsApp Web")
        if not (to_jid.endswith("@g.us") or to_jid.endswith("@s.whatsapp.net")):
            raise RuntimeError("destinatario non supportato dal motore browser")
        name = next((c["name"] for c in self.chats() if c["jid"] == to_jid), "")
        coro = self._send_chat(to_jid, name, text)
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout=90)

    async def _send_chat(self, jid: str, name: str, text: str) -> str:
        """Apre la chat dentro l'app (senza ricaricare WhatsApp Web), scrive e attende la spunta."""
        assert self._send_lock is not None
        async with self._send_lock:
            page = self._page
            if not page.url.startswith(WA_URL) or "/send" in page.url:
                await page.goto(WA_URL, wait_until="domcontentloaded")
                await page.wait_for_selector("#pane-side", state="attached", timeout=45000)
            res = await page.evaluate(OPEN_CHAT_JS, jid)
            if not (res or {}).get("ok"):
                if jid.endswith("@s.whatsapp.net"):  # nessuna chat ancora: ripiego sul link
                    return await self._send_by_link(only_digits(jid), text)
                if not await self._open_by_name(page, name):
                    raise RuntimeError("gruppo non trovato in WhatsApp Web")
                res = {}
            box = page.locator("footer div[contenteditable='true']").first
            await box.wait_for(timeout=20000)
            await self._check_open_chat(page, name, res)
            await box.click()
            await page.keyboard.insert_text(text)
            await box.press("Enter")
            try:
                await page.wait_for_function(
                    "() => { const b = document.querySelector(\"footer div[contenteditable='true']\");"
                    " return !!b && !b.innerText.trim(); }", timeout=8000)
            except Exception:  # noqa: BLE001
                raise RuntimeError("il messaggio sembra non essere partito") from None
            st = await page.evaluate(SENT_JS, [jid, text, 20000]) or {}
            if st.get("found") and st.get("ack", -1) < 1 and st.get("ack", -1) != -1:
                log.warning("Messaggio scritto ma non ancora confermato da WhatsApp")
            return f"browser-{time.time_ns()}"

    async def _send_by_link(self, phone: str, text: str) -> str:
        """Ripiego per chi non ha ancora una chat: apre il link di invio (ricarica la pagina)."""
        page = self._page
        await page.goto(f"{WA_URL}send?phone={phone}&text={quote(text)}", wait_until="domcontentloaded")
        box = page.locator("footer div[contenteditable='true']").first
        await box.wait_for(timeout=45000)
        await page.wait_for_timeout(1000)
        await box.press("Enter")
        await page.wait_for_timeout(3000)
        if (await box.inner_text()).strip():
            raise RuntimeError("il messaggio sembra non essere partito")
        return f"browser-{time.time_ns()}"

    async def _open_by_name(self, page, name: str) -> bool:
        """Ripiego: cerca il gruppo per nome e apre solo un risultato esatto e unico."""
        if not name:
            return False
        try:
            search = page.locator("#side div[contenteditable='true']").first
            await search.click()
            await page.keyboard.insert_text(name)
            await page.wait_for_timeout(1500)
            hits = page.locator("#pane-side [role='listitem'] span[title]")
            titles = [t for t in await hits.evaluate_all("els => els.map(e => e.title)")]
            if titles.count(name) != 1:
                return False
            await page.locator(f"#pane-side span[title={json.dumps(name)}]").first.click()
            return True
        except Exception:  # noqa: BLE001
            return False

    async def _check_open_chat(self, page, name: str, res: dict | None = None) -> None:
        """Prima di scrivere controlla che la chat aperta sia proprio quella voluta."""
        res = res or {}
        active, want = res.get("active") or "", res.get("want") or ""
        if active and want:  # controllo affidabile: id della chat attiva
            if active != want:
                raise RuntimeError(f"chat aperta diversa da quella voluta ({active})")
            return
        if not name:
            return
        titles = await page.evaluate(
            "() => Array.from(document.querySelectorAll('#main header span[title]'))"
            ".map(e => e.getAttribute('title'))"
        )
        if titles and name not in titles:
            raise RuntimeError(f"chat aperta diversa da quella voluta ({titles[0]!r})")


def describe_chats(cfg: Config, raw: list[dict], max_groups: int = 40) -> str:
    """Testo per il log: gruppi con id (da copiare in allowed_recipients) e contatti automatici."""
    chats = sorted((c for c in raw if c.get("id") and not str(c["id"]).startswith("status@")
                    and not str(c["id"]).endswith("@newsletter") and not c.get("archive")),
                   key=lambda c: c.get("t") or 0, reverse=True)
    groups = [c for c in chats if str(c["id"]).endswith("@g.us")][:max_groups]
    people = [c for c in chats if not str(c["id"]).endswith("@g.us") and c.get("known")]
    lines = ["Chat disponibili"]
    n = cfg.auto_allow_recent
    if n > 0:
        lines.append(f"Contatti consentiti in automatico (ultime {n} chat con persone in rubrica):")
        lines += [f"  - {c.get('name') or '?'}" for c in people[:n]] or [
            "  (nessuno: WhatsApp Web non indica quali chat sono in rubrica)"]
    else:
        lines.append("Consenso automatico dei contatti recenti: spento.")
    lines.append(f"Gruppi, dal più recente (max {max_groups}); per scrivere in uno copia l'id in allowed_recipients:")
    lines += [f"  - {c.get('name') or '?'}  →  {c['id']}" for c in groups] or ["  (nessun gruppo)"]
    return "\n".join(lines)


class BrowserWhatsApp:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._loop: asyncio.AbstractEventLoop | None = None
        self._page = None
        self._ready = False
        self._overview_done = False
        self._send_lock: asyncio.Lock | None = None

    # ---------------------------------------------------------------- avvio

    def start(self) -> None:
        threading.Thread(target=self._thread, name="whatsapp-browser", daemon=True).start()

    def _thread(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        while True:
            try:
                self._loop.run_until_complete(self._main())
            except Exception:
                log.exception("Browser terminato, riavvio tra 30 secondi")
            self._ready = False
            time.sleep(30)

    async def _main(self) -> None:
        from playwright.async_api import async_playwright

        self._send_lock = asyncio.Lock()
        profile = self.cfg.data_dir / "browser"
        profile.mkdir(parents=True, exist_ok=True)
        async with async_playwright() as p:
            ctx = await p.chromium.launch_persistent_context(
                str(profile),
                headless=True,
                user_agent=USER_AGENT,
                locale="en-US",
                viewport={"width": 1280, "height": 900},
                args=CHROMIUM_ARGS,
            )
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            self._page = page
            await page.goto(WA_URL, wait_until="domcontentloaded")
            log.info("WhatsApp Web aperto, in attesa di collegamento...")
            await self._watch(page)

    async def _watch(self, page) -> None:
        """Gestisce l'abbinamento e controlla che la pagina resti viva."""
        last_qr = ""
        code_shown = False
        attempts = 0
        opened = time.time()
        while True:
            try:
                ready = bool(await page.evaluate(READY_JS))
            except Exception:  # noqa: BLE001  (pagina in navigazione)
                ready = False
            if ready != self._ready:
                self._ready = ready
                log.info("Connesso a WhatsApp Web" if ready else "WhatsApp Web non pronto")
                if ready and not self._overview_done:
                    self._overview_done = True
                    asyncio.create_task(self._log_overview(page))
            if not ready and not code_shown:
                if self.cfg.phone_number and attempts < 2 and await page.query_selector("div[data-ref]"):
                    attempts += 1
                    code_shown = await self._try_pair_with_code(page)
                if not code_shown:
                    last_qr = await self._show_qr(page, last_qr)
                if not last_qr and not code_shown and time.time() - opened > 30:
                    await self._debug_shot(page)
            await asyncio.sleep(POLL_SECONDS)

    async def _log_overview(self, page) -> None:
        """Scrive nel log i gruppi (nome e id) e i contatti consentiti in automatico."""
        try:
            await page.wait_for_timeout(8000)  # lascia caricare la lista chat
            raw = await page.evaluate(CHATS_JS)
            log.info(describe_chats(self.cfg, raw))
        except Exception as e:  # noqa: BLE001
            log.warning("Elenco chat non riuscito: %s", e)

    async def _debug_shot(self, page) -> None:
        now = time.time()
        if now - getattr(self, "_last_shot", 0) < 20:
            return
        self._last_shot = now
        try:
            path = self.cfg.data_dir / "debug.png"
            await page.screenshot(path=str(path))
            log.warning("Nessun QR e non collegato: guarda lo screenshot %s", path)
        except Exception:  # noqa: BLE001
            pass

    async def _show_qr(self, page, last: str) -> str:
        el = await page.query_selector("div[data-ref]")
        if not el:
            return last
        ref = await el.get_attribute("data-ref") or ""
        if ref and ref != last:
            await el.screenshot(path=str(self.cfg.data_dir / "qr.png"))
            log.warning("Inquadra il QR da WhatsApp > Dispositivi collegati (salvato anche in %s/qr.png)",
                        self.cfg.data_dir)
            try:
                import io

                import qrcode

                qr = qrcode.QRCode(border=1)
                qr.add_data(ref)
                buf = io.StringIO()
                qr.print_ascii(out=buf, invert=True)
                log.warning("\n%s", buf.getvalue())
            except ImportError:
                pass
        return ref

    async def _try_pair_with_code(self, page) -> bool:
        """Abbinamento con codice: segue l'interfaccia di WhatsApp Web (in inglese)."""
        try:
            link = page.get_by_text("Log in with phone number", exact=False)
            if not await link.count():
                return False
            await link.first.click()
            box = page.locator("input[type='text'], input[aria-label*='phone' i]").first
            await box.wait_for(timeout=15000)
            await box.fill("+" + self.cfg.phone_number)
            await page.get_by_role("button", name="Next").click()
            code_el = page.locator("[data-link-code]").first
            await code_el.wait_for(timeout=20000)
            raw = await code_el.get_attribute("data-link-code") or await code_el.inner_text()
            code = "".join(ch for ch in raw if ch.isalnum()).upper()
            if len(code) == 8:
                code = code[:4] + "-" + code[4:]
            try:
                await page.screenshot(path=str(self.cfg.data_dir / "code.png"))
            except Exception:  # noqa: BLE001
                pass
            bar = "=" * 56
            log.warning(
                "\n%s\n  CODICE DI ABBINAMENTO: %s\n"
                "  WhatsApp > Dispositivi collegati > Collega un dispositivo\n"
                "  > Collega con numero di telefono, poi inserisci il codice\n%s",
                bar, code, bar,
            )
            return True
        except Exception as e:  # noqa: BLE001
            log.warning("Abbinamento con codice non riuscito (%s): uso il QR", e)
            await page.goto(WA_URL, wait_until="domcontentloaded")
            return False

    # -------------------------------------------------------------- lettura

    @staticmethod
    def to_row(d: dict) -> dict | None:
        """Messaggio letto dalla pagina -> dizionario per il server (None = da ignorare)."""
        text = browser_text(d)
        if not text or str(d.get("chat", "")).startswith("status@"):
            return None
        from_me = bool(d.get("fromMe"))
        return {
            "chat_jid": normalize_recipient(d["chat"]),
            "chat_name": d.get("chatName", ""),
            "is_group": bool(d.get("isGroup")),
            "ts": int(d.get("t") or 0),
            "from_me": from_me,
            "sender": normalize_recipient(d.get("sender", "")),
            "sender_name": "io" if from_me else (d.get("senderName") or d.get("sender", "").split("@")[0]),
            "text": text,
        }

    def _run_js(self, js: str, arg=None, timeout: float = 90):
        if not self._ready or self._loop is None:
            raise RuntimeError("non connesso a WhatsApp Web")

        async def go():
            assert self._send_lock is not None
            async with self._send_lock:  # non leggere mentre una pagina di invio si sta caricando
                return await self._page.evaluate(js, arg)

        return asyncio.run_coroutine_threadsafe(go(), self._loop).result(timeout=timeout)

    def chats(self) -> list[dict]:
        """Tutte le chat, dalla più recente: jid, name, is_group, last_ts, unread."""
        out = []
        for c in self._run_js(CHATS_JS) or []:
            cid = str(c.get("id", ""))
            if not cid or cid.startswith("status@") or cid.endswith("@newsletter"):
                continue
            jid = normalize_recipient(cid)
            out.append({"jid": jid, "name": c.get("name") or "", "is_group": jid.endswith("@g.us"),
                        "last_ts": int(c.get("t") or 0), "unread": int(c.get("unread") or 0),
                        "archived": bool(c.get("archive")), "known": bool(c.get("known"))})
        out.sort(key=lambda c: c["last_ts"], reverse=True)
        return out

    def unread(self, per_chat: int = 10) -> list[dict]:
        """Chat con messaggi non letti: [{'unread': n, 'msgs': [messaggi]}]."""
        out = []
        for c in self._run_js(UNREAD_JS, [per_chat]) or []:
            rows = [r for r in (self.to_row(d) for d in c.get("msgs", [])) if r]
            if rows:
                out.append({"unread": c.get("unread", 0), "msgs": rows})
        return out

    def chat_messages(self, jid: str, days: int, min_count: int = 0) -> dict | None:
        """Messaggi di una chat: ultimi `days` giorni, oppure almeno `min_count` messaggi."""
        res = self._run_js(CHAT_MSGS_JS, [jid, days, min_count], timeout=180)
        if res is None:
            return None
        rows = [r for r in (self.to_row(d) for d in res.get("msgs", [])) if r]
        return {"msgs": rows, "oldest": int(res.get("oldest") or 0), "complete": bool(res.get("complete"))}

    # ---------------------------------------------------------------- invio

    def status(self) -> dict:
        return {"connected": self._ready, "logged_out": False}

    def send(self, to_jid: str, text: str) -> str:
        if self._loop is None or not self._ready:
            raise RuntimeError("non connesso a WhatsApp Web")
        if not (to_jid.endswith("@g.us") or to_jid.endswith("@s.whatsapp.net")):
            raise RuntimeError("destinatario non supportato dal motore browser")
        name = next((c["name"] for c in self.chats() if c["jid"] == to_jid), "")
        coro = self._send_chat(to_jid, name, text)
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout=90)

    async def _send_chat(self, jid: str, name: str, text: str) -> str:
        """Apre la chat dentro l'app (senza ricaricare WhatsApp Web), scrive e attende la spunta."""
        assert self._send_lock is not None
        async with self._send_lock:
            page = self._page
            if not page.url.startswith(WA_URL) or "/send" in page.url:
                await page.goto(WA_URL, wait_until="domcontentloaded")
                await page.wait_for_selector("#pane-side", state="attached", timeout=45000)
            res = await page.evaluate(OPEN_CHAT_JS, jid)
            if not (res or {}).get("ok"):
                if jid.endswith("@s.whatsapp.net"):  # nessuna chat ancora: ripiego sul link
                    return await self._send_by_link(only_digits(jid), text)
                if not await self._open_by_name(page, name):
                    raise RuntimeError("gruppo non trovato in WhatsApp Web")
                res = {}
            box = page.locator("footer div[contenteditable='true']").first
            await box.wait_for(timeout=20000)
            await self._check_open_chat(page, name, res)
            await box.click()
            await page.keyboard.insert_text(text)
            await box.press("Enter")
            try:
                await page.wait_for_function(
                    "() => { const b = document.querySelector(\"footer div[contenteditable='true']\");"
                    " return !!b && !b.innerText.trim(); }", timeout=8000)
            except Exception:  # noqa: BLE001
                raise RuntimeError("il messaggio sembra non essere partito") from None
            st = await page.evaluate(SENT_JS, [jid, text, 20000]) or {}
            if st.get("found") and st.get("ack", -1) < 1 and st.get("ack", -1) != -1:
                log.warning("Messaggio scritto ma non ancora confermato da WhatsApp")
            return f"browser-{time.time_ns()}"

    async def _send_by_link(self, phone: str, text: str) -> str:
        """Ripiego per chi non ha ancora una chat: apre il link di invio (ricarica la pagina)."""
        page = self._page
        await page.goto(f"{WA_URL}send?phone={phone}&text={quote(text)}", wait_until="domcontentloaded")
        box = page.locator("footer div[contenteditable='true']").first
        await box.wait_for(timeout=45000)
        await page.wait_for_timeout(1000)
        await box.press("Enter")
        await page.wait_for_timeout(3000)
        if (await box.inner_text()).strip():
            raise RuntimeError("il messaggio sembra non essere partito")
        return f"browser-{time.time_ns()}"

    async def _open_by_name(self, page, name: str) -> bool:
        """Ripiego: cerca il gruppo per nome e apre solo un risultato esatto e unico."""
        if not name:
            return False
        try:
            search = page.locator("#side div[contenteditable='true']").first
            await search.click()
            await page.keyboard.insert_text(name)
            await page.wait_for_timeout(1500)
            hits = page.locator("#pane-side [role='listitem'] span[title]")
            titles = [t for t in await hits.evaluate_all("els => els.map(e => e.title)")]
            if titles.count(name) != 1:
                return False
            await page.locator(f"#pane-side span[title={json.dumps(name)}]").first.click()
            return True
        except Exception:  # noqa: BLE001
            return False

    async def _check_open_chat(self, page, name: str) -> None:
        """Prima di scrivere controlla che la chat aperta sia proprio quella voluta."""
        if not name:
            return
        title = await page.evaluate(
            "() => { const h = document.querySelector('#main header span[title]');"
            " return h ? h.getAttribute('title') : ''; }"
        )
        if title and title != name:
            raise RuntimeError(f"chat aperta diversa da quella voluta ({title!r})")

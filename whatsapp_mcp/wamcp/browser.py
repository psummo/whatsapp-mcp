"""Motore alternativo: WhatsApp Web in un browser headless (Chromium, Firefox o
WebKit, opzione browser_engine), guidato da Playwright.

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
import contextlib
import json
import logging
import threading
import time
from urllib.parse import quote

from . import communities
from .config import Config, normalize_recipient, only_digits
from .memstats import PAGE_COUNTS_JS, format_report, process_memory
from .transcribe import Transcriber, fmt_secs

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
    # V8: meno memoria a scapito di un po' di velocità (generazione giovane piccola).
    "--js-flags=--max-old-space-size=256 --optimize-for-size --max-semi-space-size=2",
]
# Opzioni extra che riducono memoria e lavoro di Chromium (option light_browser).
LIGHT_ARGS = [
    "--enable-low-end-device-mode",
    "--blink-settings=imagesEnabled=false",
    "--renderer-process-limit=1",
    # Pagina, frame di altri siti e service worker nello stesso renderer, niente
    # renderer "di scorta" pronto in anticipo. (--in-process-gpu provato nella 0.4.6:
    # sul Pi il processo principale cresceva piu' della GPU risparmiata.)
    "--disable-site-isolation-trials",
    "--disable-background-networking",
    "--disable-sync",
    "--disable-default-apps",
    "--disable-component-update",
    "--disable-domain-reliability",
    "--disable-breakpad",
    "--metrics-recording-only",
    "--no-default-browser-check",
    "--mute-audio",
    "--autoplay-policy=no-user-gesture-required",
    "--disable-features=Translate,MediaRouter,OptimizationHints,BackForwardCache,"
    "InterestFeedContentSuggestions,CalculateNativeWinOcclusion,"
    "IsolateOrigins,site-per-process,SpareRendererForSitePerProcess",
]
# Firefox: preferenze per stare leggero (equivalenti di CHROMIUM_ARGS / LIGHT_ARGS).
FIREFOX_PREFS = {
    # Un solo processo per le pagine e niente isolamento per sito (Fission): c'e' una scheda sola.
    "dom.ipc.processCount": 1,
    "dom.ipc.processCount.webIsolated": 1,
    "fission.autostart": False,
    "dom.ipc.processPrelaunch.enabled": False,
    "browser.tabs.remote.separatePrivilegedContentProcess": False,
    # Cache in memoria piccola, niente cronologia delle pagine precedenti.
    "browser.cache.memory.capacity": 16384,
    "browser.sessionhistory.max_total_viewers": 0,
    "browser.sessionstore.max_tabs_undo": 0,
    # Niente servizi di sfondo, telemetria e aggiornamenti.
    "datareporting.healthreport.uploadEnabled": False,
    "toolkit.telemetry.enabled": False,
    "app.update.enabled": False,
    "extensions.update.enabled": False,
    "browser.safebrowsing.malware.enabled": False,
    "browser.safebrowsing.phishing.enabled": False,
    "network.prefetch-next": False,
    "network.dns.disablePrefetch": True,
    "dom.webnotifications.enabled": False,
    # I vocali devono poter partire (il clic sul play a volte lo fa la pagina) ma senza suono.
    "media.autoplay.default": 0,
    "media.volume_scale": "0.0",
}
FIREFOX_LIGHT_PREFS = {"permissions.default.image": 2}  # niente immagini
# WhatsApp Web supporta Safari ma non "WebKit su Linux": ci si presenta come Safari su macOS.
SAFARI_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.1 Safari/605.1.15"
)
MEM_LOG_FIRST = 600  # primo rapporto sulla memoria 10 minuti dopo l'avvio
MEM_LOG_EVERY = 1800  # poi ogni 30 minuti
# Pulizia della memoria (GC + "memoria critica" a Chromium, che svuota le sue cache):
# la prima dopo il caricamento iniziale, poi periodica.
RELIEF_FIRST = 120
RELIEF_EVERY = 600
VIEWPORT = {"width": 1024, "height": 720}  # finestra più piccola = meno memoria per il disegno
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
      fileName: m.filename || '', key: (m.id && (m.id._serialized || m.id.id)) || '',
      audio: m.type === 'ptt' || m.type === 'audio' || !!m.isPtt
             || String(m.mimetype || '').startsWith('audio/'),
      secs: Number(m.duration) || 0
    };
  };
"""

# Apre una chat (gruppo o persona con chat esistente) dentro l'app, senza ricaricare
# la pagina, e dice quale chat risulta attiva davvero.
OPEN_CHAT_JS = "async (jid) => { try {" + _HELPERS_JS + r"""
  const chat = findChat(jid);
  if (!chat) return { ok: false };
  const want = chatIdOf(chat);
  const cmd = window.require('WAWebCmd');
  const Cmd = cmd.Cmd || cmd;
  // Le versioni di WhatsApp Web accettano { chat } oppure la chat diretta.
  const calls = [];
  if (Cmd.openChatBottom) calls.push(() => Cmd.openChatBottom({ chat }), () => Cmd.openChatBottom(chat));
  if (Cmd.openChatAt) calls.push(() => Cmd.openChatAt({ chat }), () => Cmd.openChatAt(chat));
  if (!calls.length) return { ok: false };
  const activeId = () => {
    try {
      let a = C.Chat.getActive ? C.Chat.getActive() : null;
      if (!a) a = C.Chat.getModelsArray().find(c => c.active);
      return a ? chatIdOf(a) : '';
    } catch (e) { return ''; }
  };
  let active = '';
  for (const call of calls) {
    try { await call(); } catch (e) { continue; }
    // l'apertura è asincrona: aspetta che la chat attiva diventi quella voluta
    for (let i = 0; i < 15; i++) {
      active = activeId();
      if (active === want) return { ok: true, active, want };
      await new Promise(r => setTimeout(r, 200));
    }
  }
  return { ok: !!active, active, want };
} catch (e) { return { ok: false }; } }
"""

# Id della chat attiva in questo momento ('' se non si riesce a leggerlo).
ACTIVE_JS = "async () => { try {" + _HELPERS_JS + r"""
  let a = C.Chat.getActive ? C.Chat.getActive() : null;
  if (!a) a = C.Chat.getModelsArray().find(c => c.active);
  return a ? chatIdOf(a) : '';
} catch (e) { return ''; } }
"""

# Scarica e decifra l'audio di un vocale (come whatsapp-web.js), senza aprire la chat
# e senza segnarlo come ascoltato. Restituisce { b64, mime } oppure { error }.
AUDIO_JS = "async ([jid, key]) => { try {" + _HELPERS_JS + r"""
  const chat = findChat(jid);
  if (!chat) return { error: 'chat non trovata' };
  let m = chat.msgs.get ? chat.msgs.get(key) : null;
  if (!m) m = chat.msgs.getModelsArray().find(x => x && x.id && (x.id._serialized === key || x.id.id === key));
  if (!m) return { error: 'messaggio non trovato' };
  const toB64 = async (ab) => {
    const bytes = new Uint8Array(ab);
    let bin = '';
    for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    return btoa(bin);
  };
  // 1) Come whatsapp-web.js oggi: la normale funzione "scarica questo media" del messaggio
  //    (quella usata quando lo tocchi), poi il file gia' decifrato dalla cache di WhatsApp Web.
  let first = '';
  try {
    await m.downloadMedia({ downloadEvenIfExpensive: true, rmrReason: 1, isUserInitiated: true });
    const stage = String((m.mediaData && m.mediaData.mediaStage) || '');
    if (stage.includes('ERROR') || stage === 'FETCHING') throw new Error('download: ' + stage);
    let blob = null;
    try {
      const C = window.require('WAWebMediaInMemoryBlobCache');
      blob = C.InMemoryMediaBlobCache.get(m.mediaObject && m.mediaObject.filehash);
    } catch (e) {}
    if (!blob && m.mediaObject && m.mediaObject.mediaBlob) blob = m.mediaObject.mediaBlob.forceToBlob();
    if (blob) return { b64: await toB64(await blob.arrayBuffer()), mime: m.mimetype || blob.type || '', via: 'cache' };
    first = 'nessun file nella cache';
  } catch (e) { first = String(e && e.message || e).slice(0, 120); }
  // 2) Ultimo ripiego: decifratura diretta (richiede downloadQpl nelle versioni recenti).
  try {
    const DM = window.require('WAWebDownloadManager');
    const dm = DM.downloadManager || DM;
    const qpl = { addAnnotations() { return this; }, addPoint() { return this; },
                  addAnnotation() { return this; }, markerPoint() { return this; } };
    const buf = await dm.downloadAndMaybeDecrypt({
      directPath: m.directPath, encFilehash: m.encFilehash, filehash: m.filehash,
      mediaKey: m.mediaKey, mediaKeyTimestamp: m.mediaKeyTimestamp, type: m.type,
      mimetype: m.mimetype, signal: (new AbortController()).signal, downloadQpl: qpl
    });
    return { b64: await toB64(buf), mime: m.mimetype || '', via: 'decrypt' };
  } catch (e) {
    return { error: first + ' / ' + String(e && e.message || e).slice(0, 120) };
  }
} catch (e) { return { error: String(e && e.message || e).slice(0, 200) }; } }
"""

# Vocale "ascoltato" come farebbe una persona: nella chat aperta trova il messaggio,
# segna il suo pulsante play (lo preme poi Playwright con un clic vero). Un aggancio a
# HTMLMediaElement.play registra il lettore audio che WhatsApp Web fa partire.
# jsClick=true: il clic lo fa la pagina (ripiego se nel frattempo WhatsApp Web ha
# ridisegnato la riga e il segno per Playwright è sparito).
PLAY_VOICE_JS = r"""async ([key, jsClick]) => {
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  if (!window.__wamcpPlayHook) {
    window.__wamcpPlayHook = true;
    const orig = HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play = function () {
      try { (window.__wamcpPlayed = window.__wamcpPlayed || []).push(this); } catch (e) {}
      return orig.apply(this, arguments);
    };
  }
  const short = key.includes('_') ? key.split('_').pop() : key;
  const find = () => {
    for (const el of document.querySelectorAll('#main [data-id]')) {
      const id = el.getAttribute('data-id') || '';
      if (id === key || id === short || id.endsWith('_' + short)) return el;
    }
    return null;
  };
  let row = find();
  if (!row) {  // messaggio non ancora a schermo: scorri la chat verso l'alto
    let sc = document.querySelector('#main [data-id]');
    while (sc && !(sc.scrollHeight > sc.clientHeight + 10
                   && /(auto|scroll)/.test(getComputedStyle(sc).overflowY))) sc = sc.parentElement;
    let same = 0, h = -1;
    for (let i = 0; sc && !row && i < 20 && same < 2; i++) {
      sc.scrollTop = 0; await sleep(700); row = find();
      same = sc.scrollHeight === h ? same + 1 : 0;  // niente di nuovo caricato: smetti
      h = sc.scrollHeight;
    }
  }
  if (!row) return { error: 'vocale non trovato nella chat' };
  row.scrollIntoView({ block: 'center' });
  const btns = [...row.querySelectorAll('button, [role="button"]')];
  const label = b => (b.getAttribute('aria-label') || '') + ' ' + (b.getAttribute('title') || '');
  const icon = (re) => { const ic = [...row.querySelectorAll('[data-icon]')].find(e => re.test(e.getAttribute('data-icon')));
                         return ic && (ic.closest('button,[role="button"]') || ic); };
  document.querySelectorAll('[data-wamcp-play]').forEach(e => e.removeAttribute('data-wamcp-play'));
  let btn = btns.find(b => /riproduci|play|ascolta/i.test(label(b))) || icon(/play/i);
  let kind = 'play';
  if (!btn) {  // vocale non ancora scaricato: c'e' il pulsante di download al posto del play
    btn = btns.find(b => /scarica|download/i.test(label(b))) || icon(/download/i);
    kind = 'download';
  }
  if (!btn) {
    // per la diagnosi: struttura della riga (solo tag, ruoli, etichette e icone; niente testo)
    const skel = (el, d) => d > 7 ? '' : '<' + el.tagName.toLowerCase()
      + ['role', 'aria-label', 'data-icon', 'data-testid'].map(a => el.getAttribute(a)
          ? ' ' + a + '="' + el.getAttribute(a).slice(0, 40) + '"' : '').join('') + '>'
      + [...el.children].map(c => skel(c, d + 1)).join('');
    return { error: 'pulsante play non trovato', skeleton: skel(row, 0).slice(0, 2500) };
  }
  window.__wamcpPlayed = [];
  if (jsClick) {
    const r = btn.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
    for (const t of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'])
      btn.dispatchEvent(new (t.startsWith('pointer') ? PointerEvent : MouseEvent)(t,
        { bubbles: true, cancelable: true, clientX: x, clientY: y, button: 0, view: window }));
    return { ok: true, kind, clicked: true };
  }
  btn.setAttribute('data-wamcp-play', '1');
  return { ok: true, kind };
}"""

# Dopo il clic su play: prende l'audio (gia' scaricato e decifrato da WhatsApp Web)
# dal lettore partito e lo ferma.
CAPTURE_AUDIO_JS = r"""async () => {
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  let a = null;
  for (let i = 0; i < 75 && !a; i++) {
    a = (window.__wamcpPlayed || []).find(x => x.currentSrc || x.src);
    if (!a) await sleep(200);
  }
  if (!a) return { error: "il vocale non e' partito" };
  const src = a.currentSrc || a.src;
  try { a.pause(); } catch (e) {}
  document.querySelectorAll('[data-wamcp-play]').forEach(e => e.removeAttribute('data-wamcp-play'));
  const r = await fetch(src);
  const bytes = new Uint8Array(await r.arrayBuffer());
  let bin = '';
  for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  return { b64: btoa(bin), mime: r.headers.get('content-type') || '' };
}"""

# Finestre modali di WhatsApp Web (novità, avvisi, ecc.) che coprono la chat.
DIALOG_SEL = "[role='dialog'][aria-modal='true']"

# Aspetta che il messaggio appena scritto risulti inviato (spunta), fino a `ms` millisecondi.
SENT_ACK_WAIT_MS = 5000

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
# Per i gruppi solo la struttura delle comunità (contenitore, sottogruppi, bacheca):
# mai l'elenco dei partecipanti, che non serve (i messaggi dicono già chi scrive).
CHATS_JS = "async () => {" + _HELPERS_JS + r"""
  return C.Chat.getModelsArray().map(ch => ({
    id: chatIdOf(ch), name: ch.name || ch.formattedTitle || '',
    t: ch.t || 0, unread: ch.unreadCount || 0, archive: !!ch.archive,
    // Persona salvata nella rubrica del telefono (non basta aver ricevuto un messaggio).
    known: !!(ch.contact && (ch.contact.isMyContact || ch.contact.isAddressBookContact)),
    g: (() => {
      const gm = ch.groupMetadata;
      if (!gm) return null;
      const pg = gm.parentGroup;
      return { parent: !!(gm.isParentGroup || gm.isParent),
               parentId: pg ? String(pg._serialized || pg) : '',
               sub: !!(pg || gm.isSubgroup),
               bacheca: !!(gm.defaultSubgroup || gm.isDefaultSubgroup),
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


def to_chat(c: dict) -> dict | None:
    """Voce grezza di CHATS_JS -> chat (None per stati e canali)."""
    cid = str(c.get("id", ""))
    if not cid or cid.startswith("status@") or cid.endswith("@newsletter"):
        return None
    jid = normalize_recipient(cid)
    g = c.get("g") or {}
    return {"jid": jid, "name": c.get("name") or "", "is_group": jid.endswith("@g.us"),
            "last_ts": int(c.get("t") or 0), "unread": int(c.get("unread") or 0),
            "archived": bool(c.get("archive")), "known": bool(c.get("known")),
            # comunità: contenitore, sottogruppo (con id del contenitore), bacheca
            "community_root": bool(g.get("parent")),
            "community": normalize_recipient(g["parentId"]) if g.get("parentId") else "",
            "bacheca": bool(g.get("bacheca")),
            "announce": bool(g.get("announce"))}


def describe_chats(cfg: Config, raw: list[dict], max_groups: int = 40) -> str:
    """Testo per il log: gruppi e comunità con id (da copiare in allowed_recipients)
    e contatti consentiti in automatico."""
    chats = sorted((c for c in (to_chat(r) for r in raw) if c and not c["archived"]),
                   key=lambda c: c["last_ts"], reverse=True)
    coms = communities.build(chats)
    people = [c for c in chats if not c["is_group"] and c["known"]]
    lines = ["Chat disponibili"]
    n = cfg.auto_allow_recent
    if n > 0:
        lines.append(f"Contatti consentiti in automatico (ultime {n} chat con persone in rubrica):")
        lines += [f"  - {c['name'] or '?'}" for c in people[:n]] or [
            "  (nessuno: WhatsApp Web non indica quali chat sono in rubrica)"]
    else:
        lines.append("Consenso automatico dei contatti recenti: spento.")
    ng = cfg.auto_allow_recent_groups
    if ng > 0:
        recent_groups = [c for c in chats if communities.writable_group(c)][:ng]
        lines.append(f"Gruppi consentiti in automatico (ultimi {ng}):")
        lines += [f"  - {c['name'] or '?'}  →  {c['jid']}" for c in recent_groups] or ["  (nessuno)"]
    else:
        lines.append("Consenso automatico dei gruppi recenti: spento (auto_allow_recent_groups = 0).")
    lines.append(f"Gruppi e comunità, dal più recente (max {max_groups}); "
                 "per scrivere sempre in uno copia l'id in allowed_recipients:")

    def when(c: dict) -> str:
        return time.strftime("%d/%m %H:%M", time.localtime(c["last_ts"])) if c["last_ts"] else "-"

    shown, seen = 0, set()
    for c in chats:
        if not c["is_group"] or c["community_root"] or shown >= max_groups:
            continue
        com = communities.of_chat(coms, c["jid"])
        if com is None:
            extra = "; solo admin scrivono" if c["announce"] else ""
            lines.append(f"  - {c['name'] or '?'}  →  {c['jid']}  [ultimo msg {when(c)}{extra}]")
            shown += 1
            continue
        if com.jid in seen:
            continue
        seen.add(com.jid)
        shown += 1
        main = com.main
        lines.append(f"  - Comunità {com.name}: " + (
            f"gruppo principale {main['name']}  →  {main['jid']}" if main else "nessun gruppo principale"))
        for s in sorted(com.subs, key=lambda s: s["last_ts"], reverse=True):
            if main is not None and s["jid"] == main["jid"]:
                continue
            kind = "bacheca, solo admin" if s["bacheca"] else ("solo admin scrivono" if s["announce"] else "sottogruppo")
            lines.append(f"      · {'Bacheca' if s['bacheca'] else s['name'] or '?'}  →  {s['jid']}  "
                         f"[{kind}; ultimo msg {when(s)}]")
    if not shown:
        lines.append("  (nessun gruppo)")
    return "\n".join(lines)


class BrowserWhatsApp:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._loop: asyncio.AbstractEventLoop | None = None
        self._page = None
        self._ready = False
        self._engine = cfg.browser_engine  # motore in uso (chromium se quello scelto manca)
        self._overview_done = False
        self._send_lock: asyncio.Lock | None = None
        # Chiusura di WhatsApp Web a riposo (browser_idle_minutes): l'account resta collegato.
        self._last_use = time.time()
        self._busy = 0  # richieste in corso
        self._busy_lock = threading.Lock()
        self._asleep = False  # Chromium chiuso per inattività
        self._waking = False  # riapertura in corso
        self._wake = threading.Event()
        self.transcriber: Transcriber | None = None
        self.transcriber_available = True  # il motore browser sa scaricare i vocali
        if cfg.voice_transcription:
            self.transcriber = Transcriber(cfg.data_dir, cfg.whisper_model, cfg.voice_language,
                                           cfg.whisper_threads, cfg.voice_max_seconds, self.fetch_audio,
                                           vocabulary=cfg.voice_vocabulary)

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
                self._asleep = False
            self._ready = False
            if self._asleep:  # chiuso per inattività: aspetta la prossima richiesta
                self._wake.wait()
                self._wake.clear()
                self._waking = True
                self._asleep = False
                log.info("Riapro WhatsApp Web per una richiesta")
                continue
            self._waking = False
            time.sleep(30)

    async def _main(self) -> None:
        from playwright.async_api import async_playwright

        self._send_lock = asyncio.Lock()
        async with async_playwright() as p:
            ctx = await self._launch(p)
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            for extra in ctx.pages[1:]:  # schede in più (es. ripristinate dal profilo)
                await extra.close()
            ctx.on("page", self._close_extra_page)
            self._page = page
            await page.goto(WA_URL, wait_until="domcontentloaded")
            log.info("WhatsApp Web aperto, in attesa di collegamento...")
            await self._watch(page)
            self._page = None
            await ctx.close()  # chiusura ordinata: il profilo (sessione) resta su disco

    async def _launch(self, p):
        """Avvia il motore scelto (browser_engine). Se nell'immagine manca, ripiega su Chromium."""
        engine = self.cfg.browser_engine
        try:
            ctx = await self._launch_engine(p, engine)
        except Exception as e:  # noqa: BLE001
            if engine == "chromium" or "Executable doesn't exist" not in str(e):
                raise
            log.error("Motore %s non installato in questo add-on: uso Chromium", engine)
            engine = "chromium"
            ctx = await self._launch_engine(p, engine)
        self._engine = engine
        log.info("Motore del browser: %s", engine)
        return ctx

    async def _launch_engine(self, p, engine: str):
        light = self.cfg.light_browser
        # Profilo separato per motore (non sono compatibili): cambiando motore va rifatto
        # l'abbinamento. Chromium tiene la cartella storica.
        profile = self.cfg.data_dir / ("browser" if engine == "chromium" else f"browser-{engine}")
        profile.mkdir(parents=True, exist_ok=True)
        common = {"headless": True, "locale": "en-US", "viewport": VIEWPORT}
        if engine == "firefox":
            prefs = FIREFOX_PREFS | (FIREFOX_LIGHT_PREFS if light else {})
            return await p.firefox.launch_persistent_context(str(profile), firefox_user_prefs=prefs, **common)
        if engine == "webkit":
            return await p.webkit.launch_persistent_context(str(profile), user_agent=SAFARI_USER_AGENT, **common)
        return await p.chromium.launch_persistent_context(
            str(profile), user_agent=USER_AGENT,
            args=CHROMIUM_ARGS + (LIGHT_ARGS if light else []), **common)

    async def _watch(self, page) -> None:
        """Gestisce l'abbinamento e controlla che la pagina resti viva."""
        last_qr = ""
        code_shown = False
        attempts = 0
        opened = time.time()
        next_mem = time.time() + MEM_LOG_FIRST
        next_relief = 0.0  # fissata quando WhatsApp Web è pronto
        reliefs = 0
        while True:
            if time.time() >= next_mem:  # rapporto periodico sulla memoria
                next_mem = time.time() + MEM_LOG_EVERY
                asyncio.create_task(self._log_memory(page))
            try:
                ready = bool(await page.evaluate(READY_JS))
            except Exception:  # noqa: BLE001  (pagina in navigazione)
                ready = False
            if ready != self._ready:
                self._ready = ready
                if ready:
                    self._waking = False
                log.info("Connesso a WhatsApp Web" if ready else "WhatsApp Web non pronto")
            if ready and not next_relief and self._engine == "chromium":  # usa CDP: solo Chromium
                next_relief = time.time() + RELIEF_FIRST
            if ready and next_relief and time.time() >= next_relief:
                next_relief = time.time() + RELIEF_EVERY
                reliefs += 1
                await self._relieve_memory(page, verbose=reliefs <= 3)
            if ready and await self._idle_close():
                return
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

    async def _relieve_memory(self, page, verbose: bool = False) -> None:
        """Fa liberare memoria a Chromium: garbage collection di V8 e segnale di memoria
        critica (svuota cache di immagini, font, codice compilato poco usato, ecc.)."""
        def renderer_mb() -> int:
            return sum(g["pss_mb"] for g in process_memory() if "renderer" in g["nome"])
        try:
            before = await asyncio.to_thread(renderer_mb) if verbose else 0
            cdp = await page.context.new_cdp_session(page)
            try:
                await cdp.send("HeapProfiler.collectGarbage")
                await cdp.send("Memory.simulatePressureNotification", {"level": "critical"})
            finally:
                await cdp.detach()
            if verbose:
                await asyncio.sleep(3)
                after = await asyncio.to_thread(renderer_mb)
                log.info("Pulizia memoria di Chromium: pagine %d MB -> %d MB", before, after)
        except Exception as e:  # noqa: BLE001
            log.debug("Pulizia memoria non riuscita: %s", e)

    async def _idle_close(self) -> bool:
        """Vero (e WhatsApp Web va chiuso) dopo browser_idle_minutes senza richieste."""
        idle = self.cfg.browser_idle_minutes * 60
        if not idle or self._busy or time.time() - self._last_use < idle:
            return False
        assert self._send_lock is not None
        async with self._send_lock:  # nessuna lettura o invio a metà
            if self._busy or time.time() - self._last_use < idle:
                return False
            self._asleep = True
            self._ready = False
        log.info("Chiudo WhatsApp Web dopo %d minuti senza richieste per liberare RAM "
                 "(l'account resta collegato, si riapre alla prossima richiesta)",
                 self.cfg.browser_idle_minutes)
        return True

    def _wait_open(self, timeout: float = 150) -> None:
        """Se WhatsApp Web è chiuso per inattività lo riapre e aspetta che sia pronto."""
        if self._ready or not (self._asleep or self._waking):
            return
        self._wake.set()
        start = time.time()
        while not self._ready and time.time() - start < timeout:
            time.sleep(0.5)
        if self._ready:
            log.info("WhatsApp Web riaperto in %.0f s", time.time() - start)
        else:
            log.warning("WhatsApp Web non pronto dopo %.0f s dalla riapertura", timeout)

    @contextlib.contextmanager
    def _in_use(self):
        """Segna una richiesta in corso (niente chiusura per inattività) e riapre se serve."""
        with self._busy_lock:
            self._busy += 1
        self._last_use = time.time()
        try:
            self._wait_open()
            yield
        finally:
            self._last_use = time.time()
            with self._busy_lock:
                self._busy -= 1

    async def _close_extra_page(self, extra) -> None:
        """Chiude le schede aperte da WhatsApp Web (link, popup): ognuna costa un renderer."""
        try:
            log.info("Chiusa una scheda in più aperta da WhatsApp Web: %s", extra.url[:80])
            await extra.close()
        except Exception as e:  # noqa: BLE001
            log.debug("Chiusura scheda non riuscita: %s", e)

    @staticmethod
    def _browser_contents(page) -> str:
        """Cosa tiene aperto Chromium: schede, service worker, frame di altri siti."""
        def host(url: str) -> str:
            return url.split("/")[2] if url.count("/") >= 2 else url[:40]
        ctx = page.context
        parts = [f"schede {len(ctx.pages)}"]
        try:
            sws = [host(w.url) for w in ctx.service_workers]
            parts.append(f"service worker {len(sws)}" + (f" ({', '.join(sws)})" if sws else ""))
        except Exception:  # noqa: BLE001
            pass
        main = host(page.url)
        frames = [host(f.url) for f in page.frames[1:] if f.url.startswith("http")]
        others = sorted({h for h in frames if h != main})
        parts.append(f"frame {len(page.frames) - 1}" + (f" (altri siti: {', '.join(others)})" if others else ""))
        return ", ".join(parts)

    async def _page_memory(self, page) -> dict:
        """Memoria JavaScript della pagina (via CDP) e quanti oggetti tiene WhatsApp Web."""
        out: dict = {}
        try:
            out["chromium"] = self._browser_contents(page)
        except Exception as e:  # noqa: BLE001
            log.debug("Contenuto di Chromium non disponibile: %s", e)
        try:
            if self._engine != "chromium":  # le metriche vengono da CDP, che c'e' solo in Chromium
                raise RuntimeError("CDP solo con Chromium")
            cdp = await page.context.new_cdp_session(page)
            await cdp.send("Performance.enable")
            metrics = {m["name"]: m["value"] for m in (await cdp.send("Performance.getMetrics"))["metrics"]}
            await cdp.detach()
            out["js_heap_mb"] = round(metrics.get("JSHeapUsedSize", 0) / 2**20)
            out["js_heap_total_mb"] = round(metrics.get("JSHeapTotalSize", 0) / 2**20)
        except Exception as e:  # noqa: BLE001
            log.debug("Metriche CDP non disponibili: %s", e)
        try:
            out.update(await page.evaluate(PAGE_COUNTS_JS) or {})
        except Exception:  # noqa: BLE001
            pass
        return out

    async def _memory_text(self, page) -> str:
        procs = await asyncio.to_thread(process_memory)
        return format_report(procs, await self._page_memory(page) if page else {})

    async def _log_memory(self, page) -> None:
        try:
            log.info("%s", await self._memory_text(page))
        except Exception as e:  # noqa: BLE001
            log.debug("Rapporto memoria non riuscito: %s", e)

    def memory_report(self) -> str:
        """Rapporto sulla memoria, per la pagina dell'interfaccia web."""
        if self._asleep:
            return (format_report(process_memory(), {})
                    + "\n  WhatsApp Web chiuso per inattività: si riapre alla prossima richiesta")
        if self._loop is None:
            return format_report(process_memory(), {})
        coro = self._memory_text(getattr(self, "_page", None))
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout=30)

    async def _log_overview(self, page) -> None:
        """Scrive nel log i gruppi (nome e id) e i contatti consentiti in automatico."""
        try:
            await page.wait_for_timeout(8000)  # lascia caricare la lista chat
            raw = await page.evaluate(CHATS_JS)
            log.info(describe_chats(self.cfg, raw))
        except Exception as e:  # noqa: BLE001
            log.warning("Elenco chat non riuscito: %s", e)

    async def _debug_shot(self, page, force: bool = False) -> None:
        now = time.time()
        if not force and now - getattr(self, "_last_shot", 0) < 20:
            return
        self._last_shot = now
        try:
            path = self.cfg.data_dir / "debug.png"
            await page.screenshot(path=str(path))
            if not force:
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
        is_audio = bool(d.get("audio")) or d.get("type") in ("ptt", "audio")
        text = browser_text(d) or ("[messaggio vocale]" if is_audio else "")
        if not text or str(d.get("chat", "")).startswith("status@"):
            return None
        from_me = bool(d.get("fromMe"))
        voice = None
        if is_audio and d.get("key"):
            voice = {"key": d["key"], "secs": int(float(d.get("secs") or 0))}
            if voice["secs"]:
                text = text.replace("]", f" {fmt_secs(voice['secs'])}]", 1)
        elif is_audio:
            log.debug("Vocale senza id leggibile: %s", {k: d.get(k) for k in ("id", "type", "chat")})
        return {
            "chat_jid": normalize_recipient(d["chat"]),
            "chat_name": d.get("chatName", ""),
            "is_group": bool(d.get("isGroup")),
            "ts": int(d.get("t") or 0),
            "from_me": from_me,
            "sender": normalize_recipient(d.get("sender", "")),
            "sender_name": "io" if from_me else (d.get("senderName") or d.get("sender", "").split("@")[0]),
            "text": text,
            "voice": voice,
        }

    def _run_js(self, js: str, arg=None, timeout: float = 90):
        with self._in_use():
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
        for raw in self._run_js(CHATS_JS) or []:
            c = to_chat(raw)
            if c:
                out.append(c)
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

    def fetch_audio(self, chat_jid: str, key: str) -> tuple[bytes, str]:
        """Audio di un vocale per la trascrizione: apre la chat e preme play come una persona
        (il vocale risulta ascoltato). Se non riesce, ripiega sul download interno."""
        with self._in_use():
            return self._fetch_audio(chat_jid, key)

    def _fetch_audio(self, chat_jid: str, key: str) -> tuple[bytes, str]:
        import base64

        if self._loop is None or not self._ready:
            raise RuntimeError("non connesso a WhatsApp Web")
        name = next((c["name"] for c in self.chats() if c["jid"] == chat_jid), "")
        try:
            coro = self._play_voice(chat_jid, name, key)
            res = asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout=90)
            log.debug("Vocale preso dal lettore di WhatsApp Web (play)")
        except Exception as e:  # noqa: BLE001
            log.info("Play del vocale non riuscito (%s): provo il download diretto", e)
            jid = chat_jid.replace("@s.whatsapp.net", "@c.us")
            res = self._run_js(AUDIO_JS, [jid, key], timeout=120) or {}
            if res.get("error") or not res.get("b64"):
                raise RuntimeError(f"play: {e}; download: {res.get('error') or 'audio vuoto'}") from None
            log.debug("Vocale preso con il download di WhatsApp Web (%s)", res.get("via"))
        return base64.b64decode(res["b64"]), res.get("mime", "")

    async def _play_voice(self, jid: str, name: str, key: str) -> dict:
        assert self._send_lock is not None
        async with self._send_lock:
            page = self._page
            await self._open_chat_ui(page, jid, name)
            for _ in range(2):
                await self._dismiss_dialogs(page)
                res = await page.evaluate(PLAY_VOICE_JS, [key, False]) or {}
                if res.get("error"):
                    if res.get("skeleton"):
                        log.info("Riga del vocale senza pulsante play riconoscibile: %s", res["skeleton"])
                    raise RuntimeError(res["error"])
                # Dopo lo scorrimento WhatsApp Web può ridisegnare la riga (e perdere il segno):
                # si aspetta che si fermi e si segna di nuovo, subito prima del clic.
                await page.wait_for_timeout(400)
                res = await page.evaluate(PLAY_VOICE_JS, [key, False]) or res
                target = page.locator("[data-wamcp-play='1']").first
                try:
                    await target.click(timeout=2000)
                except Exception:  # noqa: BLE001
                    try:  # coperto da qualcosa: clic forzato
                        await target.click(timeout=1500, force=True)
                    except Exception as e:  # noqa: BLE001  (riga ridisegnata: clic dalla pagina)
                        log.info("Clic sul play non riuscito (%s): lo faccio dalla pagina",
                                 str(e).splitlines()[0][:80])
                        res = await page.evaluate(PLAY_VOICE_JS, [key, True]) or {}
                        if res.get("error"):
                            raise RuntimeError(res["error"]) from None
                if res.get("kind") != "download":
                    break
                log.debug("Vocale non ancora scaricato: premuto download, poi play")
                await page.wait_for_timeout(3000)
            res = await page.evaluate(CAPTURE_AUDIO_JS) or {}
            if res.get("error") or not res.get("b64"):
                raise RuntimeError(res.get("error") or "audio vuoto")
            return res

    # ---------------------------------------------------------------- invio

    def status(self) -> dict:
        return {"connected": self._ready or self._asleep or self._waking, "logged_out": False,
                "asleep": self._asleep}

    def screenshot(self) -> bytes:
        """Screenshot (JPEG) di quello che Chromium sta mostrando adesso."""
        if self._asleep:
            raise RuntimeError("WhatsApp Web chiuso per inattività: si riapre alla prossima richiesta")
        page = getattr(self, "_page", None)
        if self._loop is None or page is None:
            raise RuntimeError("Chromium non ancora avviato")
        coro = page.screenshot(type="jpeg", quality=70)
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout=30)

    def send(self, to_jid: str, text: str) -> str:
        with self._in_use():
            return self._send(to_jid, text)

    def _send(self, to_jid: str, text: str) -> str:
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
            if not await self._open_chat_ui(page, jid, name):  # nessuna chat ancora: ripiego sul link
                return await self._send_by_link(only_digits(jid), text)
            box = page.locator("footer div[contenteditable='true']").first
            try:
                await box.click(timeout=5000)
            except Exception:  # noqa: BLE001  (qualcosa copre ancora la casella)
                await self._dismiss_dialogs(page)
                await box.focus()
            await page.keyboard.insert_text(text)
            await box.press("Enter")
            try:
                await page.wait_for_function(
                    "() => { const b = document.querySelector(\"footer div[contenteditable='true']\");"
                    " return !!b && !b.innerText.trim(); }", timeout=8000)
            except Exception:  # noqa: BLE001
                raise RuntimeError("il messaggio sembra non essere partito") from None
            # Attesa breve della spunta: con 20 s Grok smetteva di aspettare la risposta,
            # credeva l'invio fallito e ne faceva un secondo. La casella vuota basta a dire
            # che il messaggio è partito; la consegna finisce da sola.
            st = await page.evaluate(SENT_JS, [jid, text, SENT_ACK_WAIT_MS]) or {}
            if st.get("found") and st.get("ack", -1) < 1 and st.get("ack", -1) != -1:
                log.info("Messaggio partito, WhatsApp lo sta ancora consegnando (orologio)")
                return f"pending-{time.time_ns()}"
            return f"browser-{time.time_ns()}"

    async def _open_chat_ui(self, page, jid: str, name: str) -> bool:
        """Apre la chat dentro WhatsApp Web (senza ricaricare) e controlla che sia quella giusta.
        False = persona senza chat esistente."""
        if not page.url.startswith(WA_URL) or "/send" in page.url:
            await page.goto(WA_URL, wait_until="domcontentloaded")
            await page.wait_for_selector("#pane-side", state="attached", timeout=45000)
        await self._dismiss_dialogs(page)
        res = await page.evaluate(OPEN_CHAT_JS, jid)
        if not (res or {}).get("ok"):
            if jid.endswith("@s.whatsapp.net"):
                return False
            if not await self._open_by_name(page, name):
                raise RuntimeError("gruppo non trovato in WhatsApp Web")
            res = {}
        box = page.locator("footer div[contenteditable='true']").first
        await box.wait_for(timeout=15000)
        # Una finestra comparsa dopo l'apertura bloccava il clic per 30 secondi.
        if await self._dismiss_dialogs(page):
            await box.wait_for(timeout=5000)
        await self._check_open_chat(page, jid, name, res)
        return True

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

    async def _dismiss_dialogs(self, page) -> bool:
        """Chiude le finestre modali di WhatsApp Web (novità, avvisi) che coprono la chat.

        Esc viene premuto solo se c'è una finestra modale: senza, chiuderebbe la chat aperta.
        """
        closed = False
        for _ in range(3):
            dlg = page.locator(DIALOG_SEL)
            try:
                if not await dlg.count() or not await dlg.first.is_visible():
                    return closed
                text = " ".join((await dlg.first.inner_text(timeout=2000)).split())[:160]
            except Exception:  # noqa: BLE001
                text = ""
            log.info("Chiudo una finestra di WhatsApp Web: %r", text)
            await page.keyboard.press("Escape")
            await page.wait_for_timeout(600)
            closed = True
        if await page.locator(DIALOG_SEL).count():
            await self._debug_shot(page, force=True)
            raise RuntimeError("una finestra di WhatsApp Web blocca la chat (vedi /data/debug.png)")
        return closed

    async def _check_open_chat(self, page, jid: str, name: str, res: dict | None = None) -> None:
        """Prima di scrivere controlla che la chat aperta sia proprio quella voluta."""
        res = res or {}
        want = res.get("want") or normalize_recipient(jid).replace("@s.whatsapp.net", "@c.us")
        try:  # controllo affidabile: id della chat attiva, letto adesso
            active = await page.evaluate(ACTIVE_JS) or ""
        except Exception:  # noqa: BLE001
            active = res.get("active") or ""
        if active:
            if active != want:
                raise RuntimeError(f"chat aperta diversa da quella voluta ({active}, volevo {want})")
            return
        if not name:
            return
        # Ripiego: titolo dell'intestazione. Per i gruppi gli span[title] contengono anche
        # l'elenco dei partecipanti, quindi basta che uno dei titoli sia il nome voluto.
        titles = await page.evaluate(
            "() => Array.from(document.querySelectorAll('#main header span[title], #main header [dir=auto]'))"
            ".map(e => e.getAttribute('title') || e.textContent || '')"
        )
        if titles and name.strip() not in [t.strip() for t in titles]:
            raise RuntimeError(f"chat aperta diversa da quella voluta ({titles[0][:60]!r})")

"""Motore alternativo: WhatsApp Web in Chromium headless, guidato da Playwright.

Usa il client web ufficiale invece di una libreria di protocollo.
- Lettura: uno script iniettato nella pagina legge ogni pochi secondi le
  collezioni interne di WhatsApp Web (le stesse usate da whatsapp-web.js)
  e passa a Python i messaggi nuovi.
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
from .store import Store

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

# Eseguito in ogni caricamento della pagina. Legge i messaggi dalle
# collezioni interne e li passa a Python tramite window.__wamcpPush.
INIT_JS = r"""
(() => {
  if (window.__wamcpStarted) return;
  window.__wamcpStarted = true;
  window.__wamcpReady = false;
  const seen = new Set();
  const mod = (name) => { try { return window.require(name); } catch (e) { return null; } };
  const ser = (w) => !w ? '' : (w._serialized || (w.user && w.server ? w.user + '@' + w.server : String(w)));
  async function tick() {
    const C = mod('WAWebCollections');
    if (!C || !C.Msg || !C.Chat) { window.__wamcpReady = false; return; }
    // Le collezioni esistono già alla schermata del QR: serve anche l'accesso effettuato.
    const loggedIn = !document.querySelector('div[data-ref]') &&
      (!!document.querySelector('#pane-side') || !!(C.Conn && C.Conn.wid));
    window.__wamcpReady = loggedIn;
    if (!loggedIn) return;
    const out = [];
    for (const m of C.Msg.getModelsArray()) {
      if (!m || !m.id) continue;
      const key = ser(m.id);
      if (!key || seen.has(key)) continue;
      seen.add(key);
      if (m.isNotification) continue;
      let chatId = ser(m.id.remote);
      const chat = C.Chat.get(m.id.remote);
      const isGroup = chatId.endsWith('@g.us');
      if (!isGroup && chatId.endsWith('@lid') && chat && chat.contact) {
        const pn = ser(chat.contact.phoneNumber);
        if (pn.endsWith('@c.us')) chatId = pn;
      }
      const sender = m.senderObj || {};
      out.push({
        id: m.id.id, chat: chatId, isGroup, fromMe: !!m.id.fromMe,
        chatName: chat ? (chat.name || chat.formattedTitle || '') : '',
        sender: ser(sender.phoneNumber) || ser(m.author || m.from),
        senderName: sender.name || sender.pushname || m.notifyName || '',
        t: m.t || 0, type: m.type || '', body: m.type === 'chat' ? (m.body || '') : (m.caption || ''),
        fileName: m.filename || ''
      });
    }
    if (out.length) await window.__wamcpPush(JSON.stringify(out));
  }
  setInterval(() => { tick().catch(e => console.warn('wamcp', e)); }, %POLL_MS%);
})();
""".replace("%POLL_MS%", str(POLL_SECONDS * 1000))

# Apre una chat dato l'id, usando i moduli interni di WhatsApp Web.
OPEN_CHAT_JS = r"""
async (jid) => {
  try {
    const C = window.require('WAWebCollections');
    const chat = C.Chat.get(jid);
    if (!chat) return false;
    const cmd = window.require('WAWebCmd');
    const Cmd = cmd.Cmd || cmd;
    if (Cmd.openChatBottom) { await Cmd.openChatBottom({ chat }); return true; }
    if (Cmd.openChatAt) { await Cmd.openChatAt({ chat }); return true; }
    return false;
  } catch (e) { return false; }
}
""";

# Carica i messaggi più vecchi delle chat recenti, finché WhatsApp Web ne dà.
BACKFILL_JS = r"""
async ([maxChats, days]) => {
  const C = window.require('WAWebCollections');
  let L = null;
  try { L = window.require('WAWebChatLoadMessages'); } catch (e) {}
  const cutoff = Date.now() / 1000 - days * 86400;
  const oldest = (chat) => {
    let o = 0;
    for (const m of chat.msgs.getModelsArray()) if (m.t && (!o || m.t < o)) o = m.t;
    return o;
  };
  const report = [];
  const chats = C.Chat.getModelsArray().slice(0, maxChats);
  for (const chat of chats) {
    let rounds = 0, note = '';
    try {
      while (L && L.loadEarlierMsgs && rounds < 60) {
        const o = oldest(chat);
        if (o && o < cutoff) break;
        const before = chat.msgs.length;
        const modes = [
          () => L.loadEarlierMsgs(chat.msgs),
          () => L.loadEarlierMsgs(chat),
          () => L.loadEarlierMsgs(chat, chat.msgs),
          () => L.loadEarlierMsgs(chat.msgs, chat),
        ];
        const order = window.__wamcpMode >= 0 ? [window.__wamcpMode] : modes.map((_, i) => i);
        let lastErr = null, ok = false;
        for (const i of order) {
          try { await modes[i](); window.__wamcpMode = i; ok = true; break; }
          catch (e) { lastErr = e; }
        }
        if (!ok) throw lastErr;
        note = 'modo=' + window.__wamcpMode;
        rounds++;
        if (chat.msgs.length <= before) break;
      }
      if (!L || !L.loadEarlierMsgs) note = 'loadEarlierMsgs non disponibile';
    } catch (e) {
      note = String(e) + ' | ' + String(e.stack || '').split('\n').slice(1, 4).join(' | ');
      if (!window.__wamcpDiag) {
        window.__wamcpDiag = true;
        const src = String(L.loadEarlierMsgs);
        const i = src.indexOf('pendingInitialLoading');
        note += ' || KEYS=' + Object.keys(L).join(',') + ' || SRC=' +
                src.slice(Math.max(0, i - 250), i + 150).replace(/\s+/g, ' ');
      }
    }
    report.push({ name: chat.name || chat.formattedTitle || '', n: chat.msgs.length,
                  oldest: oldest(chat), rounds, note });
  }
  return report;
}
""";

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
    """Testo da salvare per un messaggio letto da WhatsApp Web ('' = da ignorare)."""
    t = d.get("type", "")
    if t == "chat":
        return d.get("body", "") or ""
    label = _TYPE_LABEL.get(t)
    if not label:
        return ""  # notifiche, messaggi eliminati, reazioni, ...
    extra = d.get("body") or (d.get("fileName") if t == "document" else "")
    return f"{label} {extra}".strip()


class BrowserWhatsApp:
    def __init__(self, cfg: Config, store: Store):
        self.cfg = cfg
        self.store = store
        self._loop: asyncio.AbstractEventLoop | None = None
        self._page = None
        self._ready = False
        self._backfilled = False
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
            await page.expose_function("__wamcpPush", self._on_batch)
            await page.add_init_script(INIT_JS)
            await page.goto(WA_URL, wait_until="domcontentloaded")
            log.info("WhatsApp Web aperto, in attesa di collegamento...")
            await self._watch(page)

    async def _watch(self, page) -> None:
        """Gestisce l'abbinamento e controlla che la pagina resti viva."""
        last_qr = ""
        code_shown = False
        attempts = 0
        while True:
            ready = bool(await page.evaluate("window.__wamcpReady === true"))
            if ready != self._ready:
                self._ready = ready
                log.info("Connesso a WhatsApp Web" if ready else "WhatsApp Web non pronto")
                if ready and self.cfg.backfill_chats and not self._backfilled:
                    self._backfilled = True
                    asyncio.create_task(self._backfill(page))
            if not ready and not code_shown:
                if self.cfg.phone_number and attempts < 2 and await page.query_selector("div[data-ref]"):
                    attempts += 1
                    code_shown = await self._try_pair_with_code(page)
                if not code_shown:
                    last_qr = await self._show_qr(page, last_qr)
                if not last_qr and not code_shown:
                    await self._debug_shot(page)
            await asyncio.sleep(POLL_SECONDS)

    async def _backfill(self, page) -> None:
        """Recupera lo storico delle chat recenti e scrive nel log fin dove arriva."""
        try:
            await page.wait_for_timeout(8000)  # lascia finire la sincronizzazione iniziale
            log.info("Recupero storico: %d chat, fino a %d giorni", self.cfg.backfill_chats,
                     self.cfg.retention_days)
            rep = await page.evaluate(BACKFILL_JS, [self.cfg.backfill_chats, self.cfg.retention_days])
            (self.cfg.data_dir / "backfill.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1))
            for r in rep:
                old = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["oldest"])) if r["oldest"] else "-"
                log.info("  %-30.30s messaggi=%-4s più vecchio=%s giri=%s %s",
                         r["name"], r["n"], old, r["rounds"], (r["note"] or "")[:60])
        except Exception as e:  # noqa: BLE001
            log.warning("Recupero storico non riuscito: %s", e)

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

    async def _on_batch(self, payload: str) -> None:
        cutoff = int(time.time()) - self.cfg.retention_days * 86400
        saved = 0
        for d in json.loads(payload):
            if str(d.get("chat", "")).startswith("status@"):
                continue  # stati WhatsApp: non sono conversazioni
            try:
                text = browser_text(d)
                ts = int(d.get("t") or 0)
                if not text or ts < cutoff:
                    continue
                from_me = bool(d.get("fromMe"))
                self.store.save_message(
                    chat_jid=normalize_recipient(d["chat"]),
                    msg_id=str(d["id"]),
                    text=text,
                    ts=ts,
                    from_me=from_me,
                    sender=normalize_recipient(d.get("sender", "")),
                    sender_name="io" if from_me else (d.get("senderName") or d.get("sender", "").split("@")[0]),
                    chat_name=d.get("chatName", ""),
                    is_group=bool(d.get("isGroup")),
                )
                saved += 1
            except Exception:
                log.exception("Messaggio non salvato")
        if saved:
            log.debug("Salvati %d messaggi", saved)

    # ---------------------------------------------------------------- invio

    def status(self) -> dict:
        return {"connected": self._ready, "logged_out": False}

    def send(self, to_jid: str, text: str) -> str:
        if self._loop is None or (not self._ready and not to_jid.endswith("@g.us")):
            raise RuntimeError("non connesso a WhatsApp Web")
        if to_jid.endswith("@g.us"):
            row = self.store.chat(to_jid)
            coro = self._send_group(to_jid, (row["name"] if row else "") or "", text)
        elif to_jid.endswith("@s.whatsapp.net"):
            coro = self._send(only_digits(to_jid), text)
        else:
            raise RuntimeError("destinatario non supportato dal motore browser")
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout=90)

    async def _send(self, phone: str, text: str) -> str:
        assert self._send_lock is not None
        async with self._send_lock:
            page = self._page
            await page.goto(f"{WA_URL}send?phone={phone}&text={quote(text)}", wait_until="domcontentloaded")
            box = page.locator("footer div[contenteditable='true']").first
            await box.wait_for(timeout=45000)
            await page.wait_for_timeout(1000)
            await box.press("Enter")
            await page.wait_for_timeout(3000)
            remaining = (await box.inner_text()).strip()
            if remaining:
                raise RuntimeError("il messaggio sembra non essere partito")
            # Il messaggio inviato viene salvato dal lettore come gli altri.
            return f"browser-{time.time_ns()}"

    async def _send_group(self, jid: str, name: str, text: str) -> str:
        assert self._send_lock is not None
        async with self._send_lock:
            page = self._page
            if not page.url.startswith(WA_URL) or "/send" in page.url:
                await page.goto(WA_URL, wait_until="domcontentloaded")
                await page.wait_for_selector("#pane-side", state="attached", timeout=45000)
            opened = await page.evaluate(OPEN_CHAT_JS, jid)
            if not opened:
                opened = await self._open_by_name(page, name)
            if not opened:
                raise RuntimeError("gruppo non trovato in WhatsApp Web")
            box = page.locator("footer div[contenteditable='true']").first
            await box.wait_for(timeout=20000)
            await self._check_open_chat(page, name)
            await box.click()
            await page.keyboard.insert_text(text)
            await page.wait_for_timeout(500)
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

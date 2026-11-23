"""Prova del motore browser con Chromium vero e una finta pagina WhatsApp Web.

La pagina finta imita le parti usate dal motore: window.require('WAWebCollections')
con Msg e Chat, e la casella di scrittura nel footer. Verifica lettura,
collegamento e invio senza contattare WhatsApp. Saltato se manca Chromium.
"""

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "whatsapp_mcp"))

pw = pytest.importorskip("playwright.async_api")

from wamcp import browser as browser_mod  # noqa: E402
from wamcp.config import Config  # noqa: E402

FAKE_WA = """<!doctype html><html><body>
<div id="pane-side"></div><div id="sent"></div>
<div id="main"><div id="msgs" style="height:80px;overflow:auto"></div></div>
<footer><div contenteditable="true" id="box"></div></footer>
<script>
  const now = Math.floor(Date.now() / 1000);
  const wid = (s) => ({ _serialized: s });
  const coll = (arr) => ({ getModelsArray: () => arr, get length() { return arr.length; },
                           head: () => arr[0], msgLoadState: { noEarlierMsgs: true } });
  const msg = (id, remote, body, t, fromMe) => ({ id: { id, remote: wid(remote), fromMe: !!fromMe, _serialized: id },
      type: 'chat', body, t, notifyName: '', from: wid(remote) });
  const mario = [msg('A1', '393331112222@c.us', 'Ciao dal browser', now),
                 { id: { id: 'V1', fromMe: false, _serialized: 'false_393331112222@c.us_V1' }, type: 'ptt',
                   duration: '83', directPath: '/v/1', mediaKey: 'k', mimetype: 'audio/ogg; codecs=opus',
                   t: now, from: wid('393331112222@c.us') },
                 // versione di WhatsApp Web senza id._serialized
                 { id: { id: 'V2', fromMe: false }, type: 'ptt', duration: '2', directPath: '/v/22',
                   mediaKey: 'k', mimetype: 'audio/ogg; codecs=opus', t: now, from: wid('393331112222@c.us') },
                 // vocale senza pulsante play a schermo: si ripiega sul download diretto
                 { id: { id: 'V3', fromMe: false, _serialized: 'false_393331112222@c.us_V3' }, type: 'ptt',
                   duration: '4', directPath: '/v/333', mediaKey: 'k', noPlay: true,
                   mimetype: 'audio/ogg; codecs=opus', t: now, from: wid('393331112222@c.us') },
                 // senza play: la normale funzione di download del messaggio + cache (come whatsapp-web.js)
                 { id: { id: 'V4', fromMe: false, _serialized: 'false_393331112222@c.us_V4' }, type: 'ptt',
                   duration: '5', noPlay: true, mimetype: 'audio/ogg; codecs=opus', t: now,
                   from: wid('393331112222@c.us'), mediaData: { mediaStage: 'INIT' },
                   async downloadMedia(o) {
                     if (!o.isUserInitiated) throw new Error('manca isUserInitiated');
                     this.mediaData.mediaStage = 'RESOLVED';
                     this.mediaObject = { filehash: 'h4', mediaBlob: { forceToBlob: () =>
                       new Blob([new Uint8Array([79, 103, 103, 83, 44])], { type: 'audio/ogg' }) } };
                   } },
                 // vocale non ancora scaricato: prima il pulsante di download, poi quello di play
                 { id: { id: 'V5', fromMe: false, _serialized: 'false_393331112222@c.us_V5' }, type: 'ptt',
                   duration: '6', needDl: true, directPath: '/v/55555', mediaKey: 'k',
                   mimetype: 'audio/ogg; codecs=opus', t: now, from: wid('393331112222@c.us') }];
  // Vista della chat aperta: righe con data-id e, per i vocali, il pulsante play che fa
  // partire un lettore audio con l'audio "decifrato" (come WhatsApp Web).
  const renderChat = (chat) => {
    const box = document.getElementById('msgs');
    box.innerHTML = '';
    for (const m of chat._arr) {
      const row = document.createElement('div');
      row.setAttribute('data-id', m.id._serialized || m.id.id);
      row.style.height = '30px';
      const playBtn = () => {
        const b = document.createElement('div');
        b.setAttribute('role', 'button');
        b.innerHTML = '<span data-icon="audio-play"></span>';
        b.style.cssText = 'width:20px;height:20px';
        b.onclick = () => {
          window._played = (window._played || 0) + 1;
          const blob = new Blob([new Uint8Array([79, 103, 103, 83, 100 + m.directPath.length])], { type: 'audio/ogg' });
          const a = new Audio(URL.createObjectURL(blob));
          a.play().catch(() => {});
        };
        return b;
      };
      if (m.type === 'ptt' && m.needDl) {
        const d = document.createElement('button');
        d.setAttribute('aria-label', 'Scarica');
        d.textContent = 'dl';
        d.onclick = () => { d.replaceWith(playBtn()); };
        row.appendChild(d);
      } else if (m.type === 'ptt' && !m.noPlay) {
        row.appendChild(playBtn());
      }
      box.appendChild(row);
    }
  };
  const anna = [msg('A2', '123@lid', 'Ciao da Anna', now)];
  const grpMsgs = [], wrongMsgs = [];
  const chats = [
    { id: wid('393331112222@c.us'), name: 'Mario Rossi', t: now, unreadCount: 0, msgs: coll(mario), _arr: mario },
    { id: wid('123@lid'), name: 'Anna', t: now - 5, unreadCount: 1, msgs: coll(anna), _arr: anna,
      contact: { phoneNumber: wid('393339998888@c.us') } },
    { id: wid('120363999@g.us'), name: 'Gruppo Test', t: now - 10, unreadCount: 0, msgs: coll(grpMsgs), _arr: grpMsgs },
    { id: wid('120363888@g.us'), name: 'Gruppo Sbagliato', t: now - 20, unreadCount: 0, msgs: coll(wrongMsgs), _arr: wrongMsgs },
  ];
  let activeChat = null;
  // Finestra modale che copre la pagina (come le "novita'" di WhatsApp Web): si chiude con Esc.
  const showDialog = () => {
    const d = document.createElement('div');
    d.setAttribute('role', 'dialog'); d.setAttribute('aria-modal', 'true');
    d.style.cssText = 'position:fixed;inset:0;background:#fff;z-index:9';
    d.innerText = 'Novita di WhatsApp';
    document.body.appendChild(d);
  };
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') document.querySelectorAll('[role=dialog]').forEach(d => d.remove());
  });
  const Cmd = { openChatBottom: async ({ chat }) => {
    if (chat.name === 'Gruppo Sbagliato') { activeChat = chats[0]; return; }  // apre la chat sbagliata
    activeChat = chat;
    renderChat(chat);
    if (chat.name === 'Gruppo Test' && !window._dlg) { window._dlg = 1; showDialog(); }
  } };
  window.require = (name) => {
    if (name === 'WAWebCmd') return { Cmd };
    if (name === 'WAWebDownloadManager') return { downloadManager: {
      downloadAndMaybeDecrypt: async (o) => {
        o.downloadQpl.addAnnotations({});  // come WhatsApp Web: senza downloadQpl fallisce
        return new Uint8Array([79, 103, 103, 83, o.directPath.length]).buffer; } } };
    if (name !== 'WAWebCollections') throw new Error('no');
    return { Msg: { getModelsArray: () => mario.concat(anna) },
             Chat: { getModelsArray: () => chats, getActive: () => activeChat,
                     get: (w) => chats.find(c => c.id._serialized === (w._serialized || w)) } };
  };
  const params = new URLSearchParams(location.search);
  const box = document.getElementById('box');
  if (params.get('text')) box.innerText = params.get('text');
  box.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      document.getElementById('sent').innerText = params.get('phone') + ':' + box.innerText;
      if (activeChat) activeChat._arr.push({ id: { id: 'S' + Date.now(), fromMe: true }, type: 'chat',
                                             body: box.innerText, t: now, ack: 1 });
      box.innerText = '';
    }
  });
</script></body></html>"""


@pytest.fixture
def fake_playwright(monkeypatch):
    real = pw.async_playwright

    class Wrapper:
        def __init__(self):
            self._cm = real()

        async def __aenter__(self):
            p = await self._cm.__aenter__()
            orig = p.chromium.launch_persistent_context

            async def launch(*a, **kw):
                ctx = await orig(*a, **kw)
                await ctx.route("https://web.whatsapp.com/**",
                                lambda route: route.fulfill(content_type="text/html", body=FAKE_WA))
                return ctx

            p.chromium.launch_persistent_context = launch
            return p

        async def __aexit__(self, *exc):
            return await self._cm.__aexit__(*exc)

    monkeypatch.setattr(pw, "async_playwright", Wrapper)
    monkeypatch.setattr(browser_mod, "POLL_SECONDS", 1)


def wait_for(cond, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.3)
    return False


def test_read_live_and_send_with_fake_whatsapp_web(tmp_path, fake_playwright):
    cfg = Config(data_dir=tmp_path)
    wa = browser_mod.BrowserWhatsApp(cfg)
    wa.start()
    assert wait_for(lambda: wa.status()["connected"]), "pagina non pronta"
    chats = {c["jid"]: c for c in wa.chats()}
    assert chats["393331112222@s.whatsapp.net"]["name"] == "Mario Rossi"
    assert "393339998888@s.whatsapp.net" in chats, "LID non convertito"
    unread = wa.unread(10)
    assert [u["msgs"][0]["text"] for u in unread] == ["Ciao da Anna"]
    report = wa.memory_report()
    print("\n" + report)
    assert "Memoria dell'add-on" in report and "Chromium" in report
    assert "WhatsApp Web, JavaScript" in report and "messaggi" in report
    shot = wa.screenshot()
    assert shot[:2] == b"\xff\xd8" and len(shot) > 1000, "screenshot JPEG di Chromium"
    res = wa.chat_messages("393331112222@s.whatsapp.net", 30)
    assert [m["text"] for m in res["msgs"]] == ["Ciao dal browser", "[messaggio vocale 1:23]",
                                                 "[messaggio vocale 0:02]", "[messaggio vocale 0:04]",
                                                 "[messaggio vocale 0:05]", "[messaggio vocale 0:06]"]
    v2 = res["msgs"][2]["voice"]
    assert v2 == {"key": "V2", "secs": 2}
    # play nella chat: l'audio arriva dal lettore della pagina (byte 100 + lunghezza del percorso)
    assert wa.fetch_audio("393331112222@s.whatsapp.net", "V2")[0] == b"OggS" + bytes([105])
    assert wa._run_js("() => window._played") == 1
    # senza pulsante play: ripiego sul download (qui V3 non ha downloadMedia: decifratura diretta)
    assert wa.fetch_audio("393331112222@s.whatsapp.net", "false_393331112222@c.us_V3")[0] == b"OggS\x06"
    # senza play ma con la funzione di download del messaggio: file preso dalla cache
    assert wa.fetch_audio("393331112222@s.whatsapp.net", "false_393331112222@c.us_V4")[0] == b"OggS,"
    # pulsante di download prima del play
    assert wa.fetch_audio("393331112222@s.whatsapp.net", "false_393331112222@c.us_V5")[0] == b"OggS" + bytes([108])
    voice = res["msgs"][1]["voice"]
    assert voice == {"key": "false_393331112222@c.us_V1", "secs": 83}
    # audio del vocale scaricato e decifrato dentro la pagina (byte restituiti intatti)
    data, mime = wa.fetch_audio("393331112222@s.whatsapp.net", voice["key"])
    assert data == b"OggS" + bytes([104]) and mime.startswith("audio/ogg")
    with pytest.raises(RuntimeError, match="messaggio non trovato"):
        wa.fetch_audio("393331112222@s.whatsapp.net", "nessuno")

    t0 = time.time()
    wa.send("393331112222@s.whatsapp.net", "Arrivo alle 8")
    # gruppo: la finestra modale comparsa all'apertura viene chiusa e il messaggio parte
    wa.send("120363999@g.us", "Ciao gruppo")
    assert time.time() - t0 < 20, "invio troppo lento"
    sent = wa._run_js("() => document.getElementById('sent').innerText")
    assert "Ciao gruppo" in sent
    with pytest.raises(RuntimeError, match="chat aperta diversa"):
        wa.send("120363888@g.us", "non deve partire")
    with pytest.raises(RuntimeError, match="gruppo non trovato"):
        wa.send("120363@g.us", "x")
    assert not cfg.messages_db.exists()  # nessun archivio


def chromium_processes() -> int:
    from wamcp.memstats import process_memory
    return sum(g["processi"] for g in process_memory() if g["nome"].startswith("Chromium"))


def test_idle_close_and_reopen(tmp_path, fake_playwright):
    cfg = Config(data_dir=tmp_path, browser_idle_minutes=1)
    wa = browser_mod.BrowserWhatsApp(cfg)
    wa.start()
    assert wait_for(lambda: wa._ready), "pagina non pronta"
    assert wa.chats(), "lettura prima della chiusura"
    n_awake = chromium_processes()
    wa._last_use = time.time() - 120  # come se fossero passati 2 minuti senza richieste
    assert wait_for(lambda: wa._asleep), "WhatsApp Web non chiuso per inattività"
    assert wa.status() == {"connected": True, "logged_out": False, "asleep": True}
    report = wa.memory_report()
    assert "chiuso per inattività" in report
    assert wait_for(lambda: chromium_processes() < n_awake - 2), "Chromium ancora vivo"
    with pytest.raises(RuntimeError, match="chiuso per inattività"):
        wa.screenshot()
    t0 = time.time()
    chats = {c["jid"]: c for c in wa.chats()}  # riapre da solo e risponde
    assert chats["393331112222@s.whatsapp.net"]["name"] == "Mario Rossi"
    assert not wa._asleep and wa._ready
    print(f"\nriapertura + lettura: {time.time() - t0:.1f} s")
    wa.send("393331112222@s.whatsapp.net", "Dopo la riapertura")


def test_idle_close_disabled_by_default(tmp_path):
    assert Config(data_dir=tmp_path).browser_idle_minutes == 0


def test_memory_relief(tmp_path, fake_playwright, monkeypatch, caplog):
    import logging
    monkeypatch.setattr(browser_mod, "RELIEF_FIRST", 1)
    caplog.set_level(logging.INFO, logger="wamcp.browser")
    wa = browser_mod.BrowserWhatsApp(Config(data_dir=tmp_path))
    wa.start()
    assert wait_for(lambda: "Pulizia memoria di Chromium" in caplog.text, 40), "pulizia non eseguita"
    assert wa.chats(), "WhatsApp Web funziona dopo la pulizia"


def test_voice_play_when_row_is_redrawn(tmp_path, fake_playwright):
    """WhatsApp Web ridisegna la riga dopo lo scorrimento: il segno per Playwright sparisce
    e il clic va fatto dalla pagina (prima si ripiegava sul download)."""
    wa = browser_mod.BrowserWhatsApp(Config(data_dir=tmp_path))
    wa.start()
    assert wait_for(lambda: wa._ready), "pagina non pronta"
    wa._run_js("""() => { new MutationObserver(ms => { for (const m of ms)
        if (m.attributeName === 'data-wamcp-play' && m.target.hasAttribute('data-wamcp-play'))
          m.target.removeAttribute('data-wamcp-play'); })
      .observe(document.body, { attributes: true, subtree: true }); window._played = 0; }""")
    assert wa.fetch_audio("393331112222@s.whatsapp.net", "V2")[0] == b"OggS" + bytes([105])
    assert wa._run_js("() => window._played") == 1, "il play non è stato premuto"

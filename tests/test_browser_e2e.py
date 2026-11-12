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
from wamcp.store import Store  # noqa: E402

FAKE_WA = """<!doctype html><html><body>
<div id="pane-side"></div><div id="sent"></div>
<footer><div contenteditable="true" id="box"></div></footer>
<script>
  const now = Math.floor(Date.now() / 1000);
  const wid = (s) => ({ _serialized: s });
  const chats = {
    '393331112222@c.us': { name: 'Mario Rossi', isGroup: false },
    '123@lid': { name: 'Anna', isGroup: false, contact: { phoneNumber: wid('393339998888@c.us') } },
  };
  const msgs = [
    { id: { id: 'A1', remote: wid('393331112222@c.us'), fromMe: false, _serialized: 'A1' },
      type: 'chat', body: 'Ciao dal browser', t: now, notifyName: 'Mario', from: wid('393331112222@c.us') },
    { id: { id: 'A2', remote: wid('123@lid'), fromMe: false, _serialized: 'A2' },
      type: 'chat', body: 'Ciao da Anna', t: now, notifyName: 'Anna', from: wid('123@lid') },
  ];
  window.require = (name) => {
    if (name !== 'WAWebCollections') throw new Error('no');
    return { Msg: { getModelsArray: () => msgs },
             Chat: { get: (w) => chats[w._serialized] } };
  };
  const params = new URLSearchParams(location.search);
  const box = document.getElementById('box');
  if (params.get('text')) box.innerText = params.get('text');
  box.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      document.getElementById('sent').innerText = params.get('phone') + ':' + box.innerText;
      msgs.push({ id: { id: 'S1', remote: wid(params.get('phone') + '@c.us'), fromMe: true, _serialized: 'S1' },
                  type: 'chat', body: box.innerText, t: Math.floor(Date.now() / 1000) });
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


def test_read_and_send_with_fake_whatsapp_web(tmp_path, fake_playwright):
    cfg = Config(data_dir=tmp_path)
    store = Store(cfg.messages_db)
    wa = browser_mod.BrowserWhatsApp(cfg, store)
    wa.start()
    assert wait_for(lambda: wa.status()["connected"]), "pagina non pronta"
    assert wait_for(lambda: store.chat("393331112222@s.whatsapp.net") is not None)
    assert store.messages("393331112222@s.whatsapp.net", 5)[0]["text"] == "Ciao dal browser"
    assert wait_for(lambda: store.chat("393339998888@s.whatsapp.net") is not None), "LID non convertito"

    wa.send("393331112222@s.whatsapp.net", "Arrivo alle 8")
    assert wait_for(lambda: any(m["from_me"] and m["text"] == "Arrivo alle 8"
                                for m in store.messages("393331112222@s.whatsapp.net", 10)))
    with pytest.raises(RuntimeError, match="gruppo non trovato"):
        wa.send("120363@g.us", "x")

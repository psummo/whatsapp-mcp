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
<footer><div contenteditable="true" id="box"></div></footer>
<script>
  const now = Math.floor(Date.now() / 1000);
  const wid = (s) => ({ _serialized: s });
  const coll = (arr) => ({ getModelsArray: () => arr, get length() { return arr.length; },
                           head: () => arr[0], msgLoadState: { noEarlierMsgs: true } });
  const msg = (id, remote, body, t, fromMe) => ({ id: { id, remote: wid(remote), fromMe: !!fromMe, _serialized: id },
      type: 'chat', body, t, notifyName: '', from: wid(remote) });
  const mario = [msg('A1', '393331112222@c.us', 'Ciao dal browser', now)];
  const anna = [msg('A2', '123@lid', 'Ciao da Anna', now)];
  const chats = [
    { id: wid('393331112222@c.us'), name: 'Mario Rossi', t: now, unreadCount: 0, msgs: coll(mario) },
    { id: wid('123@lid'), name: 'Anna', t: now - 5, unreadCount: 1, msgs: coll(anna),
      contact: { phoneNumber: wid('393339998888@c.us') } },
  ];
  window.require = (name) => {
    if (name !== 'WAWebCollections') throw new Error('no');
    return { Msg: { getModelsArray: () => mario.concat(anna) },
             Chat: { getModelsArray: () => chats,
                     get: (w) => chats.find(c => c.id._serialized === (w._serialized || w)) } };
  };
  const params = new URLSearchParams(location.search);
  const box = document.getElementById('box');
  if (params.get('text')) box.innerText = params.get('text');
  box.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      document.getElementById('sent').innerText = params.get('phone') + ':' + box.innerText;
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
    res = wa.chat_messages("393331112222@s.whatsapp.net", 30)
    assert [m["text"] for m in res["msgs"]] == ["Ciao dal browser"]

    wa.send("393331112222@s.whatsapp.net", "Arrivo alle 8")
    with pytest.raises(RuntimeError, match="gruppo non trovato"):
        wa.send("120363@g.us", "x")
    assert not cfg.messages_db.exists()  # nessun archivio

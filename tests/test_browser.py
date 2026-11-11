"""Test del motore browser senza Chromium: conversione dei messaggi e allineamento add-on."""

import asyncio
import filecmp
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "whatsapp_mcp"))

from wamcp.browser import INIT_JS, BrowserWhatsApp, browser_text  # noqa: E402
from wamcp.config import Config, load_config, normalize_recipient  # noqa: E402
from wamcp.store import Store  # noqa: E402


def test_browser_text():
    assert browser_text({"type": "chat", "body": "ciao"}) == "ciao"
    assert browser_text({"type": "ptt"}) == "[messaggio vocale]"
    assert browser_text({"type": "image", "body": "al mare"}) == "[immagine] al mare"
    assert browser_text({"type": "document", "fileName": "a.pdf"}) == "[documento] a.pdf"
    assert browser_text({"type": "revoked"}) == ""
    assert "%POLL_MS%" not in INIT_JS


def test_c_us_is_normalized():
    assert normalize_recipient("393331112222@c.us") == "393331112222@s.whatsapp.net"


def test_batch_is_stored(tmp_path):
    cfg = Config(data_dir=tmp_path)
    store = Store(cfg.messages_db)
    wa = BrowserWhatsApp(cfg, store)
    now = int(time.time())
    batch = [
        {"id": "1", "chat": "393331112222@c.us", "chatName": "Mario", "isGroup": False, "fromMe": False,
         "sender": "393331112222@c.us", "senderName": "Mario", "t": now, "type": "chat", "body": "ciao"},
        {"id": "2", "chat": "120363@g.us", "chatName": "Calcetto", "isGroup": True, "fromMe": False,
         "sender": "39344@c.us", "senderName": "", "t": now, "type": "ptt", "body": ""},
        {"id": "3", "chat": "393331112222@c.us", "t": now - 30 * 86400, "type": "chat", "body": "vecchio"},
        {"id": "4", "chat": "393331112222@c.us", "t": now, "type": "e2e_notification", "body": ""},
    ]
    asyncio.run(wa._on_batch(json.dumps(batch)))
    msgs = store.messages("393331112222@s.whatsapp.net", 10)
    assert [m["text"] for m in msgs] == ["ciao"]
    group = store.messages("120363@g.us", 10)
    assert group[0]["text"] == "[messaggio vocale]" and group[0]["sender_name"] == "39344"


def test_backend_selection(tmp_path):
    missing = tmp_path / "none.json"
    assert load_config(env={"WA_BACKEND": "browser"}, options_file=missing).backend == "browser"
    assert load_config(env={"WA_BACKEND": "boh"}, options_file=missing).backend == "neonize"
    assert load_config(env={}, options_file=missing).backend == "neonize"


def test_addons_in_sync():
    """whatsapp_mcp_browser deve avere lo stesso codice: esegui scripts/sync_addons.sh."""
    cmp = filecmp.dircmp(ROOT / "whatsapp_mcp" / "wamcp", ROOT / "whatsapp_mcp_browser" / "wamcp",
                         ignore=["__pycache__"])
    assert not (cmp.left_only or cmp.right_only or cmp.diff_files), "esegui scripts/sync_addons.sh"
    assert filecmp.cmp(ROOT / "whatsapp_mcp" / "pyproject.toml", ROOT / "whatsapp_mcp_browser" / "pyproject.toml",
                       shallow=False)

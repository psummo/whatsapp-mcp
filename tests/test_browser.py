"""Test del motore browser senza Chromium: conversione dei messaggi e allineamento add-on."""

import filecmp
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "whatsapp_mcp"))

from wamcp.browser import READY_JS, BrowserWhatsApp, browser_text, describe_chats  # noqa: E402
from wamcp.config import Config, load_config, normalize_recipient  # noqa: E402


def test_browser_text():
    assert browser_text({"type": "chat", "body": "ciao"}) == "ciao"
    assert browser_text({"type": "ptt"}) == "[messaggio vocale]"
    assert browser_text({"type": "image", "body": "al mare"}) == "[immagine] al mare"
    assert browser_text({"type": "document", "fileName": "a.pdf"}) == "[documento] a.pdf"
    assert browser_text({"type": "revoked"}) == ""
    assert "WAWebCollections" in READY_JS


def test_c_us_is_normalized():
    assert normalize_recipient("393331112222@c.us") == "393331112222@s.whatsapp.net"


def test_to_row():
    now = int(time.time())
    row = BrowserWhatsApp.to_row({"id": "2", "chat": "120363@g.us", "chatName": "Calcetto", "isGroup": True,
                                  "fromMe": False, "sender": "39344@c.us", "senderName": "", "t": now,
                                  "type": "ptt", "body": ""})
    assert row["text"] == "[messaggio vocale]" and row["sender_name"] == "39344" and row["is_group"]
    assert BrowserWhatsApp.to_row({"id": "4", "chat": "39333@c.us", "t": now, "type": "e2e_notification"}) is None
    assert BrowserWhatsApp.to_row({"id": "5", "chat": "status@broadcast", "t": now, "type": "chat",
                                   "body": "x"}) is None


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


def test_describe_chats():
    cfg = Config(auto_allow_recent=2)
    raw = [{"id": "393331@c.us", "name": "Momina", "t": 5, "known": True},
           {"id": "120363@g.us", "name": "Tesla", "t": 4},
           {"id": "39000@c.us", "name": "Estraneo", "t": 9, "known": False},
           {"id": "status@broadcast", "name": "Stati", "t": 1}]
    out = describe_chats(cfg, raw)
    assert "Momina" in out and "Tesla  →  120363@g.us" in out
    assert "Estraneo" not in out and "Stati" not in out


def test_describe_chats_groups_details_and_communities():
    from wamcp.browser import describe_chats
    from wamcp.config import Config

    raw = [
        {"id": "1@g.us", "name": "Tesla Puglia", "t": 300, "g": {"n": 400, "parent": True}},
        {"id": "2@g.us", "name": "Tesla Puglia", "t": 200, "g": {"n": 120, "sub": True}},
        {"id": "3@g.us", "name": "Tesla Puglia", "t": 100, "g": {"n": 9, "announce": True}},
        {"id": "4@g.us", "name": "Famiglia", "t": 50, "g": {"n": 5}},
    ]
    out = describe_chats(Config(), raw)
    assert "1@g.us" not in out and "Nascosti 1 gruppi contenitore" in out
    assert "2@g.us" in out and "3@g.us" in out
    assert out.count("NOME RIPETUTO") == 2
    assert "120 partecipanti" in out and "sottogruppo di comunità" in out and "solo admin scrivono" in out
    assert "Famiglia" in out and "NOME RIPETUTO" not in out.split("Famiglia")[1]


def test_light_browser_option():
    assert load_config({"MCP_TOKEN": "x" * 30}, Path("/nonexistent")).light_browser is True
    assert load_config({"MCP_TOKEN": "x" * 30, "LIGHT_BROWSER": "false"}, Path("/nonexistent")).light_browser is False

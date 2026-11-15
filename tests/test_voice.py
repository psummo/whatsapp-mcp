"""Trascrizione dei vocali: coda, attesa, cache, errori e collegamento al server.

whisper-cli è sostituito da uno script finto; il test con whisper.cpp vero gira solo
se la variabile WHISPER_CLI punta al programma (e WHISPER_TEST_MODEL a un modello).
"""

import os
import stat
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "whatsapp_mcp"))

from wamcp.browser import BrowserWhatsApp  # noqa: E402
from wamcp.server import fill_voices  # noqa: E402
from wamcp.transcribe import Transcriber, fmt_secs  # noqa: E402

WAV = b"RIFF" + b"\0" * 64  # basta l'intestazione: whisper-cli è finto


def fake_whisper(tmp_path: Path, body: str = 'echo "ciao a tutti"') -> str:
    script = tmp_path / "whisper-cli"
    script.write_text(f"#!/bin/sh\n{body}\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


def make(tmp_path, fetch, body='echo "ciao a tutti"', **kw) -> Transcriber:
    (tmp_path / "whisper").mkdir(exist_ok=True)
    (tmp_path / "whisper" / "ggml-base.bin").write_bytes(b"modello")  # niente download
    return Transcriber(tmp_path, "base", fetch_audio=fetch, whisper_bin=fake_whisper(tmp_path, body), **kw)


def test_fmt_secs():
    assert fmt_secs(5) == "0:05" and fmt_secs(83) == "1:23"


def test_transcribe_and_cache(tmp_path):
    calls = []

    def fetch(chat, key):
        calls.append(key)
        return WAV, "audio/wav"

    tr = make(tmp_path, fetch)
    got = tr.transcribe_many([("39333@s.whatsapp.net", "k1", 10)], wait=10)
    assert got == {"k1": "ciao a tutti"}
    assert tr.transcribe_many([("39333@s.whatsapp.net", "k1", 10)], wait=10) == {"k1": "ciao a tutti"}
    assert calls == ["k1"], "il secondo giro deve usare la cache"
    assert tr.cached("k1") == "ciao a tutti"


def test_unknown_model_falls_back_to_base(tmp_path):
    assert Transcriber(tmp_path, "gigante").model == "base"


def test_too_long_is_skipped(tmp_path):
    tr = make(tmp_path, lambda c, k: (WAV, "audio/wav"), max_seconds=60)
    assert tr.transcribe_many([("c", "lungo", 61)], wait=2) == {}


def test_slow_transcription_continues_in_background(tmp_path):
    gate = threading.Event()

    def fetch(chat, key):
        gate.wait(10)
        return WAV, "audio/wav"

    tr = make(tmp_path, fetch)
    t0 = time.monotonic()
    assert tr.transcribe_many([("c", "lento", 5)], wait=0.3) == {}
    assert time.monotonic() - t0 < 2, "non deve aspettare oltre il limite"
    gate.set()
    assert tr.transcribe_many([("c", "lento", 5)], wait=10) == {"lento": "ciao a tutti"}


def test_failure_is_reported_and_not_retried_at_once(tmp_path):
    calls = []

    def fetch(chat, key):
        calls.append(key)
        raise RuntimeError("audio scaduto")

    tr = make(tmp_path, fetch)
    got = tr.transcribe_many([("c", "rotto", 5)], wait=10)
    assert "audio scaduto" in got["rotto"] and got["rotto"].startswith("(")
    tr.transcribe_many([("c", "rotto", 5)], wait=1)
    assert calls == ["rotto"]


def test_whisper_error(tmp_path):
    tr = make(tmp_path, lambda c, k: (WAV, "audio/wav"), body='echo "modello rotto" >&2; exit 3')
    got = tr.transcribe_many([("c", "x", 5)], wait=10)
    assert "modello rotto" in got["x"]


class FakeSource:
    def __init__(self, tr):
        self.transcriber = tr


def row(key, secs=7, text="[messaggio vocale 0:07]"):
    return {"chat_jid": "39333@s.whatsapp.net", "chat_name": "Mario", "ts": 1, "from_me": False,
            "sender": "39333@s.whatsapp.net", "sender_name": "Mario", "text": text,
            "voice": {"key": key, "secs": secs}}


def test_fill_voices(tmp_path):
    tr = make(tmp_path, lambda c, k: (WAV, "audio/wav"), max_seconds=60)
    plain = {**row("t"), "text": "ciao", "voice": None}
    out = fill_voices(FakeSource(tr), [plain, row("v1"), row("lungo", secs=300)], wait=10)
    assert out[0]["text"] == "ciao"
    assert out[1]["text"] == "[messaggio vocale 0:07] Trascrizione: ciao a tutti"
    assert "troppo lungo" in out[2]["text"]
    # wait=0 (ricerca): solo quelle pronte, e non vengono rielaborate due volte
    again = fill_voices(FakeSource(tr), [row("v1")], wait=0)
    assert again[0]["voice"] is None
    assert fill_voices(FakeSource(tr), again, wait=10) == again
    # motore senza trascrizione: invariato
    assert fill_voices(object(), [row("v1")]) == [row("v1")]
    # motore browser con trascrizione spenta: lo dice
    off = type("Off", (), {"transcriber": None, "transcriber_available": True})()
    assert "spenta" in fill_voices(off, [row("v1")])[0]["text"]


def test_to_row_voice_has_key_and_duration():
    r = BrowserWhatsApp.to_row({"id": "2", "chat": "39333@c.us", "t": 1, "type": "ptt", "body": "",
                                "key": "false_39333@c.us_2", "secs": 83})
    assert r["text"] == "[messaggio vocale 1:23]"
    assert r["voice"] == {"key": "false_39333@c.us_2", "secs": 83}
    assert BrowserWhatsApp.to_row({"id": "3", "chat": "39333@c.us", "t": 1, "type": "chat",
                                   "body": "x"})["voice"] is None


@pytest.mark.skipif(not os.environ.get("WHISPER_CLI"), reason="whisper-cli vero non disponibile")
def test_real_whisper_cli(tmp_path):
    """Con whisper.cpp vero: WHISPER_CLI=/percorso/whisper-cli WHISPER_TEST_MODEL=... WHISPER_TEST_AUDIO=..."""
    model = Path(os.environ["WHISPER_TEST_MODEL"])
    audio = Path(os.environ["WHISPER_TEST_AUDIO"])
    tr = Transcriber(tmp_path, "base", whisper_bin=os.environ["WHISPER_CLI"],
                     fetch_audio=lambda c, k: (audio.read_bytes(), ""))
    (tmp_path / "whisper").mkdir()
    os.symlink(model, tmp_path / "whisper" / "ggml-base.bin")
    got = tr.transcribe_many([("c", "vero", 11)], wait=300)
    assert "vero" in got and not got["vero"].startswith("(trascrizione non riuscita")


def test_voice_options(tmp_path):
    import json

    from wamcp.config import load_config

    opts = tmp_path / "options.json"
    opts.write_text(json.dumps({"mcp_token": "x" * 30, "voice_transcription": True, "whisper_model": "small-q5_1",
                                "whisper_threads": 99, "voice_language": "en", "voice_max_seconds": 5}))
    cfg = load_config({}, opts)
    assert cfg.voice_transcription and cfg.whisper_model == "small-q5_1"
    assert cfg.whisper_threads == 32 and cfg.voice_language == "en" and cfg.voice_max_seconds == 10
    assert load_config({}, tmp_path / "nessuno.json").voice_transcription is False

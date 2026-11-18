"""Trascrizione dei vocali a pezzi: coda, attesa del primo pezzo, seguito, errori,
taglio dell'audio e collegamento al server (fill_voices, listen_voice).

whisper-cli è sostituito da uno script finto; il test con whisper.cpp vero gira solo
se la variabile WHISPER_CLI punta al programma (e WHISPER_TEST_MODEL a un modello).
"""

import array
import asyncio
import json
import math
import os
import stat
import sys
import threading
import time
import wave
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "whatsapp_mcp"))

from wamcp.browser import BrowserWhatsApp  # noqa: E402
from wamcp.config import Config, load_config  # noqa: E402
from wamcp.server import build_mcp, fill_voices  # noqa: E402
from wamcp.transcribe import Transcriber, fmt_secs, split_wav, voice_handle  # noqa: E402


def make_wav(path: Path, seconds: float, rate: int = 16000, silences=()) -> Path:
    """Tono a 440 Hz con pause di silenzio (secondi) nei punti indicati."""
    n = int(seconds * rate)
    quiet = {int(t * rate) + k for t in silences for k in range(-int(0.2 * rate), int(0.2 * rate))}
    data = array.array("h", (0 if i in quiet else int(8000 * math.sin(i * 2 * math.pi * 440 / rate))
                             for i in range(n)))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(data.tobytes())
    return path


def fake_whisper(tmp_path: Path, body: str) -> str:
    script = tmp_path / "whisper-cli"
    script.write_text(f"#!/bin/sh\n{body}\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


# lo script finto stampa la durata del pezzo ricevuto (dall'header wav: dimensione dati)
COUNTING = 'f=""; while [ $# -gt 0 ]; do [ "$1" = "-f" ] && f="$2"; shift; done; ' \
           'echo "pezzo di $(( ($(wc -c < "$f") - 44) / 32000 )) secondi"'


def make(tmp_path, fetch, body=COUNTING, **kw) -> Transcriber:
    (tmp_path / "whisper").mkdir(exist_ok=True)
    (tmp_path / "whisper" / "ggml-base.bin").write_bytes(b"modello")  # niente download
    return Transcriber(tmp_path, "base", fetch_audio=fetch, whisper_bin=fake_whisper(tmp_path, body), **kw)


def wav_fetch(tmp_path, seconds, **kw):
    data = make_wav(tmp_path / f"in{seconds}.wav", seconds, **kw).read_bytes()
    calls = []

    def fetch(chat, key):
        calls.append(key)
        return data, "audio/wav"
    fetch.calls = calls
    return fetch


def test_fmt_and_handle():
    assert fmt_secs(5) == "0:05" and fmt_secs(83) == "1:23"
    assert voice_handle("abc") == voice_handle("abc") and voice_handle("abc") != voice_handle("abd")


def test_split_wav_cuts_near_silence(tmp_path):
    wav = make_wav(tmp_path / "a.wav", 25, silences=(9.0, 19.5))
    parts = split_wav(wav, tmp_path, 10)
    assert len(parts) in (2, 3)
    assert abs(parts[0][1] - 9.0) < 0.3, "il primo taglio va nella pausa a 9 s"
    assert parts[-1][1] == pytest.approx(25, abs=0.01)
    assert sum(e - s for s, e, _ in parts) == pytest.approx(25, abs=0.01)
    assert split_wav(make_wav(tmp_path / "b.wav", 12), tmp_path, 10)[0][1] == pytest.approx(12, abs=0.01)


def test_first_piece_then_continue(tmp_path):
    fetch = wav_fetch(tmp_path, 25)
    slow = COUNTING.replace("echo", "sleep 0.5; echo")
    tr = make(tmp_path, fetch, body=slow)
    h = voice_handle("k1")
    v = tr.request([("c", "k1", 25)], wait=10)[h]
    assert v.parts and v.parts[0][2] == "pezzo di 10 secondi"
    v = tr.wait_more(h, 1, 10)
    assert len(v.parts) >= 2
    while not v.done:
        v = tr.wait_more(h, len(v.parts), 10)
    assert v.text().count("pezzo di") == len(v.parts) and v.heard() == pytest.approx(25, abs=0.01)
    tr.request([("c", "k1", 25)], wait=1)
    assert fetch.calls == ["k1"], "il secondo giro deve usare la memoria"


def test_too_long_is_skipped(tmp_path):
    tr = make(tmp_path, wav_fetch(tmp_path, 2), max_seconds=60)
    assert tr.request([("c", "lungo", 61)], wait=1) == {}


def test_slow_start_returns_without_waiting(tmp_path):
    gate = threading.Event()
    data = make_wav(tmp_path / "x.wav", 2).read_bytes()

    def fetch(chat, key):
        gate.wait(10)
        return data, "audio/wav"

    tr = make(tmp_path, fetch)
    t0 = time.monotonic()
    v = tr.request([("c", "lento", 2)], wait=0.3)[voice_handle("lento")]
    assert not v.parts and time.monotonic() - t0 < 2
    gate.set()
    v = tr.wait_more(voice_handle("lento"), 0, 10)
    while not v.done:
        v = tr.wait_more(voice_handle("lento"), len(v.parts), 10)
    assert v.text() == "pezzo di 2 secondi"


def test_failure_reported_and_not_retried_at_once(tmp_path):
    calls = []

    def fetch(chat, key):
        calls.append(key)
        raise RuntimeError("audio scaduto")

    tr = make(tmp_path, fetch)
    v = tr.request([("c", "rotto", 5)], wait=10)[voice_handle("rotto")]
    assert v.done and "audio scaduto" in v.error
    tr.request([("c", "rotto", 5)], wait=1)
    assert calls == ["rotto"]


def test_whisper_error(tmp_path):
    tr = make(tmp_path, wav_fetch(tmp_path, 2), body='echo "modello rotto" >&2; exit 3')
    v = tr.request([("c", "x", 2)], wait=10)[voice_handle("x")]
    assert "modello rotto" in v.error


def test_blank_audio_placeholder(tmp_path):
    tr = make(tmp_path, wav_fetch(tmp_path, 2), body='echo "[BLANK_AUDIO]"')
    v = tr.request([("c", "muto", 2)], wait=10)[voice_handle("muto")]
    v = tr.wait_more(voice_handle("muto"), len(v.parts), 10)
    assert v.done and v.text() == ""


class FakeSource:
    def __init__(self, tr):
        self.transcriber = tr
        self.transcriber_available = True


def row(key, secs=7, text="[messaggio vocale 0:07]"):
    return {"chat_jid": "39333@s.whatsapp.net", "chat_name": "Mario", "ts": 1, "from_me": False,
            "sender": "39333@s.whatsapp.net", "sender_name": "Mario", "text": text,
            "voice": {"key": key, "secs": secs}}


def test_fill_voices(tmp_path):
    tr = make(tmp_path, wav_fetch(tmp_path, 7), body='echo "ciao a tutti"', max_seconds=60)
    plain = {**row("t"), "text": "ciao", "voice": None}
    out = fill_voices(FakeSource(tr), [plain, row("v1"), row("lungo", secs=300)], wait=10)
    assert out[0]["text"] == "ciao"
    assert out[1]["text"] == "[messaggio vocale 0:07] Trascrizione automatica: ciao a tutti"
    assert "troppo lungo" in out[2]["text"]
    again = fill_voices(FakeSource(tr), [row("v1")], wait=0)  # ricerca: solo quanto è pronto
    assert again[0]["voice"] is None and "ciao a tutti" in again[0]["text"]
    assert fill_voices(FakeSource(tr), again, wait=10) == again
    assert fill_voices(object(), [row("v1")]) == [row("v1")]
    off = type("Off", (), {"transcriber": None, "transcriber_available": True})()
    assert "spenta" in fill_voices(off, [row("v1")])[0]["text"]


def call_tool(mcp, name, **args) -> str:
    res = asyncio.run(mcp.call_tool(name, args))
    blocks = res[0] if isinstance(res, tuple) else getattr(res, "content", res)
    return "".join(getattr(b, "text", "") for b in blocks)


class ToolSource(FakeSource):
    def __init__(self, tr):
        super().__init__(tr)
        self.msgs = [row("lungo25", secs=25, text="[messaggio vocale 0:25]")]

    def chats(self):
        return [{"jid": "39333@s.whatsapp.net", "name": "Mario", "is_group": False, "last_ts": 1,
                 "unread": 0, "archived": False, "known": True}]

    def chat_messages(self, jid, days, min_count=0):
        return {"msgs": [dict(m) for m in self.msgs], "oldest": 0, "complete": True}

    def unread(self, per_chat):
        return []


class NoSend:
    def send(self, to, text):
        raise AssertionError

    def status(self):
        return {"connected": True}


def test_listen_voice_tool_reads_pieces_in_order(tmp_path):
    slow = COUNTING.replace("echo", "sleep 0.4; echo")
    tr = make(tmp_path, wav_fetch(tmp_path, 25), body=slow)
    mcp = build_mcp(Config(data_dir=tmp_path, mcp_token="x" * 30), ToolSource(tr), NoSend())
    out = call_tool(mcp, "list_messages", chat="Mario")
    assert "Trascrizione automatica (fino a 0:10, continua): pezzo di 10 secondi" in out
    handle = voice_handle("lungo25")
    assert f'"id": "{handle}"' in out and '"pezzi_letti": 1' in out
    texts, read = [], 1
    for _ in range(5):
        res = call_tool(mcp, "listen_voice", vocale_id=handle, pezzi_letti=read)
        assert "Vocale 0:" in res
        texts.append(res)
        if "Fine del vocale" in res:
            break
        read = int(res.rsplit("pezzi_letti=", 1)[1].rstrip(". \n"))
    assert "Fine del vocale" in texts[-1]
    # senza listen_voice: rileggendo la chat la trascrizione va avanti fino alla fine
    tr2 = make(tmp_path / "b", wav_fetch(tmp_path, 25), body=slow) if (tmp_path / "b").mkdir() is None else None
    src2 = ToolSource(tr2)
    mcp2 = build_mcp(Config(data_dir=tmp_path / "b", mcp_token="x" * 30), src2, NoSend())
    outs = [call_tool(mcp2, "list_messages", chat="Mario") for _ in range(4)]
    assert "continua" in outs[0] and "Trascrizione automatica: pezzo di" in outs[-1]
    assert "sconosciuto" in call_tool(mcp, "listen_voice", vocale_id="vnulla")


def test_to_row_voice_has_key_and_duration():
    r = BrowserWhatsApp.to_row({"id": "2", "chat": "39333@c.us", "t": 1, "type": "ptt", "body": "",
                                "key": "false_39333@c.us_2", "secs": 83, "audio": True})
    assert r["text"] == "[messaggio vocale 1:23]"
    assert r["voice"] == {"key": "false_39333@c.us_2", "secs": 83}
    assert BrowserWhatsApp.to_row({"id": "3", "chat": "39333@c.us", "t": 1, "type": "chat",
                                   "body": "x"})["voice"] is None


def test_voice_options(tmp_path):
    opts = tmp_path / "options.json"
    opts.write_text(json.dumps({"mcp_token": "x" * 30, "voice_transcription": True, "whisper_model": "small-q5_1",
                                "whisper_threads": 99, "voice_language": "en", "voice_max_seconds": 5}))
    cfg = load_config({}, opts)
    assert cfg.voice_transcription and cfg.whisper_model == "small-q5_1"
    assert cfg.whisper_threads == 32 and cfg.voice_language == "en" and cfg.voice_max_seconds == 10
    assert load_config({}, tmp_path / "nessuno.json").voice_transcription is False


@pytest.mark.skipif(not os.environ.get("WHISPER_CLI"), reason="whisper-cli vero non disponibile")
def test_real_whisper_cli(tmp_path):
    """Con whisper.cpp vero: WHISPER_CLI=/percorso/whisper-cli WHISPER_TEST_MODEL=... WHISPER_TEST_AUDIO=..."""
    audio = Path(os.environ["WHISPER_TEST_AUDIO"]).read_bytes()
    tr = Transcriber(tmp_path, "base", whisper_bin=os.environ["WHISPER_CLI"], fetch_audio=lambda c, k: (audio, ""))
    (tmp_path / "whisper").mkdir()
    os.symlink(os.environ["WHISPER_TEST_MODEL"], tmp_path / "whisper" / "ggml-base.bin")
    v = tr.request([("c", "vero", 11)], wait=300)[voice_handle("vero")]
    while not v.done:
        v = tr.wait_more(voice_handle("vero"), len(v.parts), 300)
    assert not v.error, v.error


def test_whisper_prompt_has_vocabulary_names_and_previous_piece(tmp_path):
    """whisper riceve come contesto le parole attese, i nomi e la fine del pezzo precedente."""
    log_file = tmp_path / "prompts.txt"
    body = ('p=""; while [ $# -gt 0 ]; do [ "$1" = "--prompt" ] && p="$2"; shift; done; '
            f'echo "$p" >> {log_file}; echo "frase"')
    tr = make(tmp_path, wav_fetch(tmp_path, 25), body=body, vocabulary="Grok, MCP")
    h = voice_handle("p1")
    v = tr.request([("c", "p1", 25, "Momina")], wait=10)[h]
    while not v.done:
        v = tr.wait_more(h, len(v.parts), 10)
    prompts = log_file.read_text().splitlines()
    assert len(prompts) == len(v.parts) >= 2
    assert prompts[0] == "Grok, MCP. Momina"
    assert prompts[1] == "Grok, MCP. Momina. frase"


def test_transcript_tells_assistant_to_fix_errors(tmp_path):
    tr = make(tmp_path, wav_fetch(tmp_path, 7), body='echo "un messo giuvocale con groc"')
    out = fill_voices(FakeSource(tr), [row("n1")], wait=10)[0]
    assert "correggendo le parole capite male" in out["voice_meta"]["nota"]
    mcp = build_mcp(Config(data_dir=tmp_path, mcp_token="x" * 30), FakeSource(tr), NoSend())
    assert "ricostruisci il messaggio" in (mcp.instructions or "")

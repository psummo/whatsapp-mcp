"""Trascrizione locale dei messaggi vocali con whisper.cpp (whisper-cli).

- Solo su richiesta: un vocale viene trascritto quando uno strumento lo mostra.
- Un vocale alla volta, in un thread a parte: chi chiede aspetta al massimo
  `wait` secondi, poi riceve "trascrizione in corso" e il lavoro continua.
- Le trascrizioni restano solo in memoria (si perdono al riavvio). L'audio
  passa da file temporanei cancellati subito dopo.
- Il modello (ggml-<nome>.bin) viene scaricato da Hugging Face al primo uso
  in <data_dir>/whisper/.
"""

from __future__ import annotations

import logging
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
from collections import OrderedDict
from pathlib import Path
from typing import Callable

log = logging.getLogger("wamcp.voice")

MODEL_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-{name}.bin"
# Modelli multilingua (quelli ".en" non capiscono l'italiano), dal più leggero al più preciso.
MODELS = (
    "tiny", "tiny-q5_1", "tiny-q8_0",
    "base", "base-q5_1", "base-q8_0",
    "small", "small-q5_1", "small-q8_0",
    "medium", "medium-q5_0", "medium-q8_0",
    "large-v3-turbo", "large-v3-turbo-q5_0", "large-v3-turbo-q8_0",
    "large-v3", "large-v3-q5_0",
)
CACHE_SIZE = 500
RETRY_AFTER = 600  # secondi prima di riprovare un vocale non riuscito

# fetch_audio(chat_jid, msg_id) -> (byte audio, mimetype) oppure None
FetchAudio = Callable[[str, str], "tuple[bytes, str] | None"]


def fmt_secs(secs: int) -> str:
    secs = max(0, int(secs or 0))
    return f"{secs // 60}:{secs % 60:02d}"


class Transcriber:
    def __init__(self, data_dir: Path, model: str, language: str = "it", threads: int = 4,
                 max_seconds: int = 120, fetch_audio: FetchAudio | None = None,
                 whisper_bin: str = "whisper-cli"):
        self.model = model if model in MODELS else "base"
        self.language = language or "auto"
        self.threads = threads
        self.max_seconds = max_seconds
        self.fetch_audio = fetch_audio
        self.whisper_bin = shutil.which(whisper_bin) or whisper_bin
        self.model_dir = Path(data_dir) / "whisper"
        self._cache: OrderedDict[str, str] = OrderedDict()
        self._pending: dict[str, threading.Event] = {}
        self._failed: dict[str, tuple[float, str]] = {}  # msg_id -> (quando, errore): riprova dopo RETRY_AFTER
        self._lock = threading.Lock()
        self._dl_lock = threading.Lock()
        self._queue: queue.Queue = queue.Queue()
        threading.Thread(target=self._worker, name="whisper", daemon=True).start()

    # ------------------------------------------------------------ interfaccia

    def cached(self, key: str) -> str | None:
        with self._lock:
            return self._cache.get(key)

    def transcribe_many(self, items: list[tuple[str, str, int]], wait: float) -> dict[str, str]:
        """items: (chat_jid, msg_id, secondi). Restituisce {msg_id: testo} di quelli pronti entro `wait`."""
        events = []
        for chat, msg_id, secs in items:
            if secs and secs > self.max_seconds:
                log.info("Vocale di %s non trascritto: supera voice_max_seconds (%d s)", fmt_secs(secs), self.max_seconds)
                continue
            with self._lock:
                if msg_id in self._cache:
                    continue
                fail = self._failed.get(msg_id)
                if fail and time.time() - fail[0] < RETRY_AFTER:
                    continue
                ev = self._pending.get(msg_id)
                if ev is None:
                    ev = self._pending[msg_id] = threading.Event()
                    self._queue.put((chat, msg_id))
            events.append(ev)
        log.debug("Vocali da trascrivere: %d (in coda o in corso: %d)", len(items), len(events))
        deadline = time.monotonic() + max(0.0, wait)
        for ev in events:
            ev.wait(max(0.0, deadline - time.monotonic()))
        out = {}
        with self._lock:
            for _, m, _ in items:
                if m in self._cache:
                    out[m] = self._cache[m]
                elif m in self._failed and m not in self._pending:
                    out[m] = f"(trascrizione non riuscita: {self._failed[m][1]})"
        return out

    # ----------------------------------------------------------------- lavoro

    def _worker(self) -> None:
        while True:
            chat, msg_id = self._queue.get()
            text, error = "", ""
            try:
                text = self._transcribe(chat, msg_id)
            except Exception as e:  # noqa: BLE001
                error = str(e)[:200] or e.__class__.__name__
                log.warning("Trascrizione non riuscita: %s", error)
            with self._lock:
                if error:
                    self._failed[msg_id] = (time.time(), error)
                else:
                    self._failed.pop(msg_id, None)
                    self._cache[msg_id] = text
                    while len(self._cache) > CACHE_SIZE:
                        self._cache.popitem(last=False)
                ev = self._pending.pop(msg_id, None)
            if ev:
                ev.set()

    def _transcribe(self, chat: str, msg_id: str) -> str:
        if not self.fetch_audio:
            raise RuntimeError("download dell'audio non disponibile")
        model = self.ensure_model()
        got = self.fetch_audio(chat, msg_id)
        if not got:
            raise RuntimeError("audio non scaricabile da WhatsApp Web")
        data, mime = got
        t0 = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="wamcp-voice-") as tmp:
            src = Path(tmp) / "audio"
            src.write_bytes(data)
            wav = self._to_wav(src, mime, Path(tmp) / "audio.wav")
            text = self.run_whisper(model, wav)
        log.info("Vocale trascritto con %s in %.1f s (%d caratteri)", self.model, time.monotonic() - t0, len(text))
        return text or "(nessuna parola riconosciuta)"

    def _to_wav(self, src: Path, mime: str, dst: Path) -> Path:
        """WhatsApp registra i vocali in ogg/opus, che whisper-cli non legge: li converte in wav 16 kHz."""
        head = src.read_bytes()[:4]
        if head == b"RIFF" or head[:3] == b"ID3" or (mime or "").startswith(("audio/mpeg", "audio/wav")):
            return src  # wav e mp3 li legge direttamente whisper-cli
        if head == b"OggS" and shutil.which("opusdec"):
            cmd = ["opusdec", "--quiet", "--rate", "16000", str(src), str(dst)]
        elif shutil.which("ffmpeg"):
            cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(src),
                   "-ar", "16000", "-ac", "1", str(dst)]
        else:
            raise RuntimeError(f"formato audio non supportato ({mime or 'sconosciuto'})")
        subprocess.run(cmd, check=True, capture_output=True, timeout=120)
        return dst

    def run_whisper(self, model: Path, wav: Path) -> str:
        cmd = [self.whisper_bin, "-m", str(model), "-f", str(wav), "-l", self.language,
               "-t", str(self.threads), "-nt", "-np"]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        if res.returncode != 0:
            raise RuntimeError(f"whisper-cli: {(res.stderr or '').strip()[-300:]}")
        return " ".join(line.strip() for line in res.stdout.splitlines() if line.strip())

    def ensure_model(self) -> Path:
        path = self.model_dir / f"ggml-{self.model}.bin"
        if path.exists() and path.stat().st_size > 0:
            return path
        with self._dl_lock:  # un download alla volta
            if path.exists() and path.stat().st_size > 0:
                return path
            self.model_dir.mkdir(parents=True, exist_ok=True)
            # tieni solo il modello in uso: i file sono grandi
            for old in self.model_dir.glob("ggml-*.bin*"):
                old.unlink(missing_ok=True)
            part = path.with_suffix(".bin.part")
            url = MODEL_URL.format(name=self.model)
            log.info("Scarico il modello di trascrizione %s da %s ...", self.model, url)
            t0 = time.monotonic()
            with urllib.request.urlopen(url, timeout=60) as r, open(part, "wb") as f:
                shutil.copyfileobj(r, f, length=1 << 20)
            os.replace(part, path)
            log.info("Modello %s scaricato (%.0f MB in %.0f s)", self.model,
                     path.stat().st_size / 1e6, time.monotonic() - t0)
        return path

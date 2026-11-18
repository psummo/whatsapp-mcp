"""Trascrizione locale dei messaggi vocali con whisper.cpp (whisper-cli), a pezzi.

- Solo su richiesta: un vocale viene trascritto quando uno strumento lo mostra.
- L'audio viene diviso in pezzi da circa CHUNK_SECONDS secondi (tagliando nei punti
  di silenzio vicini) e trascritto un pezzo alla volta: il primo arriva subito
  all'assistente, i successivi si leggono man mano (strumento listen_voice).
- Un vocale alla volta, in un thread a parte. Le trascrizioni restano solo in
  memoria; l'audio passa da file temporanei cancellati subito dopo.
- Il modello (ggml-<nome>.bin) viene scaricato da Hugging Face al primo uso
  in <data_dir>/whisper/.
"""

from __future__ import annotations

import array
import hashlib
import logging
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import wave
from collections import OrderedDict
from dataclasses import dataclass, field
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
CACHE_SIZE = 300
RETRY_AFTER = 600  # secondi prima di riprovare un vocale non riuscito
CHUNK_SECONDS = 10
CUT_WINDOW = 2.0  # cerca il punto più silenzioso entro ±2 s dal taglio

# fetch_audio(chat_jid, msg_key) -> (byte audio, mimetype)
FetchAudio = Callable[[str, str], "tuple[bytes, str]"]


def fmt_secs(secs: float) -> str:
    secs = max(0, int(round(secs or 0)))
    return f"{secs // 60}:{secs % 60:02d}"


def voice_handle(key: str) -> str:
    """Id corto e stabile di un vocale, da dare all'assistente."""
    return "v" + hashlib.sha1(key.encode()).hexdigest()[:8]


@dataclass
class Voice:
    chat: str
    key: str
    secs: int = 0
    parts: list[tuple[float, float, str]] = field(default_factory=list)  # (inizio, fine, testo)
    done: bool = False
    error: str = ""
    failed_at: float = 0.0
    queued: bool = False
    hint: str = ""  # nomi utili a whisper (mittente, chat)

    def text(self, start: int = 0) -> str:
        return " ".join(t for _, _, t in self.parts[start:] if t).strip()

    def heard(self) -> float:
        return self.parts[-1][1] if self.parts else 0.0


class Transcriber:
    def __init__(self, data_dir: Path, model: str, language: str = "it", threads: int = 4,
                 max_seconds: int = 120, fetch_audio: FetchAudio | None = None,
                 whisper_bin: str = "whisper-cli", chunk_seconds: float = CHUNK_SECONDS,
                 vocabulary: str = ""):
        self.model = model if model in MODELS else "base"
        self.language = language or "auto"
        self.threads = threads
        self.max_seconds = max_seconds
        self.chunk_seconds = chunk_seconds
        self.vocabulary = vocabulary.strip()
        self.fetch_audio = fetch_audio
        self.whisper_bin = shutil.which(whisper_bin) or whisper_bin
        self.model_dir = Path(data_dir) / "whisper"
        self._voices: OrderedDict[str, Voice] = OrderedDict()  # handle -> Voice
        self._cond = threading.Condition()
        self._dl_lock = threading.Lock()
        self._queue: queue.Queue = queue.Queue()
        threading.Thread(target=self._worker, name="whisper", daemon=True).start()

    # ------------------------------------------------------------ interfaccia

    def get(self, handle: str) -> Voice | None:
        with self._cond:
            return self._voices.get(handle)

    def request(self, items: list[tuple], wait: float) -> dict[str, Voice]:
        """items: (chat_jid, msg_key, secondi[, nomi]). Mette in coda quelli da trascrivere e aspetta
        al massimo `wait` secondi che ognuno abbia almeno il primo pezzo (o sia finito).
        Restituisce {handle: Voice} (i troppo lunghi sono esclusi)."""
        handles = []
        with self._cond:
            for chat, key, secs, *rest in items:
                if secs and secs > self.max_seconds:
                    log.info("Vocale di %s non trascritto: supera voice_max_seconds (%d s)",
                             fmt_secs(secs), self.max_seconds)
                    continue
                h = voice_handle(key)
                v = self._voices.get(h)
                if v is None:
                    v = self._voices[h] = Voice(chat, key, secs, hint=(rest[0] if rest else "") or "")
                    while len(self._voices) > CACHE_SIZE:
                        self._voices.popitem(last=False)
                if v.error and not v.queued and time.time() - v.failed_at >= RETRY_AFTER:
                    v.error, v.done, v.parts = "", False, []
                if not v.done and not v.queued:
                    v.queued = True
                    self._queue.put(h)
                handles.append(h)
            log.debug("Vocali richiesti: %d", len(handles))
            deadline = time.monotonic() + max(0.0, wait)
            # Rileggere un vocale già iniziato porta avanti la trascrizione (utile se l'assistente
            # non usa listen_voice): aspetta un pezzo in più rispetto a quelli già pronti.
            start = {h: len(self._voices[h].parts) for h in handles}
            ready = lambda: all(self._voices[h].done or len(self._voices[h].parts) > start[h]  # noqa: E731
                                for h in handles)
            while handles and not ready():
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._cond.wait(left)
            return {h: self._voices[h] for h in handles}

    def wait_more(self, handle: str, have: int, wait: float) -> Voice | None:
        """Aspetta (max `wait` s) che il vocale abbia più di `have` pezzi o sia finito."""
        with self._cond:
            v = self._voices.get(handle)
            if v is None:
                return None
            if v.error and not v.queued and time.time() - v.failed_at >= RETRY_AFTER:
                v.queued, v.done, v.error, v.parts = True, False, "", []
                self._queue.put(handle)
            deadline = time.monotonic() + max(0.0, wait)
            while not v.done and len(v.parts) <= have:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._cond.wait(left)
            return v

    # ----------------------------------------------------------------- lavoro

    def _worker(self) -> None:
        while True:
            h = self._queue.get()
            with self._cond:
                v = self._voices.get(h)
            if v is None:
                continue
            try:
                self._transcribe(v)
            except Exception as e:  # noqa: BLE001
                with self._cond:
                    v.error = str(e)[:200] or e.__class__.__name__
                    v.failed_at = time.time()
                log.warning("Trascrizione non riuscita: %s", v.error)
            with self._cond:
                v.done, v.queued = True, False
                self._cond.notify_all()

    def _transcribe(self, v: Voice) -> None:
        if not self.fetch_audio:
            raise RuntimeError("download dell'audio non disponibile")
        model = self.ensure_model()
        data, mime = self.fetch_audio(v.chat, v.key)
        if not data:
            raise RuntimeError("audio vuoto")
        t0 = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="wamcp-voice-") as tmp:
            src = Path(tmp) / "audio"
            src.write_bytes(data)
            wav = self._to_wav(src, mime, Path(tmp) / "audio.wav")
            chunks = split_wav(wav, Path(tmp), self.chunk_seconds)
            for i, (start, end, path) in enumerate(chunks):
                text = self.run_whisper(model, path, self.prompt_for(v))
                with self._cond:
                    v.parts.append((start, end, text))
                    if i == len(chunks) - 1:
                        v.done = True  # insieme all'ultimo pezzo: niente "continua" su un vocale finito
                    self._cond.notify_all()
                log.debug("Vocale: pezzo %d/%d (%s-%s) pronto", i + 1, len(chunks), fmt_secs(start), fmt_secs(end))
        log.info("Vocale di %s trascritto con %s in %.1f s (%d pezzi)", fmt_secs(v.heard()), self.model,
                 time.monotonic() - t0, len(v.parts))

    def _to_wav(self, src: Path, mime: str, dst: Path) -> Path:
        """Converte in wav 16 kHz (i vocali di WhatsApp sono ogg/opus, che whisper-cli non legge)."""
        head = src.read_bytes()[:4]
        if head == b"RIFF":
            return src
        if head == b"OggS" and shutil.which("opusdec"):
            cmd = ["opusdec", "--quiet", "--rate", "16000", str(src), str(dst)]
        elif shutil.which("ffmpeg"):
            cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(src),
                   "-ar", "16000", "-ac", "1", str(dst)]
        else:
            raise RuntimeError(f"formato audio non supportato ({mime or 'sconosciuto'})")
        subprocess.run(cmd, check=True, capture_output=True, timeout=120)
        return dst

    def prompt_for(self, v: Voice) -> str:
        """Contesto per whisper: parole attese (vocabolario, nomi) e la fine del pezzo precedente,
        così riconosce meglio nomi e termini e mantiene il filo tra i pezzi."""
        bits = [b for b in (self.vocabulary, v.hint) if b]
        prev = v.text()[-200:]
        if prev:
            bits.append(prev)
        return ". ".join(bits)[-600:]

    def run_whisper(self, model: Path, wav: Path, prompt: str = "") -> str:
        cmd = [self.whisper_bin, "-m", str(model), "-f", str(wav), "-l", self.language,
               "-t", str(self.threads), "-nt", "-np"]
        if prompt:
            cmd += ["--prompt", prompt]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        if res.returncode != 0:
            raise RuntimeError(f"whisper-cli: {(res.stderr or '').strip()[-300:]}")
        text = " ".join(line.strip() for line in res.stdout.splitlines() if line.strip())
        # whisper scrive questi segnaposto sui pezzi senza parlato
        return "" if text.strip("[]() .").lower() in ("", "blank_audio", "silenzio", "musica", "music") else text

    def ensure_model(self) -> Path:
        path = self.model_dir / f"ggml-{self.model}.bin"
        if path.exists() and path.stat().st_size > 0:
            return path
        with self._dl_lock:  # un download alla volta
            if path.exists() and path.stat().st_size > 0:
                return path
            self.model_dir.mkdir(parents=True, exist_ok=True)
            for old in self.model_dir.glob("ggml-*.bin*"):  # tieni solo il modello in uso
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


def split_wav(wav: Path, out_dir: Path, chunk_seconds: float) -> list[tuple[float, float, Path]]:
    """Divide un wav in pezzi di circa chunk_seconds, tagliando nel punto più silenzioso
    vicino a ogni confine. Restituisce [(inizio_s, fine_s, file)]."""
    with wave.open(str(wav), "rb") as w:
        rate, ch, width, n = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
        frames = w.readframes(n)
    total = n / rate if rate else 0
    if width != 2 or total <= chunk_seconds * 1.5:
        return [(0.0, total, wav)]
    samples = array.array("h", frames)
    if sys.byteorder == "big":
        samples.byteswap()
    step = max(1, int(rate * 0.02))  # finestre da 20 ms

    def energy(frame: int) -> int:
        a, b = frame * ch, min(len(samples), (frame + step) * ch)
        return sum(abs(x) for x in samples[a:b:ch])

    cuts, pos = [0], 0
    while (n - pos) / rate > chunk_seconds * 1.5:
        target = pos + int(rate * chunk_seconds)
        lo = max(pos + rate, target - int(rate * CUT_WINDOW))
        hi = min(n - rate, target + int(rate * CUT_WINDOW))
        best = target
        if hi > lo:
            cand = [(energy(f), f) for f in range(lo, hi, step)]
            floor = min(e for e, _ in cand)
            # tra le finestre (quasi) silenziose come la migliore, la più vicina al taglio previsto
            best = min((f for e, f in cand if e <= floor * 1.15 + step), key=lambda f: abs(f - target))
        cuts.append(best)
        pos = best
    cuts.append(n)
    out = []
    for i in range(len(cuts) - 1):
        a, b = cuts[i], cuts[i + 1]
        path = out_dir / f"pezzo{i:03d}.wav"
        with wave.open(str(path), "wb") as o:
            o.setnchannels(ch)
            o.setsampwidth(width)
            o.setframerate(rate)
            o.writeframes(frames[a * ch * width:b * ch * width])
        out.append((a / rate, b / rate, path))
    return out

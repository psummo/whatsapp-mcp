"""Configurazione da variabili d'ambiente o da /data/options.json (add-on HA)."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

HA_OPTIONS = Path("/data/options.json")
BROWSER_ENGINES = ("chromium", "firefox", "webkit")

# chiave interna -> variabile d'ambiente
_ENV = {
    "mcp_token": "MCP_TOKEN",
    "phone_number": "PHONE_NUMBER",
    "send_enabled": "SEND_ENABLED",
    "allowed_recipients": "ALLOWED_RECIPIENTS",
    "auto_allow_recent": "AUTO_ALLOW_RECENT",
    "auto_allow_recent_groups": "AUTO_ALLOW_RECENT_GROUPS",
    "browser_engine": "BROWSER_ENGINE",
    "light_browser": "LIGHT_BROWSER",
    "browser_idle_minutes": "BROWSER_IDLE_MINUTES",
    "voice_transcription": "VOICE_TRANSCRIPTION",
    "whisper_model": "WHISPER_MODEL",
    "whisper_threads": "WHISPER_THREADS",
    "voice_language": "VOICE_LANGUAGE",
    "voice_max_seconds": "VOICE_MAX_SECONDS",
    "voice_vocabulary": "VOICE_VOCABULARY",
    "max_sends_per_hour": "MAX_SENDS_PER_HOUR",
    "retention_days": "RETENTION_DAYS",
    "max_messages_per_chat": "MAX_MESSAGES_PER_CHAT",
    "data_dir": "DATA_DIR",
    "port": "PORT",
    "log_level": "LOG_LEVEL",
}


def only_digits(value: str) -> str:
    return re.sub(r"\D", "", value or "")


def normalize_recipient(value: str) -> str:
    """Numero (anche con + e spazi) o JID -> JID WhatsApp in minuscolo."""
    value = (value or "").strip()
    if not value:
        return ""
    if "@" in value:
        value = value.lower()
        # WhatsApp Web usa @c.us per gli utenti, whatsmeow @s.whatsapp.net
        return value[:-5] + "@s.whatsapp.net" if value.endswith("@c.us") else value
    digits = only_digits(value)
    return f"{digits}@s.whatsapp.net" if digits else ""


@dataclass(frozen=True)
class Config:
    backend: str = "neonize"  # neonize | browser
    mcp_token: str = ""
    phone_number: str = ""
    send_enabled: bool = True
    allowed_recipients: frozenset[str] = field(default_factory=frozenset)
    auto_allow_recent: int = 10  # ultime N chat singole con contatti in rubrica; 0 = spento
    auto_allow_recent_groups: int = 0  # ultimi N gruppi in cui si può scrivere; 0 = spento
    max_sends_per_hour: int = 5
    browser_engine: str = "chromium"  # chromium | firefox | webkit (solo motore browser)
    light_browser: bool = True  # Chromium alleggerito (niente immagini, meno memoria)
    browser_idle_minutes: int = 0  # chiude WhatsApp Web dopo N minuti senza richieste; 0 = mai
    # Trascrizione locale dei vocali con whisper.cpp (solo motore browser)
    voice_transcription: bool = False
    whisper_model: str = "base"
    whisper_threads: int = 4
    voice_language: str = "it"  # codice lingua di whisper, oppure "auto"
    voice_max_seconds: int = 120  # vocali più lunghi non vengono trascritti
    voice_vocabulary: str = "Grok, Claude, MCP, WhatsApp, Home Assistant, Tesla"  # parole attese da whisper
    retention_days: int = 7
    max_messages_per_chat: int = 300
    draft_ttl_seconds: int = 300
    data_dir: Path = Path("./data")
    host: str = "0.0.0.0"
    port: int = 8099
    log_level: str = "INFO"

    @property
    def messages_db(self) -> Path:
        return self.data_dir / "messages.db"

    @property
    def session_db(self) -> Path:
        return self.data_dir / "session.db"


def _to_bool(v) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on", "si", "sì")


def _to_int(v, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return default


def _to_list(v) -> list[str]:
    if isinstance(v, (list, tuple)):
        return [str(x) for x in v]
    return [x for x in str(v or "").split(",")]


def load_config(env: dict[str, str] | None = None, options_file: Path = HA_OPTIONS) -> Config:
    env = os.environ if env is None else env
    raw: dict = {}
    if options_file.exists():  # add-on Home Assistant
        raw.update(json.loads(options_file.read_text()))
        raw.setdefault("data_dir", str(options_file.parent))
    for key, var in _ENV.items():
        if env.get(var, "").strip():
            raw[key] = env[var].strip()

    d = Config()
    backend = str(raw.get("backend") or env.get("WA_BACKEND", "") or d.backend).strip().lower()
    return Config(
        backend=backend if backend in ("neonize", "browser") else d.backend,
        mcp_token=str(raw.get("mcp_token", "")).strip(),
        phone_number=only_digits(str(raw.get("phone_number", ""))),
        send_enabled=_to_bool(raw.get("send_enabled", d.send_enabled)),
        allowed_recipients=frozenset(
            r for r in (normalize_recipient(x) for x in _to_list(raw.get("allowed_recipients"))) if r
        ),
        auto_allow_recent=_to_int(raw.get("auto_allow_recent"), d.auto_allow_recent, 0, 50),
        auto_allow_recent_groups=_to_int(raw.get("auto_allow_recent_groups"), d.auto_allow_recent_groups, 0, 50),
        browser_engine=(engine if (engine := str(raw.get("browser_engine") or d.browser_engine).strip().lower())
                        in BROWSER_ENGINES else d.browser_engine),
        light_browser=_to_bool(raw.get("light_browser", d.light_browser)),
        browser_idle_minutes=_to_int(raw.get("browser_idle_minutes"), d.browser_idle_minutes, 0, 1440),
        voice_transcription=_to_bool(raw.get("voice_transcription", d.voice_transcription)),
        whisper_model=str(raw.get("whisper_model") or d.whisper_model).strip().lower(),
        whisper_threads=_to_int(raw.get("whisper_threads"), d.whisper_threads, 1, 32),
        voice_language=(re.sub(r"[^a-z]", "", str(raw.get("voice_language") or d.voice_language).lower())
                        or d.voice_language),
        voice_max_seconds=_to_int(raw.get("voice_max_seconds"), d.voice_max_seconds, 10, 3600),
        voice_vocabulary=str(raw.get("voice_vocabulary", d.voice_vocabulary) or "")[:300],
        max_sends_per_hour=_to_int(raw.get("max_sends_per_hour"), d.max_sends_per_hour, 0, 60),
        retention_days=_to_int(raw.get("retention_days"), d.retention_days, 1, 90),
        max_messages_per_chat=_to_int(raw.get("max_messages_per_chat"), d.max_messages_per_chat, 10, 5000),
        data_dir=Path(raw.get("data_dir", d.data_dir)),
        port=_to_int(raw.get("port"), d.port, 1, 65535),
        log_level=str(raw.get("log_level", d.log_level)).upper(),
    )

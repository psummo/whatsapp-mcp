"""Avvio: whatsapp-mcp (oppure python -m wamcp)."""

from __future__ import annotations

import shutil
import logging
import sys
import threading

import uvicorn

from .config import load_config
from .server import build_app
from .source import StoreSource
from .store import Store
from .wa import WhatsApp


def _retention_loop(store: Store, days: int, log: logging.Logger) -> None:
    stop = threading.Event()
    while True:
        removed = store.purge_older_than(days)
        if removed:
            log.info("Retention: eliminati %d messaggi più vecchi di %d giorni", removed, days)
        stop.wait(3600)


def main() -> None:
    cfg = load_config()
    logging.basicConfig(
        level=getattr(logging, cfg.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    log = logging.getLogger("wamcp")
    # Il server è senza sessioni: questa riga comparirebbe a ogni richiesta.
    logging.getLogger("mcp.server.streamable_http").setLevel(logging.WARNING)

    if len(cfg.mcp_token) < 24:
        sys.exit("MCP_TOKEN mancante o troppo corto (minimo 24 caratteri casuali).")
    if (cfg.send_enabled and not cfg.allowed_recipients
            and cfg.auto_allow_recent <= 0 and cfg.auto_allow_recent_groups <= 0):
        log.warning("Nessun destinatario consentito: l'invio è di fatto disattivato.")

    if cfg.backend == "browser":
        from .browser import BrowserWhatsApp

        # Legge dal vivo da WhatsApp Web: nessun archivio di messaggi.
        wa = BrowserWhatsApp(cfg)
        source = wa
        log.info("Motore WhatsApp: browser (lettura dal vivo, nessun messaggio salvato)")
    else:
        store = Store(cfg.messages_db, cfg.max_messages_per_chat)
        wa = WhatsApp(cfg, store)
        source = StoreSource(store)
        threading.Thread(target=_retention_loop, args=(store, cfg.retention_days, log), daemon=True).start()
        log.info("Motore WhatsApp: neonize (archivio %d giorni)", cfg.retention_days)
    wa.start()

    if cfg.backend == "browser":
        if not cfg.voice_transcription:
            log.info("Trascrizione dei vocali: spenta (opzione voice_transcription)")
        elif not shutil.which("whisper-cli"):
            log.warning("Trascrizione dei vocali attiva ma whisper-cli non è installato: ricostruisci l'add-on")
        else:
            log.info("Trascrizione dei vocali: attiva (modello %s, %d thread, lingua %s, max %d s)",
                     cfg.whisper_model, cfg.whisper_threads, cfg.voice_language, cfg.voice_max_seconds)

    log.info(
        "Server MCP su %s:%d/mcp, destinatari in lista: %d, contatti recenti automatici: %d, "
        "gruppi recenti automatici: %d",
        cfg.host, cfg.port, len(cfg.allowed_recipients), cfg.auto_allow_recent, cfg.auto_allow_recent_groups,
    )
    uvicorn.run(build_app(cfg, source, wa), host=cfg.host, port=cfg.port, log_level="warning")


if __name__ == "__main__":
    main()

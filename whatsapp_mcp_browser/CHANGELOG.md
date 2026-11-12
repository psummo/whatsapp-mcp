# Changelog

## 0.3.0

- Lettura dal vivo da WhatsApp Web: nessun messaggio salvato.
- `unread_messages`: non letti senza segnarli come letti.
- `search_messages` su una chat, storico caricato a richiesta (fino a
  365 giorni), risultati a pagine e filtro `only_lists`.
- Invio anche ai gruppi.
- Opzioni `retention_days` e `max_messages_per_chat` rimosse (non servono).
- Dockerfile: installa `libatomic1`, necessaria a Playwright su ARM (Raspberry).

## 0.2.0

- Prima versione del motore browser: WhatsApp Web in Chromium headless
  guidato da Playwright, stesso server MCP e stesse regole di sicurezza
  dell'add-on normale.

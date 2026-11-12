"""Sorgente dei messaggi per il motore neonize: l'archivio SQLite.

Il motore browser non usa questa classe: legge dal vivo da WhatsApp Web e
offre gli stessi metodi (chats, unread, chat_messages).
"""

from __future__ import annotations

import time

from .store import Store


class StoreSource:
    def __init__(self, store: Store):
        self.store = store

    def chats(self) -> list[dict]:
        return [
            {"jid": r["jid"], "name": r["name"] or "", "is_group": bool(r["is_group"]),
             "last_ts": int(r["last_ts"] or 0), "unread": 0, "archived": False,
             # senza rubrica: "noto" = l'utente ha scritto almeno un messaggio in quella chat
             "known": any(m["from_me"] for m in self.store.messages(r["jid"], 300))}
            for r in self.store.all_chats()
        ]

    def unread(self, per_chat: int = 10) -> None:
        return None  # whatsmeow non conosce lo stato di lettura del telefono

    def received(self, hours: int, limit: int = 50) -> list[dict]:
        return [dict(r) for r in self.store.received_since(int(time.time()) - hours * 3600, limit)]

    def chat_messages(self, jid: str, days: int, min_count: int = 0) -> dict | None:
        row = self.store.chat(jid)
        if not row:
            return None
        rows = [dict(r, chat_name=row["name"]) for r in self.store.messages(jid, 5000)]
        if min_count:
            rows = rows[-min_count:]
        else:
            cutoff = int(time.time()) - days * 86400
            rows = [r for r in rows if r["ts"] >= cutoff]
        return {"msgs": rows, "oldest": rows[0]["ts"] if rows else 0, "complete": True}

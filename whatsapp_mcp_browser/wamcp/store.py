"""Archivio SQLite dei messaggi di testo, con limiti per chat e retention."""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS chats (
    jid      TEXT PRIMARY KEY,
    name     TEXT NOT NULL DEFAULT '',
    is_group INTEGER NOT NULL DEFAULT 0,
    last_ts  INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS messages (
    id          TEXT NOT NULL,
    chat_jid    TEXT NOT NULL,
    sender      TEXT NOT NULL DEFAULT '',
    sender_name TEXT NOT NULL DEFAULT '',
    ts          INTEGER NOT NULL,
    from_me     INTEGER NOT NULL DEFAULT 0,
    text        TEXT NOT NULL,
    PRIMARY KEY (chat_jid, id)
);
CREATE INDEX IF NOT EXISTS idx_messages_chat_ts ON messages(chat_jid, ts);
CREATE INDEX IF NOT EXISTS idx_messages_ts ON messages(ts);
"""


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


class Store:
    def __init__(self, path: Path, max_per_chat: int = 300):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.max_per_chat = max_per_chat
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, timeout=10)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    # ------------------------------------------------------------ scrittura

    def upsert_chat(self, jid: str, name: str = "", is_group: bool = False, ts: int = 0) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT INTO chats (jid, name, is_group, last_ts) VALUES (?, ?, ?, ?)
                   ON CONFLICT(jid) DO UPDATE SET
                     name = CASE WHEN excluded.name <> '' THEN excluded.name ELSE chats.name END,
                     last_ts = MAX(chats.last_ts, excluded.last_ts)""",
                (jid, name or "", int(is_group), int(ts)),
            )

    def save_message(
        self,
        *,
        chat_jid: str,
        msg_id: str,
        text: str,
        ts: int,
        from_me: bool,
        sender: str = "",
        sender_name: str = "",
        chat_name: str = "",
        is_group: bool = False,
    ) -> None:
        if not text or not msg_id:
            return
        self.upsert_chat(chat_jid, chat_name, is_group, ts)
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT OR IGNORE INTO messages
                   (id, chat_jid, sender, sender_name, ts, from_me, text)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (msg_id, chat_jid, sender, sender_name, int(ts), int(from_me), text),
            )
            self._conn.execute(
                """DELETE FROM messages WHERE chat_jid = ? AND rowid NOT IN (
                     SELECT rowid FROM messages WHERE chat_jid = ? ORDER BY ts DESC LIMIT ?)""",
                (chat_jid, chat_jid, self.max_per_chat),
            )

    def purge_older_than(self, days: int) -> int:
        cutoff = int(time.time()) - days * 86400
        with self._lock, self._conn:
            return self._conn.execute("DELETE FROM messages WHERE ts < ?", (cutoff,)).rowcount

    # -------------------------------------------------------------- lettura

    def _all(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def chat(self, jid: str) -> sqlite3.Row | None:
        rows = self._all("SELECT * FROM chats WHERE jid = ?", (jid,))
        return rows[0] if rows else None

    def chats_by_name(self, name: str, limit: int = 6) -> list[sqlite3.Row]:
        return self._all(
            "SELECT * FROM chats WHERE name LIKE ? ESCAPE '\\' ORDER BY last_ts DESC LIMIT ?",
            (_like(name), limit),
        )

    def all_chats(self) -> list[sqlite3.Row]:
        return self._all("SELECT * FROM chats ORDER BY last_ts DESC")

    def recent_chats(self, limit: int) -> list[sqlite3.Row]:
        return self._all("SELECT * FROM chats WHERE last_ts > 0 ORDER BY last_ts DESC LIMIT ?", (limit,))

    def messages(self, chat_jid: str, limit: int, only_received: bool = False) -> list[sqlite3.Row]:
        sql = "SELECT * FROM messages WHERE chat_jid = ?" + (" AND from_me = 0" if only_received else "")
        rows = self._all(sql + " ORDER BY ts DESC LIMIT ?", (chat_jid, limit))
        return list(reversed(rows))

    def received_since(self, since: int, limit: int) -> list[sqlite3.Row]:
        rows = self._all(
            """SELECT m.*, c.name AS chat_name FROM messages m LEFT JOIN chats c ON c.jid = m.chat_jid
               WHERE m.ts >= ? AND m.from_me = 0 ORDER BY m.ts DESC LIMIT ?""",
            (since, limit),
        )
        return list(reversed(rows))

    def search(self, query: str, limit: int, chat_jid: str | None = None) -> list[sqlite3.Row]:
        sql = """SELECT m.*, c.name AS chat_name FROM messages m LEFT JOIN chats c ON c.jid = m.chat_jid
                 WHERE m.text LIKE ? ESCAPE '\\'"""
        params: list = [_like(query)]
        if chat_jid:
            sql += " AND m.chat_jid = ?"
            params.append(chat_jid)
        return self._all(sql + " ORDER BY m.ts DESC LIMIT ?", (*params, limit))

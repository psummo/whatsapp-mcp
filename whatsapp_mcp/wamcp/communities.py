"""Comunità di WhatsApp: un contenitore (nascosto), una bacheca e dei sottogruppi.

Il contenitore e la bacheca hanno lo stesso nome della comunità e spesso c'è anche
un sottogruppo con lo stesso nome (magari in maiuscolo). Per l'assistente la comunità
è una sola chat: il suo nome indica il sottogruppo principale, l'unico dove scrivere
quando l'utente nomina la comunità. La bacheca si usa solo se l'utente la chiede.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class Community:
    jid: str  # id del contenitore
    name: str
    subs: list[dict] = field(default_factory=list)  # sottogruppi, bacheca compresa
    bacheca: dict | None = None

    @property
    def writable(self) -> list[dict]:
        return [s for s in self.subs if not s.get("bacheca") and not s.get("announce")]

    @property
    def main(self) -> dict | None:
        """Sottogruppo principale: quello scrivibile con lo stesso nome della comunità
        (maiuscole indifferenti), altrimenti l'unico scrivibile."""
        key = self.name.casefold()
        same = [s for s in self.writable if s["name"].casefold() == key]
        if len(same) == 1:
            return same[0]
        return self.writable[0] if len(self.writable) == 1 else None


def build(chats: list[dict]) -> dict[str, Community]:
    """{id contenitore: Community} dalle chat (campi community_root, community, bacheca)."""
    roots = {c["jid"]: c for c in chats if c.get("community_root")}
    out: dict[str, Community] = {}
    for c in chats:
        root = c.get("community")
        if not root:
            continue
        com = out.get(root)
        if com is None:
            name = roots[root]["name"] if root in roots else ""
            com = out[root] = Community(root, name)
        com.subs.append(c)
        if c.get("bacheca"):
            com.bacheca = c
    for com in out.values():
        if not com.name:  # contenitore non visibile: la bacheca porta il nome della comunità
            com.name = (com.bacheca or com.subs[0])["name"]
    return out


def of_chat(coms: dict[str, Community], jid: str) -> Community | None:
    for com in coms.values():
        if any(s["jid"] == jid for s in com.subs):
            return com
    return None


def display_name(coms: dict[str, Community], chat: dict) -> str:
    """Nome da mostrare all'assistente: la comunità per il sottogruppo principale,
    'Bacheca di X' per la bacheca, 'Sottogruppo (comunità X)' per gli altri."""
    name = chat.get("name") or chat.get("jid", "")
    com = of_chat(coms, chat.get("jid", ""))
    if com is None:
        return name
    if chat.get("bacheca"):
        return f"Bacheca di {com.name}"
    main = com.main
    if main is not None and main["jid"] == chat["jid"]:
        return com.name
    return f"{name} (comunità {com.name})"


_BACHECA = re.compile(r"\bbacheca\b(\s+(di|della|del|dei|delle)\b)?", re.IGNORECASE)


def resolve(coms: dict[str, Community], query: str) -> tuple[dict | None, list[dict], bool]:
    """Nome detto dall'utente -> (chat, candidati, trovata). trovata=False: non è una
    comunità, si cerca tra le chat normali."""
    q = query.strip()
    wants_bacheca = bool(_BACHECA.search(q))
    key = re.sub(r"\s+", " ", _BACHECA.sub(" ", q)).strip().casefold()
    if not key:
        return None, [], False
    matches = [c for c in coms.values() if c.name.casefold() == key]
    if not matches:
        part = [c for c in coms.values() if key in c.name.casefold()]
        # "tesla puglia" -> la comunità, solo se non è il nome di un suo sottogruppo diverso
        if len(part) == 1 and not any(key == s["name"].casefold() for s in part[0].subs):
            matches = part
    if len(matches) != 1:
        return None, [], False
    com = matches[0]
    if wants_bacheca:
        return (com.bacheca, [], True) if com.bacheca else (None, [], True)
    if com.main is not None:
        return com.main, [], True
    return None, com.writable, True

"""Comunità di WhatsApp: un contenitore (nascosto), una bacheca e dei sottogruppi.

Il contenitore e la bacheca hanno lo stesso nome della comunità e spesso c'è anche
un sottogruppo con lo stesso nome (magari in maiuscolo). Per l'assistente la comunità
è una sola chat: il suo nome indica il sottogruppo principale, l'unico dove scrivere
quando l'utente nomina la comunità. La bacheca si usa solo se l'utente la chiede.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


def writable_group(chat: dict) -> bool:
    """Gruppo in cui si può scrivere: niente contenitori di comunità, bacheche o gruppi
    dove scrivono solo gli admin."""
    return (bool(chat.get("is_group")) and not chat.get("community_root")
            and not chat.get("bacheca") and not chat.get("announce"))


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


def labels(coms: dict[str, Community], chats: list[dict]) -> dict[str, str]:
    """{jid: nome da mostrare}. Il gruppo principale prende il nome della comunità, la
    bacheca diventa "Bacheca di X"; gli altri sottogruppi tengono il loro nome, e solo se
    quel nome è ripetuto in un'altra chat si aggiunge "(comunità X)"."""
    base: dict[str, str] = {}
    owner: dict[str, Community] = {}
    for com in coms.values():
        main = com.main
        for s in com.subs:
            owner[s["jid"]] = com
            if s.get("bacheca"):
                base[s["jid"]] = f"Bacheca di {com.name}"
            elif main is not None and s["jid"] == main["jid"]:
                base[s["jid"]] = com.name
    for c in chats:
        if not c.get("community_root"):
            base.setdefault(c["jid"], c.get("name") or c["jid"])
    count: dict[str, int] = {}
    for name in base.values():
        count[name.casefold()] = count.get(name.casefold(), 0) + 1
    out = {}
    for jid, name in base.items():
        com = owner.get(jid)
        dup = count[name.casefold()] > 1
        out[jid] = f"{name} (comunità {com.name})" if dup and com and name != com.name else name
    return out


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

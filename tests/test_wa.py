"""Test della conversione degli eventi neonize, con oggetti finti (neonize non serve)."""

import sys
import time
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "whatsapp_mcp"))

from wamcp.config import Config  # noqa: E402
from wamcp.store import Store  # noqa: E402
from wamcp.wa import WhatsApp, extract_text  # noqa: E402


class Msg(NS):
    """Imita un messaggio protobuf: HasField vale per i sotto-messaggi presenti."""

    def HasField(self, name):  # noqa: N802
        if name not in type(self).__dict__ and name not in self.__dict__:
            raise ValueError(name)
        return getattr(self, name) is not None


def jid(user, server):
    return NS(User=user, Server=server, Device=0)


def test_extract_text():
    assert extract_text(Msg(conversation="ciao")) == "ciao"
    assert extract_text(Msg(conversation="", extendedTextMessage=NS(text="link"))) == "link"
    assert extract_text(Msg(conversation="", audioMessage=NS())) == "[messaggio vocale]"
    inner = Msg(conversation="segreto")
    assert extract_text(Msg(conversation="", ephemeralMessage=NS(message=inner))) == "segreto"


def test_lid_chat_is_mapped_to_phone(tmp_path):
    cfg = Config(data_dir=tmp_path)
    store = Store(cfg.messages_db)
    wa = WhatsApp(cfg, store)
    wa._client = NS()  # nessun contatto: usa il pushname
    event = NS(
        Info=NS(
            ID="m1", Pushname="Mario", Timestamp=int(time.time() * 1000),
            MessageSource=NS(Chat=jid("123456", "lid"), Sender=jid("123456", "lid"),
                             SenderAlt=jid("393331112222", "s.whatsapp.net"),
                             IsFromMe=False, IsGroup=False),
        ),
        Message=Msg(conversation="ciao"),
    )
    wa._store_event(event)
    row = store.chat("393331112222@s.whatsapp.net")
    assert row is not None and row["name"] == "Mario"
    msgs = store.messages(row["jid"], 10)
    assert msgs[0]["text"] == "ciao" and msgs[0]["ts"] < 10**11  # millisecondi normalizzati

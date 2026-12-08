from __future__ import annotations

from lemma.adapters.agy import AgyAdapter
from lemma.adapters.base import Adapter
from lemma.adapters.claude import ClaudeAdapter
from lemma.adapters.codex import CodexAdapter
from lemma.adapters.cursor import CursorAdapter

_ADAPTERS = {"claude": ClaudeAdapter, "codex": CodexAdapter, "agy": AgyAdapter,
             "cursor": CursorAdapter}


def get_adapter(cli: str) -> Adapter:
    try:
        return _ADAPTERS[cli]()
    except KeyError:
        raise ValueError("unknown cli: %r" % cli)

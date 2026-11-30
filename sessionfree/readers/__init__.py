"""Reader implementations, one module per agent."""

from .base import Reader, SessionInfo
from .claude import ClaudeReader
from .codex import CodexReader
from .dsh import DshReader
from .hermes import HermesReader
from .openclaw import OpenClawReader
from .pi import PiReader

READERS = {
    "claude": ClaudeReader,
    "codex": CodexReader,
    "dsh": DshReader,
    "hermes": HermesReader,
    "openclaw": OpenClawReader,
    "pi": PiReader,
}


def get_reader(name: str) -> Reader:
    if name not in READERS:
        raise KeyError(
            f"unknown agent {name!r}; available: {', '.join(sorted(READERS))}"
        )
    return READERS[name]()

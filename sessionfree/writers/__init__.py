"""Writer implementations, one module per agent."""

from .base import InstallResult, RenderedFile, Writer
from .claude import ClaudeWriter
from .codex import CodexWriter
from .dsh import DshWriter
from .hermes import HermesWriter
from .json import JsonWriter
from .openclaw import OpenClawWriter
from .pi import PiWriter

WRITERS = {
    "claude": ClaudeWriter,
    "codex": CodexWriter,
    "dsh": DshWriter,
    "hermes": HermesWriter,
    "json": JsonWriter,
    "openclaw": OpenClawWriter,
    "pi": PiWriter,
}


def get_writer(name: str) -> Writer:
    if name not in WRITERS:
        raise KeyError(
            f"unknown agent {name!r}; available: {', '.join(sorted(WRITERS))}"
        )
    return WRITERS[name]()

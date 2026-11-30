"""sessionfree - cross-agent session history converter.

Reads session history of one AI coding agent and converts it, verbatim,
into the session format of another agent so the conversation can be resumed
in the target tool.

Supported agents: claude-code, codex, dsh, hermes, openclaw, pi
"""

__version__ = "0.1.0"

AGENTS = ("claude", "codex", "dsh", "hermes", "openclaw", "pi")

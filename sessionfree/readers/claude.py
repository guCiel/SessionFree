"""Reader for Claude Code sessions.

Location: ``~/.claude/projects/<cwd-with-dashes>/<session-id>.jsonl``
Format:   JSONL; entries typed ``user`` / ``assistant`` / ``system`` / ...
          User entries carry ``message.content`` (string or blocks incl.
          ``tool_result``); assistant entries carry content blocks incl.
          ``tool_use`` / ``thinking``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

from ..common import parse_timestamp
from ..model import Block, Message, Session
from .base import Reader, SessionInfo

CLAUDE_HOME = Path.home() / ".claude"
PROJECTS_DIR = CLAUDE_HOME / "projects"


class ClaudeReader(Reader):
    name = "claude"

    def _project_files(self) -> List[Path]:
        if not PROJECTS_DIR.is_dir():
            return []
        return sorted(PROJECTS_DIR.glob("*/" + "*.jsonl"))

    def discover(self) -> List[SessionInfo]:
        out: List[SessionInfo] = []
        for path in self._project_files():
            cwd = ""
            created = None
            updated = None
            msg_count = 0
            title = ""
            for rec in self._iter(path):
                ts = parse_timestamp(rec.get("timestamp"))
                if ts:
                    updated = ts if updated is None else max(updated, ts)
                if rec.get("type") == "user":
                    if not cwd:
                        cwd = rec.get("cwd") or ""
                        created = ts
                    if not title:
                        title = self._entry_text(rec) or ""
                    msg_count += 1
                elif rec.get("type") == "assistant":
                    msg_count += 1
            out.append(
                SessionInfo(
                    id=path.stem,
                    title=title[:80],
                    cwd=cwd,
                    created=created,
                    updated=updated,
                    message_count=msg_count,
                    file=str(path),
                )
            )
        return out

    @staticmethod
    def _iter(path: Path):
        from ..common import iter_jsonl

        yield from iter_jsonl(path)

    @staticmethod
    def _entry_text(rec: Dict) -> str:
        msg = rec.get("message") or {}
        content = msg.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return " ".join(
                b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"
            )
        return ""

    def read(self, session_id: str) -> Session:
        path = self._locate(session_id)
        if path is None:
            raise FileNotFoundError(f"claude session {session_id!r} not found")
        return self.read_path(path, session_id)

    def read_path(self, path, session_id: Optional[str] = None) -> Session:
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"claude session file not found: {path}")
        sid = session_id or path.stem
        messages: List[Message] = []
        cwd = ""
        created = None
        for rec in self._iter(path):
            rtype = rec.get("type")
            if rtype == "user":
                m = self._message_from_entry(rec)
                if m:
                    messages.append(m)
                    if not cwd:
                        cwd = rec.get("cwd") or ""
                    created = parse_timestamp(rec.get("timestamp"))
            elif rtype == "assistant":
                m = self._message_from_entry(rec)
                if m:
                    messages.append(m)
            elif rtype == "system":
                text = self._entry_text(rec)
                if text and rec.get("subtype") in ("system", "init"):
                    messages.append(Message(role="system", raw_text=text))
        # tool results are stored as user entries; the role column stays
        # truthful for other consumers
        session = Session(
            id=sid,
            cwd=cwd or "",
            created_at=created or 0.0,
            updated_at=(messages[-1].timestamp if messages else 0.0) or 0.0,
            title="",
            source=self.name,
            source_file=str(path),
            messages=messages,
            extra={"version": self._version(path)},
        )
        first_user = next((m for m in messages if m.role == "user"), None)
        if first_user:
            session.title = first_user.text()[:80]
        return session

    @staticmethod
    def _version(path: Path) -> str:
        for rec in iter(ClaudeReader._iter(path)):
            v = rec.get("version")
            if v:
                return v
        return ""

    @staticmethod
    def _message_from_entry(rec: Dict) -> Optional[Message]:
        rtype = rec.get("type")
        msg = rec.get("message") or {}
        content = msg.get("content")
        blocks: List[Block] = []
        reasoning_parts: List[str] = []
        tool_call_id = None
        tool_name = None
        tool_calls = None
        if isinstance(content, str):
            blocks = [Block(type="text", text=content)]
        elif isinstance(content, list):
            for b in content:
                if not isinstance(b, dict):
                    continue
                bt = b.get("type")
                if bt == "tool_result":
                    tool_call_id = b.get("tool_use_id") or tool_call_id
                    tool_name = b.get("tool_name")
                    blocks.append(Block.from_dict(b))
                elif bt == "tool_use":
                    tool_calls = tool_calls or []
                    tool_calls.append(
                        {
                            "id": b.get("id"),
                            "type": "function",
                            "function": {"name": b.get("name"), "arguments": b.get("input")},
                        }
                    )
                    blocks.append(Block.from_dict(b))
                elif bt in ("thinking", "reasoning"):
                    blocks.append(Block.from_dict(b))
                    txt = b.get("thinking") or b.get("text") or ""
                    if isinstance(txt, str):
                        reasoning_parts.append(txt)
                else:
                    blocks.append(Block.from_dict(b))
        if rtype == "user" and content and isinstance(content, list) and any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in content
        ):
            role = "tool"
        else:
            role = "user" if rtype == "user" else "assistant"
        if rtype not in ("user", "assistant"):
            return None
        usage = msg.get("usage")
        m = Message(
            role=role,
            content=blocks,
            tool_calls=tool_calls,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            timestamp=parse_timestamp(rec.get("timestamp")),
            reasoning="\n".join(reasoning_parts) or None,
            model=(msg.get("model") or "").strip() or None,
            usage=usage if isinstance(usage, dict) else None,
            stop_reason=msg.get("stop_reason"),
            id=rec.get("uuid"),
            extra={
                k: v
                for k, v in rec.items()
                if k not in ("type", "message", "uuid", "timestamp", "sessionId", "cwd", "version")
            },
        )
        return m

    def _locate(self, session_id: str) -> Optional[Path]:
        for path in self._project_files():
            if path.stem == session_id:
                return path
        return None

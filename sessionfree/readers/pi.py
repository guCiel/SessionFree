"""Reader for pi sessions.

Location: ``~/.pi/agent/sessions/<cwd-with-dashes>/<ts>_<session-id>.jsonl``
Format:   JSONL of events (``session`` header, ``model_change``, ``message``).
          Message blocks: ``text`` / ``thinking`` / ``toolCall``; tool results
          use role ``toolResult`` with ``toolCallId`` / ``toolName``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

from ..common import parse_timestamp
from ..model import Block, Message, Session
from .base import Reader, SessionInfo

PI_HOME = Path.home() / ".pi"
SESSIONS_DIR = PI_HOME / "agent" / "sessions"


class PiReader(Reader):
    name = "pi"

    def _session_files(self) -> List[Path]:
        if not SESSIONS_DIR.is_dir():
            return []
        return sorted(SESSIONS_DIR.glob("*/" + "*.jsonl"))

    @staticmethod
    def _iter(path: Path):
        from ..common import iter_jsonl

        yield from iter_jsonl(path)

    def discover(self) -> List[SessionInfo]:
        out: List[SessionInfo] = []
        for path in self._session_files():
            sid = ""
            cwd = ""
            created = updated = None
            msg_count = 0
            model = ""
            title = ""
            for ev in self._iter(path):
                t = ev.get("type")
                ts = parse_timestamp(ev.get("timestamp"))
                if ts:
                    updated = max(updated or 0, ts)
                if t == "session":
                    sid = ev.get("id") or ""
                    cwd = ev.get("cwd") or ""
                    created = ts
                elif t == "model_change":
                    model = ev.get("modelId") or model
                elif t == "message":
                    m = ev.get("message") or {}
                    if isinstance(m, dict) and m.get("role"):
                        msg_count += 1
                        if not title and m.get("role") == "user":
                            title = self._message_text(m)
            out.append(
                SessionInfo(
                    id=sid or path.stem.rsplit("_", 1)[-1],
                    title=title[:80],
                    cwd=cwd,
                    created=created,
                    updated=updated,
                    message_count=msg_count,
                    model=model,
                    file=str(path),
                )
            )
        return out

    @staticmethod
    def _message_text(m: Dict) -> str:
        parts = []
        for b in m.get("content") or []:
            if isinstance(b, dict) and b.get("type") == "text":
                parts.append(str(b.get("text", "")))
        return " ".join(parts)

    def read(self, session_id: str) -> Session:
        path = self._locate(session_id)
        if path is None:
            raise FileNotFoundError(f"pi session {session_id!r} not found")
        return self.read_path(path, session_id)

    def read_path(self, path, session_id: Optional[str] = None) -> Session:
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"pi session file not found: {path}")
        sid = session_id or path.stem.rsplit("_", 1)[-1]
        messages: List[Message] = []
        cwd = ""
        created = updated = None
        model = ""
        prev_id = None
        for ev in self._iter(path):
            t = ev.get("type")
            ts = parse_timestamp(ev.get("timestamp"))
            if ts:
                updated = max(updated or 0, ts)
            if t == "session":
                cwd = ev.get("cwd") or ""
                created = ts
            elif t == "model_change":
                model = ev.get("modelId") or model
            elif t == "message":
                m = ev.get("message") or {}
                if not isinstance(m, dict) or not m.get("role"):
                    continue
                messages.append(self._message(m, ts, ev, model))
        session = Session(
            id=sid,
            cwd=cwd or "",
            created_at=created or 0.0,
            updated_at=updated or 0.0,
            title="",
            model=model,
            source=self.name,
            source_file=str(path),
            messages=messages,
        )
        first_user = next((m for m in messages if m.role == "user"), None)
        if first_user:
            session.title = first_user.text()[:80]
        return session

    @staticmethod
    def _message(m: Dict, ts: Optional[float], ev: Dict, model: str) -> Message:
        role = m.get("role")
        if role == "toolResult":
            role = "tool"
        content = m.get("content") or []
        blocks: List[Block] = []
        reasoning_parts: List[str] = []
        tool_calls = None
        tool_call_id = m.get("toolCallId")
        tool_name = m.get("toolName")
        for b in content:
            if not isinstance(b, dict):
                continue
            bt = b.get("type")
            if bt == "text":
                blocks.append(Block.from_dict(b))
            elif bt == "thinking":
                blocks.append(Block.from_dict(b))
                txt = b.get("thinking") or ""
                if isinstance(txt, str):
                    reasoning_parts.append(txt)
            elif bt == "toolCall":
                tool_calls = tool_calls or []
                tool_calls.append(
                    {
                        "id": b.get("id"),
                        "type": "function",
                        "function": {"name": b.get("name"), "arguments": b.get("arguments")},
                    }
                )
                blocks.append(
                    Block(type="tool_use", id=b.get("id"), name=b.get("name"),
                          arguments=b.get("arguments"), raw=dict(b))
                )
            else:
                blocks.append(Block.from_dict(b))
        return Message(
            role=role,
            content=blocks,
            tool_calls=tool_calls,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            timestamp=ts,
            reasoning="\n".join(reasoning_parts) or None,
            model=(m.get("model") or model) or None,
            usage=m.get("usage") if isinstance(m.get("usage"), dict) else None,
            stop_reason=m.get("stopReason"),
            id=ev.get("id"),
            extra={
                "provider": m.get("provider"),
                "isError": m.get("isError"),
                "parentId": ev.get("parentId"),
                "responseId": m.get("responseId"),
            },
        )

    def _locate(self, session_id: str) -> Optional[Path]:
        for path in self._session_files():
            if path.stem.endswith("_" + session_id):
                return path
        return None

"""Reader for DeepSeek Harness (dsh) sessions.

Location: ``~/.dsh/sessions/<cwd-with-dashes>/<session-id>/session.v3.jsonl.zstd``
Format:   zstd-compressed JSONL of typed events (``session`` header,
          ``agent/inbox/spliced``, ``user/message``, ``system/message``,
          ``assistant/message``, ``turn/start``, ...). A plain-JSON summary
          cache lives in ``~/.dsh/storages/session_projcache/sessions/``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

from ..common import parse_timestamp, zstd_decompress
from ..model import Block, Message, Session
from .base import Reader, SessionInfo

DSH_HOME = Path.home() / ".dsh"
SESSIONS_DIR = DSH_HOME / "sessions"


class DshReader(Reader):
    name = "dsh"

    def _session_files(self) -> List[Path]:
        if not SESSIONS_DIR.is_dir():
            return []
        return sorted(SESSIONS_DIR.glob("*/" + "*" + "/session.v3.jsonl.zstd"))

    def _iter_events(self, path: Path):
        raw = zstd_decompress(path.read_bytes())
        import json

        for line in raw.decode("utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue

    def _header(self, path: Path) -> Dict:
        for ev in self._iter_events(path):
            if ev.get("type") == "session":
                return ev
        return {}

    def discover(self) -> List[SessionInfo]:
        out: List[SessionInfo] = []
        for path in self._session_files():
            header = self._header(path)
            sid = header.get("id") or path.parent.name
            cwd = header.get("cwd") or ""
            created = parse_timestamp(header.get("createdAt"))
            msg_count = 0
            updated = created
            title = ""
            for ev in self._iter_events(path):
                ts = parse_timestamp(ev.get("time")) or parse_timestamp(ev.get("timestamp"))
                if ts:
                    updated = max(updated or 0, ts)
                t = ev.get("type")
                if t == "user/message":
                    msg_count += 1
                elif t == "assistant/message":
                    msg_count += 1
                elif t == "session/title":
                    data = ev.get("data") or {}
                    title = data.get("title") or title
            out.append(
                SessionInfo(
                    id=sid,
                    title=title[:80],
                    cwd=cwd,
                    created=created,
                    updated=updated,
                    message_count=msg_count,
                    file=str(path),
                )
            )
        return out

    def read(self, session_id: str) -> Session:
        path = self._locate(session_id)
        if path is None:
            raise FileNotFoundError(f"dsh session {session_id!r} not found")
        return self.read_path(path, session_id)

    def read_path(self, path, session_id: Optional[str] = None) -> Session:
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"dsh session file not found: {path}")
        header = self._header(path)
        sid = session_id or header.get("id") or path.parent.name
        messages: List[Message] = []
        seen_user_ids = set()
        title = ""
        model = ""
        system_prompt = ""
        created = parse_timestamp(header.get("createdAt"))
        updated = created
        event_types: List[str] = []
        for ev in self._iter_events(path):
            t = ev.get("type")
            if t not in event_types:
                event_types.append(t)
            ts = parse_timestamp(ev.get("time")) or parse_timestamp(ev.get("timestamp"))
            if ts:
                updated = max(updated or 0, ts)
            data = ev.get("data") or {}
            if t == "session/title":
                title = data.get("title") or title
            elif t == "model/selection":
                sel = data.get("selected") or data.get("model") or {}
                if isinstance(sel, dict):
                    model = sel.get("model") or sel.get("id") or model
                elif isinstance(sel, str):
                    model = sel
            elif t == "system/message":
                msg = data.get("message") or {}
                text = self._message_text(msg)
                if text and text != system_prompt:
                    system_prompt = text
                    messages.append(
                        Message(
                            role="system",
                            content=[Block(type="text", text=text)],
                            timestamp=ts,
                            id=msg.get("id"),
                            extra={"dsh_type": t, "seq": ev.get("seq")},
                        )
                    )
            elif t == "user/message":
                # user/message carries the message fields at the top level of
                # ``data`` (no nested ``message`` key), unlike assistant/system
                # messages which nest under ``data.message``.
                msg = data if data.get("role") or data.get("content") else {}
                mid = msg.get("id")
                if mid and mid in seen_user_ids:
                    continue
                if mid:
                    seen_user_ids.add(mid)
                # skip injected runtime-context snapshots (sandbox/approval policy)
                source = msg.get("source") or {}
                if source.get("kind") == "plugin":
                    continue
                messages.append(self._message_from_data(msg, ts, t, ev.get("seq"), model=model))
            elif t == "assistant/message":
                msg = data.get("message") or {}
                amodel = model
                src = data.get("source") or {}
                if isinstance(src, dict):
                    amodel = src.get("model") or amodel
                messages.append(self._message_from_data(msg, ts, t, ev.get("seq"), model=amodel))
            elif t == "assistant/attempt":
                stream = data.get("stream") or []
                # keep failure info on the last assistant message if any
                finish = next(
                    (c.get("chunk") for c in stream if isinstance(c, dict) and c.get("type") == "chunk"
                     and isinstance(c.get("chunk"), dict) and c.get("chunk", {}).get("type") == "finish"),
                    None,
                )
                if finish:
                    reason = finish.get("reason") or {}
                    if reason.get("kind") == "error" and messages:
                        messages[-1].extra.setdefault("dsh_error", reason.get("failure"))
        session = Session(
            id=sid,
            cwd=header.get("cwd") or "",
            created_at=created or 0.0,
            updated_at=updated or 0.0,
            title=title or "",
            model=model,
            system_prompt=system_prompt,
            source=self.name,
            source_file=str(path),
            messages=messages,
            extra={
                "agent_preset": header.get("agentPreset"),
                "is_seeded": header.get("isSeeded"),
                "delegation_depth": header.get("delegationDepth"),
                "event_types": event_types,
            },
        )
        return session

    @staticmethod
    def _message_text(msg: Dict) -> str:
        content = msg.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = []
            for b in content:
                if isinstance(b, dict):
                    if b.get("type") == "text":
                        parts.append(b.get("text", ""))
                    elif b.get("type") in ("reasoning", "thinking"):
                        pass
                    elif b.get("text"):
                        parts.append(str(b.get("text")))
            return "\n".join(parts)
        return ""

    @staticmethod
    def _message_from_data(msg: Dict, ts: Optional[float], etype: str, seq, model: str = "") -> Message:
        role = msg.get("role") or "user"
        content = msg.get("content")
        blocks: List[Block] = []
        reasoning_parts: List[str] = []
        tool_calls = None
        tool_call_id = None
        tool_name = None
        if isinstance(content, str):
            blocks = [Block(type="text", text=content)]
        elif isinstance(content, list):
            for b in content:
                if not isinstance(b, dict):
                    continue
                bt = b.get("type")
                if bt in ("text",):
                    blocks.append(Block.from_dict(b))
                elif bt in ("reasoning", "thinking"):
                    blocks.append(Block.from_dict(b))
                    txt = b.get("text") or b.get("thinking") or ""
                    if isinstance(txt, str):
                        reasoning_parts.append(txt)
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
            model=model or None,
            id=msg.get("id"),
            extra={"dsh_type": etype, "seq": seq, "source": msg.get("source")},
        )

    def _locate(self, session_id: str) -> Optional[Path]:
        for path in self._session_files():
            if path.parent.name == session_id:
                return path
        return None

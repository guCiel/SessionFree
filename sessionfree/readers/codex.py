"""Reader for OpenAI Codex CLI sessions.

Location: ``~/.codex/sessions/YYYY/MM/DD/rollout-<ts>-<uuid>.jsonl``
          (older: ``~/.codex/sessions/rollout-*.json``)
Format:   JSONL tagged records ``session_meta`` | ``turn_context`` |
          ``event_msg`` | ``response_item`` | ``compacted``.
          Titles come from ``~/.codex/session_index.jsonl``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional

from ..common import parse_timestamp
from ..model import Block, Message, Session
from .base import Reader, SessionInfo

CODEX_HOME = Path.home() / ".codex"
SESSIONS_DIR = CODEX_HOME / "sessions"
INDEX_FILE = CODEX_HOME / "session_index.jsonl"


class CodexReader(Reader):
    name = "codex"

    def _rollout_files(self) -> List[Path]:
        if not SESSIONS_DIR.is_dir():
            return []
        return sorted(SESSIONS_DIR.rglob("rollout-*.jsonl")) + sorted(
            SESSIONS_DIR.glob("rollout-*.json")
        )

    def _index(self) -> Dict[str, str]:
        out: Dict[str, str] = {}
        if INDEX_FILE.exists():
            from ..common import iter_jsonl

            for rec in iter_jsonl(INDEX_FILE):
                if rec.get("id"):
                    out[rec["id"]] = rec.get("thread_name") or ""
        return out

    @staticmethod
    def _iter(path: Path):
        from ..common import iter_jsonl

        if path.suffix == ".json":
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(data, dict):
                yield {"_legacy": True, "_doc": data}
                return
        yield from iter_jsonl(path)

    def discover(self) -> List[SessionInfo]:
        index = self._index()
        out: List[SessionInfo] = []
        for path in self._rollout_files():
            sid, cwd, created, updated, msg_count = self._scan(path)
            if not sid:
                continue
            out.append(
                SessionInfo(
                    id=sid,
                    title=index.get(sid, ""),
                    cwd=cwd or "",
                    created=created,
                    updated=updated,
                    message_count=msg_count,
                    file=str(path),
                )
            )
        return out

    def _scan(self, path: Path):
        sid = cwd = ""
        created = updated = None
        msg_count = 0
        for rec in self._iter(path):
            if rec.get("_legacy"):
                doc = rec["_doc"]
                sess = doc.get("session") or {}
                sid = sess.get("id") or doc.get("id") or ""
                cwd = sess.get("cwd") or ""
                created = parse_timestamp(sess.get("timestamp")) or parse_timestamp(doc.get("timestamp"))
                items = doc.get("items") or []
                msg_count = sum(1 for it in items if isinstance(it, dict) and it.get("role"))
                return sid, cwd, created, created, msg_count
            ts = parse_timestamp(rec.get("timestamp"))
            if ts:
                updated = max(updated or 0, ts)
            t = rec.get("type")
            payload = rec.get("payload") or {}
            if t == "session_meta":
                sid = payload.get("id") or payload.get("session_id") or ""
                cwd = payload.get("cwd") or ""
                created = parse_timestamp(payload.get("timestamp")) or ts
            elif t in ("event_msg", "response_item"):
                if payload.get("type") in ("user_message", "message"):
                    msg_count += 1
        return sid, cwd, created, updated, msg_count

    def read(self, session_id: str) -> Session:
        for path in self._rollout_files():
            sid, cwd, created, updated, _ = self._scan(path)
            if sid != session_id:
                continue
            return self.read_path(path, session_id)
        raise FileNotFoundError(f"codex session {session_id!r} not found")

    def read_path(self, path, session_id: Optional[str] = None) -> Session:
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"codex session file not found: {path}")
        sid, cwd, created, updated, _ = self._scan(path)
        sid = session_id or sid or path.stem
        messages: List[Message] = []
        title = self._index().get(sid, "")
        for rec in self._iter(path):
            if rec.get("_legacy"):
                doc = rec["_doc"]
                for it in doc.get("items") or []:
                    if isinstance(it, dict) and it.get("role"):
                        messages.append(self._legacy_message(it))
                break
            t = rec.get("type")
            payload = rec.get("payload") or {}
            if t == "event_msg":
                if payload.get("type") == "user_message":
                    text = payload.get("message") or ""
                    messages.append(
                        Message(
                            role="user",
                            content=[Block(type="text", text=str(text))],
                            timestamp=parse_timestamp(rec.get("timestamp")),
                            id=payload.get("event_id") or payload.get("id"),
                            extra={"codex": "event_msg"},
                        )
                    )
            elif t == "response_item":
                m = self._response_item(payload, parse_timestamp(rec.get("timestamp")))
                if m:
                    messages.append(m)
        index = self._index()
        return Session(
                id=sid,
                cwd=cwd or "",
                created_at=created or 0.0,
                updated_at=updated or 0.0,
                title=index.get(sid) or title or "",
                source=self.name,
                source_file=str(path),
                messages=messages,
                extra={"cli_version": self._cli_version(path)},
            )

    @staticmethod
    def _cli_version(path: Path) -> str:
        from ..common import iter_jsonl

        for rec in iter_jsonl(path):
            if rec.get("type") == "session_meta":
                return (rec.get("payload") or {}).get("cli_version") or ""
        return ""

    @staticmethod
    def _response_item(payload: Dict, ts: Optional[float]) -> Optional[Message]:
        ptype = payload.get("type")
        if ptype == "message":
            role = payload.get("role") or "assistant"
            content = payload.get("content") or []
            blocks: List[Block] = []
            for b in content:
                if not isinstance(b, dict):
                    continue
                bt = b.get("type")
                if bt in ("input_text", "output_text", "text"):
                    blocks.append(Block(type="text", text=str(b.get("text", ""))))
                else:
                    blocks.append(Block.from_dict(b))
            if not blocks:
                return None
            return Message(
                role=role if role in ("user", "assistant") else "assistant",
                content=blocks,
                timestamp=ts,
                id=payload.get("id"),
                model=payload.get("model"),
                extra={"codex": "response_item/message"},
            )
        if ptype == "function_call":
            return Message(
                role="assistant",
                content=[Block(type="tool_use", id=payload.get("call_id"), name=payload.get("name"),
                               arguments=payload.get("arguments"))],
                tool_calls=[{
                    "id": payload.get("call_id"),
                    "type": "function",
                    "function": {"name": payload.get("name"), "arguments": payload.get("arguments")},
                }],
                timestamp=ts,
                id=payload.get("id"),
                extra={"codex": "response_item/function_call"},
            )
        if ptype == "function_call_output":
            return Message(
                role="tool",
                content=[Block(type="tool_result", tool_use_id=payload.get("call_id"),
                               text=str(payload.get("output") or ""))],
                tool_call_id=payload.get("call_id"),
                timestamp=ts,
                id=payload.get("id"),
                extra={"codex": "response_item/function_call_output"},
            )
        return None

    @staticmethod
    def _legacy_message(it: Dict) -> Message:
        role = it.get("role")
        content = it.get("content")
        if isinstance(content, list):
            blocks = [Block.from_dict(b) for b in content if isinstance(b, dict)]
        else:
            blocks = [Block(type="text", text=str(content or ""))]
        if role == "user" and any(b.type == "tool_result" for b in blocks):
            role = "tool"
        return Message(
            role=role,
            content=blocks,
            timestamp=parse_timestamp(it.get("timestamp")),
            id=it.get("id"),
            extra={"codex": "legacy"},
        )

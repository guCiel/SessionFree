"""Reader for Hermes Agent sessions.

Location: ``~/.hermes/state.db`` (SQLite; also ``~/.hermes/profiles/*/state.db``)
Format:   ``sessions`` + ``messages`` tables. Message content is text,
          ``tool_calls`` is a JSON array, reasoning lives in
          ``reasoning_content``.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Dict, List, Optional

from ..common import parse_timestamp
from ..model import Block, Message, Session
from .base import Reader, SessionInfo

HERMES_HOME = Path.home() / ".hermes"
MAIN_DB = HERMES_HOME / "state.db"

_SESSION_COLS = [
    "id", "source", "user_id", "session_key", "chat_id", "chat_type", "thread_id",
    "display_name", "origin_json", "model", "system_prompt", "parent_session_id",
    "started_at", "ended_at", "end_reason", "message_count", "tool_call_count",
    "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens",
    "reasoning_tokens", "cwd", "git_branch", "git_repo_root", "title",
]
_MESSAGE_COLS = [
    "id", "session_id", "role", "content", "tool_call_id", "tool_calls",
    "tool_name", "effect_disposition", "timestamp", "token_count", "finish_reason",
    "reasoning", "reasoning_content", "reasoning_details",
    "codex_reasoning_items", "codex_message_items", "platform_message_id",
]


class HermesReader(Reader):
    name = "hermes"

    def _dbs(self) -> List[Path]:
        dbs: List[Path] = []
        if MAIN_DB.exists():
            dbs.append(MAIN_DB)
        profiles = HERMES_HOME / "profiles"
        if profiles.is_dir():
            for p in sorted(profiles.glob("*/state.db")):
                if p.exists():
                    dbs.append(p)
        return dbs

    def _connect(self, db: Path):
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        return conn

    def _has_columns(self, conn: sqlite3.Connection, table: str) -> List[str]:
        return [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]

    def discover(self) -> List[SessionInfo]:
        out: List[SessionInfo] = []
        for db in self._dbs():
            try:
                conn = self._connect(db)
            except sqlite3.Error:
                continue
            try:
                cols = self._has_columns(conn, "sessions")
                sel = [
                    c for c in ("id", "display_name", "cwd", "started_at", "ended_at",
                                "message_count", "model") if c in cols
                ]
                if not sel:
                    continue
                for row in conn.execute(f"SELECT {', '.join(sel)} FROM sessions ORDER BY started_at"):
                    d = dict(row)
                    out.append(
                        SessionInfo(
                            id=d.get("id") or "",
                            title=(d.get("display_name") or "")[:80],
                            cwd=d.get("cwd") or "",
                            created=parse_timestamp(d.get("started_at")),
                            updated=parse_timestamp(d.get("ended_at")) or parse_timestamp(d.get("started_at")),
                            message_count=int(d.get("message_count") or 0),
                            model=d.get("model") or "",
                            file=str(db),
                        )
                    )
            finally:
                conn.close()
        return out

    def read(self, session_id: str) -> Session:
        for db in self._dbs():
            try:
                return self.read_path(db, session_id)
            except FileNotFoundError:
                continue
        raise FileNotFoundError(f"hermes session {session_id!r} not found")

    def read_path(self, path, session_id: Optional[str] = None) -> Session:
        db = Path(path)
        if not db.exists():
            raise FileNotFoundError(f"hermes database not found: {db}")
        if not session_id:
            raise ValueError(
                "hermes stores many sessions in one SQLite database; "
                "pass a session id as well (sfree migrate hermes <session-id> --file <state.db>)"
            )
        try:
            conn = self._connect(db)
        except sqlite3.Error as exc:
            raise FileNotFoundError(f"cannot open hermes database {db}: {exc}") from exc
        try:
            srow = conn.execute(
                "SELECT * FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
            if srow is None:
                conn.close()
                raise FileNotFoundError(f"hermes session {session_id!r} not found in {db}")
            s = dict(srow)
            mcols = self._has_columns(conn, "messages")
            sel = [c for c in _MESSAGE_COLS if c in mcols]
            mrows = conn.execute(
                f"SELECT {', '.join(sel)} FROM messages WHERE session_id = ? ORDER BY id",
                (session_id,),
            ).fetchall()
            messages = [self._message(dict(r)) for r in mrows]
            conn.close()
            return self._session(s, messages, str(db))
        except sqlite3.Error:
            conn.close()
            raise

    @staticmethod
    def _session(s: Dict, messages: List[Message], db_path: str) -> Session:
        started = parse_timestamp(s.get("started_at")) or 0.0
        ended = parse_timestamp(s.get("ended_at")) or started
        return Session(
            id=s.get("id") or "",
            cwd=s.get("cwd") or "",
            created_at=started,
            updated_at=ended,
            title=s.get("display_name") or s.get("title") or "",
            model=s.get("model") or "",
            system_prompt=s.get("system_prompt") or "",
            source="hermes",
            source_file=db_path,
            messages=messages,
            extra={
                "session_key": s.get("session_key"),
                "chat_type": s.get("chat_type"),
                "source": s.get("source"),
                "user_id": s.get("user_id"),
                "end_reason": s.get("end_reason"),
                "git_branch": s.get("git_branch"),
                "git_repo_root": s.get("git_repo_root"),
            },
        )

    @staticmethod
    def _message(r: Dict) -> Message:
        blocks: List[Block] = []
        content = r.get("content")
        if content:
            blocks = [Block(type="text", text=str(content))]
        tool_calls = None
        raw_tc = r.get("tool_calls")
        if raw_tc:
            try:
                tool_calls = json.loads(raw_tc) if isinstance(raw_tc, str) else raw_tc
            except json.JSONDecodeError:
                tool_calls = None
        return Message(
            role=r.get("role") or "user",
            content=blocks,
            raw_text=str(content or ""),
            tool_calls=tool_calls,
            tool_call_id=r.get("tool_call_id"),
            tool_name=r.get("tool_name"),
            timestamp=parse_timestamp(r.get("timestamp")),
            reasoning=r.get("reasoning_content") or r.get("reasoning"),
            model=None,
            id=str(r.get("id")),
            extra={
                "finish_reason": r.get("finish_reason"),
                "token_count": r.get("token_count"),
                "effect_disposition": r.get("effect_disposition"),
                "platform_message_id": r.get("platform_message_id"),
                "active": r.get("active"),
            },
        )

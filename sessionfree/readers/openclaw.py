"""Reader for OpenClaw sessions.

OpenClaw stores per-agent state under ``~/.openclaw/agents/<agentId>/``:
- modern: SQLite ``<agentId>/agent/openclaw-agent.sqlite`` (session rows +
  transcript rows; schema introspected at read time)
- legacy: ``<agentId>/sessions/sessions.json`` (session rows) plus transcript
  JSONL files (first entry ``type:"session"``, then tree entries with
  ``id`` + ``parentId`` and ``role``/``content``).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..common import parse_timestamp
from ..model import Block, Message, Session
from .base import Reader, SessionInfo

OPENCLAW_HOME = Path.home() / ".openclaw"
AGENTS_DIR = OPENCLAW_HOME / "agents"


class OpenClawReader(Reader):
    name = "openclaw"

    def _agent_dirs(self) -> List[Path]:
        if not AGENTS_DIR.is_dir():
            return []
        return sorted(d for d in AGENTS_DIR.iterdir() if d.is_dir())

    def _legacy_sessions_json(self, agent: Path) -> Optional[Path]:
        p = agent / "sessions" / "sessions.json"
        return p if p.exists() else None

    def _legacy_transcripts(self, agent: Path) -> List[Path]:
        d = agent / "sessions"
        if not d.is_dir():
            return []
        return sorted(d.glob("*.jsonl"))

    def _sqlite(self, agent: Path) -> Optional[Path]:
        p = agent / "agent" / "openclaw-agent.sqlite"
        return p if p.exists() else None

    def discover(self) -> List[SessionInfo]:
        out: List[SessionInfo] = []
        for agent in self._agent_dirs():
            agent_id = agent.name
            sj = self._legacy_sessions_json(agent)
            if sj:
                try:
                    data = json.loads(sj.read_text(encoding="utf-8", errors="replace"))
                except json.JSONDecodeError:
                    data = {}
                entries = data if isinstance(data, list) else list((data or {}).values())
                for ent in entries:
                    if not isinstance(ent, dict):
                        continue
                    sid = ent.get("sessionId") or ent.get("id") or ""
                    if not sid:
                        continue
                    out.append(
                        SessionInfo(
                            id=sid,
                            title=ent.get("title") or "",
                            cwd=ent.get("cwd") or "",
                            created=parse_timestamp(ent.get("sessionStartedAt")) or parse_timestamp(ent.get("startedAt")),
                            updated=parse_timestamp(ent.get("updatedAt")) or parse_timestamp(ent.get("lastInteractionAt")),
                            file=str(sj),
                        )
                    )
            for tx in self._legacy_transcripts(agent):
                header = None
                msg_count = 0
                cwd = ""
                created = None
                for ev in self._iter_legacy(tx):
                    if ev.get("type") == "session":
                        header = ev
                        cwd = ev.get("cwd") or ""
                        created = parse_timestamp(ev.get("timestamp"))
                    elif ev.get("role") or ev.get("type") in ("message", "tool_call", "tool_result"):
                        msg_count += 1
                if header is None:
                    continue
                sid = header.get("id") or tx.stem
                out.append(
                    SessionInfo(
                        id=sid,
                        title="",
                        cwd=cwd,
                        created=created,
                        updated=created,
                        message_count=msg_count,
                        file=str(tx),
                        model="",
                    )
                )
            sqlite_path = self._sqlite(agent)
            if sqlite_path:
                out.extend(self._discover_sqlite(sqlite_path, agent_id))
        # de-dupe by (id, file)
        seen = set()
        deduped = []
        for info in out:
            key = (info.id, info.file)
            if key in seen:
                continue
            seen.add(key)
            deduped.append(info)
        return deduped

    @staticmethod
    def _iter_legacy(path: Path):
        from ..common import iter_jsonl

        yield from iter_jsonl(path)

    def _discover_sqlite(self, db_path: Path, agent_id: str) -> List[SessionInfo]:
        out: List[SessionInfo] = []
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
        except sqlite3.Error:
            return out
        try:
            tables = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
            for t in tables:
                if t in ("sqlite_sequence",) or t.startswith("sqlite_"):
                    continue
                cols = [r[1] for r in conn.execute(f"PRAGMA table_info({t})").fetchall()]
                has_id = "id" in cols
                has_ts = any(c in cols for c in ("timestamp", "created_at", "started_at", "sessionStartedAt"))
                has_content = any(c in cols for c in ("content", "transcript", "data"))
                if not (has_id and has_ts and has_content):
                    continue
                id_col = "id"
                ts_col = next(c for c in ("timestamp", "created_at", "started_at", "sessionStartedAt") if c in cols)
                title_col = "title" if "title" in cols else ("name" if "name" in cols else None)
                cwd_col = "cwd" if "cwd" in cols else None
                rows = conn.execute(f"SELECT * FROM {t}").fetchall()
                for r in rows:
                    d = dict(r)
                    sid = str(d.get(id_col) or "")
                    if not sid:
                        continue
                    out.append(
                        SessionInfo(
                            id=f"{agent_id}:{t}:{sid}",
                            title=str(d.get(title_col) or "") if title_col else "",
                            cwd=str(d.get(cwd_col) or "") if cwd_col else "",
                            created=parse_timestamp(d.get(ts_col)),
                            updated=parse_timestamp(d.get(ts_col)),
                            file=str(db_path),
                        )
                    )
        except sqlite3.Error:
            pass
        finally:
            conn.close()
        return out

    def read(self, session_id: str) -> Session:
        # legacy sessions.json rows
        for agent in self._agent_dirs():
            sj = self._legacy_sessions_json(agent)
            if sj:
                try:
                    data = json.loads(sj.read_text(encoding="utf-8", errors="replace"))
                except json.JSONDecodeError:
                    data = {}
                entries = data if isinstance(data, list) else list((data or {}).values())
                for ent in entries:
                    if not isinstance(ent, dict):
                        continue
                    if str(ent.get("sessionId") or ent.get("id") or "") != session_id:
                        continue
                    return self._read_legacy_session(agent, ent, sj)
        # legacy transcript files
        for agent in self._agent_dirs():
            for tx in self._legacy_transcripts(agent):
                header = None
                for ev in self._iter_legacy(tx):
                    if ev.get("type") == "session":
                        header = ev
                        break
                if header and str(header.get("id") or tx.stem) == session_id:
                    return self._read_transcript(tx, header)
        # sqlite
        for agent in self._agent_dirs():
            sqlite_path = self._sqlite(agent)
            if sqlite_path:
                s = self._read_sqlite(sqlite_path, session_id)
                if s:
                    return s
        raise FileNotFoundError(f"openclaw session {session_id!r} not found")

    def read_path(self, path, session_id: Optional[str] = None) -> Session:
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"openclaw session file not found: {path}")
        if path.suffix == ".jsonl":
            header = None
            for ev in self._iter_legacy(path):
                if ev.get("type") == "session":
                    header = ev
                    break
            if header is None:
                raise ValueError(f"not an openclaw transcript file: {path}")
            sid = session_id or header.get("id") or path.stem
            return self._read_transcript(path, {**header, "id": sid})
        raise ValueError("openclaw --file currently supports transcript .jsonl files")

    def _read_legacy_session(self, agent: Path, ent: Dict, sj: Path) -> Session:
        sid = str(ent.get("sessionId") or ent.get("id") or "")
        messages: List[Message] = []
        tx_file = ent.get("transcriptFile") or ent.get("transcriptPath")
        if tx_file:
            tx = agent / "sessions" / Path(tx_file).name
            if tx.exists():
                messages = self._parse_transcript(tx)
        created = parse_timestamp(ent.get("sessionStartedAt")) or parse_timestamp(ent.get("startedAt")) or 0.0
        return Session(
            id=sid,
            cwd=ent.get("cwd") or "",
            created_at=created,
            updated_at=parse_timestamp(ent.get("updatedAt")) or created,
            title=ent.get("title") or "",
            source=self.name,
            source_file=str(sj),
            messages=messages,
            extra={"agent": agent.name, "sessionKey": ent.get("sessionKey") or ent.get("key")},
        )

    def _read_transcript(self, tx: Path, header: Dict) -> Session:
        sid = str(header.get("id") or tx.stem)
        messages = self._parse_transcript(tx)
        created = parse_timestamp(header.get("timestamp")) or 0.0
        return Session(
            id=sid,
            cwd=header.get("cwd") or "",
            created_at=created,
            updated_at=created,
            title="",
            source=self.name,
            source_file=str(tx),
            messages=messages,
            extra={"agent": tx.parent.parent.name if tx.parent.parent else ""},
        )

    @staticmethod
    def _parse_transcript(tx: Path) -> List[Message]:
        messages: List[Message] = []
        for ev in OpenClawReader._iter_legacy(tx):
            if ev.get("type") == "session":
                continue
            role = ev.get("role")
            content = ev.get("content")
            if not role and ev.get("type") in ("tool_call", "tool_result"):
                role = "assistant" if ev.get("type") == "tool_call" else "tool"
            if not role:
                continue
            if isinstance(content, list):
                blocks = [Block.from_dict(b) for b in content if isinstance(b, dict)]
            else:
                blocks = [Block(type="text", text=str(content or ""))]
            messages.append(
                Message(
                    role=str(role),
                    content=blocks,
                    timestamp=parse_timestamp(ev.get("timestamp")) or parse_timestamp(ev.get("createdAt")),
                    id=ev.get("id"),
                    extra={"parentId": ev.get("parentId")},
                )
            )
        return messages

    def _read_sqlite(self, db_path: Path, session_id: str) -> Optional[Session]:
        """Best-effort read of the per-agent SQLite store (schema introspected)."""
        parts = session_id.split(":", 2)
        if len(parts) == 3:
            agent_id, table, sid = parts
            agent_dir = AGENTS_DIR / agent_id
            db = agent_dir / "agent" / "openclaw-agent.sqlite"
            if db != db_path:
                return None
            session_id = sid
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
        except sqlite3.Error:
            return None
        try:
            tables = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
            candidates = [t for t in tables
                          if not t.startswith("sqlite_") and t != "sqlite_sequence"
                          and "session" in t.lower() or t in ("conversation", "thread")]
            # prefer the table that holds a session id equal to ours
            for t in tables:
                cols = [r[1] for r in conn.execute(f"PRAGMA table_info({t})").fetchall()]
                if "id" not in cols:
                    continue
                try:
                    row = conn.execute(f'SELECT * FROM {t} WHERE id = ?', (session_id,)).fetchone()
                except sqlite3.Error:
                    continue
                if row is not None:
                    d = dict(row)
                    conn.close()
                    return self._sqlite_session(d, t, str(db_path))
        except sqlite3.Error:
            pass
        conn.close()
        return None

    def _sqlite_session(self, row: Dict, table: str, db_path: str) -> Session:
        messages: List[Message] = []
        # transcript rows usually live in a sibling table / JSON payload
        payload = row.get("data") or row.get("transcript") or row.get("content")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except json.JSONDecodeError:
                payload = None
        if isinstance(payload, list):
            for it in payload:
                if isinstance(it, dict) and it.get("role"):
                    content = it.get("content")
                    blocks = (
                        [Block.from_dict(b) for b in content if isinstance(b, dict)]
                        if isinstance(content, list)
                        else [Block(type="text", text=str(content or ""))]
                    )
                    messages.append(Message(role=str(it["role"]), content=blocks,
                                            timestamp=parse_timestamp(it.get("timestamp")),
                                            id=it.get("id")))
        sid = str(row.get("id") or "")
        created = parse_timestamp(row.get("created_at") or row.get("timestamp") or row.get("sessionStartedAt")) or 0.0
        return Session(
            id=sid,
            cwd=row.get("cwd") or "",
            created_at=created,
            updated_at=parse_timestamp(row.get("updated_at") or row.get("lastInteractionAt")) or created,
            title=row.get("title") or row.get("displayName") or "",
            source=self.name,
            source_file=db_path,
            messages=messages,
            extra={"sqlite_table": table},
        )

"""Writer: OpenClaw.

Artifact (legacy file-backed format, which OpenClaw itself migrates into the
per-agent SQLite store via ``openclaw doctor --fix``):
- ``sessions.json`` — session-row map (``sessionKey -> SessionEntry``)
- ``<session-id>.jsonl`` — transcript with a ``type:"session"`` header entry
  and tree entries carrying ``id`` + ``parentId``.

Installing writes into ``~/.openclaw/agents/<agent>/sessions/``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..common import new_uuid, to_iso
from ..model import Message, Session
from .base import InstallResult, RenderedFile, Writer

OPENCLAW_HOME = Path.home() / ".openclaw"
AGENTS_DIR = OPENCLAW_HOME / "agents"


class OpenClawWriter(Writer):
    name = "openclaw"

    def render(self, session: Session, opts: Optional[Dict[str, Any]] = None) -> List[RenderedFile]:
        sid = self._opt(opts, "as_id") or new_uuid()
        cwd = self._opt(opts, "cwd") or session.cwd or str(Path.cwd())
        title = self._opt(opts, "title") or session.title or ""
        agent_id = self._opt(opts, "agent") or "main"
        session_key = self._opt(opts, "session_key") or f"agent::{agent_id}::import:{sid}"
        created_iso = to_iso(session.created_at or session.updated_at)

        # transcript
        lines: List[Dict[str, Any]] = [
            {"type": "session", "id": sid, "cwd": cwd, "timestamp": created_iso, "parentSession": None}
        ]
        prev_id = None
        for m in session.messages:
            ts = to_iso(m.timestamp) if m.timestamp else created_iso
            eid = m.id or new_uuid()
            content: Any = m.raw_text or m.text()
            if m.content and any(b.type != "text" for b in m.content):
                content = [b.to_dict() for b in m.content]
            entry: Dict[str, Any] = {
                "type": "message",
                "id": eid,
                "parentId": prev_id,
                "role": m.role,
                "content": content,
                "timestamp": ts,
            }
            if m.role == "tool" and m.tool_call_id:
                entry["toolCallId"] = m.tool_call_id
            if m.role == "tool" and m.tool_name:
                entry["toolName"] = m.tool_name
            if m.tool_calls:
                entry["toolCalls"] = m.tool_calls
            lines.append(entry)
            prev_id = eid
        tx_rel = f"{agent_id}/sessions/{sid}.jsonl"
        tx_data = "".join(json.dumps(l, ensure_ascii=False, separators=(",", ":")) + "\n" for l in lines)

        # session row
        row = {
            "sessionId": sid,
            "cwd": cwd,
            "title": title or None,
            "sessionStartedAt": created_iso,
            "lastInteractionAt": to_iso(session.updated_at) if session.updated_at else created_iso,
            "updatedAt": to_iso(session.updated_at) if session.updated_at else created_iso,
            "transcriptFile": f"{sid}.jsonl",
        }
        sessions_rel = f"{agent_id}/sessions/sessions.json"
        sessions_data = json.dumps({session_key: row}, ensure_ascii=False, indent=1).encode("utf-8")
        return [
            RenderedFile(rel_path=tx_rel, data=tx_data.encode("utf-8")),
            RenderedFile(rel_path=sessions_rel, data=sessions_data),
        ]

    def install(self, artifact_dir: Path, opts: Optional[Dict[str, Any]] = None) -> InstallResult:
        result = InstallResult()
        agent_id = self._opt(opts, "agent") or "main"
        target_dir = AGENTS_DIR / agent_id / "sessions"
        tx_files = sorted(artifact_dir.rglob("*.jsonl"))
        sessions_artifacts = sorted(artifact_dir.rglob("sessions.json"))
        if not tx_files:
            result.errors.append("no openclaw transcript artifacts found")
            return result
        dry_run = bool(self._opt(opts, "dry_run"))
        if dry_run:
            for f in tx_files:
                result.imported.append(str(target_dir / f.name))
            return result
        imported_any = False
        for f in tx_files:
            target = target_dir / f.name
            if target.exists():
                result.skipped.append(str(target))
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(f.read_bytes())
            result.imported.append(str(target))
            imported_any = True
        # merge sessions.json rows (keep existing entries untouched)
        for sa in sessions_artifacts:
            try:
                new_rows = json.loads(sa.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            if not isinstance(new_rows, dict):
                continue
            sj_path = target_dir / "sessions.json"
            rows: Dict[str, Any] = {}
            if sj_path.exists():
                try:
                    rows = json.loads(sj_path.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError):
                    rows = {}
            if not isinstance(rows, dict):
                rows = {}
            for key, val in new_rows.items():
                if key not in rows:
                    rows[key] = val
            sj_path.parent.mkdir(parents=True, exist_ok=True)
            sj_path.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
            result.imported.append(str(sj_path))
            imported_any = True
        if imported_any:
            result.notes.append(
                "openclaw reads per-agent SQLite; run `openclaw doctor --fix` to "
                "migrate these legacy sessions.json rows + transcripts into the SQLite store"
            )
        return result

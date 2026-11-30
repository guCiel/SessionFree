"""Writer: Claude Code.

Artifact: ``<project-encoded>/<session-id>.jsonl`` matching Claude Code's
transcript format; installing into ``~/.claude/projects/<encoded>/`` makes the
session show up in ``claude --resume``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..common import encode_project_dir, new_uuid, to_iso
from ..model import Message, Session
from .base import InstallResult, RenderedFile, Writer

CLAUDE_HOME = Path.home() / ".claude"
PROJECTS_DIR = CLAUDE_HOME / "projects"
CLAUDE_VERSION = "2.1.197"


class ClaudeWriter(Writer):
    name = "claude"

    def render(self, session: Session, opts: Optional[Dict[str, Any]] = None) -> List[RenderedFile]:
        sid = self._opt(opts, "as_id") or new_uuid()
        cwd = self._opt(opts, "cwd") or session.cwd or str(Path.cwd())
        title = self._opt(opts, "title") or session.title or ""
        version = self._opt(opts, "version") or CLAUDE_VERSION
        encoded = encode_project_dir(cwd)
        rel = f"{encoded}/{sid}.jsonl"
        lines: List[Dict[str, Any]] = [
            {"type": "mode", "mode": "normal", "sessionId": sid},
            {"type": "permission-mode", "permissionMode": "default", "sessionId": sid},
        ]
        prev_uuid = None
        for m in session.messages:
            entry, prev_uuid = self._entry(m, sid, cwd, version, prev_uuid)
            if entry:
                lines.append(entry)
        if not any(l.get("type") == "user" for l in lines):
            # ensure at least one user turn so the session is resumable
            entry, prev_uuid = self._entry(
                Message(role="user", raw_text=title or "(empty session)"),
                sid, cwd, version, prev_uuid,
            )
            lines.append(entry)
        data = "".join(json.dumps(l, ensure_ascii=False, separators=(",", ":")) + "\n" for l in lines)
        return [RenderedFile(rel_path=rel, data=data.encode("utf-8"))]

    def install(self, artifact_dir: Path, opts: Optional[Dict[str, Any]] = None) -> InstallResult:
        result = InstallResult()
        files = sorted(artifact_dir.rglob("*.jsonl"))
        if not files:
            result.errors.append("no claude .jsonl artifacts found")
            return result
        dry_run = bool(self._opt(opts, "dry_run"))
        for f in files:
            encoded = f.parent.name
            target = PROJECTS_DIR / encoded / f.name
            if dry_run:
                result.imported.append(str(target))
                continue
            if target.exists():
                result.skipped.append(str(target))
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(f.read_bytes())
            result.imported.append(str(target))
        if not dry_run:
            result.notes.append(
                f"resume with: claude --resume <id> (pick the session in the picker, "
                f"or run from {result.imported[0] if result.imported else 'the project dir'})"
            )
        return result

    @staticmethod
    def _entry(m: Message, sid: str, cwd: str, version: str, prev_uuid: Optional[str]):
        u = new_uuid()
        ts = to_iso(m.timestamp) if m.timestamp else None
        base: Dict[str, Any] = {
            "parentUuid": prev_uuid,
            "isSidechain": False,
            "uuid": u,
            "timestamp": ts or "",
            "sessionId": sid,
            "cwd": cwd,
            "version": version,
            "entrypoint": "cli",
            "userType": "external",
            "gitBranch": "HEAD",
        }
        if m.role == "user":
            content: Any = "".join(b.to_text() for b in m.content) if m.content else m.raw_text
            entry = {
                **base,
                "type": "user",
                "message": {"role": "user", "content": content},
                "origin": {"kind": "human"},
                "promptSource": "typed",
            }
            return entry, u
        if m.role == "tool":
            text = "".join(b.to_text() for b in m.content) if m.content else m.raw_text
            blocks = [
                {
                    "type": "tool_result",
                    "tool_use_id": m.tool_call_id or (m.tool_calls[0]["id"] if m.tool_calls else None),
                    "content": text,
                }
            ]
            if m.tool_name:
                blocks[0]["tool_name"] = m.tool_name
            entry = {
                **base,
                "type": "user",
                "message": {"role": "user", "content": blocks},
                "origin": {"kind": "tool_result"},
            }
            return entry, u
        if m.role == "system":
            entry = {
                **base,
                "type": "system",
                "subtype": "system",
                "message": {"role": "system", "content": m.raw_text or m.text()},
            }
            return entry, u
        # assistant
        blocks: List[Dict[str, Any]] = []
        tool_calls: List[Dict[str, Any]] = []
        tool_ids_in_calls = {tc.get("id") for tc in (m.tool_calls or []) if isinstance(tc, dict)}
        reasoning_text = m.reasoning_text()
        if reasoning_text:
            blocks.append({"type": "thinking", "thinking": reasoning_text})
        for b in m.content:
            if b.type == "text" and b.text:
                blocks.append({"type": "text", "text": b.text})
            elif b.type == "tool_use":
                if b.id not in tool_ids_in_calls:
                    tool_calls.append(
                        {
                            "id": b.id or new_uuid(),
                            "type": "function",
                            "function": {"name": b.name, "arguments": b.arguments or {}},
                        }
                    )
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": b.id or new_uuid(),
                        "name": b.name,
                        "input": b.arguments or {},
                    }
                )
            elif b.type in ("thinking", "reasoning") and not reasoning_text:
                blocks.append({"type": "thinking", "thinking": b.text})
            elif b.type == "tool_result":
                blocks.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": b.tool_use_id,
                        "content": b.text,
                        "is_error": b.is_error,
                    }
                )
        if not blocks and m.raw_text:
            blocks.append({"type": "text", "text": m.raw_text})
        if not blocks:
            return None, prev_uuid
        msg: Dict[str, Any] = {"id": new_uuid(), "role": "assistant", "content": blocks}
        if m.model:
            msg["model"] = m.model
        if m.stop_reason:
            msg["stop_reason"] = m.stop_reason
        if m.usage:
            msg["usage"] = m.usage
        entry = {**base, "type": "assistant", "message": msg}
        if tool_calls:
            entry["toolUses"] = tool_calls
        return entry, u

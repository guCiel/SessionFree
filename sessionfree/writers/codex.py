"""Writer: OpenAI Codex CLI.

Artifact: a rollout JSONL (``YYYY/MM/DD/rollout-<ts>-<uuid>.jsonl``) plus one
``session_index.jsonl`` row. Installing writes the rollout under
``~/.codex/sessions/`` and appends the index row so ``codex resume`` lists it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..common import new_uuid, to_iso
from ..model import Message, Session
from .base import InstallResult, RenderedFile, Writer

CODEX_HOME = Path.home() / ".codex"
SESSIONS_DIR = CODEX_HOME / "sessions"
INDEX_FILE = CODEX_HOME / "session_index.jsonl"
CLI_VERSION = "0.120.0"


class CodexWriter(Writer):
    name = "codex"

    def render(self, session: Session, opts: Optional[Dict[str, Any]] = None) -> List[RenderedFile]:
        sid = self._opt(opts, "as_id") or new_uuid()
        cwd = self._opt(opts, "cwd") or session.cwd or str(Path.cwd())
        title = self._opt(opts, "title") or session.title or ""
        created_iso = to_iso(session.created_at or session.updated_at)
        lines: List[Dict[str, Any]] = [
            {
                "timestamp": created_iso,
                "type": "session_meta",
                "payload": {
                    "id": sid,
                    "session_id": sid,
                    "timestamp": created_iso,
                    "cwd": cwd,
                    "originator": "user",
                    "cli_version": self._opt(opts, "cli_version") or CLI_VERSION,
                    "model_provider": "openai",
                },
            }
        ]
        if session.system_prompt:
            lines.append(
                {
                    "timestamp": created_iso,
                    "type": "turn_context",
                    "payload": {"model": session.model or None, "base_instructions": session.system_prompt},
                }
            )
        model = session.model or self._opt(opts, "model") or ""
        for m in session.messages:
            if m.role == "system":
                continue
            ts = to_iso(m.timestamp) if m.timestamp else to_iso()
            if m.role == "user":
                lines.append(
                    {
                        "timestamp": ts,
                        "type": "event_msg",
                        "payload": {"type": "user_message", "message": m.text()},
                    }
                )
            elif m.role == "tool":
                lines.append(
                    {
                        "timestamp": ts,
                        "type": "response_item",
                        "payload": {
                            "type": "function_call_output",
                            "call_id": m.tool_call_id or new_uuid(),
                            "output": m.text(),
                            "role": "tool",
                            "status": "completed",
                        },
                    }
                )
            else:  # assistant
                text = m.text()
                if text:
                    lines.append(
                        {
                            "timestamp": ts,
                            "type": "response_item",
                            "payload": {
                                "type": "message",
                                "role": "assistant",
                                "content": [{"type": "input_text", "text": text}],
                            },
                        }
                    )
                emitted_call_ids = set()
                for tc in m.tool_calls or []:
                    fn = (tc.get("function") or {}) if isinstance(tc, dict) else {}
                    call_id = tc.get("id") or new_uuid()
                    emitted_call_ids.add(call_id)
                    lines.append(
                        {
                            "timestamp": ts,
                            "type": "response_item",
                            "payload": {
                                "type": "function_call",
                                "call_id": call_id,
                                "name": fn.get("name") or "tool",
                                "arguments": json.dumps(fn.get("arguments", {}), ensure_ascii=False)
                                if not isinstance(fn.get("arguments"), str)
                                else fn.get("arguments"),
                                "role": "assistant",
                                "status": "completed",
                            },
                        }
                    )
                # tool_use blocks not already emitted from tool_calls
                for b in m.content:
                    if b.type == "tool_use" and (b.id or "") not in emitted_call_ids:
                        lines.append(
                            {
                                "timestamp": ts,
                                "type": "response_item",
                                "payload": {
                                    "type": "function_call",
                                    "call_id": b.id or new_uuid(),
                                    "name": b.name or "tool",
                                    "arguments": json.dumps(b.arguments or {}, ensure_ascii=False)
                                    if isinstance(b.arguments, dict)
                                    else str(b.arguments or ""),
                                    "role": "assistant",
                                    "status": "completed",
                                },
                            }
                        )
        data = "".join(json.dumps(l, ensure_ascii=False, separators=(",", ":")) + "\n" for l in lines)
        ymd = created_iso[:10].replace("-", "/")
        fname = f"rollout-{to_iso(session.created_at or session.updated_at, fmt='file')}-{sid}.jsonl"
        rel = f"{ymd}/{fname}"
        index_row = {"id": sid, "thread_name": title, "updated_at": created_iso}
        return [
            RenderedFile(rel_path=rel, data=data.encode("utf-8")),
            RenderedFile(rel_path="session_index.jsonl", data=(json.dumps(index_row, ensure_ascii=False) + "\n").encode("utf-8")),
        ]

    def install(self, artifact_dir: Path, opts: Optional[Dict[str, Any]] = None) -> InstallResult:
        result = InstallResult()
        rollouts = sorted(artifact_dir.rglob("rollout-*.jsonl"))
        if not rollouts:
            result.errors.append("no codex rollout artifacts found")
            return result
        dry_run = bool(self._opt(opts, "dry_run"))
        if dry_run:
            for f in rollouts:
                result.imported.append(str(SESSIONS_DIR / f.relative_to(artifact_dir)))
            return result
        for f in rollouts:
            target = SESSIONS_DIR / f.relative_to(artifact_dir)
            if target.exists():
                result.skipped.append(str(target))
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(f.read_bytes())
            result.imported.append(str(target))
        # append index row (skip if id already indexed)
        index_artifact = artifact_dir / "session_index.jsonl"
        if index_artifact.exists():
            from ..common import iter_jsonl

            existing_ids = set()
            if INDEX_FILE.exists():
                for rec in iter_jsonl(INDEX_FILE):
                    if rec.get("id"):
                        existing_ids.add(rec["id"])
            row = json.loads(index_artifact.read_text(encoding="utf-8"))
            if row.get("id") and row["id"] not in existing_ids:
                INDEX_FILE.parent.mkdir(parents=True, exist_ok=True)
                with open(INDEX_FILE, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
        if result.imported:
            result.notes.append("resume with: codex resume")
        return result

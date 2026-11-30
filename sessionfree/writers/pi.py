"""Writer: pi.

Artifact: ``<project-encoded>/<file-ts>_<session-id>.jsonl`` in pi's event
format plus an updated ``pi-web-session-index.json``. Installing writes the
file under ``~/.pi/agent/sessions/`` so ``pi --continue`` / the web UI can
pick the session back up.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..common import encode_project_dir_doubled, new_uuid, to_iso
from ..model import Message, Session
from .base import InstallResult, RenderedFile, Writer

PI_HOME = Path.home() / ".pi"
SESSIONS_DIR = PI_HOME / "agent" / "sessions"
INDEX_FILE = PI_HOME / "agent" / "pi-web-session-index.json"


class PiWriter(Writer):
    name = "pi"

    def render(self, session: Session, opts: Optional[Dict[str, Any]] = None) -> List[RenderedFile]:
        sid = self._opt(opts, "as_id") or new_uuid()
        cwd = self._opt(opts, "cwd") or session.cwd or str(Path.cwd())
        created_epoch = session.created_at or session.updated_at or 0.0
        created_iso = to_iso(created_epoch)
        file_ts = to_iso(created_epoch, fmt="file")
        encoded = encode_project_dir_doubled(cwd)
        rel = f"{encoded}/{file_ts}_{sid}.jsonl"

        lines: List[Dict[str, Any]] = [
            {
                "type": "session",
                "version": 3,
                "id": sid,
                "timestamp": created_iso,
                "cwd": cwd,
            }
        ]
        prev_id = None

        def ev(t: str, payload: Dict[str, Any], ts: str, msg_id: Optional[str] = None) -> Dict[str, Any]:
            nonlocal prev_id
            eid = msg_id or new_uuid().replace("-", "")[:8]
            e = {"type": t, "id": eid, "parentId": prev_id, "timestamp": ts}
            e.update(payload)
            prev_id = eid
            return e

        model = self._opt(opts, "model") or session.model or ""
        provider = self._opt(opts, "provider") or session.extra.get("provider") or "custom"
        lines.append(
            ev(
                "model_change",
                {"provider": provider, "modelId": model or "unknown"},
                created_iso,
            )
        )
        lines.append(
            ev("thinking_level_change", {"thinkingLevel": "medium"}, created_iso)
        )
        for m in session.messages:
            if m.role == "system":
                continue
            ts_iso = to_iso(m.timestamp) if m.timestamp else to_iso()
            if m.role == "tool":
                content_blocks = [{"type": "text", "text": m.text()}]
                lines.append(
                    ev(
                        "message",
                        {
                            "message": {
                                "role": "toolResult",
                                "toolCallId": m.tool_call_id,
                                "toolName": m.tool_name or "tool",
                                "content": content_blocks,
                                "isError": False,
                                "timestamp": int((m.timestamp or created_epoch) * 1000),
                            }
                        },
                        ts_iso,
                    )
                )
                continue
            content_blocks: List[Dict[str, Any]] = []
            if m.reasoning_text():
                content_blocks.append(
                    {"type": "thinking", "thinking": m.reasoning_text(), "thinkingSignature": "reasoning_content"}
                )
            for b in m.content:
                if b.type == "text":
                    content_blocks.append({"type": "text", "text": b.text})
                elif b.type == "tool_use":
                    content_blocks.append(
                        {
                            "type": "toolCall",
                            "id": b.id or new_uuid(),
                            "name": b.name or "tool",
                            "arguments": b.arguments or {},
                        }
                    )
                elif b.type in ("thinking", "reasoning") and not m.reasoning_text():
                    content_blocks.append({"type": "thinking", "thinking": b.text})
            if not content_blocks:
                content_blocks.append({"type": "text", "text": m.raw_text or ""})
            msg_payload: Dict[str, Any] = {
                "role": m.role,
                "content": content_blocks,
                "timestamp": int((m.timestamp or created_epoch) * 1000),
            }
            if m.model:
                msg_payload["model"] = m.model
            if m.usage:
                msg_payload["usage"] = m.usage
            if m.stop_reason:
                msg_payload["stopReason"] = m.stop_reason
            lines.append(ev("message", {"message": msg_payload}, ts_iso))

        data = "".join(json.dumps(l, ensure_ascii=False, separators=(",", ":")) + "\n" for l in lines)

        # session index entry
        first_user = next((m for m in session.messages if m.role == "user"), None)
        index = {
            "version": 1,
            "entries": {
                f"{encoded}/{file_ts}_{sid}.jsonl": {
                    "fp": {"size": len(data.encode("utf-8")), "mtimeMs": (m.timestamp or created_epoch) * 1000},
                    "info": {
                        "path": f"{encoded}/{file_ts}_{sid}.jsonl",
                        "id": sid,
                        "cwd": cwd,
                        "created": created_iso,
                        "modified": created_iso,
                        "messageCount": sum(1 for m in session.messages if m.role in ("user", "assistant")),
                        "firstMessage": (first_user.text()[:100] if first_user else ""),
                    },
                }
            },
        }
        files: List[RenderedFile] = [
            RenderedFile(rel_path=rel, data=data.encode("utf-8")),
            RenderedFile(rel_path="pi-web-session-index.json", data=json.dumps(index, ensure_ascii=False, indent=1).encode("utf-8")),
        ]
        return files

    def install(self, artifact_dir: Path, opts: Optional[Dict[str, Any]] = None) -> InstallResult:
        result = InstallResult()
        jsonl_files = sorted(artifact_dir.rglob("*.jsonl"))
        if not jsonl_files:
            result.errors.append("no pi .jsonl artifacts found")
            return result
        dry_run = bool(self._opt(opts, "dry_run"))
        if dry_run:
            for f in jsonl_files:
                result.imported.append(str(SESSIONS_DIR / f.parent.name / f.name))
            return result
        for f in jsonl_files:
            target = SESSIONS_DIR / f.parent.name / f.name
            if target.exists():
                result.skipped.append(str(target))
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(f.read_bytes())
            result.imported.append(str(target))
        # merge index entry
        index_path = artifact_dir / "pi-web-session-index.json"
        if index_path.exists():
            try:
                idx = json.loads(index_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                idx = {}
            self._merge_index(idx)
        if result.imported:
            result.notes.append("resume with: pi --continue (or the web UI session list)")
        return result

    @staticmethod
    def _merge_index(new_idx: Dict[str, Any]) -> None:
        target_idx: Dict[str, Any] = {"version": 1, "entries": {}}
        if INDEX_FILE.exists():
            try:
                target_idx = json.loads(INDEX_FILE.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                target_idx = {"version": 1, "entries": {}}
        entries = target_idx.setdefault("entries", {})
        for rel, entry in (new_idx.get("entries") or {}).items():
            entries[rel] = entry
        INDEX_FILE.parent.mkdir(parents=True, exist_ok=True)
        INDEX_FILE.write_text(json.dumps(target_idx, ensure_ascii=False, indent=1), encoding="utf-8")

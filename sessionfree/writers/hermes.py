"""Writer: Hermes Agent.

Artifact: ``sessions.jsonl`` — one hermes session dict per line in the format
consumed by ``HermesState.import_sessions`` (the same schema produced by
``export_session``). Installing runs Hermes' own import machinery against
``~/.hermes/state.db`` using the hermes venv python, so the session is
resumable in hermes exactly like a native one.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..common import find_hermes_agent_root, find_hermes_python, new_uuid
from ..model import Message, Session
from .base import InstallResult, RenderedFile, Writer

HERMES_HOME = Path.home() / ".hermes"

_IMPORT_SNIPPET = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
try:
    from hermes_state import SessionDB
    db = SessionDB()
except ImportError:
    try:
        from hermes_state import HermesState
        db = HermesState()
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "errors": ["hermes import failed: %s" % exc]}))
        sys.exit(1)
except Exception as exc:  # noqa: BLE001
    print(json.dumps({"ok": False, "errors": ["hermes import failed: %s" % exc]}))
    sys.exit(1)
sessions = json.load(open(sys.argv[2], encoding="utf-8"))
# hermes keeps a UNIQUE index on sessions.title; dedupe against existing rows
# and within the batch so imports never collide.
taken = set()
try:
    taken = {r[0] for r in db._conn.execute(
        "SELECT title FROM sessions WHERE title IS NOT NULL")}
except Exception:  # noqa: BLE001
    taken = set()
counts = {}
for s in sessions:
    t = s.get("title")
    if not t:
        continue
    if t in taken:
        counts[t] = counts.get(t, 0) + 1
        s["title"] = f"{t} ({counts[t]})"
    else:
        taken.add(t)
print(json.dumps(db.import_sessions(sessions), ensure_ascii=False))
"""


class HermesWriter(Writer):
    name = "hermes"

    # ------------------------------------------------------------------ render

    def render(self, session: Session, opts: Optional[Dict[str, Any]] = None) -> List[RenderedFile]:
        sid = self._opt(opts, "as_id") or new_uuid()
        cwd = self._opt(opts, "cwd") or session.cwd or str(Path.cwd())
        title = self._opt(opts, "title") or session.title or ""
        model = self._opt(opts, "model") or session.model or ""
        started = session.created_at or session.updated_at or time.time()
        ended = session.updated_at or started

        messages: List[Dict[str, Any]] = []
        total_in = total_out = 0
        for m in session.messages:
            hmsg = self._hermes_message(m)
            if m.usage:
                total_in += int(m.usage.get("input_tokens") or m.usage.get("input") or 0)
                total_out += int(m.usage.get("output_tokens") or m.usage.get("output") or 0)
            messages.append(hmsg)

        s = {
            "id": sid,
            "source": "import",
            "user_id": None,
            "model": model or None,
            "model_config": None,
            "system_prompt": session.system_prompt or None,
            "parent_session_id": None,
            "started_at": started,
            "ended_at": ended,
            "end_reason": None,
            "cwd": cwd,
            "git_branch": None,
            "git_repo_root": None,
            "input_tokens": total_in,
            "output_tokens": total_out,
            "title": title or None,
            "messages": messages,
        }
        # import_sessions expects a list of session dicts; the file name
        # embeds the session id so multiple renders can share one artifact dir
        # and :meth:`install` can import them all in a single call.
        data = json.dumps([s], ensure_ascii=False, separators=(",", ":"))
        return [RenderedFile(rel_path=f"hermes_import-{sid}.json", data=data.encode("utf-8"))]

    @staticmethod
    def _hermes_message(m: Message) -> Dict[str, Any]:
        text_parts: List[str] = []
        tool_calls = list(m.tool_calls or [])
        known_tool_ids = {tc.get("id") for tc in tool_calls if isinstance(tc, dict)}
        reasoning = m.reasoning_text()
        for b in m.content:
            if b.type == "text":
                text_parts.append(b.text)
            elif b.type == "tool_use":
                if b.id not in known_tool_ids:
                    tool_calls.append(
                        {
                            "id": b.id,
                            "type": "function",
                            "function": {"name": b.name, "arguments": b.arguments or {}},
                        }
                    )
            elif b.type == "tool_result":
                text_parts.append(b.text)
        content = "\n".join(p for p in text_parts if p) or m.raw_text or m.text()
        h: Dict[str, Any] = {
            "role": m.role if m.role in ("user", "assistant", "tool", "system") else "user",
            "content": content,
        }
        if m.timestamp:
            h["timestamp"] = m.timestamp
        if m.tool_call_id:
            h["tool_call_id"] = m.tool_call_id
        if m.tool_name:
            h["tool_name"] = m.tool_name
        if tool_calls:
            h["tool_calls"] = tool_calls
        if reasoning:
            h["reasoning_content"] = reasoning
        if m.usage:
            h["token_count"] = int(
                m.usage.get("total_tokens") or m.usage.get("totalTokens")
                or m.usage.get("total") or 0
            )
        if m.stop_reason:
            h["finish_reason"] = m.stop_reason
        if m.id:
            h["message_id"] = str(m.id)
        return h

    # ------------------------------------------------------------------ install

    def install(self, artifact_dir: Path, opts: Optional[Dict[str, Any]] = None) -> InstallResult:
        result = InstallResult()
        payloads = sorted(artifact_dir.glob("hermes_import-*.json"))
        if not payloads:
            result.errors.append(f"no hermes payload found under {artifact_dir}")
            return result
        dry_run = bool(self._opt(opts, "dry_run"))
        if dry_run:
            result.imported.extend(f"{p.name} ({len(json.loads(p.read_text()))} session(s))" for p in payloads)
            result.notes.append("dry run: payloads would be imported via SessionDB.import_sessions")
            return result
        agent_root = find_hermes_agent_root()
        if agent_root is None:
            result.errors.append(
                "hermes-agent source not found under ~/.hermes; install hermes first"
            )
            return result
        merged = []
        for p in payloads:
            try:
                merged.extend(json.loads(p.read_text(encoding="utf-8")))
            except (json.JSONDecodeError, OSError) as exc:
                result.errors.append(f"bad hermes payload {p.name}: {exc}")
        if not merged:
            result.errors.append("no importable sessions in payloads")
            return result
        merged_path = artifact_dir / "hermes_import-merged.json"
        merged_path.write_text(json.dumps(merged, ensure_ascii=False), encoding="utf-8")
        python = find_hermes_python() or sys.executable
        proc = subprocess.run(
            [python, "-c", _IMPORT_SNIPPET, str(agent_root), str(merged_path)],
            capture_output=True,
            text=True,
        )
        stdout = proc.stdout.strip()
        try:
            outcome = json.loads(stdout) if stdout else {}
        except json.JSONDecodeError:
            outcome = {}
        if proc.returncode != 0 or not outcome.get("ok", True):
            for err in outcome.get("errors") or [proc.stderr.strip() or stdout[:500]]:
                result.errors.append(str(err))
            return result
        result.imported.append(f"{outcome.get('imported', 0)} session(s)")
        if outcome.get("skipped"):
            result.skipped.append(f"{outcome['skipped']} existing session(s) skipped")
        if result.imported:
            result.notes.append("resume with: hermes (sessions are in the hermes session list)")
        return result

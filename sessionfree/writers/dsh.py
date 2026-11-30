"""Writer: DeepSeek Harness (dsh).

Artifact: ``<project-encoded>/<session-id>/session.v3.jsonl.zstd`` (dsh's
canonical zstd-compressed event stream), a ``session-<id>.json`` projcache
summary, and a ``workspace.json`` registry delta. Installing writes into
``~/.dsh/sessions/`` / ``~/.dsh/storages/`` so ``dsh`` can list and resume
the session.
"""

from __future__ import annotations

import json
import uuid as uuid_mod
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..common import encode_project_dir_doubled, require_zstd, to_iso, zstd_compress_lines
from ..model import Message, Session
from .base import InstallResult, RenderedFile, Writer

DSH_HOME = Path.home() / ".dsh"
SESSIONS_DIR = DSH_HOME / "sessions"
STORAGES_DIR = DSH_HOME / "storages"
PROJCACHE_DIR = STORAGES_DIR / "session_projcache" / "sessions"
WORKSPACE_FILE = STORAGES_DIR / "workspace.json"

TIMEZONE = "Asia/Shanghai"


class DshWriter(Writer):
    name = "dsh"

    # ------------------------------------------------------------------ render

    @staticmethod
    def _default_dsh_provider() -> str:
        """Best-effort read of dsh's configured provider from settings.yaml.

        dsh routes model requests by provider name; reusing the source agent's
        API-type name here would leave the resumed session with an unroutable
        provider (stream idle timeouts on continue). Falls back to the first
        provider declared under ``llm-pi-ai.providers`` when no default is set,
        and to an empty string when dsh is not configured.
        """
        settings = DSH_HOME / "settings.yaml"
        try:
            import yaml

            data = yaml.safe_load(settings.read_text(encoding="utf-8")) or {}
            prov = (data.get("agent-default-model") or {}).get("provider")
            if isinstance(prov, str) and prov:
                return prov
            providers = (data.get("llm-pi-ai") or {}).get("providers") or {}
            for name in providers:
                if isinstance(name, str) and name:
                    return name
        except Exception:  # noqa: BLE001
            pass
        return ""

    @staticmethod
    def _dsh_running(port: int = 3080) -> bool:
        """True if something is listening on dsh's web port (best effort)."""
        import socket

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.3)
            try:
                # connect succeeds -> a server is listening
                return sock.connect_ex(("127.0.0.1", port)) == 0
            except OSError:
                return False

    def render(self, session: Session, opts: Optional[Dict[str, Any]] = None) -> List[RenderedFile]:
        require_zstd()
        sid = self._opt(opts, "as_id") or new_dsh_session_id()
        cwd = self._opt(opts, "cwd") or session.cwd or str(Path.cwd())
        title = self._opt(opts, "title") or session.title or ""
        preset = self._opt(opts, "sandbox_mode") or session.extra.get("sandbox_mode") or "workspace-write"
        policy = self._opt(opts, "approval_policy") or "ask"
        model = self._opt(opts, "model") or session.model or ""
        provider = self._opt(opts, "provider") or self._default_dsh_provider()
        include_plugin = bool(self._opt(opts, "include_plugin_messages"))

        created_ms = int((session.created_at or session.updated_at or 0) * 1000)
        events: List[Dict[str, Any]] = []
        seq = 0

        def ev(etype: str, data: Dict[str, Any], time_ms: Optional[int] = None,
               extra: Optional[Dict[str, Any]] = None) -> int:
            nonlocal seq
            e: Dict[str, Any] = {
                "type": etype,
                "seq": seq,
                "time": time_ms if time_ms is not None else created_ms,
                "data": data,
            }
            if extra:
                e.update(extra)
            events.append(e)
            seq += 1
            return seq - 1

        events.append(
            {
                "type": "session",
                "version": 3,
                "id": sid,
                "createdAt": created_ms,
                "cwd": cwd,
                "isSeeded": False,
                "delegationDepth": 0,
                "agentPreset": "standard",
            }
        )
        ev("permission/preset", {"preset": preset})
        ev("sandbox/mode", {"mode": preset})
        ev("approval/policy", {"policy": policy})

        system_prompt = self._opt(opts, "system_prompt") if self._opt(opts, "system_prompt") is not None else session.system_prompt
        turn_no = 0
        step_no = 0
        title_emitted = False
        for m in session.messages:
            if m.role == "user":
                if m.extra.get("dsh_type") == "system/message":
                    continue
                source = m.extra.get("source") or {}
                if source.get("kind") == "plugin" and not include_plugin:
                    continue
                turn_no += 1
                step_no = 1
                ts = int((m.timestamp or 0) * 1000) or created_ms
                msg = self._dsh_message(m, ts)
                ev("agent/inbox/spliced", {"target": "next-turn", "start": 0, "inserted": [msg]}, ts)
                ev("turn/start", {"turn": turn_no}, ts)
                ev("agent/inbox/spliced", {"target": "next-turn", "start": 0, "removedCount": 1, "inserted": []}, ts)
                ev("step/start", {"turn": turn_no, "step": step_no}, ts)
                if system_prompt:
                    ev(
                        "system/message",
                        {
                            "turn": turn_no,
                            "step": step_no,
                            "message": {
                                "role": "system",
                                "content": [{"type": "text", "text": system_prompt}],
                                "source": {"kind": "plugin", "plugin": "sessionfree-import"},
                                "id": str(uuid_mod.uuid4()),
                            },
                        },
                        ts,
                        extra={"surfaceOp": "append"},
                    )
                # surfaceOp must live at the event top level for v3 user/message
                user_seq = ev("user/message", msg, ts, extra={"surfaceOp": "append"})
                if title and not title_emitted:
                    ev("session/title", {"title": title, "messageSeqs": [user_seq],
                                         "source": {"kind": "fallback"}}, ts)
                    ev("session/title-llm-request", {"title": title, "kind": "import"}, ts)
                    title_emitted = True
                if model:
                    ev("model/selection", {"provider": provider, "model": model}, ts)
            elif m.role == "assistant":
                ts = int((m.timestamp or 0) * 1000) or created_ms
                msg = self._dsh_message(m, ts, model=model, provider=provider)
                # usage/stream live inside data; surfaceOp is top-level on all
                # v3 message events
                ev("assistant/message",
                   {"turn": turn_no or 1, "step": step_no or 1, "message": msg,
                    "usage": self._dsh_usage(m), "stream": []},
                   ts, extra={"surfaceOp": "append"})
                if not title_emitted and title:
                    ev("session/title", {"title": title, "messageSeqs": [],
                                         "source": {"kind": "fallback"}}, ts)
                    title_emitted = True
            elif m.role == "tool":
                ts = int((m.timestamp or 0) * 1000) or created_ms
                msg = self._dsh_message(m, ts, tool=True)
                ev("user/message", msg, ts, extra={"surfaceOp": "append"})
            elif m.role == "system":
                if not system_prompt:
                    system_prompt = m.text()
        if turn_no:
            ev("step/end", {"turn": turn_no, "step": step_no or 1}, int((session.updated_at or 0) * 1000) or created_ms)
            ev("turn/end", {"turn": turn_no}, int((session.updated_at or 0) * 1000) or created_ms)
        if not any(e.get("type") == "agent/inbox/spliced" and e.get("data", {}).get("inserted") for e in events):
            # ensure at least one user turn so the session is not empty
            ts = created_ms
            msg = {
                "content": [{"type": "text", "text": title or "(imported empty session)"}],
                "source": {"kind": "user", "rpcId": str(uuid_mod.uuid4()), "clientTimeZone": TIMEZONE},
                "role": "user",
                "id": str(uuid_mod.uuid4()),
            }
            ev("agent/inbox/spliced", {"target": "next-turn", "start": 0, "inserted": [msg]}, ts)
            ev("turn/start", {"turn": 1}, ts)
            ev("step/start", {"turn": 1, "step": 1}, ts)
            ev("user/message", msg, ts, extra={"surfaceOp": "append"})
            ev("step/end", {"turn": 1, "step": 1}, ts)
            ev("turn/end", {"turn": 1}, ts)

        jsonl = "".join(json.dumps(e, ensure_ascii=False, separators=(",", ":")) + "\n" for e in events)
        compressed = zstd_compress_lines(jsonl)
        encoded = encode_project_dir_doubled(cwd)
        rel = f"{encoded}/{sid}/session.v3.jsonl.zstd"
        files: List[RenderedFile] = [RenderedFile(rel_path=rel, data=compressed)]
        # projcache summary (dsh derives this from the event stream on demand;
        # we write a valid-shaped snapshot for consistency)
        proj = self._projcache(session, sid, cwd, title, model, created_ms, turn_no)
        files.append(
            RenderedFile(
                rel_path=f"session_projcache/session-{sid.removeprefix('session-')}.json",
                data=json.dumps(proj, ensure_ascii=False, indent=1).encode("utf-8"),
            )
        )
        return files

    @staticmethod
    def _dsh_message(m: Message, ts: int, model: str = "", provider: str = "", tool: bool = False) -> Dict[str, Any]:
        blocks: List[Dict[str, Any]] = []
        if m.role == "tool" or tool:
            text = m.text()
            return {
                "content": [{"type": "text", "text": text}],
                "source": {
                    "kind": "tool",
                    "toolName": m.tool_name or "tool",
                    "toolCallId": m.tool_call_id or "",
                    "clientTimeZone": TIMEZONE,
                },
                "role": "user",
                "id": str(uuid_mod.uuid4()),
            }
        for b in m.content:
            if b.type == "text" and b.text:
                blocks.append({"type": "text", "text": b.text})
            elif b.type in ("thinking", "reasoning") and b.text:
                blocks.append({"type": "reasoning", "text": b.text})
            elif b.type == "tool_use":
                blocks.append(
                    {"type": "tool_use", "id": b.id, "name": b.name,
                     "input": b.arguments if b.arguments is not None else {}}
                )
            elif b.type == "tool_result":
                blocks.append(
                    {"type": "tool_result", "tool_use_id": b.tool_use_id, "content": b.text, "is_error": b.is_error}
                )
        if not blocks and m.raw_text:
            blocks.append({"type": "text", "text": m.raw_text})
        if not blocks:
            blocks.append({"type": "text", "text": m.text()})
        msg: Dict[str, Any] = {"role": m.role, "content": blocks, "id": str(uuid_mod.uuid4())}
        if m.role == "assistant" and (model or m.model):
            msg["source"] = {"kind": "model", "provider": provider, "model": m.model or model}
        elif m.role == "user":
            msg["source"] = {"kind": "user", "rpcId": str(uuid_mod.uuid4()), "clientTimeZone": TIMEZONE}
        return msg

    @staticmethod
    def _dsh_usage(m: Message) -> Dict[str, int]:
        usage = m.usage or {}
        return {
            "inputTokens": int(usage.get("input_tokens") or usage.get("input") or 0),
            "outputTokens": int(usage.get("output_tokens") or usage.get("output") or 0),
            "totalTokens": int(usage.get("total_tokens") or usage.get("totalTokens")
                               or usage.get("total") or 0),
        }

    @staticmethod
    def _projcache(session: Session, sid: str, cwd: str, title: str, model: str,
                   created_ms: int, turn_no: int) -> Dict[str, Any]:
        messages = [m for m in session.messages if m.role in ("user", "assistant")]
        turns = []
        cur = None
        for m in messages:
            if m.role == "user":
                cur = {"prompt": m.text(), "response": ""}
                turns.append(cur)
            elif cur is not None and m.role == "assistant":
                cur["response"] = m.text()
        rows: Dict[str, Any] = {
            "title": {"ver": 1, "seq": 1, "val": title},
            "sandboxMode": {"ver": 1, "seq": 1, "val": "workspace-write"},
            "agentPreset": {"ver": 1, "seq": 1, "val": "standard"},
            "modelSelection": {
                "ver": 1,
                "seq": 1,
                "val": {"lastUsed": {"provider": "openai-completions", "model": model}, "pending": None},
            },
            "sessionListMetadata": {"ver": 1, "seq": 1, "val": {"blank": False, "lastPromptAt": created_ms}},
            "turnBoundary": {
                "ver": 2,
                "seq": 1,
                "val": {"openTurnStartSeq": None, "lastStepStartSeq": None,
                        "lastStepBoundary": {"kind": "end", "seq": None}, "lastTurn": turn_no},
            },
            "sessionStats": {
                "ver": 1,
                "seq": 1,
                "val": {"turns": turn_no, "steps": turn_no, "llmMs": 0, "toolMs": 0, "ttftMs": 0},
            },
            "turnOutline": {"ver": 1, "seq": 1, "val": {"turns": turns, "draft": ""}},
            "inbox": {"ver": 1, "seq": 1, "val": {"next-turn": [], "next-step": []}},
            "plan": {"ver": 1, "seq": 1, "val": {"active": False, "wanted": None, "running": None,
                                                 "activeAtLastHeader": False}},
            "subagent": {"ver": 1, "seq": 1, "val": {}},
        }
        return {
            "version": 7,
            "record": {
                "identity": {
                    "formatVersion": 3,
                    "createdAt": created_ms,
                    "cwd": cwd,
                    "isSeeded": False,
                    "inheritedEventCount": 0,
                },
                "rows": rows,
            },
        }

    # ------------------------------------------------------------------ install

    def install(self, artifact_dir: Path, opts: Optional[Dict[str, Any]] = None) -> InstallResult:
        result = InstallResult()
        zstd_files = sorted(artifact_dir.rglob("session.v3.jsonl.zstd"))
        if not zstd_files:
            result.errors.append("no dsh session.v3.jsonl.zstd artifacts found")
            return result
        # A running dsh holds an in-memory seq counter; overwriting its session
        # files from outside makes it flush a seq-gapped (corrupt) log on the
        # next turn. Refuse to write while dsh is up unless explicitly forced.
        if self._dsh_running() and not self._opt(opts, "force"):
            result.errors.append(
                "dsh appears to be running (port 3080 in use). Stop it before "
                "migrating into dsh, or pass force=True. Writing session files "
                "while dsh runs corrupts them (seq-gap on the next turn)."
            )
            return result
        dry_run = bool(self._opt(opts, "dry_run"))
        for f in zstd_files:
            # artifact layout: <encoded-cwd>/<session-id>/session.v3.jsonl.zstd
            target = SESSIONS_DIR / f.relative_to(artifact_dir)
            session_dir = target.parent
            if dry_run:
                result.imported.append(str(target))
                continue
            if target.exists():
                result.skipped.append(str(target))
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(f.read_bytes())
            result.imported.append(str(target))
            # projcache
            proj_files = list(artifact_dir.rglob("session_projcache/session-*.json"))
            for pf in proj_files:
                pt = PROJCACHE_DIR / pf.name
                if not pt.exists():
                    pt.parent.mkdir(parents=True, exist_ok=True)
                    pt.write_bytes(pf.read_bytes())
            # register this session (not just the last one) in workspace.json
            self._register_workspace(session_dir, result)
        if result.imported:
            result.notes.append("resume with: dsh (the session shows up in the workspace session list)")
        return result

    @staticmethod
    def _register_workspace(session_dir: Optional[Path], result: InstallResult) -> None:
        """Register the new session in dsh's workspace registry."""
        if session_dir is None:
            return
        sid = session_dir.name
        # cwd is not stored in the file name; derive from the projcache if
        # available, else from the rendered session header
        cwd = ""
        proj = PROJCACHE_DIR / f"session-{sid.removeprefix('session-')}.json"
        if proj.exists():
            try:
                data = json.loads(proj.read_text(encoding="utf-8"))
                cwd = (data.get("record") or {}).get("identity", {}).get("cwd") or ""
            except (json.JSONDecodeError, OSError):
                cwd = ""
        if not WORKSPACE_FILE.exists():
            return
        try:
            ws = json.loads(WORKSPACE_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return
        changed = False
        global_ = ws.setdefault("global", {})
        workspace_ids = global_.setdefault("workspaceIds", [])
        tables = ws.setdefault("tables", {})
        workspaces = tables.setdefault("workspaces", {})
        target_key = None
        for key, ent in workspaces.items():
            if isinstance(ent, dict) and ent.get("path") == cwd:
                target_key = key
                break
        if target_key is None:
            target_key = str(uuid_mod.uuid4())
            now_iso = to_iso()
            workspaces[target_key] = {
                "path": cwd,
                "title": Path(cwd).name if cwd else "imported",
                "sessionIds": [],
                "createdAt": now_iso,
                "updatedAt": now_iso,
            }
            if target_key not in workspace_ids:
                workspace_ids.append(target_key)
            changed = True
        entry = workspaces[target_key]
        sids = entry.setdefault("sessionIds", [])
        if sid not in sids:
            sids.append(sid)
            changed = True
        if changed:
            entry["updatedAt"] = to_iso()
            try:
                WORKSPACE_FILE.write_text(json.dumps(ws, ensure_ascii=False, indent=1), encoding="utf-8")
                result.notes.append(f"registered session {sid} in {WORKSPACE_FILE}")
            except OSError as exc:
                result.errors.append(f"could not update workspace.json: {exc}")


def new_dsh_session_id() -> str:
    return f"session-{uuid_mod.uuid4()}"

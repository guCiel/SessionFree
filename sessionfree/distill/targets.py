"""Landing targets: write distilled knowledge into a specific agent's memory.

Agent-specific, unlike :mod:`render` (which is neutral). Hermes memory is
file-based: ``~/.hermes/memories/MEMORY.md`` and ``USER.md``, entries separated
by a lone ``§`` line. We *reconcile* rather than blindly append:

* each sfree-written entry carries a hidden ``<!-- sfree:fp=... -->`` marker;
* active items missing from the file are added;
* previously-written entries whose items are gone (superseded/removed) are
  pulled out;
* the user's own hand-written entries (no marker) are never touched.

Writing to a live file another tool manages is risky, so the caller controls
whether to actually write and whether to back up first.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .schema import DistillItem, DistillStore

HERMES_MEMORIES = Path.home() / ".hermes" / "memories"
_SEP = "\n§\n"
_MARKER_RE = re.compile(r"<!--\s*sfree:fp=([0-9a-f]+)\s*-->")

_TYPE_LABELS = {
    "decision": "决策", "preference": "偏好", "pitfall": "踩坑",
    "bugfix": "修复", "command": "命令",
}


def _split_entries(text: str) -> List[str]:
    return [e.strip() for e in text.split("§") if e.strip()]


def _join_entries(entries: List[str]) -> str:
    return (_SEP.join(entries) + "\n") if entries else ""


def _entry_text(it: DistillItem) -> str:
    label = _TYPE_LABELS.get(it.type, it.type)
    head = it.title or it.summary or it.subject
    body = it.summary if it.summary and it.summary != head else ""
    text = f"[{label}] {head}" + (f"：{body}" if body else "")
    if it.type == "command" and it.command:
        text += f" 命令: {it.command}"
    elif it.how_to_apply and it.how_to_apply != body:
        text += f" 用法: {it.how_to_apply}"
    return re.sub(r"\s+", " ", text).strip()


def _desired(store: DistillStore, min_score: float) -> Tuple[List[DistillItem], List[DistillItem]]:
    """Split active items into (USER.md items, MEMORY.md items) above threshold."""
    user, memory = [], []
    for it in store.active_items():
        if it.score < min_score:
            continue
        (user if it.type == "preference" else memory).append(it)
    return user, memory


def _reconcile(path: Path, items: List[DistillItem], write: bool) -> Dict:
    existing = _split_entries(path.read_text(encoding="utf-8")) if path.exists() else []
    user_entries = [e for e in existing if not _MARKER_RE.search(e)]
    old_managed_fps = {m.group(1) for e in existing for m in [_MARKER_RE.search(e)] if m}

    managed = [f"{_entry_text(it)} <!-- sfree:fp={it.fingerprint} -->" for it in items]
    desired_fps = {it.fingerprint for it in items}

    plan = {
        "path": str(path),
        "added": sorted(desired_fps - old_managed_fps),
        "removed": sorted(old_managed_fps - desired_fps),
        "kept_user": len(user_entries),
        "total_after": len(user_entries) + len(managed),
    }
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_join_entries(user_entries + managed), encoding="utf-8")
    return plan


def land_hermes(
    store: DistillStore,
    min_score: float = 0.7,
    write: bool = False,
    backup: bool = True,
    memories_dir: Optional[Path] = None,
) -> Dict:
    """Reconcile the store's active items into hermes MEMORY.md / USER.md.

    By default (``write=False``) only computes the plan. With ``write=True`` it
    rewrites the files, backing each up first unless ``backup=False``.
    """
    base = Path(memories_dir) if memories_dir else HERMES_MEMORIES
    user_items, memory_items = _desired(store, min_score)
    user_md, memory_md = base / "USER.md", base / "MEMORY.md"

    backups = []
    if write and backup:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        for p in (user_md, memory_md):
            if p.exists():
                bak = p.with_suffix(f".md.sfree-bak-{stamp}")
                bak.write_bytes(p.read_bytes())
                backups.append(str(bak))

    return {
        "write": write,
        "backups": backups,
        "USER.md": _reconcile(user_md, user_items, write),
        "MEMORY.md": _reconcile(memory_md, memory_items, write),
    }

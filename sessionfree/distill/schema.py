"""``sessionfree.distill.v1`` data model and merge logic.

A :class:`DistillStore` is an append-only knowledge file: distilled
:class:`DistillItem` entries plus per-session *cursors* (how far each source
session has been processed). Merging is the heart of the model:

* **fingerprint** keeps re-runs idempotent -- the same signal never produces a
  duplicate item, even if its messages are reprocessed.
* **subject + stance** drive conflict resolution -- when a newer item opposes an
  older one about the same subject, the newer becomes ``active`` and the older
  is marked ``superseded`` (kept, never deleted) so the opinion history stays
  queryable.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

SCHEMA_VERSION = "sessionfree.distill.v1"

ITEM_TYPES = ("bugfix", "command", "pitfall", "decision", "preference")

# item lifecycle
STATUS_ACTIVE = "active"
STATUS_SUPERSEDED = "superseded"
STATUS_NEEDS_CONFIRMATION = "needs_confirmation"


def fingerprint(session_id: str, item_type: str, trigger_ids: List[str]) -> str:
    """Stable identity for a distilled signal.

    Hashes only deterministic facts (source session, type, the message ids that
    triggered extraction) -- never the LLM-generated prose, which varies run to
    run and would defeat deduplication.
    """
    key = f"{session_id}\x1f{item_type}\x1f{'|'.join(sorted(trigger_ids))}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


@dataclass
class DistillItem:
    id: str
    type: str
    fingerprint: str
    # human-facing
    title: str = ""
    summary: str = ""
    why: str = ""
    how_to_apply: str = ""
    command: Optional[str] = None  # for type == "command"
    # conflict / merge
    subject: str = ""                 # normalized anchor; only same-subject items can conflict
    stance: str = "neutral"           # positive | negative | neutral
    condition: Optional[str] = None   # qualifier -> differing conditions are NOT a conflict
    status: str = STATUS_ACTIVE
    supersedes: List[str] = field(default_factory=list)
    superseded_by: Optional[str] = None
    # provenance
    score: float = 0.0
    tags: List[str] = field(default_factory=list)
    observed_at: Optional[float] = None  # epoch secs from the ORIGINAL message, not distill time
    evidence: Dict[str, Any] = field(default_factory=dict)  # {session_id, message_ids:[...]}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "fingerprint": self.fingerprint,
            "title": self.title,
            "summary": self.summary,
            "why": self.why,
            "how_to_apply": self.how_to_apply,
            "command": self.command,
            "subject": self.subject,
            "stance": self.stance,
            "condition": self.condition,
            "status": self.status,
            "supersedes": self.supersedes,
            "superseded_by": self.superseded_by,
            "score": self.score,
            "tags": self.tags,
            "observed_at": self.observed_at,
            "evidence": self.evidence,
        }

    @staticmethod
    def from_dict(d: Dict[str, Any]) -> "DistillItem":
        return DistillItem(
            id=d["id"],
            type=d.get("type", ""),
            fingerprint=d.get("fingerprint", ""),
            title=d.get("title", ""),
            summary=d.get("summary", ""),
            why=d.get("why", ""),
            how_to_apply=d.get("how_to_apply", ""),
            command=d.get("command"),
            subject=d.get("subject", ""),
            stance=d.get("stance", "neutral"),
            condition=d.get("condition"),
            status=d.get("status", STATUS_ACTIVE),
            supersedes=list(d.get("supersedes") or []),
            superseded_by=d.get("superseded_by"),
            score=float(d.get("score") or 0.0),
            tags=list(d.get("tags") or []),
            observed_at=d.get("observed_at"),
            evidence=d.get("evidence") or {},
        )


def _opposing(a: str, b: str) -> bool:
    """Two stances conflict only when one is positive and the other negative."""
    return {a, b} == {"positive", "negative"}


def _same_condition(a: Optional[str], b: Optional[str]) -> bool:
    """Differing non-empty conditions mean 'context-dependent', i.e. NOT a conflict."""
    if a and b:
        return a.strip().lower() == b.strip().lower()
    return True  # one side unconditional -> treat as same context


@dataclass
class DistillStore:
    agent: str = ""
    cursors: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    items: List[DistillItem] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    # lazily-built indexes keeping merge O(1) per candidate instead of O(n)
    _fps: Optional[set] = field(default=None, init=False, repr=False, compare=False)
    _max_num: int = field(default=0, init=False, repr=False, compare=False)
    _subj: Optional[Dict] = field(default=None, init=False, repr=False, compare=False)

    def _ensure_index(self) -> None:
        if self._fps is not None:
            return
        self._fps = set()
        self._max_num = 0
        self._subj = {}
        for it in self.items:
            self._fps.add(it.fingerprint)
            if it.id.startswith("d-"):
                try:
                    self._max_num = max(self._max_num, int(it.id[2:]))
                except ValueError:
                    pass
            if it.status == STATUS_ACTIVE and it.subject:
                self._subj.setdefault((it.type, it.subject), []).append(it)

    def _invalidate_index(self) -> None:
        self._fps = None
        self._subj = None

    # ---- cursors (incremental watermark) -------------------------------
    def cursor_for(self, session_id: str) -> Optional[int]:
        c = self.cursors.get(session_id)
        return c.get("last_message_id") if c else None

    def set_cursor(self, session_id: str, last_message_id: int) -> None:
        self.cursors[session_id] = {
            "last_message_id": int(last_message_id),
            "distilled_at": time.time(),
        }

    def clear_cursor(self, session_id: str) -> None:
        self.cursors.pop(session_id, None)

    def remove_session(self, session_id: str) -> int:
        """Drop every item distilled from *session_id* and heal references.

        Used by ``--rebuild`` so reprocessing truly rebuilds a session's items
        (e.g. replacing heuristic items with LLM ones) instead of having the new
        items deduped against the stale ones. References are healed so the store
        stays consistent:

        * a removed id is pruned from any surviving item's ``supersedes`` list;
        * if a surviving item was ``superseded_by`` a now-removed item, it is
          restored to ``active`` -- the opinion that overrode it is gone.
        """
        removed = {it.id for it in self.items
                   if (it.evidence or {}).get("session_id") == session_id}
        if not removed:
            return 0
        self.items = [it for it in self.items if it.id not in removed]
        for it in self.items:
            if it.supersedes:
                it.supersedes = [sid for sid in it.supersedes if sid not in removed]
            if it.superseded_by in removed:
                it.superseded_by = None
                it.status = STATUS_ACTIVE
        self._invalidate_index()
        self.updated_at = time.time()
        return len(removed)

    def _by_id(self, item_id: str) -> Optional[DistillItem]:
        return next((it for it in self.items if it.id == item_id), None)

    # ---- merge ---------------------------------------------------------
    def merge(self, new_items: List[DistillItem]) -> Dict[str, int]:
        """Add *new_items*, deduping by fingerprint and resolving conflicts.

        Returns a small stats dict: added / duplicate / superseded.
        """
        self._ensure_index()
        stats = {"added": 0, "duplicate": 0, "superseded": 0}
        for cand in new_items:
            if cand.fingerprint in self._fps:
                stats["duplicate"] += 1
                continue
            self._max_num += 1
            cand.id = f"d-{self._max_num:03d}"
            self._resolve_conflict(cand, stats)
            self.items.append(cand)
            self._fps.add(cand.fingerprint)
            if cand.status == STATUS_ACTIVE and cand.subject:
                self._subj.setdefault((cand.type, cand.subject), []).append(cand)
            stats["added"] += 1
        self.updated_at = time.time()
        return stats

    def _resolve_conflict(self, cand: DistillItem, stats: Dict[str, int]) -> None:
        if not cand.subject:
            return
        candidates = self._subj.get((cand.type, cand.subject), [])
        rivals = [
            it for it in candidates
            if it.status == STATUS_ACTIVE
            and _opposing(it.stance, cand.stance)
            and _same_condition(it.condition, cand.condition)
        ]
        for old in rivals:
            cand_t = cand.observed_at or 0.0
            old_t = old.observed_at or 0.0
            if cand_t >= old_t:
                # newer opinion wins; old kept as history
                old.status = STATUS_SUPERSEDED
                old.superseded_by = cand.id
                cand.supersedes.append(old.id)
                stats["superseded"] += 1
            else:
                # the incoming item is actually older than what we have
                cand.status = STATUS_SUPERSEDED
                cand.superseded_by = old.id
                old.supersedes.append(cand.id)

    def active_items(self) -> List[DistillItem]:
        return [it for it in self.items if it.status == STATUS_ACTIVE]

    # ---- serialization -------------------------------------------------
    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema": SCHEMA_VERSION,
            "source": {"agent": self.agent},
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "cursors": self.cursors,
            "items": [it.to_dict() for it in self.items],
        }

    @staticmethod
    def from_dict(d: Dict[str, Any]) -> "DistillStore":
        src = d.get("source") or {}
        return DistillStore(
            agent=src.get("agent", ""),
            cursors=d.get("cursors") or {},
            items=[DistillItem.from_dict(x) for x in d.get("items") or []],
            created_at=d.get("created_at") or time.time(),
            updated_at=d.get("updated_at") or time.time(),
        )

    @staticmethod
    def load(path: Path) -> "DistillStore":
        p = Path(path)
        if not p.exists():
            return DistillStore()
        data = json.loads(p.read_text(encoding="utf-8"))
        return DistillStore.from_dict(data)

    def save(self, path: Path) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

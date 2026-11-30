"""Orchestration: read -> extract -> reduce -> score -> merge -> persist.

Incrementality rests on two independent mechanisms:

* **cursor** (efficiency): per session, remember the last processed message id
  and only trigger rules on newer messages. hermes message ids are integer and
  monotonic within a session, so the watermark is reliable.
* **fingerprint** (correctness): even if messages are reprocessed (``rebuild``,
  lost cursor, overlapping context windows), identical signals never produce a
  duplicate item -- :meth:`DistillStore.merge` drops matching fingerprints.

For a full-corpus run, extraction/reduction happens per session (cheap), but
candidates are pooled and scored *globally* so the (slow) scorer sees large
batches and can run them concurrently, instead of one tiny per-session batch
at a time.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ..readers import get_reader
from ..model import Session
from .rules import Candidate, extract
from .reduce import reduce_candidates
from .scorer import HeuristicScorer, Scorer, score_all
from .schema import DistillStore


def default_store_path(agent: str) -> Path:
    return Path.home() / ".sessionfree" / f"{agent}.distill.json"


def _max_message_id(session: Session) -> Optional[int]:
    best: Optional[int] = None
    for m in session.messages:
        try:
            nid = int(m.id) if m.id is not None else None
        except (TypeError, ValueError):
            nid = None
        if nid is not None and (best is None or nid > best):
            best = nid
    return best


def _collect(
    store: DistillStore,
    reader,
    agent: str,
    session_id: str,
    rebuild: bool,
    reduce_on: bool,
) -> Tuple[List[Candidate], int, Optional[int], Optional[int]]:
    """Extract+reduce one session's candidates and advance its cursor.

    Returns (candidates, removed, since_id, cursor). No scoring, no merge.
    """
    session = reader.read(session_id)
    store.agent = store.agent or agent

    removed = store.remove_session(session_id) if rebuild else 0
    if rebuild:
        store.clear_cursor(session_id)
    since_id = store.cursor_for(session_id)

    cands = extract(session, since_id=since_id)
    if reduce_on:
        cands, _ = reduce_candidates(cands)

    max_id = _max_message_id(session)
    if max_id is not None:
        store.set_cursor(session_id, max_id)
    return cands, removed, since_id, max_id


def distill_session(
    agent: str,
    session_id: str,
    store_path: Optional[Path] = None,
    scorer: Optional[Scorer] = None,
    rebuild: bool = False,
    min_score: float = 0.0,
    reduce_on: bool = True,
) -> Dict:
    """Distill one session into the store. Returns a stats dict."""
    store_path = Path(store_path) if store_path else default_store_path(agent)
    scorer = scorer or HeuristicScorer(min_score=min_score)

    store = DistillStore.load(store_path)
    cands, removed, since_id, cursor = _collect(
        store, get_reader(agent), agent, session_id, rebuild, reduce_on
    )
    items = score_all(cands, scorer)
    stats = store.merge(items)
    store.save(store_path)
    return {
        "session_id": session_id,
        "candidates": len(cands),
        "scored": len(items),
        "since_id": since_id,
        "cursor": cursor,
        "removed": removed,
        **stats,
        "store": str(store_path),
    }


def distill_all(
    agent: str,
    store_path: Optional[Path] = None,
    scorer: Optional[Scorer] = None,
    rebuild: bool = False,
    min_score: float = 0.0,
    filter_cwd: Optional[str] = None,
    days: Optional[int] = None,
    max_n: Optional[int] = None,
    progress=None,
    score_progress=None,
    reduce_on: bool = True,
) -> Dict:
    """Distill every (optionally filtered) session of *agent* into one store.

    Two phases: (1) per-session extract+reduce, pooling all candidates;
    (2) one global scoring pass over the pool (large concurrent batches), then
    a single merge + save.
    """
    import time

    store_path = Path(store_path) if store_path else default_store_path(agent)
    scorer = scorer or HeuristicScorer(min_score=min_score)
    reader = get_reader(agent)

    infos = reader.discover()
    if filter_cwd:
        fc = str(filter_cwd).rstrip("/")
        infos = [i for i in infos if (i.cwd or "").startswith(fc)]
    if days is not None:
        cutoff = time.time() - days * 86400
        infos = [i for i in infos if (i.updated or 0) >= cutoff]
    infos.sort(key=lambda x: x.updated or 0, reverse=True)
    if max_n:
        infos = infos[:max_n]

    store = DistillStore.load(store_path)
    store.agent = store.agent or agent

    total = len(infos)
    pool: List[Candidate] = []
    agg = {"sessions": 0, "candidates": 0, "total": total, "errors": []}
    # phase 1: extract + reduce (cheap, per session)
    for n, info in enumerate(infos, 1):
        try:
            cands, _, _, _ = _collect(store, reader, agent, info.id, rebuild, reduce_on)
            pool.extend(cands)
            agg["sessions"] += 1
            agg["candidates"] += len(cands)
            if progress:
                progress(n, total, info.id, len(cands))
        except Exception as exc:  # noqa: BLE001  -- one bad session must not abort the batch
            agg["errors"].append(f"{info.id}: {exc}")
            if progress:
                progress(n, total, info.id, -1)

    # phase 2: one global scoring pass, then merge once
    items = scorer.score_candidates(pool, progress=score_progress)
    stats = store.merge(items)
    agg.update(stats)
    agg["scored"] = len(items)
    store.save(store_path)
    agg["store"] = str(store_path)
    return agg

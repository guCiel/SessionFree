"""Distillation layer: turn session history into reusable, long-lived knowledge.

Sits on top of the readers/IR: a reader normalizes an agent's on-disk session
into :class:`~sessionfree.model.Session`; this package extracts the parts worth
keeping (bug fixes, commands, pitfalls, decisions, preferences) and writes them
to a ``sessionfree.distill.v1`` JSON store.

Pipeline::

    Session ──rules.extract──▶ candidates ──scorer.score──▶ items
                                                              │
                              DistillStore ◀──merge (dedup + supersede)──┘

The store is incremental: a per-session cursor skips already-processed
messages, and a per-item fingerprint keeps re-runs idempotent.
"""

from .schema import DistillItem, DistillStore, SCHEMA_VERSION
from .rules import Candidate, extract
from .reduce import reduce_candidates
from .scorer import Scorer, HeuristicScorer, LLMScorer
from .pipeline import distill_session, distill_all
from .render import render_markdown
from .targets import land_hermes
from . import config

__all__ = [
    "DistillItem",
    "DistillStore",
    "SCHEMA_VERSION",
    "Candidate",
    "extract",
    "reduce_candidates",
    "Scorer",
    "HeuristicScorer",
    "LLMScorer",
    "distill_session",
    "distill_all",
    "render_markdown",
    "land_hermes",
    "config",
]

"""Consumption side: render active items into an agent-neutral knowledge block.

The store is for storage/query (verbose, keeps superseded history, machine
fields). An agent can't read that raw. This turns the ``active`` items into a
compact Markdown block -- grouped by type, prose only -- suitable for injecting
into an agent's memory / system preamble at the start of a new session.

Deliberately agent-neutral: it produces text. Where that text physically lands
(a CLAUDE.md-style file, a hermes memory, an injected system message) is a
separate wiring step per target agent.
"""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from .schema import DistillItem, DistillStore

# type -> human section heading (user-facing language)
_TYPE_LABELS = {
    "decision": "决策",
    "preference": "偏好",
    "pitfall": "踩坑",
    "bugfix": "修复",
    "command": "命令",
}
_TYPE_ORDER = ["preference", "pitfall", "decision", "bugfix", "command"]


def _fmt_date(ts: Optional[float]) -> str:
    if not ts:
        return ""
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
    except (OSError, OverflowError, ValueError):
        return ""


def _render_item(it: DistillItem) -> List[str]:
    date = _fmt_date(it.observed_at)
    head = it.title or it.summary or it.subject or "(无标题)"
    suffix = f"  ({date})" if date else ""
    lines = [f"- **{head}**{suffix}"]
    if it.summary and it.summary != head:
        lines.append(f"  {it.summary}")
    if it.type == "command" and it.command:
        lines.append("  ```")
        for cl in it.command.splitlines():
            lines.append(f"  {cl}")
        lines.append("  ```")
    elif it.how_to_apply and it.how_to_apply != it.summary:
        lines.append(f"  用法: {it.how_to_apply}")
    return lines


def render_markdown(
    store: DistillStore,
    min_score: float = 0.0,
    types: Optional[List[str]] = None,
    title: str = "从历史会话沉淀的知识",
) -> str:
    """Render the store's active items as a grouped Markdown knowledge block."""
    items = [
        it for it in store.active_items()
        if it.score >= min_score and (not types or it.type in types)
    ]
    if not items:
        return f"# {title}\n\n_(暂无可用条目)_\n"

    by_type = {}
    for it in items:
        by_type.setdefault(it.type, []).append(it)

    out: List[str] = [
        f"# {title}",
        f"_来源 agent: {store.agent or '-'} · {len(items)} 条 · 生成于 "
        f"{datetime.now().strftime('%Y-%m-%d')}_",
        "",
    ]
    ordered = [t for t in _TYPE_ORDER if t in by_type]
    ordered += [t for t in by_type if t not in _TYPE_ORDER]
    for t in ordered:
        group = sorted(by_type[t], key=lambda x: x.score, reverse=True)
        out.append(f"## {_TYPE_LABELS.get(t, t)}")
        for it in group:
            out.extend(_render_item(it))
        out.append("")
    return "\n".join(out).rstrip() + "\n"

"""Program-side pre-filter: cheaply cut candidates before the (costly) scorer.

This is the middle stage of the hybrid pipeline -- rules locate (high recall),
``reduce`` throws away the obvious junk with zero model cost, and only the
survivors reach the scorer / LLM.

Dropped as non-knowledge:

* injected / session-scoped text -- context-compaction handoffs, "本次会话全程
  有效" instructions, attached-context dumps (never durable cross-session);
* tool-output noise -- raw JSON results, line-numbered file dumps;
* throwaway / inspection commands -- inline ``python3 -c`` / heredocs, and
  one-off ``ls``/``echo``/``cat`` probes;
* near-duplicates -- same normalized signature, collapsed across types.
"""

from __future__ import annotations

import collections
import re
from typing import Dict, List, Tuple

from .rules import Candidate

# a command that only makes sense once (inline script, not a reusable invocation)
_THROWAWAY_RE = re.compile(r"<<|\bpython3?\s+-c\b|\bpython3?\s+-\s|\bnode\s+-e\b|\bperl\s+-e\b")
# trivial inspection commands: real but not reusable knowledge
_TRIVIAL_CMDS = {
    "ls", "echo", "pwd", "cat", "cd", "head", "tail", "which", "test", "true",
    "false", "sleep", "clear", "date", "whoami", "env", "printenv", "wc", "stat",
}
# one-off operations / fetches / file ops / inspection -> not durable knowledge
_ONEOFF_CMDS = {
    "curl", "wget", "rm", "mv", "cp", "scp", "rsync", "git", "ssh", "kill",
    "pkill", "ps", "grep", "find", "sed", "awk", "mkdir", "chmod", "chown",
    "touch", "tar", "unzip", "zip", "open", "du", "df", "ln", "diff", "nc",
    "telnet", "ping", "export", "source",
}
# injected/compaction/session-scoped markers -> not durable knowledge (any type)
_INJECTED_MARKERS = (
    "context compaction", "reference only", "earlier turns were compacted",
    "handoff from a prev", "attached context", "@file:",
    "本次会话", "本次对话", "全程有效", "执行约定", "系统提示", "以下为历史对话摘要",
)
# trigger text that is just a tool's structured output
_TOOL_JSON_RE = re.compile(
    r'^\s*[\{\[].*"(output|exit_code|error|success|content|status|phase|message|artifacts|name|description)"'
)
# tool-result wrapper tags (browser/terminal snapshots etc.)
_TOOL_WRAP_RE = re.compile(r"<\s*/?\s*untrusted_tool_result|tool_result\s+source=|<\s*browser_")
# line-numbered file dump, e.g. "1|#!/usr/bin/env python3"
_FILE_DUMP_RE = re.compile(r"(^|\n)\s*\d+\|")
_MIN_TEXT = 12


def _trigger_text(c: Candidate) -> str:
    tset = set(c.trigger_ids)
    for m in c.window:
        if m.id in tset:
            return m.text()
    return c.window[0].text() if c.window else ""


def _norm_sig(s: str) -> str:
    s = re.sub(r"https?://\S+", "U", s or "")
    s = re.sub(r"\d+", "N", s)
    s = re.sub(r"[\"'`]", "", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s[:60]


def _first_token(cmd: str) -> str:
    """First real command head, skipping leading comment/blank lines and shell
    keywords, so ``# note\\ncurl ...`` resolves to ``curl``."""
    for line in (cmd or "").splitlines():
        line = line.strip().lstrip("$ ").strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"[\w./-]+", line)
        head = (m.group(0) if m else "").rsplit("/", 1)[-1].lower()
        if head in ("if", "then", "do", "for", "while", "else", "elif", "{", "("):
            continue
        return head
    return ""


def _drop_command(cmd: str) -> str:
    """Classify a command; return a drop-reason or '' to keep as reusable."""
    if _THROWAWAY_RE.search(cmd):
        return "throwaway-script"
    head = _first_token(cmd)
    if head in _TRIVIAL_CMDS:
        return "trivial-inspection"
    if head in _ONEOFF_CMDS:
        return "one-off-op"
    if head in ("python", "python3") and re.search(r"\.py(\s|$)", cmd) and " -m " not in f" {cmd} ":
        return "one-off-script-run"
    if head in ("pip", "pip3") and re.search(r"\b(index|show|list|freeze|search)\b", cmd):
        return "pkg-inspection"
    if "py_compile" in cmd:
        return "one-off-check"
    return ""


def _drop_reason(c: Candidate, text: str) -> str:
    low = text.lower()
    if any(m in low for m in _INJECTED_MARKERS):
        return "injected/session-scoped"
    if c.type == "command":
        # execute_code runs inline Python -- that's a code snippet, not a
        # reusable command, and the user excluded code snippets from scope
        if "execute_code" in c.tags:
            return "inline-code"
        return _drop_command(c.command or "")
    if _TOOL_JSON_RE.search(text) or _FILE_DUMP_RE.search(text) or _TOOL_WRAP_RE.search(text):
        return "tool-output-noise"
    if len(text.strip()) < _MIN_TEXT:
        return "too-short"
    return ""


def reduce_candidates(cands: List[Candidate]) -> Tuple[List[Candidate], Dict[str, int]]:
    """Return (survivors, drop-stats). Pure, deterministic, no model calls.

    Dedup is cross-type: the same paragraph that tripped several rules collapses
    to a single candidate (one shared ``seen`` set keyed by normalized text, or
    by normalized command for command candidates).
    """
    out: List[Candidate] = []
    seen: set = set()
    stats: collections.Counter = collections.Counter()
    for c in cands:
        text = _trigger_text(c)
        reason = _drop_reason(c, text)
        if reason:
            stats[reason] += 1
            continue
        sig = _norm_sig(c.command) if c.type == "command" else _norm_sig(text)
        if sig in seen:
            stats["near-dup"] += 1
            continue
        seen.add(sig)
        out.append(c)
    return out, dict(stats)

"""Rule-based coarse filtering: locate candidates, don't interpret them.

Rules answer only *where* in a conversation something worth distilling probably
happened, and grab the surrounding messages as a candidate. Whether it really
is -- and how to phrase it -- is the scorer's job.

These rules are deliberately *tightened* over naive keyword matching, because on
real data loose triggers misclassify ordinary chat as decisions/pitfalls:

* **pitfall** fires only on a user message that directly follows an assistant
  action, carries a *strong* correction word, and is not a question;
* **decision** needs a committal phrase ("改用 / 决定采用 / 就用"), not merely
  "方案" or "因为...所以";
* **bugfix** needs a genuine failure in a tool result (Traceback / exit code),
  not success JSON or search results;
* **preference** needs a durable-habit marker and must not be a pasted log.

Signals still come from three IR fields, most-reliable first: tool calls, role
sequence, then text. Lexicons live at the top as tunable data.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import List, Optional

from ..model import Message, Session

# --- lexicons (tune these as data, not code) -------------------------------

# tool names that run a command / execute code
COMMAND_TOOLS = {"terminal", "execute_code", "bash", "shell", "run_command"}

# a user message that *corrects* the assistant (strong signals only; weak words
# like "不是"/"no" are excluded because they dominate ordinary questions)
STRONG_CORRECTION = [
    "不对", "别这样", "别用", "不要", "错了", "重来", "搞错", "写错了", "改回",
    "不应该", "不是这样", "你错了", "弄错",
    "that's wrong", "that is wrong", "don't ", "do not ", "stop ", "not what i",
    "你搞错", "revert",
]

# a committal decision -- a settled choice, not a description or explanation
DECISION_LEXICON = [
    "决定用", "决定采用", "改用", "最终用", "最终采用", "我们就用", "就用",
    "定了用", "换成", "改成用", "采用了", "最后决定",
    "let's use", "we'll use", "go with", "decided to", "i'll use", "switch to",
]

# a genuine failure in a tool result
ERROR_MARKERS = [
    "traceback (most recent call last)", "exit code 1", "exit status 1",
    "command not found", "no such file", "fatal:", "panic:", "segmentation fault",
    "modulenotfounderror", "syntaxerror", "typeerror:", "keyerror:",
    "permission denied", "connection refused", "cannot find module",
]
# markers that a tool result is actually success / inert -> not a bugfix
SUCCESS_GUARD = [
    '"success": true', '"error": null', '"total_count"', '"matches_format"',
    "wrote to", "[write_file]", '"status": "success"',
]

# a durable preference / habit (not a one-off instruction)
PREFERENCE_LEXICON = [
    "以后", "每次", "不要再", "我习惯", "我喜欢", "默认都", "总是记住",
    "请始终", "请每次", "记住以后",
    "always ", "never ", "from now on", "by default", "i prefer", "i always",
]
NEGATIVE_MARKERS = ["不", "别", "避免", "don't", "do not", "never", "avoid", "no "]

_MAX_TEXT = 400          # text rules skip pasted blobs longer than this
_QUESTION_TAIL = ("?", "？", "吗", "呢", "吗？", "呢？", "啥意思", "是什么", "怎么")
_LOG_MARKERS = ("node:internal", "traceback (most recent call last)", "    at ")


# --- candidate -------------------------------------------------------------

@dataclass
class Candidate:
    """A located-but-not-yet-understood signal."""

    type: str
    trigger_ids: List[str]
    window: List[Message]
    session_id: str = ""
    observed_at: Optional[float] = None
    subject_hint: str = ""
    stance_hint: str = "neutral"
    command: Optional[str] = None
    tags: List[str] = field(default_factory=list)

    @property
    def window_ids(self) -> List[str]:
        return [m.id for m in self.window if m.id]


# --- helpers ---------------------------------------------------------------

def _num_id(msg: Message) -> Optional[int]:
    try:
        return int(msg.id) if msg.id is not None else None
    except (TypeError, ValueError):
        return None


def _window(messages: List[Message], idx: int, before: int, after: int) -> List[Message]:
    lo = max(0, idx - before)
    hi = min(len(messages), idx + after + 1)
    return messages[lo:hi]


def _contains_any(text: str, needles: List[str]) -> bool:
    low = text.lower()
    return any(n in low for n in needles)


def _is_question(text: str) -> bool:
    t = text.strip()
    if not t:
        return False
    return t.endswith(("?", "？")) or any(q in t for q in ("吗", "呢", "啥意思", "是什么"))


def _looks_like_log(text: str) -> bool:
    low = text.lower()
    return any(m in low for m in _LOG_MARKERS) or low.count("    at ") >= 2


def _prev_nonempty(messages: List[Message], idx: int) -> Optional[Message]:
    for j in range(idx - 1, -1, -1):
        if messages[j].text().strip() or messages[j].tool_calls:
            return messages[j]
    return None


def _command_from_tool_call(tc: dict) -> Optional[tuple]:
    fn = tc.get("function") if isinstance(tc, dict) else None
    name = (fn or {}).get("name") if isinstance(fn, dict) else tc.get("name")
    if not name or name not in COMMAND_TOOLS:
        return None
    raw_args = (fn or {}).get("arguments") if isinstance(fn, dict) else tc.get("arguments")
    args = raw_args
    if isinstance(raw_args, str):
        try:
            args = json.loads(raw_args)
        except json.JSONDecodeError:
            args = {}
    if not isinstance(args, dict):
        return None
    cmd = args.get("command") or args.get("code") or args.get("cmd") or ""
    return (name, str(cmd).strip()) if cmd else None


def _first_token(cmd: str) -> str:
    cmd = cmd.strip().lstrip("$ ").strip()
    m = re.match(r"[\w./-]+", cmd)
    return m.group(0) if m else cmd[:24]


# --- extraction ------------------------------------------------------------

def extract(session: Session, since_id: Optional[int] = None) -> List[Candidate]:
    """Scan *session* for candidates, triggering only on messages newer than
    *since_id* (the incremental watermark). Context windows may still reach
    back into older messages; only the trigger must be new.
    """
    msgs = session.messages
    out: List[Candidate] = []
    sid = session.id

    def is_new(m: Message) -> bool:
        if since_id is None:
            return True
        nid = _num_id(m)
        return nid is None or nid > since_id

    for idx, m in enumerate(msgs):
        if not is_new(m):
            continue
        text = m.text()
        short = len(text) <= _MAX_TEXT

        # 1. command (structured, highest precision)
        if m.role == "assistant" and m.tool_calls:
            for tc in m.tool_calls:
                parsed = _command_from_tool_call(tc)
                if not parsed:
                    continue
                name, cmd = parsed
                out.append(Candidate(
                    type="command",
                    trigger_ids=[m.id],
                    window=_window(msgs, idx, 1, 1),
                    session_id=sid,
                    observed_at=m.timestamp,
                    subject_hint=_first_token(cmd),
                    command=cmd,
                    tags=[name],
                ))

        # 2. bugfix: a tool result that genuinely failed (not success/search JSON)
        if (m.role == "tool" and _contains_any(text, ERROR_MARKERS)
                and not _contains_any(text, SUCCESS_GUARD)):
            out.append(Candidate(
                type="bugfix",
                trigger_ids=[m.id],
                window=_window(msgs, idx, 2, 3),
                session_id=sid,
                observed_at=m.timestamp,
                subject_hint=(m.tool_name or "")[:40],
                tags=["error"],
            ))

        # 3. pitfall: user correcting the assistant's last action (strong, not a question)
        if (m.role == "user" and short and not _is_question(text)
                and _contains_any(text, STRONG_CORRECTION)):
            prev = _prev_nonempty(msgs, idx)
            if prev is not None and prev.role == "assistant":
                out.append(Candidate(
                    type="pitfall",
                    trigger_ids=[m.id],
                    window=_window(msgs, idx, 2, 1),
                    session_id=sid,
                    observed_at=m.timestamp,
                    subject_hint=text.strip()[:40],
                    stance_hint="negative",
                    tags=["correction"],
                ))

        # 4. decision: a committal choice
        if short and _contains_any(text, DECISION_LEXICON):
            out.append(Candidate(
                type="decision",
                trigger_ids=[m.id],
                window=_window(msgs, idx, 1, 2),
                session_id=sid,
                observed_at=m.timestamp,
                subject_hint=text.strip()[:40],
                tags=["decision"],
            ))

        # 5. preference: a durable habit (not a question, not a pasted log)
        if (m.role == "user" and short and not _is_question(text)
                and not _looks_like_log(text)
                and _contains_any(text, PREFERENCE_LEXICON)):
            stance = "negative" if _contains_any(text, NEGATIVE_MARKERS) else "positive"
            out.append(Candidate(
                type="preference",
                trigger_ids=[m.id],
                window=_window(msgs, idx, 1, 1),
                session_id=sid,
                observed_at=m.timestamp,
                subject_hint=text.strip()[:40],
                stance_hint=stance,
                tags=["preference"],
            ))

    return out

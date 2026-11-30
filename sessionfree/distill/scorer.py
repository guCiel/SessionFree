"""Second gate: turn located candidates into scored, structured items.

:class:`Scorer` is the pluggable seam. The default :class:`HeuristicScorer`
needs no network and gets the pipeline end-to-end; an LLM-backed scorer can be
dropped in later (judging reuse value, writing better prose, and -- crucially --
normalizing ``subject`` semantically so conflicting opinions actually line up).
"""

from __future__ import annotations

import json
import re
import subprocess
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Dict, List, Optional, Protocol

from .schema import DistillItem, STATUS_NEEDS_CONFIRMATION, fingerprint
from .rules import Candidate

# baseline reuse value per type: structured signals score higher, noisy ones lower
_BASE_SCORE = {
    "command": 0.80,
    "bugfix": 0.60,
    "decision": 0.55,
    "preference": 0.60,
    "pitfall": 0.40,
}


def _norm_subject(s: str) -> str:
    s = re.sub(r"\s+", " ", (s or "").strip().lower())
    return s[:60]


def _clip(s: str, n: int) -> str:
    s = re.sub(r"\s+", " ", (s or "").strip())
    return s[:n]


def _trigger_text(cand: Candidate) -> str:
    tset = set(cand.trigger_ids)
    for m in cand.window:
        if m.id in tset:
            return m.text()
    return cand.window[0].text() if cand.window else ""


def _role_text(cand: Candidate, role: str) -> str:
    for m in cand.window:
        if m.role == role and m.text().strip():
            return m.text()
    return ""


# progress(done_batches, total_batches) -- optional, for long LLM runs
Progress = Optional[Callable[[int, int], None]]


class Scorer(Protocol):
    def score_candidates(self, cands: List[Candidate], progress: Progress = None) -> List[DistillItem]:
        """Turn candidates (each carrying its own session_id) into scored items."""
        ...


class HeuristicScorer:
    """Deterministic, offline scorer. No semantic understanding -- it fills the
    structured fields mechanically and relies on later LLM scoring for nuance.
    """

    def __init__(self, min_score: float = 0.0):
        self.min_score = min_score

    def score_candidates(self, cands: List[Candidate], progress: Progress = None) -> List[DistillItem]:
        out: List[DistillItem] = []
        for c in cands:
            it = self.score(c)
            if it is not None:
                out.append(it)
        if progress:
            progress(1, 1)
        return out

    def score(self, cand: Candidate) -> Optional[DistillItem]:
        score = _BASE_SCORE.get(cand.type, 0.3)
        trig = _trigger_text(cand)

        item = DistillItem(
            id="",  # assigned at merge
            type=cand.type,
            fingerprint=fingerprint(cand.session_id, cand.type, cand.trigger_ids),
            subject=_norm_subject(cand.subject_hint or trig),
            stance=cand.stance_hint,
            score=round(score, 2),
            tags=list(cand.tags),
            observed_at=cand.observed_at,
            evidence={"session_id": cand.session_id, "message_ids": cand.window_ids},
        )

        if cand.type == "command":
            item.command = cand.command
            item.title = f"命令: {_clip(cand.command, 60)}"
            intent = _role_text(cand, "user") or _role_text(cand, "assistant")
            item.summary = _clip(intent, 120) or item.title
            item.how_to_apply = cand.command
        elif cand.type == "bugfix":
            item.title = f"报错处理: {_clip(trig, 50)}"
            item.summary = _clip(trig, 160)
            item.why = "工具执行报错,后续回合尝试修复"
            item.how_to_apply = _clip(_role_text(cand, "assistant"), 160)
        elif cand.type == "pitfall":
            item.title = f"用户纠正: {_clip(trig, 50)}"
            item.summary = _clip(trig, 160)
            item.why = "用户纠正了上一步动作"
            item.how_to_apply = _clip(_role_text(cand, "user"), 160)
        elif cand.type == "decision":
            item.title = f"决策: {_clip(trig, 50)}"
            item.summary = _clip(trig, 160)
        elif cand.type == "preference":
            item.title = f"偏好: {_clip(trig, 50)}"
            item.summary = _clip(trig, 160)
            item.how_to_apply = _clip(trig, 160)

        # a correction with no clear subject can't be merged safely -> flag it
        if cand.type in ("pitfall", "preference") and len(item.subject) < 3:
            item.status = STATUS_NEEDS_CONFIRMATION

        if item.score < self.min_score:
            return None
        return item


def score_all(cands: List[Candidate], scorer: Scorer, progress: Progress = None) -> List[DistillItem]:
    return scorer.score_candidates(cands, progress)


# --- LLM-backed scorer (approach #1 base: cmd pipe + openai-compatible http) ---

_SYSTEM_PROMPT = (
    "你是会话知识蒸馏器。给你若干来自 AI 编码会话的候选片段,判断每个是否是"
    "值得长期沉淀、可复用的知识。丢弃一次性/跑完即弃的命令和闲聊(keep=false)。\n"
    "只输出一个 JSON 数组,每个候选对应一个对象,字段:\n"
    'i(int,原样回传), keep(bool), score(0~1 复用价值), title, summary, '
    'why, how_to_apply, subject(用于冲突归并的规范化主题,简短), '
    'stance(positive|negative|neutral), condition(可空,场景限定).\n'
    "不要输出 JSON 以外的任何内容。"
)


def _candidate_text(cand: Candidate, limit: int = 800) -> str:
    parts = []
    for m in cand.window:
        t = m.text().strip()
        if t:
            parts.append(f"[{m.role}] {t}")
    return _clip("\n".join(parts), limit)


class LLMScorer:
    """Scores candidates via a configured provider (see :mod:`distill.config`).

    Candidates are batched *globally* (not per session) and the batches run
    concurrently, so throughput scales with ``concurrency`` instead of being
    bottlenecked by one slow request at a time. ``kind == "openai"`` calls an
    OpenAI-compatible ``/chat/completions``; ``kind == "cmd"`` pipes to an
    external command. A batch that errors out degrades to the heuristic scorer,
    so a provider hiccup never aborts the run.
    """

    def __init__(self, provider: Dict[str, Any], min_score: float = 0.0):
        self.provider = provider
        self.min_score = min_score
        self.batch_size = int(provider.get("batch_size") or 20)
        self.concurrency = max(1, int(provider.get("concurrency") or 6))
        self._fallback = HeuristicScorer(min_score=min_score)

    def score_candidates(self, cands: List[Candidate], progress: Progress = None) -> List[DistillItem]:
        chunks = [cands[i : i + self.batch_size] for i in range(0, len(cands), self.batch_size)]
        results: List[List[DistillItem]] = [[] for _ in chunks]
        if not chunks:
            return []
        done = 0
        with ThreadPoolExecutor(max_workers=self.concurrency) as ex:
            futs = {ex.submit(self._score_chunk, ch): idx for idx, ch in enumerate(chunks)}
            for fut in as_completed(futs):
                idx = futs[fut]
                try:
                    results[idx] = fut.result()
                except Exception:  # noqa: BLE001 -- degrade to heuristic, never abort
                    results[idx] = self._fallback.score_candidates(chunks[idx])
                done += 1
                if progress:
                    progress(done, len(chunks))
        return [it for chunk_items in results for it in chunk_items]

    def _score_chunk(self, chunk: List[Candidate]) -> List[DistillItem]:
        payload = [
            {"i": idx, "type": c.type, "text": _candidate_text(c)}
            for idx, c in enumerate(chunk)
        ]
        resp = self._call(payload)
        by_i = {int(r["i"]): r for r in resp if "i" in r}
        items: List[DistillItem] = []
        for idx, cand in enumerate(chunk):
            r = by_i.get(idx)
            if not r or not r.get("keep", False):
                continue
            score = float(r.get("score") or 0.0)
            if score < self.min_score:
                continue
            items.append(DistillItem(
                id="",
                type=cand.type,
                fingerprint=fingerprint(cand.session_id, cand.type, cand.trigger_ids),
                title=_clip(r.get("title", ""), 80),
                summary=_clip(r.get("summary", ""), 200),
                why=_clip(r.get("why", ""), 200),
                how_to_apply=_clip(r.get("how_to_apply", ""), 200),
                command=cand.command,
                subject=_norm_subject(r.get("subject") or cand.subject_hint),
                stance=r.get("stance") or cand.stance_hint,
                condition=r.get("condition"),
                score=round(score, 2),
                tags=list(cand.tags),
                observed_at=cand.observed_at,
                evidence={"session_id": cand.session_id, "message_ids": cand.window_ids},
            ))
        return items

    def _call(self, payload: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        kind = self.provider.get("kind")
        if kind == "cmd":
            return self._call_cmd(payload)
        if kind == "openai":
            return self._call_openai(payload)
        raise ValueError(f"unknown provider kind: {kind!r}")

    def _call_cmd(self, payload: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        cmd = self.provider["command"]
        proc = subprocess.run(
            cmd, shell=True, input=json.dumps(payload, ensure_ascii=False),
            capture_output=True, text=True, timeout=180,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"scorer command failed: {proc.stderr[:200]}")
        return _extract_json_array(proc.stdout)

    def _call_openai(self, payload: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        base = self.provider["base_url"].rstrip("/")
        body = json.dumps({
            "model": self.provider["model"],
            "temperature": 0,
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{base}/chat/completions", data=body, method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.provider.get('api_key', '')}",
            },
        )
        with urllib.request.urlopen(req, timeout=180) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        content = data["choices"][0]["message"]["content"]
        return _extract_json_array(content)


def _extract_json_array(text: str) -> List[Dict[str, Any]]:
    """Pull a JSON array out of model output, tolerating ```json fences / prose."""
    text = text.strip()
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, list) else obj.get("items", [])
    except json.JSONDecodeError:
        pass
    m = re.search(r"\[.*\]", text, re.S)
    if m:
        return json.loads(m.group(0))
    raise ValueError("could not parse JSON array from model output")

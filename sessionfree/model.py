"""Unified intermediate representation (IR) for session history.

Every reader normalizes the agent-specific on-disk format into these
dataclasses; every writer renders them back into a target-specific format.
Content is kept as blocks (superset of Claude/pi/dsh content-block shapes)
so nothing is lost in a round trip.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


# ---------------------------------------------------------------------------
# content blocks
# ---------------------------------------------------------------------------

@dataclass
class Block:
    """One content block inside a message."""

    type: str = "text"  # text | thinking | reasoning | tool_use | tool_result | image | other
    text: str = ""
    # tool_use
    id: Optional[str] = None
    name: Optional[str] = None
    arguments: Any = None  # dict or JSON string
    # tool_result
    tool_use_id: Optional[str] = None
    is_error: bool = False
    # image / unknown block types: raw payload kept verbatim
    raw: Dict[str, Any] = field(default_factory=dict)

    @staticmethod
    def from_dict(d: Dict[str, Any]) -> "Block":
        btype = d.get("type", "text")
        if btype == "text":
            return Block(type="text", text=str(d.get("text", "")))
        if btype in ("thinking", "reasoning"):
            text = d.get("thinking") or d.get("text") or d.get("reasoning") or ""
            if isinstance(text, dict):  # some providers nest {content: ...}
                text = text.get("content") or ""
            return Block(
                type="reasoning" if btype == "reasoning" else "thinking",
                text=str(text),
                raw=dict(d),
            )
        if btype == "tool_use":
            return Block(
                type="tool_use",
                id=d.get("id"),
                name=d.get("name"),
                arguments=d.get("input") if "input" in d else d.get("arguments"),
                raw=dict(d),
            )
        if btype == "tool_result":
            content = d.get("content")
            text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
            return Block(
                type="tool_result",
                text=str(text),
                tool_use_id=d.get("tool_use_id"),
                is_error=bool(d.get("is_error")),
                raw=dict(d),
            )
        return Block(type=btype, text=str(d.get("text", "")), raw=dict(d))

    def to_dict(self) -> Dict[str, Any]:
        if self.type == "text":
            return {"type": "text", "text": self.text}
        if self.type in ("thinking", "reasoning"):
            key = "thinking" if self.type == "thinking" else "reasoning"
            d = dict(self.raw)
            d.update({"type": self.type, key: self.text})
            return d
        if self.type == "tool_use":
            d = dict(self.raw)
            if "input" not in d and "arguments" in d:
                d["input"] = d.pop("arguments")
            d.update({"type": "tool_use", "id": self.id, "name": self.name})
            if self.arguments is not None:
                d["input"] = self.arguments
            return d
        if self.type == "tool_result":
            d = dict(self.raw)
            d.update(
                {
                    "type": "tool_result",
                    "content": self.text,
                    "tool_use_id": self.tool_use_id,
                    "is_error": self.is_error,
                }
            )
            return d
        d = dict(self.raw)
        d.setdefault("type", self.type)
        return d

    def to_text(self) -> str:
        """Flatten this block to plain text (for text-only targets)."""
        if self.type == "text":
            return self.text
        if self.type in ("thinking", "reasoning"):
            return ""
        if self.type == "tool_use":
            try:
                args = (
                    json.dumps(self.arguments, ensure_ascii=False)
                    if isinstance(self.arguments, dict)
                    else str(self.arguments or "")
                )
            except (TypeError, ValueError):
                args = ""
            return f"[tool_use: {self.name}({args})]"
        if self.type == "tool_result":
            return f"[tool_result: {self.text}]"
        return self.text


# ---------------------------------------------------------------------------
# messages / sessions
# ---------------------------------------------------------------------------

@dataclass
class Message:
    role: str  # user | assistant | tool | system
    content: List[Block] = field(default_factory=list)
    # raw string content when the source stored content as a plain string
    raw_text: str = ""
    # claude-style tool calls (assistant)
    tool_calls: Optional[List[Dict[str, Any]]] = None
    # tool-result linkage
    tool_call_id: Optional[str] = None
    tool_name: Optional[str] = None
    timestamp: Optional[float] = None  # epoch seconds (UTC)
    reasoning: Optional[str] = None  # flattened thinking/reasoning text
    model: Optional[str] = None
    usage: Optional[Dict[str, Any]] = None
    stop_reason: Optional[str] = None
    id: Optional[str] = None
    # every other field from the original record, kept verbatim
    extra: Dict[str, Any] = field(default_factory=dict)

    def text(self) -> str:
        if self.content:
            return "\n".join(b.to_text() for b in self.content if b.to_text())
        return self.raw_text or ""

    def reasoning_text(self) -> str:
        if self.reasoning:
            return self.reasoning
        parts = [b.text for b in self.content if b.type in ("thinking", "reasoning") and b.text]
        return "\n".join(parts)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "role": self.role,
            "content": [b.to_dict() for b in self.content],
            "raw_text": self.raw_text,
            "tool_calls": self.tool_calls,
            "tool_call_id": self.tool_call_id,
            "tool_name": self.tool_name,
            "timestamp": self.timestamp,
            "reasoning": self.reasoning,
            "model": self.model,
            "usage": self.usage,
            "stop_reason": self.stop_reason,
            "id": self.id,
            "extra": self.extra,
        }

    @staticmethod
    def from_dict(d: Dict[str, Any]) -> "Message":
        content = []
        for b in d.get("content") or []:
            content.append(Block.from_dict(b) if isinstance(b, dict) else Block(text=str(b)))
        return Message(
            role=d.get("role", "user"),
            content=content,
            raw_text=d.get("raw_text", ""),
            tool_calls=d.get("tool_calls"),
            tool_call_id=d.get("tool_call_id"),
            tool_name=d.get("tool_name"),
            timestamp=d.get("timestamp"),
            reasoning=d.get("reasoning"),
            model=d.get("model"),
            usage=d.get("usage"),
            stop_reason=d.get("stop_reason"),
            id=d.get("id"),
            extra=d.get("extra") or {},
        )


@dataclass
class Session:
    id: str
    cwd: str
    created_at: float = 0.0
    updated_at: float = 0.0
    title: str = ""
    model: str = ""
    system_prompt: str = ""
    messages: List[Message] = field(default_factory=list)
    source: str = ""  # reader agent name
    source_file: str = ""  # original on-disk location
    extra: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "cwd": self.cwd,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "title": self.title,
            "model": self.model,
            "system_prompt": self.system_prompt,
            "source": self.source,
            "source_file": self.source_file,
            "extra": self.extra,
            "messages": [m.to_dict() for m in self.messages],
        }

    @staticmethod
    def from_dict(d: Dict[str, Any]) -> "Session":
        return Session(
            id=d.get("id", ""),
            cwd=d.get("cwd", ""),
            created_at=d.get("created_at", 0.0),
            updated_at=d.get("updated_at", 0.0),
            title=d.get("title", ""),
            model=d.get("model", ""),
            system_prompt=d.get("system_prompt", ""),
            source=d.get("source", ""),
            source_file=d.get("source_file", ""),
            extra=d.get("extra") or {},
            messages=[Message.from_dict(m) for m in d.get("messages") or []],
        )

"""Distill LLM config: one JSON file, many provider presets, user picks one.

Ships with ready-made presets for common OpenAI-compatible endpoints plus a
generic external-command slot (approach #1). The user selects ``active`` and
fills in that provider's params (api_key / model / base_url). No third-party
deps -- plain JSON, loaded with the stdlib.

Two provider ``kind``s:

* ``openai`` -- POST ``{base_url}/chat/completions`` (OpenAI-compatible: OpenAI,
  DeepSeek, Moonshot, Ollama, vLLM, most gateways).
* ``cmd``    -- pipe the batch JSON to an external command's stdin, read scored
  JSON from stdout. The fully decoupled escape hatch.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, Optional

CONFIG_PATH = Path.home() / ".sessionfree" / "distill.config.json"

# shipped presets; api_key left blank for the user to fill
DEFAULT_CONFIG: Dict[str, Any] = {
    "active": "ollama",
    "batch_size": 20,
    "concurrency": 6,
    "providers": {
        "openai-compatible": {
            "kind": "openai",
            "base_url": "https://your-openai-compatible-endpoint/v1",
            "api_key": "${env:LLM_API_KEY}",
            "model": "your-model",
        },
        "openai": {
            "kind": "openai",
            "base_url": "https://api.openai.com/v1",
            "api_key": "",
            "model": "gpt-4o-mini",
        },
        "deepseek": {
            "kind": "openai",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "",
            "model": "deepseek-chat",
        },
        "moonshot": {
            "kind": "openai",
            "base_url": "https://api.moonshot.cn/v1",
            "api_key": "",
            "model": "moonshot-v1-8k",
        },
        "ollama": {
            "kind": "openai",
            "base_url": "http://localhost:11434/v1",
            "api_key": "ollama",
            "model": "qwen2.5",
        },
        "custom-openai": {
            "kind": "openai",
            "base_url": "http://localhost:8000/v1",
            "api_key": "",
            "model": "your-model",
        },
        "custom-cmd": {
            "kind": "cmd",
            "command": "your-scorer --model x",
        },
    },
}

_ENV_RE = re.compile(r"\$\{env:([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_env(value: Any) -> Any:
    """Resolve ``${env:VAR}`` references so secrets can stay out of the file."""
    if isinstance(value, str):
        return _ENV_RE.sub(lambda m: os.environ.get(m.group(1), ""), value)
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    return value


def write_template(path: Optional[Path] = None, force: bool = False) -> Path:
    p = Path(path) if path else CONFIG_PATH
    if p.exists() and not force:
        raise FileExistsError(f"config already exists: {p} (use --force to overwrite)")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def load(path: Optional[Path] = None) -> Dict[str, Any]:
    p = Path(path) if path else CONFIG_PATH
    if not p.exists():
        raise FileNotFoundError(
            f"no distill config at {p}; run `sfree distill --init-config` first"
        )
    return json.loads(p.read_text(encoding="utf-8"))


def resolve_provider(
    cfg: Dict[str, Any], name: Optional[str] = None
) -> Dict[str, Any]:
    """Return the selected provider's config with ``${env:...}`` expanded."""
    name = name or cfg.get("active")
    providers = cfg.get("providers") or {}
    if name not in providers:
        raise KeyError(
            f"provider {name!r} not in config; available: {', '.join(sorted(providers))}"
        )
    conf = dict(providers[name])
    conf["_name"] = name
    conf["batch_size"] = int(cfg.get("batch_size") or 20)
    return _expand_env(conf)

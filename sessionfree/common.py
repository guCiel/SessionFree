"""Shared helpers: path encoding, timestamps, zstd, jsonl, id generation."""

from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

# ---------------------------------------------------------------------------
# project-dir encoding
# ---------------------------------------------------------------------------
# claude uses  ``/Users/me/proj`` -> ``-Users-me-proj``      (single dashes)
# pi / dsh use ``/Users/me/proj`` -> ``--Users-me-proj--``   (double dashes)
# verified against real on-disk session dirs on macOS.

def encode_project_dir(cwd: str) -> str:
    """claude-style: ``/Users/me/proj`` -> ``-Users-me-proj``."""
    return cwd.replace("/", "-") if cwd else "-"


def encode_project_dir_doubled(cwd: str) -> str:
    """pi/dsh-style: ``/Users/me/proj`` -> ``--Users-me-proj--``."""
    core = cwd.strip("/").replace("/", "-") if cwd else ""
    return f"--{core}--"


def decode_project_dir(encoded: str) -> str:
    """Best-effort reverse of :func:`encode_project_dir` (ambiguous on dashes)."""
    return encoded.replace("-", "/") if encoded else ""


# ---------------------------------------------------------------------------
# timestamps
# ---------------------------------------------------------------------------

_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T")


def parse_timestamp(value: Any) -> Optional[float]:
    """Accept ISO-8601 strings (with or without Z/offset) and epoch numbers.

    Returns epoch seconds (float) or None.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        # epoch ms (13 digits) vs epoch seconds
        v = float(value)
        if v > 1e12:
            v /= 1000.0
        return v
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        if s.isdigit() or (s.startswith("-") and s[1:].isdigit()):
            v = float(s)
            return v / 1000.0 if v > 1e12 else v
        try:
            if s.endswith("Z"):
                s = s[:-1] + "+00:00"
            dt = datetime.datetime.fromisoformat(s)
            return dt.timestamp()
        except ValueError:
            return None
    return None


def to_iso(epoch: Optional[float] = None, fmt: str = "iso") -> str:
    """Epoch seconds -> ISO-8601 UTC string."""
    if not epoch:
        epoch = datetime.datetime.now(datetime.timezone.utc).timestamp()
    dt = datetime.datetime.fromtimestamp(epoch, tz=datetime.timezone.utc)
    if fmt == "file":  # pi filename style: 2026-09-10T07-26-39-094Z
        return dt.strftime("%Y-%m-%dT%H-%M-%S-%f")[:-3] + "Z"
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def new_uuid() -> str:
    return str(uuid.uuid4())


# ---------------------------------------------------------------------------
# zstd
# ---------------------------------------------------------------------------

def _zstd_available() -> bool:
    try:
        import zstandard  # noqa: F401

        return True
    except ImportError:
        return shutil.which("zstd") is not None


def zstd_decompress(data: bytes) -> bytes:
    """Decompress zstd bytes; prefers the ``zstandard`` module, falls back to the zstd CLI."""
    try:
        import zstandard

        return zstandard.ZstdDecompressor().decompress(data, max_output_size=1 << 30)
    except ImportError:
        pass
    proc = subprocess.run(
        ["zstd", "-dc"],
        input=data,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"zstd CLI decompress failed: {proc.stderr[:300]!r}")
    return proc.stdout


def zstd_compress(data: bytes, level: int = 3) -> bytes:
    try:
        import zstandard

        return zstandard.ZstdCompressor(level=level).compress(data)
    except ImportError:
        pass
    proc = subprocess.run(
        ["zstd", f"-{level}", "-c"],
        input=data,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"zstd CLI compress failed: {proc.stderr[:300]!r}")
    return proc.stdout


def zstd_compress_lines(text: str, level: int = 3) -> bytes:
    """Compress a JSONL document the way dsh does: one zstd frame per line.

    dsh's ``session.v3.jsonl.zstd`` is not a single compressed blob — it is a
    concatenation of zstd frames, each frame holding one or more complete
    lines, and its reader asserts that the *first* frame decodes to exactly
    one header line.  Per-line frames are the safest valid layout.
    """
    return b"".join(
        zstd_compress((line + "\n").encode("utf-8"), level=level)
        for line in text.splitlines()
    )


def require_zstd() -> str:
    """Raise a friendly error when neither zstandard nor the zstd CLI exists."""
    try:
        import zstandard  # noqa: F401

        return "python-zstandard"
    except ImportError:
        if shutil.which("zstd"):
            return "zstd CLI"
    raise RuntimeError(
        "dsh sessions use zstd-compressed JSONL. Install either the python "
        "package `zstandard` (pip install zstandard) or the `zstd` CLI "
        "(brew install zstd) and retry."
    )


# ---------------------------------------------------------------------------
# jsonl
# ---------------------------------------------------------------------------

def iter_jsonl(path: Path) -> Iterator[Dict[str, Any]]:
    """Yield parsed JSON objects from a JSONL file (tolerates blank/partial lines)."""
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def read_jsonl(path: Path) -> List[Dict[str, Any]]:
    return list(iter_jsonl(path))


def write_jsonl(path: Path, records: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")


# ---------------------------------------------------------------------------
# misc
# ---------------------------------------------------------------------------

def safe_join(root: Path, rel: str) -> Path:
    """Join *rel* onto *root*, refusing path traversal."""
    p = (root / rel).resolve()
    root_res = root.resolve()
    if root_res != p and root_res not in p.parents:
        raise ValueError(f"unsafe relative path: {rel!r}")
    return p


def find_hermes_agent_root() -> Optional[Path]:
    """Locate the hermes-agent source dir containing ``hermes_state.py``."""
    home = Path.home() / ".hermes"
    for candidate in (
        home / "hermes-agent",
        home / "hermes-agent" / "build" / "lib",
        home / "offline_build" / "hermes-agent",
    ):
        if (candidate / "hermes_state.py").exists():
            return candidate
    # deep search fallback (bounded)
    try:
        for cand in home.rglob("hermes_state.py"):
            return cand.parent
    except OSError:
        pass
    return None


def find_hermes_python() -> Optional[str]:
    """Best python interpreter that can import hermes_state."""
    home = Path.home() / ".hermes"
    for venv in sorted((home / "venvs").glob("*/bin/python")):
        if venv.exists():
            return str(venv)
    # hermes CLI on PATH -> use its interpreter
    hermes_bin = shutil.which("hermes")
    if hermes_bin:
        try:
            with open(hermes_bin, "r", encoding="utf-8", errors="replace") as fh:
                first = fh.readline()
            m = re.match(r"^#!(.+)", first.strip())
            if m:
                py = m.group(1).split()[0]
                if py.endswith("python") or "python" in os.path.basename(py):
                    return py
        except OSError:
            pass
    return None

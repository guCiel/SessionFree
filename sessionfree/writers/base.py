"""Writer base classes.

A writer converts an IR :class:`~sessionfree.model.Session` into
target-format files (:meth:`render`, pure, writes into an artifact dir) and
then installs those files into the target agent's real storage
(:meth:`install`). For database-backed targets (hermes) the install step
delegates to the target's own import machinery.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass
class RenderedFile:
    rel_path: str
    data: bytes
    mode: int = 0o644


@dataclass
class InstallResult:
    imported: List[str] = field(default_factory=list)
    skipped: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def as_dict(self) -> Dict[str, Any]:
        return {
            "imported": self.imported,
            "skipped": self.skipped,
            "errors": self.errors,
            "notes": self.notes,
        }


class Writer:
    name: str = ""
    #: when True, :meth:`install` mutates the target agent's own storage
    writes_target_storage: bool = True

    def render(self, session: Any, opts: Optional[Dict[str, Any]] = None) -> List[RenderedFile]:
        raise NotImplementedError

    def install(self, artifact_dir: Path, opts: Optional[Dict[str, Any]] = None) -> InstallResult:
        raise NotImplementedError

    # -- shared helpers -----------------------------------------------------

    @staticmethod
    def _opt(opts: Optional[Dict[str, Any]], key: str, default: Any = None) -> Any:
        return (opts or {}).get(key, default)

    def _write_artifact(self, artifact_dir: Path, files: List[RenderedFile]) -> None:
        from ..common import safe_join

        for f in files:
            path = safe_join(artifact_dir, f.rel_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(f.data)
            path.chmod(f.mode)

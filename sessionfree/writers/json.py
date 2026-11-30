"""Writer: plain JSON export.

Converts any agent session into a human-readable, lossless JSON document
(``sessionfree.json.v1``): a pretty-printed, UTF-8, non-compressed file that
keeps every message, content block, tool call, timestamp, model and usage
field. Useful for archiving, diffing, or feeding into other tools.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..model import Session
from .base import InstallResult, RenderedFile, Writer

JSON_FORMAT = "sessionfree.json.v1"


class JsonWriter(Writer):
    name = "json"

    def render(self, session: Session, opts: Optional[Dict[str, Any]] = None) -> List[RenderedFile]:
        sid = self._opt(opts, "as_id") or session.id or "session"
        doc: Dict[str, Any] = {
            "format": JSON_FORMAT,
            "source_agent": session.source,
            "source_file": session.source_file,
            "session": session.to_dict(),
        }
        data = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
        fname = sid if sid.endswith(".json") else f"{sid}.json"
        return [RenderedFile(rel_path=fname, data=data.encode("utf-8"))]

    def install(self, artifact_dir: Path, opts: Optional[Dict[str, Any]] = None) -> InstallResult:
        result = InstallResult()
        jsons = sorted(artifact_dir.glob("*.json"))
        if not jsons:
            result.errors.append("no plain-JSON artifacts found")
            return result
        out_dir = Path(self._opt(opts, "out_dir") or str(Path.cwd()))
        dry_run = bool(self._opt(opts, "dry_run"))
        for f in jsons:
            target = out_dir / f.name
            if dry_run:
                result.imported.append(str(target))
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(f.read_bytes())
            result.imported.append(str(target))
        if result.imported:
            result.notes.append(f"plain JSON exported to {out_dir}")
        return result

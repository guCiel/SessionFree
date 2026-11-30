"""Reader base class."""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional

from ..model import Session


@dataclass
class SessionInfo:
    id: str
    title: str = ""
    cwd: str = ""
    created: Optional[float] = None
    updated: Optional[float] = None
    message_count: int = 0
    model: str = ""
    file: str = ""

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "cwd": self.cwd,
            "created": self.created,
            "updated": self.updated,
            "message_count": self.message_count,
            "model": self.model,
            "file": self.file,
        }


class Reader:
    name: str = ""

    def discover(self) -> List[SessionInfo]:
        raise NotImplementedError

    def read(self, session_id: str) -> Session:
        raise NotImplementedError

    def read_path(self, path: str, session_id: Optional[str] = None) -> Session:
        """Read a session directly from *path* (outside the default location).

        ``session_id`` is required for formats that bundle several sessions in
        one file (e.g. hermes SQLite); single-session files derive it from the
        file header when omitted.
        """
        raise NotImplementedError(
            f"agent {self.name!r} does not support reading from an explicit file path"
        )

    def resolve(self, session_id: str) -> Optional[SessionInfo]:
        for info in self.discover():
            if info.id == session_id:
                return info
        return None

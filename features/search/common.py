"""Types and rules shared by both search backends."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime

# Skipped only directly under a drive root, so a user's own "Windows" folder still counts.
ROOT_SKIP = {"windows", "windows.old", "programdata", "recovery", "msocache", "perflogs"}
# Skipped at any depth, as are dot-folders (.git, .venv, .vscode...): tools use that name to mean
# "hidden", but Windows doesn't set the hidden attribute on them.
ANY_SKIP = {"appdata", "$recycle.bin", "system volume information", "node_modules", "__pycache__"}


@dataclass(frozen=True)
class FileHit:
    path: str
    name: str
    size: int
    modified: float  # unix timestamp

    @property
    def modified_text(self) -> str:
        return datetime.fromtimestamp(self.modified).strftime("%Y-%m-%d %H:%M")


@dataclass
class Query:
    words: list[str] = field(default_factory=list)  # lower-case name keywords
    extensions: list[str] = field(default_factory=list)  # lower-case, without the dot
    after: float | None = None
    before: float | None = None
    folder_words: list[str] = field(default_factory=list)


def split_words(text: str) -> list[str]:
    """'DBMS_Assignment3 (final).pdf' -> ['dbms', 'assignment', '3', 'final', 'pdf']."""
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)  # camelCase
    text = re.sub(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])", " ", text)  # letter/digit edges
    return re.findall(r"[^\W_]+", text.lower())


def skip_dir(name: str, *, at_drive_root: bool) -> bool:
    lower = name.lower()
    if lower in ANY_SKIP or lower.startswith("."):
        return True
    return at_drive_root and (
        lower in ROOT_SKIP or lower.startswith("program files") or lower.startswith("$")
    )


def skip_path(path: str) -> bool:
    """True if any folder on the way to this file is one we never show."""
    _, tail = os.path.splitdrive(path)
    folders = [part for part in tail.replace("/", "\\").split("\\") if part][:-1]
    return any(skip_dir(name, at_drive_root=i == 0) for i, name in enumerate(folders))

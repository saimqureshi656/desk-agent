from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from features.search import search as search_module
from features.search.indexer import FileIndex

DAY = 86400


@pytest.fixture
def make_file():
    def make(path: Path, *, days_old: float = 0, content: str = "x") -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        stamp = time.time() - days_old * DAY
        os.utime(path, (stamp, stamp))
        return path

    return make


@pytest.fixture
def no_everything(monkeypatch):
    """Force the built-in index, even on a PC that runs Everything."""
    monkeypatch.setattr(search_module, "everything_available", lambda: False)


@pytest.fixture
def index_for(tmp_path):
    """Build a finished index over the given folder."""

    def build(root: Path) -> FileIndex:
        index = FileIndex(tmp_path / "db" / "index.db", roots=[str(root)])
        index.start_build()
        index.wait(30)
        assert index.status.error == ""
        return index

    return build

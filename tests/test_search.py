from __future__ import annotations

import os
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

from features.search import everything
from features.search import search as search_module
from features.search.common import Query, skip_path, split_words
from features.search.indexer import FileIndex
from features.search.search import normalize_extensions, parse_date, search


@pytest.fixture
def tree(tmp_path, make_file) -> Path:
    root = tmp_path / "files"
    make_file(root / "Uni" / "DBMS_Assignment_3.pdf", days_old=5)
    make_file(root / "Uni" / "dbms assignment draft.docx", days_old=1)
    make_file(root / "Uni" / "DBMS" / "assignment1.pdf", days_old=2)
    make_file(root / "OS_Assignment.pdf", days_old=3)
    make_file(root / "Pics" / "beach.jpg", days_old=4)
    make_file(root / "Pics" / "old_trip.jpg", days_old=90)
    make_file(root / "mydbmsnotes.txt", days_old=10)
    make_file(root / "node_modules" / "dbms_assignment.pdf")
    make_file(root / "AppData" / "dbms_assignment.pdf")
    return root


def names(result) -> list[str]:
    return [hit.name for hit in result.hits]


def test_split_words():
    assert split_words("DBMS_Assignment3 (final).pdf") == ["dbms", "assignment", "3", "final", "pdf"]
    assert split_words("myCoolFile.py") == ["my", "cool", "file", "py"]


def test_skip_rules():
    assert skip_path(r"C:\Windows\a.txt")
    assert skip_path(r"C:\Program Files (x86)\a\b.txt")
    assert skip_path(r"D:\code\node_modules\x\a.js")
    assert skip_path(r"C:\Users\me\.vscode\icon.png")
    assert not skip_path(r"C:\Users\me\Windows\notes.txt")


def test_extension_groups():
    assert normalize_extensions([".PDF", "pdf"]) == ["pdf"]
    assert "jpg" in normalize_extensions(["photos"])


def test_bad_date_is_explained():
    with pytest.raises(ValueError, match="ISO date"):
        parse_date("last week")


def test_index_finds_and_ranks(tree, index_for, no_everything):
    result = search(index_for(tree), "dbms assignment")
    # Full name matches first, newest of them on top; then the one matched through its folder.
    assert names(result) == ["dbms assignment draft.docx", "DBMS_Assignment_3.pdf", "assignment1.pdf"]
    assert result.backend == "built-in index"


def test_index_skips_junk_folders(tree, index_for, no_everything):
    hits = search(index_for(tree), "dbms assignment").hits
    assert not any("node_modules" in h.path or "AppData\\dbms" in h.path for h in hits)


def test_strong_match(tree, index_for, no_everything):
    index = index_for(tree)
    assert search(index, "os assignment").strong_match
    assert not search(index, "assignment").strong_match


def test_extension_and_folder_filters(tree, index_for, no_everything):
    index = index_for(tree)
    assert names(search(index, "dbms assignment", ["pdf"])) == ["DBMS_Assignment_3.pdf", "assignment1.pdf"]
    assert set(names(search(index, folder_hint="Pics"))) == {"beach.jpg", "old_trip.jpg"}


def test_date_filter(tree, index_for, no_everything):
    week_ago = (date.today() - timedelta(days=7)).isoformat()
    index = index_for(tree)
    assert names(search(index, extensions=["image"], modified_after=week_ago)) == ["beach.jpg"]
    assert names(search(index, extensions=["image"], modified_before=week_ago)) == ["old_trip.jpg"]


def test_falls_back_to_substring_then_any_word(tree, index_for, no_everything):
    index = index_for(tree)
    assert names(search(index, "bmsnot")) == ["mydbmsnotes.txt"]
    assert "beach.jpg" in names(search(index, "beach holiday"))


def test_deleted_files_are_dropped(tree, index_for, no_everything):
    index = index_for(tree)
    (tree / "OS_Assignment.pdf").unlink()
    assert "OS_Assignment.pdf" not in names(search(index, "os assignment"))


def test_empty_query_rejected(tree, index_for, no_everything):
    with pytest.raises(ValueError, match="at least one"):
        search(index_for(tree))


def test_hostile_query_text_is_harmless(tree, index_for, no_everything):
    assert search(index_for(tree), 'zz" OR * NEAR( \'; DROP TABLE files --').hits == []


def test_rebuild_replaces_index(tree, index_for, no_everything, make_file):
    index = index_for(tree)
    make_file(tree / "brandnew.txt")
    assert names(search(index, "brandnew")) == []
    assert index.start_build()
    index.wait(30)
    assert names(search(index, "brandnew")) == ["brandnew.txt"]


def test_record_moves(tree, index_for, no_everything):
    index = index_for(tree)
    old, new = tree / "OS_Assignment.pdf", tree / "Uni" / "OS_Assignment.pdf"
    old.rename(new)
    index.record_moves([(str(old), str(new))])
    assert search(index, "os assignment").hits[0].path == str(new)


def test_moves_during_a_build_are_replayed(tree, index_for, no_everything, monkeypatch):
    index = index_for(tree)
    old, new = tree / "OS_Assignment.pdf", tree / "Uni" / "OS_Assignment.pdf"
    swap_in = index._swap_in

    def move_then_swap():  # the scan has already seen the old path by now
        old.rename(new)
        index.record_moves([(str(old), str(new))])
        swap_in()

    monkeypatch.setattr(index, "_swap_in", move_then_swap)
    index.start_build()
    index.wait(30)
    assert index.status.error == ""
    assert search(index, "os assignment").hits[0].path == str(new)


def test_damaged_index_is_rebuilt(tmp_path, tree, no_everything):
    db = tmp_path / "broken.db"
    db.write_text("not a database", encoding="utf-8")
    index = FileIndex(db, roots=[str(tree)])
    assert index.is_stale(10**9)
    index.start_build()
    index.wait(30)
    assert search(index, "os assignment").hits


# --- Everything backend ---------------------------------------------------------------------


def test_everything_query_terms():
    query = Query(words=["dbms", "lab"], extensions=["pdf", "docx"], folder_words=["uni"],
                  after=parse_date("2026-12-01"))
    assert everything.build_terms(query) == [
        "file:", "dbms", "lab", "path:uni", "ext:pdf;docx", "dm:>=2026-12-01T00:00:00"]
    assert "dbms|lab" in everything.build_terms(query, any_word=True)
    assert "path:dbms" in everything.build_terms(query, match_folders=True)


@pytest.fixture
def fake_es(tree, monkeypatch):
    """Stand in for es.exe: writes the real export format for files matching every plain word."""
    calls: list[list[str]] = []

    def run(args, **_kwargs):
        calls.append(args)
        if "-export-m3u8" in args:
            at = args.index("-export-m3u8")
            words = [t for t in args[at + 2:] if ":" not in t and "|" not in t]
            paths = [p for p in tree.rglob("*")
                     if p.is_file() and all(w in p.name.lower() for w in words)]
            Path(args[at + 1]).write_text("#EXTM3U\n" + "\n".join(map(str, paths)), encoding="utf-8")
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(everything, "find_es", lambda: "es.exe")
    monkeypatch.setattr(everything.subprocess, "run", run)
    # pytest's temp folder is inside AppData, which the real rule hides.
    monkeypatch.setattr(everything, "skip_path", lambda p: "node_modules" in p or "AppData\\dbms" in p)
    monkeypatch.setattr(search_module, "everything_available", everything.is_available)
    return calls


def test_everything_backend(fake_es, tmp_path):
    result = search(FileIndex(tmp_path / "unused.db"), "os assignment")
    assert result.backend == "Everything"
    assert names(result)[0] == "OS_Assignment.pdf"
    assert "date-modified-descending" in fake_es[-1]


def test_everything_closed_midway_uses_index(tree, index_for, monkeypatch):
    def closed(*_args, **_kwargs):
        raise everything.EverythingError("exit code 8")

    monkeypatch.setattr(search_module, "everything_available", lambda: True)
    monkeypatch.setattr(everything, "query_files", closed)
    result = search(index_for(tree), "os assignment")
    assert result.backend == "built-in index" and result.hits


@pytest.mark.skipif(sys.platform != "win32" or not everything.is_available(),
                    reason="Everything isn't running on this PC")
def test_real_everything():
    hits = everything.query_files(Query(extensions=["pdf"]), limit=50)
    assert all(os.path.exists(h.path) and h.name.lower().endswith(".pdf") for h in hits)

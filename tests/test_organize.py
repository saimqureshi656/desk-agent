from __future__ import annotations

import sys
from pathlib import Path

import pytest

from features import organize
from features.organize import (
    OrganizeError, apply_organize, check_allowed, last_batch, plan_organize, resolve_folder,
    undo_organize,
)


@pytest.fixture
def messy(tmp_path, make_file, monkeypatch) -> Path:
    # pytest's temp folder is inside AppData, which is rightly refused in real use.
    monkeypatch.setattr(organize, "skip_dir", lambda name, at_drive_root: False)
    root = tmp_path / "Messy"
    for name in ("a.jpg", "b.PNG", "report.pdf", "clip.mp4", "old.zip", "main.py", "data.xyz",
                 "half.crdownload", "app.lnk"):
        make_file(root / name, content=name)
    make_file(root / "Keep" / "inner.jpg")
    return root


@pytest.fixture
def log(tmp_path) -> Path:
    return tmp_path / "log.json"


def snapshot(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): p.read_text() for p in root.rglob("*") if p.is_file()}


def test_plan_moves_nothing(messy):
    before = snapshot(messy)
    plan = plan_organize(str(messy))
    assert snapshot(messy) == before
    assert plan.counts == {"Images": 2, "Documents": 1, "Videos": 1, "Archives": 1, "Code": 1, "Others": 1}
    assert sorted(plan.skipped) == ["app.lnk", "half.crdownload"]
    assert not any("inner.jpg" in m.source for m in plan.moves)


def test_apply_then_undo_restores_everything(messy, log):
    before = snapshot(messy)
    report = apply_organize(plan_organize(str(messy)), log)
    assert len(report.moved) == 7 and not report.problems
    assert (messy / "Images" / "b.PNG").read_text() == "b.PNG"

    undo = undo_organize(log)
    assert len(undo.moved) == 7 and not undo.problems
    assert snapshot(messy) == before
    assert not (messy / "Images").exists()
    assert last_batch(log) is None
    with pytest.raises(OrganizeError, match="nothing to undo"):
        undo_organize(log)


def test_collision_gets_a_suffix(messy, log, make_file):
    make_file(messy / "Images" / "a.jpg", content="already here")
    apply_organize(plan_organize(str(messy)), log)
    assert (messy / "Images" / "a.jpg").read_text() == "already here"
    assert (messy / "Images" / "a (1).jpg").read_text() == "a.jpg"


def test_collision_that_appears_after_the_preview(messy, log, make_file):
    plan = plan_organize(str(messy))
    make_file(messy / "Images" / "a.jpg", content="late arrival")
    apply_organize(plan, log)
    assert (messy / "Images" / "a.jpg").read_text() == "late arrival"
    assert (messy / "Images" / "a (1).jpg").read_text() == "a.jpg"


def test_undo_does_not_overwrite_a_new_file(messy, log, make_file):
    apply_organize(plan_organize(str(messy)), log)
    make_file(messy / "a.jpg", content="new")
    undo_organize(log)
    assert (messy / "a.jpg").read_text() == "new"
    assert (messy / "a (1).jpg").read_text() == "a.jpg"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file locking")
def test_file_in_use_is_skipped_and_reported(messy, log):
    with open(messy / "report.pdf", "rb"):  # a genuinely locked file, not a mock
        report = apply_organize(plan_organize(str(messy)), log)
    assert len(report.moved) == 6
    assert report.problems == ["report.pdf: in use by another program, or access denied"]
    assert (messy / "report.pdf").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file locking")
def test_undo_can_be_retried_for_locked_files(messy, log):
    apply_organize(plan_organize(str(messy)), log)
    with open(messy / "Images" / "a.jpg", "rb"):
        assert undo_organize(log).problems
    assert [m["to"] for m in last_batch(log)["moves"]] == [str(messy / "Images" / "a.jpg")]
    assert not undo_organize(log).problems
    assert (messy / "a.jpg").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows paths")
@pytest.mark.parametrize("path", [
    "C:\\", r"C:\Windows\System32", r"C:\Program Files\App", r"C:\Users\x\AppData\Local"])
def test_system_folders_are_refused(path):
    with pytest.raises(OrganizeError):
        check_allowed(Path(path))


def test_home_and_project_are_refused():
    for path in (Path.home(), organize.PROJECT_ROOT, organize.PROJECT_ROOT / "data"):
        with pytest.raises(OrganizeError):
            check_allowed(path)


def test_resolve_folder_by_name(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / "Demo" / "Messy_Downloads").mkdir(parents=True)
    expected = (tmp_path / "Demo" / "Messy_Downloads").resolve()
    assert resolve_folder("Messy_Downloads") == expected
    assert resolve_folder("messy downloads folder") == expected
    assert resolve_folder(str(tmp_path / "Messy_Downloads")) == expected  # wrong guess by the model
    (tmp_path / "Other" / "Messy_Downloads").mkdir(parents=True)
    with pytest.raises(OrganizeError, match="Several"):
        resolve_folder("Messy_Downloads")
    with pytest.raises(OrganizeError, match="No folder"):
        resolve_folder("nope_nothing")

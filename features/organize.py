"""Sort a folder's loose files into category subfolders: plan, apply, undo.

Planning never touches the disk. Nothing here deletes a file or overwrites one.
"""

from __future__ import annotations

import json
import os
import stat
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from features.search.common import skip_dir

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LOG = PROJECT_ROOT / "data" / "organize_log.json"

CATEGORIES = {
    "Images": "jpg jpeg png gif webp heic bmp tiff svg ico raw psd",
    "Documents": "pdf doc docx txt rtf odt md xls xlsx csv ods ppt pptx odp epub tex",
    "Videos": "mp4 mkv mov avi webm wmv flv m4v",
    "Archives": "zip rar 7z tar gz bz2 xz",
    "Code": "py ipynb js ts jsx tsx html css java c cpp h cs php rb go rs sql sh ps1 json xml yaml yml",
}
OTHERS = "Others"
_CATEGORY_OF = {ext: cat for cat, exts in CATEGORIES.items() for ext in exts.split()}
# Half-finished downloads and shortcuts stay where they are.
SKIP_EXTENSIONS = {"crdownload", "part", "partial", "download", "tmp", "lnk", "url"}
_HIDDEN = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM


class OrganizeError(Exception):
    """A problem worth explaining to the user."""


@dataclass
class Move:
    source: str
    target: str
    category: str


@dataclass
class OrganizePlan:
    folder: str
    moves: list[Move] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    warning: str = ""

    @property
    def counts(self) -> dict[str, int]:
        return dict(Counter(move.category for move in self.moves).most_common())


@dataclass
class OrganizeReport:
    moved: list[tuple[str, str]] = field(default_factory=list)  # (from, to)
    problems: list[str] = field(default_factory=list)


def category_for(name: str) -> str:
    return _CATEGORY_OF.get(os.path.splitext(name)[1][1:].lower(), OTHERS)


# --- Finding the folder the user means ------------------------------------------------------


def _known_folder(name: str) -> Path | None:
    """Downloads, Desktop etc., which OneDrive often relocates. The registry has the truth."""
    values = {
        "desktop": "Desktop", "documents": "Personal", "pictures": "My Pictures",
        "videos": "My Video", "music": "My Music",
        "downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
    }
    value = values.get(name.lower())
    if not value:
        return None
    try:
        import winreg

        key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
            path = Path(os.path.expandvars(winreg.QueryValueEx(handle, value)[0]))
    except (ImportError, OSError):
        path = Path.home() / name
    return path if path.is_dir() else None


def _find_by_name(name: str, base: Path, max_depth: int = 4) -> list[Path]:
    """Folders with this name (ignoring case, spaces, _ and -) within a few levels of base."""

    def simplify(text: str) -> str:
        return "".join(c for c in text.lower() if c not in " _-")

    wanted, matches = simplify(name), []
    level = [base]
    for _ in range(max_depth):
        below: list[Path] = []
        for folder in level:
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        if not entry.is_dir(follow_symlinks=False) or entry.name.startswith("."):
                            continue
                        if skip_dir(entry.name, at_drive_root=False):
                            continue
                        below.append(Path(entry.path))
                        if simplify(entry.name) == wanted:
                            matches.append(Path(entry.path))
            except OSError:
                continue
        level = below
    return matches


def resolve_folder(text: str) -> Path:
    """Turn 'Downloads', '~/x', a full path or a bare folder name into a real folder."""
    cleaned = text.strip().strip("\"'")
    if not cleaned:
        raise OrganizeError("No folder was given.")
    path = Path(os.path.expandvars(os.path.expanduser(cleaned)))
    if path.is_absolute() and path.is_dir():
        return path.resolve()
    # Models like to guess "C:\Users\me\Name"; the last part is still a good clue.
    name = path.name
    if name.lower().endswith(" folder"):
        name = name[:-7]
    if not name:
        raise OrganizeError(f"The folder '{text}' doesn't exist.")
    if known := _known_folder(name):
        return known.resolve()
    if not path.is_absolute() and (Path.home() / path).is_dir():
        return (Path.home() / path).resolve()
    matches = _find_by_name(name, Path.home())
    if len(matches) == 1:
        return matches[0].resolve()
    if matches:
        options = "; ".join(str(m) for m in matches[:5])
        raise OrganizeError(f"Several folders are called '{name}'. Ask the user which one: {options}")
    raise OrganizeError(f"No folder called '{name}' was found. Ask the user for its full path.")


def check_allowed(folder: Path) -> None:
    """Refuse folders where moving files could break Windows, an app or this project."""
    folder = folder.resolve()
    if folder == Path(folder.anchor):
        raise OrganizeError("Organizing a whole drive isn't allowed. Pick a normal folder.")
    if folder == Path.home().resolve():
        raise OrganizeError("Organizing the home folder itself isn't allowed. Pick a folder inside it.")
    if folder == PROJECT_ROOT or PROJECT_ROOT in folder.parents:
        raise OrganizeError("That is DeskAgent's own folder, so it can't be organized.")
    for position, part in enumerate(folder.parts[1:]):
        if skip_dir(part, at_drive_root=position == 0):
            raise OrganizeError(f"'{folder}' is a system or app folder, so it can't be organized.")


# --- Plan, apply, undo ----------------------------------------------------------------------


def free_path(path: Path, taken: set[str] | None = None) -> Path:
    """Add ' (1)', ' (2)'... until the name is free on disk and not already promised."""
    taken = taken or set()
    candidate, number = path, 1
    while os.path.lexists(candidate) or os.path.normcase(candidate) in taken:
        candidate = path.with_name(f"{path.stem} ({number}){path.suffix}")
        number += 1
    return candidate


def plan_organize(folder_path: str, mode: str = "by_type") -> OrganizePlan:
    """Preview where each loose file would go. Moves nothing."""
    if mode != "by_type":
        raise OrganizeError("Only mode 'by_type' is supported.")
    folder = resolve_folder(folder_path)
    check_allowed(folder)

    plan = OrganizePlan(str(folder))
    try:
        entries = sorted(os.scandir(folder), key=lambda e: e.name.lower())
    except OSError as error:
        raise OrganizeError(f"Can't read '{folder}': {error.strerror}") from error

    if any(e.name in {".git", "pyproject.toml", "package.json"} for e in entries):
        plan.warning = "This looks like a code project. Moving its files may break it."
    taken: set[str] = set()
    for entry in entries:
        # Subfolders stay as they are: only loose files are sorted.
        if not entry.is_file(follow_symlinks=False):
            continue
        attributes = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
        ext = os.path.splitext(entry.name)[1][1:].lower()
        if attributes & _HIDDEN or entry.name.startswith(".") or ext in SKIP_EXTENSIONS:
            plan.skipped.append(entry.name)
            continue
        category = category_for(entry.name)
        target = free_path(folder / category / entry.name, taken)
        taken.add(os.path.normcase(target))
        plan.moves.append(Move(entry.path, str(target), category))
    return plan


def _explain(error: OSError) -> str:
    if isinstance(error, PermissionError):
        return "in use by another program, or access denied"
    if isinstance(error, FileNotFoundError):
        return "no longer there"
    return error.strerror or str(error)


def _move(source: Path, target: Path) -> Path:
    """Move without ever overwriting. Returns where the file really went."""
    while True:
        target = free_path(target)
        try:
            os.rename(source, target)  # on Windows this fails if the target exists
            return target
        except FileExistsError:
            continue  # the name was taken a moment ago: pick the next one


def _read_log(log_path: Path) -> list[dict[str, Any]]:
    try:
        data = json.loads(log_path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def _write_log(log_path: Path, batches: list[dict[str, Any]]) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    temp = log_path.with_suffix(".tmp")
    temp.write_text(json.dumps(batches, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, log_path)


def apply_organize(plan: OrganizePlan, log_path: Path = DEFAULT_LOG) -> OrganizeReport:
    """Carry out a plan the user approved. Only the UI's Apply button calls this."""
    folder = Path(plan.folder)
    check_allowed(folder)
    report = OrganizeReport()
    created: list[str] = []
    try:
        for move in plan.moves:
            source, target = Path(move.source), Path(move.target)
            try:
                if not target.parent.is_dir():
                    target.parent.mkdir()
                    created.append(str(target.parent))
                report.moved.append((str(source), str(_move(source, target))))
            except OSError as error:
                report.problems.append(f"{source.name}: {_explain(error)}")
    finally:
        # Written even if something unexpected interrupts us, so undo always knows what moved.
        if report.moved:
            batches = _read_log(log_path)
            batches.append({
                "time": datetime.now().isoformat(timespec="milliseconds"),
                "folder": str(folder),
                "created_folders": created,
                "moves": [{"from": old, "to": new} for old, new in report.moved],
                "undone": False,
            })
            _write_log(log_path, batches)
    return report


def last_batch(log_path: Path = DEFAULT_LOG) -> dict[str, Any] | None:
    """The most recent organize that can still be undone."""
    return next((b for b in reversed(_read_log(log_path)) if not b["undone"]), None)


def undo_organize(log_path: Path = DEFAULT_LOG) -> OrganizeReport:
    """Put the files of the last organize back. Files that fail stay listed for another try."""
    batches = _read_log(log_path)
    batch = next((b for b in reversed(batches) if not b["undone"]), None)
    if batch is None:
        raise OrganizeError("There is nothing to undo.")
    report = OrganizeReport()
    remaining: list[dict[str, str]] = []
    for move in reversed(batch["moves"]):
        current, original = Path(move["to"]), Path(move["from"])
        try:
            report.moved.append((str(current), str(_move(current, original))))
        except FileNotFoundError:  # the user moved or deleted it since: retrying can't help
            report.problems.append(f"{current.name}: no longer there")
        except OSError as error:
            report.problems.append(f"{current.name}: {_explain(error)}")
            remaining.append(move)
    if remaining:
        batch["moves"] = remaining[::-1]
    else:
        batch["undone"] = True
        for folder in batch["created_folders"]:
            try:
                os.rmdir(folder)  # only succeeds on the empty folders we made ourselves
            except OSError:
                pass
    _write_log(log_path, batches)
    return report

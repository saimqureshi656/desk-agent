"""Backend A: voidtools Everything through its command-line client, es.exe."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

from .common import FileHit, Query, skip_path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class EverythingError(Exception):
    pass


def find_es() -> str | None:
    """Locate es.exe in the project folder or on PATH."""
    local = PROJECT_ROOT / "es.exe"
    return str(local) if local.is_file() else shutil.which("es.exe")


def _run(args: list[str], timeout: float) -> None:
    es = find_es()
    if not es:
        raise EverythingError("es.exe not found")
    try:
        result = subprocess.run(
            [es, *args], capture_output=True, timeout=timeout, creationflags=_NO_WINDOW
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise EverythingError(str(error)) from error
    if result.returncode != 0:  # e.g. 8 = the Everything program isn't running
        raise EverythingError(f"es.exe exited with code {result.returncode}")


def is_available() -> bool:
    """es.exe alone isn't enough: the Everything program has to be running too."""
    try:
        _run(["-get-everything-version"], timeout=3)
        return True
    except EverythingError:
        return False


def build_terms(query: Query, *, match_folders: bool = False, any_word: bool = False) -> list[str]:
    """Translate a Query to Everything syntax. Words are alphanumeric, so need no escaping."""
    terms = ["file:"]
    if any_word and query.words:
        terms.append("|".join(query.words))
    else:
        terms += [f"path:{w}" if match_folders else w for w in query.words]
    terms += [f"path:{w}" for w in query.folder_words]
    if query.extensions:
        terms.append("ext:" + ";".join(query.extensions))
    stamp = "%Y-%m-%dT%H:%M:%S"
    if query.after is not None:
        terms.append("dm:>=" + datetime.fromtimestamp(query.after).strftime(stamp))
    if query.before is not None:
        terms.append("dm:<=" + datetime.fromtimestamp(query.before).strftime(stamp))
    return terms


def query_files(
    query: Query, *, match_folders: bool = False, any_word: bool = False, limit: int = 300
) -> list[FileHit]:
    # Exporting to a UTF-8 file sidesteps the console code page, which garbles Unicode names.
    handle, export = tempfile.mkstemp(suffix=".m3u8")
    os.close(handle)
    try:
        _run(
            ["-n", str(limit), "-sort", "date-modified-descending", "-export-m3u8", export,
             *build_terms(query, match_folders=match_folders, any_word=any_word)],
            timeout=10,
        )
        lines = Path(export).read_text(encoding="utf-8-sig").splitlines()
    finally:
        os.unlink(export)

    hits: list[FileHit] = []
    for path in lines:
        if not path or path.startswith("#") or skip_path(path):
            continue
        try:
            info = os.stat(path)
        except OSError:
            continue
        hits.append(FileHit(path, os.path.basename(path), info.st_size, info.st_mtime))
    return hits

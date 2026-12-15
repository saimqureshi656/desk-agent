"""Backend B: our own SQLite FTS5 index of file names. Needs nothing installed."""

from __future__ import annotations

import ctypes
import os
import sqlite3
import stat
import string
import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .common import FileHit, Query, skip_dir, split_words

DEFAULT_DB = Path(__file__).resolve().parent.parent.parent / "data" / "index.db"
BATCH = 2000
_HIDDEN = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM
# Following these would index files twice or loop forever. OneDrive folders are also reparse
# points but carry other tags, so they are still indexed.
_LINK_TAGS = {stat.IO_REPARSE_TAG_SYMLINK, stat.IO_REPARSE_TAG_MOUNT_POINT}

_SCHEMA = """
CREATE TABLE files(
    id INTEGER PRIMARY KEY, path TEXT NOT NULL, name TEXT NOT NULL,
    ext TEXT NOT NULL, size INTEGER NOT NULL, mtime REAL NOT NULL);
CREATE VIRTUAL TABLE names USING fts5(name, folder, content='', tokenize='unicode61');
"""


def fixed_drives() -> list[str]:
    if os.name != "nt":
        return [str(Path.home())]
    drive_fixed = 3
    roots = (f"{letter}:\\" for letter in string.ascii_uppercase)
    return [r for r in roots if ctypes.windll.kernel32.GetDriveTypeW(r) == drive_fixed]


def walk(roots: Iterable[str]) -> Iterator[tuple[str, str, int, float]]:
    """Yield (path, name, size, mtime), silently skipping whatever can't be read."""
    stack = list(reversed(list(roots)))
    seen: set[str] = set()  # the home folder is scanned first, then met again under C:\
    while stack:
        folder = stack.pop()
        key = os.path.normcase(os.path.normpath(folder))
        if key in seen:
            continue
        seen.add(key)
        at_root = os.path.dirname(folder) == folder
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        # On Windows this stat comes from the directory listing: no extra disk I/O.
                        info = entry.stat(follow_symlinks=False)
                        if getattr(info, "st_file_attributes", 0) & _HIDDEN:
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if getattr(info, "st_reparse_tag", 0) in _LINK_TAGS:
                                continue
                            if not skip_dir(entry.name, at_drive_root=at_root):
                                stack.append(entry.path)
                        else:
                            yield entry.path, entry.name, info.st_size, info.st_mtime
                    except OSError:
                        continue
        except OSError:
            continue


@dataclass
class IndexStatus:
    building: bool = False
    scanned: int = 0  # files seen by the running build
    total: int = 0  # files in the finished index
    built_at: float | None = None
    error: str = ""


class FileIndex:
    """Builds in a background thread into a second database, then swaps it in.

    The old index keeps answering during a rebuild. During the very first build, searches read
    the half-built database, so the home folder (scanned first) is searchable within seconds.
    """

    def __init__(self, db_path: Path = DEFAULT_DB, roots: list[str] | None = None) -> None:
        self.db_path = Path(db_path)
        self.build_path = self.db_path.with_name(self.db_path.stem + ".build.db")
        self.roots = roots
        self.status = IndexStatus()
        self._swap_lock = threading.Lock()  # Windows can't replace a file that is open
        self._start_lock = threading.Lock()
        self._moves_during_build: list[list[tuple[str, str]]] = []
        self._thread: threading.Thread | None = None
        self._load_status()

    def _load_status(self) -> None:
        if not self.db_path.exists():
            return
        try:
            with closing(sqlite3.connect(self.db_path)) as db:
                self.status.total = db.execute("SELECT count(*) FROM files").fetchone()[0]
            self.status.built_at = self.db_path.stat().st_mtime
        except sqlite3.Error:  # damaged file: treat it as missing, the next build replaces it
            self.status.total = 0
            self.status.built_at = None

    def is_stale(self, max_age_seconds: float) -> bool:
        built = self.status.built_at
        return built is None or time.time() - built > max_age_seconds

    def start_build(self) -> bool:
        """Start a background build. Returns False if one is already running."""
        with self._start_lock:
            if self.status.building:
                return False
            self.status.building = True
            self.status.scanned = 0
            self.status.error = ""
            self._thread = threading.Thread(target=self._build_safely, daemon=True)
            self._thread.start()
            return True

    def wait(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    def _build_safely(self) -> None:
        try:
            self._build()
        except Exception as error:  # a thread has nowhere to raise: report it in the sidebar
            self.status.error = f"Indexing failed: {error}"
        finally:
            # The scan may have passed these folders before the files moved, so replay the moves.
            with self._swap_lock:
                self.status.building = False
                late, self._moves_during_build = self._moves_during_build, []
                for moves in late:
                    self._update_paths(moves)

    def _build(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._swap_lock:
            for suffix in ("", "-wal", "-shm"):
                Path(f"{self.build_path}{suffix}").unlink(missing_ok=True)
        roots = self.roots or [str(Path.home()), *fixed_drives()]

        with closing(sqlite3.connect(self.build_path)) as db:
            db.execute("PRAGMA journal_mode=WAL")  # lets searches read while we write
            db.execute("PRAGMA synchronous=OFF")  # a lost index is simply rebuilt
            db.executescript(_SCHEMA)
            files: list[tuple] = []
            names: list[tuple] = []
            last_folder, folder_words = "", ""
            for row_id, (path, name, size, mtime) in enumerate(walk(roots), start=1):
                folder = os.path.dirname(path)
                if folder != last_folder:
                    last_folder, folder_words = folder, " ".join(split_words(folder))
                ext = os.path.splitext(name)[1][1:].lower()
                files.append((row_id, path, name, ext, size, mtime))
                names.append((row_id, " ".join(split_words(name)), folder_words))
                if len(files) >= BATCH:
                    self._flush(db, files, names)
                    time.sleep(0.01)  # give the UI thread a turn
            self._flush(db, files, names)
            db.execute("CREATE INDEX by_mtime ON files(mtime)")
            db.execute("CREATE INDEX by_ext ON files(ext, mtime)")
            db.commit()
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self._swap_in()
        self.status.total = self.status.scanned
        self.status.built_at = time.time()

    def _flush(self, db: sqlite3.Connection, files: list[tuple], names: list[tuple]) -> None:
        db.executemany("INSERT INTO files VALUES(?,?,?,?,?,?)", files)
        db.executemany("INSERT INTO names(rowid, name, folder) VALUES(?,?,?)", names)
        db.commit()
        self.status.scanned += len(files)
        files.clear()
        names.clear()

    def _swap_in(self) -> None:
        for attempt in range(20):
            try:
                with self._swap_lock:
                    os.replace(self.build_path, self.db_path)
                return
            except PermissionError:  # antivirus or another process holds it for a moment
                if attempt == 19:
                    raise
                time.sleep(0.25)

    def search(
        self, query: Query, *, match_folders: bool = False, any_word: bool = False,
        substring: bool = False, limit: int = 300,
    ) -> list[FileHit]:
        """Newest matching files. Words match as prefixes, or anywhere if `substring`."""
        where: list[str] = []
        params: list[object] = []
        source = "files f"
        glue = " OR " if any_word else " AND "
        if query.words and substring:
            where.append("(" + glue.join(["f.name LIKE ?"] * len(query.words)) + ")")
            params += [f"%{w}%" for w in query.words]
        elif query.words:
            source = "names JOIN files f ON f.id = names.rowid"
            column = "{name folder}" if match_folders else "{name}"
            match = glue.join(f'"{w}"*' for w in query.words)
            where.append("names MATCH ?")
            params.append(f"{column} : ({match})")
        for word in query.folder_words:
            where.append("f.path LIKE ?")
            params.append(f"%{word}%\\%" if os.name == "nt" else f"%{word}%/%")
        if query.extensions:
            where.append(f"f.ext IN ({','.join('?' * len(query.extensions))})")
            params += query.extensions
        if query.after is not None:
            where.append("f.mtime >= ?")
            params.append(query.after)
        if query.before is not None:
            where.append("f.mtime <= ?")
            params.append(query.before)
        sql = (
            f"SELECT f.path, f.name, f.size, f.mtime FROM {source} "
            f"WHERE {' AND '.join(where) or '1'} ORDER BY f.mtime DESC LIMIT ?"
        )
        with self._swap_lock:
            path = self.db_path if self.db_path.exists() else self.build_path
            if not path.exists():
                return []
            try:
                with closing(sqlite3.connect(path, timeout=5)) as db:
                    rows = db.execute(sql, [*params, limit]).fetchall()
            except sqlite3.OperationalError:
                return []  # the first build hasn't created its tables yet
        return [FileHit(*row) for row in rows]

    def record_moves(self, moves: Iterable[tuple[str, str]]) -> None:
        """Keep the index right after organize/undo, without a full rebuild."""
        moves = list(moves)
        with self._swap_lock:
            if self.status.building:
                self._moves_during_build.append(moves)
            self._update_paths(moves)

    def _update_paths(self, moves: list[tuple[str, str]]) -> None:
        if not self.db_path.exists():
            return
        targets = dict(moves)
        try:
            with closing(sqlite3.connect(self.db_path, timeout=5)) as db:
                # One scan beats one unindexed lookup per moved file.
                changed = [
                    (targets[path], os.path.basename(targets[path]), row_id)
                    for row_id, path in db.execute("SELECT id, path FROM files")
                    if path in targets
                ]
                db.executemany("UPDATE files SET path = ?, name = ? WHERE id = ?", changed)
                db.commit()
        except sqlite3.Error:
            pass  # only freshness is lost; the next rebuild repairs it

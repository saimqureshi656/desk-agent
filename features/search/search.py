"""Unified search: picks a backend, widens the query when needed, ranks the results."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time as day_time
from functools import lru_cache, partial

from . import everything
from .common import FileHit, Query, split_words
from .indexer import FileIndex

# Models sometimes say "image" instead of listing extensions, so accept both.
EXTENSION_GROUPS = {
    "image": "jpg jpeg png gif webp heic bmp tiff", "video": "mp4 mkv mov avi webm wmv",
    "audio": "mp3 wav m4a flac ogg aac", "document": "pdf doc docx txt odt rtf md",
    "spreadsheet": "xlsx xls csv ods", "presentation": "pptx ppt odp",
    "archive": "zip rar 7z tar gz",
}
EXTENSION_GROUPS["photo"] = EXTENSION_GROUPS["picture"] = EXTENSION_GROUPS["image"]
# Words about the request rather than the file's name.
STOP_WORDS = {"file", "files", "the", "my", "a", "an", "of", "for", "to", "and", "in", "on", "with"}


@dataclass
class SearchResult:
    hits: list[FileHit]
    backend: str  # "Everything" or "built-in index"
    strong_match: bool = False
    note: str = ""


def parse_date(value: str | None, *, end_of_day: bool = False) -> float | None:
    """ISO text to a timestamp. A date without a time covers that whole day."""
    if not value or not value.strip():
        return None
    text = value.strip()
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as error:
        raise ValueError(f"'{value}' is not an ISO date such as 2026-01-31") from error
    if end_of_day and len(text) <= 10:
        moment = datetime.combine(moment.date(), day_time.max)
    return moment.timestamp()


def normalize_extensions(extensions: list[str] | None) -> list[str]:
    result: list[str] = []
    for raw in extensions or []:
        name = raw.strip().lower().lstrip("*.")
        group = EXTENSION_GROUPS.get(name) or EXTENSION_GROUPS.get(name.rstrip("s"))
        result += group.split() if group else [name]
    # Only letters and digits reach the backends' query syntax.
    return list(dict.fromkeys(ext for ext in result if ext.isalnum()))


def match_quality(hit: FileHit, words: list[str]) -> float:
    """5 exact name, 4 all whole words, 3 all prefixes, 2 all substrings, below 2 partial."""
    if not words:
        return 0.0
    stem_words = split_words(os.path.splitext(hit.name)[0])
    name_words = split_words(hit.name)
    lower = hit.name.lower()
    if stem_words == words:
        return 5.0
    if all(w in name_words for w in words):
        return 4.0
    if all(any(n.startswith(w) for n in name_words) for w in words):
        return 3.0
    if all(w in lower for w in words):
        return 2.0
    in_name = sum(w in lower for w in words)
    folders = split_words(os.path.dirname(hit.path))
    in_folder = sum(w not in lower and any(f.startswith(w) for f in folders) for w in words)
    return (in_name + 0.5 * in_folder) / len(words)


def rank(hits: list[FileHit], words: list[str]) -> list[FileHit]:
    return sorted(hits, key=lambda h: (-match_quality(h, words), -h.modified))


@lru_cache(maxsize=1)
def _everything_probe(_bucket: int) -> bool:
    return everything.is_available()


def everything_available() -> bool:
    """Cached for 15 seconds, because the UI asks on every redraw."""
    return _everything_probe(int(time.time() // 15))


Step = Callable[[], list[FileHit]]


def _collect(main: list[Step], fallbacks: list[Step]) -> list[FileHit]:
    """Run the main searches, then ever looser ones until something that still exists turns up."""
    found: dict[str, FileHit] = {}

    def run(step: Step) -> None:
        for hit in step():
            if os.path.exists(hit.path):
                found.setdefault(os.path.normcase(hit.path), hit)

    for step in main:
        run(step)
    for step in fallbacks:
        if found:
            break
        run(step)
    return list(found.values())


def drop_weak(hits: list[FileHit], words: list[str]) -> list[FileHit]:
    """When some names fully match, hide files that merely sit in a matching folder."""
    if any(match_quality(h, words) >= 2 for h in hits):
        return [h for h in hits if match_quality(h, words) > 0.5]
    return hits


def search(
    index: FileIndex,
    name_keywords: str = "",
    extensions: list[str] | None = None,
    modified_after: str | None = None,
    modified_before: str | None = None,
    folder_hint: str | None = None,
    limit: int = 10,
) -> SearchResult:
    """Find files. Raises ValueError for filters that can't be understood."""
    words = split_words(name_keywords or "")
    words = [w for w in words if w not in STOP_WORDS] or words
    query = Query(
        words=words,
        extensions=normalize_extensions(extensions),
        after=parse_date(modified_after),
        before=parse_date(modified_before, end_of_day=True),
        folder_words=split_words(folder_hint or ""),
    )
    if not (words or query.extensions or query.after or query.before or query.folder_words):
        raise ValueError("Give at least one of: name_keywords, extensions, a date, folder_hint.")
    limit = max(1, min(int(limit or 10), 20))

    # Main: words in the file name, or spread over name and folders ("DBMS/assignment 1.pdf").
    main = [{}, {"match_folders": True}] if words else [{}]
    loose = [{"any_word": True}] if len(words) > 1 else []

    def steps(find: Callable[..., list[FileHit]], options: list[dict[str, bool]]) -> list[Step]:
        return [partial(find, query, **option) for option in options]

    backend, note = "built-in index", ""
    hits: list[FileHit] | None = None
    if everything_available():
        try:
            hits = _collect(steps(everything.query_files, main), steps(everything.query_files, loose))
            backend = "Everything"
        except everything.EverythingError:
            hits = None  # it was closed a moment ago: fall through to our own index
    if hits is None:
        hits = _collect(
            steps(index.search, main),
            # Everything matches inside words by itself; our index needs a separate pass.
            steps(index.search, ([{"substring": True}] if words else []) + loose),
        )
        if index.status.building and index.status.built_at is None:
            note = "The file index is still being built, so some files may be missing."
        elif index.status.built_at is None:
            note = "There is no file index yet. Open the sidebar and press Reindex."

    ranked = rank(drop_weak(hits, words), words)[:limit]
    strong = bool(ranked) and bool(words) and match_quality(ranked[0], words) >= 3 and (
        len(ranked) == 1 or match_quality(ranked[0], words) > match_quality(ranked[1], words)
    )
    return SearchResult(ranked, backend, strong, note)

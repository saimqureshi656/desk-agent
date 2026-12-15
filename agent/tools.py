"""The tools the LLM can call: their JSON schemas, and the code that runs them.

No tool here changes anything on disk. `plan_organize` and `update_cv` only create a card in
the chat; the user's click on Apply or Confirm is what makes the change.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from features.cv.operations import (
    SECTIONS, Change, CVError, apply_operations, diff_cvs, missing_dates, unsupported_numbers,
)
from features.cv.schema import CV
from features.cv.store import CVStore
from features.organize import OrganizeError, OrganizePlan, plan_organize
from features.search.indexer import FileIndex
from features.search.search import SearchResult, search

# --- Cards: what a tool leaves in the chat for the user to see and click -----------------------


@dataclass
class SearchCard:
    result: SearchResult


@dataclass
class OrganizeCard:
    plan: OrganizePlan
    status: str = "pending"  # pending | applied | undone | cancelled | replaced
    outcome: list[str] = field(default_factory=list)
    batch_time: str = ""  # the log entry to undo


@dataclass
class CVCard:
    new: CV
    changes: list[Change]
    warnings: list[str] = field(default_factory=list)
    status: str = "pending"  # pending | saved | discarded | replaced
    outcome: list[str] = field(default_factory=list)
    resume: CV | None = None  # set when this replaces the CV with an attached resume: that resume, as read


Card = SearchCard | OrganizeCard | CVCard


@dataclass
class ToolContext:
    index: FileIndex
    cv_store: CVStore
    said: str = ""  # everything the user typed, to check the CV text against
    pending_cv: CV | None = None  # a proposal still waiting for Confirm
    cards: list[Card] = field(default_factory=list)
    cv_failures: int = 0


def propose_cv(current: CV, new: CV, said: str) -> CVCard:
    """Build the confirm/discard card for a changed CV."""
    changes = diff_cvs(current, new)
    warnings = []
    if numbers := unsupported_numbers(changes, said):
        warnings.append(f"Please check these numbers, which you didn't mention: {', '.join(numbers)}")
    if undated := missing_dates(changes, new):
        warnings.append(f"No dates given for: {'; '.join(undated)}")
    return CVCard(new, changes, warnings)


# --- Schemas ----------------------------------------------------------------------------------


def _tool(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


# Optional fields also accept null: models often send it, and Groq rejects what the schema doesn't allow.
_OPTIONAL_TEXT = ["string", "null"]

TOOLS: list[dict[str, Any]] = [
    _tool(
        "search_files",
        "Find files on this computer by name, type, date or folder. Searches names, not contents. "
        "The user sees the results as cards with Open buttons.",
        {
            "name_keywords": {
                "type": _OPTIONAL_TEXT,
                "description": "Words likely in the file name, e.g. 'dbms assignment'. Leave out words "
                "that describe the type, date or folder. Empty if the name is unknown.",
            },
            "extensions": {
                "type": ["array", "null"], "items": {"type": "string"},
                "description": "e.g. ['pdf'] or ['docx','doc']. Groups also work: image, video, audio, "
                "document, spreadsheet, presentation, archive.",
            },
            "modified_after": {"type": _OPTIONAL_TEXT, "description": "ISO date, inclusive, e.g. 2026-01-31"},
            "modified_before": {"type": _OPTIONAL_TEXT, "description": "ISO date, inclusive"},
            "folder_hint": {
                "type": _OPTIONAL_TEXT,
                "description": "Folder name the file is in, only if the user mentioned one",
            },
            "limit": {"type": ["integer", "null"], "description": "Default 5, at most 20"},
        },
        [],
    ),
    _tool(
        "plan_organize",
        "Preview sorting a folder's loose files into Images/Documents/Videos/Archives/Code/Others. "
        "Moves nothing: the user reviews the preview and presses Apply.",
        {
            "folder_path": {
                "type": "string",
                "description": "Full path, or just the folder name the user gave, e.g. 'Downloads'",
            },
            "mode": {"type": "string", "enum": ["by_type"]},
        },
        ["folder_path"],
    ),
    _tool("get_cv", "Get the user's current CV as JSON.", {}, []),
    _tool(
        "update_cv",
        "Propose changes to the CV. The user sees a before/after diff and presses Confirm. "
        "Put all changes of one request into a single call.",
        {
            "operations": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "op": {"type": "string", "enum": ["add", "update", "remove"]},
                        "section": {"type": "string", "enum": list(SECTIONS)},
                        "match": {
                            "type": ["object", "string", "null"],
                            "description": "For update/remove: which entry, e.g. {\"company\": \"Systems Ltd\"}",
                        },
                        "data": {
                            "type": ["object", "null"],
                            "description": (
                                "The fields to set; for update, only those that change (lists are replaced "
                                "whole, so repeat items to keep). Per section: "
                                "personal {name,email,phone,location,linkedin,github,summary}; "
                                "education {degree,institute,start,end,grade}; "
                                "experience {role,company,start,end,bullets[]}; "
                                "projects {name,tech[],description,link}; "
                                "skills {\"Category\": [\"item\"]}; "
                                "certifications and achievements {\"text\": \"...\"}"
                            ),
                        },
                    },
                    "required": ["op", "section"],
                },
            }
        },
        ["operations"],
    ),
]


# --- Running a tool ---------------------------------------------------------------------------


def _search_files(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    result = search(
        ctx.index,
        name_keywords=args.get("name_keywords") or "",
        extensions=args.get("extensions"),
        modified_after=args.get("modified_after"),
        modified_before=args.get("modified_before"),
        folder_hint=args.get("folder_hint"),
        limit=args.get("limit") or 5,
    )
    if result.hits:
        # A refined search replaces the earlier attempt instead of stacking up cards.
        ctx.cards = [c for c in ctx.cards if not isinstance(c, SearchCard)] + [SearchCard(result)]
    answer: dict[str, Any] = {
        "count": len(result.hits),
        "one_strong_match": result.strong_match,
        "files": [
            {"name": h.name, "path": h.path, "size_bytes": h.size, "modified": h.modified_text}
            for h in result.hits[:10]
        ],
    }
    if result.note:
        answer["note"] = result.note
    if not result.hits:
        answer["hint"] = "Nothing found. Try once more with fewer or different keywords, then tell the user."
    return answer


def _plan_organize(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    plan = plan_organize(str(args.get("folder_path") or ""), args.get("mode") or "by_type")
    if not plan.moves:
        return {"folder": plan.folder, "files_to_move": 0, "note": "No loose files to sort here."}
    ctx.cards.append(OrganizeCard(plan))
    return {
        "folder": plan.folder, "files_to_move": len(plan.moves), "by_category": plan.counts,
        "left_alone": len(plan.skipped), "warning": plan.warning,
        "status": "Preview shown. Nothing has moved. Ask the user to press Apply or Cancel.",
    }


def _get_cv(_args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    cv = ctx.pending_cv or ctx.cv_store.load()
    answer: dict[str, Any] = {"cv": cv.model_dump()}
    if ctx.pending_cv:
        answer["note"] = "Includes proposed changes the user has not confirmed yet."
    return answer


def _update_cv(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    current = ctx.cv_store.load()
    base = ctx.pending_cv or current  # build on a proposal that is still waiting for Confirm
    new = apply_operations(base, args.get("operations"))
    if new == base:
        return {"status": "No change: the CV already says this. Tell the user."}
    ctx.pending_cv = new
    card = propose_cv(current, new, ctx.said)
    ctx.cards = [c for c in ctx.cards if not isinstance(c, CVCard)] + [card]
    return {
        "status": "PROPOSED only: the CV is not changed yet. Start your reply with \"I've proposed\" and "
        "ask the user to press Confirm or Discard.",
        "changed": [f"{c.section}: {c.label}" for c in card.changes],
        "mention_to_user": card.warnings,
    }


_HANDLERS = {
    "search_files": _search_files,
    "plan_organize": _plan_organize,
    "get_cv": _get_cv,
    "update_cv": _update_cv,
}


def dispatch(name: str, arguments: str, ctx: ToolContext) -> str:
    """Run one tool call. Every failure comes back as text the LLM can react to."""
    try:
        if name not in _HANDLERS:
            raise ValueError(f"Unknown tool {name!r}. Available: {list(_HANDLERS)}")
        try:
            args = json.loads(arguments or "{}")
        except json.JSONDecodeError as error:
            raise ValueError(f"The arguments are not valid JSON: {error}") from error
        if not isinstance(args, dict):
            raise ValueError("The arguments must be a JSON object.")
        answer = _HANDLERS[name](args, ctx)
    except (ValueError, TypeError, AttributeError, OSError, CVError, OrganizeError) as error:
        answer = {"error": str(error)}
        if name == "update_cv":
            ctx.cv_failures += 1
            answer["next"] = (
                "Fix the operations and call update_cv once more." if ctx.cv_failures == 1
                else "Don't call update_cv again. Tell the user briefly what went wrong."
            )
    return json.dumps(answer, ensure_ascii=False, separators=(",", ":"))

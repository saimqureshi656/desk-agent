"""Apply add/update/remove operations to a CV, and describe what changed."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from .schema import CV

# Sections made of objects, with the fields that identify an entry.
RECORDS = {
    "education": ("degree", "institute"),
    "experience": ("role", "company"),
    "projects": ("name",),
}
TEXT_LISTS = ("certifications", "achievements")
SECTIONS = ("personal", *RECORDS, "skills", *TEXT_LISTS)


class CVError(Exception):
    """An operation that can't be applied. The message tells the model how to fix it."""


@dataclass
class Change:
    section: str
    label: str
    before: str  # empty when something was added
    after: str  # empty when something was removed


# --- Applying operations --------------------------------------------------------------------


def explain_validation(error: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(map(str, e['loc'])) or 'CV'}: {e['msg']}" for e in error.errors()[:8]
    )


def _same(a: Any, b: Any) -> bool:
    return str(a).strip().casefold() == str(b).strip().casefold()


def _contains(text: str, part: str) -> bool:
    return part.strip().casefold() in text.casefold()


def _find(items: list[Any], match: Any, section: str) -> int:
    """Index of the one item meant by `match` (a text or {field: value}); exact beats partial."""
    if not match:
        raise CVError(f"'match' is required to update or remove something in {section}.")
    if isinstance(match, dict) and section in TEXT_LISTS:
        match = next(iter(match.values()))

    def fits(item: Any, test: Any) -> bool:
        if isinstance(match, dict):
            return all(test(str(item.get(k, "")), str(v)) for k, v in match.items())
        texts = [item] if isinstance(item, str) else [str(item[k]) for k in RECORDS[section]]
        return any(test(text, str(match)) for text in texts)

    found: list[int] = []
    for test in (_same, _contains):
        found = [i for i, item in enumerate(items) if fits(item, test)]
        if len(found) == 1:
            return found[0]
        if found:
            break
    labels = [i if isinstance(i, str) else " at ".join(i[k] for k in RECORDS[section]) for i in items]
    problem = "matches several entries" if found else "matches nothing"
    raise CVError(f"match {match!r} {problem} in {section}. Entries: {labels or 'none'}")


def _need_object(data: Any, section: str) -> dict[str, Any]:
    if not isinstance(data, dict) or not data:
        raise CVError(f"'data' for {section} must be a non-empty object.")
    return data


def _edit_record(cv: dict[str, Any], op: str, section: str, match: Any, data: Any) -> None:
    items = cv[section]
    if op == "add":
        data = _need_object(data, section)
        keys = RECORDS[section]
        if any(all(_same(item[k], data.get(k, "")) for k in keys) for item in items):
            raise CVError(f"This {section} entry already exists. Use op 'update' with 'match' instead.")
        items.insert(0, data)  # newest first, the way CVs are read
        return
    index = _find(items, match, section)
    if op == "remove":
        del items[index]
    else:
        items[index] = {**items[index], **_need_object(data, section)}


def _edit_text(cv: dict[str, Any], op: str, section: str, match: Any, data: Any) -> None:
    items = cv[section]
    if op == "remove":
        del items[_find(items, match or data, section)]
        return
    if isinstance(data, dict) and len(data) == 1:
        data = next(iter(data.values()))
    texts = data if isinstance(data, list) else [data]
    if not texts or not all(isinstance(t, str) and t.strip() for t in texts):
        raise CVError(f"'data' for {section} must look like {{\"text\": \"...\"}}.")
    if op == "update":
        items[_find(items, match, section)] = texts[0]
    else:
        items += [t for t in texts if not any(_same(t, old) for old in items)]


def _edit_skills(cv: dict[str, Any], op: str, match: Any, data: Any) -> None:
    skills: dict[str, list[str]] = cv["skills"]
    example = 'must look like {"Languages": ["Python"], "Tools": ["Docker"]}'

    def category(name: str) -> str:
        return next((c for c in skills if _same(c, name)), name.strip())

    if op == "remove" and not data:
        # A category name drops the whole category; any other text means one skill.
        target = next(iter(match.values()), "") if isinstance(match, dict) else match
        if not target:
            raise CVError('Say which skill to remove, e.g. data {"Tools": ["Git"]}.')
        if category(str(target)) in skills:
            del skills[category(str(target))]
            return
        data = {c: [target] for c, items in skills.items() if any(_same(target, i) for i in items)}
        if not data:
            raise CVError(f"Skill {target!r} isn't in the CV. Current skills: {skills}")

    if not isinstance(data, dict) or not data:
        raise CVError(f"'data' for skills {example}.")
    for name, items in data.items():
        items = [items] if isinstance(items, str) else items
        if not isinstance(items, list) or not all(isinstance(i, str) and i.strip() for i in items):
            raise CVError(f"'data' for skills {example}.")
        key = category(name)
        if op == "add":
            known = [skill for group in skills.values() for skill in group]
            new = [i for i in items if not any(_same(i, k) for k in known)]
            if new:
                skills[key] = skills.get(key, []) + new
        elif key not in skills:
            raise CVError(f"There is no skills category {name!r}. Categories: {list(skills)}")
        elif op == "update":
            skills[key] = items
        else:
            missing = [i for i in items if not any(_same(i, s) for s in skills[key])]
            if missing:
                raise CVError(f"{missing} not found in {key}: {skills[key]}")
            skills[key] = [s for s in skills[key] if not any(_same(s, i) for i in items)]
        if key in skills and not skills[key]:
            del skills[key]


def _edit_personal(cv: dict[str, Any], op: str, match: Any, data: Any) -> None:
    if op != "remove":
        cv["personal"].update(_need_object(data, "personal"))
        return
    target = data or match
    fields = list(target) if isinstance(target, (dict, list)) else [target]
    for name in fields:
        if name not in cv["personal"]:
            raise CVError(f"personal has no field {name!r}. Fields: {list(cv['personal'])}")
        cv["personal"][name] = ""


def apply_operations(cv: CV, operations: Any) -> CV:
    """Return a new, validated CV. All operations succeed or none do. Raises CVError."""
    if not isinstance(operations, list) or not operations:
        raise CVError("'operations' must be a non-empty list.")
    draft = cv.model_dump()
    for number, operation in enumerate(operations, start=1):
        if not isinstance(operation, dict):
            raise CVError(f"Operation {number} must be an object.")
        op, section = operation.get("op"), operation.get("section")
        match, data = operation.get("match"), operation.get("data")
        try:
            if op not in ("add", "update", "remove"):
                raise CVError(f"op must be add, update or remove, not {op!r}.")
            if section in RECORDS:
                _edit_record(draft, op, section, match, data)
            elif section in TEXT_LISTS:
                _edit_text(draft, op, section, match, data)
            elif section == "skills":
                _edit_skills(draft, op, match, data)
            elif section == "personal":
                _edit_personal(draft, op, match, data)
            else:
                raise CVError(f"section must be one of {list(SECTIONS)}, not {section!r}.")
            # Validate after every step, so later ones can rely on complete entries.
            draft = CV.model_validate(draft).model_dump()
        except ValidationError as error:
            raise CVError(f"Operation {number} is invalid: {explain_validation(error)}") from error
        except CVError as error:
            raise CVError(f"Operation {number}: {error}") from error
    return CV.model_validate(draft)


# --- Describing changes ---------------------------------------------------------------------


def _dates(item: dict[str, Any]) -> str:
    return " – ".join(d for d in (item["start"], item["end"]) if d)


def _describe(section: str, item: dict[str, Any]) -> str:
    if section == "education":
        lines = [f"{item['degree']}, {item['institute']}", _dates(item), item["grade"]]
    elif section == "experience":
        bullets = [f"• {b}" for b in item["bullets"]]
        lines = [f"{item['role']}, {item['company']}", _dates(item), *bullets]
    else:
        lines = [item["name"], ", ".join(item["tech"]), item["description"], item["link"]]
    return "\n".join(line for line in lines if line)


def _flatten(cv: CV) -> dict[tuple[str, str], str]:
    """Every comparable piece of the CV, as (section, label) -> readable text."""
    data = cv.model_dump()
    flat = {("personal", key): value for key, value in data["personal"].items() if value}
    for section, keys in RECORDS.items():
        for item in data[section]:
            label = " at ".join(item[k] for k in keys)
            while (section, label) in flat:  # e.g. the same role at the same company, twice
                label += " (another)"
            flat[(section, label)] = _describe(section, item)
    flat |= {("skills", name): ", ".join(items) for name, items in data["skills"].items()}
    for section in TEXT_LISTS:
        flat |= {(section, text): text for text in data[section]}
    return flat


def diff_cvs(old: CV, new: CV) -> list[Change]:
    before, after = _flatten(old), _flatten(new)
    changes = [
        Change(*key, before.get(key, ""), after.get(key, ""))
        for key in dict.fromkeys([*before, *after])
        if before.get(key) != after.get(key)
    ]
    return sorted(changes, key=lambda c: SECTIONS.index(c.section))


def unsupported_numbers(changes: Iterable[Change], said: str) -> list[str]:
    """Numbers in the new text that the user never mentioned: a cheap check for inventions."""
    said_numbers = set(re.findall(r"\d+", said))
    found: list[str] = []
    for change in changes:
        known = said_numbers | set(re.findall(r"\d+", change.before))
        found += [n for n in re.findall(r"\d+", change.after) if n not in known]
    return list(dict.fromkeys(found))


def missing_dates(changes: Iterable[Change], cv: CV) -> list[str]:
    """Labels of newly added jobs or degrees that have no dates yet."""
    added = {c.label for c in changes if not c.before}
    entries: list[tuple[str, Any]] = [(f"{e.role} at {e.company}", e) for e in cv.experience]
    entries += [(f"{e.degree} at {e.institute}", e) for e in cv.education]
    return [label for label, entry in entries if label in added and not (entry.start or entry.end)]

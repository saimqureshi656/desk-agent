from __future__ import annotations

import io
import json
import sys
from types import SimpleNamespace

import pytest
from docx import Document
from pypdf import PdfReader

from features.cv.importer import extract_text, import_cv
from features.cv.operations import (
    CVError, apply_operations, diff_cvs, missing_dates, unsupported_numbers,
)
from features.cv.render import render_all, render_docx, render_pdf
from features.cv.schema import CV
from features.cv.store import ROOT, CVStore


@pytest.fixture
def cv() -> CV:
    # Not data/cv.json, which changes as soon as the app is used.
    return CVStore(path=ROOT / "data" / "sample_cv.json").load()


def op(kind: str, section: str, data=None, match=None) -> dict:
    return {"op": kind, "section": section, "data": data, "match": match}


INTERNSHIP = {"role": "Django Intern", "company": "Systems Ltd", "bullets": ["Built REST APIs."]}


def test_sample_is_used_until_a_cv_is_saved(cv, tmp_path):
    store = CVStore(tmp_path / "cv.json", tmp_path / "history", tmp_path / "out")
    assert store.load() == cv
    cv.personal.name = "Someone Else"
    store.save(cv)
    assert store.load().personal.name == "Someone Else"


def test_current_cv_is_valid():
    assert isinstance(CVStore().load(), CV)


def test_add_experience_goes_first_and_leaves_the_original_alone(cv):
    new = apply_operations(cv, [op("add", "experience", INTERNSHIP)])
    assert new.experience[0].company == "Systems Ltd"
    assert (len(cv.experience), len(new.experience)) == (1, 2)


def test_update_changes_only_the_given_fields(cv):
    new = apply_operations(cv, [op("update", "experience", {"end": "Feb 2026"}, {"company": "University"})])
    assert new.experience[0].end == "Feb 2026"
    assert new.experience[0].bullets == cv.experience[0].bullets


def test_remove(cv):
    new = apply_operations(cv, [op("remove", "projects", match={"name": "weather"})])
    assert [p.name for p in new.projects] == ["Library Management System"]


def test_skills(cv):
    new = apply_operations(cv, [op("add", "skills", {"languages": ["Python", "java"], "DevOps": ["Docker"]})])
    assert new.skills["Languages"] == ["C++", "Java", "JavaScript", "SQL", "Python"]
    assert new.skills["DevOps"] == ["Docker"]
    new = apply_operations(new, [
        op("remove", "skills", match="Docker"), op("remove", "skills", {"Tools": ["git"]})])
    assert "DevOps" not in new.skills
    assert "Git" not in new.skills["Tools"]


def test_text_lists_and_personal(cv):
    new = apply_operations(cv, [
        op("add", "certifications", {"text": "AWS Cloud Practitioner"}),
        op("update", "personal", {"location": "Karachi"}),
        op("remove", "achievements", match={"text": "programming contest"}),
    ])
    assert new.certifications == ["AWS Cloud Practitioner"]
    assert new.personal.location == "Karachi" and new.personal.name == cv.personal.name
    assert new.achievements == []


@pytest.mark.parametrize(("operations", "message"), [
    ([], "non-empty list"),
    ("add python", "non-empty list"),
    ([op("append", "skills", {})], "op must be"),
    ([op("add", "hobbies", {"text": "chess"})], "section must be"),
    ([op("add", "experience", {"role": "Intern"})], "experience.0.company"),
    ([op("add", "experience", {**INTERNSHIP, "salary": "1"})], "salary"),
    ([op("add", "skills", {"Languages": [1]})], "must look like"),
    ([op("add", "skills", ["Python"])], "must look like"),
    ([op("update", "experience", {"end": "x"}, {"company": "Nowhere"})], "matches nothing"),
    ([op("update", "projects", {"link": "x"}, {"name": "e"})], "several"),
    ([op("remove", "projects")], "'match' is required"),
    ([op("remove", "certifications", match={"text": "none yet"})], "matches nothing"),
    ([op("add", "projects", {"name": "weather dashboard"})], "already exists"),
])
def test_bad_operations_are_explained(cv, operations, message):
    with pytest.raises(CVError, match=message):
        apply_operations(cv, operations)


def test_diff_and_honesty_checks(cv):
    entry = {**INTERNSHIP, "bullets": ["Improved speed by 40% in 3 months."]}
    new = apply_operations(cv, [op("add", "experience", entry), op("add", "skills", {"Tools": ["Docker"]})])
    changes = diff_cvs(cv, new)
    assert [(c.section, c.label) for c in changes] == [
        ("experience", "Django Intern at Systems Ltd"), ("skills", "Tools")]
    assert changes[0].before == "" and "40%" in changes[0].after
    assert changes[1].before == "Git, VS Code, MySQL" and changes[1].after.endswith("Docker")
    assert unsupported_numbers(changes, "a 3-month internship") == ["40"]
    assert missing_dates(changes, new) == ["Django Intern at Systems Ltd"]
    assert diff_cvs(cv, cv) == []


def test_save_snapshots_and_renders(cv, tmp_path):
    store = CVStore(tmp_path / "cv.json", tmp_path / "history", tmp_path / "out")
    store.save(cv)
    result = store.save(apply_operations(cv, [op("add", "experience", INTERNSHIP)]))
    assert store.load().experience[0].company == "Systems Ltd"
    snapshots = list((tmp_path / "history").iterdir())
    assert len(snapshots) == 1
    assert CV.model_validate_json(snapshots[0].read_text(encoding="utf-8")) == cv
    assert result.problems == []
    assert result.docx.stat().st_size > 5000 and result.pdf.stat().st_size > 5000


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file locking")
def test_open_pdf_is_reported_not_fatal(cv, tmp_path):
    first = render_all(cv, tmp_path)
    with open(first.pdf, "rb"):
        result = render_all(cv, tmp_path)
    assert len(result.problems) == 1 and "CV.pdf is open" in result.problems[0]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["CV.docx", "CV.pdf"]


def test_rendered_files_contain_the_cv(cv, tmp_path):
    cv.personal.name = "Zoë Łukasz"  # beyond the Western character set
    render_docx(cv, tmp_path / "a.docx")
    render_pdf(cv, tmp_path / "a.pdf")
    docx_text = "\n".join(p.text for p in Document(str(tmp_path / "a.docx")).paragraphs)
    pdf_text = "\n".join(p.extract_text() for p in PdfReader(tmp_path / "a.pdf").pages)
    for text in (docx_text, pdf_text):
        for expected in ("Zoë Łukasz", "EXPERIENCE", "Library Management System", "Sep 2025"):
            assert expected in text


def test_pdf_text_reads_in_order(cv, tmp_path):
    """Applicant-tracking systems read this text, so a title must come before its dates."""
    render_pdf(cv, tmp_path / "a.pdf")
    text = PdfReader(tmp_path / "a.pdf").pages[0].extract_text()
    assert text.index("Teaching Assistant") < text.index("Sep 2025") < text.index("Guided first-year")


def test_long_and_empty_cvs_render(tmp_path):
    render_pdf(CV(), tmp_path / "empty.pdf")
    render_docx(CV(), tmp_path / "empty.docx")
    long = CV.model_validate({"experience": [
        {"role": "Very long role title " * 8, "company": f"Company {i}", "start": "September 2020",
         "end": "Present", "bullets": ["Did something useful " * 12] * 5} for i in range(12)]})
    render_pdf(long, tmp_path / "long.pdf")
    assert len(PdfReader(tmp_path / "long.pdf").pages) > 2


def test_import_reads_both_formats_and_retries_once(cv, tmp_path):
    render_docx(cv, tmp_path / "a.docx")
    render_pdf(cv, tmp_path / "a.pdf")
    for name in ("a.docx", "a.pdf"):
        assert "Ayesha Khan" in extract_text(name, (tmp_path / name).read_bytes())
    answers = iter(["not json", cv.model_dump_json()])
    assert import_cv("text", lambda *_a, **_k: SimpleNamespace(content=next(answers))) == cv


def test_import_problems_are_explained():
    with pytest.raises(CVError, match="damaged"):
        extract_text("x.pdf", b"garbage")
    with pytest.raises(CVError, match="PDF or DOCX"):
        extract_text("x.png", b"")
    empty = io.BytesIO()
    Document().save(empty)
    with pytest.raises(CVError, match="No text"):
        extract_text("x.docx", empty.getvalue())
    with pytest.raises(CVError, match="couldn't convert"):
        import_cv("text", lambda *_a, **_k: SimpleNamespace(content=json.dumps({"nope": 1})))

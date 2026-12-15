"""The real Streamlit page, driven without a browser and with a scripted LLM."""

from __future__ import annotations

import json
import shutil
from types import SimpleNamespace

import pytest
from streamlit.testing.v1 import AppTest

from agent import llm
from agent.tools import CVCard
from features.cv import store as store_module
from features.cv.render import render_docx
from features.cv.schema import CV
from features.search import search as search_module
from tests.test_agent import FakeLLM, call

RESUME = {
    "personal": {"name": "Sara Malik", "phone": "0300 1112223"},
    "education": [{"degree": "BS Software Engineering", "institute": "FAST"}],
    "skills": {"Languages": ["Go"]},
}
ADD_REACT = [call("update_cv", {"operations": [{"op": "add", "section": "skills", "data": {"Web": ["React"]}}]})]


@pytest.fixture
def page(tmp_path, monkeypatch):
    """The app on a temporary data folder, so tests never touch the user's own CV or index."""
    (tmp_path / "data").mkdir()
    shutil.copy(store_module.ROOT / "data" / "sample_cv.json", tmp_path / "data" / "cv.json")
    monkeypatch.setattr(store_module, "ROOT", tmp_path)
    monkeypatch.setattr(search_module, "everything_available", lambda: True)  # so no indexing starts
    return AppTest.from_file(str(store_module.Path(__file__).parent.parent / "app.py"), default_timeout=60).run()


def send(page: AppTest, text: str, monkeypatch, script: list, resume: bytes = b"") -> AppTest:
    """Put a message (and perhaps a resume) in the queue, exactly as the message bar does."""
    monkeypatch.setattr(llm, "chat", FakeLLM(*script))
    request = SimpleNamespace(text=text, file_name="sara.docx" if resume else "", file=resume, shown=text)
    page.session_state.waiting = request
    return page.run()


@pytest.fixture
def resume(tmp_path) -> bytes:
    render_docx(CV.model_validate(RESUME), tmp_path / "sara.docx")
    return (tmp_path / "sara.docx").read_bytes()


def last(page: AppTest) -> dict:
    assert not page.exception
    return page.session_state.chat[-1]


def test_page_has_one_message_bar_and_no_example_buttons(page):
    assert not page.exception
    assert len(page.chat_input) == 1
    assert any("How to use" in c.value for c in page.caption)
    assert not any("DBMS" in b.label for b in page.button)


def test_confirm_saves_and_offers_the_files(page, resume, monkeypatch, tmp_path):
    page = send(page, "", monkeypatch, [json.dumps(RESUME)], resume)
    page = next(b for b in page.button if b.label == "Confirm").click().run()
    assert not page.exception
    assert "Sara Malik" in (tmp_path / "data" / "cv.json").read_text(encoding="utf-8")
    assert (tmp_path / "output" / "CV.pdf").exists()
    assert {"Open PDF", "Open DOCX"} <= {b.label for b in page.button}


def test_resume_alone(page, resume, monkeypatch):
    card: CVCard = last(send(page, "", monkeypatch, [json.dumps(RESUME)], resume))["cards"][0]
    assert card.status == "pending" and card.new.personal.name == "Sara Malik"


def test_resume_with_updates_gives_one_combined_card(page, resume, monkeypatch):
    script = [json.dumps(RESUME), ADD_REACT, "I've proposed it."]
    reply = last(send(page, "add React", monkeypatch, script, resume))
    assert len(reply["cards"]) == 1
    new = reply["cards"][0].new
    assert new.personal.name == "Sara Malik"
    assert new.skills == {"Languages": ["Go"], "Web": ["React"]}
    assert reply["cards"][0].resume.skills == {"Languages": ["Go"]}  # so the updates can be shown apart
    captions = [c.value for c in page.caption]
    assert "Added · Skills · Web" in captions and not any(c.startswith("Removed") for c in captions)
    assert reply["cards"][0].warnings == ["No dates given for: BS Software Engineering at FAST"]


def test_resume_is_still_offered_if_the_updates_fail(page, resume, monkeypatch):
    script = [json.dumps(RESUME), llm.LLMError("limit reached")]
    reply = last(send(page, "add React", monkeypatch, script, resume))
    assert "limit reached" in reply["text"] and reply["cards"][0].new.personal.name == "Sara Malik"


def test_resume_is_offered_when_the_llm_only_asks_something(page, resume, monkeypatch):
    reply = last(send(page, "update it", monkeypatch, [json.dumps(RESUME), "What should I change?"], resume))
    assert reply["text"] == "What should I change?" and len(reply["cards"]) == 1


def test_a_file_that_is_no_resume_changes_nothing(page, resume, monkeypatch):
    reply = last(send(page, "", monkeypatch, [json.dumps({"personal": {"name": "Invoice"}})], resume))
    assert "doesn't look like a resume" in reply["text"] and reply["cards"] == []

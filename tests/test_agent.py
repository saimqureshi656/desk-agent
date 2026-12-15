"""The agent loop and tools, with a scripted LLM. One optional test uses the real one."""

from __future__ import annotations

import json
import os
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent import llm
from agent.agent import HISTORY_TURNS, recent, run_agent, system_message, tidy
from agent.tools import CVCard, OrganizeCard, SearchCard, ToolContext, dispatch
from features import organize
from features.cv.store import ROOT, CVStore


def call(name: str, args: dict | str) -> SimpleNamespace:
    arguments = args if isinstance(args, str) else json.dumps(args)
    return SimpleNamespace(id=f"id-{name}", function=SimpleNamespace(name=name, arguments=arguments))


class FakeLLM:
    """Plays back answers: a string is a reply, a list is a set of tool calls."""

    def __init__(self, *script) -> None:
        self.script = list(script)
        self.requests: list[list[dict]] = []

    def __call__(self, messages, tools=None, **_options):
        self.requests.append(json.loads(json.dumps(messages)))  # must be serializable
        step = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(step, Exception):
            raise step
        if isinstance(step, str):
            return SimpleNamespace(content=step, tool_calls=None)
        return SimpleNamespace(content=None, tool_calls=step)


@pytest.fixture
def files(tmp_path, make_file) -> Path:
    root = tmp_path / "files"
    make_file(root / "DBMS" / "DBMS_Assignment.pdf")
    make_file(root / "holiday.jpg")
    return root


@pytest.fixture
def ctx(tmp_path, files, index_for, no_everything, monkeypatch) -> ToolContext:
    monkeypatch.setattr(organize, "skip_dir", lambda name, at_drive_root: False)
    shutil.copy(ROOT / "data" / "sample_cv.json", tmp_path / "cv.json")
    store = CVStore(tmp_path / "cv.json", tmp_path / "history", tmp_path / "out")
    return ToolContext(index_for(files), store, said="add Python to my skills")


ADD_PYTHON = {"operations": [{"op": "add", "section": "skills", "data": {"Languages": ["Python"]}}]}
BAD_UPDATE = {"operations": [{"op": "add", "section": "experience", "data": {"role": "Intern"}}]}


def test_search_flow(ctx):
    fake = FakeLLM([call("search_files", {"name_keywords": "dbms assignment", "limit": None})], "Found it.")
    reply = run_agent("find my DBMS assignment", [], ctx, fake)
    assert reply.text == "Found it."
    assert isinstance(reply.cards[0], SearchCard) and reply.cards[0].result.strong_match
    tool_message = fake.requests[1][-1]
    assert tool_message["role"] == "tool" and "DBMS_Assignment.pdf" in tool_message["content"]


def test_organize_tool_only_previews(ctx, files):
    fake = FakeLLM([call("plan_organize", {"folder_path": str(files)})], "Check the preview.")
    reply = run_agent("organize it", [], ctx, fake)
    assert isinstance(reply.cards[0], OrganizeCard) and reply.cards[0].status == "pending"
    assert (files / "holiday.jpg").exists()


def test_cv_flow_saves_nothing_by_itself(ctx):
    before = ctx.cv_store.path.read_text(encoding="utf-8")
    fake = FakeLLM([call("get_cv", {})], [call("update_cv", ADD_PYTHON)], "Please confirm.")
    reply = run_agent("add Python to my skills", [], ctx, fake)
    card = reply.cards[0]
    assert isinstance(card, CVCard) and "Python" in card.new.skills["Languages"]
    assert ctx.cv_store.path.read_text(encoding="utf-8") == before
    # The bulky CV dump isn't carried into the next turn.
    assert not any("Library Management" in str(m["content"]) for m in reply.history)


def test_second_request_builds_on_the_unconfirmed_one(ctx):
    dispatch("update_cv", json.dumps(ADD_PYTHON), ctx)
    docker = {"operations": [{"op": "add", "section": "skills", "data": {"Tools": ["Docker"]}}]}
    dispatch("update_cv", json.dumps(docker), ctx)
    assert len(ctx.cards) == 1
    assert {c.label for c in ctx.cards[0].changes} == {"Languages", "Tools"}


def test_cv_error_goes_back_to_the_llm_for_one_retry(ctx):
    fake = FakeLLM([call("update_cv", BAD_UPDATE)], [call("update_cv", ADD_PYTHON)], "Done.")
    reply = run_agent("x", [], ctx, fake)
    first_result = json.loads(fake.requests[1][-1]["content"])
    assert "experience.0.company" in first_result["error"] and "once more" in first_result["next"]
    assert len(reply.cards) == 1
    assert "Don't call" in dispatch("update_cv", json.dumps(BAD_UPDATE), ctx)


@pytest.mark.parametrize(("name", "arguments", "expected"), [
    ("delete_files", "{}", "Unknown tool"),
    ("search_files", "{broken", "not valid JSON"),
    ("search_files", "[]", "JSON object"),
    ("search_files", '{"modified_after": "last week"}', "ISO date"),
    ("search_files", "{}", "at least one"),
    ("plan_organize", '{"folder_path": "C:\\\\"}', "whole drive"),
    ("update_cv", "{}", "non-empty list"),
])
def test_tool_errors_are_returned_as_text(ctx, name, arguments, expected):
    assert expected in json.loads(dispatch(name, arguments, ctx))["error"]
    assert ctx.cards == []


def test_malformed_arguments_never_enter_the_history(ctx):
    fake = FakeLLM([call("search_files", "{broken")], "Sorry.")
    reply = run_agent("x", [], ctx, fake)
    assert reply.history[1]["tool_calls"][0]["function"]["arguments"] == "{}"


def test_loop_stops_after_five_rounds(ctx):
    fake = FakeLLM([call("get_cv", {})])
    reply = run_agent("loop", [], ctx, fake)
    assert len(fake.requests) == 5
    assert "rephrase" in reply.text


def test_llm_failure_keeps_finished_work(ctx):
    search = [call("search_files", {"name_keywords": "dbms"})]
    reply = run_agent("x", [], ctx, FakeLLM(search, llm.LLMError("rate limit")))
    assert reply.text == "Here is what I found." and reply.cards


def test_llm_failure_without_results_is_raised(ctx):
    with pytest.raises(llm.LLMError, match="offline"):
        run_agent("x", [], ctx, FakeLLM(llm.LLMError("offline")))


def test_history_is_cut_at_a_user_message():
    turn = [{"role": "user", "content": "q"}, {"role": "tool", "content": "r"}, {"role": "assistant", "content": "a"}]
    cut = recent(turn * 10)
    assert cut[0]["role"] == "user" and len(cut) == HISTORY_TURNS * 3


def test_system_prompt_has_date_and_home():
    assert str(Path.home()) in system_message()["content"]
    assert "Today is" in system_message()["content"]


# --- llm.py -----------------------------------------------------------------------------------


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "ENV_PATH", tmp_path / "none.env")
    monkeypatch.setattr(llm.time, "sleep", lambda _s: None)
    for name in ("LLM_PROVIDER", "MODEL", "GROQ_API_KEY", "OLLAMA_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_provider_switch(env):
    assert llm.load_config().provider == "groq" and not llm.load_config().ready
    env.setenv("LLM_PROVIDER", "ollama")
    config = llm.load_config()
    assert (config.model, config.ready) == ("qwen2.5:7b", True) and "11434" in config.base_url
    env.setenv("LLM_PROVIDER", "other")
    with pytest.raises(llm.LLMError, match="LLM_PROVIDER"):
        llm.load_config()


def test_missing_key_is_friendly(env):
    with pytest.raises(llm.LLMError, match="console.groq.com"):
        llm.chat([])


@pytest.fixture
def server(env):
    """A real local HTTP server, so the actual OpenAI client is exercised end to end."""
    script: list[tuple[int, dict, dict]] = []  # (status, headers, JSON body)
    requests: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            status, headers, body = script.pop(0)
            data = json.dumps(body).encode()
            self.send_response(status)
            for name, value in {"Content-Type": "application/json", "Content-Length": str(len(data)), **headers}.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    env.setenv("LLM_PROVIDER", "ollama")
    env.setenv("OLLAMA_BASE_URL", f"http://127.0.0.1:{httpd.server_port}/v1")
    yield SimpleNamespace(script=script, requests=requests, env=env)
    httpd.shutdown()


def _ok(content: str) -> tuple[int, dict, dict]:
    message = {"role": "assistant", "content": content}
    return 200, {}, {"id": "1", "object": "chat.completion", "created": 0, "model": "m",
                     "choices": [{"index": 0, "finish_reason": "stop", "message": message}]}


def _error(status: int, message: str = "no", **headers: str) -> tuple[int, dict, dict]:
    return status, {k.replace("_", "-"): v for k, v in headers.items()}, {"error": {"message": message}}


@pytest.mark.parametrize(("script", "requests_made", "expected"), [
    ([_error(429, retry_after="2"), _ok("hi")], 2, "hi"),
    ([_error(500), _ok("hi")], 2, "hi"),
    ([_error(400, "tool_use_failed: Failed to call a function"), _ok("hi")], 2, "hi"),
    ([_error(429, retry_after="2"), _error(429, retry_after="2")], 2, llm.LLMError),
    ([_error(429, retry_after="600")], 1, llm.LLMError),  # not worth waiting ten minutes
    ([_error(401)], 1, llm.LLMError),
    ([_error(404)], 1, llm.LLMError),
])
def test_errors_retry_once_or_explain(server, script, requests_made, expected):
    server.script.extend(script)
    if isinstance(expected, str):
        assert llm.chat([{"role": "user", "content": "x"}]).content == expected
    else:
        with pytest.raises(expected):
            llm.chat([{"role": "user", "content": "x"}])
    assert len(server.requests) == requests_made


def test_rate_limit_switches_to_the_fallback_model(server):
    server.env.setenv("LLM_PROVIDER", "groq")
    server.env.setenv("GROQ_API_KEY", "test")
    server.env.setenv("MODEL", "main-model")
    server.env.setattr(llm, "GROQ_BASE_URL", os.environ["OLLAMA_BASE_URL"])
    server.script.extend([_error(429, retry_after="600"), _ok("hi")])
    assert llm.chat([{"role": "user", "content": "x"}]).content == "hi"
    assert [r["model"] for r in server.requests] == ["main-model", llm.GROQ_FALLBACK_MODEL]

    server.script.extend([_error(429, retry_after="600"), _error(429, retry_after="600")])
    with pytest.raises(llm.LLMError, match="about 10 minutes"):
        llm.chat([{"role": "user", "content": "x"}])


def test_glued_sentences_are_separated():
    assert tidy("Which one?If you like, ask.") == "Which one? If you like, ask."
    assert tidy("Open report.PDF or v1.Final.docx") == "Open report.PDF or v1.Final.docx"


def test_unreachable_server_is_friendly(env):
    env.setenv("LLM_PROVIDER", "ollama")
    env.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9/v1")
    with pytest.raises(llm.LLMError, match="Start the Ollama app"):
        llm.chat([{"role": "user", "content": "x"}])


# --- The real thing ---------------------------------------------------------------------------

llm.load_dotenv(llm.ENV_PATH)


@pytest.mark.skipif(not os.getenv("GROQ_API_KEY"), reason="GROQ_API_KEY is not set")
def test_real_groq_calls_search_files(ctx):
    names: list[str] = []

    def spy(*args, **kwargs):
        message = llm.chat(*args, **kwargs)
        names.extend(c.function.name for c in message.tool_calls or [])
        return message

    reply = run_agent("find my DBMS assignment", [], ctx, spy)
    assert "search_files" in names
    assert any(isinstance(c, SearchCard) for c in reply.cards)

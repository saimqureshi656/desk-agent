"""DeskAgent's Streamlit UI. Start it with: uv run streamlit run app.py"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any

import streamlit as st

from agent import llm
from agent.agent import run_agent
from agent.tools import Card, CVCard, OrganizeCard, SearchCard, ToolContext, propose_cv
from features.cv.importer import extract_text, import_cv
from features.cv.operations import Change, CVError, diff_cvs
from features.cv.render import render_all
from features.cv.schema import CV
from features.cv.store import CVStore
from features.organize import OrganizeError, apply_organize, last_batch, undo_organize
from features.search.common import FileHit
from features.search.indexer import FileIndex
from features.search.search import everything_available

HOW_TO = (
    "**How to use:** type what you need, e.g. *find my DBMS assignment*, *organize my Downloads folder*. "
    "For your resume, press **+** to attach it (PDF/DOCX) and write your updates in the same message. "
    "Nothing changes until you click a button. AI can make mistakes, and your text is sent to Groq."
)
store = CVStore()
state = st.session_state


@st.cache_resource
def get_index() -> FileIndex:
    """One index per app process. It refreshes in the background at every launch."""
    index = FileIndex()
    if not everything_available():
        index.start_build()
    return index


@dataclass
class Request:
    """One message from the user: text, a resume, or both."""

    text: str
    file_name: str = ""
    file: bytes = b""

    @property
    def shown(self) -> str:
        return "\n\n".join(part for part in (self.file_name and f"📎 {code(self.file_name)}", self.text) if part)


def init_state() -> None:
    state.setdefault("chat", [])  # what is shown: [{"role", "text", "cards"}], plus "said" for users
    state.setdefault("history", [])  # what the LLM sees
    state.setdefault("waiting", None)  # a Request not answered yet


# --- Small helpers --------------------------------------------------------------------------


def human_size(size: float) -> str:
    for unit in ("B", "KB", "MB"):
        if size < 1024:
            return f"{size:.0f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def code(text: str) -> str:
    """Show a file name literally, whatever Markdown characters it contains."""
    return f"`{text.replace('`', chr(39))}`"


def open_path(path: str) -> None:
    try:
        os.startfile(path)
    except OSError as error:
        st.toast(f"Couldn't open it: {error.strerror or error}", icon="⚠️")


def show_in_folder(path: str) -> None:
    if not os.path.exists(path):
        st.toast("That file isn't there any more.", icon="⚠️")
        return
    # Explorer needs this exact quoting, which a list of arguments would change.
    # A Windows file name can't contain quotes, so the path can't break out of them.
    subprocess.Popen(f'explorer /select,"{os.path.normpath(path)}"')


def say(text: str, cards: list[Card] | None = None) -> None:
    state.chat.append({"role": "assistant", "text": text, "cards": cards or []})


def tell_llm(event: str) -> None:
    """Let the LLM know what the user did with the buttons."""
    state.history.append({"role": "system", "content": f"[App event] {event}"})


def pending_cv_card() -> CVCard | None:
    cards = [c for m in state.chat for c in m["cards"] if isinstance(c, CVCard)]
    return cards[-1] if cards and cards[-1].status == "pending" else None


def retire_older(new_cards: list[Card]) -> None:
    """Only the newest preview of a kind stays clickable, so a stale one can't be applied."""
    kinds = tuple({type(c) for c in new_cards} & {OrganizeCard, CVCard})
    for message in state.chat:
        for card in message["cards"]:
            if kinds and isinstance(card, kinds) and card.status == "pending":
                card.status = "replaced"


# --- Button actions ---------------------------------------------------------------------------


def on_apply(card: OrganizeCard) -> None:
    if card.status != "pending":
        return
    card.status = "applied"
    try:
        report = apply_organize(card.plan)
    except OrganizeError as error:
        card.outcome = [str(error)]
        return
    get_index().record_moves(report.moved)
    if report.moved and (batch := last_batch()):
        card.batch_time = batch["time"]
    card.outcome = [f"Moved {len(report.moved)} files.", *(f"Skipped {p}" for p in report.problems)]
    tell_llm(f"The user applied the plan for {card.plan.folder}: {len(report.moved)} files moved.")


def on_cancel(card: OrganizeCard) -> None:
    card.status = "cancelled"
    tell_llm("The user cancelled the organize plan. Nothing moved.")


def on_undo() -> None:
    batch = last_batch()
    try:
        report = undo_organize()
    except OrganizeError as error:
        st.toast(str(error))
        return
    get_index().record_moves(report.moved)
    for message in state.chat:
        for card in message["cards"]:
            if isinstance(card, OrganizeCard) and batch and card.batch_time == batch["time"]:
                card.status = "undone"
    text = f"Undone: {len(report.moved)} files are back where they were."
    if report.problems:
        text += "\n\nCouldn't restore:\n" + "\n".join(f"- {code(p)}" for p in report.problems)
    say(text)
    tell_llm("The user undid the last organize.")


def on_confirm(card: CVCard) -> None:
    if card.status != "pending":
        return
    card.status = "saved"
    card.outcome = store.save(card.new).problems
    tell_llm("The user confirmed the CV changes. They are saved and the files are regenerated.")


def on_rebuild_files(card: CVCard) -> None:
    """Write the DOCX and PDF again, after one was open in another program."""
    card.outcome = render_all(store.load(), store.output_dir).problems


def on_discard(card: CVCard) -> None:
    card.status = "discarded"
    tell_llm("The user discarded the CV changes. The CV is unchanged.")


def on_clear() -> None:
    state.chat, state.history, state.waiting = [], [], None


# --- Cards in the chat ------------------------------------------------------------------------


def draw_file(hit: FileHit, key: str) -> None:
    with st.container(border=True):
        info, open_column, folder_column = st.columns([6, 1.3, 2], vertical_alignment="center")
        info.markdown(f"**{code(hit.name)}**")
        info.caption(f"{human_size(hit.size)} · {hit.modified_text} · {code(os.path.dirname(hit.path))}")
        open_column.button("Open", key=f"{key}-open", on_click=open_path, args=(hit.path,),
                           type="primary", width="stretch")
        folder_column.button("Show in folder", key=f"{key}-folder", on_click=show_in_folder,
                             args=(hit.path,), width="stretch")


def draw_search(card: SearchCard, key: str) -> None:
    hits = card.result.hits
    for i, hit in enumerate(hits[:5]):
        draw_file(hit, f"{key}-{i}")
    if len(hits) > 5:
        with st.expander(f"{len(hits) - 5} more"):
            for i, hit in enumerate(hits[5:], start=5):
                draw_file(hit, f"{key}-{i}")
    if card.result.note:
        st.info(card.result.note)


def draw_organize(card: OrganizeCard, key: str) -> None:
    plan = card.plan
    with st.container(border=True):
        st.markdown(f"**Organize** {code(plan.folder)}")
        st.caption(" · ".join(f"{name}: {count}" for name, count in plan.counts.items()))
        if plan.warning and card.status == "pending":
            st.warning(plan.warning)
        rows = [
            {"File": os.path.basename(m.source), "Moves to": os.path.relpath(m.target, plan.folder)}
            for m in plan.moves
        ]
        st.dataframe(rows, hide_index=True, width="stretch", height=min(300, 38 + 35 * len(rows)))
        if plan.skipped:
            st.caption(f"Left alone (hidden files, shortcuts, unfinished downloads): {len(plan.skipped)}")
        if card.status == "pending":
            apply, cancel, _ = st.columns([1, 1, 2])
            apply.button("Apply", key=f"{key}-apply", type="primary", on_click=on_apply, args=(card,),
                         width="stretch")
            cancel.button("Cancel", key=f"{key}-cancel", on_click=on_cancel, args=(card,), width="stretch")
        elif card.status == "applied":
            for number, line in enumerate(card.outcome):
                (st.warning if number or not line.startswith("Moved") else st.success)(line)
            batch = last_batch()
            if batch and batch["time"] == card.batch_time:
                st.button("Undo", key=f"{key}-undo", on_click=on_undo)
        elif card.status == "undone":
            st.caption("This was undone. The files are back where they were.")
        else:
            st.caption(f"This plan was {card.status}. Nothing moved.")


def diff_html(change: Change) -> str:
    def box(title: str, text: str, color: str) -> str:
        body = escape(text) or "<em>(nothing)</em>"
        return (
            f'<div style="flex:1;min-width:0;border-left:3px solid {color};background:{color}18;'
            f'padding:6px 10px;border-radius:4px;white-space:pre-wrap;overflow-wrap:anywhere;'
            f'font-size:0.9rem"><small>{title}</small>\n{body}</div>'
        )

    before, after = box("Before", change.before, "#dc2626"), box("After", change.after, "#16a34a")
    return f'<div style="display:flex;gap:8px;margin-bottom:8px">{before}{after}</div>'


def draw_changes(changes: list[Change]) -> None:
    for change in changes:
        verb = "Added" if not change.before else "Removed" if not change.after else "Changed"
        # A full entry names itself; a skills category or contact field needs its label.
        label = f" · {change.label}" if change.section in ("skills", "personal") else ""
        st.caption(f"{verb} · {change.section.title()}{label}")
        st.html(diff_html(change))


def draw_whole_cv(cv: CV) -> None:
    """Everything in the CV as plain text, for checking how a resume was read."""
    section = ""
    for part in diff_cvs(CV(), cv):  # compared with an empty CV, every part counts as added
        if part.section != section:
            section = part.section
            st.markdown(f"**{section.title()}**")
        label = f"{part.label.title()}: " if section in ("skills", "personal") else ""
        st.text(label + part.after)


def draw_cv_change(card: CVCard, key: str) -> None:
    with st.container(border=True):
        if card.resume:
            if updates := diff_cvs(card.resume, card.new):
                st.markdown("**Your updates**")
                draw_changes(updates)
            with st.expander("Full resume to save. Please check it was read correctly.", expanded=True):
                draw_whole_cv(card.new)
            if card.status == "pending":
                st.info("Confirm **replaces** the CV that is in the app now. The old one is kept in history.")
        else:
            st.markdown("**Proposed CV changes**")
            draw_changes(card.changes)
        if card.status == "pending":
            for warning in card.warnings:
                st.warning(warning)
            confirm, discard, _ = st.columns([1, 1, 2])
            confirm.button("Confirm", key=f"{key}-confirm", type="primary", on_click=on_confirm,
                           args=(card,), width="stretch")
            discard.button("Discard", key=f"{key}-discard", on_click=on_discard, args=(card,),
                           width="stretch")
        elif card.status == "saved":
            if card.outcome:
                st.warning("Your CV is saved, but: " + " ".join(card.outcome))
                st.button("Try again", key=f"{key}-retry", on_click=on_rebuild_files, args=(card,))
            else:
                st.success("Saved. CV.docx and CV.pdf are up to date.")
            pdf, docx = st.columns(2)
            pdf.button("Open PDF", key=f"{key}-pdf", type="primary", on_click=open_path,
                       args=(str(store.output_dir / "CV.pdf"),), width="stretch")
            docx.button("Open DOCX", key=f"{key}-docx", on_click=open_path,
                        args=(str(store.output_dir / "CV.docx"),), width="stretch")
            download_buttons(key)
        else:
            st.caption(f"These changes were {card.status}. Nothing was saved from here.")


def draw_message(message: dict[str, Any], number: int) -> None:
    with st.chat_message(message["role"]):
        st.markdown(message["text"])
        for i, card in enumerate(message["cards"]):
            key = f"m{number}-c{i}"
            if isinstance(card, SearchCard):
                draw_search(card, key)
            elif isinstance(card, OrganizeCard):
                draw_organize(card, key)
            else:
                draw_cv_change(card, key)


# --- Answering --------------------------------------------------------------------------------


def answer(request: Request) -> str:
    """Reply in the chat. Returns what the user stated, which later CV changes are checked against."""
    said, resume_card = request.text, None
    if request.file:
        try:
            resume = extract_text(request.file_name, request.file)
            said = f"{said}\n{resume}"
            resume_card = propose_cv(store.load(), import_cv(resume, llm.chat), said)
            resume_card.resume = resume_card.new
        except (CVError, llm.LLMError) as error:
            say(f"⚠️ {error}")
            return request.text
        tell_llm(
            f"The user attached the resume {request.file_name}. It is already read: get_cv returns it. It is "
            "proposed as their new CV and not confirmed yet. Apply any updates they ask for with update_cv."
        )
        if not request.text:
            show_resume(request.file_name, resume_card)
            return said

    pending = resume_card or pending_cv_card()
    everything_said = "\n".join([said, *(m["said"] for m in state.chat if m["role"] == "user")])
    ctx = ToolContext(get_index(), store, said=everything_said, pending_cv=pending.new if pending else None)
    try:
        reply = run_agent(request.text, state.history, ctx)
    except Exception as error:  # anything unexpected too: keep the chat alive during a demo
        problem = str(error) if isinstance(error, llm.LLMError) else f"Something went wrong: {error}"
        if resume_card:
            show_resume(request.file_name, resume_card, f"⚠️ I couldn't apply your updates to it. {problem}")
        else:
            say(f"⚠️ {problem}")
        return said
    state.history = reply.history
    cards = reply.cards
    for card in cards:
        if isinstance(card, CVCard) and pending:
            card.resume = pending.resume  # still the same resume, with more updates
    if resume_card and resume_card.changes and not any(isinstance(c, CVCard) for c in cards):
        cards = [*cards, resume_card]  # the LLM changed nothing further, so show the resume itself
    retire_older(cards)
    say(reply.text, cards)
    return said


def show_resume(name: str, card: CVCard, extra: str = "") -> None:
    """Show a resume that was read, without further updates."""
    if card.changes:
        retire_older([card])
        text = f"I read {code(name)}. Check it below, then press Confirm or Discard."
    else:
        text = f"{code(name)} matches your current CV, so there is nothing to change."
    say(f"{text}\n\n{extra}".strip(), [card] if card.changes else [])


# --- Sidebar ------------------------------------------------------------------------------------


def draw_index_status() -> None:
    index = get_index()
    status = index.status
    if everything_available():
        st.success("Everything is running: instant search", icon="⚡")
        return
    if status.building:
        st.progress(
            min(status.scanned / status.total, 0.99) if status.total else 0.0,
            text=f"Indexing… {status.scanned:,} files",
        )
        if not status.total:
            st.caption("First time: a minute or two. You can already search.")
        return
    if state.pop("was_building", False):
        st.rerun()  # finished: redraw once, which also stops the timer
    if status.error:
        st.error(status.error)
    elif status.built_at:
        built = datetime.fromtimestamp(status.built_at).strftime("%H:%M on %d %b")
        st.caption(f"{status.total:,} files indexed at {built}")


def download_buttons(key: str) -> None:
    for column, name in zip(st.columns(2), ("CV.pdf", "CV.docx")):
        path = store.output_dir / name
        if path.exists():
            column.download_button(f"Download {path.suffix[1:].upper()}", path.read_bytes(), file_name=name,
                                   key=f"{key}-{name}", icon=":material/download:", width="stretch")


def draw_saved_cv() -> None:
    with st.expander("📄 Saved CV"):
        try:
            cv = store.load()
        except CVError as error:
            st.error(str(error))
            return
        if not all((store.output_dir / name).exists() for name in ("CV.pdf", "CV.docx")):
            render_all(cv, store.output_dir)
        draw_whole_cv(cv)
        download_buttons("saved")


def draw_settings() -> None:
    with st.expander("⚙️ Settings"):
        try:
            config = llm.load_config()
        except llm.LLMError as error:
            st.error(str(error))
        else:
            st.markdown(f"Provider: {code(config.provider)}  \nModel: {code(config.model)}")
            st.markdown("API key: " + ("✅ found" if config.ready else "❌ missing, add it to `.env`"))
        st.caption("Change these in the `.env` file. They apply to your next message.")


def draw_sidebar() -> None:
    """Closed at first; the arrow at the top left opens it."""
    index = get_index()
    with st.sidebar:
        st.subheader("🔎 File search")
        if not everything_available():
            if st.button("Reindex", disabled=index.status.building, type="primary", width="stretch"):
                index.start_build()
                st.rerun()
            st.caption(
                "Only needed for files you added or renamed while the app is open. Takes about a minute."
            )
        building = index.status.building
        if building:
            state.was_building = True
        # Only this small part redraws on a timer, and only while there is progress to show.
        st.fragment(draw_index_status, run_every=1 if building else None)()
        st.divider()
        batch = last_batch()
        st.button("Undo last organize", on_click=on_undo, disabled=batch is None, width="stretch")
        if batch:
            st.caption(f"{len(batch['moves'])} files in {code(Path(batch['folder']).name)}")
        st.button("Clear chat", on_click=on_clear, width="stretch")
        draw_saved_cv()
        draw_settings()


# --- Page ---------------------------------------------------------------------------------------


def main() -> None:
    st.set_page_config(page_title="DeskAgent", page_icon="🖥️", layout="centered", initial_sidebar_state="collapsed")
    init_state()
    draw_sidebar()
    st.title("DeskAgent")
    st.caption(HOW_TO)

    for number, message in enumerate(state.chat):
        draw_message(message, number)

    typed = st.chat_input(
        "Type a request, or attach your resume with updates", accept_file=True, file_type=["pdf", "docx"]
    )
    if typed:
        upload = typed.files[0] if typed.files else None
        state.waiting = Request(
            typed.text.strip(), upload.name if upload else "", upload.getvalue() if upload else b""
        )
    if state.waiting:
        # Cleared only once answered: if a click elsewhere interrupts this run, the next one resumes.
        with st.chat_message("user"):
            st.markdown(state.waiting.shown)
        with st.chat_message("assistant"), st.spinner("Working on it…"):
            said = answer(state.waiting)
        reply = state.chat.pop()
        state.chat += [{"role": "user", "text": state.waiting.shown, "said": said, "cards": []}, reply]
        state.waiting = None
        st.rerun()


main()

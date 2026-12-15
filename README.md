# DeskAgent

A desktop AI agent for Windows. Chat with it in plain English to:

1. **Find files** anywhere on the PC and open them.
2. **Organize a folder** by file type, with a preview first and an undo.
3. **Update your CV**. It writes the change, shows you a before/after, and regenerates DOCX and PDF.

The AI can only *propose*. Nothing is moved, saved or opened until you click a button.

New here? Read [How to run it](docs/1_How_to_Run.pdf) and [How it works](docs/2_How_It_Works.pdf), written for beginners.

## Setup

1. Install uv, then open a new terminal:
   `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`
2. `git clone https://github.com/saimqureshi656/desk-agent.git`, then `cd desk-agent`
3. `copy .env.example .env`, then paste your Groq key into `.env` (free at [console.groq.com](https://console.groq.com/keys)).
   Keep the key out of `.env.example`, because git tracks that file.
4. Optional, for instant whole-PC search: install and start Everything from [voidtools.com](https://www.voidtools.com),
   and put `es.exe` (their command-line tool) in the project folder
5. First time, for the demo: `uv run python scripts/make_demo_files.py`
6. `uv run streamlit run app.py`

Without Everything, the app builds its own index when it starts. That takes a minute or two, and you can search meanwhile.

## Demo script

Before recording: run step 5, start the app, and wait about a minute for the file index (the **»** arrow opens the sidebar, which shows progress).

| | Type this | Then |
|---|---|---|
| 1 | `find my DBMS assignment` | Click **Open**, then **Show in folder** |
| 2 | `find photos from the last 7 days in my Messy_Downloads folder` | |
| 3 | `organize my Messy_Downloads folder` | Check the preview, click **Apply**, look at the folder, click **Undo** |
| 4 | `I just finished a 3-month Django internship at Systems Ltd, from June to August 2026. I built REST APIs for their HR portal. Also add Python and Docker to my skills.` | Check the diff, click **Confirm**, click **Open PDF** |

To record again: rerun step 5 (it resets the demo folder and its dates), restore the sample CV with
`copy data\sample_cv.json data\cv.json`, and click **Clear chat** in the sidebar.

## Settings (`.env`)

| Name | Meaning |
|---|---|
| `GROQ_API_KEY` | Your Groq key |
| `LLM_PROVIDER` | `groq` (default) or `ollama` |
| `MODEL` | Empty uses `openai/gpt-oss-120b` on Groq, `qwen2.5:7b` on Ollama |

**Offline:** install [Ollama](https://ollama.com), run `ollama pull qwen2.5:7b`, set `LLM_PROVIDER=ollama`.

## Good to know

- **Groq's free limits** (December 2026): 8,000 tokens a minute and 100 requests a day, for each model. One chat
  message uses 2 or 3 requests. When the main model runs out, the app switches to `openai/gpt-oss-20b`, which has its
  own allowance. That gives roughly 60 to 100 messages a day, so don't spend them all rehearsing.
- **Privacy:** with Groq, your messages, your CV, and the names and paths of matching files are sent to Groq.
  File contents are not, except a CV you import. With Ollama, everything stays on the PC.
- Search looks at file names and folders, not inside files. It skips Windows, Program Files, AppData and hidden folders.
- Files created while the app runs appear after **Reindex** in the sidebar, which takes about a minute (or at once with Everything).
- Organizing sorts only the loose files in a folder. Subfolders, shortcuts and hidden files stay put.
- Every confirmed CV change keeps the previous version in `data/cv_history/`.
- The PDF embeds Calibri, which has no Urdu or Arabic letters. Write the CV in Latin script.

## Using your own resume

Click **+** in the message bar, pick a PDF or DOCX, and send it. You can write updates in the same message, such as
`add React to my skills and change my phone number to 0300 1234567`. Check the before/after view, then click
**Confirm**. This replaces the CV in the app; your original file is not changed. Scanned resumes don't work, because
they contain no text.

Your resume is then stored in `data/cv.json`. Git ignores that file, so it is never uploaded with the code.

## Tests

`uv run pytest`

One test talks to the real Groq API and runs only if a key is set. Another needs Everything running.

## Code map

| | |
|---|---|
| `app.py` | Streamlit UI, and the only place that applies changes |
| `agent/` | LLM client, tool-calling loop, tool definitions |
| `features/search/` | Everything backend, SQLite FTS5 index, ranking |
| `features/organize.py` | Plan, apply, undo |
| `features/cv/` | CV model, operations and diff, storage, import, DOCX/PDF |

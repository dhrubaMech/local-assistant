# Local Assistant

An offline-first personal assistant for **Intel Core Ultra** PCs on **Windows**. Everything runs on your machine:

- **Ollama** for the language model (Q4 models such as `qwen3.5:9b`)
- **faster-whisper** for speech-to-text
- **openpyxl** for Excel task logging
- **PySide6 / QML** glass dashboard (a smaller Tkinter to-do widget is still available)

![Local Assistant glass dashboard](assests/dashboard-new.png)

## Contents

- [Quick start](#quick-start)
- [Using the dashboard](#using-the-dashboard)
- [Command line](#command-line)
- [Models and runtimes](#models-and-runtimes)
- [Benchmark the LLM](#benchmark-the-llm)
- [Configuration (`.env`)](#configuration-env)
- [Project layout](#project-layout)
- [Roadmap](#roadmap)
- [Stopping](#stopping)

---

## Quick start

### What you need

1. **Python 3.11+** on `PATH`.
2. **Ollama for Windows**: `winget install Ollama.Ollama`.
3. **GnuWin32 Make**: `winget install GnuWin32.Make`, with `C:\Program Files (x86)\GnuWin32\bin` on your User `PATH`.

### Setup

1. **Create the virtual environment and install dependencies:**
   ```powershell
   make setup
   ```

2. **Download models.** `make download` pulls whatever `LLM_MODEL` and `WHISPER_MODEL` are set to in `.env`. To pull every dashboard model:
   ```powershell
   make download-llm         # qwen2.5:3b, qwen3:4b, qwen3:8b, qwen3.5:9b (Ollama Q4 tags)
   make download-whisper     # small, medium, large-v3-turbo into ./models
   make download-whisper-ov  # OpenVINO weights for Intel NPU / GPU
   ```
   Switching Whisper model or device in the dashboard reuses weights already in `./models`.

3. **Start Ollama.** On this Intel iGPU, CPU is often faster than Vulkan. Use GPU only if `make ps` shows the model on GPU and it feels quicker.
   ```powershell
   make serve        # CPU, or whatever Ollama is already using
   make serve-gpu    # Intel iGPU: sets OLLAMA_VULKAN=1 and OLLAMA_IGPU_ENABLE=1, then restarts Ollama
   make serve-cpu    # clears those two variables and restarts on CPU
   make ps           # shows the loaded model and PROCESSOR (CPU or GPU)
   ```
   The dashboard **LLM CPU / GPU** button picks the device per request (`LLM_DEVICE`). `serve-gpu` is still required before the GPU path can use the iGPU.

4. **Health check:**
   ```powershell
   make check
   ```

5. **Launch the dashboard:**
   ```powershell
   make dashboard              # normal launch (no console window)
   make dashboard-debug        # same app, with a console for errors
   ```

---

## Using the dashboard

Only one dashboard instance runs. A second launch focuses the window that is already open. `DASHBOARD_START=bubble` (or `--bubble`) starts it collapsed to the taskbar bubble.

The settings row holds the LLM model, Think, LLM CPU/GPU, Whisper model and Whisper device (CPU, NPU, GPU).

| Card | What it does |
| :--- | :--- |
| **To-Do** | Add tasks by typing or voice. A date written in the task (for example `by Friday` or `11-12-2026`) becomes the deadline. Completed tasks can be hidden. The list filters by day or shows all dates. |
| **Rephraser** | Tones: `professional` (default), `concise`, `jira`, `friendly`. Each tone has its own instruction. Jira is impersonal and terse. |
| **Excel to Jira** | Pick an `.xlsx`, `.xls` or `.csv`. Empty rows are skipped. One bad row does not drop the tickets that already succeeded. Output goes to `./data/jira_exports/`. |
| **Voice note** | Records, writes a Markdown note under `./data/notes/`, and can push action items to To-Do. |
| **Live meeting** | Optional file name (blank keeps the usual `MoM_<title>_<stamp>.md` name). Files go in a dated folder such as `data/notes/15-12-2026/`, together with `live_transcript_<stamp>.txt`. **Add to To-Do** controls whether action items are added; the Markdown file is unchanged either way. **Pause** stops recording everything until you resume. **Mute** silences your microphone while the speakers are still captured. Press Stop and wait: transcription catches up before the MoM is written. Long transcripts are summarised in passes so they fit the context window. |
| **Lecture mode** | Tick **Lecture** on the Live meeting card to capture audio playing on the PC (a lecture video, a webinar) and get study notes in `data/notes/<DD-MM-YYYY>/Lecture_<title>_<stamp>.md`: overview, key takeaways, notes by topic, key concepts, examples/commands/formulas, review questions and further study, with the full transcript folded at the end. It uses its own prompts and no To-Do sync. A one-hour lecture takes several minutes to turn into notes. Capture is the same as meeting mode (speakers and microphone). Your own `[You]` mic lines are ignored when speaker audio was captured, so the same speech is not counted twice. |
| **General chat** | See [General chat](#general-chat). |
| **Code Chat** | See [Code Chat](#code-chat). |

### General chat

- Each answer is appended to `data/chats/<timestamp>.json` (title, model, time, and the full conversation, including any attached file or clipboard text).
- The model sees the system prompt plus the **last 12 messages**. The saved file keeps the whole conversation.
- **New Chat** starts a blank conversation. The previous one stays in History.
- **History** lists saved chats. Open one to read it and continue it. The bin icon deletes that file.
- **Attach File** and **Clipboard** add reference text to the **next** question only, then clear.

### Code Chat

A coding conversation beside General Chat. Its history is kept separately (`data/code_chats`), so the two never mix.

**Settings** (optional, in `.env`):
- `LLM_MODEL_CODE`: coding model, e.g. `qwen3.5:9b`
- `LLM_CODE_CONTEXT_WINDOW`: default `16384`
- `LLM_TIMEOUT`: seconds of silence before a request fails. Code Chat defaults to `600` when it is not set

**How it works:**
- **Project** button picks the folder the model may list, search and read. Each chat remembers its folder, so reopening it from History selects that folder again. `.env`, keys and `.git` are never shared.
- The model can answer up to 8 tool rounds per question. On the last round it has no tools and must answer with what it found.
- Edits are proposals. **Approve** writes the file and **Undo** restores it. **Auto** approves edits inside the project folder without asking. Paths outside the folder and secret files still need your approval.
- Rejected edits appear in the chat as a diff you can copy by hand.
- The status line shows the current step and the last action, plus an elapsed-time counter while the model works.
- **Stop** ends the run after the current step.
- Code blocks in answers have their own copy icon. Inline `` `code` `` is shown in monospace.
- Backups of changed files are kept in `data/code_backups`.

---

## Command line

### Chat

```powershell
make ask Q="What is a WASAPI loopback device?"
make ask Q="Summarise this" FILE=notes.md
make chat          # interactive; type "clear" to reset memory, "exit" to quit
```

### To-Do widget and CLI

```powershell
make widget
make todo TEXT="High priority update Grafana dashboard by Friday"
make todos
```

The widget is the small always-on-top window: type or dictate a task, browse by date, collapse the window, hide completed tasks. Adding or ticking a task updates `todos.json` and `todos.xlsx`.

### Rephrase

```powershell
make rephrase TEXT="checked ci logs found broken build target fixed it locally" TONE=jira
make rephrase TONE=professional
```

With no `TEXT`, it reads the clipboard and copies the result back. Tones: `professional`, `concise`, `jira`, `friendly`.

### Excel / CSV to Jira

```powershell
make jira FILE=sample_tasks.csv
```

### Voice notes

```powershell
make voice-note     # Markdown note in ./data/notes/, action items go to To-Do
make voice-todo     # dictated tasks go straight to the tracker
```

### Live meeting

```powershell
make devices
make meeting TITLE="Sprint Sync"
```

`make meeting` always syncs action items to To-Do. In the dashboard, the **Add to To-Do** checkbox decides that per meeting. Files land in `./data/notes/`. Rebuild lecture notes from a saved transcript with `make mom-from FILE=... LECTURE=1`.

### Unified CLI

```powershell
.\.venv\Scripts\python.exe main.py rephrase "draft update message" --tone concise
.\.venv\Scripts\python.exe main.py jira tasks.xlsx
.\.venv\Scripts\python.exe main.py todo "Review PR before EOD"
.\.venv\Scripts\python.exe main.py voice note
.\.venv\Scripts\python.exe main.py meeting --title "Design Review"
.\.venv\Scripts\python.exe main.py widget
```

### Code Chat tests

Run from the project folder. Each should print `PASS`:

```powershell
.\.venv\Scripts\python.exe -m tests.test_code_chat
```

---

## Models and runtimes

### Which model runs which job

Big models are slow on this CPU, so short jobs use a smaller one. Only language models are routed; the speech (Whisper) models are separate and unchanged.

| Job | Model |
| :--- | :--- |
| Rephraser, To-Do splitting, Excel to Jira, Voice note structuring, Lecture notes per part | **Fast model**: `LLM_MODEL_FAST`, default `qwen3:4b` |
| General chat, Live meeting minutes, Lecture overview and review questions | **Main model**: `LLM_MODEL` (the dashboard LLM dropdown) |
| Code Chat | **Code model**: `LLM_MODEL_CODE` (falls back to the main model) |

- The fast model is used only when the main model is 7B or larger. If you pick a small main model such as `qwen2.5:3b`, everything uses it.
- If the fast model is not installed, the main model is used and a hint is written to the log. Install it with `ollama pull qwen3:4b` (`make download-llm` pulls it too).
- The dashboard log line after each job shows the model that job really used.
- Ollama keeps both models in memory when they fit (about 6 GB + 3 GB). Switching between a chat and a rephrase can reload a model if memory is tight.
- Change a single job in `.env`, for example `LLM_MODEL_JIRA=qwen3:8b`, or turn routing off with `LLM_MODEL_FAST=main`.

### Ollama or OpenVINO

The runtime button next to the LLM dropdown switches between Ollama and OpenVINO GenAI (`LLM_BACKEND` in `.env`, so the CLI and meetings follow it too).

```powershell
make download-llm-ov                                          # Qwen3-8B
make download-llm-ov OV_REPO=OpenVINO/Qwen3.5-9B-int4-ov      # another model
```

- With OpenVINO, the dropdown lists the folders in `models/ov_llm`. Restart the dashboard or press the runtime button twice after a download.
- The OpenVINO server (`src/core/ov_server.py`, port 11435) starts by itself and logs to `ov_server.log`. It loads the model on the first request and exits after 5 idle minutes to free memory, so the next request loads it again.
- One OpenVINO model does every job; the fast-model routing above is Ollama only.
- Compiled models are cached in `models/ov_cache`, which takes extra disk space. It is safe to delete.

---

## Benchmark the LLM

Compare Ollama settings with numbers (tokens per second and model memory) instead of by feel:

```powershell
make bench-llm LABEL=baseline
make bench-llm BENCH_DEVICE=both LABEL=cpu-vs-gpu                  # CPU run, then GPU run
make bench-llm BENCH_DEVICE=cpu THREADS=default,4,8,12 RUNS=3      # thread counts only matter on CPU
make bench-llm FILE=README.md LABEL=with-readme                    # long prompt, like attaching a file in chat
```

- Variables: `LABEL` (a name for this run), `BENCH_DEVICE` (`cpu`, `gpu` or `both`; default is `LLM_DEVICE`), `THREADS` (comma list of `num_thread` values, `default` lets Ollama choose), `RUNS` (default 3), `FILE` (text file used as context), `BENCH_MODEL`, `BENCH_NO_RESTART=1`, `BENCH_KEEP_MODE=1`.
- **Device is handled for you.** The script unloads the model, loads it again for the requested device and checks its placement. If the model is on the wrong device it restarts Ollama in the right mode (Vulkan iGPU on for GPU, off for CPU), then restores the mode `make serve-gpu` / `make serve-cpu` last set. `BENCH_NO_RESTART=1` forbids restarts; `BENCH_KEEP_MODE=1` leaves Ollama in the benchmark's mode.
- Rows whose real placement does not match the requested device are marked `!` and not saved.
- Each setting gets a warm-up run that is not counted. The table shows the median prompt speed, generation speed and model memory.
- Results are appended to `data/benchmarks/llm_bench.csv`. `OLLAMA_FLASH_ATTENTION` and `OLLAMA_KV_CACHE_TYPE` are read when the Ollama server starts: set them in your shell before the benchmark and a restart by the script inherits them. Tag the run with a matching `LABEL`.

### Experimental runtime benchmarks

Both targets stop the dashboard/UI and Ollama first so RAM and iGPU memory are free, and use the same default prompt and `FILE=` handling as `bench-llm`.

**Speculative decoding (`llama-server`):** compares baseline vs target + draft model and saves to `data/benchmarks/spec_bench.csv`. Accepts Ollama tags from `make download-llm` (resolved from `%USERPROFILE%\.ollama\models`) or `.gguf` file paths. Requires `llama-server.exe` on `PATH` (or `LLAMA_SERVER=<path>`).

```powershell
make bench-spec MODEL=qwen3:8b DRAFT=qwen3:4b BENCH_DEVICE=gpu LABEL=spec-gpu
# Optional: BENCH_DEVICE=both | FILE=README.md | DRAFT_MAX=8 | RUNS=3
```

**OpenVINO GenAI (`openvino_genai`):** benchmarks an OpenVINO IR LLM directory on Intel `GPU`, `CPU`, or `NPU` and saves to `data/benchmarks/openvino_bench.csv`. Requires `pip install openvino-genai` and a local OpenVINO IR model directory (cannot read Ollama GGUF blobs).

```powershell
make download-llm-ov
make bench-ov BENCH_DEVICE=GPU,CPU LABEL=ov-qwen3-8b
```

or, with another model:

```powershell
make download-llm-ov OV_REPO=OpenVINO/Qwen3.5-9B-int4-ov
make bench-ov OV_REPO=OpenVINO/Qwen3.5-9B-int4-ov BENCH_DEVICE=GPU,CPU LABEL=ov-qwen35-9b
```

Long-prompt speed (like chat with README or MoM) and NPU on Qwen3-8B:

```powershell
make bench-ov BENCH_DEVICE=GPU FILE=README.md LABEL=ov-8b-readme
make bench-ov BENCH_DEVICE=NPU LABEL=ov-8b-npu
```

**Optional:** `BENCH_DEVICE=GPU,CPU` | `FILE=README.md` | `RUNS=3`

---

## Configuration (`.env`)

| Variable | Default | Description |
| :--- | :--- | :--- |
| `LLM_BACKEND` | `ollama` | `ollama` or `openvino`. The dashboard runtime button writes this |
| `OV_LLM_MODEL` | *(first found)* | Active OpenVINO model: a folder name in `models/ov_llm` |
| `OLLAMA_HOST` | `http://127.0.0.1:11434` | Ollama server |
| `LLM_MODEL` | `qwen3:4b` | Main model tag (chat, meeting minutes). Use a colon, for example `qwen3.5:9b` |
| `LLM_MODEL_FAST` | *(auto)* | Smaller model for short jobs. Empty = `qwen3:4b` when the main model is 7B or larger. `main` turns it off |
| `LLM_MODEL_<TASK>` | *(none)* | Per-task override: `LLM_MODEL_REPHRASE`, `_TODO`, `_JIRA`, `_VOICE_NOTE`, `_CHAT`, `_MEETING`, `_CODE`. `main` = use the main model |
| `LLM_CONTEXT_WINDOW` | `4096` | Context size (`num_ctx`) |
| `LLM_CODE_CONTEXT_WINDOW` | `16384` | Context size for Code Chat |
| `LLM_TIMEOUT` | `300` | Seconds Ollama may stay silent before a request gives up. Answers are streamed, so long answers are fine. Code Chat defaults to `600` |
| `LLM_THINK` | `false` | Qwen thinking mode. The dashboard Think switch writes this |
| `LLM_DEVICE` | `CPU` | `CPU` or `GPU`. The dashboard LLM button writes this |
| `WHISPER_MODEL` | `small` | `small`, `medium`, or `large-v3-turbo` |
| `WHISPER_DEVICE` | `CPU` | `CPU`, `NPU`, or `GPU` |
| `WHISPER_COMPUTE_TYPE` | `int8` | Quantization for the CPU Whisper path |
| `DASHBOARD_THEME` | `dark` | `dark` or `light` |
| `DASHBOARD_GLASS` | `blur` | `blur`, `acrylic`, `clear`, or `off` |
| `DASHBOARD_START` | *(empty)* | `bubble` starts the dashboard collapsed |
| `DATA_DIR` | `./data` | Root for notes, chats, code chats, backups and exports |
| `TODOS_FILE` | `./data/todos.json` | Task database |
| `TODOS_EXCEL_FILE` | `./data/todos.xlsx` | Excel copy |
| `NOTES_DIR` | `./data/notes` | Voice notes and MoM files |
| `JIRA_EXPORT_DIR` | `./data/jira_exports` | Jira CSV output |

`make serve-gpu` also sets the user environment variables `OLLAMA_VULKAN=1` and `OLLAMA_IGPU_ENABLE=1`. `make serve-cpu` removes them. Those two are not `.env` keys.

---

## Project layout

```text
local-assistant/
├── Makefile                    # Setup, model downloads, Ollama CPU/GPU, health checks, workflows
├── main.py                     # Unified CLI entry point
├── .env                        # Local configuration (models, devices, paths). Not committed.
├── requirements.txt
│
├── models/                     # Cached faster-whisper (and OpenVINO) weights. Reused, not re-downloaded.
├── data/
│   ├── notes/                  # Voice notes and Minutes of Meeting (MoM_*.md)
│   ├── chats/                  # Saved general chats (<timestamp>.json), one file per conversation
│   ├── code_chats/             # Saved Code Chat conversations
│   ├── code_backups/           # Backups of files changed by approved Code Chat edits
│   ├── jira_exports/           # Jira-ready CSV files
│   ├── todos.json              # Task database
│   └── todos.xlsx              # Excel copy, grouped by date
│
└── src/
    ├── core/
    │   ├── llm_client.py       # Ollama client (text, JSON, Think on/off, CPU/GPU)
    │   ├── deadlines.py        # Reads deadlines from the text you wrote
    │   └── audio_capture.py    # Microphone capture and Whisper speech-to-text
    ├── workflows/
    │   ├── general_query.py    # Multi-turn chat; saves and reopens conversations
    │   ├── code_chat.py        # Code Chat session: tool loop, folder memory, step limit
    │   ├── code_tools.py       # Read-only project tools, edit proposals, approve and undo
    │   ├── rephraser.py        # Sentence rephraser (professional, concise, jira, friendly)
    │   ├── excel_to_jira.py    # Excel/CSV rows to Jira tickets
    │   ├── todo_manager.py     # Tasks, file lock, JSON and Excel sync
    │   ├── voice_notes.py      # Voice-to-Markdown notes and voice-to-todo
    │   └── meeting_mom.py      # Live call capture and Minutes of Meeting
    └── ui/
        ├── qml_dashboard/      # Glass dashboard (make dashboard)
        │   ├── code_chat_backend.py  # Code Chat backend for the dashboard
        │   └── qml/CodeChatCard.qml  # Code Chat card
        ├── dashboard.py        # Older Tkinter dashboard
        └── todo_widget.py      # Floating to-do widget (make widget)
└── tests/
    └── test_code_chat.py       # Code Chat path guard, edit/undo, isolation and tool-loop tests
```

---

## Roadmap

- [x] **Stage 1: Foundation**: virtualenv, model downloads, Ollama, health checks.
- [x] **Stage 2: Text workflows**: rephrasing and Excel/CSV-to-Jira.
- [x] **Stage 3: To-Do manager**: tasks with deadlines taken from the written text, Excel sync, floating widget.
- [x] **Stage 4: Speech-to-text**: offline Whisper, voice notes, voice tasks.
- [x] **Stage 5: Live Meeting Minutes**: chunked call transcription and a structured MoM, with lecture mode. WASAPI / Teams dual-audio routing is still being tuned.
- [x] **Stage 6: Glass dashboard and chat**: PySide6 dashboard, model and device switches, general chat with saved history.
- [x] **Stage 7: Code Chat**: a separate coding card next to General Chat in the glass dashboard. General Chat is unchanged by it.
  - [x] **7.1 Model check**: `qwen3.5:9b` (and `ornith-1.5:9b`) passed: coding PASS, 12/12 tool calls, 100% GPU. 8K: 66.6/5.2 tok/s, 5.4 GB; 16K: 64.8/5.1 tok/s, 5.6 GB. **Chosen context: 16384.**
  - [x] **7.2 Code session**: own coding prompt, `LLM_MODEL_CODE` and context setting, history in `data/code_chats`.
  - [x] **7.3 Code Chat card**: new tab with streaming, history, file attach, code blocks with Copy. Discussion only.
  - [x] **7.4 Project folder, read-only**: pick a folder; the model can list, search and read files inside it, with a step limit and a Stop button.
  - [x] **7.5 Create and edit with approval**: every write shows a diff with Approve / Reject, and a backup is kept for Undo.
  - [x] **7.6 Tests and docs**: tests for path safety, edit/undo and the step limit; usage docs.
  - Not planned for now: running shell commands or tests from the chat, git actions, and file tools on the OpenVINO runtime (Ollama only at first).
- [ ] **Stage 8: Refactor `backend.py`** — split `src/ui/qml_dashboard/backend.py` by feature (todos, audio/meetings, general chat, settings).

---

## Stopping

```powershell
make stop-dashboard   # dashboard windows only
make stop             # Ollama and any Local Assistant UI
```

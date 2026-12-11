# Stage 1: Foundation & Local Model Serving

**Goal:** Get your folder structure, Python environment, local LLM server, and model download scripts running and verified.

**Files:** Makefile, .env, requirements.txt, scripts/01_download_models.*, scripts/02_serve_llm.*, src/core/llm_client.py 

**Milestone:** You can run a single command to start your local LLM and verify a test prompt responds locally in under a couple of seconds.

# Stage 2: Text Workflows (Rephraser & Excel-to-Jira)

**Goal:** Build the pure-text workflows first since they require no audio drivers or UI windows.

**Files:** src/workflows/rephraser.py, src/workflows/excel_to_jira.py

**Milestone:** You can rephrase clipboard/CLI text locally and convert an .xlsx/.csv task sheet into structured Jira headings and descriptions.

# Stage 3: To-Do Manager & Desktop Widget

**Goal:** Build the persistent task store and the always-on-top desktop widget that watches it.

**Files:** data/todos.json, src/workflows/todo_manager.py, src/ui/todo_widget.py, scripts/03_run_widget.*

**Milestone:** Adding a task via text prompt updates todos.json and immediately refreshes on your desktop widget.

# Stage 4: Local Speech-to-Text & Voice Notes

**Goal:** Add local Whisper transcription for microphone input so you can dictate notes and to-dos hands-free.

**Files:** src/core/audio_capture.py, src/workflows/voice_notes.py (plus hooking voice into todo_manager.py)

**Milestone:** Recording from your mic transcribes locally via Whisper and saves a clean Markdown note or adds a task to your desktop widget.

# Stage 5: Live Meeting Minutes (MoM) & Central CLI

**Goal:** Capture both system audio (team calls) and microphone input in chunks to generate live/post-call meeting minutes, tied together by a unified entry point.

**Files:** src/workflows/meeting_mom.py, main.py

**Milestone:** You can capture a live team call and output structured Summary, Decisions, and Action Items into data/notes/.

SHELL := cmd.exe
# Load variables from .env if it exists
ifneq (,$(wildcard .env))
    include .env
    export
endif


# Default fallbacks if .env is missing
OLLAMA_HOST ?= http://127.0.0.1:11434
LLM_MODEL ?= qwen2.5:3b
LLM_CONTEXT_WINDOW ?= 4096
WHISPER_MODEL ?= small
WHISPER_DEVICE ?= cpu
WHISPER_COMPUTE_TYPE ?= int8

# Windows venv paths (works in Git Bash, MSYS2, or standard Windows make)
VENV_DIR := .venv
ifeq ($(OS),Windows_NT)
    PYTHON := $(VENV_DIR)\Scripts\python.exe
    PIP := $(VENV_DIR)\Scripts\pip.exe
    SYS_PYTHON := python
else
    PYTHON := $(VENV_DIR)/bin/python
    PIP := $(VENV_DIR)/bin/pip
    SYS_PYTHON := python3
endif

.PHONY: help setup setup-llamacpp download download-llm download-llm-ov download-whisper download-whisper-ov download-all serve serve-gpu serve-cpu ps stop check dashboard dashboard-debug dashboard-new dashboard-new-debug stop-dashboard widget todo todos rephrase jira voice-note voice-todo devices meeting mom-from ask chat bench-llm bench-spec bench-ov clean


help:
	@echo Available targets:
	@echo   --- Setup and Models ---
	@echo   make setup            - Create Python virtual environment and install dependencies
	@echo   make setup-llamacpp   - Download llama.cpp Windows Vulkan binaries into tools/llama.cpp
	@echo   make download         - Pull active .env LLM and Whisper models
	@echo   make download-llm     - Pull all dashboard LLMs (qwen3:4b, qwen3:8b, qwen3.5:9b, qwen2.5:3b)
	@echo   make download-llm-ov  - Install openvino-genai and download OpenVINO IR LLM into models/ov_llm/ (OV_REPO=...)
	@echo   make download-whisper - Cache all Whisper models (small, medium, large-v3-turbo)
	@echo   make download-all     - Download all LLM and Whisper models in one go
	@echo   make serve            - Start or verify the local Ollama server
	@echo   make check            - Verify venv, dependencies, cached weights, and LLM connection
	@echo   .
	@echo   --- UI and Workflows ---
	@echo   make dashboard        - Launch the unified Command Center Dashboard
	@echo   make dashboard-new    - Launch the glass Command Center Dashboard (PySide6, DASHBOARD_GLASS=blur/acrylic/clear/off)
	@echo   make widget           - Launch the floating To-Do Desktop Widget
	@echo   make todo TEXT="..."  - Add tasks from natural language prompt
	@echo   make todos            - List all current tasks in terminal
	@echo   make rephrase         - Rephrase clipboard or TEXT="..." (optional TONE=jira/concise/friendly)
	@echo   make jira FILE=...    - Convert .xlsx or .csv task sheet into Jira tickets CSV
	@echo   make voice-note       - Dictate a structured Markdown voice note
	@echo   make voice-todo       - Dictate tasks directly into To-Do tracker
	@echo   make devices          - List Windows audio input and loopback devices
	@echo   make meeting          - Start live call capture and generate Minutes of Meeting (MoM)
	@echo   make mom-from         - Rebuild MoM from FILE=live_transcript.txt (TITLE="..." TODO=1, or LECTURE=1 for study notes)
	@echo   make bench-llm        - Benchmark the LLM speed/memory (BENCH_DEVICE=cpu/gpu/both LABEL=name THREADS=default,4,8 RUNS=3 FILE=...)
	@echo   make bench-spec       - Benchmark speculative decoding via llama-server (MODEL=target.gguf DRAFT=draft.gguf BENCH_DEVICE=gpu/cpu/both)
	@echo   make bench-ov         - Benchmark OpenVINO GenAI LLM (MODEL=models/ov-dir BENCH_DEVICE=GPU/CPU/NPU)
	@echo   make clean            - Remove virtual environment

# 1. Build virtual environment and install packages
setup:
	@echo "[1/2] Creating virtual environment in $(VENV_DIR)..."
	$(SYS_PYTHON) -m venv $(VENV_DIR)
	@echo "[2/2] Upgrading pip and installing requirements.txt..."
	$(PYTHON) -m pip install --upgrade pip
	$(PIP) install -r requirements.txt
	@echo "Setup complete."

# Download only the active .env models
download:
	@echo [1/2] Pulling active Ollama model ($(LLM_MODEL))...
	ollama pull $(LLM_MODEL)
	@echo [2/2] Caching active faster-whisper model ($(WHISPER_MODEL)) into ./models...
	$(PYTHON) -c "from faster_whisper import WhisperModel; WhisperModel('$(WHISPER_MODEL)', device='$(WHISPER_DEVICE)', compute_type='$(WHISPER_COMPUTE_TYPE)', download_root='./models'); print('[OK] Whisper $(WHISPER_MODEL) cached.')"

# Pull all Ollama LLMs supported by the dashboard switcher
download-llm:
	@echo Pulling all dashboard LLM models (qwen3:4b, qwen3:8b, qwen3.5:9b, qwen2.5:3b)...
	ollama pull qwen3:4b
	ollama pull qwen3:8b
	ollama pull qwen3.5:9b
	ollama pull qwen2.5:3b
	@echo [OK] All LLM models pulled.

# Cache all faster-whisper models supported by the dashboard switcher
download-whisper:
	@echo Caching CPU Whisper models (small, medium, large-v3-turbo) into ./models...
	$(PYTHON) -c "from faster_whisper import WhisperModel; [WhisperModel(m, device='cpu', compute_type='$(WHISPER_COMPUTE_TYPE)', download_root='./models') for m in ('small', 'medium', 'large-v3-turbo')]; print('[OK] Cached small, medium, and large-v3-turbo for CPU!')"

# Export OpenVINO INT8/FP16 Whisper models for Intel NPU / Graphics GPU
# download-whisper-ov:
# 	@echo Exporting OpenVINO Whisper models (small, medium, large-v3-turbo) into ./models...
# 	$(VENV_DIR)\Scripts\optimum-cli.exe export openvino --model openai/whisper-small --weight-format fp16 ./models/ov_whisper-small
# 	$(VENV_DIR)\Scripts\optimum-cli.exe export openvino --model openai/whisper-medium --weight-format int8 ./models/ov_whisper-medium
# 	$(VENV_DIR)\Scripts\optimum-cli.exe export openvino --model openai/whisper-large-v3-turbo --weight-format int8 ./models/ov_whisper-large-v3-turbo
# 	@echo [OK] OpenVINO Whisper models exported to ./models!

download-whisper-ov:
	@echo Downloading official OpenVINO Whisper models (small, medium, large-v3-turbo) for NPU/GPU...
	$(PYTHON) -c "from huggingface_hub import snapshot_download; repos = {'OpenVINO/whisper-small-fp16-ov': './models/ov_whisper-small', 'OpenVINO/whisper-medium-int8-ov': './models/ov_whisper-medium', 'OpenVINO/whisper-large-v3-turbo-int8-ov': './models/ov_whisper-large-v3-turbo'}; [snapshot_download(repo_id=r, local_dir=d) for r, d in repos.items()]; print('[OK] All OpenVINO Whisper models downloaded to ./models!')"

# Download every LLM and Whisper model in one command
download-all: download-llm download-whisper
	@echo === All LLM and Whisper Models Downloaded! ===


# # 2. Download LLM and Whisper model weights
# download:
# 	@echo "[1/2] Pulling Ollama model ($(LLM_MODEL))..."
# 	ollama pull $(LLM_MODEL)
# 	@echo "[2/2] Caching faster-whisper model ($(WHISPER_MODEL)) into ./models..."
# 	$(PYTHON) -c "import os; from faster_whisper import WhisperModel; WhisperModel('$(WHISPER_MODEL)', device='$(WHISPER_DEVICE)', compute_type='$(WHISPER_COMPUTE_TYPE)', download_root='./models'); print('Whisper weights cached successfully!')"
# 	@echo "All model weights downloaded."

# Start Ollama if not already running (honors OLLAMA_VULKAN if set)
serve:
	@echo Checking Ollama server at $(OLLAMA_HOST)...
	@$(PYTHON) -c "import urllib.request; urllib.request.urlopen('$(OLLAMA_HOST)/api/tags', timeout=2); print('[OK] Ollama server is already running.')" 2>nul || (echo Starting Ollama server... && set OLLAMA_NUM_CTX=$(LLM_CONTEXT_WINDOW) && start /b ollama serve)

# Enable Intel Graphics iGPU (Vulkan) and restart Ollama background server
serve-gpu:
	@echo Enabling OLLAMA_VULKAN=1 and OLLAMA_IGPU_ENABLE=1 for Intel Graphics iGPU and restarting Ollama...
	@powershell -NoProfile -Command "[Environment]::SetEnvironmentVariable('OLLAMA_VULKAN', '1', 'User'); [Environment]::SetEnvironmentVariable('OLLAMA_IGPU_ENABLE', '1', 'User'); Stop-Process -Name 'ollama*' -Force -ErrorAction SilentlyContinue; Start-Sleep -Seconds 2; $$env:OLLAMA_VULKAN='1'; $$env:OLLAMA_IGPU_ENABLE='1'; $$env:OLLAMA_NUM_CTX='$(LLM_CONTEXT_WINDOW)'; Start-Process 'ollama' -ArgumentList 'serve' -WindowStyle Hidden"
	@echo [OK] Ollama restarted with Intel iGPU Vulkan enabled. Run 'make check' then 'make ps' to verify.

# Revert Ollama back to CPU-only mode and restart background server
serve-cpu:
	@echo Disabling OLLAMA_VULKAN and OLLAMA_IGPU_ENABLE and restarting Ollama on CPU...
	@powershell -NoProfile -Command "[Environment]::SetEnvironmentVariable('OLLAMA_VULKAN', $$null, 'User'); [Environment]::SetEnvironmentVariable('OLLAMA_IGPU_ENABLE', $$null, 'User'); Stop-Process -Name 'ollama*' -Force -ErrorAction SilentlyContinue; Start-Sleep -Seconds 2; $$env:OLLAMA_VULKAN=''; $$env:OLLAMA_IGPU_ENABLE=''; $$env:OLLAMA_NUM_CTX='$(LLM_CONTEXT_WINDOW)'; Start-Process 'ollama' -ArgumentList 'serve' -WindowStyle Hidden"
	@echo [OK] Ollama restarted in CPU mode.

# Show active loaded model and CPU/GPU processor split
ps:
	@ollama ps

# Stop Ollama server and any running Local Assistant UI windows
stop:
	@echo Stopping Ollama server and Local Assistant UI processes...
	@powershell -NoProfile -Command "Stop-Process -Name 'ollama*' -Force -ErrorAction SilentlyContinue; Get-CimInstance Win32_Process | Where-Object { $$_.CommandLine -match 'src\.ui\.(todo_widget|dashboard|qml_dashboard)|src\.core\.ov_server' } | ForEach-Object { Stop-Process -Id $$_.ProcessId -Force -ErrorAction SilentlyContinue }"
	@echo [OK] All background servers and widgets stopped.

# 4. Health check: verify environment, dependencies, weights, and LLM connection
check:
	@echo === Running Environment and Model Health Check ===
	@echo [1/4] Checking Python virtual environment...
	@$(PYTHON) --version || (echo [FAIL] Virtual environment missing. Run 'make setup' first. && exit /b 1)
	@echo [2/4] Checking required Python packages...
	@$(PYTHON) -c "import requests, dotenv, pydantic, pandas, openpyxl, faster_whisper, sounddevice; print('[OK] Core Python dependencies installed.')"
	@echo [3/4] Checking cached Whisper weights in ./models...
	@$(PYTHON) -c "import os; files = os.listdir('./models'); assert len(files) > 0, 'Empty models dir'; print('[OK] Whisper model files found in ./models.')"
	@echo [4/4] Checking local Ollama server and running test prompt...
	@$(PYTHON) -m src.core.llm_client
	@echo === All Checks Passed! ===

# Rephrase text with specified tone (default: professional)
rephrase:
	@$(PYTHON) -m src.workflows.rephraser --tone $(or $(TONE),professional) --copy $(TEXT)

# Generate Jira tickets from Excel file
jira:
	@$(PYTHON) -m src.workflows.excel_to_jira "$(FILE)"

# Add a new to-do item
todo:
	@$(PYTHON) -m src.workflows.todo_manager add "$(TEXT)"

# List all to-do items
todos:
	@$(PYTHON) -m src.workflows.todo_manager list

# Launch the desktop to-do widget
widget:
	@echo Launching Desktop To-Do Widget...
	@start "" $(VENV_DIR)\Scripts\pythonw.exe -m src.ui.todo_widget

# --- Stage 4: Voice Notes and Voice To-Do ---
voice-note:
	@$(PYTHON) -m src.workflows.voice_notes note --sync-todos

voice-todo:
	@$(PYTHON) -m src.workflows.voice_notes todo


# --- Stage 5: Live Meeting Minutes (MoM) and Unified CLI ---
devices:
	@$(PYTHON) -m src.workflows.meeting_mom --list-devices

meeting:
	@$(PYTHON) -m src.workflows.meeting_mom --sync-todos $(if $(DEVICE),--device $(DEVICE),) $(if $(MIC),--mic $(MIC),) $(if $(TITLE),--title "$(TITLE)",)

# Rebuild minutes from a saved live_transcript_*.txt (no re-recording).
#   make mom-from FILE=data/notes/15-12-2026/live_transcript_....txt TITLE="Sprint Sync" TODO=1
mom-from:
	@$(PYTHON) -m src.workflows.meeting_mom --from-transcript "$(FILE)" $(if $(TITLE),--title "$(TITLE)",) $(if $(filter 1 true yes on,$(TODO)),--sync-todos,) $(if $(filter 1 true yes on,$(or $(LECTURE),$(Lecture))),--lecture,)

# --- Stage 6: General Query CLI ---

ask:
	@$(PYTHON) -m src.workflows.general_query $(if $(FILE),--file "$(FILE)",) $(Q)

chat:
	@$(PYTHON) -m src.workflows.general_query

# --- Benchmark the LLM: compare Ollama settings with numbers (results append to data/benchmarks/llm_bench.csv) ---
# BENCH_DEVICE=cpu|gpu|both puts the model on that device itself (restarts Ollama if needed, then restores your mode).
# Examples: make bench-llm LABEL=baseline
#           make bench-llm BENCH_DEVICE=both LABEL=cpu-vs-gpu
#           make bench-llm BENCH_DEVICE=cpu THREADS=default,4,8,12 RUNS=3
#           make bench-llm FILE=README.md LABEL=with-readme
bench-llm:
	@$(PYTHON) -m src.core.bench_llm $(if $(LABEL),--label "$(LABEL)",) $(if $(THREADS),--threads $(THREADS),) $(if $(RUNS),--runs $(RUNS),) $(if $(FILE),--file "$(FILE)",) $(if $(BENCH_MODEL),--model $(BENCH_MODEL),) $(if $(BENCH_DEVICE),--device $(BENCH_DEVICE),) $(if $(BENCH_NO_RESTART),--no-restart,) $(if $(BENCH_KEEP_MODE),--keep-mode,)

# --- Download llama.cpp Windows Vulkan binaries into tools/llama.cpp (skipped if already present) ---
setup-llamacpp:
	@powershell -NoProfile -Command "if (Test-Path 'tools\llama.cpp\llama-server.exe') { Write-Host '[OK] llama-server.exe already present in tools\llama.cpp'; exit 0 }; New-Item -ItemType Directory -Force -Path 'tools\llama.cpp' | Out-Null; Write-Host '[1/2] Fetching latest llama.cpp Windows Vulkan release...'; $$rels = Invoke-RestMethod 'https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=5'; $$asset = ($$rels | ForEach-Object { $$_.assets }) | Where-Object { $$_.name -like '*bin-win-vulkan-x64.zip' } | Select-Object -First 1; if (-not $$asset) { Write-Error 'No Windows Vulkan x64 zip found in recent releases.'; exit 1 }; $$zip = 'tools\llama.cpp.zip'; Write-Host ('[2/2] Downloading ' + $$asset.name + '...'); Invoke-WebRequest -Uri $$asset.browser_download_url -OutFile $$zip; Expand-Archive -Path $$zip -DestinationPath 'tools\llama.cpp' -Force; Remove-Item $$zip -Force; Write-Host '[OK] Installed to tools\llama.cpp\llama-server.exe'"

# --- Benchmark speculative decoding (llama-server): installs llama.cpp if needed, closes dashboard & Ollama first ---
# Accepts Ollama tags (from `make download-llm`) or .gguf file paths.
# Example: make bench-spec MODEL=qwen3:8b DRAFT=qwen3:4b BENCH_DEVICE=gpu LABEL=spec-gpu
bench-spec: setup-llamacpp stop
	@$(PYTHON) -m src.core.bench_spec $(if $(MODEL),--model "$(MODEL)",) $(if $(DRAFT),--draft "$(DRAFT)",) $(if $(LLAMA_SERVER),--server "$(LLAMA_SERVER)",) $(if $(BENCH_DEVICE),--device $(BENCH_DEVICE),) $(if $(GPU_LAYERS),--gpu-layers $(GPU_LAYERS),) $(if $(DRAFT_MAX),--draft-max $(DRAFT_MAX),) $(if $(RUNS),--runs $(RUNS),) $(if $(FILE),--file "$(FILE)",) $(if $(LABEL),--label "$(LABEL)",)

# --- Download OpenVINO GenAI LLM (IR format) into models/ov_llm/ ---
# Override repo if needed: make download-llm-ov OV_REPO=OpenVINO/Qwen3-4B-int4-ov
OV_REPO ?= OpenVINO/Qwen3-8B-int4-cw-ov
OV_DIR  := models/ov_llm/$(notdir $(OV_REPO))

download-llm-ov:
	@echo [1/2] Ensuring openvino-genai and huggingface_hub are installed...
	@$(PYTHON) -c "import openvino_genai, huggingface_hub" 2>nul || $(PIP) install -q openvino-genai huggingface_hub
	@echo [2/2] Downloading $(OV_REPO) into $(OV_DIR)...
	@$(PYTHON) -c "from huggingface_hub import snapshot_download; snapshot_download('$(OV_REPO)', local_dir='$(OV_DIR)')"
	@echo [OK] OpenVINO LLM ready at $(OV_DIR)

# --- Benchmark OpenVINO GenAI LLM (GPU/CPU/NPU): closes dashboard & Ollama first ---
# Example: make bench-ov BENCH_DEVICE=GPU,CPU LABEL=ov-8b
bench-ov: stop
	@$(PYTHON) -m src.core.bench_openvino --model "$(or $(MODEL),$(OV_DIR))" $(if $(BENCH_DEVICE),--device $(BENCH_DEVICE),) $(if $(RUNS),--runs $(RUNS),) $(if $(FILE),--file "$(FILE)",) $(if $(LABEL),--label "$(LABEL)",)



# --- Unified Command Center Dashboard ---

dashboard: stop-dashboard
	@echo Launching Local Assistant Dashboard...
	@cd /d "$(CURDIR)" && start "" "$(CURDIR)\$(VENV_DIR)\Scripts\pythonw.exe" -m src.ui.dashboard > dash_error.log 2>&1

dashboard-debug: stop-dashboard
	@echo Launching Local Assistant Dashboard (debug)...
	$(VENV_DIR)\Scripts\python.exe -u -m src.ui.dashboard

dashboard-new: stop-dashboard
	@echo Launching Local Assistant Dashboard (PySide6)...
	@cd /d "$(CURDIR)" && start "" "$(CURDIR)\$(VENV_DIR)\Scripts\pythonw.exe" -m src.ui.qml_dashboard.main > dash_error.log 2>&1

dashboard-new-debug: stop-dashboard
	@echo Launching Local Assistant Dashboard (debug)...
	$(VENV_DIR)\Scripts\python.exe -u -m src.ui.qml_dashboard.main

stop-dashboard:
	@echo Stopping Local Assistant Dashboard...
	@powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe'\" | Where-Object { $$_.CommandLine -match 'src\.ui\.(dashboard|qml_dashboard)' } | ForEach-Object { Stop-Process -Id $$_.ProcessId -Force }"
	@echo Done.



# Clean up environment
clean:
	@echo "Removing $(VENV_DIR)..."
	$(SYS_PYTHON) -c "import shutil, os; shutil.rmtree('$(VENV_DIR)', ignore_errors=True)"
	@echo "Cleaned."

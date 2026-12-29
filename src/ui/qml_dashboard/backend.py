"""Bridge between the QML dashboard and the Local Assistant workflows.

Every workflow runs on a worker thread; results come back to the Qt main thread
through `_post`, so QML only ever sees property changes made on the GUI thread.
"""
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, List, Optional

import numpy as np
import psutil
import requests
from dotenv import load_dotenv
from PySide6.QtCore import Property, QObject, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFileDialog

from src.core.llm_client import LocalLLMClient, ov_models
from src.ui.qml_dashboard.accelerators import AcceleratorMonitor
from src.ui.qml_dashboard.code_chat_backend import CodeChatBackend
from src.workflows.excel_to_jira import process_sheet
from src.workflows.rephraser import TONE_PROMPTS
from src.ui.qml_dashboard.rephrase import rephrase_text
from src.core.deadlines import display_due, extract_deadline, parse_date_text, store_due  # noqa: F401
from src.workflows.todo_manager import (
    TODO_LOCK, add_tasks_from_prompt, get_todos_path, load_todos, save_todos, toggle_task
)

try:
    import sounddevice as sd
    from src.core.audio_capture import SAMPLE_RATE, LocalVoiceTranscriber
    _AUDIO_ERROR = ""
except Exception as exc:
    sd = None
    LocalVoiceTranscriber = None
    SAMPLE_RATE = 16000
    _AUDIO_ERROR = str(exc)

try:
    import pynvml
    _HAS_NVML = True
except ImportError:
    _HAS_NVML = False

ENV_PATH = Path(__file__).resolve().parents[3] / ".env"
load_dotenv(ENV_PATH if ENV_PATH.exists() else None)

# Serialises read-modify-write cycles on the to-do file between threads and between processes
# (the meeting recorder runs as a separate process and also writes to-dos).
_TODO_LOCK = TODO_LOCK
_ENV_LOCK = threading.Lock()


def _safe_filename(name: str) -> str:
    """A user-typed file name reduced to something Windows accepts (no extension, no path)."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip().rstrip(". ")
    if cleaned.lower().endswith(".md"):
        cleaned = cleaned[:-3].rstrip()
    return cleaned[:120]


MEETING_EXIT_WAIT_S = 90  # how long closing the dashboard waits for a running meeting to save its minutes

LLM_MODELS = ["qwen2.5:3b", "qwen3:4b", "qwen3:8b", "qwen3.5:9b", "ornith-1.5:9b", "ifm/k2-horizon:7b"]
LLM_DEVICES = ["CPU", "GPU"]
WHISPER_MODELS = ["small", "medium", "large-v3-turbo"]
WHISPER_DEVICES = ["CPU", "NPU", "GPU"]
_NO_DUE = {"", "not specified", "none", "n/a", "null", "unknown", "-"}
_MAX_CONTEXT_CHARS = 12000


def parse_task_date(created_at: str) -> str:
    raw = (created_at or "").strip().split(" ")[0]
    for fmt in ("%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).strftime("%d-%m-%Y")
        except ValueError:
            continue
    return datetime.now().strftime("%d-%m-%Y")


def fmt_secs(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, rest = divmod(int(round(seconds)), 60)
    return f"{minutes}m {rest:02d}s"


def _with_current(options: List[str], current: str) -> List[str]:
    return options if current in options else options + [current]


def model_label(tag: str) -> str:
    """Display name for a model: 'qwen3.5:9b' -> 'QWEN 3.5 9B', 'Qwen3-8B-int4-cw-ov' -> 'QWEN 3 8B'. Only for showing."""
    raw = re.sub(r"-(?:int\d+|fp\d+|nf\d+|cw|awq|gptq|ov)\b", "", (tag or "").strip(), flags=re.IGNORECASE)
    if not raw:
        return ""
    base, _, size = raw.partition(":")
    match = re.match(r"([A-Za-z]+)([\d.]*)(.*)", base)
    if match:
        rest = match.group(3).replace("-", " ").strip().upper()
        parts = [p for p in (match.group(1).upper(), match.group(2), rest) if p]
    else:
        parts = [base.upper()]
    if size and size.lower() != "latest":
        parts.append(size.upper())
    return " ".join(parts)


def _ro(type_, attr: str, notify: Signal) -> Property:
    return Property(type_, lambda self: getattr(self, attr), notify=notify)


class _MicRecorder:
    """Collects 16 kHz mono float32 microphone audio until stopped."""

    def __init__(self) -> None:
        self._chunks: List[np.ndarray] = []
        self._stream = None

    def start(self) -> None:
        self._chunks = []

        def _callback(indata, frames, time_info, status) -> None:
            self._chunks.append(indata.copy())

        stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", callback=_callback)
        stream.start()
        self._stream = stream

    def stop(self) -> np.ndarray:
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.stop()
            stream.close()
        chunks, self._chunks = self._chunks, []
        if not chunks:
            return np.array([], dtype=np.float32)
        return np.concatenate(chunks, axis=0).flatten()


class Backend(QObject):
    logAdded = Signal(str, str)
    notice = Signal(str, str)
    rephraseDone = Signal(str)
    chatMessage = Signal(str, str, str)
    chatCleared = Signal()
    chatAppend = Signal(str)        # streamed text added to the last assistant bubble
    chatReplaceLast = Signal(str)   # final cleaned answer replaces the streamed text

    statusChanged = Signal()
    settingsChanged = Signal()
    resourcesChanged = Signal()
    todosChanged = Signal()
    taskStateChanged = Signal()
    toolsChanged = Signal()
    chatChanged = Signal()
    appearanceChanged = Signal()

    _dispatch = Signal(object)

    def __init__(self, glass_enabled: bool = True, start_collapsed: bool = False) -> None:
        super().__init__()
        self._dispatch.connect(self._run_dispatch, Qt.ConnectionType.QueuedConnection)

        self._glass_enabled = glass_enabled
        self._start_collapsed = start_collapsed
        self._blur_active = False

        self._status_text = "Checking…"
        self._status_level = "checking"

        client = LocalLLMClient()
        self._llm_runtime = client.runtime
        self._llm_model = client.model
        self._llm_models = self._models_of(client)
        self._dark = os.getenv("DASHBOARD_THEME", "dark").strip().lower() != "light"
        self._think = os.getenv("LLM_THINK", "false").strip().lower() in ("1", "true", "yes", "on")
        self._llm_device_pref = os.getenv("LLM_DEVICE", "CPU").strip().upper()
        self._llm_devices = _with_current(LLM_DEVICES, self._llm_device_pref)
        self._whisper_model = os.getenv("WHISPER_MODEL", "small")
        self._whisper_models = _with_current(WHISPER_MODELS, self._whisper_model)
        self._whisper_device = os.getenv("WHISPER_DEVICE", "CPU").strip().upper()
        self._whisper_devices = _with_current(WHISPER_DEVICES, self._whisper_device)
        self._tones = list(TONE_PROMPTS.keys())

        self._cpu = 0.0
        self._ram = 0.0
        self._gpu = 0.0
        self._gpu_available = False
        self._npu = 0.0
        self._npu_available = False
        self._accel = None
        self._accel_busy = False
        self._nvml_handle = None

        self._selected_date = datetime.now()
        self._filter_by_date = True
        self._hide_completed = False
        self._todos: list = []
        self._pending = 0
        self._last_mtime: Optional[float] = -1.0
        self._task_busy = False
        self._task_voice = "idle"
        self._task_mic = _MicRecorder()

        self._rephrase_busy = False
        self._jira_busy = False
        self._voice_note = "idle"
        self._note_mic = _MicRecorder()
        self._meeting = "idle"
        self._meeting_proc: Optional[subprocess.Popen] = None
        self._meeting_file_name = ""
        self._meeting_lecture = False
        self._meeting_paused = False
        self._meeting_muted = False
        self._meeting_wall_start = 0.0

        self._chat_busy = False
        self._chat_session = None
        self._chat_context_text = ""
        self._chat_context_name = ""
        self._chat_history: list = []
        self._chat_id = ""
        self.codeChat = CodeChatBackend(self)  # Code Chat: separate session, history and signals
        self._chat_streaming = False  # True once the first streamed piece of the current answer is on screen

        self._transcriber = None
        self._transcriber_lock = threading.Lock()

        self._init_gpu()
        self._poll_todos_file()

        self._every(1500, self._sample_resources)
        self._every(1000, self._poll_todos_file)
        self._every(500, self._poll_meeting)
        self._every(30000, self._probe_ollama)
        QTimer.singleShot(0, self._sample_resources)
        QTimer.singleShot(0, self.checkOllama)
        if _AUDIO_ERROR:
            self._log(f"[Voice] Audio features unavailable: {_AUDIO_ERROR}", "warn")

    # --- QML properties ---
    statusText = _ro(str, "_status_text", statusChanged)
    statusLevel = _ro(str, "_status_level", statusChanged)

    llmModel = _ro(str, "_llm_model", settingsChanged)
    llmModels = _ro("QVariantList", "_llm_models", settingsChanged)
    # Display names for the same list, in the same order (the combo shows these, the app uses llmModels).
    llmLabels = Property("QVariantList", lambda self: [model_label(m) for m in self._llm_models], notify=settingsChanged)
    llmRuntime = _ro(str, "_llm_runtime", settingsChanged)
    thinkEnabled = _ro(bool, "_think", settingsChanged)
    llmDevicePref = _ro(str, "_llm_device_pref", settingsChanged)
    llmDevices = _ro("QVariantList", "_llm_devices", settingsChanged)
    whisperModel = _ro(str, "_whisper_model", settingsChanged)
    whisperModels = _ro("QVariantList", "_whisper_models", settingsChanged)
    whisperDevice = _ro(str, "_whisper_device", settingsChanged)
    whisperDevices = _ro("QVariantList", "_whisper_devices", settingsChanged)

    cpu = _ro(float, "_cpu", resourcesChanged)
    ram = _ro(float, "_ram", resourcesChanged)
    gpu = _ro(float, "_gpu", resourcesChanged)
    gpuAvailable = _ro(bool, "_gpu_available", resourcesChanged)
    npu = _ro(float, "_npu", resourcesChanged)
    npuAvailable = _ro(bool, "_npu_available", resourcesChanged)

    todos = _ro("QVariantList", "_todos", todosChanged)
    pendingCount = _ro(int, "_pending", todosChanged)
    filterByDate = _ro(bool, "_filter_by_date", todosChanged)
    hideCompleted = _ro(bool, "_hide_completed", todosChanged)
    taskBusy = _ro(bool, "_task_busy", taskStateChanged)
    taskVoiceState = _ro(str, "_task_voice", taskStateChanged)

    # Constant: if it re-notified with the busy flags, the tone combo would reset to its first entry after every run.
    tones = Property("QVariantList", lambda self: self._tones, constant=True)
    rephraseBusy = _ro(bool, "_rephrase_busy", toolsChanged)
    jiraBusy = _ro(bool, "_jira_busy", toolsChanged)
    voiceNoteState = _ro(str, "_voice_note", toolsChanged)
    meetingState = _ro(str, "_meeting", toolsChanged)
    meetingPaused = _ro(bool, "_meeting_paused", toolsChanged)
    meetingMuted = _ro(bool, "_meeting_muted", toolsChanged)

    chatBusy = _ro(bool, "_chat_busy", chatChanged)
    chatContext = _ro(str, "_chat_context_name", chatChanged)
    chatHistory = _ro("QVariantList", "_chat_history", chatChanged)
    chatId = _ro(str, "_chat_id", chatChanged)

    glassEnabled = _ro(bool, "_glass_enabled", appearanceChanged)
    startCollapsed = _ro(bool, "_start_collapsed", appearanceChanged)
    blurActive = _ro(bool, "_blur_active", appearanceChanged)
    darkMode = _ro(bool, "_dark", appearanceChanged)

    def _date_label(self) -> str:
        if not self._filter_by_date:
            return "ALL DATES"
        label = self._selected_date.strftime("%d-%m-%Y")
        if self._selected_date.date() == datetime.now().date():
            label += " (Today)"
        return label

    dateLabel = Property(str, _date_label, notify=todosChanged)

    # --- Plumbing ---
    @Slot(object)
    def _run_dispatch(self, fn: Callable[[], None]) -> None:
        fn()

    def _post(self, fn: Callable[[], None]) -> None:
        self._dispatch.emit(fn)

    def _spawn(self, fn: Callable[[], None]) -> None:
        threading.Thread(target=fn, daemon=True).start()

    def _every(self, ms: int, fn: Callable[[], None]) -> None:
        timer = QTimer(self)
        timer.timeout.connect(fn)
        timer.start(ms)

    def _update(self, signal: Signal, **values) -> None:
        changed = False
        for name, value in values.items():
            attr = f"_{name}"
            if getattr(self, attr) != value:
                setattr(self, attr, value)
                changed = True
        if changed:
            signal.emit()

    def _log(self, message: str, level: str = "info") -> None:
        self._post(lambda: self.logAdded.emit(message, level))

    def _notice(self, title: str, message: str) -> None:
        self._post(lambda: self.notice.emit(title, message))

    def setBlurActive(self, active: bool) -> None:
        self._update(self.appearanceChanged, blur_active=bool(active))

    @Slot(bool)
    def setDarkMode(self, dark: bool) -> None:
        if bool(dark) == self._dark:
            return
        self._set_env_var("DASHBOARD_THEME", "dark" if dark else "light")
        self._update(self.appearanceChanged, dark=bool(dark))
        self._log(f"[Theme] {'Night' if dark else 'Light'} mode.", "dim")

    @Slot(str, str)
    def log(self, message: str, level: str = "info") -> None:
        self._log(message, level)

    # --- Timing reports ---
    def _llm_device(self, model: str = "") -> str:
        """Where the LLM runtime is running the given model (default: the main one) right now: GPU, CPU, or a split."""
        model = model or self._llm_model
        try:
            base = LocalLLMClient().base_url
            for m in requests.get(f"{base}/api/ps", timeout=2).json().get("models", []):
                if m.get("name") == model or m.get("model") == model:
                    size, vram = m.get("size") or 0, m.get("size_vram") or 0
                    if vram <= 0:
                        return "CPU"
                    if vram >= size:
                        return "GPU"
                    return f"GPU {round(100 * vram / size)}% / CPU"
        except Exception:
            pass
        return "CPU/GPU"

    def _report_llm(self, tag: str, started: float, what: str = "Completed", task: str = "") -> None:
        """Log how long an LLM job took, on which device, and which model the task actually used."""
        elapsed = time.perf_counter() - started
        try:
            model = LocalLLMClient(task=task).model if task else self._llm_model
        except Exception:
            model = self._llm_model
        self._log(f"[{tag}] {what} in {fmt_secs(elapsed)} on {self._llm_device(model)} (LLM {model_label(model)} via {self._llm_runtime})", "dim")

    def _transcribe(self, tag: str, audio: np.ndarray) -> str:
        """Transcribe on the current Whisper device and report how long it took and where it ran."""
        transcriber = self._get_transcriber()
        first_load = getattr(transcriber, "_loaded_key", None) is None
        started = time.perf_counter()
        text = transcriber.transcribe_audio(audio)
        elapsed = time.perf_counter() - started

        key = getattr(transcriber, "_loaded_key", None)
        actual = str(key[2]).upper() if key else self._whisper_device.upper()
        model = getattr(transcriber, "model_size", self._whisper_model)
        notes = []
        if actual != self._whisper_device.upper():
            notes.append(f"{self._whisper_device.upper()} unavailable, fell back")
        if first_load:
            notes.append("incl. model load")
        suffix = f" [{'; '.join(notes)}]" if notes else ""
        self._log(
            f"[{tag}] Transcribed {audio.size / SAMPLE_RATE:.0f}s of audio in {fmt_secs(elapsed)} "
            f"on {actual} (Whisper {model}){suffix}", "dim",
        )
        return text

    # --- Ollama status ---
    @Slot()
    def checkOllama(self) -> None:
        self._update(self.statusChanged, status_text="Checking…", status_level="checking")
        self._probe_ollama()

    def _probe_ollama(self) -> None:
        def work() -> None:
            try:
                client = LocalLLMClient()
                alive, model = client.is_alive(), client.model
            except Exception:
                alive, model = False, "unknown"
            text = f"{self._llm_runtime} ({model_label(model)})" if alive else f"{self._llm_runtime} Offline"
            level = "online" if alive else "offline"
            self._post(lambda: self._update(self.statusChanged, status_text=text, status_level=level))

        self._spawn(work)

    # --- Model settings ---
    def _set_env_var(self, key: str, value: str) -> None:
        os.environ[key] = value
        try:
            with _ENV_LOCK:
                lines = ENV_PATH.read_text(encoding="utf-8").splitlines() if ENV_PATH.exists() else []
                for i, line in enumerate(lines):
                    if line.strip().startswith(f"{key}="):
                        lines[i] = f"{key}={value}"
                        break
                else:
                    lines.append(f"{key}={value}")
                # Write a temp file then swap it in, so a crash or a second process never sees a half-written .env.
                tmp = ENV_PATH.with_name(ENV_PATH.name + ".tmp")
                tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
                os.replace(tmp, ENV_PATH)
        except OSError as exc:
            self._log(f"[Settings] Could not save {ENV_PATH.name}: {exc}", "warn")
        # The cached speech model was built from the old settings.
        if key.startswith("WHISPER_"):
            with self._transcriber_lock:
                self._transcriber = None

    @Slot(str, result=str)
    def modelLabel(self, tag: str) -> str:
        """Display name for a model tag, used by the QML views."""
        return model_label(tag)

    @Slot(str)
    def setLlmModel(self, model: str) -> None:
        if not model or model == self._llm_model:
            return
        self._set_env_var("OV_LLM_MODEL" if self._llm_runtime == "OpenVINO" else "LLM_MODEL", model)
        self._update(self.settingsChanged, llm_model=model)
        self._log(f"[Model] Switched active LLM to '{model}'.", "ok")
        self.checkOllama()

    @staticmethod
    def _models_of(client: LocalLLMClient) -> List[str]:
        return ov_models() if client.backend == "openvino" else _with_current(LLM_MODELS, client.model)

    @Slot()
    def toggleLlmBackend(self) -> None:
        old = LocalLLMClient()
        target = "ollama" if old.backend == "openvino" else "openvino"
        if target == "openvino" and not ov_models():
            self._notice("OpenVINO", "No OpenVINO model found in models/ov_llm. Run 'make download-llm-ov' first.")
            return
        self._set_env_var("LLM_BACKEND", target)
        client = LocalLLMClient()
        self._update(self.settingsChanged, llm_runtime=client.runtime, llm_model=client.model,
                     llm_models=self._models_of(client))
        self._log(f"[LLM] Runtime set to {client.runtime} ({model_label(client.model)}).", "ok")
        self._spawn(old.unload)  # both runtimes' models do not fit in memory together
        self.checkOllama()

    @Slot()
    def toggleThink(self) -> None:
        enabled = not self._think
        self._set_env_var("LLM_THINK", "true" if enabled else "false")
        self._update(self.settingsChanged, think=enabled)
        self._log(f"[Think] Mode {'enabled' if enabled else 'disabled'}.", "ok")

    @Slot()
    def toggleLlmDevice(self) -> None:
        self.setLlmDevice("CPU" if self._llm_device_pref == "GPU" else "GPU")

    @Slot(str)
    def setLlmDevice(self, device: str) -> None:
        target = (device or "").strip().upper()
        if not target or target == self._llm_device_pref:
            return
        self._set_env_var("LLM_DEVICE", target)
        self._update(self.settingsChanged, llm_device_pref=target)
        note = "" if target == "CPU" or self._llm_runtime == "OpenVINO" else " Ollama uses a GPU only if its build has a GPU backend for this iGPU."
        self._log(f"[LLM] Device set to {target}.{note}", "ok")

    @Slot(str)
    def setWhisperModel(self, model: str) -> None:
        if not model or model == self._whisper_model:
            return
        self._set_env_var("WHISPER_MODEL", model)
        self._update(self.settingsChanged, whisper_model=model)
        self._log(f"[Whisper] Switched active speech model to '{model}'.", "ok")

    @Slot(str)
    def setWhisperDevice(self, device: str) -> None:
        if not device or device == self._whisper_device:
            return
        self._set_env_var("WHISPER_DEVICE", device.lower())
        self._update(self.settingsChanged, whisper_device=device)
        self._log(f"[Whisper] Switched speech hardware target to '{device}'.", "ok")

    # --- Resource meters ---
    def _init_gpu(self) -> None:
        if not _HAS_NVML:
            return
        try:
            pynvml.nvmlInit()
            self._nvml_handle = pynvml.nvmlDeviceGetHandleByIndex(0)
        except Exception:
            self._nvml_handle = None

    def _sample_resources(self) -> None:
        cpu, ram = self._cpu, self._ram
        try:
            cpu = float(psutil.cpu_percent())
        except Exception:
            pass
        try:
            ram = float(psutil.virtual_memory().percent)
        except Exception:
            pass
        gpu, gpu_ok = self._gpu, self._gpu_available
        if self._nvml_handle is not None:
            try:
                gpu = float(pynvml.nvmlDeviceGetUtilizationRates(self._nvml_handle).gpu)
                gpu_ok = True
            except Exception:
                pass
        self._update(self.resourcesChanged, cpu=cpu, ram=ram, gpu=gpu, gpu_available=gpu_ok)
        self._sample_accelerators()

    def _sample_accelerators(self) -> None:
        """Intel GPU / NPU load from Windows counters, off the UI thread (first call also probes for an NPU)."""
        if self._accel_busy:
            return
        self._accel_busy = True

        def work() -> None:
            try:
                if self._accel is None:
                    self._accel = AcceleratorMonitor()
                gpu, npu = self._accel.sample()
            except Exception:
                gpu, npu = None, None
            self._post(lambda: self._apply_accelerators(gpu, npu))

        self._spawn(work)

    def _apply_accelerators(self, gpu: Optional[float], npu: Optional[float]) -> None:
        self._accel_busy = False
        values = {"npu": npu or 0.0, "npu_available": npu is not None}
        if self._nvml_handle is None:  # an NVIDIA GPU is measured by NVML instead
            values.update(gpu=gpu or 0.0, gpu_available=gpu is not None)
        self._update(self.resourcesChanged, **values)

    # --- To-Do list ---
    def _refresh_todos(self) -> None:
        try:
            all_todos = load_todos()
        except Exception as exc:
            all_todos = []
            self._log(f"[To-Do] Could not read tasks: {exc}", "err")

        target = self._selected_date.strftime("%d-%m-%Y")
        if self._filter_by_date:
            visible = [t for t in all_todos if parse_task_date(t.get("created_at", "")) == target]
        else:
            visible = list(all_todos)
        pending = sum(1 for t in visible if not t.get("done", False))
        if self._hide_completed:
            visible = [t for t in visible if not t.get("done", False)]
        visible.sort(key=lambda t: (bool(t.get("done", False)), str(t.get("created_at", ""))))

        rows = []
        for t in visible:
            due = str(t.get("due") or "").strip()
            rows.append({
                "id": str(t.get("id", "")),
                "title": str(t.get("title", "")),
                "done": bool(t.get("done", False)),
                "due": "" if due.lower() in _NO_DUE else display_due(due),
                "createdAt": str(t.get("created_at", "")),
            })
        self._todos = rows
        self._pending = pending
        self.todosChanged.emit()

    def _poll_todos_file(self) -> None:
        try:
            mtime = os.path.getmtime(get_todos_path())
        except OSError:
            mtime = None
        if mtime != self._last_mtime:
            self._last_mtime = mtime
            self._refresh_todos()

    def _task_date_prefix(self) -> str:
        day = self._selected_date if self._filter_by_date else datetime.now()
        return day.strftime("%d-%m-%Y")

    @Slot(int)
    def shiftDate(self, delta: int) -> None:
        self._filter_by_date = True
        self._selected_date += timedelta(days=delta)
        self._refresh_todos()

    @Slot()
    def toggleDateFilter(self) -> None:
        self._filter_by_date = not self._filter_by_date
        self._refresh_todos()

    @Slot()
    def toggleHideCompleted(self) -> None:
        self._hide_completed = not self._hide_completed
        self._refresh_todos()

    def _add_tasks(self, raw: str, date_prefix: str) -> None:
        """Let the LLM split the prompt into tasks. Deadlines come from the text itself (see todo_manager)."""
        add_tasks_from_prompt(raw, created_date=date_prefix)

    @Slot(str)
    def addTask(self, text: str) -> None:
        raw = (text or "").strip()
        if not raw or self._task_busy:
            return
        date_prefix = self._task_date_prefix()
        self._update(self.taskStateChanged, task_busy=True)

        def work() -> None:
            try:
                started = time.perf_counter()
                self._add_tasks(raw, date_prefix)
                self._log(f"[To-Do] Added: {raw}", "ok")
                self._report_llm("To-Do", started, "Task parsed", task="todo")
            except Exception as exc:
                try:
                    with _TODO_LOCK:
                        todos = load_todos()
                        todos.append({
                            "id": str(uuid.uuid4())[:8], "title": raw, "priority": "Medium",
                            "due": store_due(extract_deadline(raw)),
                            "done": False, "created_at": f"{date_prefix} {datetime.now().strftime('%H:%M')}",
                        })
                        save_todos(todos)
                    self._log(f"[To-Do] LLM parsing failed ({exc}); saved as a plain task.", "warn")
                except Exception as save_exc:
                    self._log(f"[To-Do] Could not add task: {save_exc}", "err")
            finally:
                self._post(self._on_task_added)

        self._spawn(work)

    def _on_task_added(self) -> None:
        self._update(self.taskStateChanged, task_busy=False)
        self._refresh_todos()

    @Slot(str)
    def toggleTask(self, task_id: str) -> None:
        try:
            with _TODO_LOCK:
                toggle_task(task_id)
        except Exception as exc:
            self._log(f"[To-Do] Toggle failed: {exc}", "err")
        self._refresh_todos()

    @Slot(str)
    def deleteTask(self, task_id: str) -> None:
        try:
            with _TODO_LOCK:
                todos = load_todos()
                remaining = [t for t in todos if t.get("id") != task_id]
                if len(remaining) != len(todos):
                    save_todos(remaining)
                    self._log("[To-Do] Task deleted.", "dim")
        except Exception as exc:
            self._log(f"[To-Do] Delete failed: {exc}", "err")
        self._refresh_todos()

    @Slot(str, str)
    def editTask(self, task_id: str, title: str) -> None:
        new_title = (title or "").strip()
        if not new_title:
            return
        try:
            with _TODO_LOCK:
                todos = load_todos()
                for t in todos:
                    if t.get("id") == task_id:
                        t["title"] = new_title
                        break
                save_todos(todos)
            self._log("[To-Do] Task updated.", "dim")
        except Exception as exc:
            self._log(f"[To-Do] Edit failed: {exc}", "err")
        self._refresh_todos()

    # --- Audio helpers ---
    def _audio_ready(self) -> bool:
        if sd is None or LocalVoiceTranscriber is None:
            self._log(f"[Voice] Audio features unavailable: {_AUDIO_ERROR or 'sounddevice not installed'}", "err")
            return False
        return True

    def _get_transcriber(self):
        with self._transcriber_lock:
            if self._transcriber is None:
                self._transcriber = LocalVoiceTranscriber()
            return self._transcriber

    @Slot()
    def toggleTaskRecording(self) -> None:
        if self._task_voice == "recording":
            self._finish_task_recording()
        elif self._task_voice == "idle" and not self._task_busy and self._audio_ready():
            try:
                self._task_mic.start()
            except Exception as exc:
                self._log(f"[Voice] Mic error: {exc}", "err")
                return
            self._update(self.taskStateChanged, task_voice="recording")
            self._log("[Voice] Listening for a task… click the mic again to stop.", "info")

    def _finish_task_recording(self) -> None:
        audio = self._task_mic.stop()
        date_prefix = self._task_date_prefix()
        self._update(self.taskStateChanged, task_voice="transcribing")

        def work() -> None:
            try:
                if audio.size == 0:
                    raise ValueError("No audio captured.")
                transcript = self._transcribe("Voice", audio)
                if not transcript:
                    raise ValueError("No speech detected.")
                self._log(f"[Voice] Heard: {transcript}", "dim")
                self._add_tasks(transcript, date_prefix)
                self._log("[To-Do] Added task(s) from voice.", "ok")
            except Exception as exc:
                self._log(f"[Voice] {exc}", "err")
            finally:
                self._post(self._on_task_voice_done)

        self._spawn(work)

    def _on_task_voice_done(self) -> None:
        self._update(self.taskStateChanged, task_voice="idle")
        self._refresh_todos()

    # --- Rephraser ---
    @Slot(str, str)
    def rephrase(self, text: str, tone: str) -> None:
        source = (text or "").strip()
        if not source or self._rephrase_busy:
            return
        self._update(self.toolsChanged, rephrase_busy=True)

        def work() -> None:
            try:
                started = time.perf_counter()
                result = rephrase_text(source, tone=tone or "professional")
                self._post(lambda: self.rephraseDone.emit(result))
                self._log("[Rephraser] Success", "ok")
                self._report_llm("Rephraser", started, task="rephrase")
            except Exception as exc:
                self._log(f"[Rephraser] Error: {exc}", "err")
            finally:
                self._post(lambda: self._update(self.toolsChanged, rephrase_busy=False))

        self._spawn(work)

    @Slot(str)
    def copyText(self, text: str) -> None:
        if text:
            QGuiApplication.clipboard().setText(text)
            self._log("[Clipboard] Copied to clipboard.", "dim")

    # --- Excel -> Jira ---
    @Slot()
    def runExcelToJira(self) -> None:
        if self._jira_busy:
            return
        path, _ = QFileDialog.getOpenFileName(
            None, "Select task sheet", "", "Spreadsheets (*.xlsx *.xls *.csv)"
        )
        if not path:
            return
        self._log(f"[Jira] Processing {Path(path).name}...", "info")
        self._update(self.toolsChanged, jira_busy=True)

        def work() -> None:
            try:
                started = time.perf_counter()
                out = process_sheet(path, os.getenv("JIRA_EXPORT_DIR", "./data/jira_exports"))
                self._log(f"[Jira] Saved -> {out}", "ok")
                self._report_llm("Jira", started, "Tickets generated", task="jira")
                self._notice("Jira export ready", f"Exported to {out}")
            except Exception as exc:
                self._log(f"[Jira] Error: {exc}", "err")
            finally:
                self._post(lambda: self._update(self.toolsChanged, jira_busy=False))

        self._spawn(work)

    # --- Voice notes ---
    @Slot()
    def toggleVoiceNote(self) -> None:
        if self._voice_note == "recording":
            self._finish_voice_note()
        elif self._voice_note == "idle" and self._audio_ready():
            try:
                self._note_mic.start()
            except Exception as exc:
                self._log(f"[Voice] Mic error: {exc}", "err")
                return
            self._update(self.toolsChanged, voice_note="recording")
            self._log("[Voice] Recording...", "info")

    def _finish_voice_note(self) -> None:
        audio = self._note_mic.stop()
        self._update(self.toolsChanged, voice_note="processing")
        self._log("[Voice] Transcribing and structuring...", "info")

        def work() -> None:
            try:
                if audio.size == 0:
                    raise ValueError("No audio captured.")
                transcript = self._transcribe("Voice", audio)
                if not transcript:
                    raise ValueError("No speech detected.")
                self._log(f"[Voice] Transcript: {transcript}", "dim")

                from src.workflows.voice_notes import VOICE_NOTE_SCHEMA, _slugify
                started = time.perf_counter()
                structured = LocalLLMClient(task="voice_note").generate_json(
                    prompt=f"Structure this voice transcript into a clean note:\n\n{transcript}",
                    schema=VOICE_NOTE_SCHEMA,
                    system_prompt="Organize raw voice transcripts into structured Markdown notes.",
                )
                self._report_llm("Voice", started, "Note structured", task="voice_note")

                notes_dir = Path(os.getenv("NOTES_DIR", "./data/notes"))
                notes_dir.mkdir(parents=True, exist_ok=True)
                now = datetime.now()
                note_path = notes_dir / f"{now.strftime('%Y%m%d_%H%M%S')}_{_slugify(structured['title'])}.md"

                points = "\n".join(f"- {p}" for p in structured.get("key_points", [])) or "- None"
                actions = structured.get("action_items", [])
                actions_md = "\n".join(f"- [ ] {a}" for a in actions) if actions else "- None"
                note_path.write_text(
                    f"# {structured['title']}\n\nCreated: {now.strftime('%d-%m-%Y %H:%M')}\n\n"
                    f"## Summary\n{structured['summary']}\n\n## Key Points\n{points}\n\n"
                    f"## Action Items\n{actions_md}\n\n---\n### Raw Transcript\n> {transcript}\n",
                    encoding="utf-8",
                )
                self._log(f"[Voice] Saved -> {note_path}", "ok")

                if actions:
                    add_tasks_from_prompt("\n".join(actions), created_date=now.strftime("%d-%m-%Y"))
                    self._log(f"[Voice] Synced {len(actions)} action item(s) to To-Do tracker.", "ok")
                    self._post(self._refresh_todos)
            except Exception as exc:
                self._log(f"[Voice] ERROR: {exc}", "err")
            finally:
                self._post(lambda: self._update(self.toolsChanged, voice_note="idle"))

        self._spawn(work)

    # --- Live meeting ---
    @Slot(bool, str, bool)
    def toggleMeeting(self, add_todos: bool = True, file_name: str = "", lecture: bool = False) -> None:
        if self._meeting == "idle":
            self._start_meeting(add_todos, file_name, lecture)
        elif self._meeting == "running":
            self._stop_meeting()

    def _start_meeting(self, add_todos: bool = True, file_name: str = "", lecture: bool = False) -> None:
        self._meeting_lecture = lecture
        self._log("=== Starting Lecture Notes ===" if lecture else "=== Starting Live Meeting Minutes ===", "info")
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        # The MoM itself is unchanged either way; the flag only controls whether action items reach the To-Do list.
        cmd = [sys.executable, "-u", "-m", "src.workflows.meeting_mom"]
        if lecture:
            add_todos = False  # lecture notes have no action items
            cmd.append("--lecture")
        elif add_todos:
            cmd.append("--sync-todos")
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", bufsize=1, env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as exc:
            self._log(f"[Meeting] Launch failed: {exc}", "err")
            return
        self._meeting_proc = proc
        self._meeting_started = time.perf_counter()
        self._meeting_wall_start = time.time()
        self._meeting_file_name = (file_name or "").strip()
        self._log(("[Lecture] Study notes instead of minutes, no To-Do" if lecture else f"[Meeting] Action items -> To-Do: {'ON' if add_todos else 'OFF'}")
                  + (f" | file name: {self._meeting_file_name}" if self._meeting_file_name else " | file name: automatic"), "dim")
        self._update(self.toolsChanged, meeting="running", meeting_paused=False, meeting_muted=False)

        def read() -> None:
            if proc.stdout is None:
                return
            for line in proc.stdout:
                text = line.rstrip("\r\n")
                lower = text.lower()
                level = "err" if "error" in lower else "ok" if ("saved" in lower or "done" in lower) else "info"
                self._log(text, level)

        self._spawn(read)

    @Slot()
    def toggleMeetingPause(self) -> None:
        self._send_meeting_command("resume" if self._meeting_paused else "pause", meeting_paused=not self._meeting_paused)

    @Slot()
    def toggleMeetingMute(self) -> None:
        self._send_meeting_command("unmute" if self._meeting_muted else "mute", meeting_muted=not self._meeting_muted)

    def _send_meeting_command(self, word: str, **state) -> None:
        """Pause/mute go to the capture process as a line on its stdin (an empty line there means stop)."""
        proc = self._meeting_proc
        if self._meeting != "running" or proc is None or proc.stdin is None:
            return
        try:
            proc.stdin.write(word + "\n")
            proc.stdin.flush()
        except OSError:
            return
        self._update(self.toolsChanged, **state)

    def _stop_meeting(self) -> None:
        proc = self._meeting_proc
        if proc is None:
            return
        self._log(f"[Meeting] Stopping capture & generating {'lecture notes' if self._meeting_lecture else 'MoM'}…", "info")
        self._update(self.toolsChanged, meeting="stopping")
        try:
            if proc.stdin:
                proc.stdin.write("\n")
                proc.stdin.flush()
        except Exception:
            proc.terminate()

    def _apply_meeting_file_name(self) -> None:
        """Rename the MoM file the finished session wrote to the user's chosen name (contents untouched)."""
        name, started = self._meeting_file_name, self._meeting_wall_start
        self._meeting_file_name = ""
        stem = _safe_filename(name)
        if not stem:
            return
        notes = Path(os.getenv("NOTES_DIR", "./data/notes")).resolve()
        try:
            pattern = "Lecture_*.md" if self._meeting_lecture else "MoM_*.md"
            fresh = [p for p in notes.glob(f"*/{pattern}") if p.stat().st_mtime >= started - 2]
        except OSError:
            fresh = []
        if not fresh:
            self._log(f"[Meeting] No new MoM file found in {notes} to name '{stem}'.", "warn")
            return
        src = max(fresh, key=lambda p: p.stat().st_mtime)
        dest, n = src.with_name(f"{stem}.md"), 2
        while dest.exists():
            dest = src.with_name(f"{stem} ({n}).md")
            n += 1
        try:
            src.rename(dest)
            self._log(f"[Meeting] Saved as {dest.name}", "ok")
        except OSError as exc:
            self._log(f"[Meeting] Could not rename {src.name}: {exc}", "err")

    def _poll_meeting(self) -> None:
        proc = self._meeting_proc
        if proc is not None and proc.poll() is not None:
            self._meeting_proc = None
            if proc.returncode == 0:  # a failed session wrote no notes, so there is nothing to rename
                self._apply_meeting_file_name()
            else:
                self._log(
                    f"[Meeting] Capture process ended with an error (exit code {proc.returncode}); no notes were written. "
                    "Anything transcribed is in the newest live_transcript_*.txt under data/notes/<date>/. "
                    "Rebuild with: make mom-from FILE=<that file> (add LECTURE=1 for lecture notes)", "err",
                )
            self._update(self.toolsChanged, meeting="idle", meeting_paused=False, meeting_muted=False)
            took = fmt_secs(time.perf_counter() - getattr(self, "_meeting_started", time.perf_counter()))
            self._log(
                f"[Meeting] Session finished in {took} "
                f"(Whisper {self._whisper_model} on {self._whisper_device.upper()}, LLM {model_label(self._llm_model)})", "dim",
            )

    # --- General chat ---
    def _set_chat_context(self, name: str, text: str) -> None:
        self._chat_context_text = text
        self._update(self.chatChanged, chat_context_name=name)

    @Slot()
    def attachChatFile(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            None, "Attach Text / Code / Log File", "",
            "Text and code files (*.txt *.md *.py *.json *.yaml *.yml *.log *.csv);;All files (*.*)",
        )
        if not path:
            return
        try:
            text = Path(path).read_text(encoding="utf-8", errors="ignore")[:_MAX_CONTEXT_CHARS]
        except OSError as exc:
            self._log(f"[Chat] Could not read {Path(path).name}: {exc}", "err")
            return
        self._set_chat_context(Path(path).name, text)

    @Slot()
    def attachClipboard(self) -> None:
        text = QGuiApplication.clipboard().text().strip()
        if not text:
            self._log("[Chat] Clipboard is empty or unavailable.", "warn")
            return
        self._set_chat_context("Clipboard", text[:_MAX_CONTEXT_CHARS])

    @Slot()
    def clearChatContext(self) -> None:
        """Remove the attached file / clipboard text before asking."""
        self._set_chat_context("", "")

    def _get_chat_session(self):
        if self._chat_session is None:
            from src.workflows.general_query import LocalChatSession
            self._chat_session = LocalChatSession()
        return self._chat_session

    @Slot()
    def refreshChatHistory(self) -> None:
        """Re-read the saved chats (data/chats/*.json) for the History list."""
        try:
            from src.workflows.general_query import LocalChatSession
            history = LocalChatSession.list_chats()
        except Exception as exc:
            self._log(f"[Chat] Could not list saved chats: {exc}", "warn")
            history = []
        self._update(self.chatChanged, chat_history=history)

    @Slot()
    def clearChat(self) -> None:
        """Start a new chat with no context. The previous chat stays saved and can be reopened from History."""
        if self._chat_busy:
            return
        session = self._get_chat_session()
        session.reset()
        self._set_chat_context("", "")
        self._update(self.chatChanged, chat_id=session.chat_id)
        self.chatCleared.emit()
        self._log("[Chat] New chat started (previous chat saved in History).", "dim")

    @Slot(str)
    def loadChat(self, chat_id: str) -> None:
        """Reopen a saved chat: show it and let the model continue with its memory."""
        if self._chat_busy:
            return
        session = self._get_chat_session()
        try:
            session.load(chat_id)
        except Exception as exc:
            self._log(f"[Chat] Could not open that chat: {exc}", "err")
            return
        self._set_chat_context("", "")
        self._update(self.chatChanged, chat_id=session.chat_id)
        self.chatCleared.emit()
        for entry in session.transcript:
            if entry["role"] == "user":
                name = entry.get("context") or ""
                sender = f"You [with {name}]" if name else "You"
                self.chatMessage.emit(sender, "user", entry.get("text") or entry["content"])
            else:
                shown_model = model_label(entry.get("model") or "") or "local model"
                self.chatMessage.emit(f"Assistant ({shown_model})", "assistant", entry["content"])
        self._log(f"[Chat] Reopened: {session.title}", "dim")

    @Slot(str)
    def deleteChat(self, chat_id: str) -> None:
        try:
            from src.workflows.general_query import LocalChatSession
            LocalChatSession.delete_chat(chat_id)
        except Exception as exc:
            self._log(f"[Chat] Could not delete that chat: {exc}", "err")
            return
        if self._chat_session is not None and self._chat_session.chat_id == chat_id and not self._chat_busy:
            self.clearChat()  # the open chat was deleted: continue with a fresh one
        self.refreshChatHistory()

    @Slot(str)
    def askChat(self, question: str) -> None:
        q = (question or "").strip()
        if not q or self._chat_busy:
            return
        context_text = self._chat_context_text or None
        context_name = self._chat_context_name if context_text else ""
        sender = f"You [with {self._chat_context_name}]" if context_text else "You"
        self.chatMessage.emit(sender, "user", q)
        if context_text:
            self._set_chat_context("", "")
        self._chat_streaming = False
        self._update(self.chatChanged, chat_busy=True)

        def work() -> None:
            role = "assistant"
            pending: List[str] = []
            last_flush = [0.0]

            def flush() -> None:
                text = "".join(pending)
                pending.clear()
                if text:
                    label = f"Assistant ({model_label(getattr(getattr(self._chat_session, 'client', None), 'model', '')) or 'local model'})"
                    self._post(lambda: self._on_chat_chunk(label, text))

            def on_token(piece: str) -> None:
                # Batch to about 20 screen updates a second so a fast model cannot flood the UI.
                pending.append(piece)
                now = time.perf_counter()
                if now - last_flush[0] >= 0.05:
                    last_flush[0] = now
                    flush()

            try:
                session = self._get_chat_session()
                started = time.perf_counter()
                answer = session.ask(q, context_text=context_text, context_name=context_name, on_token=on_token)
                flush()
                self._log("[Chat] Answered general query.", "ok")
                self._report_llm("Chat", started, "Answered", task="chat")
            except Exception as exc:
                answer, role = f"Error: {exc}", "error"
                self._log(f"[Chat] {exc}", "err")
            model = model_label(getattr(getattr(self._chat_session, "client", None), "model", "")) or "local model"
            self._post(lambda: self._on_chat_reply(f"Assistant ({model})", role, answer))

        self._spawn(work)

    def _on_chat_chunk(self, sender: str, text: str) -> None:
        """Show a streamed piece of the answer: the first piece opens the assistant bubble, later ones extend it."""
        if not self._chat_streaming:
            self._chat_streaming = True
            self.chatMessage.emit(sender, "assistant", text)
        else:
            self.chatAppend.emit(text)

    def _on_chat_reply(self, sender: str, role: str, answer: str) -> None:
        if self._chat_streaming and role == "assistant":
            self.chatReplaceLast.emit(answer)  # same text, cleaned up (reasoning removed, blanks trimmed)
        else:
            self.chatMessage.emit(sender, role, answer)
        self._chat_streaming = False
        session = self._chat_session
        self._update(self.chatChanged, chat_busy=False, chat_id=session.chat_id if session else "")
        self.refreshChatHistory()

    # --- Misc ---
    @Slot()
    def openDataFolder(self) -> None:
        data_dir = Path(os.getenv("DATA_DIR", "./data")).resolve()
        data_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(data_dir))
        except AttributeError:
            subprocess.Popen(["xdg-open", str(data_dir)])
        self._log(f"[Folder] Opened {data_dir}", "dim")

    @Slot()
    def shutdown(self) -> None:
        for mic in (self._task_mic, self._note_mic):
            try:
                mic.stop()
            except Exception:
                pass
        proc = self._meeting_proc
        if proc is not None and proc.poll() is None:
            # Let the meeting finish and write its minutes instead of killing it mid-session.
            try:
                if proc.stdin:
                    proc.stdin.write("\n")
                    proc.stdin.flush()
                proc.wait(timeout=MEETING_EXIT_WAIT_S)
            except Exception:
                pass
            if proc.poll() is None:
                proc.terminate()
            else:
                try:
                    self._apply_meeting_file_name()
                except Exception:
                    pass
        if self._nvml_handle is not None:
            try:
                pynvml.nvmlShutdown()
            except Exception:
                pass

import os
import queue
import subprocess
import sys
import threading
import ctypes

import tkinter as tk
import tkinter.font as tkfont
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext
from typing import List, Optional

import numpy as np
import sounddevice as sd
from dotenv import load_dotenv

from src.core.audio_capture import LocalVoiceTranscriber, SAMPLE_RATE
from src.core.llm_client import LocalLLMClient
from src.workflows.excel_to_jira import process_sheet
from src.workflows.rephraser import TONE_PROMPTS, rephrase_text
from src.workflows.todo_manager import add_tasks_from_prompt

import psutil
try:
    import pynvml
    _HAS_NVML = True
except ImportError:
    _HAS_NVML = False

load_dotenv()

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass

# --- Theme ------------------------------------------------------------------

PALETTE = {
    "bg": "#0b0f19",              # Very dark navy (main background)
    "surface": "#13172a",
    "header_bg": "#13172a",       # Dark title bar background
    "card": "#1e2235",            # Card background
    "card_hover": "#262b42",      # Card hover state
    "card_border": "#2a2f4c",     # Card border outline
    "btn_ghost": "#2a2f4c",       
    "btn_ghost_hover": "#3b4264", 
    "text": "#cdd6f4",
    "text_bright": "#ffffff",
    "text_muted": "#a6adc8",
    "text_dim": "#7f849c",
    "text_faint": "#585b70",
    "accent": "#89b4fa",
    "accent_2": "#cba6f7",
    "success": "#a6e3a1",
    "warning": "#f9e2af",
    "danger": "#f38ba8",
    "info": "#94e2d5",
    "console_bg": "#0b0f19",
    "console_fg": "#cdd6f4",
}

CARD_ACCENTS = {
    "todo": "#74c7ec",       # Light Blue
    "rephrase": "#cba6f7",   # Purple
    "jira": "#a6e3a1",       # Green
    "voice": "#f9e2af",      # Yellow
    "meeting": "#fab387",    # Peach
    "data": "#94e2d5",       # Teal
}

LOG_COLORS = {
    "info": PALETTE["text"],
    "ok": PALETTE["success"],
    "warn": PALETTE["warning"],
    "err": PALETTE["danger"],
    "dim": PALETTE["text_dim"],
}


def pick_ui_font(root: tk.Tk) -> str:
    available = {f.lower(): f for f in tkfont.families(root)}
    # Prefer Windows 11 modern font, fallback to clean UI fonts
    for candidate in ("segoe ui variable", "posterama", "bahnschrift", "segoe ui"):
        if candidate in available:
            return available[candidate]
    return "Segoe UI"


# --- Rephraser Modal --------------------------------------------------------

class _RephraserWindow:
    """Self-contained modal so no closures leak out of a method scope."""

    def __init__(self, parent: tk.Tk, font_family: str, log_fn) -> None:
        self.font_family = font_family
        self._log = log_fn
        self.win = tk.Toplevel(parent)
        self.win.title("Local Sentence Rephraser")
        self.win.geometry("600x500")
        self.win.configure(bg=PALETTE["surface"])
        self.win.attributes("-topmost", True)
        self.win.transient(parent)
        self._build()

    def _build(self) -> None:
        # Top bar: tone + paste
        top_bar = tk.Frame(self.win, bg=PALETTE["surface"])
        top_bar.pack(fill=tk.X, padx=16, pady=(14, 8))

        tk.Label(
            top_bar, text="Tone", bg=PALETTE["surface"], fg=PALETTE["text_muted"],
            font=(self.font_family, 9, "bold"),
        ).pack(side=tk.LEFT)

        self.tone_var = tk.StringVar(value="professional")
        tone_menu = tk.OptionMenu(top_bar, self.tone_var, *TONE_PROMPTS.keys())
        tone_menu.config(
            bg=PALETTE["btn_ghost"], fg=PALETTE["text"], bd=0,
            highlightthickness=0, activebackground=PALETTE["btn_ghost_hover"],
            activeforeground=PALETTE["text"], font=(self.font_family, 9), padx=8,
        )
        tone_menu["menu"].config(bg=PALETTE["card"], fg=PALETTE["text"], bd=0)
        tone_menu.pack(side=tk.LEFT, padx=8)

        tk.Button(
            top_bar, text="Paste Clipboard", bg=PALETTE["btn_ghost"],
            fg=PALETTE["text"], activebackground=PALETTE["btn_ghost_hover"],
            activeforeground=PALETTE["text"], bd=0, padx=10, pady=4,
            font=(self.font_family, 8), command=self._paste, cursor="hand2",
        ).pack(side=tk.RIGHT)

        # Input
        tk.Label(
            self.win, text="Original text", bg=PALETTE["surface"],
            fg=PALETTE["text_dim"], font=(self.font_family, 9, "bold"),
        ).pack(anchor="w", padx=16)

        self.input_box = scrolledtext.ScrolledText(
            self.win, height=6, bg=PALETTE["card"], fg=PALETTE["text"],
            insertbackground=PALETTE["text"], font=(self.font_family, 10),
            bd=0, padx=10, pady=8, wrap=tk.WORD,
        )
        self.input_box.pack(fill=tk.X, padx=16, pady=(2, 12))

        # Output
        tk.Label(
            self.win, text="Rephrased output", bg=PALETTE["surface"],
            fg=PALETTE["text_dim"], font=(self.font_family, 9, "bold"),
        ).pack(anchor="w", padx=16)

        self.output_box = scrolledtext.ScrolledText(
            self.win, height=8, bg=PALETTE["card"], fg=PALETTE["success"],
            insertbackground=PALETTE["text"], font=(self.font_family, 10),
            bd=0, padx=10, pady=8, wrap=tk.WORD,
        )
        self.output_box.pack(fill=tk.BOTH, expand=True, padx=16, pady=(2, 12))

        # Buttons
        btn_row = tk.Frame(self.win, bg=PALETTE["surface"])
        btn_row.pack(fill=tk.X, padx=16, pady=(0, 14))

        self.run_btn = tk.Button(
            btn_row, text="Rephrase Locally", bg=PALETTE["accent_2"],
            fg=PALETTE["bg"], activebackground=PALETTE["text"],
            activeforeground=PALETTE["bg"], bd=0, padx=18, pady=7,
            font=(self.font_family, 9, "bold"), cursor="hand2",
            command=self._execute,
        )
        self.run_btn.pack(side=tk.LEFT)

        tk.Button(
            btn_row, text="Copy Result", bg=PALETTE["btn_ghost"],
            fg=PALETTE["text"], activebackground=PALETTE["btn_ghost_hover"],
            activeforeground=PALETTE["text"], bd=0, padx=14, pady=7,
            font=(self.font_family, 9, "bold"), command=self._copy,
            cursor="hand2",
        ).pack(side=tk.RIGHT)

    def _paste(self) -> None:
        try:
            clip = self.win.clipboard_get()
        except tk.TclError:
            return
        self.input_box.delete("1.0", tk.END)
        self.input_box.insert("1.0", clip)

    def _copy(self) -> None:
        res = self.output_box.get("1.0", tk.END).strip()
        if not res:
            return
        self.win.clipboard_clear()
        self.win.clipboard_append(res)
        self._log("[Rephraser] Copied result to clipboard.", "ok")

    def _execute(self) -> None:
        src = self.input_box.get("1.0", tk.END).strip()
        if not src:
            return
        self.run_btn.config(text="Working…", state=tk.DISABLED)
        self.output_box.delete("1.0", tk.END)

        def _worker() -> None:
            try:
                rewritten = rephrase_text(src, tone=self.tone_var.get())
                self._log(f"[Rephraser] Rephrased ({self.tone_var.get()}).", "ok")
            except Exception as exc:
                rewritten = f"Error: {exc}"
                self._log(f"[Rephraser] ERROR: {exc}", "err")

            def _finish(text: str) -> None:
                self.output_box.insert("1.0", text)
                self.run_btn.config(text="Rephrase Locally", state=tk.NORMAL)

            try:
                self.win.after(0, lambda: _finish(rewritten))
            except tk.TclError:
                pass

        threading.Thread(target=_worker, daemon=True).start()


# --- Main Dashboard ---------------------------------------------------------

class LocalAssistantDashboard:
    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.title("Local Assistant — Command Center")
        self.root.geometry("980x640")
        self.root.minsize(800, 560)
        self.root.configure(bg=PALETTE["bg"])
        
        # Hide the stock white Windows title bar
        self.root.overrideredirect(True) 
        
        # Center the window on launch
        self.root.update_idletasks()
        width = 980
        height = 640
        x = (self.root.winfo_screenwidth() // 2) - (width // 2)
        y = (self.root.winfo_screenheight() // 2) - (height // 2)
        self.root.geometry(f"{width}x{height}+{x}+{y}")

        self.font_family = pick_ui_font(self.root)
        self.python_exe = sys.executable
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        self.pythonw_exe = str(pythonw) if pythonw.exists() else sys.executable

        # Subprocess & log state
        self.widget_proc: Optional[subprocess.Popen] = None
        self.meeting_proc: Optional[subprocess.Popen] = None
        self._meeting_stop_deadline: Optional[float] = None
        self.log_queue: queue.Queue = queue.Queue()

        self._nvml_handle = None
        self._nvml_failed = False
        self._last_gpu_pct: Optional[float] = None

        # Voice-note state
        self.is_recording_note = False
        self._note_busy = False
        self._note_chunks: List[np.ndarray] = []
        self._note_stream: Optional[sd.InputStream] = None
        self._transcriber: Optional[LocalVoiceTranscriber] = None

        self._build_ui()
        self._check_ollama_status()
        self._poll_processes_and_logs()
        self._sample_resources()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind("<Configure>", lambda e: self._sample_resources() if e.widget == self.root else None)

    # --- UI ---------------------------------------------------------------

    def _build_ui(self) -> None:
        # --- Custom Title Bar ---
        header = tk.Frame(self.root, bg=PALETTE["header_bg"], height=60)
        header.pack(fill=tk.X)
        header.pack_propagate(False)
        
        # Drag to move window
        def _start_drag(e): self._drag_x, self._drag_y = e.x, e.y
        def _on_drag(e):
            self.root.geometry(f"+{self.root.winfo_x() + (e.x - self._drag_x)}+{self.root.winfo_y() + (e.y - self._drag_y)}")
            
        header.bind("<ButtonPress-1>", _start_drag)
        header.bind("<B1-Motion>", _on_drag)

        # Window Controls (Right aligned)
        close_btn = tk.Button(header, text="✕", bg=PALETTE["header_bg"], fg=PALETTE["text_muted"], 
                              activebackground=PALETTE["danger"], activeforeground="white", bd=0, padx=16, font=("Segoe UI", 10), command=self._on_close, cursor="hand2")
        close_btn.pack(side=tk.RIGHT, fill=tk.Y)
        
        min_btn = tk.Button(header, text="—", bg=PALETTE["header_bg"], fg=PALETTE["text_muted"], 
                            activebackground=PALETTE["btn_ghost_hover"], activeforeground="white", bd=0, padx=16, font=("Segoe UI", 10), command=self._minimize, cursor="hand2")
        min_btn.pack(side=tk.RIGHT, fill=tk.Y)

        # App Title
        title_frame = tk.Frame(header, bg=PALETTE["header_bg"])
        title_frame.pack(side=tk.LEFT, padx=20)
        title_frame.bind("<ButtonPress-1>", _start_drag)
        title_frame.bind("<B1-Motion>", _on_drag)
        
        tk.Label(title_frame, text="✦", bg=PALETTE["header_bg"], fg=PALETTE["accent"], font=(self.font_family, 16)).pack(side=tk.LEFT)
        tk.Label(title_frame, text=" LOCAL ASSISTANT", bg=PALETTE["header_bg"], fg=PALETTE["text_bright"], font=(self.font_family, 14, "bold")).pack(side=tk.LEFT)
        tk.Label(title_frame, text="// COMMAND CENTER", bg=PALETTE["header_bg"], fg=PALETTE["text_dim"], font=(self.font_family, 10)).pack(side=tk.LEFT, padx=(8, 0))

        # Status (Ollama only)
        status_frame = tk.Frame(header, bg=PALETTE["header_bg"])
        status_frame.pack(side=tk.RIGHT, padx=20)
        
        self.llm_status_lbl = tk.Label(status_frame, text="● Checking…", bg=PALETTE["header_bg"], fg=PALETTE["warning"], font=(self.font_family, 9, "bold"), cursor="hand2")
        self.llm_status_lbl.pack(side=tk.LEFT)
        self.llm_status_lbl.bind("<Button-1>", lambda _e: self._check_ollama_status())

        # --- Live Resource Bar ---
        stats_bar = tk.Frame(self.root, bg=PALETTE["bg"])
        stats_bar.pack(fill=tk.X, padx=24, pady=(16, 0))
        
        def create_meter(parent, label):
            f = tk.Frame(parent, bg=PALETTE["card"], padx=12, pady=8, highlightthickness=1, highlightbackground=PALETTE["card_border"])
            f.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
            
            lbl = tk.Label(f, text=label, bg=PALETTE["card"], fg=PALETTE["text_dim"], font=(self.font_family, 9, "bold"))
            lbl.pack(side=tk.LEFT)
            
            canvas = tk.Canvas(f, bg=PALETTE["card"], height=6, highlightthickness=0)
            canvas.pack(side=tk.RIGHT, fill=tk.X, expand=True, padx=(12, 0))
            return lbl, canvas

        self.cpu_lbl, self.cpu_bar = create_meter(stats_bar, "CPU")
        self.ram_lbl, self.ram_bar = create_meter(stats_bar, "RAM")
        self.gpu_lbl, self.gpu_bar = create_meter(stats_bar, "GPU")
        
        # Remove right padding from the last meter
        for widget in stats_bar.winfo_children():
            if widget.winfo_children()[0].cget("text") == "GPU":
                widget.pack_configure(padx=(0, 0))

        # --- Card Grid ---
        grid_frame = tk.Frame(self.root, bg=PALETTE["bg"])
        grid_frame.pack(fill=tk.X, padx=24, pady=(16, 8))
        for col in range(3):
            grid_frame.columnconfigure(col, weight=1, uniform="card")

        self.widget_btn = self._make_card(
            grid_frame, row=0, col=0, accent=CARD_ACCENTS["todo"],
            title="TO-DO WIDGET", subtitle="Floating task board & Excel sync",
            btn_text="Launch Widget", btn_bg=PALETTE["accent"],
            command=self._toggle_todo_widget,
        )
        self._make_card(
            grid_frame, row=0, col=1, accent=CARD_ACCENTS["rephrase"],
            title="REPHRASER", subtitle="Polish text for Jira, email, or chat",
            btn_text="Open Rephraser", btn_bg=PALETTE["accent_2"],
            command=self._open_rephraser_window,
        )
        self.jira_btn = self._make_card(
            grid_frame, row=0, col=2, accent=CARD_ACCENTS["jira"],
            title="EXCEL → JIRA", subtitle="Generate headings & acceptance criteria",
            btn_text="Select File & Generate", btn_bg=PALETTE["success"],
            command=self._run_excel_to_jira,
        )
        self.voice_note_btn = self._make_card(
            grid_frame, row=1, col=0, accent=CARD_ACCENTS["voice"],
            title="VOICE NOTES", subtitle="Dictate structured Markdown notes",
            btn_text="🎙  Record Voice Note", btn_bg=PALETTE["warning"],
            command=self._toggle_voice_note,
        )
        self.meeting_btn = self._make_card(
            grid_frame, row=1, col=1, accent=CARD_ACCENTS["meeting"],
            title="LIVE MEETING (MoM)", subtitle="Real-time transcription & summary",
            btn_text="▶  Start Live Meeting", btn_bg="#fab387",
            command=self._toggle_live_meeting,
        )
        self._make_card(
            grid_frame, row=1, col=2, accent=CARD_ACCENTS["data"],
            title="OUTPUTS & DATA", subtitle="Browse notes, Excel tasks & Jira CSVs",
            btn_text="Open Data Folder", btn_bg=PALETTE["info"],
            command=self._open_data_folder,
        )

        # --- Console Header ---
        console_header = tk.Frame(self.root, bg=PALETTE["bg"])
        console_header.pack(fill=tk.X, padx=24, pady=(8, 4))

        tk.Label(
            console_header, text="LIVE OUTPUT", bg=PALETTE["bg"],
            fg=PALETTE["text_muted"], font=(self.font_family, 9, "bold"),
        ).pack(side=tk.LEFT)

        tk.Button(
            console_header, text="Clear", bg=PALETTE["btn_ghost"],
            fg=PALETTE["text"], activebackground=PALETTE["btn_ghost_hover"],
            activeforeground=PALETTE["text"], bd=0, padx=12, pady=2,
            font=(self.font_family, 8), command=self._clear_console, cursor="hand2",
        ).pack(side=tk.RIGHT)

        # --- Console Container (Modern Card Style) ---
        console_card = tk.Frame(self.root, bg=PALETTE["card"], highlightthickness=1, highlightbackground=PALETTE["card_border"])
        console_card.pack(fill=tk.BOTH, expand=True, padx=24, pady=(0, 20))

        self.console = scrolledtext.ScrolledText(
            console_card, bg=PALETTE["bg"], fg=PALETTE["console_fg"],
            insertbackground=PALETTE["console_fg"], font=("Consolas", 10),
            bd=0, padx=12, pady=10, state=tk.DISABLED, wrap=tk.WORD,
        )
        self.console.pack(fill=tk.BOTH, expand=True, padx=2, pady=2)

        for level, color in LOG_COLORS.items():
            self.console.tag_config(level, foreground=color)

        self._log("Dashboard ready. Pick a workflow above.", "dim")

    # def _make_card(
    #     self, parent: tk.Frame, row: int, col: int, accent: str, title: str, subtitle: str, btn_text: str, btn_bg: str, command,
    # ) -> tk.Button:
    def _make_card(self, parent, row, col, accent, title, subtitle, btn_text, btn_bg, command, icon_char="✦"):
        
        card = tk.Frame(parent, bg=PALETTE["card"], padx=16, pady=16, highlightthickness=1, highlightbackground=PALETTE["card_border"])
        card.grid(row=row, column=col, padx=8, pady=8, sticky="nsew")

        top_row = tk.Frame(card, bg=PALETTE["card"])
        top_row.pack(fill=tk.X, pady=(0, 14))

        # Circular Icon Badge
        # icon_lbl = tk.Label(top_row, text="●", bg=PALETTE["card"], fg=accent, font=(self.font_family, 18))
        icon_lbl = tk.Label(top_row, text=icon_char, bg=PALETTE["card"], fg=accent, font=(self.font_family, 20))
        icon_lbl.pack(side=tk.LEFT, padx=(0, 12))
        

        text_col = tk.Frame(top_row, bg=PALETTE["card"])
        text_col.pack(side=tk.LEFT, fill=tk.X, expand=True)

        tk.Label(text_col, text=title, bg=PALETTE["card"], fg=PALETTE["text_bright"], font=(self.font_family, 11, "bold"), anchor="w").pack(fill=tk.X)
        tk.Label(text_col, text=subtitle, bg=PALETTE["card"], fg=PALETTE["text_dim"], font=(self.font_family, 9), anchor="w", wraplength=220, justify=tk.LEFT).pack(fill=tk.X, pady=(2, 0))

        # Modern Button
        btn = tk.Button(
            card, text=f"{btn_text}   →", bg=btn_bg, fg=PALETTE["bg"],
            activebackground=PALETTE["text_bright"], activeforeground=PALETTE["bg"],
            bd=0, pady=8, font=(self.font_family, 9, "bold"), command=command, cursor="hand2"
        )
        btn.pack(fill=tk.X, side=tk.BOTTOM)

        # Hover effect
        def _enter(_e):
            card.config(bg=PALETTE["card_hover"], highlightbackground=accent)
            for c in (top_row, text_col, icon_lbl, *top_row.winfo_children(), *text_col.winfo_children()):
                try:
                    if c not in (btn,): c.config(bg=PALETTE["card_hover"])
                except tk.TclError: pass
                
        def _leave(_e):
            card.config(bg=PALETTE["card"], highlightbackground=PALETTE["card_border"])
            for c in (top_row, text_col, icon_lbl, *top_row.winfo_children(), *text_col.winfo_children()):
                try:
                    if c not in (btn,): c.config(bg=PALETTE["card"])
                except tk.TclError: pass

        card.bind("<Enter>", _enter)
        card.bind("<Leave>", _leave)

        return btn

    # --- Logging ----------------------------------------------------------

    def _log(self, msg: str, level: str = "info") -> None:
        self.log_queue.put((msg, level))

    def _clear_console(self) -> None:
        self.console.config(state=tk.NORMAL)
        self.console.delete("1.0", tk.END)
        self.console.config(state=tk.DISABLED)

    # --- Ollama health ----------------------------------------------------

    def _check_ollama_status(self) -> None:
        self.llm_status_lbl.config(text="● Checking…", fg=PALETTE["warning"])

        def _worker() -> None:
            try:
                client = LocalLLMClient()
                alive = client.is_alive()
                model = client.model
            except Exception:
                alive, model = False, "unknown"
            try:
                self.root.after(0, lambda: self._update_ollama_badge(alive, model))
            except tk.TclError:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _update_ollama_badge(self, alive: bool, model: str) -> None:
        if alive:
            self.llm_status_lbl.config(
                text=f"● Ollama Online ({model})", fg=PALETTE["success"]
            )
        else:
            self.llm_status_lbl.config(
                text="● Ollama Offline — click to retry", fg=PALETTE["danger"]
            )

    # --- Resource monitoring ------------------------------------------------

    def _set_meter(self, lbl, canvas, name: str, pct: float) -> None:
        # Update text
        if pct >= 90:
            color = PALETTE["danger"]
        elif pct >= 70:
            color = PALETTE["warning"]
        else:
            color = PALETTE["accent"]
            
        lbl.config(text=f"{name} {pct:.0f}%")
        
        # Draw the bar
        canvas.delete("all")
        w = canvas.winfo_width()
        if w > 10: # Only draw if canvas has rendered
            fill_w = (pct / 100.0) * w
            canvas.create_rectangle(0, 0, fill_w, 8, fill=color, outline="")

    def _init_gpu(self) -> None:
        if _HAS_NVML and self._nvml_handle is None and not self._nvml_failed:
            try:
                pynvml.nvmlInit()
                self._nvml_handle = pynvml.nvmlDeviceGetHandleByIndex(0)
            except Exception:
                self._nvml_failed = True
                self._nvml_handle = None

    def _sample_resources(self) -> None:
        # CPU
        try:
            cpu = psutil.cpu_percent(interval=None)
            self._set_meter(self.cpu_lbl, self.cpu_bar, "CPU", cpu)
        except Exception:
            self.cpu_lbl.config(text="CPU —")

        # RAM
        try:
            vm = psutil.virtual_memory()
            self._set_meter(self.ram_lbl, self.ram_bar, "RAM", vm.percent)
        except Exception:
            self.ram_lbl.config(text="RAM —")

        # GPU (NVIDIA only for now)
        self._init_gpu()
        if self._nvml_handle is None:
            self._set_meter(self.gpu_lbl, self.gpu_bar, "GPU", 0)
            self.gpu_lbl.config(text="GPU n/a")
        else:
            try:
                util = pynvml.nvmlDeviceGetUtilizationRates(self._nvml_handle)
                self._set_meter(self.gpu_lbl, self.gpu_bar, "GPU", util.gpu)
            except Exception:
                self.gpu_lbl.config(text="GPU —")

        try:
            self.root.after(1500, self._sample_resources)
        except tk.TclError:
            pass

    # --- Process polling --------------------------------------------------

    def _poll_processes_and_logs(self) -> None:
        while True:
            try:
                line, level = self.log_queue.get_nowait()
            except queue.Empty:
                break
            self.console.config(state=tk.NORMAL)
            self.console.insert(tk.END, line + "\n", level)
            self.console.see(tk.END)
            self.console.config(state=tk.DISABLED)

        if self.widget_proc is not None and self.widget_proc.poll() is not None:
            self.widget_proc = None
            self.widget_btn.config(text="Launch Widget", bg=PALETTE["accent"])
            self._log("[Widget] Desktop widget closed.", "dim")

        if self.meeting_proc is not None and self.meeting_proc.poll() is not None:
            self.meeting_proc = None
            self._meeting_stop_deadline = None
            self.meeting_btn.config(
                text="▶  Start Live Meeting", bg="#fab387", state=tk.NORMAL
            )
            self._log("[Meeting] Session finished.", "dim")
        elif (
            self.meeting_proc is not None
            and self._meeting_stop_deadline is not None
            and datetime.now().timestamp() > self._meeting_stop_deadline
        ):
            self._log("[Meeting] Stop timed out — terminating subprocess.", "warn")
            try:
                self.meeting_proc.terminate()
            except Exception:
                pass
            self.meeting_proc = None
            self._meeting_stop_deadline = None
            self.meeting_btn.config(
                text="▶  Start Live Meeting", bg="#fab387", state=tk.NORMAL
            )

        try:
            self.root.after(200, self._poll_processes_and_logs)
        except tk.TclError:
            pass

    # --- 1. To-Do widget --------------------------------------------------

    def _toggle_todo_widget(self) -> None:
        if self.widget_proc is None or self.widget_proc.poll() is not None:
            try:
                self.widget_proc = subprocess.Popen(
                    [self.pythonw_exe, "-m", "src.ui.todo_widget"]
                )
            except Exception as exc:
                self._log(f"[Widget] Launch failed: {exc}", "err")
                self.widget_proc = None
                return
            self.widget_btn.config(text="Close Widget", bg=PALETTE["danger"])
            self._log("[Widget] Launched.", "ok")
        else:
            self.widget_proc.terminate()
            self.widget_proc = None
            self.widget_btn.config(text="Launch Widget", bg=PALETTE["accent"])
            self._log("[Widget] Stopped.", "dim")

    # --- 2. Rephraser -----------------------------------------------------

    def _open_rephraser_window(self) -> None:
        _RephraserWindow(self.root, self.font_family, self._log)

    # --- 3. Excel → Jira --------------------------------------------------

    def _run_excel_to_jira(self) -> None:
        file_path = filedialog.askopenfilename(
            title="Select Task Spreadsheet",
            filetypes=[("Spreadsheets", "*.xlsx *.xls *.csv"), ("All files", "*.*")],
        )
        if not file_path:
            return

        self.jira_btn.config(text="Generating…", state=tk.DISABLED)
        self._log(f"[Jira] Processing '{Path(file_path).name}'…", "info")

        def _worker() -> None:
            try:
                out_dir = os.getenv("JIRA_EXPORT_DIR", "./data/jira_exports")
                out_csv = process_sheet(file_path, out_dir)
                self._log(f"[Jira] Saved → {out_csv}", "ok")
                self.root.after(
                    0,
                    lambda: messagebox.showinfo(
                        "Jira Export Complete", f"Jira tickets exported to:\n{out_csv}"
                    ),
                )
            except Exception as exc:
                self._log(f"[Jira] ERROR: {exc}", "err")
                self.root.after(
                    0, lambda: messagebox.showerror("Jira Export Failed", str(exc))
                )
            finally:
                self.root.after(
                    0,
                    lambda: self.jira_btn.config(
                        text="Select File & Generate", state=tk.NORMAL
                    ),
                )

        threading.Thread(target=_worker, daemon=True).start()

    # --- 4. Voice notes ---------------------------------------------------

    def _toggle_voice_note(self) -> None:
        if self._note_busy:
            return

        if not self.is_recording_note:
            self._note_chunks = []

            def _cb(indata, frames, time_info, status) -> None:
                if self.is_recording_note:
                    self._note_chunks.append(indata.copy())

            try:
                self.is_recording_note = True
                self._note_stream = sd.InputStream(
                    samplerate=SAMPLE_RATE, channels=1, dtype="float32", callback=_cb
                )
                self._note_stream.start()
                self.voice_note_btn.config(
                    text="⏹  Stop & Save Note", bg=PALETTE["danger"]
                )
                self._log("[Voice] Recording… click Stop when done.", "info")
            except Exception as exc:
                self.is_recording_note = False
                self._log(f"[Voice] Mic error: {exc}", "err")
            return

        # Stop branch
        self.is_recording_note = False
        if self._note_stream is not None:
            self._note_stream.stop()
            self._note_stream.close()
            self._note_stream = None

        self._note_busy = True
        self.voice_note_btn.config(text="Processing…", bg="#fab387", state=tk.DISABLED)
        self._log("[Voice] Transcribing & structuring…", "info")

        chunks = list(self._note_chunks)

        def _worker() -> None:
            try:
                if not chunks:
                    raise ValueError("No audio captured.")
                audio = np.concatenate(chunks, axis=0).flatten()
                if self._transcriber is None:
                    self._transcriber = LocalVoiceTranscriber()
                transcript = self._transcriber.transcribe_audio(audio)
                if not transcript:
                    raise ValueError("No speech detected.")
                self._log(f"[Voice] Transcript: {transcript[:200]}…", "dim")

                from src.workflows.voice_notes import VOICE_NOTE_SCHEMA, _slugify
                client = LocalLLMClient()
                structured = client.generate_json(
                    prompt=f"Structure this voice transcript into a clean note:\n\n{transcript}",
                    schema=VOICE_NOTE_SCHEMA,
                    system_prompt="Organize raw voice transcripts into structured Markdown notes.",
                )

                notes_dir = Path(os.getenv("NOTES_DIR", "./data/notes"))
                notes_dir.mkdir(parents=True, exist_ok=True)
                now = datetime.now()
                note_path = notes_dir / (
                    f"{now.strftime('%Y%m%d_%H%M%S')}_{_slugify(structured['title'])}.md"
                )
                pts = "\n".join(f"- {p}" for p in structured.get("key_points", [])) or "- None"
                acts = structured.get("action_items", [])
                acts_md = "\n".join(f"- [ ] {a}" for a in acts) if acts else "- None"
                md = (
                    f"# {structured['title']}\n\nCreated: {now.strftime('%d-%m-%Y %H:%M')}\n\n"
                    f"## Summary\n{structured['summary']}\n\n## Key Points\n{pts}\n\n"
                    f"## Action Items\n{acts_md}\n\n---\n### Raw Transcript\n> {transcript}\n"
                )
                note_path.write_text(md, encoding="utf-8")
                self._log(f"[Voice] Saved → {note_path}", "ok")

                if acts:
                    # NOTE: add_tasks_from_prompt writes to the shared todos file.
                    # If the widget subprocess is also running, it may race.
                    # Real fix: file lock in todo_manager.save_todos.
                    add_tasks_from_prompt(
                        "\n".join(acts),
                        created_date=datetime.now().strftime("%d-%m-%Y"),
                    )
                    self._log(f"[Voice] Synced {len(acts)} item(s) to To-Do.", "ok")
            except Exception as exc:
                self._log(f"[Voice] ERROR: {exc}", "err")
            finally:
                def _reset() -> None:
                    self._note_busy = False
                    self.voice_note_btn.config(
                        text="🎙  Record Voice Note", bg=PALETTE["warning"], state=tk.NORMAL
                    )
                try:
                    self.root.after(0, _reset)
                except tk.TclError:
                    pass

        threading.Thread(target=_worker, daemon=True).start()

    # --- 5. Live meeting --------------------------------------------------

    def _toggle_live_meeting(self) -> None:
        if self.meeting_proc is None or self.meeting_proc.poll() is not None:
            self._log("\n=== Starting Live Meeting Minutes ===", "info")
            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            try:
                self.meeting_proc = subprocess.Popen(
                    [self.python_exe, "-u", "-m", "src.workflows.meeting_mom", "--sync-todos"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    env=env,
                )
            except Exception as exc:
                self._log(f"[Meeting] Launch failed: {exc}", "err")
                self.meeting_proc = None
                return

            self.meeting_btn.config(
                text="⏹  Stop & Generate MoM", bg=PALETTE["danger"]
            )

            def _reader(proc: subprocess.Popen) -> None:
                assert proc.stdout is not None
                for line in proc.stdout:
                    stripped = line.rstrip("\r\n")
                    level = "info"
                    low = stripped.lower()
                    if "error" in low or "traceback" in low:
                        level = "err"
                    elif "done" in low or "saved" in low or "complete" in low:
                        level = "ok"
                    self._log(stripped, level)

            threading.Thread(target=_reader, args=(self.meeting_proc,), daemon=True).start()
        else:
            self._log("[Meeting] Stopping capture & generating MoM…", "info")
            self.meeting_btn.config(text="Generating MoM…", state=tk.DISABLED)
            # 60-second watchdog: if child doesn't exit, terminate it.
            self._meeting_stop_deadline = datetime.now().timestamp() + 60
            try:
                if self.meeting_proc.stdin:
                    self.meeting_proc.stdin.write("\n")
                    self.meeting_proc.stdin.flush()
            except Exception:
                try:
                    self.meeting_proc.terminate()
                except Exception:
                    pass

    # --- 6. Data folder ---------------------------------------------------

    def _open_data_folder(self) -> None:
        data_dir = Path(os.getenv("DATA_DIR", "./data")).resolve()
        data_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(data_dir))
        except AttributeError:
            # non-Windows fallback
            subprocess.Popen(["xdg-open", str(data_dir)])

    # --- Lifecycle --------------------------------------------------------

    def _minimize(self) -> None:
        self.root.overrideredirect(False)
        self.root.iconify()
        # Restore borderless state when window is restored from taskbar
        self.root.bind("<Map>", lambda e: self.root.overrideredirect(True))
        

    def _on_close(self) -> None:
        for proc, name in (
            (self.meeting_proc, "meeting"),
            (self.widget_proc, "widget"),
        ):
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                    self._log(f"[{name}] Terminated on close.", "dim")
                except Exception:
                    pass
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


if __name__ == "__main__":
    app = LocalAssistantDashboard()
    app.run()
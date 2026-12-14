import os
import queue
import subprocess
import sys
import threading
import ctypes
import tkinter as tk
import tkinter.font as tkfont
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, simpledialog
from typing import List, Optional

import numpy as np
import psutil
from dotenv import load_dotenv

from src.core.audio_capture import LocalVoiceTranscriber, SAMPLE_RATE
from src.core.llm_client import LocalLLMClient
from src.workflows.excel_to_jira import process_sheet
from src.workflows.rephraser import TONE_PROMPTS, rephrase_text
from src.workflows.todo_manager import (
    add_tasks_from_prompt, get_todos_path, load_todos, save_todos, toggle_task
)

try:
    import sounddevice as sd
except ImportError:
    sd = None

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

# --- Theme ---
PALETTE = {
    "bg": "#0b0f19", "header_bg": "#13172a", "surface": "#13172a",
    "card": "#1e2235", "card_hover": "#262b42", "card_border": "#2a2f4c",
    "btn_ghost": "#2a2f4c", "btn_ghost_hover": "#3b4264",
    "text": "#cdd6f4", "text_bright": "#ffffff", "text_muted": "#a6adc8",
    "text_dim": "#7f849c", "text_faint": "#585b70",
    "accent": "#89b4fa", "accent_2": "#cba6f7", "success": "#a6e3a1",
    "warning": "#f9e2af", "danger": "#f38ba8", "info": "#94e2d5",
    "console_bg": "#0b0f19", "console_fg": "#cdd6f4",
    "btn": "#2a2f4c", "btn_hover": "#3b4264", "accent_hover": "#3b4264",
}

CARD_ACCENTS = {
    "todo": "#74c7ec", "rephrase": "#cba6f7", "jira": "#a6e3a1",
    "voice": "#f9e2af", "meeting": "#fab387", "data": "#94e2d5",
}

LOG_COLORS = {
    "info": PALETTE["text"], "ok": PALETTE["success"], "warn": PALETTE["warning"],
    "err": PALETTE["danger"], "dim": PALETTE["text_dim"],
}

def pick_ui_font(root: tk.Tk) -> str:
    available = {f.lower(): f for f in tkfont.families(root)}
    for candidate in ("segoe ui variable", "posterama", "bahnschrift", "segoe ui"):
        if candidate in available:
            return available[candidate]
    return "Segoe UI"

def parse_task_date(created_at: str) -> str:
    raw = (created_at or "").strip().split(" ")[0]
    for fmt in ("%d-%m-%Y", "%Y-%m-%d"):
        try: return datetime.strptime(raw, fmt).strftime("%d-%m-%Y")
        except ValueError: continue
    return datetime.now().strftime("%d-%m-%Y")

class LocalAssistantDashboard:
    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.title("Local Assistant — Workspace")
        self.root.overrideredirect(True) 
        self.root.configure(bg=PALETTE["bg"])

        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        width = screen_w // 2
        height = screen_h - 80
        x = screen_w - width
        y = 0
        self.root.geometry(f"{width}x{height}+{x}+{y}")

        self.font_family = pick_ui_font(self.root)
        self.python_exe = sys.executable

        # States
        self.log_queue: queue.Queue = queue.Queue()
        self._nvml_handle = None
        self._nvml_failed = False
        self.is_recording_note = False
        self._note_chunks = []
        self._transcriber = None

        # To-Do State
        self.selected_date = datetime.now()
        self.filter_by_date = True
        self.is_recording = False
        self._audio_chunks = []
        self._audio_stream = None

        # Tab Frames
        self._tab_frames = {}

        self._build_ui()
        self._check_ollama_status()
        self._poll_processes_and_logs()
        self._refresh_todos(force=True)
        self._poll_file_changes()
        
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self) -> None:
        # 1. Custom Title Bar
        header = tk.Frame(self.root, bg=PALETTE["header_bg"], height=50)
        header.pack(fill=tk.X)
        header.pack_propagate(False)
        
        def _start_drag(e): self._drag_x, self._drag_y = e.x, e.y
        def _on_drag(e):
            self.root.geometry(f"+{self.root.winfo_x() + (e.x - self._drag_x)}+{self.root.winfo_y() + (e.y - self._drag_y)}")
            
        header.bind("<ButtonPress-1>", _start_drag)
        header.bind("<B1-Motion>", _on_drag)

        tk.Button(header, text="✕", bg=PALETTE["header_bg"], fg=PALETTE["text_muted"], activebackground=PALETTE["danger"], activeforeground="white", bd=0, padx=16, font=("Segoe UI", 10), command=self._on_close, cursor="hand2").pack(side=tk.RIGHT, fill=tk.Y)
        tk.Button(header, text="—", bg=PALETTE["header_bg"], fg=PALETTE["text_muted"], activebackground=PALETTE["btn_ghost_hover"], activeforeground="white", bd=0, padx=16, font=("Segoe UI", 10), command=self._minimize, cursor="hand2").pack(side=tk.RIGHT, fill=tk.Y)

        title_frame = tk.Frame(header, bg=PALETTE["header_bg"])
        title_frame.pack(side=tk.LEFT, padx=20)
        title_frame.bind("<ButtonPress-1>", _start_drag)
        title_frame.bind("<B1-Motion>", _on_drag)
        
        tk.Label(title_frame, text="✦", bg=PALETTE["header_bg"], fg=PALETTE["accent"], font=(self.font_family, 14)).pack(side=tk.LEFT)
        tk.Label(title_frame, text=" LOCAL ASSISTANT", bg=PALETTE["header_bg"], fg=PALETTE["text_bright"], font=(self.font_family, 12, "bold")).pack(side=tk.LEFT)
        tk.Label(title_frame, text="// COMMAND CENTER", bg=PALETTE["header_bg"], fg=PALETTE["text_dim"], font=(self.font_family, 10)).pack(side=tk.LEFT, padx=(8, 0))

        self.llm_status_lbl = tk.Label(header, text="● Checking…", bg=PALETTE["header_bg"], fg=PALETTE["warning"], font=(self.font_family, 9, "bold"), cursor="hand2")
        self.llm_status_lbl.pack(side=tk.RIGHT, padx=20)
        self.llm_status_lbl.bind("<Button-1>", lambda _e: self._check_ollama_status())

        # 2. Resource Bar
        stats_bar = tk.Frame(self.root, bg=PALETTE["bg"])
        stats_bar.pack(fill=tk.X, padx=16, pady=(8, 0))
        
        def create_meter(parent, label):
            f = tk.Frame(parent, bg=PALETTE["card"], padx=12, pady=6, highlightthickness=1, highlightbackground=PALETTE["card_border"])
            f.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
            lbl = tk.Label(f, text=label, bg=PALETTE["card"], fg=PALETTE["text_dim"], font=(self.font_family, 8, "bold"))
            lbl.pack(side=tk.LEFT)
            canvas = tk.Canvas(f, bg=PALETTE["card"], height=4, highlightthickness=0)
            canvas.pack(side=tk.RIGHT, fill=tk.X, expand=True, padx=(8, 0))
            return lbl, canvas

        self.cpu_lbl, self.cpu_bar = create_meter(stats_bar, "CPU")
        self.ram_lbl, self.ram_bar = create_meter(stats_bar, "RAM")
        self.gpu_lbl, self.gpu_bar = create_meter(stats_bar, "GPU")
        
        for widget in stats_bar.winfo_children():
            if widget.winfo_children()[0].cget("text") == "GPU":
                widget.pack_configure(padx=(0, 0))

        # 3. Main Split Area
        main_pane = tk.Frame(self.root, bg=PALETTE["bg"])
        main_pane.pack(fill=tk.BOTH, expand=True, padx=16, pady=16)

        # --- LEFT PANE: To-Do ---
        left_pane = tk.Frame(main_pane, bg=PALETTE["bg"], width=320)
        left_pane.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 16))
        left_pane.pack_propagate(False)

        todo_header = tk.Frame(left_pane, bg=PALETTE["bg"])
        todo_header.pack(fill=tk.X, pady=(0, 8))
        
        self.todo_title_lbl = tk.Label(todo_header, text="TO-DO TASKS [Pending: 0]", bg=PALETTE["bg"], fg=PALETTE["text_bright"], font=(self.font_family, 10, "bold"))
        self.todo_title_lbl.pack(side=tk.LEFT)
        
        self.toggle_done_btn = tk.Button(todo_header, text="Hide Done", bg=PALETTE["btn"], fg=PALETTE["text"], bd=0, font=(self.font_family, 8), command=self._toggle_hide_completed, cursor="hand2")
        self.toggle_done_btn.pack(side=tk.RIGHT)

        nav_frame = tk.Frame(left_pane, bg=PALETTE["surface"], pady=4)
        nav_frame.pack(fill=tk.X, pady=(0, 8))
        
        tk.Button(nav_frame, text="◀", bg=PALETTE["btn"], fg=PALETTE["text"], bd=0, command=lambda: self._shift_date(-1), cursor="hand2").pack(side=tk.LEFT, padx=4)
        self.date_lbl = tk.Label(nav_frame, text=self.selected_date.strftime("%d-%m-%Y") + " (Today)", bg=PALETTE["surface"], fg=PALETTE["accent"], font=(self.font_family, 9, "bold"), cursor="hand2")
        self.date_lbl.pack(side=tk.LEFT, expand=True)
        self.date_lbl.bind("<Button-1>", lambda _: self._toggle_date_filter_mode())
        tk.Button(nav_frame, text="▶", bg=PALETTE["btn"], fg=PALETTE["text"], bd=0, command=lambda: self._shift_date(1), cursor="hand2").pack(side=tk.RIGHT, padx=4)

        add_frame = tk.Frame(left_pane, bg=PALETTE["bg"])
        add_frame.pack(fill=tk.X, pady=(0, 8))

        self.quick_entry = tk.Entry(add_frame, bg=PALETTE["surface"], fg=PALETTE["text_faint"], insertbackground=PALETTE["text"], bd=0, highlightthickness=1, highlightbackground=PALETTE["surface"], highlightcolor=PALETTE["accent"], font=(self.font_family, 9, "italic"))
        self.quick_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=6, padx=(0, 6))
        self.quick_entry.bind("<Return>", lambda _: self._handle_quick_add())
        
        self._placeholder = "Type your task here . . ."
        self._placeholder_active = True
        self.quick_entry.insert(0, self._placeholder)
        self.quick_entry.bind("<FocusIn>", self._on_entry_focus_in)
        self.quick_entry.bind("<FocusOut>", self._on_entry_focus_out)

        self.mic_btn = tk.Button(add_frame, text="🎤", bg=PALETTE["accent"], fg=PALETTE["header_bg"], bd=0, width=3, font=("Segoe UI Symbol", 10), command=self._toggle_voice_record, cursor="hand2")
        self.mic_btn.pack(side=tk.RIGHT, padx=(0, 6))
        tk.Button(add_frame, text="➕", bg=PALETTE["accent"], fg=PALETTE["header_bg"], bd=0, width=3, font=("Segoe UI Symbol", 10, "bold"), command=self._handle_quick_add, cursor="hand2").pack(side=tk.RIGHT)

        container = tk.Frame(left_pane, bg=PALETTE["bg"])
        container.pack(fill=tk.BOTH, expand=True)
        self.canvas = tk.Canvas(container, bg=PALETTE["bg"], highlightthickness=0)
        self.scrollbar = tk.Scrollbar(container, orient="vertical", command=self.canvas.yview)
        self.todo_container = tk.Frame(self.canvas, bg=PALETTE["bg"])
        self.todo_container.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas_window = self.canvas.create_window((0, 0), window=self.todo_container, anchor="nw")
        self.canvas.bind("<Configure>", self._on_canvas_resize)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.root.bind_all("<MouseWheel>", self._on_mousewheel)

        # --- RIGHT PANE: Tools & Terminal ---
        right_pane = tk.Frame(main_pane, bg=PALETTE["bg"])
        right_pane.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        nav_frame = tk.Frame(right_pane, bg=PALETTE["bg"])
        nav_frame.pack(fill=tk.X, pady=(0, 12))
        
        self.active_tab = None
        self.tabs = {}
        
        def switch_tab(name):
            for t_name, t_btn in self.tabs.items():
                t_btn.config(bg=PALETTE["btn_ghost"] if t_name != name else PALETTE["card"], fg=PALETTE["text_dim"] if t_name != name else PALETTE["text_bright"])
            self._show_tool_view(name)

        for name in ["Rephraser", "Excel → Jira", "Voice Notes", "Live Meeting", "Data Folder"]:
            btn = tk.Button(nav_frame, text=name, bg=PALETTE["btn_ghost"], fg=PALETTE["text_dim"], bd=0, padx=12, pady=6, font=(self.font_family, 9, "bold"), cursor="hand2", command=lambda n=name: switch_tab(n))
            btn.pack(side=tk.LEFT, padx=(0, 8))
            self.tabs[name] = btn

        self.tool_content = tk.Frame(right_pane, bg=PALETTE["card"], highlightthickness=1, highlightbackground=PALETTE["card_border"])
        self.tool_content.pack(fill=tk.BOTH, expand=True, pady=(0, 12))

        for name in ["Rephraser", "Excel → Jira", "Voice Notes", "Live Meeting", "Data Folder"]:
            frame = tk.Frame(self.tool_content, bg=PALETTE["card"])
            self._tab_frames[name] = frame
            self._build_tab_contents(frame, name)

        term_card = tk.Frame(right_pane, bg=PALETTE["card"], highlightthickness=1, highlightbackground=PALETTE["card_border"])
        term_card.pack(fill=tk.BOTH, expand=True)
        
        term_header = tk.Frame(term_card, bg=PALETTE["card"])
        term_header.pack(fill=tk.X, padx=8, pady=4)
        tk.Label(term_header, text="SYSTEM OUTPUT", bg=PALETTE["card"], fg=PALETTE["text_dim"], font=(self.font_family, 8, "bold")).pack(side=tk.LEFT)
        tk.Button(term_header, text="Clear", bg=PALETTE["card"], fg=PALETTE["text_dim"], bd=0, font=(self.font_family, 8), command=self._clear_console, cursor="hand2").pack(side=tk.RIGHT)

        self.console = scrolledtext.ScrolledText(term_card, bg=PALETTE["console_bg"], fg=PALETTE["console_fg"], font=("Consolas", 9), bd=0, padx=8, pady=8, state=tk.DISABLED, wrap=tk.WORD)
        self.console.pack(fill=tk.BOTH, expand=True, padx=2, pady=2)
        for level, color in LOG_COLORS.items():
            self.console.tag_config(level, foreground=color)
            
        self._log("Workspace ready.", "dim")
        switch_tab("Rephraser")

    def _show_tool_view(self, tool_name: str) -> None:
        for frame in self._tab_frames.values():
            frame.pack_forget()
        self._tab_frames[tool_name].pack(fill=tk.BOTH, expand=True)

    def _build_tab_contents(self, frame: tk.Frame, tool_name: str) -> None:
        if tool_name == "Rephraser":
            top = tk.Frame(frame, bg=PALETTE["card"])
            top.pack(fill=tk.X, padx=12, pady=12)
            tk.Label(top, text="Tone:", bg=PALETTE["card"], fg=PALETTE["text_muted"], font=(self.font_family, 9)).pack(side=tk.LEFT)
            
            self.tone_var = tk.StringVar(value="professional")
            tone_menu = tk.OptionMenu(top, self.tone_var, *TONE_PROMPTS.keys())
            tone_menu.config(bg=PALETTE["btn_ghost"], fg=PALETTE["text"], bd=0, highlightthickness=0, font=(self.font_family, 9))
            tone_menu.pack(side=tk.LEFT, padx=8)
            
            tk.Button(top, text="Rephrase", bg=PALETTE["accent_2"], fg=PALETTE["bg"], bd=0, padx=12, pady=4, font=(self.font_family, 9, "bold"), command=self._execute_rephrase, cursor="hand2").pack(side=tk.RIGHT)

            self.input_box = scrolledtext.ScrolledText(frame, height=4, bg=PALETTE["bg"], fg=PALETTE["text"], insertbackground=PALETTE["text"], font=(self.font_family, 10), bd=0, padx=8, pady=8, wrap=tk.WORD)
            self.input_box.pack(fill=tk.X, padx=12, pady=(0, 8))
            
            self.output_box = scrolledtext.ScrolledText(frame, height=4, bg=PALETTE["bg"], fg=PALETTE["success"], insertbackground=PALETTE["text"], font=(self.font_family, 10), bd=0, padx=8, pady=8, wrap=tk.WORD)
            self.output_box.pack(fill=tk.BOTH, expand=True, padx=12, pady=(0, 12))

        elif tool_name == "Excel → Jira":
            f = tk.Frame(frame, bg=PALETTE["card"])
            f.place(relx=0.5, rely=0.5, anchor="center")
            tk.Button(f, text="Select File & Generate Jira", bg=PALETTE["success"], fg=PALETTE["bg"], bd=0, padx=16, pady=8, font=(self.font_family, 10, "bold"), command=self._run_excel_to_jira, cursor="hand2").pack()

        elif tool_name == "Voice Notes":
            f = tk.Frame(frame, bg=PALETTE["card"])
            f.place(relx=0.5, rely=0.5, anchor="center")
            self.voice_note_btn = tk.Button(f, text="🎙 Record Voice Note", bg=PALETTE["warning"], fg=PALETTE["bg"], bd=0, padx=16, pady=8, font=(self.font_family, 10, "bold"), command=self._toggle_voice_note, cursor="hand2")
            self.voice_note_btn.pack()

        elif tool_name == "Live Meeting":
            f = tk.Frame(frame, bg=PALETTE["card"])
            f.place(relx=0.5, rely=0.5, anchor="center")
            self.meeting_btn = tk.Button(f, text="▶ Start Live Meeting", bg=CARD_ACCENTS["meeting"], fg=PALETTE["bg"], bd=0, padx=16, pady=8, font=(self.font_family, 10, "bold"), command=self._toggle_live_meeting, cursor="hand2")
            self.meeting_btn.pack()

        elif tool_name == "Data Folder":
            f = tk.Frame(frame, bg=PALETTE["card"])
            f.place(relx=0.5, rely=0.5, anchor="center")
            tk.Button(f, text="📂 Open Data Folder", bg=PALETTE["info"], fg=PALETTE["bg"], bd=0, padx=16, pady=8, font=(self.font_family, 10, "bold"), command=self._open_data_folder, cursor="hand2").pack()

    # --- To-Do Logic ---
    def _handle_quick_add(self) -> None:
        raw = self.quick_entry.get().strip()
        if not raw or self._placeholder_active: return
        self.quick_entry.delete(0, tk.END)
        self.quick_entry.config(state=tk.DISABLED)
        
        date_prefix = self.selected_date.strftime("%d-%m-%Y") if self.filter_by_date else datetime.now().strftime("%d-%m-%Y")

        def _worker():
            try:
                add_tasks_from_prompt(raw, created_date=date_prefix)
            except Exception:
                try:
                    todos = load_todos()
                    todos.append({"id": str(uuid.uuid4())[:8], "title": raw, "priority": "Medium", "due": "", "done": False, "created_at": f"{date_prefix} {datetime.now().strftime('%H:%M')}"})
                    save_todos(todos)
                except Exception: pass
            finally:
                self.root.after(0, self._on_quick_add_done)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_quick_add_done(self):
        self.quick_entry.config(state=tk.NORMAL)
        self.quick_entry.focus_set()
        self._refresh_todos(force=True)

    def _toggle_todo(self, task_id: str) -> None:
        try: toggle_task(task_id)
        except Exception: pass
        self._refresh_todos(force=True)

    def _refresh_todos(self, force=False):
        if not hasattr(self, "todo_container"): return
        for w in self.todo_container.winfo_children(): w.destroy()

        try: all_todos = load_todos()
        except Exception: all_todos = []

        target_date_str = self.selected_date.strftime("%d-%m-%Y")
        visible = [t for t in all_todos if parse_task_date(t.get("created_at", "")) == target_date_str] if self.filter_by_date else list(all_todos)
        
        pending = sum(1 for t in visible if not t.get("done", False))
        self.todo_title_lbl.config(text=f"TO-DO TASKS [Pending: {pending}]")

        if getattr(self, "hide_completed", False):
            visible = [t for t in visible if not t.get("done", False)]
            
        visible.sort(key=lambda t: (t.get("done", False), t.get("created_at", "")))

        if not visible:
            tk.Label(self.todo_container, text="No tasks.", bg=PALETTE["bg"], fg=PALETTE["text_faint"], font=(self.font_family, 9)).pack(pady=20)
            return

        current_width = max(280, self.canvas.winfo_width())
        title_wrap = max(80, current_width - 120)

        for task in visible:
            is_done = task.get("done", False)
            row = tk.Frame(self.todo_container, bg=PALETTE["card"], pady=6, padx=8)
            row.pack(fill=tk.X, pady=2)

            chk = tk.Button(row, text="☑" if is_done else "☐", bg=PALETTE["card"], fg=PALETTE["success"] if is_done else PALETTE["text"], bd=0, font=(self.font_family, 11), command=lambda tid=task["id"]: self._handle_todo_toggle(tid), cursor="hand2")
            chk.pack(side=tk.LEFT)

            text_col = tk.Frame(row, bg=PALETTE["card"])
            text_col.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4)
            
            tk.Label(text_col, text=task["title"], bg=PALETTE["card"], fg=PALETTE["text_faint"] if is_done else PALETTE["text_bright"], font=(self.font_family, 9, "overstrike" if is_done else "normal"), wraplength=title_wrap, justify=tk.LEFT, anchor="w").pack(fill=tk.X)
            
            # --- ADDED DEADLINE ---
            due = (task.get("due") or "").strip()
            if due and due.lower() not in {"not specified", "none", "n/a", "null", "unknown", "-"}:
                tk.Label(text_col, text=f"Deadline: {due}", bg=PALETTE["card"], fg=PALETTE["warning"], font=(self.font_family, 7, "bold"), anchor="w").pack(fill=tk.X, pady=(2, 0))
            # ----------------------

            tk.Label(text_col, text=task.get("created_at", ""), bg=PALETTE["card"], fg=PALETTE["text_faint"], font=(self.font_family, 7), anchor="w").pack(fill=tk.X)

            act_col = tk.Frame(row, bg=PALETTE["card"])
            act_col.pack(side=tk.RIGHT)
            
            tk.Button(act_col, text="✎", bg=PALETTE["card"], fg=PALETTE["text_faint"], activebackground=PALETTE["accent"], bd=0, font=("Segoe UI Emoji", 9), command=lambda tid=task["id"], t=task.get("title", ""): self._handle_edit(tid, t), cursor="hand2").pack(side=tk.TOP)
            tk.Button(act_col, text="🗑", bg=PALETTE["card"], fg=PALETTE["text_faint"], activebackground=PALETTE["danger"], bd=0, font=("Segoe UI Emoji", 9), command=lambda tid=task["id"], t=task.get("title", ""): self._handle_delete(tid, t), cursor="hand2").pack(side=tk.TOP)

    # --- Helpers ---
    def _set_meter(self, lbl, canvas, name, pct):
        lbl.config(text=f"{name} {pct:.0f}%")
        canvas.delete("all")
        w = canvas.winfo_width()
        if w > 10:
            color = PALETTE["danger"] if pct >= 90 else PALETTE["warning"] if pct >= 70 else PALETTE["accent"]
            canvas.create_rectangle(0, 0, (pct / 100.0) * w, 4, fill=color, outline="")

    def _sample_resources(self) -> None:
        try: self._set_meter(self.cpu_lbl, self.cpu_bar, "CPU", psutil.cpu_percent())
        except: pass
        try: self._set_meter(self.ram_lbl, self.ram_bar, "RAM", psutil.virtual_memory().percent)
        except: pass
        
        if _HAS_NVML and self._nvml_handle is None and not self._nvml_failed:
            try:
                pynvml.nvmlInit()
                self._nvml_handle = pynvml.nvmlDeviceGetHandleByIndex(0)
            except: self._nvml_failed = True
                
        if self._nvml_handle:
            try: self._set_meter(self.gpu_lbl, self.gpu_bar, "GPU", pynvml.nvmlDeviceGetUtilizationRates(self._nvml_handle).gpu)
            except: self.gpu_lbl.config(text="GPU —")
        else:
            self.gpu_lbl.config(text="GPU n/a")
            self.gpu_bar.delete("all")

        self.root.after(1500, self._sample_resources)

    def _check_ollama_status(self) -> None:
        self.llm_status_lbl.config(text="● Checking…", fg=PALETTE["warning"])
        def _w():
            try:
                c = LocalLLMClient()
                alive = c.is_alive()
                model = c.model
            except: alive, model = False, "unknown"
            self.root.after(0, lambda: self.llm_status_lbl.config(
                text=f"● Ollama ({model})" if alive else "● Ollama Offline", 
                fg=PALETTE["success"] if alive else PALETTE["danger"]
            ))
        threading.Thread(target=_w, daemon=True).start()

    def _log(self, msg: str, level: str = "info") -> None:
        self.log_queue.put((msg, level))

    def _clear_console(self) -> None:
        self.console.config(state=tk.NORMAL)
        self.console.delete("1.0", tk.END)
        self.console.config(state=tk.DISABLED)

    def _poll_processes_and_logs(self) -> None:
        while True:
            try:
                line, level = self.log_queue.get_nowait()
                self.console.config(state=tk.NORMAL)
                self.console.insert(tk.END, line + "\n", level)
                self.console.see(tk.END)
                self.console.config(state=tk.DISABLED)
            except queue.Empty:
                break

        if hasattr(self, "meeting_proc") and self.meeting_proc is not None and self.meeting_proc.poll() is not None:
            self.meeting_proc = None
            if hasattr(self, "meeting_btn"):
                self.meeting_btn.config(text="▶ Start Live Meeting", bg=CARD_ACCENTS["meeting"], state=tk.NORMAL)
            self._log("[Meeting] Session finished.", "dim")

        self.root.after(200, self._poll_processes_and_logs)

    def _execute_rephrase(self):
        src = self.input_box.get("1.0", tk.END).strip()
        if not src: return
        self.output_box.delete("1.0", tk.END)
        def _w():
            try:
                res = rephrase_text(src, tone=self.tone_var.get())
                self._log(f"[Rephraser] Success", "ok")
                self.root.after(0, lambda: self.output_box.insert("1.0", res))
            except Exception as e:
                self._log(f"[Rephraser] Error: {e}", "err")
        threading.Thread(target=_w, daemon=True).start()

    def _run_excel_to_jira(self):
        path = filedialog.askopenfilename(filetypes=[("Spreadsheets", "*.xlsx *.xls *.csv")])
        if not path: return
        self._log(f"[Jira] Processing {Path(path).name}...", "info")
        def _w():
            try:
                out = process_sheet(path, os.getenv("JIRA_EXPORT_DIR", "./data/jira_exports"))
                self._log(f"[Jira] Saved -> {out}", "ok")
                self.root.after(0, lambda: messagebox.showinfo("Done", f"Exported to {out}"))
            except Exception as e:
                self._log(f"[Jira] Error: {e}", "err")
        threading.Thread(target=_w, daemon=True).start()

    def _toggle_voice_note(self):
        if not sd: return
        if not self.is_recording_note:
            self._note_chunks = []
            self.is_recording_note = True
            def _cb(indata, frames, t, status):
                if self.is_recording_note: self._note_chunks.append(indata.copy())
            try:
                self._note_stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", callback=_cb)
                self._note_stream.start()
                self.voice_note_btn.config(text="⏹ Stop Recording", bg=PALETTE["danger"])
                self._log("[Voice] Recording...", "info")
            except Exception as e:
                self.is_recording_note = False
                self._log(f"[Voice] Mic error: {e}", "err")
        else:
            self.is_recording_note = False
            if self._note_stream is not None:
                self._note_stream.stop()
                self._note_stream.close()
                self._note_stream = None
            self.voice_note_btn.config(text="Processing...", state=tk.DISABLED)
            self._log("[Voice] Transcribing and structuring...", "info")
            chunks = list(self._note_chunks)

            def _worker():
                try:
                    if not chunks: raise ValueError("No audio captured.")
                    audio = np.concatenate(chunks, axis=0).flatten()
                    if self._transcriber is None: self._transcriber = LocalVoiceTranscriber()
                    transcript = self._transcriber.transcribe_audio(audio)
                    if not transcript: raise ValueError("No speech detected.")
                    self._log(f"[Voice] Transcript: {transcript}", "dim")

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
                    note_path = notes_dir / f"{now.strftime('%Y%m%d_%H%M%S')}_{_slugify(structured['title'])}.md"
                    
                    pts = "\n".join(f"- {p}" for p in structured.get("key_points", [])) or "- None"
                    acts = structured.get("action_items", [])
                    acts_md = "\n".join(f"- [ ] {a}" for a in acts) if acts else "- None"
                    md = (
                        f"# {structured['title']}\n\nCreated: {now.strftime('%d-%m-%Y %H:%M')}\n\n"
                        f"## Summary\n{structured['summary']}\n\n## Key Points\n{pts}\n\n"
                        f"## Action Items\n{acts_md}\n\n---\n### Raw Transcript\n> {transcript}\n"
                    )
                    note_path.write_text(md, encoding="utf-8")
                    self._log(f"[Voice] Saved -> {note_path}", "ok")

                    if acts:
                        add_tasks_from_prompt("\n".join(acts), created_date=now.strftime("%d-%m-%Y"))
                        self._log(f"[Voice] Synced {len(acts)} action item(s) to To-Do tracker.", "ok")
                        self.root.after(0, lambda: self._refresh_todos(force=True))
                        
                except Exception as exc:
                    self._log(f"[Voice] ERROR: {exc}", "err")
                finally:
                    self.root.after(0, lambda: self.voice_note_btn.config(text="🎙 Record Voice Note", bg=PALETTE["warning"], state=tk.NORMAL))

            threading.Thread(target=_worker, daemon=True).start()

    def _toggle_live_meeting(self):
        if not hasattr(self, "meeting_proc") or self.meeting_proc is None or self.meeting_proc.poll() is not None:
            self._log("=== Starting Live Meeting Minutes ===", "info")
            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            try:
                self.meeting_proc = subprocess.Popen(
                    [self.python_exe, "-u", "-m", "src.workflows.meeting_mom", "--sync-todos"],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, bufsize=1, env=env,
                )
            except Exception as exc:
                self._log(f"[Meeting] Launch failed: {exc}", "err")
                self.meeting_proc = None
                return

            if hasattr(self, "meeting_btn"):
                self.meeting_btn.config(text="⏹ Stop & Generate MoM", bg=PALETTE["danger"])

            def _reader(proc):
                if proc.stdout:
                    for line in proc.stdout:
                        stripped = line.rstrip("\r\n")
                        level = "info"
                        if "error" in stripped.lower(): level = "err"
                        elif "saved" in stripped.lower() or "done" in stripped.lower(): level = "ok"
                        self._log(stripped, level)

            threading.Thread(target=_reader, args=(self.meeting_proc,), daemon=True).start()
        else:
            self._log("[Meeting] Stopping capture & generating MoM…", "info")
            if hasattr(self, "meeting_btn"):
                self.meeting_btn.config(text="Generating MoM…", state=tk.DISABLED)
            try:
                if self.meeting_proc.stdin:
                    self.meeting_proc.stdin.write("\n")
                    self.meeting_proc.stdin.flush()
            except Exception:
                self.meeting_proc.terminate()

    def _minimize(self) -> None:
        self.root.overrideredirect(False)
        self.root.iconify()
        self.root.bind("<Map>", lambda e: self.root.overrideredirect(True))

    def _on_close(self) -> None:
        self.root.destroy()

    def _on_canvas_resize(self, event):
        self.canvas.itemconfig(self.canvas_window, width=event.width)
        self._refresh_todos(force=True)

    def _on_mousewheel(self, event):
        if not hasattr(self, "canvas"): return
        px = self.canvas.winfo_pointerx() - self.canvas.winfo_rootx()
        py = self.canvas.winfo_pointery() - self.canvas.winfo_rooty()
        if 0 <= px < self.canvas.winfo_width() and 0 <= py < self.canvas.winfo_height():
            self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

    def _toggle_hide_completed(self):
        self.hide_completed = getattr(self, "hide_completed", False)
        self.hide_completed = not self.hide_completed
        self.toggle_done_btn.config(text="Show Done" if self.hide_completed else "Hide Done")
        self._refresh_todos(force=True)

    def _shift_date(self, delta):
        self.filter_by_date = True
        self.selected_date += timedelta(days=delta)
        self._update_date_label()
        self._refresh_todos(force=True)

    def _toggle_date_filter_mode(self):
        self.filter_by_date = not self.filter_by_date
        self._update_date_label()
        self._refresh_todos(force=True)

    def _update_date_label(self):
        if self.filter_by_date:
            label = self.selected_date.strftime("%d-%m-%Y")
            if self.selected_date.date() == datetime.now().date(): label += " (Today)"
            self.date_lbl.config(text=label, fg=PALETTE["accent"])
        else:
            self.date_lbl.config(text="ALL DATES", fg=PALETTE["success"])

    def _on_entry_focus_in(self, _event=None):
        if self._placeholder_active:
            self.quick_entry.delete(0, tk.END)
            self.quick_entry.config(fg=PALETTE["text"], font=(self.font_family, 9))
            self._placeholder_active = False

    def _on_entry_focus_out(self, _event=None):
        if not self.quick_entry.get().strip():
            self._placeholder_active = True
            self.quick_entry.delete(0, tk.END)
            self.quick_entry.insert(0, self._placeholder)
            self.quick_entry.config(fg=PALETTE["text_faint"], font=(self.font_family, 9, "italic"))

    def _toggle_voice_record(self):
        if not self.is_recording:
            self._start_voice_record()
        else:
            self._stop_voice_record()

    def _start_voice_record(self):
        self._audio_chunks = []
        def _callback(indata, frames, time_info, status):
            if self.is_recording: self._audio_chunks.append(indata.copy())
        try:
            self.is_recording = True
            self._audio_stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", callback=_callback)
            self._audio_stream.start()
            self.mic_btn.config(text="⏹", bg=PALETTE["danger"])
            self.quick_entry.delete(0, tk.END)
            self.quick_entry.insert(0, "Listening...")
            self.quick_entry.config(state=tk.DISABLED)
        except Exception:
            self.is_recording = False

    def _stop_voice_record(self):
        self.is_recording = False
        if self._audio_stream:
            self._audio_stream.stop()
            self._audio_stream.close()
            self._audio_stream = None
        self.mic_btn.config(text="...", state=tk.DISABLED)
        chunks_copy = list(self._audio_chunks)
        date_prefix = self.selected_date.strftime("%d-%m-%Y") if self.filter_by_date else datetime.now().strftime("%d-%m-%Y")

        def _worker():
            try:
                if not chunks_copy: return
                audio = np.concatenate(chunks_copy, axis=0).flatten()
                if not self._transcriber: self._transcriber = LocalVoiceTranscriber()
                transcript = self._transcriber.transcribe_audio(audio)
                if transcript: add_tasks_from_prompt(transcript, created_date=date_prefix)
            finally:
                self.root.after(0, self._on_voice_done)
        threading.Thread(target=_worker, daemon=True).start()

    def _on_voice_done(self):
        self.quick_entry.config(state=tk.NORMAL)
        self.quick_entry.delete(0, tk.END)
        self.mic_btn.config(text="🎤", state=tk.NORMAL)
        self._refresh_todos(force=True)

    def _handle_delete(self, task_id, title=""):
        confirmed = messagebox.askyesno("Delete task", f"Delete?\n\n{title}", parent=self.root)
        if not confirmed: return
        try:
            todos = load_todos()
            remaining = [t for t in todos if t.get("id") != task_id]
            if len(remaining) != len(todos): save_todos(remaining)
        except Exception: pass
        self._refresh_todos(force=True)

    def _handle_edit(self, task_id, current_title=""):
        new_title = simpledialog.askstring("Edit task", "Task title:", initialvalue=current_title, parent=self.root)
        if new_title and new_title.strip():
            try:
                todos = load_todos()
                for t in todos:
                    if t.get("id") == task_id: t["title"] = new_title.strip(); break
                save_todos(todos)
            except Exception: pass
            self._refresh_todos(force=True)

    def _handle_todo_toggle(self, task_id):
        try: toggle_task(task_id)
        except Exception: pass
        self._refresh_todos(force=True)

    def _poll_file_changes(self):
        try:
            mtime = os.path.getmtime(get_todos_path())
            if mtime != getattr(self, "_last_mtime", 0):
                self._last_mtime = mtime
                self._refresh_todos(force=True)
        except OSError: pass
        try: self.root.after(1000, self._poll_file_changes)
        except tk.TclError: pass

    def _open_data_folder(self):
        data_dir = Path(os.getenv("DATA_DIR", "./data")).resolve()
        data_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(data_dir))
        except AttributeError:
            subprocess.Popen(["xdg-open", str(data_dir)])

if __name__ == "__main__":
    app = LocalAssistantDashboard()
    app._sample_resources() # Start resource polling
    app.root.mainloop()
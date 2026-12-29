import os
import queue
import subprocess
import sys
import threading
import ctypes
import tkinter as tk
import tkinter.font as tkfont
import customtkinter as ctk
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
from src.workflows.general_query import LocalChatSession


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
    "bg": "#0a0e17", "header_bg": "#111827", "surface": "#1a2235",
    "card": "#1f2a40", "card_hover": "#2a3855", "card_border": "#3b4b6b",
    "btn_ghost": "#202b4b", "btn_ghost_hover": "#303d65",
    "text": "#d8e1ff", "text_bright": "#f7f8ff", "text_muted": "#b5c2e8",
    "text_dim": "#8798c5", "text_faint": "#68799f",
    "accent": "#58d7f5", "accent_2": "#a66bff", "success": "#55e6b0",
    "warning": "#ffd27a", "danger": "#ff6f91", "info": "#61dfd2",
    "console_bg": "#090f20", "console_fg": "#d5e2ff",
    "btn": "#263456", "btn_hover": "#35466f", "accent_hover": "#7654d8",
}

CARD_ACCENTS = {
    "todo": "#42d8e8", "rephrase": "#b27aff", "jira": "#58dfad",
    "voice": "#ffd27a", "meeting": "#ff9c83", "data": "#54d9d1",
}

LOG_COLORS = {
    "info": PALETTE["text"], "ok": PALETTE["success"], "warn": PALETTE["warning"],
    "err": PALETTE["danger"], "dim": PALETTE["text_dim"],
}

# ==========================================
# UI LAYOUT SETTINGS
# ==========================================
LEFT_COL_WIDTH = 350
APP_FONT = "Poppins"

# ==========================================
# ADJUST FONT SIZES HERE
# ==========================================
FONTS = {
    "title_logo": 16, "title_main": 14, "title_sub": 11, "status": 10,
    "meter_label": 10, "panel_title": 10, "date_nav": 12, "button_text": 11,
    "tab_button": 14, "task_title": 11, "task_meta": 9, "task_icon": 16,
    "action_icon": 14, "terminal": 11, "terminal_header": 12,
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
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")
        
        ctk.set_widget_scaling(1.0)
        ctk.set_window_scaling(1.0)
        
        self.root = ctk.CTk()
        self.root.attributes("-alpha", 0.95)
        self.root.title("Local Assistant — Command Center")
        self.root.overrideredirect(True)
        self.root.configure(fg_color=PALETTE["bg"])

        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        width = max(900, LEFT_COL_WIDTH + 500) 
        height = int(screen_h * 0.75)
        x = screen_w - width
        y = 0

        self.root.geometry(f"{width}x{height}+{x}+{y}")

        self.font_family = APP_FONT
        self.python_exe = sys.executable

        self.task_font = tkfont.Font(family=self.font_family, size=FONTS["task_title"])
        self.task_font.configure(weight="normal")
        self.task_font_done = tkfont.Font(family=self.font_family, size=FONTS["task_title"], overstrike=True)

        self.log_queue: queue.Queue = queue.Queue()
        self._nvml_handle = None
        self._nvml_failed = False
        self.is_recording_note = False
        self._note_chunks = []
        self._transcriber = None

        self.selected_date = datetime.now()
        self.filter_by_date = True
        self.is_recording = False
        self._audio_chunks = []
        self._audio_stream = None
        self._tab_frames = {}

        self._build_ui()
        self._check_ollama_status()
        self._poll_processes_and_logs()
        self._refresh_todos(force=True)
        self._poll_file_changes()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self.root.after(10, lambda: self.root.geometry(f"{width}x{height}+{x}+{y}"))

        # try:
        #     import pywinstyles
        #     pywinstyles.apply_style(self.root, "acrylic")
        # except ImportError:
        #     pass

    def _build_ui(self) -> None:
        c = PALETTE
        
        # --- Header ---
        header = tk.Frame(self.root, bg=c["header_bg"], height=60)
        header.pack(fill=tk.X)
        header.pack_propagate(False)

        def start_drag(e): self._drag_x, self._drag_y = e.x, e.y
        def drag(e):
            self.root.geometry(f"+{self.root.winfo_x() + e.x - self._drag_x}+{self.root.winfo_y() + e.y - self._drag_y}")

        header.bind("<ButtonPress-1>", start_drag)
        header.bind("<B1-Motion>", drag)

        title = tk.Frame(header, bg=c["header_bg"])
        title.pack(side=tk.LEFT, padx=20)
        title.bind("<ButtonPress-1>", start_drag)
        title.bind("<B1-Motion>", drag)

        tk.Label(title, text="✦", bg=c["header_bg"], fg=c["accent"], font=(self.font_family, FONTS["title_logo"])).pack(side=tk.LEFT, padx=(0, 8))
        tk.Label(title, text="LOCAL ASSISTANT", bg=c["header_bg"], fg=c["text_bright"], font=(self.font_family, FONTS["title_main"], "bold")).pack(side=tk.LEFT)
        tk.Label(title, text="// COMMAND CENTER", bg=c["header_bg"], fg=c["text_dim"], font=(self.font_family, FONTS["title_sub"])).pack(side=tk.LEFT, padx=(10, 0))

        # Window Controls (Packed first so they are on the far right)
        ctk.CTkButton(header, text="✕", width=40, height=36, corner_radius=8, fg_color="transparent", hover_color="#512b46", text_color=c["text_muted"], font=(self.font_family, 14), command=self._on_close).pack(side=tk.RIGHT, padx=(0, 10))
        ctk.CTkButton(header, text="—", width=40, height=36, corner_radius=8, fg_color="transparent", hover_color=c["btn_ghost_hover"], text_color=c["text_muted"], font=(self.font_family, 14), command=self._minimize).pack(side=tk.RIGHT)

        # Ollama Status
        self.llm_status_lbl = tk.Label(header, text="● Checking…", bg=c["header_bg"], fg=c["warning"], font=(self.font_family, FONTS["status"], "bold"), cursor="hand2")
        self.llm_status_lbl.pack(side=tk.RIGHT, padx=(0, 15))
        self.llm_status_lbl.bind("<Button-1>", lambda _e: self._check_ollama_status())

        # --- Settings Bar (Above Resources) ---
        settings_bar = tk.Frame(self.root, bg=c["bg"])
        # settings_bar.pack(fill=tk.X, padx=16, pady=(10, 0))
        settings_bar.pack(fill=tk.X, padx=18, pady=(8, 10))

        # 1. LLM Model
        tk.Label(settings_bar, text="LLM:", bg=c["bg"], fg=c["text_dim"], font=(self.font_family, FONTS["meter_label"], "bold")).pack(side=tk.LEFT, padx=(0, 4))
        self.model_var = tk.StringVar(value=os.getenv("LLM_MODEL", "qwen3:4b"))
        self.model_menu = ctk.CTkOptionMenu(
            settings_bar, 
            variable=self.model_var, 
            values=["qwen3:4b", "qwen3:8b", "qwen3.5:9b", "qwen2.5:3b"], 
            command=self._on_model_change,
            height=36, 
            corner_radius=8,           # <--- Rounded Corners
            fg_color=c["btn_ghost"], 
            button_color=c["btn_ghost"], 
            button_hover_color=c["btn_ghost_hover"], 
            text_color=c["text"], 
            dropdown_fg_color=c["card"], 
            dropdown_hover_color=c["card_hover"], 
            font=(self.font_family, 12, "bold"),
            dropdown_font=(self.font_family, 10)
        )
        # self.model_menu.pack(side=tk.LEFT, padx=(0, 16))
        self.model_menu.pack(side=tk.LEFT, padx=(0, 16), pady=2)

        # 2. Think Mode
        self.think_enabled = os.getenv("LLM_THINK", "false").strip().lower() in ("1", "true", "yes", "on")
        self.think_btn = ctk.CTkButton(
            settings_bar,
            text="Think: ON" if self.think_enabled else "Think: OFF",
            height=36,
            corner_radius=8,
            fg_color=c["success"] if self.think_enabled else c["btn_ghost"],
            text_color=c["bg"] if self.think_enabled else c["text"],
            hover_color=c["btn_ghost_hover"],
            font=(self.font_family, 12, "bold"),
            command=self._toggle_think_mode,
            cursor="hand2",
            border_width=0
        )
        # self.think_btn.pack(side=tk.LEFT, padx=(0, 16))
        self.think_btn.pack(side=tk.LEFT, padx=(0, 16), pady=2)

        # 3. Whisper Model
        tk.Label(settings_bar, text="Whisper:", bg=c["bg"], fg=c["text_dim"], font=(self.font_family, FONTS["meter_label"], "bold")).pack(side=tk.LEFT, padx=(0, 4))
        self.whisper_var = tk.StringVar(value=os.getenv("WHISPER_MODEL", "small"))
        self.whisper_menu = ctk.CTkOptionMenu(
            settings_bar, 
            variable=self.whisper_var, 
            values=["small", "medium", "large-v3-turbo"], 
            command=self._on_whisper_change,
            height=36, 
            corner_radius=8,           # <--- Rounded Corners
            fg_color=c["btn_ghost"], 
            button_color=c["btn_ghost"], 
            button_hover_color=c["btn_ghost_hover"], 
            text_color=c["warning"], 
            dropdown_fg_color=c["card"], 
            dropdown_hover_color=c["card_hover"], 
            font=(self.font_family, 12, "bold"),
            dropdown_font=(self.font_family, 10)
        )
        # self.whisper_menu.pack(side=tk.LEFT)
        self.whisper_menu.pack(side=tk.LEFT, padx=(0, 8), pady=2)

        # 4. Whisper Hardware Target (Device)
        self.whisper_dev_var = tk.StringVar(value=os.getenv("WHISPER_DEVICE", "CPU").upper())
        self.whisper_dev_menu = ctk.CTkOptionMenu(
            settings_bar, 
            variable=self.whisper_dev_var, 
            values=["CPU", "NPU", "GPU"], 
            command=self._on_whisper_dev_change,
            height=36, 
            corner_radius=8,           # <--- Rounded Corners
            fg_color=c["btn_ghost"], 
            button_color=c["btn_ghost"], 
            button_hover_color=c["btn_ghost_hover"], 
            text_color=c["info"], 
            dropdown_fg_color=c["card"], 
            dropdown_hover_color=c["card_hover"], 
            font=(self.font_family, 12, "bold"),
            dropdown_font=(self.font_family, 10)
        )
        self.whisper_dev_menu.pack(side=tk.LEFT, padx=(6, 0), pady=2)

        

        # --- Resource Meters ---
        stats = tk.Frame(self.root, bg=c["bg"])
        stats.pack(fill=tk.X, padx=16, pady=(8, 0))
        
        stats.columnconfigure(0, weight=1, uniform="meter")
        stats.columnconfigure(1, weight=1, uniform="meter")
        stats.columnconfigure(2, weight=1, uniform="meter")

        def meter(parent, name, col, icon=""):
            panel = ctk.CTkFrame(parent, fg_color=c["card"], corner_radius=10, border_width=1, border_color=c["card_border"])
            panel.grid(row=0, column=col, sticky="ew", padx=(0 if col == 0 else 6, 0 if col == 2 else 6))
            display_name = f"{icon}  {name}" if icon else name
            lbl = tk.Label(panel, text=display_name, bg=c["card"], fg=c["text_muted"], font=(self.font_family, FONTS["meter_label"], "bold"))
            lbl.pack(side=tk.LEFT, padx=(10, 6), pady=8)
            bar = tk.Canvas(panel, bg=c["btn_ghost"], height=6, highlightthickness=0, bd=0)
            bar.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 10), pady=8)
            return lbl, bar

        self.cpu_lbl, self.cpu_bar = meter(stats, "CPU", 0, icon="⚙️")
        self.ram_lbl, self.ram_bar = meter(stats, "RAM", 1, icon="💾")
        self.gpu_lbl, self.gpu_bar = meter(stats, "GPU", 2, icon="🖥️")

        # --- Main Split ---
        main = tk.Frame(self.root, bg=c["bg"])
        main.pack(fill=tk.BOTH, expand=True, padx=16, pady=16)
        
        main.columnconfigure(0, weight=0)
        main.columnconfigure(1, weight=1)
        main.rowconfigure(0, weight=1)
        
        # --- LEFT: To-Do ---
        left = ctk.CTkFrame(main, fg_color=c["card"], corner_radius=16, border_width=1, border_color=c["card_border"])
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 16))
        left.grid_propagate(False) 
        left_inner = tk.Frame(left, bg=c["card"])
        left_inner.pack(fill=tk.BOTH, expand=True, padx=12, pady=12)

        todo_head = tk.Frame(left_inner, bg=c["card"])
        todo_head.pack(fill=tk.X, pady=(0, 10))
        self.todo_title_lbl = tk.Label(todo_head, text="TO-DO TASKS [Pending: 0]", bg=c["card"], fg=c["text_bright"], font=(self.font_family, FONTS["panel_title"], "bold"))
        self.todo_title_lbl.pack(side=tk.LEFT)
        
        self.toggle_done_btn = ctk.CTkButton(todo_head, text="Hide Done", width=80, height=28, corner_radius=8, fg_color=c["btn_ghost"], hover_color=c["btn_ghost_hover"], text_color=c["text"], font=(self.font_family, FONTS["button_text"]), command=self._toggle_hide_completed)
        self.toggle_done_btn.pack(side=tk.RIGHT)

        datebar = ctk.CTkFrame(left_inner, fg_color=c["surface"], corner_radius=10)
        datebar.pack(fill=tk.X, pady=(0, 10))
        ctk.CTkButton(datebar, text="◀", width=30, height=30, corner_radius=6, fg_color=c["btn_ghost"], hover_color=c["btn_ghost_hover"], command=lambda: self._shift_date(-1)).pack(side=tk.LEFT, padx=5, pady=5)
        self.date_lbl = tk.Label(datebar, text=self.selected_date.strftime("%d-%m-%Y") + " (Today)", bg=c["surface"], fg=c["accent"], font=(self.font_family, FONTS["date_nav"], "bold"), cursor="hand2")
        self.date_lbl.pack(side=tk.LEFT, expand=True)
        self.date_lbl.bind("<Button-1>", lambda _e: self._toggle_date_filter_mode())
        ctk.CTkButton(datebar, text="▶", width=30, height=30, corner_radius=6, fg_color=c["btn_ghost"], hover_color=c["btn_ghost_hover"], command=lambda: self._shift_date(1)).pack(side=tk.RIGHT, padx=5, pady=5)

        add = tk.Frame(left_inner, bg=c["card"])
        add.pack(fill=tk.X, pady=(0, 10))
        self._placeholder = "Type your task here . . ."
        self._placeholder_active = True
        self.quick_entry = ctk.CTkEntry(add, height=36, corner_radius=8, fg_color=c["console_bg"], border_color=c["card_border"], text_color=c["text_faint"], font=(self.font_family, FONTS["button_text"], "italic"))
        self.quick_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self.quick_entry.insert(0, self._placeholder)
        self.quick_entry.bind("<Return>", lambda _e: self._handle_quick_add())
        self.quick_entry.bind("<FocusIn>", self._on_entry_focus_in)
        self.quick_entry.bind("<FocusOut>", self._on_entry_focus_out)
        
        ctk.CTkButton(add, text="➕", width=36, height=36, corner_radius=8, fg_color=c["accent"], hover_color="#36b8d7", text_color="#071426", font=("Segoe UI Symbol", 12, "bold"), command=self._handle_quick_add).pack(side=tk.RIGHT, padx=(0, 6))
        self.mic_btn = ctk.CTkButton(add, text="🎤", width=36, height=36, corner_radius=8, fg_color=c["btn_ghost"], hover_color=c["btn_ghost_hover"], text_color=c["text"], font=("Segoe UI Symbol", 12), command=self._toggle_voice_record)
        self.mic_btn.pack(side=tk.RIGHT)

        self.todo_container = ctk.CTkScrollableFrame(
            left_inner, 
            fg_color="transparent", 
            corner_radius=8, 
            scrollbar_button_color=c["btn_ghost"], 
            scrollbar_button_hover_color=c["accent_2"],
            width=LEFT_COL_WIDTH - 36
        )
        self.todo_container.pack(fill=tk.BOTH, expand=True)

        # --- RIGHT: Tools ---
        right = tk.Frame(main, bg=c["bg"])
        right.grid(row=0, column=1, sticky="nsew")

        nav = tk.Frame(right, bg=c["bg"])
        nav.pack(fill=tk.X, pady=(0, 10))

        nav.columnconfigure(0, weight=1, uniform="tab")
        nav.columnconfigure(1, weight=1, uniform="tab")
        nav.columnconfigure(2, weight=1, uniform="tab")

        self.tabs = {}
        self.active_tab = None

        def switch_tab(name):
            for tab_name, button in self.tabs.items():
                active = tab_name == name
                button.configure(
                    fg_color=c["accent_2"] if active else c["btn_ghost"],
                    text_color="#ffffff" if active else c["text_dim"],
                )
            self._show_tool_view(name)

        tabs_list = [
            "Rephraser",
            "Excel → Jira",
            "Voice Notes",
            "Live Meeting",
            "GENERAL QUERY/CHAT",
            "Data Folder",
        ]

        for i, name in enumerate(tabs_list):
            display_names = {
                "GENERAL QUERY/CHAT": "General Chat",
                "Data Folder": "📁 Folder",
            }
            display_name = display_names.get(name, name)

            # General Chat is an inline tool tab, like Rephraser.
            command = lambda n=name: switch_tab(n)
            btn = ctk.CTkButton(
                nav,
                text=display_name,
                width=0,
                height=38,
                corner_radius=9,
                fg_color=c["btn_ghost"],
                hover_color=c["btn_ghost_hover"],
                text_color=c["text_dim"],
                font=(self.font_family, FONTS["tab_button"], "bold"),
                command=command,
            )

            row = i // 3
            col = i % 3
            btn.grid(
                row=row,
                column=col,
                sticky="ew",
                pady=(0, 6),
                padx=(0 if col == 0 else 4, 0 if col == 2 else 4),
            )
            self.tabs[name] = btn

        self.tool_content = ctk.CTkFrame(
            right,
            fg_color=c["card"],
            corner_radius=12,
            border_width=1,
            border_color=c["card_border"],
            height=320,
        )
        self.tool_content.pack(fill=tk.BOTH, expand=True, pady=(0, 10))
        # Keep the workspace panel from collapsing when a page contains only
        # a centered action button (Excel, Voice Notes, Meeting, Folder).
        self.tool_content.pack_propagate(False)
        self._tab_frames = {}
        for name in ["Rephraser", "Excel → Jira", "Voice Notes", "Live Meeting", "GENERAL QUERY/CHAT", "Data Folder"]:
            frame = tk.Frame(self.tool_content, bg=c["card"])
            self._tab_frames[name] = frame
            self._build_tab_contents(frame, name)

        terminal = ctk.CTkFrame(right, fg_color=c["card"], corner_radius=12, border_width=1, border_color=c["card_border"])
        terminal.pack(fill=tk.BOTH, expand=True)
        term_head = tk.Frame(terminal, bg=c["card"])
        term_head.pack(fill=tk.X, padx=12, pady=8)
        tk.Label(term_head, text="⌁ SYSTEM OUTPUT", bg=c["card"], fg=c["text_bright"], font=(self.font_family, FONTS["terminal_header"], "bold")).pack(side=tk.LEFT)
        ctk.CTkButton(term_head, text="Clear", width=60, height=24, corner_radius=6, fg_color=c["btn_ghost"], hover_color=c["btn_ghost_hover"], text_color=c["text_muted"], font=(self.font_family, FONTS["button_text"]), command=self._clear_console).pack(side=tk.RIGHT)
        
        self.console = scrolledtext.ScrolledText(terminal, bg="#1a2235", fg=c["console_fg"], 
                                                 insertbackground=c["accent"], font=(APP_FONT, FONTS["terminal"]), 
                                                 bd=0, padx=10, pady=10, state=tk.DISABLED, wrap=tk.WORD, highlightthickness=1, 
                                                 highlightbackground=c["card_border"])
        self.console.pack(fill=tk.BOTH, expand=True, padx=6, pady=(0, 6))
        for level, color in LOG_COLORS.items():
            self.console.tag_config(level, foreground=color)

        self._log("Workspace ready.", "dim")
        switch_tab("Rephraser")

    def _set_env_var(self, key: str, value: str) -> None:
        os.environ[key] = value
        env_path = Path(".env")
        if env_path.exists():
            lines = env_path.read_text(encoding="utf-8").splitlines()
            updated = False
            for i, line in enumerate(lines):
                if line.strip().startswith(f"{key}="):
                    lines[i] = f"{key}={value}"
                    updated = True
                    break
            if not updated:
                lines.append(f"{key}={value}")
            env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def _on_model_change(self, selected_model: str) -> None:
        self._set_env_var("LLM_MODEL", selected_model)
        self._check_ollama_status()
        self._log(f"[Model] Switched active LLM to '{selected_model}'.", "ok")

    def _toggle_think_mode(self) -> None:
        self.think_enabled = not self.think_enabled
        self.think_btn.configure(
            text="Think: ON" if self.think_enabled else "Think: OFF",
            fg_color=(
                PALETTE["success"]
                if self.think_enabled
                else PALETTE["btn_ghost"]
            ),
            text_color=(
                PALETTE["bg"]
                if self.think_enabled
                else PALETTE["text"]
            ),
            hover_color=(
                "#3acb9a"
                if self.think_enabled
                else PALETTE["btn_ghost_hover"]
            ),
        )
        self._set_env_var("LLM_THINK", "true" if self.think_enabled else "false")
        self._log(f"[Think] Mode {'enabled' if self.think_enabled else 'disabled'}.", "ok")

    def _on_whisper_change(self, selected_whisper: str) -> None:
        self._set_env_var("WHISPER_MODEL", selected_whisper)
        self._log(f"[Whisper] Switched active speech model to '{selected_whisper}'.", "ok")

    def _on_whisper_dev_change(self, selected_device: str) -> None:
        self._set_env_var("WHISPER_DEVICE", selected_device.lower())
        # self._set_env_var("WHISPER_DEVICE", selected_dev)
        self._log(f"[Whisper] Switched speech hardware target to '{selected_device}'.", "ok")

    def _show_tool_view(self, tool_name: str) -> None:
        for frame in self._tab_frames.values():
            frame.pack_forget()
        self._tab_frames[tool_name].pack(fill=tk.BOTH, expand=True)

    def _build_tab_contents(self, frame: tk.Frame, tool_name: str) -> None:
        c = PALETTE
        if tool_name == "Rephraser":
            top = tk.Frame(frame, bg=c["card"])
            top.pack(fill=tk.X, padx=14, pady=12)
            tk.Label(top, text="Tone", bg=c["card"], fg=c["text_muted"], font=(self.font_family, FONTS["button_text"])).pack(side=tk.LEFT, padx=(0, 8))
            self.tone_var = tk.StringVar(value="professional")
            self.tone_menu = ctk.CTkOptionMenu(top, variable=self.tone_var, values=list(TONE_PROMPTS.keys()), height=32, corner_radius=8, fg_color=c["btn_ghost"], button_color=c["btn_ghost"], button_hover_color=c["btn_ghost_hover"], text_color=c["text"], dropdown_fg_color=c["surface"], dropdown_hover_color=c["card_hover"], font=(self.font_family, FONTS["button_text"]))
            self.tone_menu.pack(side=tk.LEFT)
            ctk.CTkButton(top, text="✦ Rephrase", height=34, corner_radius=8, fg_color=c["accent_2"], hover_color="#8c54e6", text_color="#100d20", font=(self.font_family, FONTS["button_text"], "bold"), command=self._execute_rephrase).pack(side=tk.RIGHT)

            self.input_box = ctk.CTkTextbox(frame, height=100, corner_radius=10, fg_color=c["console_bg"], border_width=1, border_color=c["card_border"], text_color=c["text"], font=(self.font_family, FONTS["button_text"]), wrap="word")
            self.input_box.pack(fill=tk.X, padx=12, pady=(0, 8))
            self.output_box = ctk.CTkTextbox(frame, corner_radius=10, fg_color=c["console_bg"], border_width=1, border_color=c["card_border"], text_color=c["success"], font=(self.font_family, FONTS["button_text"]), wrap="word")
            self.output_box.pack(fill=tk.BOTH, expand=True, padx=12, pady=(0, 12))

        elif tool_name == "Excel → Jira":
            f = tk.Frame(frame, bg=c["card"])
            # f.pack(fill=tk.BOTH, expand=True)
            f.place(relx=0.5, rely=0.5, anchor="center")
            ctk.CTkButton(f, text="▣ Select File & Generate Jira", height=40, corner_radius=20, fg_color=c["success"], hover_color="#36c995", text_color="#071a1a", font=(self.font_family, FONTS["button_text"], "bold"), command=self._run_excel_to_jira).pack()

        elif tool_name == "Voice Notes":
            f = tk.Frame(frame, bg=c["card"])
            # f.pack(fill=tk.BOTH, expand=True)
            f.place(relx=0.5, rely=0.5, anchor="center")
            self.voice_note_btn = ctk.CTkButton(f, text="● Record Voice Note", height=42, corner_radius=20, fg_color=c["warning"], hover_color="#e9b95f", text_color="#21190a", font=(self.font_family, FONTS["button_text"], "bold"), command=self._toggle_voice_note)
            self.voice_note_btn.pack()

        elif tool_name == "Live Meeting":
            f = tk.Frame(frame, bg=c["card"])
            # f.pack(fill=tk.BOTH, expand=True)
            f.place(relx=0.5, rely=0.5, anchor="center")
            self.meeting_btn = ctk.CTkButton(f, text="▶ Start Live Meeting", height=42, corner_radius=20, fg_color=CARD_ACCENTS["meeting"], hover_color="#e7846d", text_color="#21120e", font=(self.font_family, FONTS["button_text"], "bold"), command=self._toggle_live_meeting)
            self.meeting_btn.pack()

        elif tool_name == "GENERAL QUERY/CHAT":
            self._build_chat_tab(frame)

        elif tool_name == "Data Folder":
            f = tk.Frame(frame, bg=c["card"])
            # f.pack(fill=tk.BOTH, expand=True)
            f.place(relx=0.5, rely=0.5, anchor="center")
            ctk.CTkButton(f, text="▰ Open Data Folder", height=42, corner_radius=20, fg_color=c["info"], hover_color="#3fc4b8", text_color="#071b1b", font=(self.font_family, FONTS["button_text"], "bold"), command=self._open_data_folder).pack()

    # --- To-Do Logic ---
    def _handle_quick_add(self) -> None:
        raw = self.quick_entry.get().strip()
        if not raw or self._placeholder_active: return
        self.quick_entry.delete(0, tk.END)
        self.quick_entry.configure(state=tk.DISABLED)
        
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
        self.quick_entry.configure(state=tk.NORMAL)
        self.quick_entry.focus_set()
        self._refresh_todos(force=True)

    def _toggle_todo(self, task_id: str) -> None:
        try: toggle_task(task_id)
        except Exception: pass
        self._refresh_todos(force=True)
    
    def _refresh_todos(self, force=False):
        if not hasattr(self, "todo_container"): return
        for widget in self.todo_container.winfo_children(): widget.destroy()
        try: all_todos = load_todos()
        except Exception: all_todos = []
        
        target = self.selected_date.strftime("%d-%m-%Y")
        visible = [t for t in all_todos if parse_task_date(t.get("created_at", "")) == target] if self.filter_by_date else list(all_todos)
        pending = sum(1 for task in visible if not task.get("done", False))
        self.todo_title_lbl.configure(text=f"TO-DO TASKS [Pending: {pending}]")
        
        if getattr(self, "hide_completed", False):
            visible = [task for task in visible if not task.get("done", False)]
        visible.sort(key=lambda task: (task.get("done", False), task.get("created_at", "")))
        
        if not visible:
            tk.Label(self.todo_container, text="☑\nNo tasks yet", bg=PALETTE["card"], fg=PALETTE["text_dim"], font=(self.font_family, FONTS["task_title"]), justify="center").pack(pady=30)
            return

        for task in visible:
            done = task.get("done", False)
            row = ctk.CTkFrame(self.todo_container, fg_color=PALETTE["surface"], corner_radius=10, border_width=1, border_color=PALETTE["card_border"])
            row.pack(fill=tk.X, pady=4, padx=1)
            
            # Checkbox
            ctk.CTkButton(row, text="☑" if done else "☐", width=32, height=32, corner_radius=8, fg_color="transparent", hover_color=PALETTE["btn_ghost"], text_color=PALETTE["success"] if done else PALETTE["text"], font=("Segoe UI Symbol", FONTS["task_icon"]), command=lambda tid=task["id"]: self._handle_todo_toggle(tid)).pack(side=tk.LEFT, padx=(6, 2), anchor="n", pady=(8, 0))
            
            # Text Container
            text_col = tk.Frame(row, bg=PALETTE["surface"])
            text_col.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4, pady=4)
            
            # Task Title
            tk.Label(
                text_col, 
                text=task.get("title", ""), 
                bg=PALETTE["surface"], 
                fg=PALETTE["text_dim"] if done else PALETTE["text_bright"], 
                font=(self.font_family, FONTS["task_title"], "overstrike" if done else "normal"), 
                wraplength=LEFT_COL_WIDTH - 50,
                justify=tk.LEFT, 
                anchor="w",
                pady=0
            ).pack(fill=tk.X, anchor="w", pady=(0, 0))
            
            # Deadline (if any)
            due = (task.get("due") or "").strip()
            if due and due.lower() not in {"not specified", "none", "n/a", "null", "unknown", "-"}:
                tk.Label(
                    text_col, 
                    text=f"Deadline: {due}", 
                    bg=PALETTE["surface"], 
                    fg=PALETTE["warning"], 
                    font=(self.font_family, FONTS["task_meta"], "bold"), 
                    anchor="w",
                    pady=0,
                ).pack(fill=tk.X, pady=(0,2))
            
            # Timestamp
            tk.Label(
                text_col, 
                text=task.get("created_at", ""), 
                bg=PALETTE["surface"], 
                fg=PALETTE["text_faint"], 
                font=(self.font_family, FONTS["task_meta"]), 
                anchor="w",
                pady=0
            ).pack(fill=tk.X, pady=(0, 0))
            
            # Actions
            actions = tk.Frame(row, bg=PALETTE["surface"])
            actions.pack(side=tk.RIGHT, padx=(4, 6))
            
            ctk.CTkButton(actions, text="✎", width=28, height=28, corner_radius=6, fg_color="transparent", hover_color=PALETTE["btn_ghost"], text_color=PALETTE["text_dim"], font=("Segoe UI Emoji", FONTS["action_icon"]), command=lambda tid=task["id"], title=task.get("title", ""): self._handle_edit(tid, title)).pack(pady=(0, 2))
            ctk.CTkButton(actions, text="🗑", width=28, height=28, corner_radius=6, fg_color="transparent", hover_color="#512b46", text_color=PALETTE["danger"], font=("Segoe UI Emoji", FONTS["action_icon"]), command=lambda tid=task["id"], title=task.get("title", ""): self._handle_delete(tid, title)).pack(pady=(2, 0))

    # --- Helpers ---
    def _set_meter(self, lbl, canvas, name, pct):
        current_text = lbl.cget("text")
        icon = current_text.split(" ")[0] if " " in current_text and current_text.split(" ")[0] not in ["CPU", "RAM", "GPU"] else ""
        display_name = f"{icon}  {name}" if icon else name
        lbl.configure(text=f"{display_name} {pct:.0f}%")
        
        canvas.delete("all")
        w = canvas.winfo_width()
        if w > 10:
            color = PALETTE["danger"] if pct >= 90 else PALETTE["warning"] if pct >= 70 else PALETTE["accent"]
            canvas.create_rectangle(0, 0, (pct / 100.0) * w, 6, fill=color, outline="")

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
            except: self.gpu_lbl.configure(text="GPU —")
        else:
            self.gpu_lbl.configure(text="GPU n/a")
            self.gpu_bar.delete("all")

        self.root.after(1500, self._sample_resources)

    def _check_ollama_status(self) -> None:
        self.llm_status_lbl.configure(text="● Checking…", fg=PALETTE["warning"])
        def _w():
            try:
                c = LocalLLMClient()
                alive = c.is_alive()
                model = c.model
            except: alive, model = False, "unknown"
            self.root.after(0, lambda: self.llm_status_lbl.configure(
                text=f"● Ollama ({model})" if alive else "● Ollama Offline", 
                fg=PALETTE["success"] if alive else PALETTE["danger"]
            ))
        threading.Thread(target=_w, daemon=True).start()

    def _log(self, msg: str, level: str = "info") -> None:
        self.log_queue.put((msg, level))

    def _clear_console(self) -> None:
        self.console.configure(state=tk.NORMAL)
        self.console.delete("1.0", tk.END)
        self.console.configure(state=tk.DISABLED)

    def _poll_processes_and_logs(self) -> None:
        while True:
            try:
                line, level = self.log_queue.get_nowait()
                self.console.configure(state=tk.NORMAL)
                self.console.insert(tk.END, line + "\n", level)
                self.console.see(tk.END)
                self.console.configure(state=tk.DISABLED)
            except queue.Empty:
                break

        if hasattr(self, "meeting_proc") and self.meeting_proc is not None and self.meeting_proc.poll() is not None:
            self.meeting_proc = None
            if hasattr(self, "meeting_btn"):
                self.meeting_btn.configure(text="▶ Start Live Meeting", fg_color=CARD_ACCENTS["meeting"], text_color="#21120e", state=tk.NORMAL)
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
                self.voice_note_btn.configure(text="■ Stop Recording", fg_color=PALETTE["danger"], text_color="#ffffff")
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
            self.voice_note_btn.configure(text="Processing…", state=tk.DISABLED)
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
                    self.root.after(0, lambda: self.voice_note_btn.configure(text="● Record Voice Note", fg_color=PALETTE["warning"], text_color="#21190a", state=tk.NORMAL))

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
                self.meeting_btn.configure(text="■ Stop & Generate MoM", fg_color=PALETTE["danger"], text_color="#ffffff")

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
                self.meeting_btn.configure(text="Generating MoM…", state=tk.DISABLED)
            try:
                if self.meeting_proc.stdin:
                    self.meeting_proc.stdin.write("\n")
                    self.meeting_proc.stdin.flush()
            except Exception:
                self.meeting_proc.terminate()

    def _build_chat_tab(self, frame: tk.Frame) -> None:
        """Build General Chat inside the main tool-content area."""
        c = PALETTE
        session = LocalChatSession()
        attached_context = {"text": "", "name": ""}

        # Toolbar
        toolbar = ctk.CTkFrame(
            frame,
            fg_color=c["surface"],
            corner_radius=9,
        )
        toolbar.pack(fill=tk.X, padx=12, pady=(12, 8))

        ctx_lbl = tk.Label(
            toolbar,
            text="Context: None",
            bg=c["surface"],
            fg=c["text_dim"],
            font=(self.font_family, FONTS["task_meta"], "bold"),
            anchor="w",
        )
        ctx_lbl.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=10, pady=9)

        def _attach_file() -> None:
            fp = filedialog.askopenfilename(
                parent=self.root,
                title="Attach Text / Code / Log File",
                filetypes=[
                    ("Text and code files", "*.txt *.md *.py *.json *.yaml *.yml *.log *.csv"),
                    ("All files", "*.*"),
                ],
            )
            if not fp:
                return
            try:
                path = Path(fp)
                attached_context["text"] = path.read_text(
                    encoding="utf-8", errors="ignore"
                )[:12000]
                attached_context["name"] = path.name
                ctx_lbl.configure(
                    text=f"Context: {path.name}",
                    fg=c["success"],
                )
            except OSError as exc:
                messagebox.showerror(
                    "Attach file",
                    f"Could not read the selected file:\n{exc}",
                    parent=self.root,
                )

        def _attach_clipboard() -> None:
            try:
                clipboard_text = self.root.clipboard_get().strip()
                if clipboard_text:
                    attached_context["text"] = clipboard_text[:12000]
                    attached_context["name"] = "Clipboard"
                    ctx_lbl.configure(text="Context: Clipboard", fg=c["success"])
            except tk.TclError:
                self._log("[Chat] Clipboard is empty or unavailable.", "warn")

        def _clear_chat() -> None:
            session.reset()
            attached_context["text"] = ""
            attached_context["name"] = ""
            ctx_lbl.configure(text="Context: None", fg=c["text_dim"])
            history_box.configure(state=tk.NORMAL)
            history_box.delete("1.0", tk.END)
            history_box.configure(state=tk.DISABLED)
            self._log("[Chat] Conversation cleared.", "dim")

        for label, command in (
            ("Attach File", _attach_file),
            ("Use Clipboard", _attach_clipboard),
            ("Clear Chat", _clear_chat),
        ):
            ctk.CTkButton(
                toolbar,
                text=label,
                width=104 if label == "Use Clipboard" else 88,
                height=30,
                corner_radius=7,
                fg_color=c["btn_ghost"],
                hover_color=c["btn_ghost_hover"],
                text_color=c["text"],
                font=(self.font_family, FONTS["task_meta"], "bold"),
                command=command,
            ).pack(side=tk.RIGHT, padx=(0, 6), pady=6)

        # Prompt entry and send action
        input_row = ctk.CTkFrame(frame, fg_color="transparent")
        input_row.pack(fill=tk.X, padx=12, pady=(0, 12))

        prompt_entry = ctk.CTkEntry(
            input_row,
            height=40,
            corner_radius=9,
            fg_color=c["console_bg"],
            border_color=c["card_border"],
            text_color=c["text"],
            placeholder_text="Ask a question or describe what you need...",
            font=(self.font_family, FONTS["button_text"]),
        )
        prompt_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))

        send_btn = ctk.CTkButton(
            input_row,
            text="➤  Ask",
            width=100,
            height=40,
            corner_radius=9,
            fg_color=c["accent_2"],
            hover_color="#8c54e6",
            text_color="#100d20",
            font=(self.font_family, FONTS["button_text"], "bold"),
        )
        send_btn.pack(side=tk.RIGHT)

        # Conversation history
        history_frame = ctk.CTkFrame(
            frame,
            fg_color=c["console_bg"],
            corner_radius=10,
            border_width=1,
            border_color=c["card_border"],
        )
        history_frame.pack(fill=tk.BOTH, expand=True, padx=12, pady=(0, 8))

        history_box = scrolledtext.ScrolledText(
            history_frame,
            bg=c["console_bg"],
            fg=c["text"],
            insertbackground=c["accent"],
            font=(self.font_family, FONTS["button_text"]),
            wrap=tk.WORD,
            bd=0,
            padx=12,
            pady=10,
            state=tk.DISABLED,
            highlightthickness=0,
        )
        history_box.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)
        history_box.tag_config(
            "user",
            foreground=c["accent"],
            font=(self.font_family, FONTS["button_text"], "bold"),
        )
        history_box.tag_config(
            "assistant",
            foreground=c["success"],
            font=(self.font_family, FONTS["button_text"], "bold"),
        )
        history_box.tag_config("error", foreground=c["danger"])

        def _append_msg(sender: str, tag: str, body: str) -> None:
            history_box.configure(state=tk.NORMAL)
            history_box.insert(tk.END, f"{sender}:\n", tag)
            history_box.insert(tk.END, f"{body}\n\n")
            history_box.see(tk.END)
            history_box.configure(state=tk.DISABLED)

        def _on_reply(answer: str) -> None:
            _append_msg(
                f"Assistant ({getattr(session.client, 'model', 'local model')})",
                "assistant",
                answer,
            )
            prompt_entry.configure(state=tk.NORMAL)
            send_btn.configure(text="➤  Ask", state=tk.NORMAL)
            prompt_entry.focus_set()

        def _send_query() -> None:
            question = prompt_entry.get().strip()
            if not question:
                return

            prompt_entry.delete(0, tk.END)
            prompt_entry.configure(state=tk.DISABLED)
            send_btn.configure(text="Thinking…", state=tk.DISABLED)

            context_text = attached_context["text"] or None
            if context_text:
                _append_msg(
                    f"You [with {attached_context['name']}]",
                    "user",
                    question,
                )
                attached_context["text"] = ""
                attached_context["name"] = ""
                ctx_lbl.configure(text="Context: None", fg=c["text_dim"])
            else:
                _append_msg("You", "user", question)

            def _worker() -> None:
                try:
                    answer = session.ask(question, context_text=context_text)
                    self._log("[Chat] Answered general query.", "ok")
                except Exception as exc:
                    answer = f"Error: {exc}"
                    self._log(f"[Chat] {exc}", "err")

                # The chat tab remains mounted while switching tabs, so the
                # callback can safely return to its widgets through after().
                try:
                    frame.after(0, lambda result=answer: _on_reply(result))
                except tk.TclError:
                    pass

            threading.Thread(target=_worker, daemon=True).start()

        send_btn.configure(command=_send_query)
        prompt_entry.bind("<Return>", lambda _event: _send_query())

    def _minimize(self) -> None:
        self.root.overrideredirect(False)
        self.root.iconify()
        self.root.bind("<Map>", lambda _event: self.root.overrideredirect(True))

    def _on_close(self) -> None:
        self.root.destroy()

    def _on_canvas_resize(self, event):
        self._refresh_todos(force=True)

    def _on_mousewheel(self, event):
        return

    def _toggle_hide_completed(self):
        self.hide_completed = getattr(self, "hide_completed", False)
        self.hide_completed = not self.hide_completed
        self.toggle_done_btn.configure(text="Show Done" if self.hide_completed else "Hide Done")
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
            self.date_lbl.configure(text=label, fg=PALETTE["accent"])
        else:
            self.date_lbl.configure(text="ALL DATES", fg=PALETTE["success"])

    def _on_entry_focus_in(self, _event=None):
        if self._placeholder_active:
            self.quick_entry.delete(0, tk.END)
            self.quick_entry.configure(text_color=PALETTE["text"], font=(self.font_family, FONTS["button_text"]))
            self._placeholder_active = False

    def _on_entry_focus_out(self, _event=None):
        if not self.quick_entry.get().strip():
            self._placeholder_active = True
            self.quick_entry.delete(0, tk.END)
            self.quick_entry.insert(0, self._placeholder)
            self.quick_entry.configure(text_color=PALETTE["text_faint"], font=(self.font_family, FONTS["button_text"], "italic"))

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
            self.mic_btn.configure(text="■", fg_color=PALETTE["danger"], text_color="#ffffff")
            self.quick_entry.delete(0, tk.END)
            self.quick_entry.insert(0, "Listening...")
            self.quick_entry.configure(state=tk.DISABLED)
        except Exception:
            self.is_recording = False

    def _stop_voice_record(self):
        self.is_recording = False
        if self._audio_stream:
            self._audio_stream.stop()
            self._audio_stream.close()
            self._audio_stream = None
        self.mic_btn.configure(text="…", state=tk.DISABLED)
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
        self.quick_entry.configure(state=tk.NORMAL)
        self.quick_entry.delete(0, tk.END)
        self.mic_btn.configure(text="🎤", state=tk.NORMAL, fg_color=PALETTE["btn_ghost"], text_color=PALETTE["text"])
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
    app._sample_resources()
    app.root.mainloop()
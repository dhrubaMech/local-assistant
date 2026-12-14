import os
import tkinter as tk
import tkinter.font as tkfont
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from tkinter import messagebox, simpledialog
from typing import Any, Dict, List

import threading
from src.workflows.todo_manager import (
    add_tasks_from_prompt,
    get_todos_path,
    load_todos,
    save_todos,
    toggle_task,
)

import numpy as np
import sounddevice as sd
from src.core.audio_capture import LocalVoiceTranscriber, SAMPLE_RATE


THEMES = {
    "Midnight": {
        "bg": "#181824", "surface": "#1e1e2e", "card": "#222233",
        "card_alt": "#2a2a3d", "header": "#11111b", "badge": "#2d2d44",
        "btn": "#262637", "btn_hover": "#3b3b54", "accent_hover": "#313244",
        "text": "#cdd6f4", "text_bright": "#edf2f7", "text_muted": "#a6adc8",
        "text_dim": "#7f849c", "text_faint": "#6c7086",
        "accent": "#89b4fa", "danger": "#f38ba8",
        "success": "#a6e3a1", "warning": "#f9e2af",
        "priority_high": "#ff6b6b", "priority_medium": "#ffd166", "priority_low": "#06d6a0",
    },
    "Nord": {
        "bg": "#2e3440", "surface": "#3b4252", "card": "#434c5e",
        "card_alt": "#4c566a", "header": "#242933", "badge": "#4c566a",
        "btn": "#434c5e", "btn_hover": "#4c566a", "accent_hover": "#4c566a",
        "text": "#eceff4", "text_bright": "#ffffff", "text_muted": "#d8dee9",
        "text_dim": "#81a1c1", "text_faint": "#6c7a8a",
        "accent": "#88c0d0", "danger": "#bf616a",
        "success": "#a3be8c", "warning": "#ebcb8b",
        "priority_high": "#bf616a", "priority_medium": "#ebcb8b", "priority_low": "#a3be8c",
    },
    "Dracula": {
        "bg": "#282a36", "surface": "#343746", "card": "#44475a",
        "card_alt": "#50556a", "header": "#21222c", "badge": "#50556a",
        "btn": "#44475a", "btn_hover": "#50556a", "accent_hover": "#50556a",
        "text": "#f8f8f2", "text_bright": "#ffffff", "text_muted": "#c5c8d6",
        "text_dim": "#8b8fa8", "text_faint": "#6272a4",
        "accent": "#bd93f9", "danger": "#ff5555",
        "success": "#50fa7b", "warning": "#f1fa8c",
        "priority_high": "#ff5555", "priority_medium": "#f1fa8c", "priority_low": "#50fa7b",
    },
    "Solarized": {
        "bg": "#002b36", "surface": "#073642", "card": "#0e4453",
        "card_alt": "#16536a", "header": "#001f26", "badge": "#0e4453",
        "btn": "#0e4453", "btn_hover": "#16536a", "accent_hover": "#16536a",
        "text": "#93a1a1", "text_bright": "#eee8d5", "text_muted": "#839496",
        "text_dim": "#657b83", "text_faint": "#586e75",
        "accent": "#2aa198", "danger": "#dc322f",
        "success": "#859900", "warning": "#b58900",
        "priority_high": "#dc322f", "priority_medium": "#b58900", "priority_low": "#859900",
    },
    "Daylight": {
        "bg": "#f5f5f7", "surface": "#ebebee", "card": "#ffffff",
        "card_alt": "#f0f0f3", "header": "#e0e0e6", "badge": "#e8e8ec",
        "btn": "#e0e0e6", "btn_hover": "#d0d0d6", "accent_hover": "#dce4f5",
        "text": "#2d2d3a", "text_bright": "#111118", "text_muted": "#5a5a6a",
        "text_dim": "#8080a0", "text_faint": "#9a9aad",
        "accent": "#4a7edb", "danger": "#d84040",
        "success": "#2ea870", "warning": "#c99020",
        "priority_high": "#d84040", "priority_medium": "#c99020", "priority_low": "#2ea870",
    },
}
PRIORITY_KEYS = {"High": "priority_high", "Medium": "priority_medium", "Low": "priority_low"}

INVALID_DUE_VALUES = {"not specified", "none", "n/a", "null", "unknown", "-"}

# from PIL import Image, ImageTk
# edit_img = ImageTk.PhotoImage(Image.open("edit_16x16.png"))
# delete_img = ImageTk.PhotoImage(Image.open("trash_16x16.png"))


def pick_ui_font(root: tk.Tk) -> str:
    """Select Posterama if installed on Windows, otherwise clean geometric Bahnschrift / Segoe UI."""
    available = {f.lower(): f for f in tkfont.families(root)}
    for candidate in ("posterama", "posterama 2001 w04 regular", "bahnschrift", "segoe ui"):
        if candidate in available:
            return available[candidate]
    return "Segoe UI"


def parse_task_date(created_at: str) -> str:
    """Normalize stored timestamp into DD-MM-YYYY for day-wise filtering."""
    raw = (created_at or "").strip().split(" ")[0]
    for fmt in ("%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).strftime("%d-%m-%Y")
        except ValueError:
            continue
    return datetime.now().strftime("%d-%m-%Y")


class TodoDesktopWidget:
    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.title("To Do Tasks")

        self.theme_name = "Daylight"
        self.theme = THEMES[self.theme_name]

        # Window styling: borderless, always on top, slight transparency
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.95)
        # self.root.configure(bg=self.theme["bg"])
        self.root.configure(bg=self.theme["bg"])

        self.font_family = pick_ui_font(self.root)

        # Default geometry at top-right of screen
        self.expanded_width = 430
        self.expanded_height = 500
        self.collapsed_height = 38
        self.is_collapsed = False
        self.hide_completed = False

        # Date filter state (defaults to today; clicking date toggles All Dates)
        self.selected_date: datetime = datetime.now()
        self.filter_by_date: bool = True

        screen_w = self.root.winfo_screenwidth()
        x_pos = screen_w - self.expanded_width - 24
        y_pos = 40
        self.root.geometry(f"{self.expanded_width}x{self.expanded_height}+{x_pos}+{y_pos}")

        self.todos_path: Path = get_todos_path()
        self._last_mtime: float = 0.0
        self._drag_x = 0
        self._drag_y = 0
        self._resize_start_x = 0
        self._resize_start_y = 0
        self._resize_orig_w = self.expanded_width
        self._resize_orig_h = self.expanded_height
        self._resize_after_id = None
        self._busy = False

        self._build_ui()
        self._refresh_tasks(force=True)
        self._poll_file_changes()

        self._last_seen_day = datetime.now().date()
        self._poll_day_rollover()

        self.is_recording = False
        self._audio_chunks: List[np.ndarray] = []
        self._audio_stream: sd.InputStream | None = None
        self._transcriber: LocalVoiceTranscriber | None = None



    def _build_ui(self) -> None:
        # 1. Top Header Bar (always visible, even when collapsed)
        self.header = tk.Frame(self.root, bg=self.theme["header"], height=self.collapsed_height)
        self.header.pack(fill=tk.X)
        tk.Frame(self.root, bg=self.theme["surface"], height=1).pack(fill=tk.X)
        self.header.pack_propagate(False)
        self.header.bind("<ButtonPress-1>", self._start_drag)
        self.header.bind("<B1-Motion>", self._on_drag)

        self.header_title_lbl = tk.Label(
            self.header,
            text="  LOCAL TASKS [Pending: 0]",
            bg=self.theme["header"],
            fg=self.theme["text"],
            font=(self.font_family, 10, "bold"),
        )
        self.header_title_lbl.pack(side=tk.LEFT, pady=6)
                # Theme picker (🎨)
        self.theme_btn = tk.Menubutton(
            self.header,
            text="🎨",
            bg=self.theme["header"],
            fg=self.theme["accent"],
            activebackground=self.theme["accent_hover"],
            activeforeground=self.theme["text"],
            bd=0,
            padx=6,
            # font=(self.font_family, 10),
            font=("Segoe UI Emoji", 10),
            cursor="hand2",
            relief=tk.FLAT,
        )
        self.theme_menu = tk.Menu(self.theme_btn, tearoff=0, bg=self.theme["card"], fg=self.theme["text"])
        for name in THEMES:
            self.theme_menu.add_command(label=name, command=lambda n=name: self._set_theme(n))
        self.theme_btn.config(menu=self.theme_menu)
        self.theme_btn.pack(side=tk.LEFT, padx=(6, 0))
        self.header_title_lbl.bind("<ButtonPress-1>", self._start_drag)
        self.header_title_lbl.bind("<B1-Motion>", self._on_drag)

        close_btn = tk.Button(
            self.header,
            text="✕",
            bg=self.theme["header"],
            fg=self.theme["text_muted"],
            activebackground=self.theme["danger"],
            activeforeground=self.theme["header"],
            bd=0,
            padx=8,
            font=(self.font_family, 10),
            command=self.root.destroy,
            cursor="hand2",
        )
        close_btn.pack(side=tk.RIGHT)

        self.collapse_btn = tk.Button(
            self.header,
            text="—",
            bg=self.theme["header"],
            fg=self.theme["accent"],
            activebackground=self.theme["accent_hover"],
            activeforeground=self.theme["text"],
            bd=0,
            padx=8,
            font=(self.font_family, 10, "bold"),
            command=self._toggle_collapse,
            cursor="hand2",
        )
        self.collapse_btn.pack(side=tk.RIGHT)

        self.toggle_done_btn = tk.Button(
            self.header,
            text="Hide Done",
            bg=self.theme["btn"],
            fg=self.theme["text"],
            activebackground=self.theme["btn_hover"],
            bd=0,
            padx=8,
            pady=2,
            font=(self.font_family, 8),
            command=self._toggle_hide_completed,
            cursor="hand2",
        )
        self.toggle_done_btn.pack(side=tk.RIGHT, padx=6, pady=6)

        # 2. Collapsible Body Container
        self.body_frame = tk.Frame(self.root, bg=self.theme["bg"])
        self.body_frame.pack(fill=tk.BOTH, expand=True)

        # Date Navigation Bar
        nav_frame = tk.Frame(self.body_frame, bg=self.theme["surface"], pady=5)
        nav_frame.pack(fill=tk.X, padx=10, pady=(8, 4))

        prev_btn = tk.Button(
            nav_frame,
            text="◀",
            bg=self.theme["btn"],
            fg=self.theme["text"],
            activebackground=self.theme["btn_hover"],
            bd=0,
            padx=10,
            font=(self.font_family, 9, "bold"),
            command=lambda: self._shift_date(-1),
            cursor="hand2",
        )
        prev_btn.pack(side=tk.LEFT, padx=6)

        self.date_lbl = tk.Label(
            nav_frame,
            text=self.selected_date.strftime("%d-%m-%Y") + " (Today)",
            bg=self.theme["surface"],
            fg=self.theme["accent"],
            font=(self.font_family, 10, "bold"),
            cursor="hand2",
        )
        self.date_lbl.pack(side=tk.LEFT, expand=True)
        self.date_lbl.bind("<Button-1>", lambda _: self._toggle_date_filter_mode())

        next_btn = tk.Button(
            nav_frame,
            text="▶",
            bg=self.theme["btn"],
            fg=self.theme["text"],
            activebackground=self.theme["btn_hover"],
            bd=0,
            padx=10,
            font=(self.font_family, 9, "bold"),
            command=lambda: self._shift_date(1),
            cursor="hand2",
        )
        next_btn.pack(side=tk.RIGHT, padx=6)

        # Quick-add bar
        add_frame = tk.Frame(self.body_frame, bg=self.theme["bg"])
        add_frame.pack(fill=tk.X, padx=10, pady=(4, 6))

        self.quick_entry = tk.Entry(
            add_frame,
            bg=self.theme["surface"],
            fg=self.theme["text_faint"],
            insertbackground=self.theme["text"],
            bd=0,
            highlightthickness=1,
            highlightbackground=self.theme["surface"],
            highlightcolor=self.theme["accent"],
            font=(self.font_family, 9, "italic"),
        )
        self.quick_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=6, padx=(0, 6))
        self.quick_entry.bind("<Return>", lambda _: self._handle_quick_add())

        self._placeholder = "Type your task here . . ."
        self._placeholder_active = True
        self.quick_entry.insert(0, self._placeholder)
        self.quick_entry.bind("<FocusIn>", self._on_entry_focus_in)
        self.quick_entry.bind("<FocusOut>", self._on_entry_focus_out)

        add_btn = tk.Button(
            add_frame,
            text="➕",
            bg=self.theme["accent"],
            fg=self.theme["header"],
            bd=0,
            width=3,
            font=("Segoe UI Symbol", 10, "bold"),
            command=self._handle_quick_add,
            cursor="hand2",
        )
        add_btn.pack(side=tk.RIGHT)

        self.mic_btn = tk.Button(
            add_frame,
            text="🎤",
            bg=self.theme["accent"],
            fg=self.theme["header"],
            activebackground=self.theme["danger"],
            activeforeground=self.theme["header"],
            bd=0,
            width=3,
            font=("Segoe UI Symbol", 10),
            command=self._toggle_voice_record,
            cursor="hand2",
        )
        self.mic_btn.pack(side=tk.RIGHT, padx=(0, 6))


        # Column Headers
        col_header = tk.Frame(self.body_frame, bg=self.theme["bg"])
        col_header.pack(fill=tk.X, padx=12, pady=(2, 2))

        tk.Label(
            col_header,
            text="TASK & CREATED TIME",
            bg=self.theme["bg"],
            fg=self.theme["text_dim"],
            font=(self.font_family, 8, "bold"),
        ).pack(side=tk.LEFT, padx=(55, 0))

        tk.Label(
            col_header,
            text="DEADLINE (if any)",
            bg=self.theme["bg"],
            fg=self.theme["text_dim"],
            font=(self.font_family, 8, "bold"),
        ).pack(side=tk.RIGHT, padx=(0, 50))

        # Scrollable Task Container
        container = tk.Frame(self.body_frame, bg=self.theme["bg"])
        container.pack(fill=tk.BOTH, expand=True, padx=8, pady=(0, 4))

        self.canvas = tk.Canvas(container, bg=self.theme["bg"], highlightthickness=0)
        self.scrollbar = tk.Scrollbar(container, orient="vertical", command=self.canvas.yview)
        self.task_list_frame = tk.Frame(self.canvas, bg=self.theme["bg"])

        self.task_list_frame.bind(
            "<Configure>",
            lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")),
        )
        self.canvas_window = self.canvas.create_window((0, 0), window=self.task_list_frame, anchor="nw")
        self.canvas.bind("<Configure>", self._on_canvas_resize)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)

        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        # Enable mouse-wheel scrolling over the task list
        self.root.bind_all("<MouseWheel>", self._on_mousewheel)   # Windows / macOS
        self.root.bind_all("<Button-4>", self._on_mousewheel)     # Linux scroll up
        self.root.bind_all("<Button-5>", self._on_mousewheel)     # Linux scroll down

        # Bottom Footer with Resize Grip
        footer = tk.Frame(self.body_frame, bg=self.theme["header"], height=20)
        footer.pack(fill=tk.X, side=tk.BOTTOM)
        footer.pack_propagate(False)

        hint_lbl = tk.Label(
            footer,
            text=" Click date to toggle All/Day • Tip: 'Task | Deadline'",
            bg=self.theme["header"],
            fg=self.theme["text_faint"],
            font=(self.font_family, 7),
        )
        hint_lbl.pack(side=tk.LEFT)

        resize_grip = tk.Label(
            footer,
            text="◢",
            bg=self.theme["header"],
            fg=self.theme["accent"],
            font=(self.font_family, 9),
            cursor="size_nw_se",
        )
        resize_grip.pack(side=tk.RIGHT, padx=4)
        resize_grip.bind("<ButtonPress-1>", self._start_resize)
        resize_grip.bind("<B1-Motion>", self._on_resize)

    # --- Window Dragging & Resizing ---
    def _start_drag(self, event: tk.Event) -> None:
        self._drag_x = event.x
        self._drag_y = event.y

    def _on_drag(self, event: tk.Event) -> None:
        x = self.root.winfo_x() + (event.x - self._drag_x)
        y = self.root.winfo_y() + (event.y - self._drag_y)
        self.root.geometry(f"+{x}+{y}")

    def _start_resize(self, event: tk.Event) -> None:
        self._resize_start_x = event.x_root
        self._resize_start_y = event.y_root
        self._resize_orig_w = self.root.winfo_width()
        self._resize_orig_h = self.root.winfo_height()

    def _on_resize(self, event: tk.Event) -> None:
        if self.is_collapsed:
            return
        new_w = max(340, self._resize_orig_w + (event.x_root - self._resize_start_x))
        new_h = max(260, self._resize_orig_h + (event.y_root - self._resize_start_y))
        self.expanded_width = new_w
        self.expanded_height = new_h
        self.root.geometry(f"{new_w}x{new_h}")

    def _on_canvas_resize(self, event: tk.Event) -> None:
        self.canvas.itemconfig(self.canvas_window, width=event.width)
        if self._resize_after_id is not None:
            try:
                self.root.after_cancel(self._resize_after_id)
            except tk.TclError:
                pass
        self._resize_after_id = self.root.after(120, self._refresh_after_resize)

    def _refresh_after_resize(self) -> None:
        self._resize_after_id = None
        self._refresh_tasks(force=True)

    def _on_mousewheel(self, event: tk.Event) -> None:
        if not hasattr(self, "canvas") or self.is_collapsed:
            return
        # Only scroll when the pointer is actually over the task list,
        # so hovering the header / footer does nothing.
        px = self.canvas.winfo_pointerx() - self.canvas.winfo_rootx()
        py = self.canvas.winfo_pointery() - self.canvas.winfo_rooty()
        if not (0 <= px < self.canvas.winfo_width()
                and 0 <= py < self.canvas.winfo_height()):
            return
        num = getattr(event, "num", None)
        if num == 4:
            delta = -1
        elif num == 5:
            delta = 1
        else:
            delta = -1 if event.delta > 0 else 1
        self.canvas.yview_scroll(delta, "units")

    # --- Collapse, Hide Done, and Date Controls ---
    def _toggle_collapse(self) -> None:
        self.is_collapsed = not self.is_collapsed
        curr_x = self.root.winfo_x()
        curr_y = self.root.winfo_y()
        if self.is_collapsed:
            self.body_frame.pack_forget()
            self.toggle_done_btn.pack_forget()
            self.collapse_btn.config(text="▢")
            self.root.geometry(f"{self.expanded_width}x{self.collapsed_height}+{curr_x}+{curr_y}")
        else:
            self.collapse_btn.config(text="—")
            self.toggle_done_btn.pack(side=tk.RIGHT, padx=6, pady=6)
            self.body_frame.pack(fill=tk.BOTH, expand=True)
            self.root.geometry(f"{self.expanded_width}x{self.expanded_height}+{curr_x}+{curr_y}")
            self._refresh_tasks(force=True)

    def _toggle_hide_completed(self) -> None:
        self.hide_completed = not self.hide_completed
        self.toggle_done_btn.config(text="Show Done" if self.hide_completed else "Hide Done")
        self._refresh_tasks(force=True)

    def _shift_date(self, delta_days: int) -> None:
        self.filter_by_date = True
        self.selected_date += timedelta(days=delta_days)
        self._update_date_label()
        self._refresh_tasks(force=True)

    def _toggle_date_filter_mode(self) -> None:
        self.filter_by_date = not self.filter_by_date
        self._update_date_label()
        self._refresh_tasks(force=True)

    def _update_date_label(self) -> None:
        if self.filter_by_date:
            label = self.selected_date.strftime("%d-%m-%Y")
            if self.selected_date.date() == datetime.now().date():
                label += " (Today)"
            self.date_lbl.config(text=label, fg=self.theme["accent"])
        else:
            self.date_lbl.config(text="ALL DATES", fg=self.theme["success"])

    def _on_entry_focus_in(self, _event=None) -> None:
        if self._placeholder_active:
            self.quick_entry.delete(0, tk.END)
            self.quick_entry.config(fg=self.theme["text"], font=(self.font_family, 9))
            self._placeholder_active = False

    def _on_entry_focus_out(self, _event=None) -> None:
        if not self.quick_entry.get().strip():
            self._placeholder_active = True
            self.quick_entry.delete(0, tk.END)
            self.quick_entry.insert(0, self._placeholder)
            self.quick_entry.config(
                fg=self.theme["text_faint"], font=(self.font_family, 9, "italic")
            )

    def _set_theme(self, name: str) -> None:
        if name == self.theme_name or name not in THEMES:
            return
        self.theme_name = name
        self.theme = THEMES[name]
        self.root.configure(bg=self.theme["bg"])
        # Rebuild widget tree from scratch — simpler than tracking every widget.
        for w in self.root.winfo_children():
            w.destroy()
        self._resize_after_id = None
        self._build_ui()
        self._refresh_tasks(force=True)
        if self.is_collapsed:
            self.body_frame.pack_forget()
            self.toggle_done_btn.pack_forget()
            self.collapse_btn.config(text="▢")
            self.root.geometry(
                f"{self.expanded_width}x{self.collapsed_height}"
                f"+{self.root.winfo_x()}+{self.root.winfo_y()}"
            )

    # --- Task Operations ---
    def _handle_quick_add(self) -> None:
        raw = self.quick_entry.get().strip()
        if not raw or self._placeholder_active:
            return
        self.quick_entry.delete(0, tk.END)
        self.quick_entry.config(state=tk.DISABLED)
        self._busy = True

        date_prefix = (
            self.selected_date.strftime("%d-%m-%Y")
            if self.filter_by_date
            else datetime.now().strftime("%d-%m-%Y")
        )

        def _worker() -> None:
            try:
                add_tasks_from_prompt(raw, created_date=date_prefix)
            except Exception:
                try:
                    todos = load_todos()
                    todos.append(
                        {
                            "id": str(uuid.uuid4())[:8],
                            "title": raw,
                            "priority": "Medium",
                            "due": "",
                            "done": False,
                            "created_at": f"{date_prefix} {datetime.now().strftime('%H:%M')}",
                        }
                    )
                    save_todos(todos)
                except Exception:
                    pass
            finally:
                try:
                    self.root.after(0, self._on_quick_add_done)
                except tk.TclError:
                    pass

        threading.Thread(target=_worker, daemon=True).start()

    def _on_quick_add_done(self) -> None:
        self._busy = False
        try:
            self.quick_entry.config(state=tk.NORMAL)
            self.quick_entry.focus_set()
        except tk.TclError:
            pass
        self._refresh_tasks(force=True)

    def _toggle_voice_record(self) -> None:
        if not self.is_recording:
            self._start_voice_record()
        else:
            self._stop_voice_record()

    def _start_voice_record(self) -> None:
        self._audio_chunks = []

        def _callback(indata: np.ndarray, frames: int, time_info: object, status: sd.CallbackFlags) -> None:
            if self.is_recording:
                self._audio_chunks.append(indata.copy())

        try:
            self.is_recording = True
            self._audio_stream = sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=1,
                dtype="float32",
                callback=_callback,
            )
            self._audio_stream.start()
            self.mic_btn.config(text="⏹", bg=self.theme["danger"], fg=self.theme["header"])
            self.quick_entry.delete(0, tk.END)
            self.quick_entry.insert(0, "Listening... click ⏹ to finish")
            self.quick_entry.config(state=tk.DISABLED)
        except Exception:
            self.is_recording = False
            self.mic_btn.config(text="🎙", bg=self.theme["secondary"], fg=self.theme["header"])

    def _stop_voice_record(self) -> None:
        self.is_recording = False
        if self._audio_stream is not None:
            self._audio_stream.stop()
            self._audio_stream.close()
            self._audio_stream = None

        self.mic_btn.config(text="...", bg=self.theme["tertiary"], fg=self.theme["header"], state=tk.DISABLED)
        self.quick_entry.config(state=tk.NORMAL)
        self.quick_entry.delete(0, tk.END)
        self.quick_entry.insert(0, "Transcribing...")
        self.quick_entry.config(state=tk.DISABLED)

        chunks_copy = list(self._audio_chunks)
        date_prefix = (
            self.selected_date.strftime("%d-%m-%Y")
            if self.filter_by_date
            else datetime.now().strftime("%d-%m-%Y")
        )

        def _worker() -> None:
            try:
                if not chunks_copy:
                    return
                audio = np.concatenate(chunks_copy, axis=0).flatten()
                if self._transcriber is None:
                    self._transcriber = LocalVoiceTranscriber()
                transcript = self._transcriber.transcribe_audio(audio)
                if transcript:
                    add_tasks_from_prompt(transcript, created_date=date_prefix)
            finally:
                self.root.after(0, self._on_voice_done)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_voice_done(self) -> None:
        self.quick_entry.config(state=tk.NORMAL)
        self.quick_entry.delete(0, tk.END)
        self.mic_btn.config(text="🎙", bg="#313244", fg="#cdd6f4", state=tk.NORMAL)
        self._refresh_tasks(force=True)


    def _handle_toggle(self, task_id: str) -> None:
        if self._busy:
            return
        try:
            toggle_task(task_id)
        except Exception:
            pass
        self._refresh_tasks(force=True)

    def _handle_delete(self, task_id: str, title: str = "") -> None:
        if self._busy:
            return
        prompt = f"Delete this task?\n\n{title}" if title else "Delete this task?"
        try:
            confirmed = messagebox.askyesno("Delete task", prompt, parent=self.root)
        except tk.TclError:
            confirmed = True
        if not confirmed:
            return
        try:
            todos = load_todos()
            remaining = [t for t in todos if t.get("id") != task_id]
            if len(remaining) != len(todos):
                save_todos(remaining)
        except Exception:
            pass
        self._refresh_tasks(force=True)

    def _handle_edit(self, task_id: str, current_title: str = "") -> None:
        if self._busy:
            return
        new_title = simpledialog.askstring(
            "Edit task", "Task title:", initialvalue=current_title, parent=self.root
        )
        if new_title is None:
            return
        new_title = new_title.strip()
        if not new_title:
            return
        try:
            todos = load_todos()
            for t in todos:
                if t.get("id") == task_id:
                    t["title"] = new_title
                    break
            save_todos(todos)
        except Exception:
            pass
        self._refresh_tasks(force=True)

    def _poll_file_changes(self) -> None:
        try:
            mtime = os.path.getmtime(self.todos_path)
            if mtime != self._last_mtime:
                self._refresh_tasks(force=True)
        except OSError:
            pass
        except tk.TclError:
            return
        try:
            self.root.after(1000, self._poll_file_changes)
        except tk.TclError:
            pass

    def _poll_day_rollover(self) -> None:
        today = datetime.now().date()
        if today != self._last_seen_day:
            delta = (today - self._last_seen_day).days
            self._last_seen_day = today
            # Only auto-advance if the user was viewing "today" (not a manually-shifted date)
            if self.filter_by_date and self.selected_date.date() == today - timedelta(days=delta):
                self.selected_date = datetime.combine(today, datetime.min.time())
                self._update_date_label()
                self._refresh_tasks(force=True)
        try:
            self.root.after(60_000, self._poll_day_rollover)
        except tk.TclError:
            pass

    def _refresh_tasks(self, force: bool = False) -> None:
        try:
            mtime = os.path.getmtime(self.todos_path)
            if not force and mtime == self._last_mtime:
                return
            self._last_mtime = mtime
        except OSError:
            pass

        try:
            all_todos: List[Dict[str, Any]] = load_todos()
        except Exception:
            all_todos = []

        target_date_str = self.selected_date.strftime("%d-%m-%Y")

        if self.filter_by_date:
            visible_todos = [
                t
                for t in all_todos
                if parse_task_date(t.get("created_at", "")) == target_date_str
            ]
        else:
            visible_todos = list(all_todos)

        pending_count = sum(1 for t in visible_todos if not t.get("done", False))
        self.header_title_lbl.config(text=f"  TO DO TASKS [Pending: {pending_count}]")

        if self.is_collapsed:
            return

        for widget in self.task_list_frame.winfo_children():
            widget.destroy()

        if self.hide_completed:
            visible_todos = [t for t in visible_todos if not t.get("done", False)]

        todos_sorted = sorted(
            visible_todos,
            key=lambda t: (t.get("done", False), t.get("created_at", "")),
        )

        if not todos_sorted:
            msg = f"No tasks for {target_date_str}." if self.filter_by_date else "No tasks yet."
            empty_lbl = tk.Label(
                self.task_list_frame,
                text=f"{msg}\nAdd via CLI or type above.",
                bg=self.theme["bg"],
                fg=self.theme["text_faint"],
                font=(self.font_family, 9),
                pady=35,
            )
            empty_lbl.pack()
            return

        current_width = max(280, self.canvas.winfo_width())
        # checkbox(24) + dot(16) + deadline(92) + action col(40) + row padx(16) + safety(12)
        title_wrap = max(80, current_width - 200)

        for task in todos_sorted:
            is_done = task.get("done", False)
            row = tk.Frame(self.task_list_frame, bg=self.theme["card"], pady=6, padx=8)
            row.pack(fill=tk.X, pady=3)

            def _hover_on(e, r=row):
                r.config(bg=self.theme["card_alt"])
                for child in r.winfo_children():
                    try:
                        child.config(bg=self.theme["card_alt"])
                    except tk.TclError:
                        pass

            def _hover_off(e, r=row):
                r.config(bg=self.theme["card"])
                for child in r.winfo_children():
                    try:
                        child.config(bg=self.theme["card"])
                    except tk.TclError:
                        pass

            row.bind("<Enter>", _hover_on)
            row.bind("<Leave>", _hover_off)

            # del_btn = tk.Button(
            #     row,
            #     text="✕",
            #     bg=self.theme["card"],
            #     fg=self.theme["text_faint"],
            #     activebackground=self.theme["danger"],
            #     activeforeground=self.theme["header"],
            #     bd=0,
            #     padx=2,
            #     font=(self.font_family, 9),
            #     command=lambda tid=task["id"], ttl=task.get("title", ""): self._handle_delete(tid, ttl),
            #     cursor="hand2",
            # )
            # del_btn.pack(side=tk.LEFT, padx=(0, 2))
            # del_btn.bind("<Enter>", lambda e, b=del_btn: b.config(fg=self.theme["danger"]))
            # del_btn.bind("<Leave>", lambda e, b=del_btn: b.config(fg=self.theme["text_faint"]))

            # 1. Checked/Unchecked Box Button
            check_char = "☑" if is_done else "☐"
            check_color = self.theme["success"] if is_done else self.theme["text"]
            chk_btn = tk.Button(
                row,
                text=check_char,
                bg=self.theme["card"],
                fg=check_color,
                activebackground=self.theme["card"],
                activeforeground=self.theme["accent"],
                bd=0,
                font=(self.font_family, 12),
                command=lambda tid=task["id"]: self._handle_toggle(tid),
                cursor="hand2",
            )
            chk_btn.pack(side=tk.LEFT, padx=(0, 4))

            # Priority Dot
            prio = task.get("priority", "Medium")
            badge_color = self.theme.get(PRIORITY_KEYS.get(prio, "priority_medium"), self.theme["accent"])
            dot = tk.Label(
                row, text="●", bg=self.theme["card"], fg=badge_color, font=(self.font_family, 8)
            )
            dot.pack(side=tk.LEFT, padx=(0, 6))

            # Edit + Delete buttons (stacked, rightmost)
            action_col = tk.Frame(row, bg=self.theme["card"])
            action_col.pack(side=tk.RIGHT, padx=(6, 0))

            edit_btn = tk.Button(
                action_col,
                text="✎",
                # image=edit_img,
                bg=self.theme["card"],
                fg=self.theme["text_faint"],
                activebackground=self.theme["accent"],
                activeforeground=self.theme["header"],
                bd=0,
                padx=4,
                # font=(self.font_family, 9),
                font=("Segoe UI Emoji", 9),
                command=lambda tid=task["id"], ttl=task.get("title", ""): self._handle_edit(tid, ttl),
                cursor="hand2",
            )
            edit_btn.pack(side=tk.TOP)
            edit_btn.bind("<Enter>", lambda e, b=edit_btn: b.config(fg=self.theme["accent"]))
            edit_btn.bind("<Leave>", lambda e, b=edit_btn: b.config(fg=self.theme["text_faint"]))

            del_btn = tk.Button(
                action_col,
                text="🗑",
                bg=self.theme["card"],
                fg=self.theme["text_faint"],
                activebackground=self.theme["danger"],
                activeforeground=self.theme["header"],
                bd=0,
                padx=4,
                # font=(self.font_family, 9),
                font=("Segoe UI Emoji", 9),
                command=lambda tid=task["id"], ttl=task.get("title", ""): self._handle_delete(tid, ttl),
                cursor="hand2",
            )
            del_btn.pack(side=tk.TOP)
            del_btn.bind("<Enter>", lambda e, b=del_btn: b.config(fg=self.theme["danger"]))
            del_btn.bind("<Leave>", lambda e, b=del_btn: b.config(fg=self.theme["text_faint"]))

            # 2. Deadline Column
            raw_due = (task.get("due") or "").strip()
            clean_due = "" if raw_due.lower() in INVALID_DUE_VALUES else raw_due
            deadline_lbl = tk.Label(
                row,
                text=clean_due,
                bg=self.theme["badge"] if clean_due else self.theme["card"],
                fg=self.theme["warning"] if clean_due else self.theme["card"],
                font=(self.font_family, 8, "bold"),
                width=11,
                anchor="center",
                padx=4,
                pady=2,
            )
            deadline_lbl.pack(side=tk.RIGHT, padx=(6, 0))

            # 3. Task Title + Created Timestamp Column
            text_col = tk.Frame(row, bg=self.theme["card"])
            text_col.pack(side=tk.LEFT, fill=tk.X, expand=True)

            title_lbl = tk.Label(
                text_col,
                text=task["title"],
                bg=self.theme["card"],
                fg=self.theme["text_faint"] if is_done else self.theme["text_bright"],
                font=(self.font_family, 9, "overstrike" if is_done else "normal"),
                wraplength=title_wrap,
                justify=tk.LEFT,
                anchor="w",
            )
            title_lbl.pack(fill=tk.X, anchor="w")

            created_str = task.get("created_at", "")
            if created_str:
                ts_lbl = tk.Label(
                    text_col,
                    text=f"Created: {created_str}",
                    bg=self.theme["card"],
                    fg=self.theme["text_faint"],
                    font=(self.font_family, 7),
                    anchor="w",
                    wraplength=title_wrap,
                )
                ts_lbl.pack(fill=tk.X, anchor="w", pady=(2, 0))

    def run(self) -> None:
        self.root.mainloop()


if __name__ == "__main__":
    widget = TodoDesktopWidget()
    widget.run()
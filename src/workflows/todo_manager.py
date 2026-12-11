import argparse
import json
import os
import re
import shutil
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List
from dotenv import load_dotenv
from src.core.deadlines import extract_deadline, store_due
from src.core.llm_client import LocalLLMClient

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill


load_dotenv()

TODO_EXTRACTION_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "tasks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "Clean, actionable task title without deadline or status filler words.",
                    },
                    "priority": {
                        "type": "string",
                        "enum": ["High", "Medium", "Low"],
                    },
                    "due": {
                        "type": "string",
                        "description": "Explicit deadline if mentioned (e.g. '11-12-2026', 'Friday', 'EOD'). Empty string '' if none.",
                    },
                    "done": {
                        "type": "boolean",
                        "description": "True if the user states the task is already completed/done, otherwise false.",
                    },
                },
                "required": ["title", "priority", "due", "done"],
            },
        }
    },
    "required": ["tasks"],
}

INVALID_DUE_VALUES = {"not specified", "none", "n/a", "null", "unknown", "no deadline", "-"}


def get_todos_path() -> Path:
    path = Path(os.getenv("TODOS_FILE", "./data/todos.json"))
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text("[]", encoding="utf-8")
    return path


class _TodoLock:
    """Re-entrant lock for load -> change -> save cycles on the to-do file.

    It serialises threads in this process and, through a lock file next to todos.json, other
    processes too (the dashboard and the meeting / voice-note workflows all write to-dos).
    A lock file older than 30 s is treated as left behind by a crashed process.
    """

    def __init__(self) -> None:
        self._thread_lock = threading.RLock()
        self._depth = 0
        self._file: Path | None = None

    def __enter__(self) -> "_TodoLock":
        self._thread_lock.acquire()
        if self._depth == 0:
            self._file = self._acquire_file()
        self._depth += 1
        return self

    def __exit__(self, *exc_info) -> None:
        self._depth -= 1
        if self._depth == 0 and self._file is not None:
            try:
                self._file.unlink(missing_ok=True)
            except OSError:
                pass
            self._file = None
        self._thread_lock.release()

    @staticmethod
    def _acquire_file() -> Path | None:
        lock_path = get_todos_path().with_suffix(".lock")
        deadline = time.time() + 10
        while True:
            try:
                os.close(os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                return lock_path
            except FileExistsError:
                try:
                    if time.time() - lock_path.stat().st_mtime > 30:
                        lock_path.unlink(missing_ok=True)
                        continue
                except OSError:
                    pass
                if time.time() > deadline:
                    return None  # carry on without the file lock rather than hang
                time.sleep(0.05)
            except OSError:
                return None


TODO_LOCK = _TodoLock()


def load_todos() -> List[Dict[str, Any]]:
    """Read the to-do list. Never silently returns [] for a file that exists but cannot be read:
    callers write the list back, so an empty result would wipe the user's tasks."""
    path = get_todos_path()
    last_exc: Exception | None = None
    for _ in range(5):  # another process may be swapping the file in right now
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (json.JSONDecodeError, OSError) as exc:
            last_exc = exc
            time.sleep(0.05)
    if isinstance(last_exc, json.JSONDecodeError):
        try:
            if path.stat().st_size == 0:
                return []
            backup = path.with_name(f"{path.stem}.corrupt-{datetime.now():%Y%m%d_%H%M%S}{path.suffix}")
            shutil.copy2(path, backup)
            print(f"[WARN] {path.name} is not valid JSON; a copy was kept as {backup.name}.")
        except OSError:
            pass
        return []
    raise last_exc  # type: ignore[misc]


def save_todos(todos: List[Dict[str, Any]]) -> None:
    path = get_todos_path()
    data = json.dumps(todos, indent=2, ensure_ascii=False)
    # Write a temp file and swap it in, so readers never see a half-written list.
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(data, encoding="utf-8")
    for _ in range(10):
        try:
            os.replace(tmp, path)
            break
        except PermissionError:  # a reader has the file open for a moment
            time.sleep(0.05)
    else:
        path.write_text(data, encoding="utf-8")
        tmp.unlink(missing_ok=True)
    sync_todos_to_excel(todos)

def get_todos_excel_path() -> Path:
    path = Path(os.getenv("TODOS_EXCEL_FILE", "./data/todos.xlsx"))
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _extract_date_key(created_at: str) -> str:
    raw = (created_at or "").strip().split(" ")[0]
    for fmt in ("%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).strftime("%d-%m-%Y")
        except ValueError:
            continue
    return "Unknown Date"


def sync_todos_to_excel(todos: List[Dict[str, Any]]) -> None:
    """Write all tasks to ./data/todos.xlsx with Posterama font, middle align, and centered columns (except Task)."""
    excel_path = get_todos_excel_path()
    wb = Workbook()
    ws = wb.active
    ws.title = "Tasks"

    headers = ["Date", "Task ID", "Task", "Priority", "Deadline", "Status", "Created At"]
    ws.append(headers)

    header_fill = PatternFill(start_color="1E1E2E", end_color="1E1E2E", fill_type="solid")
    header_font = Font(name="Posterama", size=11, bold=True, color="FFFFFF")
    body_font = Font(name="Posterama", size=10)

    # Group tasks by creation date (chronological order)
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for task in todos:
        date_key = _extract_date_key(task.get("created_at", ""))
        grouped.setdefault(date_key, []).append(task)

    def _sort_date(d: str) -> datetime:
        try:
            return datetime.strptime(d, "%d-%m-%Y")
        except ValueError:
            return datetime.max

    sorted_dates = sorted(grouped.keys(), key=_sort_date)

    for idx, date_key in enumerate(sorted_dates):
        if idx > 0:
            ws.append([])  # Blank spacer row between different dates

        for task in grouped[date_key]:
            status_str = "Completed" if task.get("done", False) else "Pending"
            ws.append(
                [
                    date_key,
                    task.get("id", ""),
                    task.get("title", ""),
                    task.get("priority", "Medium"),
                    _clean_due(task.get("due", "")),
                    status_str,
                    task.get("created_at", ""),
                ]
            )

    # Apply Posterama font, Middle vertical alignment, and Center horizontal alignment (except column 3: "Task")
    for row_idx, row in enumerate(ws.iter_rows(min_row=1, max_row=ws.max_row, min_col=1, max_col=len(headers)), start=1):
        for col_idx, cell in enumerate(row, start=1):
            is_task_col = (col_idx == 3)  # Column C ("Task")
            horiz_align = "left" if is_task_col else "center"
            cell.alignment = Alignment(
                horizontal=horiz_align,
                vertical="center",
                wrap_text=is_task_col,
            )
            if row_idx == 1:
                cell.fill = header_fill
                cell.font = header_font
            else:
                cell.font = body_font

    # Auto-fit column widths
    col_widths = {"A": 15, "B": 13, "C": 48, "D": 13, "E": 17, "F": 15, "G": 21}
    for col_letter, width in col_widths.items():
        ws.column_dimensions[col_letter].width = width

    try:
        wb.save(excel_path)
    except PermissionError:
        pass



def _clean_due(raw_due: str) -> str:
    val = (raw_due or "").strip()
    return "" if val.lower() in INVALID_DUE_VALUES else val


def add_tasks_from_prompt(prompt_text: str, created_date: str | None = None) -> List[Dict[str, Any]]:
    """Extract one or more actionable tasks from natural language using the local LLM."""
    client = LocalLLMClient(task="todo")
    if not client.is_alive():
        raise RuntimeError(f"Ollama server is not reachable at {client.base_url}. Run 'make serve' first.")

    system_prompt = (
        "You extract structured to-do tasks from natural language. "
        "Strip deadline and status phrases from 'title'. "
        "Put any mentioned deadline into 'due' (keep dates as DD-MM-YYYY). "
        "Set 'done' to true only if the input explicitly says the task is already completed/done."
    )
    user_prompt = f"Extract all to-do tasks from this input:\n\n{prompt_text}"

    result = client.generate_json(
        prompt=user_prompt,
        schema=TODO_EXTRACTION_SCHEMA,
        system_prompt=system_prompt,
    )

    new_items: List[Dict[str, Any]] = []
    date_part = created_date or datetime.now().strftime("%d-%m-%Y")
    now_str = f"{date_part} {datetime.now().strftime('%H:%M')}"

    for item in result.get("tasks", []):
        title = str(item.get("title", "")).strip()
        if not title:
            continue
        new_items.append(
            {
                "id": str(uuid.uuid4())[:8],
                "title": title,
                "priority": item.get("priority", "Medium"),
                "due": _clean_due(item.get("due", "")),
                "done": bool(item.get("done", False)),
                "created_at": now_str,
            }
        )
    _apply_written_deadlines(prompt_text, new_items)

    # The LLM call above is slow and happens outside the lock; only the quick read-modify-write is locked.
    with TODO_LOCK:
        todos = load_todos()
        todos.extend(new_items)
        save_todos(todos)
    return new_items


def _apply_written_deadlines(prompt_text: str, items: List[Dict[str, Any]]) -> None:
    """Small local models invent deadlines (and cannot resolve 'today'): keep only dates the text really contains."""
    if not items:
        return
    lines = [ln for ln in re.split(r"[\r\n;]+", prompt_text or "") if ln.strip()]
    if len(lines) == len(items):
        dues = [store_due(extract_deadline(ln)) for ln in lines]
    elif extract_deadline(prompt_text) is None:
        dues = [""] * len(items)
    else:
        return  # several tasks, one deadline somewhere: cannot tell which, keep the LLM's answer
    for item, due in zip(items, dues):
        item["due"] = due



def toggle_task(task_id: str) -> None:
    with TODO_LOCK:
        todos = load_todos()
        for t in todos:
            if t.get("id") == task_id:
                t["done"] = not t.get("done", False)
                save_todos(todos)
                return


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage local To-Do tasks via AI prompt.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    add_parser = subparsers.add_parser("add", help="Add tasks from natural language text")
    add_parser.add_argument("prompt", nargs="+", help="Natural language task description")

    subparsers.add_parser("list", help="List all current tasks")

    args = parser.parse_args()

    if args.command == "add":
        raw_text = " ".join(args.prompt).strip()
        added = add_tasks_from_prompt(raw_text)
        print(f"Added {len(added)} task(s):")
        for t in added:
            due_str = f" | Deadline: {t['due']}" if t["due"] else ""
            print(f"  - [{t['priority']}] {t['title']}{due_str}")

    elif args.command == "list":
        todos = load_todos()
        if not todos:
            print("No tasks in your to-do list.")
            return
        for t in todos:
            mark = "x" if t.get("done") else " "
            due_str = f" | Deadline: {t['due']}" if t.get("due") else ""
            print(f"[{mark}] ({t['id']}) [{t['priority']}] {t['title']}{due_str} (Created: {t.get('created_at', '')})")


if __name__ == "__main__":
    main()

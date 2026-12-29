"""Stage 7.4 read-only project tools for Code Chat, plus Stage 7.5 edit proposals.

The model can only propose edits (create_file / edit_file). Nothing is written until apply_proposal() runs,
which the user triggers with Approve; undo() restores the backup taken just before.

shortcut: plain-text search with a line-by-line regex, no index, fine for a small project; upgrade to ripgrep if slow.
shortcut: undo keeps no check for later edits to the same file, upgrade to a conflict check if needed.
"""
import difflib
import os
import re
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

MAX_STEPS = 6  # tool rounds per question; the model must answer before this
MAX_READ_CHARS = 12000
MAX_FILE_BYTES = 1_000_000
MAX_RESULTS = 200  # list entries
MAX_MATCHES = 50  # search hits
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", "data", "models", ".mypy_cache"}
SECRET_SUFFIXES = (".pem", ".key", ".pfx", ".p12", ".kdbx")


@dataclass
class Proposal:
    id: int
    kind: str  # "create" or "edit"
    rel: str
    old: str  # file text before the change ("" for a new file)
    new: str  # file text after the change

    @property
    def diff(self) -> str:
        return "".join(difflib.unified_diff(
            self.old.splitlines(keepends=True), self.new.splitlines(keepends=True),
            f"a/{self.rel}", f"b/{self.rel}",
        ))


def _is_secret(path: Path) -> bool:
    name = path.name.lower()
    return name.startswith(".env") or name.startswith("id_") or name.endswith(SECRET_SUFFIXES)


def resolve_inside(root: Path, rel: str) -> Path:
    """The path `rel` under `root`. Raises PermissionError if it escapes the folder or names a secret file."""
    root = root.resolve()
    target = (root / rel).resolve()  # resolve() follows symlinks, so a link out of the folder is caught here
    if not target.is_relative_to(root):
        raise PermissionError("path is outside the project folder")
    if any(_is_secret(Path(part)) for part in target.relative_to(root).parts):
        raise PermissionError("secret files are not shared with the model")
    return target


def _walk(root: Path, base: Path):
    """Project files under `base`, skipping build/vendor folders, secrets and links that point outside `root`."""
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not _is_secret(Path(d)))
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if not _is_secret(path) and path.resolve().is_relative_to(root):
                yield path


def _tool(name: str, description: str, props: Dict[str, str], required: tuple = ()) -> Dict[str, Any]:
    return {"type": "function", "function": {
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": {k: {"type": "string", "description": d} for k, d in props.items()},
            "required": list(required),
        },
    }}


TOOLS = [
    _tool("list_files", "List project files under a folder (relative path, '.' for the root).",
          {"folder": "Relative folder, e.g. src"}),
    _tool("search_files", "Search project text files; returns file:line matches.",
          {"pattern": "Text or regular expression to search for"}, ("pattern",)),
    _tool("read_file", "Read one project file (relative path).",
          {"path": "Relative file path, e.g. src/app.py"}, ("path",)),
    _tool("edit_file", "Propose replacing one exact block of text in a project file. The user must approve it.",
          {"path": "Relative file path", "old_text": "Exact text copied from the file, with indentation",
           "new_text": "Replacement text"}, ("path", "old_text", "new_text")),
    _tool("create_file", "Propose a new project file. The user must approve it.",
          {"path": "Relative path of the new file", "content": "Full file content"}, ("path", "content")),
]


def _list(root: Path, folder: str) -> str:
    base = resolve_inside(root, folder)
    if not base.is_dir():
        raise ValueError("not a folder")
    names = [p.relative_to(root).as_posix() for p in _walk(root, base)]
    return "\n".join(names[:MAX_RESULTS]) or "(no files)"


def _search(root: Path, pattern: str) -> str:
    regex = re.compile(pattern, re.IGNORECASE)
    hits = []
    for path in _walk(root, root):
        if path.stat().st_size > MAX_FILE_BYTES:
            continue
        raw = path.read_bytes()
        if b"\0" in raw:  # binary file
            continue
        for number, line in enumerate(raw.decode("utf-8", "ignore").splitlines(), 1):
            if regex.search(line):
                hits.append(f"{path.relative_to(root).as_posix()}:{number}: {line.strip()[:200]}")
                if len(hits) >= MAX_MATCHES:
                    return "\n".join(hits)
    return "\n".join(hits) or "(no matches)"


def _read(root: Path, rel: str) -> str:
    target = resolve_inside(root, rel)
    if not target.is_file():
        raise ValueError("not a file")
    if target.stat().st_size > MAX_FILE_BYTES:
        raise ValueError("file is too large to read")
    text = target.read_text(encoding="utf-8", errors="ignore")
    return text[:MAX_READ_CHARS] + ("\n...[truncated]" if len(text) > MAX_READ_CHARS else "")


def _propose(root: Path, name: str, args: Dict[str, Any], proposals: List[Proposal]) -> str:
    """Queue an edit or new file for the user to approve. Nothing is written here."""
    target = resolve_inside(root, str(args.get("path") or ""))
    if name == "create_file":
        if target.exists():
            raise ValueError("file already exists; use edit_file")
        old, new, kind = "", str(args.get("content") or "").replace("\r\n", "\n"), "create"
    else:
        if not target.is_file():
            raise ValueError("not a file")
        try:
            current = target.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("file is not UTF-8 text")
        eol = "\r\n" if "\r\n" in current else "\n"  # keep the file's own line endings
        old_text = str(args.get("old_text") or "").replace("\r\n", "\n").replace("\n", eol)
        new_text = str(args.get("new_text") or "").replace("\r\n", "\n").replace("\n", eol)
        found = current.count(old_text) if old_text else 0
        if found != 1:
            raise ValueError(f"old_text must match the file exactly once (found {found})")
        old, new, kind = current, current.replace(old_text, new_text, 1), "edit"
    if new == old:
        raise ValueError("no change")
    proposal = Proposal(len(proposals) + 1, kind, target.relative_to(root.resolve()).as_posix(), old, new)
    proposals.append(proposal)
    return (f"Proposed {kind} for {proposal.rel} (#{proposal.id}). It is not applied until the user approves; "
            "do not say it is done.")


def run_tool(root: Path, name: str, args: Any, proposals: Optional[List[Proposal]] = None) -> str:
    """Run one tool call. Errors come back as text so the model can recover instead of the chat failing.
    Edit tools need a `proposals` list; without one (read-only use) they are refused."""
    args = args if isinstance(args, dict) else {}
    try:
        if name == "list_files":
            return _list(root, str(args.get("folder") or "."))
        if name == "search_files":
            return _search(root, str(args.get("pattern") or ""))
        if name == "read_file":
            return _read(root, str(args.get("path") or ""))
        if name in ("edit_file", "create_file"):
            if proposals is None:
                return "Error: changes are not allowed here."
            return _propose(root, name, args, proposals)
        return f"Error: unknown tool '{name}'."
    except Exception as exc:
        return f"Error: {exc}"


def describe_call(name: str, args: Any) -> str:
    """Short status line shown in the chat while a tool runs."""
    args = args if isinstance(args, dict) else {}
    if name == "list_files":
        return f"Listing {args.get('folder') or 'project'}…"
    if name == "search_files":
        return f"Searching for '{args.get('pattern', '')}'…"
    if name == "read_file":
        return f"Reading {args.get('path', '')}…"
    if name == "edit_file":
        return f"Proposing an edit to {args.get('path', '')}…"
    if name == "create_file":
        return f"Proposing a new file {args.get('path', '')}…"
    return "Working…"


def apply_proposal(root: Path, proposal: Proposal, backup_dir: Path) -> Dict[str, Any]:
    """Write an approved proposal. Keeps a backup of the old file so undo() can restore it."""
    target = resolve_inside(root, proposal.rel)
    if proposal.kind == "create":
        if target.exists():
            raise ValueError("file was created since the proposal")
        record = {"path": target, "created": True, "backup": None}
    else:
        if not target.is_file() or target.read_bytes().decode("utf-8") != proposal.old:
            raise ValueError("file changed since the proposal; ask again")
        backup = backup_dir / f"{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}" / proposal.rel
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, backup)
        record = {"path": target, "created": False, "backup": backup}
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(proposal.new.encode("utf-8"))
    return record


def undo(record: Dict[str, Any]) -> None:
    """Put back what apply_proposal() changed."""
    if record["created"]:
        record["path"].unlink(missing_ok=True)
    else:
        shutil.copy2(record["backup"], record["path"])


def _self_check() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        (root / "src").mkdir()
        (root / "src" / "app.py").write_text("def run():\n    return 42\n", encoding="utf-8")
        (root / ".env").write_text("KEY=secret", encoding="utf-8")
        (root / "secret.pem").write_text("x", encoding="utf-8")
        for bad in ("../outside.txt", ".env", "src/../.env", "secret.pem"):
            try:
                resolve_inside(root, bad)
            except PermissionError:
                continue
            raise AssertionError(f"not refused: {bad}")
        listing = run_tool(root, "list_files", {"folder": "."})
        assert "src/app.py" in listing and ".env" not in listing and "secret.pem" not in listing
        assert "src/app.py:2:" in run_tool(root, "search_files", {"pattern": "return"})
        assert "return 42" in run_tool(root, "read_file", {"path": "src/app.py"})
        assert run_tool(root, "read_file", {"path": ".env"}).startswith("Error:")
        assert run_tool(root, "nope", {}).startswith("Error:")
        print("PASS  code_tools: path guard, list, search, read")

        app = root / "src" / "app.py"
        proposals: List[Proposal] = []
        backups = Path(tempfile.mkdtemp())  # outside the project folder, removed below
        assert run_tool(root, "edit_file", {"path": "src/app.py", "old_text": "return 42",
                                            "new_text": "return 43"}, proposals).startswith("Proposed")
        assert "return 42" in app.read_text(encoding="utf-8")  # proposing changes nothing
        assert "-    return 42" in proposals[0].diff and "+    return 43" in proposals[0].diff
        record = apply_proposal(root, proposals[0], backups)
        assert "return 43" in app.read_text(encoding="utf-8")
        undo(record)
        assert "return 42" in app.read_text(encoding="utf-8")
        assert run_tool(root, "create_file", {"path": "src/new.py", "content": "x = 1\n"}, proposals).startswith("Proposed")
        assert not (root / "src" / "new.py").exists()
        record = apply_proposal(root, proposals[-1], backups)
        assert (root / "src" / "new.py").exists()
        undo(record)
        assert not (root / "src" / "new.py").exists()
        assert run_tool(root, "edit_file", {"path": "src/app.py", "old_text": "return 42",
                                            "new_text": "x"}, None).startswith("Error:")
        assert run_tool(root, "edit_file", {"path": "src/app.py", "old_text": "zzz",
                                            "new_text": ""}, proposals).startswith("Error:")
        shutil.rmtree(backups, ignore_errors=True)
        print("PASS  code_tools: edit proposals, approve, undo, refusals")


if __name__ == "__main__":
    _self_check()

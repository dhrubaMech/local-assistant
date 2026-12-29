"""Stage 7.4: read-only project tools for Code Chat (list, search, read). Nothing here writes to disk.

shortcut: plain-text search with a line-by-line regex, no index, fine for a small project; upgrade to ripgrep if slow.
"""
import os
import re
from pathlib import Path
from typing import Any, Dict

MAX_STEPS = 6  # tool rounds per question; the model must answer before this
MAX_READ_CHARS = 12000
MAX_FILE_BYTES = 1_000_000
MAX_RESULTS = 200  # list entries
MAX_MATCHES = 50  # search hits
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", "data", "models", ".mypy_cache"}
SECRET_SUFFIXES = (".pem", ".key", ".pfx", ".p12", ".kdbx")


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


def run_tool(root: Path, name: str, args: Any) -> str:
    """Run one tool call. Errors come back as text so the model can recover instead of the chat failing."""
    args = args if isinstance(args, dict) else {}
    try:
        if name == "list_files":
            return _list(root, str(args.get("folder") or "."))
        if name == "search_files":
            return _search(root, str(args.get("pattern") or ""))
        if name == "read_file":
            return _read(root, str(args.get("path") or ""))
        return f"Error: unknown tool '{name}'."
    except Exception as exc:
        return f"Error: {exc}"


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


if __name__ == "__main__":
    _self_check()

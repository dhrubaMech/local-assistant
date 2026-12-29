"""Tests for Code Chat: path guard, read tools, edit proposals/approve/undo, session isolation, and tool loop.

Run from the project root:
    python -m tests.test_code_chat
"""
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List

import requests as req

from src.workflows.code_chat import DEFAULT_CODE_CONTEXT_WINDOW, FINAL_NOTE, CodeChatSession
from src.workflows.code_tools import MAX_STEPS, Proposal, apply_proposal, resolve_inside, run_tool, undo
from src.workflows.general_query import LocalChatSession


class _FakeStream:
    def __init__(self, lines: List[bytes]) -> None:
        self._lines = lines

    def __enter__(self) -> "_FakeStream":
        return self

    def __exit__(self, *exc: Any) -> bool:
        return False

    def raise_for_status(self) -> None:
        pass

    def iter_lines(self):
        return iter(self._lines)


def test_code_tools() -> None:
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
        backups = Path(tempfile.mkdtemp())
        try:
            assert run_tool(root, "edit_file", {"path": "src/app.py", "old_text": "return 42",
                                                "new_text": "return 43"}, proposals).startswith("Proposed")
            assert "return 42" in app.read_text(encoding="utf-8")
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
            print("PASS  code_tools: edit proposals, approve, undo, refusals")
        finally:
            shutil.rmtree(backups, ignore_errors=True)


def test_code_chat_session_and_loop() -> None:
    prev_dir = os.environ.get("DATA_DIR")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            code, reopened = CodeChatSession(), CodeChatSession()
            os.environ["DATA_DIR"] = tmp
            assert code.client.task == "code"
            assert code._num_ctx() == DEFAULT_CODE_CONTEXT_WINDOW
            code.transcript = [
                {"role": "user", "content": "Write is_leap", "text": "Write is_leap"},
                {"role": "assistant", "content": "```python\ndef is_leap(y): ...\n```"},
            ]
            saved = code.save()
            assert saved is not None and saved.parent.name == "code_chats"
            assert [c["id"] for c in CodeChatSession.list_chats()] == [code.chat_id]
            assert LocalChatSession.list_chats() == []

            reopened.load(code.chat_id)
            assert reopened.chat_id == code.chat_id
            assert len(reopened.transcript) == 2
            print("PASS  CodeChatSession isolation, save/load, and context window check")

            sent: List[Dict[str, Any]] = []
            tool_line = json.dumps({"message": {"content": "", "tool_calls": [
                {"function": {"name": "list_files", "arguments": {"folder": "."}}}]}, "done": True}).encode()
            final_line = json.dumps({"message": {"content": "Done."}, "done": True}).encode()

            def fake_post(url: str, **kwargs: Any) -> _FakeStream:
                sent.append(kwargs["json"])
                return _FakeStream([final_line] if "tools" not in kwargs["json"] else [tool_line])

            code.client._refresh_config = lambda: None
            code.client.is_alive = lambda: True
            real_post, req.post = req.post, fake_post
            try:
                reply = code.ask_with_tools("list the files", Path(tmp), lambda: False)
                assert reply == "Done." and len(sent) == MAX_STEPS and "tools" not in sent[-1]
                assert sent[-1]["messages"][-1]["content"] == FINAL_NOTE
                sent.clear()
                reply = code.ask_with_tools("again", Path(tmp), lambda: len(sent) >= 1)
                assert reply == "Stopped." and len(sent) == 1
            finally:
                req.post = real_post
            print("PASS  code tool loop: step limit ends with a tool-free answer; Stop works")
    finally:
        if prev_dir is None:
            os.environ.pop("DATA_DIR", None)
        else:
            os.environ["DATA_DIR"] = prev_dir


if __name__ == "__main__":
    test_code_tools()
    test_code_chat_session_and_loop()

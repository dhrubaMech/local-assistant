"""Code chat session: own prompt, model, context window and history (7.2), with optional read-only project tools (7.4).

Uses `LLM_MODEL_CODE` (falls back to `LLM_MODEL`) and `LLM_CODE_CONTEXT_WINDOW` (default 16384),
saving conversations to `data/code_chats` so General Chat history is untouched.
"""
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import requests

from src.core.llm_client import strip_think_tags
from src.workflows.code_tools import MAX_STEPS, TOOLS, Proposal, describe_call, run_tool
from src.workflows.general_query import LocalChatSession

DEFAULT_CODE_CONTEXT_WINDOW = 16384

CODE_SYSTEM_PROMPT = (
    "You are a concise, accurate local coding assistant. "
    "Give direct technical answers, use fenced Markdown code blocks with language tags, "
    "prefer minimal diffs over full rewrites, and do not guess file contents you have not been given."
)
FINAL_NOTE = (
    "Tool limit reached. Stop using tools and answer now with what you have, "
    "and say what you could not check."
)
TOOLS_NOTE = (
    "You can list, search and read files in the project folder with the tools. "
    "Read a file before you say what it contains. To change code, use edit_file or create_file: "
    "they are proposals the user must approve, so do not say a change is applied."
)


class CodeChatSession(LocalChatSession):
    CHAT_FOLDER = "code_chats"
    TASK = "code"

    def __init__(self, system_prompt: str = CODE_SYSTEM_PROMPT) -> None:
        super().__init__(system_prompt=system_prompt)

    def _num_ctx(self) -> int:
        raw = os.getenv("LLM_CODE_CONTEXT_WINDOW", str(DEFAULT_CODE_CONTEXT_WINDOW)).strip()
        try:
            value = int(raw)
            return value if value > 0 else DEFAULT_CODE_CONTEXT_WINDOW
        except ValueError:
            return DEFAULT_CODE_CONTEXT_WINDOW

    def ask_with_tools(
        self,
        user_prompt: str,
        folder: Path,
        stop: Callable[[], bool],
        context_text: Optional[str] = None,
        context_name: str = "",
        progress: Optional[Callable[[str], None]] = None,
    ) -> str:
        """Answer with project tools. Tool steps are not saved; only the question and final answer are.
        Edit proposals for this answer are left in `self.proposals` (applied only after user approval)."""
        self.client._refresh_config()
        self.proposals: List[Proposal] = []
        if not self.client.is_alive():
            raise RuntimeError(f"Ollama server is not reachable at {self.client.base_url}. Run 'make serve' first.")

        full_prompt = user_prompt.strip()
        if context_text and context_text.strip():
            full_prompt = f"Reference Context:\n```\n{context_text.strip()}\n```\n\nQuestion:\n{full_prompt}"
        outgoing = self.client._apply_think_directive(full_prompt, self.client.think)
        head = (self.messages[:1] + [{"role": "system", "content": TOOLS_NOTE}]
                + self.messages[1:] + [{"role": "user", "content": outgoing}])

        turn: List[Dict[str, Any]] = []
        reply = ""
        last_action = ""
        timeout_s = float(os.getenv("LLM_TIMEOUT", "600"))
        for step in range(1, MAX_STEPS + 1):
            if stop():
                reply = "Stopped."
                break
            final = step == MAX_STEPS  # no tools on the last round: the model has to answer
            if progress:
                note = f"Step {step}/{MAX_STEPS} · " + ("Writing answer…" if final else "Thinking…")
                progress(f"{note} (last: {last_action})" if last_action else note)
            content_parts: List[str] = []
            calls: List[Dict[str, Any]] = []
            with requests.post(
                f"{self.client.base_url}/api/chat",
                stream=True,
                timeout=(10, timeout_s),
                json={
                    "model": self.client.model,
                    "messages": head + turn + ([{"role": "user", "content": FINAL_NOTE}] if final else []),
                    **({} if final else {"tools": TOOLS}),
                    "stream": True,
                    "think": self.client.think,
                    "options": {"temperature": 0.2, "num_ctx": self._num_ctx(), **self.client._device_options()},
                },
            ) as resp:
                resp.raise_for_status()
                for line in resp.iter_lines():
                    if stop():
                        reply = "Stopped."
                        break
                    if not line:
                        continue
                    obj = json.loads(line)
                    if obj.get("error"):
                        raise RuntimeError(str(obj["error"]))
                    msg = obj.get("message") or {}
                    if msg.get("content"):
                        content_parts.append(msg["content"])
                    if msg.get("tool_calls"):
                        calls.extend(msg["tool_calls"])
                    if obj.get("done"):
                        break
            if reply == "Stopped.":
                break
            raw_content = "".join(content_parts)
            if not calls:
                reply = strip_think_tags(raw_content)
                break
            turn.append({"role": "assistant", "content": raw_content, "tool_calls": calls})
            for call in calls:
                fn = call.get("function", {})
                name = fn.get("name", "")
                last_action = describe_call(name, fn.get("arguments")).rstrip("…")
                if progress:
                    progress(f"Step {step}/{MAX_STEPS} · {last_action}…")
                result = run_tool(folder, name, fn.get("arguments"), self.proposals)
                turn.append({"role": "tool", "tool_name": name, "content": result})
        else:
            reply = f"Stopped: the step limit ({MAX_STEPS} tool rounds) was reached. Ask a narrower question."

        self.messages.append({"role": "user", "content": full_prompt})
        self.messages.append({"role": "assistant", "content": reply})
        self._trim_history()
        stamp = datetime.now().isoformat(timespec="seconds")
        self.transcript.append(
            {"role": "user", "content": full_prompt, "text": user_prompt.strip(), "context": context_name, "time": stamp}
        )
        self.transcript.append({"role": "assistant", "content": reply, "model": self.client.model, "time": stamp})
        self.save()
        return reply


def _self_check() -> None:
    """Verify isolation between CodeChatSession and LocalChatSession using a temp DATA_DIR."""
    prev_dir = os.environ.get("DATA_DIR")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            # Creating a session reloads .env (override=True), so set DATA_DIR only after both exist.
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
    finally:
        if prev_dir is None:
            os.environ.pop("DATA_DIR", None)
        else:
            os.environ["DATA_DIR"] = prev_dir


if __name__ == "__main__":
    _self_check()

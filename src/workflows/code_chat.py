"""Stage 7.2: Separate coding chat session (own prompt, model, context window, and history folder).

Uses `LLM_MODEL_CODE` (falls back to `LLM_MODEL`) and `LLM_CODE_CONTEXT_WINDOW` (default 16384),
saving conversations to `data/code_chats` so General Chat history is untouched.
"""
import os
import tempfile

from src.workflows.general_query import LocalChatSession

DEFAULT_CODE_CONTEXT_WINDOW = 16384

CODE_SYSTEM_PROMPT = (
    "You are a concise, accurate local coding assistant. "
    "Give direct technical answers, use fenced Markdown code blocks with language tags, "
    "prefer minimal diffs over full rewrites, and do not guess file contents you have not been given."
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

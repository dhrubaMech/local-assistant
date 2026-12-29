import argparse
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
import requests
from src.core.llm_client import LocalLLMClient, strip_think_tags


DEFAULT_SYSTEM_PROMPT = (
    "You are a concise, accurate, offline AI assistant running locally on an Intel Core Ultra workstation. "
    "Give clear, direct answers. Use Markdown formatting for code blocks, lists, and tables when helpful."
)


class _VisibleText:
    """Turns streamed raw text into the text to show: hides <think>...</think> blocks and leading blanks."""

    _TAGS = ("<think>", "</think>")

    def __init__(self) -> None:
        self.raw = ""
        self._sent = 0

    def feed(self, piece: str) -> str:
        """Add a piece of raw text; return only the newly visible part."""
        self.raw += piece
        text = re.sub(r"<think>.*?</think>", "", self.raw, flags=re.DOTALL)
        if "</think>" in text:  # opening tag was swallowed by the template: what came before is reasoning
            text = text.split("</think>", 1)[-1]
        open_at = text.find("<think>")
        if open_at != -1:  # reasoning still being written
            text = text[:open_at]
        else:  # hold back a half-arrived tag such as "<thi" until we know what it is
            hold = 0
            for tag in self._TAGS:
                for n in range(len(tag) - 1, 0, -1):
                    if text.endswith(tag[:n]):
                        hold = max(hold, n)
                        break
            if hold:
                text = text[:-hold]
        text = text.lstrip()
        if len(text) < self._sent:  # earlier text turned out to be reasoning; the final answer replaces it
            self._sent = len(text)
            return ""
        new_text = text[self._sent:]
        self._sent = len(text)
        return new_text


def chats_dir(folder: str = "chats") -> Path:
    """Folder where every conversation is saved as <id>.json (reusable and human readable)."""
    return Path(os.getenv("DATA_DIR", "./data")).resolve() / folder


def _new_chat_id() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _safe_chat_id(chat_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "", chat_id or "")
    if not cleaned:
        raise ValueError("Invalid chat id.")
    return cleaned


class LocalChatSession:
    """A chat with memory. The full conversation is saved to disk after every answer.

    `messages` is what the model sees (system prompt plus the most recent turns);
    `transcript` is the complete conversation that gets saved and can be reopened later.
    """

    CHAT_FOLDER = "chats"
    TASK = "chat"

    def __init__(self, system_prompt: str = DEFAULT_SYSTEM_PROMPT) -> None:
        self.client = LocalLLMClient(task=self.TASK)
        self.system_prompt = system_prompt
        self.messages: List[Dict[str, str]] = [
            {"role": "system", "content": self.system_prompt}
        ]
        self.transcript: List[Dict[str, str]] = []
        self.chat_id = _new_chat_id()
        self.created = datetime.now().isoformat(timespec="seconds")
        self.project = ""  # project folder the chat worked in (Code Chat only), restored when reopened

    def reset(self) -> None:
        """Start a brand-new chat with no context. The previous chat stays saved on disk."""
        self.messages = [{"role": "system", "content": self.system_prompt}]
        self.transcript = []
        self.chat_id = _new_chat_id()
        self.created = datetime.now().isoformat(timespec="seconds")

    # --- persistence ---
    @property
    def title(self) -> str:
        for entry in self.transcript:
            if entry.get("role") == "user":
                text = " ".join((entry.get("text") or entry.get("content") or "").split())
                return (text[:60] + "…") if len(text) > 60 else (text or "Untitled chat")
        return "Untitled chat"

    def save(self) -> Optional[Path]:
        """Write the conversation to data/chats/<id>.json (atomic). Never raises: a save problem must not lose an answer."""
        if not self.transcript:
            return None
        try:
            folder = chats_dir(self.CHAT_FOLDER)
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"{_safe_chat_id(self.chat_id)}.json"
            data = {
                "version": 1,
                "id": self.chat_id,
                "title": self.title,
                "model": self.client.model,
                "created": self.created,
                "project": self.project,
                "updated": datetime.now().isoformat(timespec="seconds"),
                "messages": self.transcript,
            }
            tmp = path.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, path)
            return path
        except Exception as exc:
            print(f"[WARN] Could not save the chat: {exc}", file=sys.stderr)
            return None

    def load(self, chat_id: str) -> None:
        """Reopen a saved chat: the model remembers it (recent turns) and you can keep talking."""
        path = chats_dir(self.CHAT_FOLDER) / f"{_safe_chat_id(chat_id)}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        transcript = [
            m for m in data.get("messages", [])
            if isinstance(m, dict) and m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str)
        ]
        self.chat_id = _safe_chat_id(str(data.get("id") or chat_id))
        self.created = str(data.get("created") or datetime.now().isoformat(timespec="seconds"))
        self.project = str(data.get("project") or "")
        self.transcript = transcript
        recent = [{"role": m["role"], "content": m["content"]} for m in transcript[-12:]]
        if recent and recent[0]["role"] == "assistant":
            recent = recent[1:]
        self.messages = [{"role": "system", "content": self.system_prompt}] + recent

    @classmethod
    def list_chats(cls, limit: int = 60) -> List[Dict[str, Any]]:
        """Saved chats, newest first: [{id, title, updated, model, count}]."""
        folder = chats_dir(cls.CHAT_FOLDER)
        if not folder.exists():
            return []
        found: List[Dict[str, Any]] = []
        for path in folder.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                found.append(
                    {
                        "id": str(data.get("id") or path.stem),
                        "title": str(data.get("title") or "Untitled chat"),
                        "updated": str(data.get("updated") or ""),
                        "model": str(data.get("model") or ""),
                        "count": len(data.get("messages", [])) // 2,
                    }
                )
            except Exception:
                continue  # skip unreadable files
        found.sort(key=lambda c: c["updated"], reverse=True)
        return found[:limit]

    @classmethod
    def delete_chat(cls, chat_id: str) -> None:
        (chats_dir(cls.CHAT_FOLDER) / f"{_safe_chat_id(chat_id)}.json").unlink(missing_ok=True)

    def _num_ctx(self) -> int:
        return self.client.num_ctx

    def ask(
        self,
        user_prompt: str,
        context_text: Optional[str] = None,
        context_name: str = "",
        on_token: Optional[Callable[[str], None]] = None,
    ) -> str:
        """Send a query with conversation history to Ollama /api/chat.

        With `on_token`, the answer is streamed: the callback receives each new piece of visible text as it is
        generated (reasoning blocks are hidden). The full cleaned answer is still returned at the end.
        """
        self.client._refresh_config()
        if not self.client.is_alive():
            raise RuntimeError(self.client.offline_message())

        full_prompt = user_prompt.strip()
        if context_text and context_text.strip():
            full_prompt = f"Reference Context:\n```\n{context_text.strip()}\n```\n\nQuestion:\n{full_prompt}"

        # Keep the clean question in the history; /no_think (when Think is OFF) is only added to the request.
        self.messages.append({"role": "user", "content": full_prompt})
        outgoing_prompt = self.client._apply_think_directive(full_prompt, self.client.think)
        request_messages = self.messages[:-1] + [{"role": "user", "content": outgoing_prompt}]

        payload: Dict[str, Any] = {
            "model": self.client.model,
            "messages": request_messages,
            "stream": on_token is not None,
            "think": self.client.think,
            "options": {
                "temperature": 0.4,
                "num_ctx": self._num_ctx(),
                **self.client._device_options(),
            },
        }

        try:
            if on_token is None:
                resp = requests.post(f"{self.client.base_url}/api/chat", json=payload, timeout=180)
                resp.raise_for_status()
                raw_reply = resp.json().get("message", {}).get("content", "")
            else:
                raw_reply = self._stream_reply(payload, on_token)
        except Exception:
            self.messages.pop()  # the question was never answered: do not leave it dangling in the history
            raise
        reply = strip_think_tags(raw_reply)

        self.messages.append({"role": "assistant", "content": reply})
        self._trim_history()

        stamp = datetime.now().isoformat(timespec="seconds")
        self.transcript.append(
            {"role": "user", "content": full_prompt, "text": user_prompt.strip(), "context": context_name, "time": stamp}
        )
        self.transcript.append({"role": "assistant", "content": reply, "model": self.client.model, "time": stamp})
        self.save()
        return reply

    def _stream_reply(self, payload: Dict[str, Any], on_token: Callable[[str], None]) -> str:
        """POST with stream=True and forward visible text pieces to `on_token`. Returns the raw reply text."""
        shown = _VisibleText()
        # (connect, read): the read timeout also covers the wait for the first token, which is slow on a cold model.
        with requests.post(
            f"{self.client.base_url}/api/chat", json=payload, stream=True, timeout=(10, 300)
        ) as resp:
            resp.raise_for_status()
            for line in resp.iter_lines():
                if not line:
                    continue
                obj = json.loads(line)
                if obj.get("error"):
                    raise RuntimeError(str(obj["error"]))
                piece = (obj.get("message") or {}).get("content", "")
                if piece:
                    new_text = shown.feed(piece)
                    if new_text:
                        try:
                            on_token(new_text)
                        except Exception:
                            pass  # a display problem must not abort the answer
                if obj.get("done"):
                    break
        return shown.raw

    def _trim_history(self, keep_messages: int = 12) -> None:
        """Keep the system prompt plus the most recent messages so long chats stay inside the context window."""
        if len(self.messages) > keep_messages + 1:
            self.messages = [self.messages[0]] + self.messages[-keep_messages:]


def main() -> None:
    parser = argparse.ArgumentParser(description="Ask a general query or start an interactive local chat.")
    parser.add_argument("prompt", nargs="*", help="One-shot question. Omit to enter interactive chat mode.")
    parser.add_argument("--file", type=str, default=None, help="Optional text/code/markdown file as context")
    args = parser.parse_args()

    file_context = ""
    if args.file:
        p = Path(args.file)
        if not p.exists():
            print(f"[ERROR] Context file not found: {p}", file=sys.stderr)
            sys.exit(1)
        file_context = p.read_text(encoding="utf-8", errors="ignore")[:12000]  # keep it inside the context window

    session = LocalChatSession()

    if args.prompt:
        query = " ".join(args.prompt).strip()
        try:
            answer = session.ask(query, context_text=file_context)
            print(f"\n{answer}\n")
        except Exception as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            sys.exit(1)
        return

    # Interactive multi-turn CLI chat
    print(f"=== Local Assistant Chat ({session.client.model}) ===")
    print("Type your question and press Enter. Type 'clear' to reset memory or 'exit' to quit.\n")
    first_turn = True
    while True:
        try:
            user_input = input("You > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nExiting chat.")
            break

        if not user_input:
            continue
        if user_input.lower() in ("exit", "quit"):
            break
        if user_input.lower() == "clear":
            session.reset()
            print("[Chat memory cleared]\n")
            continue

        try:
            ctx = file_context if first_turn else None
            first_turn = False
            print("\nAssistant > ", end="", flush=True)
            session.ask(user_input, context_text=ctx, on_token=lambda t: print(t, end="", flush=True))
            print("\n")
        except Exception as exc:
            print(f"[ERROR] {exc}\n", file=sys.stderr)


if __name__ == "__main__":
    main()

"""Code Chat backend (Stage 7.3): a second chat next to General Chat, with its own session, history and signals.

Discussion only: the model gets no file access here. Attached files are sent as text, like General Chat.
"""
import time
from pathlib import Path

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtWidgets import QFileDialog

from src.workflows.code_chat import CodeChatSession

_MAX_CONTEXT_CHARS = 12000  # same cap as General Chat


class CodeChatBackend(QObject):
    chatMessage = Signal(str, str, str)
    chatCleared = Signal()
    chatAppend = Signal(str)
    chatReplaceLast = Signal(str)
    chatChanged = Signal()

    def __init__(self, host) -> None:
        super().__init__(host)
        self._host = host  # the main Backend: provides _spawn, _post, _log, _report_llm, modelLabel
        self._session = None
        self._busy = False
        self._id = ""
        self._context_name = ""
        self._context_text = ""
        self._history: list = []
        self._streaming = False
        self._folder = None  # project folder the model may read (read-only), set by pickFolder
        self._stop = False

    chatBusy = Property(bool, lambda self: self._busy, notify=chatChanged)
    folderName = Property(str, lambda self: self._folder.name if self._folder else "", notify=chatChanged)
    folderPath = Property(str, lambda self: str(self._folder) if self._folder else "", notify=chatChanged)
    chatId = Property(str, lambda self: self._id, notify=chatChanged)
    chatContext = Property(str, lambda self: self._context_name, notify=chatChanged)
    chatHistory = Property("QVariantList", lambda self: self._history, notify=chatChanged)

    def _get_session(self) -> CodeChatSession:
        if self._session is None:
            self._session = CodeChatSession()
        return self._session

    def _label(self) -> str:
        model = self._session.client.model if self._session else ""
        return f"Assistant ({self._host.modelLabel(model) or 'local model'})"

    def _set_context(self, name: str, text: str) -> None:
        self._context_name, self._context_text = name, text
        self.chatChanged.emit()

    @Slot()
    def attachFile(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            None, "Attach Code / Text File", "",
            "Code and text (*.py *.js *.ts *.cs *.java *.cpp *.c *.h *.go *.rs *.sql *.md *.txt *.json *.yaml *.yml *.toml *.log);;All files (*.*)",
        )
        if not path:
            return
        try:
            text = Path(path).read_text(encoding="utf-8", errors="ignore")[:_MAX_CONTEXT_CHARS]
        except OSError as exc:
            self._host._log(f"[Code] Could not read {Path(path).name}: {exc}", "err")
            return
        self._set_context(Path(path).name, text)

    @Slot()
    def clearContext(self) -> None:
        self._set_context("", "")

    @Slot()
    def pickFolder(self) -> None:
        path = QFileDialog.getExistingDirectory(None, "Pick the project folder the model may read (read-only)")
        if path:
            self._folder = Path(path)
            self.chatChanged.emit()
            self._host._log(f"[Code] Project folder: {path} (read-only).", "dim")

    @Slot()
    def stop(self) -> None:
        self._stop = True  # takes effect before the next model step

    @Slot()
    def refreshHistory(self) -> None:
        try:
            self._history = CodeChatSession.list_chats()
        except Exception as exc:
            self._host._log(f"[Code] Could not list saved chats: {exc}", "warn")
        self.chatChanged.emit()

    @Slot()
    def clearChat(self) -> None:
        if self._busy:
            return
        session = self._get_session()
        session.reset()
        self._set_context("", "")
        self._id = session.chat_id
        self.chatChanged.emit()
        self.chatCleared.emit()
        self._host._log("[Code] New chat started (previous chat saved in History).", "dim")

    @Slot(str)
    def loadChat(self, chat_id: str) -> None:
        if self._busy:
            return
        session = self._get_session()
        try:
            session.load(chat_id)
        except Exception as exc:
            self._host._log(f"[Code] Could not open that chat: {exc}", "err")
            return
        self._set_context("", "")
        self._id = session.chat_id
        self.chatCleared.emit()
        for entry in session.transcript:
            if entry.get("role") == "user":
                self.chatMessage.emit("You", "user", entry.get("text") or entry["content"])
            else:
                self.chatMessage.emit(self._label(), "assistant", entry["content"])
        self.chatChanged.emit()
        self._host._log(f"[Code] Reopened: {session.title}", "dim")

    @Slot(str)
    def deleteChat(self, chat_id: str) -> None:
        try:
            CodeChatSession.delete_chat(chat_id)
        except Exception as exc:
            self._host._log(f"[Code] Could not delete that chat: {exc}", "err")
            return
        if self._session is not None and self._session.chat_id == chat_id and not self._busy:
            self.clearChat()  # the open chat was deleted: continue with a fresh one
        self.refreshHistory()

    @Slot(str)
    def ask(self, question: str) -> None:
        q = (question or "").strip()
        if not q or self._busy:
            return
        context_text = self._context_text or None
        context_name = self._context_name if context_text else ""
        self.chatMessage.emit(f"You [with {context_name}]" if context_text else "You", "user", q)
        self._set_context("", "")
        self._streaming = False
        self._stop = False
        self._busy = True
        self.chatChanged.emit()
        host = self._host
        folder = self._folder

        def work() -> None:
            role = "assistant"
            pending: list = []
            last_flush = [0.0]

            def flush() -> None:
                text = "".join(pending)
                pending.clear()
                if text:
                    label = self._label()
                    host._post(lambda: self._on_chunk(label, text))

            def on_token(piece: str) -> None:
                # Batch to about 20 screen updates a second, like General Chat.
                pending.append(piece)
                now = time.perf_counter()
                if now - last_flush[0] >= 0.05:
                    last_flush[0] = now
                    flush()

            try:
                session = self._get_session()
                started = time.perf_counter()
                if folder is not None:
                    answer = session.ask_with_tools(q, folder, lambda: self._stop, context_text=context_text,
                                                    context_name=context_name)
                    host._log("[Code] Answered with project tools.", "ok")
                else:
                    answer = session.ask(q, context_text=context_text, context_name=context_name, on_token=on_token)
                    flush()
                    host._log("[Code] Answered.", "ok")
                host._report_llm("Code", started, "Answered", task="code")
            except Exception as exc:
                answer, role = f"Error: {exc}", "error"
                host._log(f"[Code] {exc}", "err")
            label = self._label()
            host._post(lambda: self._on_reply(label, role, answer))

        host._spawn(work)

    def _on_chunk(self, sender: str, text: str) -> None:
        if not self._streaming:
            self._streaming = True
            self.chatMessage.emit(sender, "assistant", text)
        else:
            self.chatAppend.emit(text)

    def _on_reply(self, sender: str, role: str, answer: str) -> None:
        if self._streaming and role == "assistant":
            self.chatReplaceLast.emit(answer)
        else:
            self.chatMessage.emit(sender, role, answer)
        self._streaming = False
        self._busy = False
        self._id = self._session.chat_id if self._session else ""
        self.chatChanged.emit()
        self.refreshHistory()

"""Code Chat backend (Stage 7.3): a second chat next to General Chat, with its own session, history and signals.

Discussion only: the model gets no file access here. Attached files are sent as text, like General Chat.
"""
import os
import time
from pathlib import Path

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtWidgets import QFileDialog

from src.workflows.code_chat import CodeChatSession
from src.workflows.code_tools import apply_proposal, undo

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
        self._pending: list = []  # edit proposals from the last answer, waiting for Approve / Reject
        self._undo: list = []  # applied changes, newest last
        self._auto_accept = False
        self._status = ""  # what the model is doing right now, e.g. "Reading src/app.py…"

    chatBusy = Property(bool, lambda self: self._busy, notify=chatChanged)
    canUndo = Property(bool, lambda self: bool(self._undo), notify=chatChanged)
    statusText = Property(str, lambda self: self._status, notify=chatChanged)
    autoAccept = Property(bool, lambda self: self._auto_accept, notify=chatChanged)
    pendingChanges = Property(
        "QVariantList",
        lambda self: [{"id": p.id, "path": p.rel, "kind": p.kind, "diff": p.diff} for p in self._pending],
        notify=chatChanged,
    )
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
            self._pending = []  # proposals were made against the old folder
            session = self._get_session()
            session.project = path
            session.save()  # remembers the folder for this chat (no-op until the chat has an answer)
            self.chatChanged.emit()
            self._host._log(f"[Code] Project folder: {path} (read-only).", "dim")

    @Slot()
    def toggleAutoAccept(self) -> None:
        self._auto_accept = not self._auto_accept
        self.chatChanged.emit()
        state = "ON (inside project folder only)" if self._auto_accept else "OFF"
        self._host._log(f"[Code] Auto-accept {state}.", "dim")

    @Slot()
    def stop(self) -> None:
        self._stop = True  # takes effect before the next model step

    def _backup_dir(self) -> Path:
        return Path(os.getenv("DATA_DIR", "./data")).resolve() / "code_backups"

    @Slot(int)
    def approve(self, pid: int) -> None:
        proposal = next((p for p in self._pending if p.id == pid), None)
        if proposal is None or self._folder is None:
            return
        try:
            record = apply_proposal(self._folder, proposal, self._backup_dir())
        except Exception as exc:
            self._host._log(f"[Code] Not applied: {exc}", "err")
            return
        self._pending.remove(proposal)
        self._undo.append(record)
        self._host._log(f"[Code] Applied change to {proposal.rel}. Undo is available.", "ok")
        self.chatChanged.emit()

    @Slot(int)
    def reject(self, pid: int) -> None:
        rejected = [p for p in self._pending if p.id == pid]
        self._pending = [p for p in self._pending if p.id != pid]
        for p in rejected:  # keep the suggestion in the chat so it can be copied by hand
            self.chatMessage.emit(
                f"Rejected {p.kind}: {p.rel}", "assistant",
                f"Rejected {p.kind} for `{p.rel}`. Copy it manually if you still want it:\n\n```diff\n{p.diff}```",
            )
        self.chatChanged.emit()

    @Slot()
    def undoLast(self) -> None:
        if not self._undo:
            return
        record = self._undo.pop()
        try:
            undo(record)
        except Exception as exc:
            self._undo.append(record)
            self._host._log(f"[Code] Undo failed: {exc}", "err")
            return
        self._host._log(f"[Code] Undone: {record['path'].name}.", "ok")
        self.chatChanged.emit()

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
        session.project = str(self._folder) if self._folder else ""
        self._pending = []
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
        # Restore the project folder this chat worked in; a folder that no longer exists is dropped.
        self._folder = Path(session.project) if session.project and Path(session.project).is_dir() else None
        self._pending = []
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
            proposals: list = []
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
                    answer = session.ask_with_tools(
                        q, folder, lambda: self._stop, context_text=context_text, context_name=context_name,
                        progress=lambda text: host._post(lambda t=text: self._set_status(t)),
                    )
                    proposals = list(session.proposals)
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
            host._post(lambda: self._on_reply(label, role, answer, proposals))

        host._spawn(work)

    def _on_chunk(self, sender: str, text: str) -> None:
        if not self._streaming:
            self._streaming = True
            self.chatMessage.emit(sender, "assistant", text)
        else:
            self.chatAppend.emit(text)

    def _set_status(self, text: str) -> None:
        self._status = text
        self.chatChanged.emit()

    def _on_reply(self, sender: str, role: str, answer: str, proposals: list) -> None:
        self._status = ""
        if self._streaming and role == "assistant":
            self.chatReplaceLast.emit(answer)
        else:
            self.chatMessage.emit(sender, role, answer)
        remaining = []
        if self._auto_accept and self._folder is not None and proposals:
            for p in proposals:
                try:
                    # apply_proposal enforces resolve_inside(): paths outside the project folder or secrets are refused.
                    record = apply_proposal(self._folder, p, self._backup_dir())
                    self._undo.append(record)
                    self._host._log(f"[Code] Auto-applied change to {p.rel}. Undo is available.", "ok")
                except Exception as exc:
                    self._host._log(f"[Code] Needs approval ({p.rel}): {exc}", "warn")
                    remaining.append(p)
        else:
            remaining = proposals
        self._pending = remaining  # only unapplied proposals from the last answer stay open
        self._streaming = False
        self._busy = False
        self._id = self._session.chat_id if self._session else ""
        self.chatChanged.emit()
        self.refreshHistory()

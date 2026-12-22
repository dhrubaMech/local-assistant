import argparse
import os
import queue
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pyaudiowpatch as pyaudio
from dotenv import load_dotenv

from src.core.audio_capture import LocalVoiceTranscriber
from src.core.llm_client import LocalLLMClient
from src.workflows.todo_manager import add_tasks_from_prompt


load_dotenv()

# Room reserved for the structured MoM answer, and the longest wait for transcription to catch up after Stop.
MOM_MAX_TOKENS = 1536
MAX_FLUSH_WAIT_S = 900


def _day_dir(now: datetime) -> Path:
    """Each day's MoM, lecture notes and live transcripts go in NOTES_DIR/DD-MM-YYYY/."""
    path = Path(os.getenv("NOTES_DIR", "./data/notes")) / now.strftime("%d-%m-%Y")
    path.mkdir(parents=True, exist_ok=True)
    return path

MOM_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "meeting_title": {
            "type": "string",
            "description": "Concise title summarizing the meeting topic.",
        },
        "executive_summary": {
            "type": "string",
            "description": "2-4 sentence summary of the overall discussion and outcome.",
        },
        "key_decisions": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Concrete decisions agreed upon during the call.",
        },
        "discussion_points": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Main topics, blockers, or technical updates discussed.",
        },
        "action_items": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Actionable follow-ups with owner and deadline if mentioned.",
        },
    },
    "required": [
        "meeting_title",
        "executive_summary",
        "key_decisions",
        "discussion_points",
        "action_items",
    ],
}


# --- Lecture notes: their own prompts and structure (study notes, not meeting minutes) ---
LECTURE_CHUNK_TOKENS = 900   # room for the notes of one transcript part
LECTURE_FINAL_TOKENS = 900   # overview, takeaways, review questions

LECTURE_CHUNK_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "sections": {
            "type": "array",
            "description": "Topics in the order they were taught.",
            "items": {
                "type": "object",
                "properties": {
                    "heading": {"type": "string", "description": "Short descriptive heading for the topic."},
                    "points": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Self-contained study notes: facts, steps, reasons, numbers, names.",
                    },
                },
                "required": ["heading", "points"],
            },
        },
        "key_concepts": {
            "type": "array",
            "description": "Terms the lecturer defined or explained.",
            "items": {
                "type": "object",
                "properties": {"term": {"type": "string"}, "explanation": {"type": "string"}},
                "required": ["term", "explanation"],
            },
        },
        "examples": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Commands, code, formulas and worked examples mentioned, written out exactly.",
        },
    },
    "required": ["sections", "key_concepts", "examples"],
}

LECTURE_CHUNK_SYSTEM = (
    "You are a diligent student writing study notes from an auto-generated speech-to-text transcript of one part "
    "of a lecture.\n"
    "- Capture every important fact, definition, step, number, name, command, formula and example the lecturer states. "
    "Do not summarise detail away.\n"
    "- Write each point as a complete, self-contained sentence or short phrase that you could revise from.\n"
    "- Group points under short descriptive headings, in the order they were taught.\n"
    "- Put definitions in key_concepts, and commands, code, formulas or worked examples in examples.\n"
    "- Ignore small talk, jokes, repeated words and filler.\n"
    "- The transcript may mis-hear technical terms: correct a term only when the context makes the right one clear.\n"
    "- Never add facts that were not said."
)

LECTURE_FINAL_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "lecture_title": {"type": "string", "description": "Concise title for the whole lecture."},
        "overview": {"type": "string", "description": "3-5 sentences: what the lecture teaches and why it matters."},
        "key_takeaways": {"type": "array", "items": {"type": "string"}, "description": "The 5-8 most important points."},
        "review_questions": {
            "type": "array",
            "items": {"type": "string"},
            "description": "6-10 questions that test understanding: some recall, some why/how.",
        },
        "further_study": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Topics, books or resources mentioned, or that clearly follow from the material.",
        },
    },
    "required": ["lecture_title", "overview", "key_takeaways", "review_questions", "further_study"],
}

LECTURE_FINAL_SYSTEM = (
    "You are a teaching assistant. From the outline of a lecture's notes, write the lecture title, a short overview, "
    "the key takeaways, review questions that test understanding, and further-study pointers. "
    "Use only what the outline supports."
)


def list_audio_devices() -> None:
    print("\n=== Available Windows Audio Devices (WASAPI) ===")
    with pyaudio.PyAudio() as p:
        wasapi_info = p.get_host_api_info_by_type(pyaudio.paWASAPI)
        default_speakers = p.get_device_info_by_index(wasapi_info["defaultOutputDevice"])
        default_mic = p.get_device_info_by_index(wasapi_info["defaultInputDevice"])

        print(f"  [AUTO LOOPBACK] {default_speakers['name']} (Captures Teams/System Audio)")
        print(f"  [AUTO MIC]      {default_mic['name']} (Captures Your Voice)\n")

        for i in range(p.get_device_count()):
            dev = p.get_device_info_by_index(i)
            if dev["hostApi"] == wasapi_info["index"] and dev["maxInputChannels"] > 0:
                tag = " [LOOPBACK]" if dev.get("isLoopbackDevice") else " [MIC]"
                print(f"  [{i}]{tag} {dev['name']} ({int(dev['defaultSampleRate'])} Hz)")
    print()


def _slugify(text: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9\s-]", "", text).strip().lower()
    return re.sub(r"[\s-]+", "_", clean)[:45] or "meeting_mom"


def _chunk_text(text: str, max_chars: int = 9000) -> List[str]:
    """Split long meeting transcripts into safe chunks that fit within LLM_CONTEXT_WINDOW."""
    words = text.split()
    chunks: List[str] = []
    current: List[str] = []
    length = 0
    for w in words:
        if length + len(w) + 1 > max_chars and current:
            chunks.append(" ".join(current))
            current = [w]
            length = len(w)
        else:
            current.append(w)
            length += len(w) + 1
    if current:
        chunks.append(" ".join(current))
    return chunks


def _chunk_budget(client: LocalLLMClient) -> int:
    """Characters of transcript that fit in one request next to the system prompt, schema and the answer."""
    return max(2000, int((client.num_ctx - 600 - MOM_MAX_TOKENS) * 2.2))


def _condense(client: LocalLLMClient, text: str, max_chars: int) -> str:
    """Summarise a long transcript until it fits one request (repeated passes for very long meetings)."""
    for round_no in range(1, 5):
        blocks = _chunk_text(text, max_chars=max_chars)
        if len(blocks) <= 1:
            return blocks[0] if blocks else text
        print(f"[LLM] Long transcript: condensing {len(blocks)} parts (pass {round_no})...")
        parts: List[str] = []
        for idx, block in enumerate(blocks, start=1):
            print(f"  Summarizing part {idx}/{len(blocks)}...")
            parts.append(
                client.generate_text(
                    prompt=f"Summarize key points, decisions, and action items from this meeting segment:\n\n{block}",
                    system_prompt="Be concise and preserve all names, technical details, decisions, and deadlines.",
                    max_tokens=700,
                )
            )
        text = "\n\n".join(parts)
    print("[WARN] The transcript is still very long after condensing; the earliest part may be trimmed.")
    return text[-max_chars:]


def _sync_action_items(actions: List[str]) -> None:
    print("[To-Do] Adding meeting action items to your To-Do list...")
    try:
        add_tasks_from_prompt("\n".join(actions))
    except Exception as exc:
        print(f"[WARN] MoM saved, but the To-Do sync failed: {exc}")


def _build_mom(
    client: LocalLLMClient,
    full_transcript: str,
    title_hint: str,
    notes_dir: Path,
    stamp: str,
    now: datetime,
    sync_todos: bool,
) -> Path:
    """Turn a transcript into the structured MoM markdown file (shared by live capture and --from-transcript)."""
    print("\n[LLM] Generating structured Minutes of Meeting (MoM)...")
    analysis_input = _condense(client, full_transcript, _chunk_budget(client))

    hint_text = f"Meeting Topic Hint: {title_hint}\n\n" if title_hint else ""
    mom_data = client.generate_json(
        prompt=f"{hint_text}Generate structured Minutes of Meeting from this transcript:\n\n{analysis_input}",
        schema=MOM_SCHEMA,
        system_prompt=(
            "You are an executive technical scribe. Extract clear meeting minutes with "
            "concrete decisions, discussion points, and actionable tasks."
        ),
        max_tokens=MOM_MAX_TOKENS,
    )

    final_title = title_hint.strip() or str(mom_data.get("meeting_title") or "Meeting")
    slug = _slugify(final_title)
    mom_path = notes_dir / f"MoM_{slug}_{stamp}.md"

    decisions_md = "\n".join(f"- {d}" for d in mom_data.get("key_decisions", [])) or "- None recorded"
    points_md = "\n".join(f"- {p}" for p in mom_data.get("discussion_points", [])) or "- None recorded"
    actions = mom_data.get("action_items", [])
    actions_md = "\n".join(f"- [ ] {a}" for a in actions) if actions else "- None recorded"

    md_output = (
        f"# Minutes of Meeting: {final_title}\n\n"
        f"**Date & Time:** {now.strftime('%d-%m-%Y %H:%M')}\n\n"
        f"## Executive Summary\n{mom_data.get('executive_summary', '')}\n\n"
        f"## Key Decisions\n{decisions_md}\n\n"
        f"## Discussion Points\n{points_md}\n\n"
        f"## Action Items\n{actions_md}\n\n"
        f"---\n"
        f"## Full Timestamped Transcript\n```text\n{full_transcript}\n```\n"
    )
    mom_path.write_text(md_output, encoding="utf-8")

    if sync_todos and actions:
        _sync_action_items(actions)
    return mom_path


_TRANSCRIPT_PREFIX = re.compile(r"^\[\d{2}:\d{2}:\d{2}\]\s*\[[^\]]*\]\s*", re.M)


def _chunk_notes(client: LocalLLMClient, chunk: str, label: str, topic: str, depth: int = 0) -> List[Dict[str, Any]]:
    """Study notes for one transcript part; if the answer is cut off, retry on the two halves."""
    try:
        return [client.generate_json(
            prompt=f"{topic}This is {label} of a lecture transcript. Write the study notes for it.\n\nTranscript:\n{chunk}",
            schema=LECTURE_CHUNK_SCHEMA,
            system_prompt=LECTURE_CHUNK_SYSTEM,
            max_tokens=LECTURE_CHUNK_TOKENS,
        )]
    except ValueError:
        if depth >= 2 or len(chunk) < 1500:
            raise
        mid = chunk.rfind(" ", 0, len(chunk) // 2)
        if mid < 1:
            mid = len(chunk) // 2
        return (_chunk_notes(client, chunk[:mid], label, topic, depth + 1)
                + _chunk_notes(client, chunk[mid:], label, topic, depth + 1))


def _merge_lecture_notes(parts: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, str]], List[str]]:
    """Join the per-part notes in lecture order: same heading in a row is one section, repeats are dropped."""
    sections: List[Dict[str, Any]] = []
    concepts: Dict[str, Dict[str, str]] = {}
    examples: List[str] = []
    for part in parts:
        for sec in part.get("sections") or []:
            heading = str(sec.get("heading") or "").strip() or "Notes"
            points = [str(p).strip() for p in sec.get("points") or [] if str(p).strip()]
            if not points:
                continue
            if sections and sections[-1]["heading"].lower() == heading.lower():
                sections[-1]["points"].extend(points)
            else:
                sections.append({"heading": heading, "points": points})
        for item in part.get("key_concepts") or []:
            term = str(item.get("term") or "").strip()
            if term:
                concepts.setdefault(term.lower(), {"term": term, "explanation": str(item.get("explanation") or "").strip()})
        for ex in part.get("examples") or []:
            ex = str(ex).strip()
            if ex and ex not in examples:
                examples.append(ex)
    return sections, list(concepts.values()), examples


def _build_lecture(
    client: LocalLLMClient, full_transcript: str, title_hint: str, notes_dir: Path, stamp: str, now: datetime,
) -> Path:
    """Turn a lecture transcript into study notes: notes per part (fast model), then a synthesis (main model)."""
    # Speaker tags and clock times are noise for a lecture; keep the words only.
    # Capture is the same as for meetings, so the mic also hears the speakers: when the speaker (loopback) lines
    # exist, drop the mic's "[You]" lines instead of taking the same speech twice. Mic-only sessions keep everything.
    speaker_lines = [
        ln for ln in full_transcript.splitlines()
        if _TRANSCRIPT_PREFIX.match(ln) and not re.match(r"\[[\d:]+\]\s*\[You\]", ln)
    ]
    source = "\n".join(speaker_lines) if speaker_lines else full_transcript
    spoken = " ".join(_TRANSCRIPT_PREFIX.sub("", source).split())
    topic = f"Lecture topic: {title_hint.strip()}\n" if title_hint.strip() else ""

    fast = LocalLLMClient(task="lecture_notes")
    budget = max(2000, int((fast.num_ctx - 500 - LECTURE_CHUNK_TOKENS) * 2.2))
    blocks = _chunk_text(spoken, max_chars=budget)
    print(f"\n[LLM] Taking lecture notes ({len(blocks)} part(s), model {fast.model})...")
    parts: List[Dict[str, Any]] = []
    for idx, block in enumerate(blocks, start=1):
        print(f"  Notes for part {idx}/{len(blocks)}...")
        try:
            parts.extend(_chunk_notes(fast, block, f"part {idx} of {len(blocks)}", topic))
        except Exception as exc:
            print(f"[WARN] Part {idx} could not be summarised and is only in the transcript: {exc}", file=sys.stderr)
    sections, concepts, examples = _merge_lecture_notes(parts)
    if not sections:
        raise ValueError("No notes could be produced from the transcript.")

    print(f"[LLM] Writing overview and review questions (model {client.model})...")
    outline = "\n".join(f"- {s['heading']}: {s['points'][0]}" for s in sections)
    outline += "\n\nKey terms: " + ", ".join(c["term"] for c in concepts[:40])
    outline = outline[:_chunk_budget(client)]
    final = client.generate_json(
        prompt=f"{topic}Outline of the notes taken from a lecture:\n\n{outline}",
        schema=LECTURE_FINAL_SCHEMA,
        system_prompt=LECTURE_FINAL_SYSTEM,
        max_tokens=LECTURE_FINAL_TOKENS,
    )

    title = title_hint.strip() or str(final.get("lecture_title") or "Lecture")
    notes_md = "\n\n".join(
        f"### {s['heading']}\n" + "\n".join(f"- {p}" for p in s["points"]) for s in sections
    )
    concepts_md = "\n".join(f"- **{c['term']}**: {c['explanation']}" for c in concepts) or "- None recorded"
    examples_md = "\n".join(f"- {e}" for e in examples) or "- None recorded"
    takeaways_md = "\n".join(f"- {t}" for t in final.get("key_takeaways") or []) or "- None recorded"
    questions_md = "\n".join(f"{n}. {q}" for n, q in enumerate(final.get("review_questions") or [], start=1)) or "- None recorded"
    study_md = "\n".join(f"- {s}" for s in final.get("further_study") or []) or "- None recorded"

    path = notes_dir / f"Lecture_{_slugify(title)}_{stamp}.md"
    path.write_text(
        f"# Lecture Notes: {title}\n\n"
        f"**Date & Time:** {now.strftime('%d-%m-%Y %H:%M')}\n\n"
        f"## Overview\n{final.get('overview', '')}\n\n"
        f"## Key Takeaways\n{takeaways_md}\n\n"
        f"## Notes\n{notes_md}\n\n"
        f"## Key Concepts\n{concepts_md}\n\n"
        f"## Examples, Commands & Formulas\n{examples_md}\n\n"
        f"## Review Questions\n{questions_md}\n\n"
        f"## Further Study\n{study_md}\n\n"
        f"---\n"
        f"<details><summary>Full transcript</summary>\n\n```text\n{full_transcript}\n```\n\n</details>\n",
        encoding="utf-8",
    )
    return path


class LiveMeetingRecorder:
    def __init__(
        self,
        device_index: Optional[int] = None,
        mic_index: Optional[int] = None,
        chunk_seconds: int = 25,
        lecture: bool = False,
    ) -> None:
        self.lecture = lecture
        self.device_index = device_index
        self.mic_index = mic_index
        self.chunk_seconds = chunk_seconds
        self.transcriber = LocalVoiceTranscriber()

        # Items: (audio, sample_rate, speaker_tag, time the chunk was captured)
        self._audio_queue: queue.Queue[Optional[Tuple[np.ndarray, int, str, datetime]]] = queue.Queue()
        self._transcript_lines: List[str] = []
        self._stop_event = threading.Event()
        self._paused = threading.Event()      # drop all audio (both streams)
        self._muted = threading.Event()       # drop the microphone ("You") only
        self._capture_live: List[str] = []    # tags of streams that opened
        self._capture_errors: List[str] = []  # why the others did not

    def _capture_wasapi_device(self, p: pyaudio.PyAudio, dev_index: int, speaker_tag: str) -> None:
        """Capture either a WASAPI loopback speaker device or a WASAPI microphone (16-bit, else 32-bit float or int)."""
        try:
            dev_info = p.get_device_info_by_index(dev_index)
            native_sr = int(dev_info["defaultSampleRate"])
            channels = max(1, int(dev_info["maxInputChannels"]))
            samples_per_chunk = native_sr * self.chunk_seconds

            buffer: List[np.ndarray] = []
            collected = 0
            dtype, scale = np.int16, 32768.0  # set to the format that actually opened, below

            def _callback(in_data: bytes, frame_count: int, time_info: dict, status: int) -> tuple:
                nonlocal buffer, collected
                if self._stop_event.is_set():
                    return (None, pyaudio.paComplete)
                if self._paused.is_set() or (self._muted.is_set() and speaker_tag == "You"):
                    if buffer:  # keep what was heard before the pause or mute, then drop audio until it is lifted
                        self._audio_queue.put((np.concatenate(buffer), native_sr, speaker_tag, datetime.now()))
                        buffer = []
                        collected = 0
                    return (None, pyaudio.paContinue)
                pcm = np.frombuffer(in_data, dtype=dtype).astype(np.float32) / scale
                mono = pcm.reshape(-1, channels).mean(axis=1) if channels > 1 else pcm
                buffer.append(mono.copy())
                collected += len(mono)
                if collected >= samples_per_chunk:
                    self._audio_queue.put((np.concatenate(buffer), native_sr, speaker_tag, datetime.now()))
                    buffer = []
                    collected = 0
                return (None, pyaudio.paContinue)

            print(f"[Audio] Capturing {speaker_tag}: '{dev_info['name']}' @ {native_sr} Hz ({channels}ch)")
            # WASAPI shared mode is picky about sample format and buffer size (USB speakers often mix in 24-bit/float),
            # so on "Unanticipated host error" try the next combination. Other sample rates were tried: -9997.
            stream = None
            last_exc: Optional[Exception] = None
            formats = (
                (pyaudio.paInt16, np.int16, 32768.0),
                (pyaudio.paFloat32, np.float32, 1.0),
                (pyaudio.paInt32, np.int32, 2147483648.0),
            )
            # Buffer size 0 lets the device pick its own period, which some USB audio devices insist on.
            for frames, (fmt, dtype, scale) in [(n, f) for n in (1024, 0) for f in formats]:
                try:
                    stream = p.open(
                        format=fmt,
                        channels=channels,
                        rate=native_sr,
                        input=True,
                        input_device_index=dev_index,
                        frames_per_buffer=frames,
                        stream_callback=_callback,
                    )
                    stream.start_stream()
                    break
                except Exception as exc:
                    last_exc = exc
                    if stream is not None:
                        stream.close()
                        stream = None
                    print(f"[Audio] {speaker_tag}: {np.dtype(dtype).name}, buffer {frames} failed ({exc}); trying the next one...")
            if stream is None:
                raise last_exc or RuntimeError("no usable audio format")

            self._capture_live.append(speaker_tag)
            while not self._stop_event.is_set() and stream.is_active():
                time.sleep(0.2)
            stream.stop_stream()
            stream.close()

            if buffer:
                self._audio_queue.put((np.concatenate(buffer), native_sr, speaker_tag, datetime.now()))
        except Exception as exc:
            self._capture_errors.append(f"{speaker_tag}: {exc}")
            print(f"[WARN] Audio capture error on '{speaker_tag}': {exc}", file=sys.stderr)

    def _transcribe_worker(self, live_log_path: Path) -> None:
        while True:
            item = self._audio_queue.get()
            if item is None:
                break
            chunk, orig_sr, speaker_tag, captured_at = item
            try:
                text = self.transcriber.transcribe_audio(chunk, orig_sr=orig_sr)
            except Exception as exc:
                # One bad chunk must not stop the worker, or the rest of the meeting is never transcribed.
                print(f"[WARN] Could not transcribe a {speaker_tag} chunk: {exc}", file=sys.stderr)
                continue
            if text:
                line = f"[{captured_at.strftime('%H:%M:%S')}] [{speaker_tag}] {text}"
                self._transcript_lines.append(line)
                print(f"  {line}")
                with live_log_path.open("a", encoding="utf-8") as f:
                    f.write(line + "\n")

    def run_session(self, title_hint: str = "", sync_todos: bool = False) -> Path:
        client = LocalLLMClient(task="lecture" if self.lecture else "meeting")
        if not client.is_alive():
            raise RuntimeError(f"Ollama server is not reachable at {client.base_url}. Run 'make serve' first.")

        # Pre-load Whisper (CPU or OpenVINO NPU/GPU) before starting live streams
        self.transcriber._get_backend()

        now = datetime.now()
        notes_dir = _day_dir(now)
        session_stamp = now.strftime("%Y%m%d_%H%M%S")
        live_log_path = notes_dir / f"live_transcript_{session_stamp}.txt"
        live_log_path.write_text(f"Live Transcript Started: {now.strftime('%d-%m-%Y %H:%M')}\n\n", encoding="utf-8")

        worker_thread = threading.Thread(target=self._transcribe_worker, args=(live_log_path,), daemon=True)
        worker_thread.start()

        with pyaudio.PyAudio() as p:
            wasapi_info = p.get_host_api_info_by_type(pyaudio.paWASAPI)
            mme_info = p.get_host_api_info_by_type(pyaudio.paMME)

            loopback_idx = self.device_index
            if loopback_idx is None:
                default_out = p.get_device_info_by_index(wasapi_info["defaultOutputDevice"])
                for loopback in p.get_loopback_device_info_generator():
                    if default_out["name"] in loopback["name"]:
                        loopback_idx = loopback["index"]
                        break

            # Use MME default mic (avoids Intel SST WASAPI exclusive lock during Teams calls)
            # Lecture and meeting capture are identical (some USB devices only open loopback next to the mic);
            # only the notes step differs.
            mic_idx = self.mic_index if self.mic_index is not None else mme_info["defaultInputDevice"]

            stream_threads: List[threading.Thread] = []
            if loopback_idx is not None:
                t_team = threading.Thread(
                    target=self._capture_wasapi_device,
                    args=(p, loopback_idx, "Team/Call"),
                    daemon=True,
                )
                stream_threads.append(t_team)
                t_team.start()

            if mic_idx is not None and mic_idx != loopback_idx:
                t_mic = threading.Thread(
                    target=self._capture_wasapi_device,
                    args=(p, mic_idx, "You"),
                    daemon=True,
                )
                stream_threads.append(t_mic)
                t_mic.start()

            def _wait_for_capture() -> None:
                for _ in range(50):
                    if self._capture_live or not any(t.is_alive() for t in stream_threads):
                        return
                    time.sleep(0.2)

            _wait_for_capture()

            # Fail fast instead of "recording" silence for the whole session.
            if not self._capture_live:
                self._stop_event.set()
                self._audio_queue.put(None)
                live_log_path.unlink(missing_ok=True)
                raise RuntimeError(
                    "No audio could be captured ("
                    + ("; ".join(self._capture_errors) or "no loopback or microphone device found")
                    + "). Check the Windows output device and that no app uses it in exclusive mode."
                )

            stop_requested = threading.Event()

            def _wait_for_stop() -> None:
                """stdin: the dashboard sends pause/resume/mute/unmute lines; Enter (or anything else) stops."""
                commands = {
                    "pause": (self._paused.set, "Paused: nothing is recorded until you resume"),
                    "resume": (self._paused.clear, "Resumed"),
                    "mute": (self._muted.set, "Microphone muted (speakers still captured)"),
                    "unmute": (self._muted.clear, "Microphone on"),
                }
                try:
                    while True:
                        word = sys.stdin.readline().strip().lower()
                        if word not in commands:
                            break
                        commands[word][0]()
                        print(f"[Meeting] {commands[word][1]}")
                except Exception:
                    pass
                stop_requested.set()

            threading.Thread(target=_wait_for_stop, daemon=True).start()

            print("\n========================================================")
            kind = "LECTURE" if self.lecture else "MEETING"
            print(f"  LIVE {kind} CAPTURE STARTED (Transcribing every {self.chunk_seconds}s)")
            print(f"  Press [ENTER] or click Stop in Dashboard to generate {'notes' if self.lecture else 'MoM'}...")
            print("========================================================\n")

            try:
                while not stop_requested.is_set():
                    time.sleep(0.2)
            except KeyboardInterrupt:
                pass

            print("\n[Meeting] Ending capture and flushing final audio chunk...")
            self._stop_event.set()
            for t in stream_threads:
                t.join(timeout=3)

        # Let transcription catch up with everything captured (a slow Whisper model can lag behind).
        self._audio_queue.put(None)
        waited = 0
        while worker_thread.is_alive() and waited < MAX_FLUSH_WAIT_S:
            worker_thread.join(timeout=5)
            waited += 5
            if worker_thread.is_alive():
                print(f"[Meeting] Still transcribing the last audio ({self._audio_queue.qsize()} chunk(s) left)...")

        full_transcript = "\n".join(self._transcript_lines).strip()
        if not full_transcript:
            raise ValueError("No speech was captured during the session.")

        try:
            if self.lecture:
                mom_path = _build_lecture(client, full_transcript, title_hint, notes_dir, session_stamp, now)
            else:
                mom_path = _build_mom(client, full_transcript, title_hint, notes_dir, session_stamp, now, sync_todos)
        except Exception as exc:
            # The transcript is already on disk: say where, and how to retry without re-recording the meeting.
            retry_flag = "--lecture" if self.lecture else "--sync-todos"
            print(
                f"[ERROR] The transcript was saved but the notes could not be written: {exc}\n"
                f"        Transcript: {live_log_path}\n"
                f'        Retry: python -m src.workflows.meeting_mom --from-transcript "{live_log_path}" {retry_flag}',
                file=sys.stderr,
            )
            raise

        # Clean up temporary raw live log once merged into the MoM file
        live_log_path.unlink(missing_ok=True)
        return mom_path


def generate_mom_from_transcript(
    full_transcript: str,
    title_hint: str = "",
    sync_todos: bool = False,
    session_stamp: Optional[str] = None,
    lecture: bool = False,
) -> Path:
    client = LocalLLMClient(task="lecture" if lecture else "meeting")
    if not client.is_alive():
        raise RuntimeError(f"Ollama server is not reachable at {client.base_url}. Run 'make serve' first.")

    now = datetime.now()
    notes_dir = _day_dir(now)
    stamp = session_stamp or now.strftime("%Y%m%d_%H%M%S")
    if lecture:
        return _build_lecture(client, full_transcript, title_hint, notes_dir, stamp, now)
    return _build_mom(client, full_transcript, title_hint, notes_dir, stamp, now, sync_todos)


def cli_main() -> None:
    parser = argparse.ArgumentParser(description="Live Meeting Minutes (MoM) generator.")
    parser.add_argument("--list-devices", action="store_true", help="List available audio input devices")
    parser.add_argument("--device", type=int, default=None, help="Primary audio input device index (e.g. WASAPI Loopback)")
    parser.add_argument("--mic", type=int, default=None, help="Optional secondary microphone device index")
    parser.add_argument("--title", type=str, default="", help="Optional meeting title")
    parser.add_argument("--sync-todos", action="store_true", help="Push action items to To-Do widget & Excel")
    parser.add_argument("--from-transcript", type=str, default="", help="Generate MoM from an existing transcript .txt file")
    parser.add_argument(
        "--lecture", action="store_true",
        help="Lecture mode: same capture as a meeting, but study notes instead of MoM (no To-Do sync)",
    )
    args = parser.parse_args()
    what = "Lecture notes" if args.lecture else "Meeting Minutes"

    if args.list_devices:
        list_audio_devices()
        return

    if args.from_transcript:
        txt_path = Path(args.from_transcript)
        if not txt_path.exists():
            print(f"[ERROR] Transcript file not found: {txt_path}", file=sys.stderr)
            sys.exit(1)
        raw_txt = txt_path.read_text(encoding="utf-8")
        try:
            out_path = generate_mom_from_transcript(
                raw_txt, title_hint=args.title, sync_todos=args.sync_todos, lecture=args.lecture,
            )
        except Exception as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            sys.exit(1)
        print(f"\n[SUCCESS] {what} saved to: {out_path}")
        return

    try:
        recorder = LiveMeetingRecorder(device_index=args.device, mic_index=args.mic, lecture=args.lecture)
        out_path = recorder.run_session(title_hint=args.title, sync_todos=args.sync_todos)
        print(f"\n[SUCCESS] {what} saved to: {out_path}")
        if recorder.transcriber.failed_device:
            # Notes are saved; skip cleanup, which can crash while freeing a pipeline on a lost NPU/GPU.
            sys.stdout.flush()
            os._exit(0)
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    cli_main()

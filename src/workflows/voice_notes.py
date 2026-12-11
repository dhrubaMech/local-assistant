import argparse
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict
from dotenv import load_dotenv
from src.core.audio_capture import LocalVoiceTranscriber
from src.core.llm_client import LocalLLMClient
from src.workflows.todo_manager import add_tasks_from_prompt

load_dotenv()

VOICE_NOTE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {
            "type": "string",
            "description": "Short, descriptive title for the voice note (max 60 chars).",
        },
        "summary": {
            "type": "string",
            "description": "Concise 1-2 sentence overview of the note.",
        },
        "key_points": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Bullet points capturing the main thoughts, ideas, or details.",
        },
        "action_items": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Any tasks or follow-ups mentioned (empty list if none).",
        },
    },
    "required": ["title", "summary", "key_points", "action_items"],
}


def _slugify(text: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9\s-]", "", text).strip().lower()
    return re.sub(r"[\s-]+", "_", clean)[:45] or "voice_note"


def create_voice_note(sync_todos: bool = False) -> Path:
    client = LocalLLMClient(task="voice_note")
    if not client.is_alive():
        raise RuntimeError(f"Ollama server is not reachable at {client.base_url}. Run 'make serve' first.")

    transcriber = LocalVoiceTranscriber()
    transcript = transcriber.record_and_transcribe()
    if not transcript:
        raise ValueError("No speech detected in recording.")

    print(f"\n[Transcript]: {transcript}\n")
    print("[LLM] Structuring voice note...")

    system_prompt = (
        "You organize raw voice transcripts into clean, structured Markdown notes. "
        "Fix minor speech-to-text punctuation errors while preserving all technical terms and details."
    )
    structured = client.generate_json(
        prompt=f"Structure this voice transcript into a clean note:\n\n{transcript}",
        schema=VOICE_NOTE_SCHEMA,
        system_prompt=system_prompt,
    )

    notes_dir = Path(os.getenv("NOTES_DIR", "./data/notes"))
    notes_dir.mkdir(parents=True, exist_ok=True)

    now = datetime.now()
    timestamp_file = now.strftime("%Y%m%d_%H%M%S")
    timestamp_display = now.strftime("%d-%m-%Y %H:%M")
    slug = _slugify(structured["title"])
    note_path = notes_dir / f"{timestamp_file}_{slug}.md"

    key_points_md = "\n".join(f"- {pt}" for pt in structured.get("key_points", [])) or "- None"
    actions = structured.get("action_items", [])
    actions_md = "\n".join(f"- [ ] {act}" for act in actions) if actions else "- None"
    quoted_transcript = transcript.replace("\n", "\n> ")  # keep every line inside the blockquote

    md_content = (
        f"# {structured['title']}\n\n"
        f"**Created:** {timestamp_display}\n\n"
        f"## Summary\n{structured['summary']}\n\n"
        f"## Key Points\n{key_points_md}\n\n"
        f"## Action Items\n{actions_md}\n\n"
        f"---\n"
        f"### Raw Transcript\n> {quoted_transcript}\n"
    )
    note_path.write_text(md_content, encoding="utf-8")

    # Optionally push extracted action items straight to the To-Do widget & Excel sheet
    if sync_todos and actions:
        print("[To-Do] Syncing extracted action items to your task list...")
        try:
            add_tasks_from_prompt("\n".join(actions))
        except Exception as exc:
            print(f"[WARN] Note saved, but the To-Do sync failed: {exc}")

    return note_path


def voice_to_todo() -> None:
    transcriber = LocalVoiceTranscriber()
    transcript = transcriber.record_and_transcribe()
    if not transcript:
        print("[WARN] No speech detected.")
        return

    print(f"\n[Transcript]: {transcript}\n")
    added = add_tasks_from_prompt(transcript)
    print(f"Added {len(added)} voice task(s):")
    for t in added:
        due_str = f" | Deadline: {t['due']}" if t["due"] else ""
        print(f"  - [{t['priority']}] {t['title']}{due_str}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Record voice notes or voice tasks locally.")
    parser.add_argument(
        "mode",
        choices=["note", "todo"],
        help="'note' to create a Markdown voice note, 'todo' to add tasks directly by voice",
    )
    parser.add_argument(
        "--sync-todos",
        action="store_true",
        help="Also add any action items from a voice note into the To-Do tracker",
    )
    args = parser.parse_args()

    try:
        if args.mode == "note":
            saved_path = create_voice_note(sync_todos=args.sync_todos)
            print(f"\n[SUCCESS] Voice note saved to: {saved_path}")
        else:
            voice_to_todo()
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()

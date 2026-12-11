import argparse
import subprocess
import sys
from pathlib import Path
from src.workflows.excel_to_jira import process_sheet
from src.workflows.meeting_mom import LiveMeetingRecorder, list_audio_devices
from src.workflows.rephraser import rephrase_text
from src.workflows.todo_manager import add_tasks_from_prompt, load_todos
from src.workflows.voice_notes import create_voice_note, voice_to_todo


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="local-assistant",
        description="Unified CLI for your offline Intel Core Ultra AI Assistant.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # 1. Rephrase
    p_rep = sub.add_parser("rephrase", help="Rephrase text in a target tone")
    p_rep.add_argument("text", nargs="+", help="Sentence(s) to rephrase")
    p_rep.add_argument("--tone", default="professional", choices=["professional", "concise", "jira", "friendly"])

    # 2. Excel to Jira
    p_jira = sub.add_parser("jira", help="Convert Excel/CSV tasks into Jira CSV")
    p_jira.add_argument("file", help="Path to .xlsx or .csv file")

    # 3. To-Do
    p_todo = sub.add_parser("todo", help="Add or list To-Do tasks")
    p_todo.add_argument("prompt", nargs="*", help="Natural language task prompt (leave empty to list)")

    # 4. Voice Note / Voice To-Do
    p_voice = sub.add_parser("voice", help="Record voice note or voice to-do")
    p_voice.add_argument("mode", choices=["note", "todo"], default="note", nargs="?")

    # 5. Live Meeting Minutes
    p_mom = sub.add_parser("meeting", help="Capture live team call and generate Minutes of Meeting")
    p_mom.add_argument("--list-devices", action="store_true", help="Show audio device indices")
    p_mom.add_argument("--device", type=int, default=None, help="System loopback device index")
    p_mom.add_argument("--mic", type=int, default=None, help="Microphone device index")
    p_mom.add_argument("--title", type=str, default="", help="Meeting title")

    # 6. Desktop Widget
    sub.add_parser("widget", help="Launch the always-on-top desktop To-Do widget")

    args = parser.parse_args()

    if args.command == "rephrase":
        print(rephrase_text(" ".join(args.text), tone=args.tone))

    elif args.command == "jira":
        out = process_sheet(args.file, "./data/jira_exports")
        print(f"Exported Jira CSV: {out}")

    elif args.command == "todo":
        if args.prompt:
            added = add_tasks_from_prompt(" ".join(args.prompt))
            for t in added:
                print(f"Added: [{t['priority']}] {t['title']} (Due: {t['due'] or 'None'})")
        else:
            for t in load_todos():
                mark = "x" if t.get("done") else " "
                print(f"[{mark}] {t['title']} | Due: {t.get('due') or '-'} | Created: {t.get('created_at', '')}")

    elif args.command == "voice":
        if args.mode == "note":
            path = create_voice_note(sync_todos=True)
            print(f"Saved voice note: {path}")
        else:
            voice_to_todo()

    elif args.command == "meeting":
        if args.list_devices:
            list_audio_devices()
            return
        recorder = LiveMeetingRecorder(device_index=args.device, mic_index=args.mic)
        out = recorder.run_session(title_hint=args.title, sync_todos=True)
        print(f"Saved Minutes of Meeting: {out}")

    elif args.command == "widget":
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        exe = str(pythonw) if pythonw.exists() else sys.executable
        subprocess.Popen([exe, "-m", "src.ui.todo_widget"])
        print("Desktop widget launched.")


if __name__ == "__main__":
    main()
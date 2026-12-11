import argparse
import sys
import pyperclip
from src.core.llm_client import LocalLLMClient

TONE_PROMPTS = {
    "professional": (
        "Polish the text for workplace communication: correct grammar and punctuation, clear complete sentences, "
        "a courteous, neutral and formal register. Keep roughly the same length."
    ),
    "concise": (
        "Make the text as short and direct as possible: cut filler words and repetition, but keep every fact, "
        "number and name."
    ),
    "jira": (
        "Write it as a terse, matter-of-fact engineering note for a Jira ticket or PR description: impersonal "
        "(no 'I' or 'we'), plain technical wording, past tense for work that is done and imperative for work "
        "still to do, no pleasantries."
    ),
    "friendly": (
        "Make the text warm, polite and approachable, like a helpful colleague, without adding new information "
        "or emojis."
    ),
}


def rephrase_text(text: str, tone: str = "professional") -> str:
    client = LocalLLMClient(task="rephrase")
    if not client.is_alive():
        raise RuntimeError(f"Ollama server is not reachable at {client.base_url}. Run 'make serve' first.")

    # Prefer the robust rewriter (tagged output, validation, retry) that the dashboard uses.
    try:
        from src.ui.qml_dashboard.rephrase import rephrase_text as robust_rephrase_text
    except ImportError:
        robust_rephrase_text = None
    if robust_rephrase_text is not None:
        return robust_rephrase_text(text, tone=tone)

    instruction = TONE_PROMPTS.get(tone, TONE_PROMPTS["professional"])
    system_prompt = (
        f"{instruction} "
        "Return ONLY the rephrased text without quotes, introductory remarks, or explanations."
    )
    return client.generate_text(prompt=text, system_prompt=system_prompt, temperature=0.2)


def main() -> None:
    parser = argparse.ArgumentParser(description="Rephrase sentences locally using Ollama.")
    parser.add_argument("text", nargs="*", help="Text to rephrase. If omitted, reads from clipboard.")
    parser.add_argument(
        "--tone",
        choices=list(TONE_PROMPTS.keys()),
        default="professional",
        help="Target writing tone (default: professional)",
    )
    parser.add_argument(
        "--copy",
        action="store_true",
        help="Copy the rephrased result back to the clipboard",
    )
    args = parser.parse_args()

    if args.text:
        source_text = " ".join(args.text).strip()
    else:
        source_text = pyperclip.paste().strip()
        if not source_text:
            print("[ERROR] No text provided and clipboard is empty.", file=sys.stderr)
            sys.exit(1)
        print(f"[Clipboard Input]: {source_text}\n")

    try:
        result = rephrase_text(source_text, tone=args.tone)
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        sys.exit(1)
    print(f"[Rephrased ({args.tone})]:\n{result}")

    if args.copy:
        pyperclip.copy(result)
        print("\n[Copied to clipboard]")


if __name__ == "__main__":
    main()

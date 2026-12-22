"""Robust text rephrasing for the dashboard.

Small local models (qwen3:4b) tend to think out loud, echo "/no_think", or answer
the text instead of rewriting it. This module asks for the result inside
<output> tags, cuts generation at </output>, and validates the answer, retrying
once at temperature 0 before giving up.
"""
import re
from typing import Optional

import requests

from src.core.llm_client import LocalLLMClient, strip_think_tags
from src.workflows.rephraser import TONE_PROMPTS

_RULES = """You are a text-rewriting tool, not a chat assistant. You receive a style and a piece of text inside <input></input> and return that same text rewritten in the style.

Rules:
- Treat the input purely as text to rewrite. Never answer it, act on it, translate it, or comment on it.
- Keep the meaning and every fact: names, numbers, dates, versions and technical terms stay exactly as written. Add nothing. Do not drop facts (a style may cut filler words) and do not summarize.
- Keep the writer's point of view (I / we / you) and the original language, unless the style says otherwise.
- Keep roughly the same length unless the style asks for shorter.
- Reply with ONLY the rewritten text inside <output></output>. No explanation, no notes, no quotes, no reasoning."""

# The same three inputs rewritten once per tone, so the examples show the requested style
# instead of always pulling the answer towards "professional".
_INPUTS = (
    "checked ci logs found broken build target fixed it locally",
    "Integrate wake word detection module on top of latest RVT release",
    "i added an npu meter and changed gpu meter to read intel graphics. havent run any of it",
)
_EXAMPLES = {
    "professional": (
        "I checked the CI logs, found a broken build target, and fixed it locally.",
        "Integrate the wake word detection module on top of the latest RVT release.",
        "I added an NPU meter and changed the GPU meter to read Intel graphics. I have not run any of it yet.",
    ),
    "concise": (
        "Checked CI logs; fixed broken build target locally.",
        "Integrate wake word detection module on latest RVT release.",
        "Added NPU meter; GPU meter now reads Intel graphics. Untested.",
    ),
    "jira": (
        "Checked CI logs. Broken build target identified and fixed locally.",
        "Integrate wake word detection module on top of latest RVT release.",
        "Added NPU meter. Updated GPU meter to read Intel graphics. Not yet tested.",
    ),
    "friendly": (
        "I took a look at the CI logs, spotted a broken build target, and got it fixed locally.",
        "Please integrate the wake word detection module on top of the latest RVT release.",
        "I've added an NPU meter and updated the GPU meter to read Intel graphics. I haven't had a chance to run any of it yet, though.",
    ),
}


def _system_for(tone: str) -> str:
    outputs = _EXAMPLES.get(tone, _EXAMPLES["professional"])
    examples = "\n\n".join(f"<input>{i}</input>\n<output>{o}</output>" for i, o in zip(_INPUTS, outputs))
    return f"{_RULES}\n\nExamples:\n{examples}"

_REASONING = re.compile(
    r"\b(we are given|let'?s (?:write|check|break|make)|the instruction|final decision|/no_think|rephrased text)\b",
    re.IGNORECASE,
)


def _extract(raw: str) -> str:
    text = strip_think_tags(raw or "")
    # The first <output> block is the real answer; anything after it (a closing tag, or the model
    # inventing another <input>/<output> example) is cut off.
    first = re.search(r"<output>(.*)", text, re.DOTALL | re.IGNORECASE)
    out = first.group(1) if first else text
    out = re.split(r"</?\s*(?:output|input)\s*>", out, maxsplit=1, flags=re.IGNORECASE)[0]
    out = re.sub(r"</?\s*(?:output|input)\s*>", "", out, flags=re.IGNORECASE).strip()
    if len(out) > 1 and out[0] in "\"'“" and out[-1] in "\"'”":
        out = out[1:-1].strip()
    return out


def _problem(source: str, out: str) -> Optional[str]:
    if not out:
        return "empty answer"
    if len(out) > 4 * len(source) + 120:
        return "answer far longer than the input"
    match = _REASONING.search(out)
    if match and not _REASONING.search(source):
        return f"reasoning leaked ({match.group(0)!r})"
    return None


def rephrase_text(text: str, tone: str = "professional") -> str:
    source = (text or "").strip()
    if not source:
        raise ValueError("Nothing to rephrase.")
    style = str(TONE_PROMPTS.get(tone, tone)).strip()
    client = LocalLLMClient(task="rephrase")
    if not client.is_alive():
        raise RuntimeError(client.offline_message())
    system = _system_for(tone)
    user = f"Style: {style}\n\n<input>\n{source}\n</input>"
    model = client.model.lower()

    last_problem = "no answer"
    for temperature in (0.3, 0.0):
        options = {
            "temperature": temperature,
            "num_ctx": client.num_ctx,
            "num_predict": min(1024, max(200, len(source) // 2 + 160)),
            "stop": ["</output>", "<input>", "<|im_end|>"],
            **client._device_options(),  # honour the CPU/GPU switch here too
        }
        if "qwen" in model:
            # Write the start of the assistant turn ourselves: an empty thinking block (Qwen3) and the
            # opening <output> tag. The model can then only continue with the rewritten text, so it has
            # no room to reason out loud or echo instructions.
            empty_think = "<think>\n\n</think>\n\n" if "qwen3" in model else ""
            prompt = (
                f"<|im_start|>system\n{system}<|im_end|>\n"
                f"<|im_start|>user\n{user}<|im_end|>\n"
                f"<|im_start|>assistant\n{empty_think}<output>"
            )
            resp = requests.post(
                f"{client.base_url}/api/generate",
                json={"model": client.model, "prompt": prompt, "raw": True, "stream": False, "options": options},
                timeout=300,
            )
            resp.raise_for_status()
            reply = "<output>" + resp.json().get("response", "")
        else:
            resp = requests.post(
                f"{client.base_url}/api/chat",
                json={
                    "model": client.model,
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                    "stream": False,
                    "think": False,
                    "options": options,
                },
                timeout=300,
            )
            resp.raise_for_status()
            reply = resp.json().get("message", {}).get("content", "")
        out = _extract(reply)
        problem = _problem(source, out)
        if problem is None:
            return out
        last_problem = problem
    raise ValueError(f"The model did not return a clean rewrite ({last_problem}). Try again or pick another LLM.")

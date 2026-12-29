"""Stage 7.1: can a local Ollama model drive Code Chat? Checks code, tool calls, speed and memory.

    python -m src.core.check_code_model [model]

No tool is executed and no file is changed: only the model's requests are inspected.
"""
import ast
import re
import sys
from typing import Any, Dict, List, Optional, Tuple

import requests

from src.core.bench_llm import _generate, _model_memory, _unload
from src.core.llm_client import LocalLLMClient, strip_think_tags

SYSTEM = "You are a coding assistant. Use the tools to work with project files. Do not guess file contents."
SOURCE = "def add(a, b):\n    return a - b\n"


def _tool(name: str, description: str, *params: str) -> Dict[str, Any]:
    return {"type": "function", "function": {
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": {p: {"type": "string"} for p in params},
            "required": list(params),
        },
    }}


TOOLS = [
    _tool("list_files", "List the files in a project folder.", "folder"),
    _tool("read_file", "Read a project file.", "path"),
    _tool("edit_file", "Replace old_text (copied exactly from the file) with new_text.", "path", "old_text", "new_text"),
]
READ_TURNS = [
    {"role": "user", "content": "add() in calc.py returns the wrong result. Fix it."},
    {"role": "assistant", "content": "",
     "tool_calls": [{"function": {"name": "read_file", "arguments": {"path": "calc.py"}}}]},
    {"role": "tool", "tool_name": "read_file", "content": SOURCE},
]
# (label, messages, expected tool or None, argument values that must match)
CASES: List[Tuple[str, List[Dict[str, Any]], Optional[str], Dict[str, str]]] = [
    ("read a file", [{"role": "user", "content": "What does src/app.py do?"}], "read_file", {"path": "src/app.py"}),
    ("list a folder", [{"role": "user", "content": "Which files are in the src folder?"}], "list_files", {}),
    ("edit after reading", READ_TURNS, "edit_file", {"path": "calc.py"}),
    ("no tool needed", [{"role": "user", "content": "In one sentence, what is a Python list?"}], None, {}),
]


def check_call(message: Dict[str, Any], tool: Optional[str], expected: Dict[str, str]) -> str:
    """Empty string when the reply is right, otherwise what is wrong with it."""
    calls = message.get("tool_calls") or []
    if tool is None:
        return "called a tool without need" if calls else ""
    if not calls:
        return "no tool call"
    function = calls[0].get("function", {})
    args = function.get("arguments")
    if function.get("name") != tool:
        return f"called {function.get('name')} instead of {tool}"
    if not isinstance(args, dict):
        return "arguments are not an object"
    required = next(t["function"]["parameters"]["required"] for t in TOOLS if t["function"]["name"] == tool)
    missing = [p for p in required if not isinstance(args.get(p), str)]
    if missing:
        return f"missing arguments: {', '.join(missing)}"
    wrong = [k for k, v in expected.items() if args[k] != v]
    if wrong:
        return f"wrong value for: {', '.join(wrong)}"
    if tool == "edit_file":
        if not args["old_text"] or SOURCE.count(args["old_text"]) != 1:
            return "old_text does not match the file exactly once"
        if "a + b" not in SOURCE.replace(args["old_text"], args["new_text"]):
            return "the edit does not fix the bug"
    return ""


def _chat(client: LocalLLMClient, model: str, messages: List[Dict[str, Any]], **extra: Any) -> Dict[str, Any]:
    resp = requests.post(f"{client.base_url}/api/chat", timeout=900, json={
        "model": model, "messages": messages, "stream": False, "think": False,
        "options": {"temperature": 0.1, "num_ctx": 8192, "num_predict": 600, **client._device_options()}, **extra,
    })
    resp.raise_for_status()
    return resp.json().get("message", {})


def main() -> int:
    model = sys.argv[1] if len(sys.argv) > 1 else "qwen3.5:9b"
    client = LocalLLMClient()
    if client.backend != "ollama":
        print("Switch the dashboard to the Ollama runtime first (LLM_BACKEND=ollama).")
        return 2
    if not client.is_alive():
        print(client.offline_message())
        return 2

    print(f"Model {model}, requested device {'GPU' if client.use_gpu else 'CPU'}\n")
    reply = strip_think_tags(_chat(client, model, [{"role": "user", "content":
        "Write a Python function is_leap(year). Reply with one python code block only."}]).get("content", ""))
    block = re.search(r"```(?:python)?\s*\n(.*?)```", reply, re.S)
    try:
        code_ok = "def is_leap" in ast.unparse(ast.parse(block.group(1) if block else reply))
    except SyntaxError:
        code_ok = False
    print(f"{'PASS' if code_ok else 'FAIL'}  coding question\n{reply}\n")

    passed = 0
    for label, messages, tool, expected in CASES:
        for attempt in range(1, 4):
            message = _chat(client, model, [{"role": "system", "content": SYSTEM}] + messages, tools=TOOLS)
            problem = check_call(message, tool, expected)
            passed += not problem
            print(f"{'FAIL' if problem else 'PASS'}  {label} #{attempt}  {problem}", flush=True)
    total = len(CASES) * 3
    print(f"\nTool calls: {passed}/{total}\n")

    prompt = "Summarise this code in three bullet points.\n" + "def add(a, b):\n    return a + b\n\n" * 200
    for num_ctx in (8192, 16384):
        _unload(client, model)
        run = _generate(client, model, prompt, {
            "temperature": 0, "num_ctx": num_ctx, "num_predict": 200, **client._device_options()})
        mem, gpu = _model_memory(client, model)
        print(f"ctx {num_ctx}: reads {run['prompt_tok_s']:.1f} tok/s ({run['prompt_tokens']:.0f} tokens), "
              f"writes {run['gen_tok_s']:.1f} tok/s, load {run['load_s']:.0f}s, {mem:.1f} GB, {gpu:.0f}% GPU", flush=True)
    return 0 if code_ok and passed == total else 1


if __name__ == "__main__":
    sys.exit(main())

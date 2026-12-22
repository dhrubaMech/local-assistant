import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Tuple
import requests
from dotenv import load_dotenv

load_dotenv()

# --- Which runtime answers: LLM_BACKEND=ollama (default) or openvino ---
# OpenVINO models are the folders in models/ov_llm (make download-llm-ov); OV_LLM_MODEL names the active one.
# src/core/ov_server.py serves them with Ollama's API, so callers only see a different base_url and model.
ROOT = Path(__file__).resolve().parents[2]
OV_MODELS_DIR = ROOT / "models" / "ov_llm"
OV_PORT = 11435


def ov_models() -> List[str]:
    """Folder names of the downloaded OpenVINO LLMs."""
    found = {p.parent.name for name in ("openvino_model.xml", "openvino_language_model.xml")
             for p in OV_MODELS_DIR.glob(f"*/{name}")}
    return sorted(found)


def _ov_listening() -> bool:
    # A plain connect, not a request: it still succeeds while the server is busy loading a model.
    try:
        socket.create_connection(("127.0.0.1", OV_PORT), timeout=1).close()
        return True
    except OSError:
        return False


def _ensure_ov_server() -> bool:
    """Start the shared OpenVINO server if it is not running (it loads the model on the first request)."""
    if _ov_listening():
        return True
    with open(ROOT / "ov_server.log", "a", encoding="utf-8") as log:
        proc = subprocess.Popen(
            [sys.executable, "-m", "src.core.ov_server"], cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
    for _ in range(40):
        if _ov_listening():
            return True
        if proc.poll() is not None:
            break
        time.sleep(0.5)
    return _ov_listening()


# --- Which model runs which job ---
# Short, structured jobs use a smaller "fast" model; long or open-ended jobs (chat, meeting minutes) keep the main
# model (LLM_MODEL). The fast model only kicks in when the main model is large (7B or more).
#   LLM_MODEL_FAST=<tag>          the fast model (default qwen3:4b); "main" turns fast routing off
#   LLM_MODEL_<TASK>=<tag>        per-task override, e.g. LLM_MODEL_JIRA=qwen3:8b or LLM_MODEL_CHAT=main
# If a chosen model is not installed in Ollama, the main model is used instead.
FAST_TASKS = ("rephrase", "todo", "jira", "voice_note", "lecture_notes")
DEFAULT_FAST_MODEL = "qwen3:4b"
BIG_MODEL_BILLIONS = 7
ROUTING_OFF = ("main", "off", "none", "same")

_warned_models: set = set()
_tags_cache: Tuple[float, FrozenSet[str]] = (0.0, frozenset())


def _billions(tag: str) -> Optional[float]:
    """Parameter count in billions from a tag such as 'qwen3.5:9b' (None if the tag has no size)."""
    match = re.search(r"(\d+(?:\.\d+)?)b", tag.lower())
    return float(match.group(1)) if match else None


def strip_think_tags(text: str) -> str:
    """Remove any <think>...</think> reasoning blocks emitted by Qwen3 / DeepSeek models."""
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    # Also handle unclosed <think> or stray closing </think> tags
    if "</think>" in cleaned:
        cleaned = cleaned.split("</think>", 1)[-1]
    return cleaned.strip()


class LocalLLMClient:
    def __init__(self, task: str = "") -> None:
        """`task` picks the model: "rephrase", "todo", "jira", "voice_note" (fast tier), "chat", "meeting" (main model)."""
        self.task = task
        self._refresh_config()

    def _installed_models(self) -> FrozenSet[str]:
        """Names of the models Ollama has pulled (cached for 30 s; empty if Ollama cannot be asked)."""
        global _tags_cache
        now = time.time()
        if now - _tags_cache[0] < 30:
            return _tags_cache[1]
        names: FrozenSet[str] = frozenset()
        try:
            resp = requests.get(f"{self.base_url}/api/tags", timeout=2)
            resp.raise_for_status()
            found = set()
            for entry in resp.json().get("models", []):
                for key in ("name", "model"):
                    if entry.get(key):
                        found.add(str(entry[key]))
            names = frozenset(found)
        except Exception:
            pass
        _tags_cache = (now, names)
        return names

    def _pick_model(self) -> str:
        if self.backend == "openvino":
            # One model for every job: swapping OpenVINO models costs a slow reload.
            models = ov_models()
            wanted = os.getenv("OV_LLM_MODEL", "").strip()
            return wanted if wanted in models else (models[0] if models else "")
        main = os.getenv("LLM_MODEL", "qwen3:4b").strip() or "qwen3:4b"
        task = (self.task or "").strip().lower()
        if not task:
            return main

        wanted = main
        override = os.getenv(f"LLM_MODEL_{task.upper()}", "").strip()
        if override:
            wanted = main if override.lower() in ROUTING_OFF else override
        elif task in FAST_TASKS:
            fast = os.getenv("LLM_MODEL_FAST", "").strip()
            if fast:
                wanted = main if fast.lower() in ROUTING_OFF else fast
            else:
                size = _billions(main)
                if size is not None and size >= BIG_MODEL_BILLIONS:
                    wanted = DEFAULT_FAST_MODEL

        if wanted == main:
            return main
        installed = self._installed_models()
        candidates = {wanted, wanted if ":" in wanted else f"{wanted}:latest"}
        if installed and not candidates & installed:
            if wanted not in _warned_models:
                _warned_models.add(wanted)
                print(f"[LLM] '{wanted}' is not installed, using '{main}' instead. Run: ollama pull {wanted}",
                      file=sys.stderr)
            return main
        return wanted

    def _refresh_config(self) -> None:
        """Reload .env so live model & think switches apply immediately without restarting widgets."""
        load_dotenv(override=True)
        self.backend = "openvino" if os.getenv("LLM_BACKEND", "").strip().lower() == "openvino" else "ollama"
        self.runtime = "OpenVINO" if self.backend == "openvino" else "Ollama"  # for messages
        if self.backend == "openvino":
            self.base_url = f"http://127.0.0.1:{OV_PORT}"
        else:
            self.base_url = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
        self.model = self._pick_model()
        self.num_ctx = int(os.getenv("LLM_CONTEXT_WINDOW", "4096"))
        self.think = os.getenv("LLM_THINK", "false").strip().lower() in ("1", "true", "yes", "on")
        self.use_gpu = os.getenv("LLM_DEVICE", "CPU").strip().upper() == "GPU"

    def _device_options(self) -> Dict[str, Any]:
        """num_gpu=0 keeps every layer on the CPU; a large value offloads all layers to a GPU backend if Ollama has one."""
        return {"num_gpu": 999 if self.use_gpu else 0}

    def is_alive(self) -> bool:
        self._refresh_config()
        if self.backend == "openvino":
            return bool(self.model) and _ensure_ov_server()
        try:
            resp = requests.get(f"{self.base_url}/api/tags", timeout=3)
            return resp.status_code == 200
        except requests.RequestException:
            return False

    def offline_message(self) -> str:
        if self.backend != "openvino":
            return f"Ollama server is not reachable at {self.base_url}. Run 'make serve' first."
        if not self.model:
            return f"No OpenVINO model in {OV_MODELS_DIR}. Run 'make download-llm-ov' first."
        return "The OpenVINO server did not start. See ov_server.log."

    def unload(self) -> None:
        """Free the memory held by this runtime's loaded models (waits for a running answer to finish)."""
        try:
            for entry in requests.get(f"{self.base_url}/api/ps", timeout=5).json().get("models", []):
                requests.post(f"{self.base_url}/api/generate", json={"model": entry["name"], "keep_alive": 0}, timeout=300)
        except requests.RequestException:
            pass  # not running, so nothing is loaded

    def _apply_think_directive(self, prompt: str, think: bool) -> str:
        """Append /no_think for Qwen3 models when thinking is OFF."""
        if not think and "qwen3" in self.model.lower():
            return f"{prompt}\n/no_think"
        return prompt

    def _post_generate(self, payload: Dict[str, Any]) -> str:
        """POST /api/generate and return the full answer text.

        The answer is streamed, so a long answer on a slow CPU never hits a total-time limit: the timeout
        (LLM_TIMEOUT seconds, default 300) only fires if Ollama sends nothing at all for that long.
        """
        timeout_s = float(os.getenv("LLM_TIMEOUT", "300"))
        parts: List[str] = []
        thinking_chars = 0
        self.last_run = ""  # how the last answer ended, for error messages
        if self.base_url.endswith(f":{OV_PORT}"):
            _ensure_ov_server()  # it may have exited while idle, e.g. during a long meeting
        with requests.post(
            f"{self.base_url}/api/generate", json={**payload, "stream": True}, stream=True, timeout=(10, timeout_s)
        ) as resp:
            resp.raise_for_status()
            for line in resp.iter_lines():
                if not line:
                    continue
                obj = json.loads(line)
                if obj.get("error"):
                    raise RuntimeError(str(obj["error"]))
                parts.append(obj.get("response", ""))
                thinking_chars += len(obj.get("thinking") or "")
                if obj.get("done"):
                    self.last_run = (f"model={self.model}, done_reason={obj.get('done_reason')}, "
                                     f"tokens={obj.get('eval_count')}, thinking_chars={thinking_chars}")
                    break
        return "".join(parts)

    def generate_text(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.3,
        max_tokens: int = 1024,
        think: Optional[bool] = None,
    ) -> str:
        """Generate standard text output from the local LLM. `think` overrides the dashboard Think switch."""
        self._refresh_config()
        think = self.think if think is None else think
        payload: Dict[str, Any] = {
            "model": self.model,
            "prompt": self._apply_think_directive(prompt, think),
            "stream": False,
            "think": think,
            "options": {
                "temperature": temperature,
                "num_ctx": self.num_ctx,
                "num_predict": max_tokens,
                **self._device_options(),
            },
        }
        if system_prompt:
            payload["system"] = system_prompt

        return strip_think_tags(self._post_generate(payload))

    def generate_json(
        self,
        prompt: str,
        schema: Dict[str, Any],
        system_prompt: Optional[str] = None,
        temperature: float = 0.1,
        max_tokens: int = 1024,
    ) -> Dict[str, Any]:
        """Generate structured JSON guaranteed to follow the provided JSON schema (never thinks: it only burns tokens)."""
        self._refresh_config()
        payload: Dict[str, Any] = {
            "model": self.model,
            "prompt": self._apply_think_directive(prompt, False),
            "format": schema,
            "stream": False,
            "think": False,
            "options": {
                "temperature": temperature,
                "num_ctx": self.num_ctx,
                "num_predict": max_tokens,
                **self._device_options(),
            },
        }
        if system_prompt:
            payload["system"] = system_prompt

        raw_text = strip_think_tags(self._post_generate(payload))
        if not raw_text.strip():
            # Some models answer nothing when a schema grammar is enforced: ask for the JSON in plain text instead.
            print(f"[LLM] Empty structured answer ({self.last_run}); retrying with the schema in the prompt...",
                  file=sys.stderr)
            payload.pop("format")
            payload["prompt"] = self._apply_think_directive(
                f"{prompt}\n\nReply with ONLY a JSON object that matches this JSON schema:\n{json.dumps(schema)}", False
            )
            raw_text = strip_think_tags(self._post_generate(payload))
            found = re.search(r"\{.*\}", raw_text, re.S)
            raw_text = found.group(0) if found else raw_text
        try:
            return json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise ValueError(
                "The model's JSON answer was empty, cut off or malformed (it may have hit the token limit). "
                f"Try again or pick another LLM. ({exc}; {self.last_run})"
            ) from exc


if __name__ == "__main__":
    client = LocalLLMClient()
    if not client.is_alive():
        print(f"[ERROR] {client.offline_message()}")
        exit(1)

    print(f"Connected to {client.base_url} using model '{client.model}' (think={client.think})...")
    reply = client.generate_text("Reply with one short sentence confirming you are running locally.")
    print(f"LLM Response: {reply}")

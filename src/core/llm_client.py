import json
import os
import re
import sys
import time
from typing import Any, Dict, FrozenSet, Optional, Tuple
import requests
from dotenv import load_dotenv

load_dotenv()

# --- Which model runs which job ---
# Short, structured jobs use a smaller "fast" model; long or open-ended jobs (chat, meeting minutes) keep the main
# model (LLM_MODEL). The fast model only kicks in when the main model is large (7B or more).
#   LLM_MODEL_FAST=<tag>          the fast model (default qwen3:4b); "main" turns fast routing off
#   LLM_MODEL_<TASK>=<tag>        per-task override, e.g. LLM_MODEL_JIRA=qwen3:8b or LLM_MODEL_CHAT=main
# If a chosen model is not installed in Ollama, the main model is used instead.
FAST_TASKS = ("rephrase", "todo", "jira", "voice_note")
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
        try:
            resp = requests.get(f"{self.base_url}/api/tags", timeout=3)
            return resp.status_code == 200
        except requests.RequestException:
            return False

    def _apply_think_directive(self, prompt: str) -> str:
        """Append /no_think for Qwen3 models when Think mode is OFF."""
        if not self.think and "qwen3" in self.model.lower():
            return f"{prompt}\n/no_think"
        return prompt

    def generate_text(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.3,
        max_tokens: int = 1024,
    ) -> str:
        """Generate standard text output from the local LLM."""
        self._refresh_config()
        payload: Dict[str, Any] = {
            "model": self.model,
            "prompt": self._apply_think_directive(prompt),
            "stream": False,
            "think": self.think,
            "options": {
                "temperature": temperature,
                "num_ctx": self.num_ctx,
                "num_predict": max_tokens,
                **self._device_options(),
            },
        }
        if system_prompt:
            payload["system"] = system_prompt

        resp = requests.post(f"{self.base_url}/api/generate", json=payload, timeout=300)
        resp.raise_for_status()
        raw_reply = resp.json().get("response", "")
        return strip_think_tags(raw_reply)

    def generate_json(
        self,
        prompt: str,
        schema: Dict[str, Any],
        system_prompt: Optional[str] = None,
        temperature: float = 0.1,
        max_tokens: int = 1024,
    ) -> Dict[str, Any]:
        """Generate structured JSON guaranteed to follow the provided JSON schema."""
        self._refresh_config()
        payload: Dict[str, Any] = {
            "model": self.model,
            "prompt": self._apply_think_directive(prompt),
            "format": schema,
            "stream": False,
            "think": self.think,
            "options": {
                "temperature": temperature,
                "num_ctx": self.num_ctx,
                "num_predict": max_tokens,
                **self._device_options(),
            },
        }
        if system_prompt:
            payload["system"] = system_prompt

        resp = requests.post(f"{self.base_url}/api/generate", json=payload, timeout=300)
        resp.raise_for_status()
        raw_text = strip_think_tags(resp.json().get("response", "{}"))
        try:
            return json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise ValueError(
                "The model's JSON answer was cut off or malformed (it may have hit the token limit). "
                f"Try again or pick another LLM. ({exc})"
            ) from exc


if __name__ == "__main__":
    client = LocalLLMClient()
    if not client.is_alive():
        print(f"[ERROR] Ollama is not reachable at {client.base_url}. Run 'make serve' first.")
        exit(1)

    print(f"Connected to {client.base_url} using model '{client.model}' (think={client.think})...")
    reply = client.generate_text("Reply with one short sentence confirming you are running locally.")
    print(f"LLM Response: {reply}")

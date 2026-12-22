"""Local OpenVINO GenAI server that speaks the parts of Ollama's HTTP API this app uses.

The dashboard, the meeting process and the CLI commands all talk to this one process, so the model is in memory once.
LocalLLMClient starts it when LLM_BACKEND=openvino. It exits after 5 idle minutes to give the memory back.

Endpoints: GET /api/tags, GET /api/ps, POST /api/generate, POST /api/chat.
"""
import gc
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Tuple

from src.core.llm_client import OV_MODELS_DIR, OV_PORT, ov_models, strip_think_tags

IDLE_EXIT_S = 300  # same as Ollama's default keep_alive
VLM_FILES = (
    "openvino_vision_embeddings_model.xml",
    "openvino_text_embeddings_model.xml",
    "openvino_merger_model.xml",
)

_lock = threading.Lock()  # one load or generation at a time
_pipe: Any = None
_loaded: Tuple[str, str] = ("", "")  # (model, device)
_last_used = time.monotonic()


def build_prompt(body: Dict[str, Any], tokenizer: Any) -> str:
    """The full prompt text, chat template included."""
    if body.get("raw"):
        return body["prompt"]
    messages = body.get("messages")
    if messages is None:
        messages = [{"role": "system", "content": body["system"]}] if body.get("system") else []
        messages.append({"role": "user", "content": body["prompt"]})
    if "qwen" not in body["model"].lower():
        text = tokenizer.apply_chat_template(messages, add_generation_prompt=True)
        return text.removeprefix(tokenizer.get_bos_token())  # generate() adds it again
    prompt = "".join(f"<|im_start|>{m['role']}\n{m['content']}<|im_end|>\n" for m in messages)
    prompt += "<|im_start|>assistant\n"
    # An empty thinking block is how Qwen3 and later are told not to think.
    if "qwen3" in body["model"].lower() and not body.get("think"):
        prompt += "<think>\n\n</think>\n\n"
    return prompt


def _load(model: str, device: str) -> Any:
    """Load the model on the device (unloading any other one first) and return the openvino_genai module."""
    global _pipe, _loaded
    import openvino_genai as ov_genai

    if model not in ov_models():
        raise ValueError(f"OpenVINO model '{model}' is not in {OV_MODELS_DIR}")
    if _pipe is None or _loaded != (model, device):
        _pipe, _loaded = None, ("", "")
        gc.collect()
        path = OV_MODELS_DIR / model
        pipe_cls = ov_genai.VLMPipeline if any((path / f).exists() for f in VLM_FILES) else ov_genai.LLMPipeline
        cache_dir = OV_MODELS_DIR.parent / "ov_cache" / f"llm_{device.lower()}"
        cache_dir.mkdir(parents=True, exist_ok=True)
        print(f"[OV] Loading {model} on {device}...", flush=True)
        started = time.monotonic()
        _pipe = pipe_cls(str(path), device, CACHE_DIR=str(cache_dir))
        _loaded = (model, device)
        print(f"[OV] Loaded in {time.monotonic() - started:.1f}s", flush=True)
    return ov_genai


def _generate(ov_genai: Any, body: Dict[str, Any], emit: Callable[[str], bool], schema: Any = None) -> Dict[str, Any]:
    """Run one generation. `emit` gets each piece of text and returns False once the client has gone away."""
    options = body.get("options") or {}
    tokenizer = _pipe.get_tokenizer()
    prompt = build_prompt(body, tokenizer)

    def count(text: str) -> int:
        return int(tokenizer.encode(text).input_ids.shape[1])

    cfg = ov_genai.GenerationConfig()
    cfg.apply_chat_template = False  # build_prompt already did
    cfg.set_eos_token_id(tokenizer.get_eos_token_id())
    # shortcut: a prompt longer than num_ctx is not cut like Ollama does; trim here if memory runs out on long chats.
    prompt_tokens = count(prompt)
    limit = int(options.get("num_predict") or max(512, int(options.get("num_ctx") or 4096) - prompt_tokens))
    cfg.max_new_tokens = limit
    if options.get("stop"):
        cfg.stop_strings = set(options["stop"])
    temperature = float(options.get("temperature", 0.7))
    cfg.do_sample = temperature > 0
    if cfg.do_sample:
        cfg.temperature, cfg.top_p, cfg.top_k = temperature, 0.9, 40  # Ollama's defaults
    if schema:
        cfg.structured_output_config = ov_genai.StructuredOutputConfig(json_schema=json.dumps(schema))

    parts: List[str] = []

    def on_piece(piece: str) -> bool:
        parts.append(piece)
        return not emit(piece)  # True stops the generation

    _pipe.generate(prompt, generation_config=cfg, streamer=on_piece)
    text = "".join(parts)
    tokens = count(text) if text else 0
    return {"text": text, "eval_count": tokens, "prompt_eval_count": prompt_tokens,
            "done_reason": "length" if tokens >= limit else "stop"}


def _generate_json(ov_genai: Any, body: Dict[str, Any], emit: Callable[[str], bool]) -> Dict[str, Any]:
    """Schema-constrained generation; falls back to asking for the JSON in the prompt if that is not supported."""
    schema = body["format"]
    keep_alive = lambda _piece: emit("")  # the text is only sent once it is complete, but the client must not time out
    result: Dict[str, Any] = {"text": ""}
    try:
        result = _generate(ov_genai, body, keep_alive, schema)
    except Exception as exc:
        print(f"[OV] Constrained JSON failed ({exc}); asking in the prompt instead.", flush=True)
    if not result["text"].strip():
        ask = f"\n\nReply with ONLY a JSON object that matches this JSON schema:\n{json.dumps(schema)}"
        result = _generate(ov_genai, {**body, "prompt": body["prompt"] + ask}, keep_alive)
        found = re.search(r"\{.*\}", strip_think_tags(result["text"]), re.S)
        result["text"] = found.group(0) if found else result["text"]
    emit(result["text"])
    return result


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # needed for chunked streaming

    def log_message(self, *_args: Any) -> None:
        pass

    def _json(self, status: int, obj: Dict[str, Any]) -> None:
        data = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def _chunk(self, obj: Dict[str, Any]) -> bool:
        data = json.dumps(obj).encode("utf-8") + b"\n"
        try:
            self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
            return True
        except OSError:
            return False

    def do_GET(self) -> None:
        if self.path == "/api/tags":
            self._json(200, {"models": [{"name": m, "model": m} for m in ov_models()]})
        elif self.path == "/api/ps":
            model, device = _loaded
            # Only the ratio is used, to show GPU or CPU.
            entry = {"name": model, "model": model, "size": 1, "size_vram": int(device == "GPU")}
            self._json(200, {"models": [entry] if model else []})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        global _last_used
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.headers.get("Origin"):  # a web page, not this app
            self._json(403, {"error": "forbidden"})
            return
        if self.path not in ("/api/generate", "/api/chat"):
            self._json(404, {"error": "not found"})
            return
        if body.get("keep_alive") == 0:
            with _lock:  # let a running answer finish
                self._json(200, {"done": True})
                self.wfile.flush()
                os._exit(0)  # the only sure way to give all GPU memory back

        chat = self.path == "/api/chat"
        stream = body.get("stream", True)

        def reply(text: str, **extra: Any) -> Dict[str, Any]:
            content = {"message": {"role": "assistant", "content": text}} if chat else {"response": text}
            return {"model": body.get("model"), **content, "done": False, **extra}

        if stream:
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Connection", "close")
            self.end_headers()
        emit = (lambda piece: self._chunk(reply(piece))) if stream else (lambda _piece: True)

        try:
            with _lock:
                try:
                    device = "GPU" if (body.get("options") or {}).get("num_gpu", 1) else "CPU"
                    ov_genai = _load(str(body.get("model")), device)
                    result = (_generate_json if body.get("format") else _generate)(ov_genai, body, emit)
                finally:
                    _last_used = time.monotonic()
        except Exception as exc:
            print(f"[OV] {type(exc).__name__}: {exc}", flush=True)
            error = {"error": f"OpenVINO: {exc}"}
            if stream:
                self._chunk(error)
                self.wfile.write(b"0\r\n\r\n")
            else:
                self._json(500, error)
            return

        text = result.pop("text")
        final = reply("" if stream else text, **{**result, "done": True})
        if stream:
            if self._chunk(final):
                self.wfile.write(b"0\r\n\r\n")
        else:
            self._json(200, final)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # on Windows, True would let a second copy bind the same port


def _exit_when_idle() -> None:
    while True:
        time.sleep(15)
        if _loaded[0] and time.monotonic() - _last_used > IDLE_EXIT_S and _lock.acquire(blocking=False):
            print("[OV] Idle, exiting to free memory.", flush=True)
            os._exit(0)


def main() -> None:
    try:
        server = Server(("127.0.0.1", OV_PORT), Handler)
    except OSError:
        print(f"[OV] Port {OV_PORT} is in use (server already running).", file=sys.stderr)
        return
    threading.Thread(target=_exit_when_idle, daemon=True).start()
    print(f"[OV] Listening on 127.0.0.1:{OV_PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()

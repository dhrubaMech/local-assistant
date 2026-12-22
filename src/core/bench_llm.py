"""Benchmark the local LLM (Ollama) so settings can be compared with numbers instead of feel.

Typical use (see `make bench-llm`):
    python -m src.core.bench_llm --label baseline
    python -m src.core.bench_llm --device both --label cpu-vs-gpu
    python -m src.core.bench_llm --label threads --device cpu --threads default,4,8,12
    python -m src.core.bench_llm --file README.md --label with-readme

What it does
- Sends the same prompt several times to Ollama (`/api/generate`, temperature 0) and reads the timing
  Ollama reports, so the numbers do not include UI or network overhead.
- A short warm-up run (not counted) loads the model first; every counted run starts with a unique line so
  Ollama cannot reuse a cached prompt and the prompt speed is real.
- `--device cpu|gpu|both` puts the model on the requested device by itself: it unloads the model, loads it
  again and checks where Ollama really placed it. If that is wrong it restarts the Ollama server in the
  right mode (GPU = Vulkan iGPU enabled, CPU = disabled), and afterwards restores the mode that
  `make serve-gpu` / `make serve-cpu` last set. Use --no-restart / --keep-mode to change that.
- A row whose real placement does not match the requested device is flagged and not saved.
- `--threads` runs the test once per `num_thread` value ("default" = let Ollama choose). Threads only matter on CPU.
- Results are appended to data/benchmarks/llm_bench.csv, so you can compare runs over time.

Flash attention / KV cache type (OLLAMA_FLASH_ATTENTION, OLLAMA_KV_CACHE_TYPE) are read by the Ollama server
when it starts. Set them in your shell before running the benchmark: restarts done by this script inherit them.
"""
import argparse
import csv
import os
import statistics
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

from src.core.llm_client import LocalLLMClient

NS = 1e9
DEFAULT_PROMPT = "Explain WASAPI loopback capture in about 150 words."
FILE_PROMPT = "Summarise the reference context in three short bullet points."
MAX_CONTEXT_CHARS = 12000  # same cap the chat uses for attached files
GPU_ENV = ("OLLAMA_VULKAN", "OLLAMA_IGPU_ENABLE")
CSV_FIELDS = [
    "timestamp", "label", "model", "device", "num_ctx", "threads", "runs",
    "prompt_tokens", "prompt_tok_s", "gen_tokens", "gen_tok_s", "total_s", "load_s",
    "model_mem_gb", "gpu_pct", "shell_flash_attention", "shell_kv_cache_type",
]


def _median(values: List[float]) -> float:
    return statistics.median(values) if values else 0.0


def _rate(tokens: float, seconds: float) -> float:
    return tokens / seconds if seconds > 0 else 0.0


def _generate(client: LocalLLMClient, model: str, prompt: str, options: Dict[str, Any]) -> Dict[str, float]:
    """One timed generation. Returns Ollama's own timings converted to seconds / tokens per second."""
    # A unique first line defeats Ollama's prompt cache, so prompt speed is measured honestly every time.
    unique_prompt = f"[run {os.getpid()}-{time.time_ns()}]\n{prompt}"
    payload = {
        "model": model,
        "prompt": unique_prompt,
        "stream": False,
        "think": False,
        "keep_alive": "10m",
        "options": options,
    }
    started = time.perf_counter()
    resp = requests.post(f"{client.base_url}/api/generate", json=payload, timeout=900)
    resp.raise_for_status()
    wall = time.perf_counter() - started
    data = resp.json()
    prompt_tokens = float(data.get("prompt_eval_count", 0))
    prompt_s = data.get("prompt_eval_duration", 0) / NS
    gen_tokens = float(data.get("eval_count", 0))
    gen_s = data.get("eval_duration", 0) / NS
    return {
        "prompt_tokens": prompt_tokens,
        "prompt_tok_s": _rate(prompt_tokens, prompt_s),
        "gen_tokens": gen_tokens,
        "gen_tok_s": _rate(gen_tokens, gen_s),
        "load_s": data.get("load_duration", 0) / NS,
        "total_s": data.get("total_duration", 0) / NS or wall,
    }


# --- where is the model really running? ---
def _model_state(client: LocalLLMClient, model: str) -> Optional[Tuple[float, float]]:
    """(memory in GB, percent on the GPU) of the loaded model from /api/ps, or None if it is not loaded."""
    try:
        resp = requests.get(f"{client.base_url}/api/ps", timeout=5)
        resp.raise_for_status()
        for entry in resp.json().get("models", []):
            if str(entry.get("name") or entry.get("model") or "").startswith(model):
                size = float(entry.get("size", 0))
                vram = float(entry.get("size_vram", 0))
                return size / 1024 ** 3, (100.0 * vram / size) if size else 0.0
    except Exception:
        pass
    return None


def _model_memory(client: LocalLLMClient, model: str) -> Tuple[float, float]:
    return _model_state(client, model) or (0.0, 0.0)


def _device_matches(want_gpu: bool, gpu_pct: float) -> bool:
    return gpu_pct >= 5 if want_gpu else gpu_pct < 5


def _unload(client: LocalLLMClient, model: str) -> None:
    """Drop the model from memory so the next request loads it fresh (and honours the device option)."""
    try:
        requests.post(f"{client.base_url}/api/generate", json={"model": model, "keep_alive": 0}, timeout=60)
    except requests.RequestException:
        return
    for _ in range(20):
        if _model_state(client, model) is None:
            return
        time.sleep(1)


def _probe(client: LocalLLMClient, model: str, want_gpu: bool) -> Optional[float]:
    """Load the model fresh for the requested device and return how much of it Ollama put on the GPU."""
    client.use_gpu = want_gpu
    print(f"[Device] Loading {model} fresh for {'GPU' if want_gpu else 'CPU'} and checking where it runs...")
    _unload(client, model)
    options = {"temperature": 0, "num_ctx": client.num_ctx, "num_predict": 4, **client._device_options()}
    _generate(client, model, "Say OK.", options)
    state = _model_state(client, model)
    return state[1] if state else None


def _persisted_gpu_mode() -> bool:
    """True if `make serve-gpu` left OLLAMA_VULKAN=1 in your user environment (the mode to restore afterwards)."""
    try:
        import winreg  # Windows only

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            value, _ = winreg.QueryValueEx(key, "OLLAMA_VULKAN")
        return str(value).strip() == "1"
    except Exception:
        return False


def _restart_ollama(client: LocalLLMClient, gpu: bool) -> bool:
    """Restart the Ollama server in GPU (Vulkan iGPU) or CPU mode for this session only."""
    print(f"[Ollama] Restarting the server in {'GPU (Vulkan iGPU)' if gpu else 'CPU'} mode...")
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", "Stop-Process -Name 'ollama*' -Force -ErrorAction SilentlyContinue"],
        check=False,
    )
    time.sleep(2)
    env = os.environ.copy()
    env["OLLAMA_NUM_CTX"] = str(client.num_ctx)
    for name in GPU_ENV:
        if gpu:
            env[name] = "1"
        else:
            env.pop(name, None)
    flags = 0
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        subprocess.Popen(
            ["ollama", "serve"], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=flags,
        )
    except OSError as exc:
        print(f"[ERROR] Could not start 'ollama serve': {exc}", file=sys.stderr)
        return False
    for _ in range(60):
        if client.is_alive():
            return True
        time.sleep(1)
    print("[ERROR] Ollama did not come back within 60 seconds.", file=sys.stderr)
    return False


def _prepare_device(client: LocalLLMClient, model: str, want_gpu: bool, auto_restart: bool) -> Tuple[bool, bool]:
    """Make sure the model runs on the requested device. Returns (ok, restarted_the_server)."""
    name = "GPU" if want_gpu else "CPU"
    pct = _probe(client, model, want_gpu)
    if pct is not None and _device_matches(want_gpu, pct):
        print(f"[Device] OK: {pct:.0f}% of the model is on the GPU ({name} as requested).")
        return True, False

    seen = "not loaded" if pct is None else f"{pct:.0f}% on the GPU"
    print(f"[Device] Mismatch: the model is {seen}, but {name} was requested.")
    if not auto_restart:
        return False, False
    if not _restart_ollama(client, want_gpu):
        return False, True
    pct = _probe(client, model, want_gpu)
    if pct is not None and _device_matches(want_gpu, pct):
        print(f"[Device] OK after restart: {pct:.0f}% of the model is on the GPU ({name} as requested).")
        return True, True
    return False, True


# --- benchmark ---
def _parse_threads(raw: str) -> List[Optional[int]]:
    values: List[Optional[int]] = []
    for part in raw.split(","):
        part = part.strip().lower()
        if part in ("", "default", "auto"):
            values.append(None)
        else:
            number = int(part)
            if number < 1:
                raise ValueError("thread counts must be 1 or more")
            values.append(number)
    return values or [None]


def _save_csv(rows: List[Dict[str, Any]]) -> Path:
    folder = Path(os.getenv("DATA_DIR", "./data")).resolve() / "benchmarks"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "llm_bench.csv"
    is_new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS, extrasaction="ignore")
        if is_new:
            writer.writeheader()
        writer.writerows(rows)
    return path


def _bench_device(
    client: LocalLLMClient, model: str, want_gpu: bool, args: argparse.Namespace,
    prompt: str, sweep: List[Optional[int]], stamp: str,
) -> List[Dict[str, Any]]:
    """Run the whole sweep for one device. The model must already be placed on that device."""
    client.use_gpu = want_gpu
    device = "GPU" if want_gpu else "CPU"
    base_options: Dict[str, Any] = {
        "temperature": 0,
        "seed": 42,
        "num_ctx": client.num_ctx,
        "num_predict": args.num_predict,
        **client._device_options(),
    }
    flash = os.getenv("OLLAMA_FLASH_ATTENTION", "")
    kv_type = os.getenv("OLLAMA_KV_CACHE_TYPE", "")
    rows: List[Dict[str, Any]] = []

    for threads in sweep:
        options = dict(base_options)
        if threads is not None:
            options["num_thread"] = threads
        name = str(threads) if threads is not None else "default"

        print(f"\n[{device} threads={name}] warm-up (loads the model, not counted)...")
        warm = _generate(client, model, prompt, {**options, "num_predict": 8})
        print(f"  loaded in {warm['load_s']:.1f}s")

        runs: List[Dict[str, float]] = []
        for number in range(1, args.runs + 1):
            result = _generate(client, model, prompt, options)
            runs.append(result)
            print(
                f"  run {number}/{args.runs}: prompt {result['prompt_tok_s']:.1f} tok/s"
                f" | generation {result['gen_tok_s']:.2f} tok/s"
                f" | {int(result['gen_tokens'])} tokens | {result['total_s']:.1f}s"
            )

        mem_gb, gpu_pct = _model_memory(client, model)
        valid = _device_matches(want_gpu, gpu_pct)
        if not valid:
            print(f"  [WARN] The model ended up {gpu_pct:.0f}% on the GPU while {device} was requested. "
                  "This row is flagged and will not be saved.")
        rows.append({
            "timestamp": stamp,
            "label": args.label,
            "model": model,
            "device": device,
            "num_ctx": client.num_ctx,
            "threads": name,
            "runs": args.runs,
            "prompt_tokens": int(_median([r["prompt_tokens"] for r in runs])),
            "prompt_tok_s": round(_median([r["prompt_tok_s"] for r in runs]), 2),
            "gen_tokens": int(_median([r["gen_tokens"] for r in runs])),
            "gen_tok_s": round(_median([r["gen_tok_s"] for r in runs]), 2),
            "total_s": round(_median([r["total_s"] for r in runs]), 2),
            "load_s": round(warm["load_s"], 2),
            "model_mem_gb": round(mem_gb, 2),
            "gpu_pct": round(gpu_pct),
            "shell_flash_attention": flash,
            "shell_kv_cache_type": kv_type,
            "valid": valid,
        })
    return rows


def run_benchmark(args: argparse.Namespace) -> int:
    client = LocalLLMClient()
    if client.backend == "openvino":
        print("[ERROR] bench-llm measures Ollama. Set LLM_BACKEND=ollama, or use 'make bench-ov'.", file=sys.stderr)
        return 1
    model = args.model or client.model
    if args.device == "both":
        devices = [False, True]
    elif args.device:
        devices = [args.device == "gpu"]
    else:
        devices = [client.use_gpu]

    if not client.is_alive():
        print(f"[ERROR] Ollama is not reachable at {client.base_url}. Run 'make serve' first.", file=sys.stderr)
        return 1
    try:
        sweep = _parse_threads(args.threads)
    except ValueError as exc:
        print(f"[ERROR] Bad --threads value: {exc}", file=sys.stderr)
        return 2

    prompt = args.prompt or (FILE_PROMPT if args.file else DEFAULT_PROMPT)
    if args.file:
        path = Path(args.file)
        if not path.exists():
            print(f"[ERROR] File not found: {path}", file=sys.stderr)
            return 2
        text = path.read_text(encoding="utf-8", errors="ignore")[:MAX_CONTEXT_CHARS]
        prompt = f"Reference Context:\n```\n{text}\n```\n\nQuestion:\n{prompt}"

    flash = os.getenv("OLLAMA_FLASH_ATTENTION", "")
    kv_type = os.getenv("OLLAMA_KV_CACHE_TYPE", "")
    names = " + ".join("GPU" if g else "CPU" for g in devices)
    print("=== LLM benchmark ===")
    print(f"Model: {model}   Device: {names}   Context: {client.num_ctx}   Runs: {args.runs}   Label: {args.label or '-'}")
    print(f"Prompt: {len(prompt)} characters{' (includes ' + args.file + ')' if args.file else ''}")
    print(f"This shell: OLLAMA_FLASH_ATTENTION={flash or '(not set)'}  OLLAMA_KV_CACHE_TYPE={kv_type or '(not set)'}"
          "  (a server restart by this script inherits them)")

    results: List[Dict[str, Any]] = []
    restarted = False
    exit_code = 0
    stamp = datetime.now().isoformat(timespec="seconds")
    try:
        for want_gpu in devices:
            ok, did_restart = _prepare_device(client, model, want_gpu, auto_restart=not args.no_restart)
            restarted = restarted or did_restart
            if not ok:
                where = "GPU" if want_gpu else "CPU"
                print(f"[ERROR] Could not get {model} to run on the {where}."
                      + (" Re-run without --no-restart to let the script restart Ollama." if args.no_restart else
                         " Check 'ollama ps' and the Ollama server log."), file=sys.stderr)
                exit_code = 1
                break
            results.extend(_bench_device(client, model, want_gpu, args, prompt, sweep, stamp))
    except requests.HTTPError as exc:
        detail = exc.response.text[:200] if exc.response is not None else ""
        print(f"\n[ERROR] Ollama rejected the request ({exc}). {detail}", file=sys.stderr)
        print(f"        Is '{model}' pulled? Try: ollama pull {model}", file=sys.stderr)
        exit_code = 1
    except requests.RequestException as exc:
        print(f"\n[ERROR] Request failed: {exc}", file=sys.stderr)
        exit_code = 1
    except KeyboardInterrupt:
        print("\n[Stopped]")
        exit_code = exit_code or 1
    finally:
        if restarted and not args.keep_mode:
            persisted = _persisted_gpu_mode()
            print(f"\n[Ollama] Restoring the server to its usual {'GPU' if persisted else 'CPU'} mode "
                  "(what 'make serve-gpu' / 'make serve-cpu' last set)...")
            _restart_ollama(client, persisted)

    if results:
        print("\n=== Results (median of runs; higher tok/s is better) ===")
        print(f"{'device':<7}{'threads':<11}{'prompt tok/s':>13}{'gen tok/s':>11}{'tokens':>8}{'total s':>9}"
              f"{'model GB':>10}{'on GPU':>8}")
        for row in results:
            flag = "" if row["valid"] else " !"
            print(
                f"{row['device']:<7}{row['threads'] + flag:<11}{row['prompt_tok_s']:>13.1f}{row['gen_tok_s']:>11.2f}"
                f"{row['gen_tokens']:>8}{row['total_s']:>9.1f}{row['model_mem_gb']:>10.2f}{str(row['gpu_pct']) + '%':>8}"
            )
        valid_rows = [r for r in results if r["valid"]]
        if valid_rows:
            best = max(valid_rows, key=lambda r: r["gen_tok_s"])
            print(f"\nFastest generation: {best['device']} threads={best['threads']} at {best['gen_tok_s']:.2f} tok/s.")
        if len(valid_rows) < len(results):
            print("Rows marked '!' ran on a different device than requested and are not saved.")
        if valid_rows and not args.no_save:
            print(f"Saved to {_save_csv(valid_rows)}")
    return exit_code


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark the local Ollama LLM (speed and memory).")
    parser.add_argument("--model", default="", help="Model tag (default: LLM_MODEL from .env)")
    parser.add_argument("--runs", type=int, default=3, help="Counted runs per setting (default 3)")
    parser.add_argument("--threads", default="default",
                        help='Comma list of num_thread values to compare, e.g. "default,4,8,12" (default: "default")')
    parser.add_argument("--device", choices=["cpu", "gpu", "both"], default="",
                        help="Device to test; the script puts the model there itself (default: LLM_DEVICE from .env)")
    parser.add_argument("--no-restart", action="store_true",
                        help="Never restart Ollama; fail if the model is not on the requested device")
    parser.add_argument("--keep-mode", action="store_true",
                        help="Leave Ollama in the mode used by the benchmark instead of restoring your usual one")
    parser.add_argument("--num-predict", type=int, default=128, help="Tokens to generate per run (default 128)")
    parser.add_argument("--prompt", default="", help="Custom prompt")
    parser.add_argument("--file", default="", help="Attach a text file as context (like the chat attachment)")
    parser.add_argument("--label", default="", help='Tag for this run in the results, e.g. "baseline" or "flash+q8"')
    parser.add_argument("--no-save", action="store_true", help="Do not append results to data/benchmarks/llm_bench.csv")
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be 1 or more")
    sys.exit(run_benchmark(args))


if __name__ == "__main__":
    main()

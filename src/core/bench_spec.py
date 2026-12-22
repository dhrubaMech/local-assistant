"""Benchmark speculative decoding with llama.cpp's llama-server (baseline vs target+draft).

Typical use (see `make bench-spec`):
    python -m src.core.bench_spec --model path/to/qwen3-8b.gguf --draft path/to/qwen3-0.6b.gguf --label spec-gpu
    python -m src.core.bench_spec --model path/to/qwen3-8b.gguf --draft path/to/qwen3-0.6b.gguf --device both
    python -m src.core.bench_spec --model path/to/qwen3-8b.gguf --draft path/to/qwen3-0.6b.gguf --file README.md

What it does:
- Stops Local Assistant dashboard/UI processes and Ollama first so RAM and iGPU VRAM are free.
- Starts `llama-server` on a local port, runs a warm-up, then runs counted requests with temperature 0
  and `cache_prompt: false` (same default prompt as `bench_llm.py` for apples-to-apples comparison).
- When `--draft` is given, runs baseline (target alone) and speculative (target + draft) back-to-back
  and prints the speedup ratio.
- Appends results to data/benchmarks/spec_bench.csv.
"""
import argparse
import csv
import json
import os
import shutil
import statistics
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

DEFAULT_PROMPT = "Explain WASAPI loopback capture in about 150 words."
FILE_PROMPT = "Summarise the reference context in three short bullet points."
MAX_CONTEXT_CHARS = 12000
CSV_FIELDS = [
    "timestamp", "label", "mode", "model", "draft", "device", "gpu_layers",
    "draft_max", "num_ctx", "runs", "prompt_tokens", "prompt_tok_s",
    "gen_tokens", "gen_tok_s", "ttft_s", "total_s", "load_s",
]


def _stop_background() -> None:
    """Close dashboard/UI and Ollama processes so the benchmark gets clean RAM and iGPU memory."""
    if sys.platform != "win32":
        return
    ps = (
        "Stop-Process -Name 'ollama*','llama-server' -Force -ErrorAction SilentlyContinue; "
        "Get-CimInstance Win32_Process | Where-Object { "
        "$_.CommandLine -match 'src\\.ui\\.(todo_widget|dashboard|qml_dashboard)|src\\.workflows\\.meeting_mom|src\\.core\\.ov_server' "
        "} | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=False, capture_output=True)
    time.sleep(1.5)


def _resolve_gguf(spec: str) -> Tuple[Path, str]:
    """Accept either a local .gguf file path or an Ollama tag (e.g. 'qwen3:8b') and return (blob_path, label)."""
    p = Path(spec).expanduser()
    if p.is_file():
        return p.resolve(), p.name

    name, _, tag = spec.strip().partition(":")
    tag = tag or "latest"
    models_root = Path(os.getenv("OLLAMA_MODELS") or (Path.home() / ".ollama" / "models"))
    manifest = models_root / "manifests" / "registry.ollama.ai" / "library" / name / tag
    if manifest.is_file():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            for layer in data.get("layers", []):
                if "model" in str(layer.get("mediaType", "")):
                    digest = str(layer.get("digest", "")).replace(":", "-")
                    blob = models_root / "blobs" / digest
                    if blob.is_file():
                        return blob, spec.strip()
        except Exception:
            pass

    raise FileNotFoundError(
        f"Model '{spec}' is not present locally (checked file path and {models_root}).\n"
        f"Download it first with: make download-llm   (or: ollama pull {spec})"
    )


def _find_server(explicit: str) -> str:
    local_bin = Path("tools") / "llama.cpp" / "llama-server.exe"
    candidate = (
        explicit
        or os.getenv("LLAMA_SERVER", "")
        or (str(local_bin) if local_bin.is_file() else "")
        or shutil.which("llama-server")
        or ""
    )
    if candidate and Path(candidate).exists():
        return str(Path(candidate))
    if candidate and shutil.which(candidate):
        return shutil.which(candidate) or candidate
    raise FileNotFoundError(
        "llama-server executable not found. Run `make setup-llamacpp` (or pass --server <path> / put llama-server.exe on PATH)."
    )


def _wait_health(base_url: str, proc: subprocess.Popen, timeout_s: float = 180.0) -> float:
    t0 = time.perf_counter()
    deadline = t0 + timeout_s
    while time.perf_counter() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"llama-server exited early with code {proc.returncode}.")
        try:
            r = requests.get(f"{base_url}/health", timeout=2)
            if r.status_code == 200 and r.json().get("status") == "ok":
                return time.perf_counter() - t0
        except Exception:
            pass
        time.sleep(0.5)
    raise TimeoutError(f"llama-server did not become ready within {timeout_s:.0f}s.")


def _complete(base_url: str, prompt: str, num_predict: int, timeout_s: float = 600.0) -> Dict[str, float]:
    t0 = time.perf_counter()
    resp = requests.post(
        f"{base_url}/completion",
        json={
            "prompt": prompt,
            "n_predict": num_predict,
            "temperature": 0.0,
            "cache_prompt": False,
            "stream": False,
        },
        timeout=(10, timeout_s),
    )
    resp.raise_for_status()
    wall_s = time.perf_counter() - t0
    data = resp.json()
    timings = data.get("timings") or {}
    p_tok = float(timings.get("prompt_n") or 0)
    g_tok = float(timings.get("predicted_n") or 0)
    p_ms = float(timings.get("prompt_ms") or 0)
    g_ms = float(timings.get("predicted_ms") or 0)
    p_tps = float(timings.get("prompt_per_second") or (p_tok / (p_ms / 1000.0) if p_ms > 0 else 0.0))
    g_tps = float(timings.get("predicted_per_second") or (g_tok / (g_ms / 1000.0) if g_ms > 0 else 0.0))
    return {
        "prompt_tokens": p_tok,
        "prompt_tok_s": p_tps,
        "gen_tokens": g_tok,
        "gen_tok_s": g_tps,
        "ttft_s": p_ms / 1000.0 if p_ms > 0 else 0.0,
        "total_s": wall_s,
    }


def _bench_one(
    server_bin: str,
    model: Path,
    model_name: str,
    draft: Optional[Path],
    draft_name: str,
    device: str,
    gpu_layers: int,
    draft_max: int,
    num_ctx: int,
    port: int,
    base_prompt: str,
    num_predict: int,
    runs: int,
    label: str,
) -> Dict[str, Any]:
    mode = "speculative" if draft else "baseline"
    base_url = f"http://127.0.0.1:{port}"
    cmd = [
        server_bin,
        "-m", str(model),
        "-ngl", str(gpu_layers),
        "-c", str(num_ctx),
        "--host", "127.0.0.1",
        "--port", str(port),
        "-fa", "on",
    ]
    if draft:
        cmd += ["-md", str(draft), "-ngld", str(gpu_layers), "--spec-draft-n-max", str(draft_max)]

    print(f"\n=== [{mode.upper()} | {device.upper()} | ngl={gpu_layers}] {model_name}"
          + (f" + draft {draft_name} (max={draft_max})" if draft else "") + " ===")
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        load_s = _wait_health(base_url, proc)
        print(f"  Server ready in {load_s:.1f}s; warming up...")
        _complete(base_url, "Say OK.", num_predict=16, timeout_s=300.0)

        samples: List[Dict[str, float]] = []
        for idx in range(1, runs + 1):
            prompt = f"[bench {int(time.time() * 1000)} run {idx}]\n{base_prompt}"
            m = _complete(base_url, prompt, num_predict=num_predict)
            samples.append(m)
            print(
                f"  run {idx}/{runs}: prompt {m['prompt_tokens']:.0f} tok @ {m['prompt_tok_s']:.1f} tok/s | "
                f"gen {m['gen_tokens']:.0f} tok @ {m['gen_tok_s']:.1f} tok/s | "
                f"ttft {m['ttft_s']:.2f}s | total {m['total_s']:.2f}s"
            )
    except Exception:
        if proc.poll() is not None and proc.stderr:
            err = proc.stderr.read().strip().splitlines()[-10:]
            if err:
                print("\n".join(err), file=sys.stderr)
        raise
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    med = lambda k: round(statistics.median(s[k] for s in samples), 2)
    return {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "label": label,
        "mode": mode,
        "model": model_name,
        "draft": draft_name if draft else "",
        "device": device,
        "gpu_layers": gpu_layers,
        "draft_max": draft_max if draft else 0,
        "num_ctx": num_ctx,
        "runs": runs,
        "prompt_tokens": int(round(med("prompt_tokens"))),
        "prompt_tok_s": med("prompt_tok_s"),
        "gen_tokens": int(round(med("gen_tokens"))),
        "gen_tok_s": med("gen_tok_s"),
        "ttft_s": med("ttft_s"),
        "total_s": med("total_s"),
        "load_s": round(load_s, 2),
    }


def _save_csv(rows: List[Dict[str, Any]]) -> Path:
    out_dir = Path(os.getenv("DATA_DIR", "./data")) / "benchmarks"
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / "spec_bench.csv"
    write_header = not csv_path.exists()
    with csv_path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        if write_header:
            w.writeheader()
        w.writerows(rows)
    return csv_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark llama-server baseline vs speculative decoding.")
    parser.add_argument("--model", default=os.getenv("LLM_MODEL", "qwen3:8b"),
                        help="Ollama tag (e.g. qwen3:8b) or path to target GGUF (default: LLM_MODEL)")
    parser.add_argument("--draft", default="",
                        help="Ollama tag (e.g. qwen3:4b, qwen3:0.6b) or path to draft GGUF (same tokenizer family)")
    parser.add_argument("--server", default="", help="Path to llama-server.exe (or set LLAMA_SERVER / PATH)")
    parser.add_argument("--device", choices=("gpu", "cpu", "both"), default="gpu", help="Device to test (default: gpu)")
    parser.add_argument("--gpu-layers", type=int, default=99, help="Layers offloaded in GPU mode (default: 99)")
    parser.add_argument("--draft-max", type=int, default=8, help="Max draft tokens per step (default: 8)")
    parser.add_argument("--ctx", type=int, default=int(os.getenv("LLM_CONTEXT_WINDOW", "4096")), help="Context window")
    parser.add_argument("--runs", type=int, default=3, help="Counted runs per configuration (default: 3)")
    parser.add_argument("--num-predict", type=int, default=200, help="Max tokens to generate (default: 200)")
    parser.add_argument("--prompt", default="", help="Custom prompt text")
    parser.add_argument("--file", default="", help="Attach a file to benchmark prompt processing")
    parser.add_argument("--label", default="", help="Label stored in CSV")
    parser.add_argument("--port", type=int, default=18081, help="Local llama-server port (default: 18081)")
    parser.add_argument("--no-save", action="store_true", help="Do not append to CSV")
    args = parser.parse_args()

    try:
        model_path, model_name = _resolve_gguf(args.model)
    except FileNotFoundError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        sys.exit(1)

    draft_path: Optional[Path] = None
    draft_name = ""
    if args.draft:
        try:
            draft_path, draft_name = _resolve_gguf(args.draft)
        except FileNotFoundError as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            sys.exit(1)

    try:
        server_bin = _find_server(args.server)
    except FileNotFoundError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        sys.exit(1)

    if args.file:
        text = Path(args.file).read_text(encoding="utf-8", errors="ignore")[:MAX_CONTEXT_CHARS]
        base_prompt = f"Reference Context:\n```\n{text}\n```\n\n{args.prompt or FILE_PROMPT}"
    else:
        base_prompt = args.prompt or DEFAULT_PROMPT

    print("[Bench-Spec] Stopping dashboard/UI and Ollama background processes...")
    _stop_background()

    devices = ["cpu", "gpu"] if args.device == "both" else [args.device]
    rows: List[Dict[str, Any]] = []
    for dev in devices:
        ngl = args.gpu_layers if dev == "gpu" else 0
        base_row = _bench_one(
            server_bin, model_path, model_name, None, "", dev, ngl, args.draft_max,
            args.ctx, args.port, base_prompt, args.num_predict, args.runs, args.label,
        )
        rows.append(base_row)
        if draft_path:
            spec_row = _bench_one(
                server_bin, model_path, model_name, draft_path, draft_name, dev, ngl, args.draft_max,
                args.ctx, args.port, base_prompt, args.num_predict, args.runs, args.label,
            )
            rows.append(spec_row)
            if base_row["gen_tok_s"] > 0:
                gain = spec_row["gen_tok_s"] / base_row["gen_tok_s"]
                print(
                    f"\n>>> [{dev.upper()}] Speculative speedup: {gain:.2f}x "
                    f"({base_row['gen_tok_s']:.1f} -> {spec_row['gen_tok_s']:.1f} tok/s, "
                    f"total {base_row['total_s']:.2f}s -> {spec_row['total_s']:.2f}s)"
                )

    print("\n--- Summary (medians) ---")
    print(f"{'Mode':<12} {'Dev':<4} {'Load(s)':>7} {'TTFT(s)':>8} {'Prompt tok/s':>13} {'Gen tok/s':>10} {'Total(s)':>9}")
    for r in rows:
        print(
            f"{r['mode']:<12} {r['device']:<4} {r['load_s']:>7.1f} {r['ttft_s']:>8.2f} "
            f"{r['prompt_tok_s']:>13.1f} {r['gen_tok_s']:>10.1f} {r['total_s']:>9.2f}"
        )

    if not args.no_save and rows:
        path = _save_csv(rows)
        print(f"\nSaved to {path}")


if __name__ == "__main__":
    main()

"""Benchmark OpenVINO GenAI (`openvino_genai`) for local LLM inference on Intel GPU / NPU / CPU.

Typical use (see `make bench-ov`):
    python -m src.core.bench_openvino --model ./models/Qwen3-8B-int4-ov --device GPU --label ov-gpu
    python -m src.core.bench_openvino --model ./models/Qwen3-8B-int4-ov --device GPU,CPU --runs 3
    python -m src.core.bench_openvino --model ./models/Qwen3-8B-int4-ov --device GPU --file README.md

What it does:
- Stops Local Assistant dashboard/UI processes and Ollama first so RAM and iGPU VRAM are free.
- Loads an OpenVINO IR LLM directory via `openvino_genai.LLMPipeline`, runs a warm-up, then runs
  counted greedy generations using the same default prompt as `bench_llm.py`.
- Reports load time, TTFT (time to first token), prompt tok/s, generation tok/s, and total time.
- Appends results to data/benchmarks/openvino_bench.csv.
"""
import argparse
import csv
import gc
import os
import statistics
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

DEFAULT_PROMPT = "Explain WASAPI loopback capture in about 150 words."
FILE_PROMPT = "Summarise the reference context in three short bullet points."
MAX_CONTEXT_CHARS = 12000
CSV_FIELDS = [
    "timestamp", "label", "model", "device", "runs",
    "prompt_tokens", "prompt_tok_s", "gen_tokens", "gen_tok_s",
    "ttft_s", "total_s", "load_s",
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


def _extract_metrics(result: Any, first_tok_s: float, wall_s: float) -> Dict[str, float]:
    """Read PerfMetrics from openvino_genai DecodedResults, falling back to wall-clock if unavailable."""
    pm = getattr(result, "perf_metrics", None)
    if pm is not None:
        try:
            ttft_s = float(pm.get_ttft().mean) / 1000.0
            gen_tok_s = float(pm.get_throughput().mean)
            p_tok = float(pm.get_num_input_tokens())
            g_tok = float(pm.get_num_generated_tokens())
            p_tps = p_tok / ttft_s if ttft_s > 0 else 0.0
            return {
                "prompt_tokens": p_tok,
                "prompt_tok_s": p_tps,
                "gen_tokens": g_tok,
                "gen_tok_s": gen_tok_s,
                "ttft_s": ttft_s,
                "total_s": wall_s,
            }
        except Exception:
            pass

    text = str(result)
    approx_tok = max(1.0, len(text.split()) * 1.3)
    decode_s = max(0.001, wall_s - first_tok_s)
    return {
        "prompt_tokens": 0.0,
        "prompt_tok_s": 0.0,
        "gen_tokens": approx_tok,
        "gen_tok_s": approx_tok / decode_s,
        "ttft_s": first_tok_s,
        "total_s": wall_s,
    }


def _bench_device(
    ov_genai: Any,
    model_dir: Path,
    device: str,
    base_prompt: str,
    num_predict: int,
    runs: int,
    label: str,
) -> Dict[str, Any]:
    is_vlm = any((model_dir / f).exists() for f in (
        "openvino_vision_embeddings_model.xml",
        "openvino_text_embeddings_model.xml",
        "openvino_merger_model.xml",
    ))
    pipe_cls = ov_genai.VLMPipeline if is_vlm else ov_genai.LLMPipeline
    print(f"\n=== [OpenVINO GenAI ({'VLM' if is_vlm else 'LLM'}) | {device}] {model_dir.name} ===")
    t_load = time.perf_counter()
    pipe = pipe_cls(str(model_dir), device)
    load_s = time.perf_counter() - t_load
    print(f"  Loaded on {device} in {load_s:.1f}s; warming up...")

    warm_cfg = ov_genai.GenerationConfig()
    warm_cfg.max_new_tokens = 16
    warm_cfg.do_sample = False
    pipe.generate("Say OK.", generation_config=warm_cfg)

    cfg = ov_genai.GenerationConfig()
    cfg.max_new_tokens = num_predict
    cfg.do_sample = False

    samples: List[Dict[str, float]] = []
    for idx in range(1, runs + 1):
        prompt = f"[bench {int(time.time() * 1000)} run {idx}]\n{base_prompt}"
        first_tok_s = 0.0
        t0 = time.perf_counter()

        def _streamer(_subword: str) -> bool:
            nonlocal first_tok_s
            if first_tok_s == 0.0:
                first_tok_s = time.perf_counter() - t0
            return False

        result = pipe.generate(prompt, generation_config=cfg, streamer=_streamer)
        wall_s = time.perf_counter() - t0
        m = _extract_metrics(result, first_tok_s, wall_s)
        samples.append(m)
        print(
            f"  run {idx}/{runs}: prompt {m['prompt_tokens']:.0f} tok @ {m['prompt_tok_s']:.1f} tok/s | "
            f"gen {m['gen_tokens']:.0f} tok @ {m['gen_tok_s']:.1f} tok/s | "
            f"ttft {m['ttft_s']:.2f}s | total {m['total_s']:.2f}s"
        )

    del pipe
    gc.collect()

    med = lambda k: round(statistics.median(s[k] for s in samples), 2)
    return {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "label": label,
        "model": model_dir.name,
        "device": device,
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
    csv_path = out_dir / "openvino_bench.csv"
    write_header = not csv_path.exists()
    with csv_path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        if write_header:
            w.writeheader()
        w.writerows(rows)
    return csv_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark OpenVINO GenAI LLM on Intel GPU/NPU/CPU.")
    parser.add_argument("--model", required=True, help="Path to local OpenVINO IR model directory")
    parser.add_argument("--device", default="GPU", help="Device(s), comma-separated: GPU, CPU, NPU (default: GPU)")
    parser.add_argument("--runs", type=int, default=3, help="Counted runs per device (default: 3)")
    parser.add_argument("--num-predict", type=int, default=200, help="Max new tokens (default: 200)")
    parser.add_argument("--prompt", default="", help="Custom prompt text")
    parser.add_argument("--file", default="", help="Attach a file to benchmark prompt processing")
    parser.add_argument("--label", default="", help="Label stored in CSV")
    parser.add_argument("--no-save", action="store_true", help="Do not append to CSV")
    args = parser.parse_args()

    try:
        import openvino_genai as ov_genai
    except ImportError:
        print(
            "[ERROR] openvino_genai is not installed. Run:\n"
            "  .venv\\Scripts\\pip install openvino-genai",
            file=sys.stderr,
        )
        sys.exit(1)

    model_dir = Path(args.model).expanduser().resolve()
    if not model_dir.is_dir():
        print(
            f"[ERROR] OpenVINO model directory not found: {model_dir}\n"
            "Download one first, e.g.:\n"
            "  huggingface-cli download OpenVINO/Qwen3-8B-int4-ov --local-dir models/Qwen3-8B-int4-ov",
            file=sys.stderr,
        )
        sys.exit(1)

    if args.file:
        text = Path(args.file).read_text(encoding="utf-8", errors="ignore")[:MAX_CONTEXT_CHARS]
        base_prompt = f"Reference Context:\n```\n{text}\n```\n\n{args.prompt or FILE_PROMPT}"
    else:
        base_prompt = args.prompt or DEFAULT_PROMPT

    print("[Bench-OV] Stopping dashboard/UI and Ollama background processes...")
    _stop_background()

    devices = [d.strip().upper() for d in args.device.split(",") if d.strip()]
    rows: List[Dict[str, Any]] = []
    for dev in devices:
        rows.append(_bench_device(ov_genai, model_dir, dev, base_prompt, args.num_predict, args.runs, args.label))

    print("\n--- Summary (medians) ---")
    print(f"{'Device':<8} {'Load(s)':>7} {'TTFT(s)':>8} {'Prompt tok/s':>13} {'Gen tok/s':>10} {'Total(s)':>9}")
    for r in rows:
        print(
            f"{r['device']:<8} {r['load_s']:>7.1f} {r['ttft_s']:>8.2f} "
            f"{r['prompt_tok_s']:>13.1f} {r['gen_tok_s']:>10.1f} {r['total_s']:>9.2f}"
        )

    if not args.no_save and rows:
        path = _save_csv(rows)
        print(f"\nSaved to {path}")


if __name__ == "__main__":
    main()

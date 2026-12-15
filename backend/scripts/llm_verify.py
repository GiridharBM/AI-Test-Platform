"""Reproducible GPU-verification probe for the M17-B sidecar (stdlib only).

Sends a fixed canary prompt to a running Ollama sidecar over loopback,
records timings, samples VRAM during generation, and collects whatever
offload evidence is available (``ollama ps`` when the CLI exists).

A fast canary reply is NOT evidence of GPU use. Only the offload record
(``processor`` below, e.g. ``8%/92% CPU/GPU``) distinguishes full GPU,
partial offload, CPU, and unavailable states. When that record cannot be
obtained the verdict is ``unknown-offload`` — never GPU.

Exit codes: 0 serving+model ok; 2 runtime unavailable; 3 model missing.
"""

import argparse
import json
import subprocess
import sys
import threading
import time
import urllib.request

CANARY_PROMPT = (
    "Reply with exactly this string on one line and nothing else: "
    "M17B-CANARY-OK"
)


def _http_json(url, payload=None, timeout=30):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode()
        headers = {"Content-Type": "application/json"}
    request = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode())


def _smi_free_mb():
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free",
             "--format=csv,noheader,nounits"],
            capture_output=True, timeout=10)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    try:
        return min(int(float(line.strip()))
                   for line in proc.stdout.decode().splitlines() if line.strip())
    except ValueError:
        return None


def _ollama_ps():
    try:
        proc = subprocess.run(["ollama", "ps"], capture_output=True,
                              timeout=15, text=True)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", default="http://127.0.0.1:11434")
    parser.add_argument("--model", default="qwen2.5-coder:7b")
    parser.add_argument("--prompt", default=CANARY_PROMPT)
    parser.add_argument("--num-predict", type=int, default=32)
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    evidence: dict = {
        "endpoint": args.endpoint, "model": args.model,
        "canary_prompt": args.prompt,
    }
    if not args.endpoint.startswith("http://127."):
        if "localhost" not in args.endpoint and "::1" not in args.endpoint:
            print("refusing non-loopback endpoint", file=sys.stderr)
            return 2

    evidence["vram_free_before_mb"] = _smi_free_mb()
    try:
        tags = _http_json(args.endpoint + "/api/tags", timeout=10)
    except Exception as exc:
        print(f"runtime unavailable: {exc}", file=sys.stderr)
        return 2
    models = [m.get("name") for m in tags.get("models", []) if isinstance(m, dict)]
    evidence["models"] = sorted(models)
    if args.model not in models:
        print(f"model {args.model!r} not present", file=sys.stderr)
        return 3

    samples: list = []
    stop = threading.Event()

    def _sample():
        while not stop.is_set():
            free = _smi_free_mb()
            if free is not None:
                samples.append(free)
            time.sleep(0.5)

    sampler = threading.Thread(target=_sample, daemon=True)
    start = time.time()
    sampler.start()
    try:
        body = _http_json(args.endpoint + "/api/generate", {
            "model": args.model, "prompt": args.prompt, "stream": False,
            "options": {"temperature": 0, "num_predict": args.num_predict},
        }, timeout=args.timeout)
    except Exception as exc:
        stop.set()
        print(f"canary failed: {exc}", file=sys.stderr)
        return 2
    elapsed = time.time() - start
    stop.set()
    sampler.join(timeout=5)

    evidence["canary_seconds"] = round(elapsed, 2)
    evidence["canary_response"] = body.get("response")
    evidence["eval_count"] = body.get("eval_count")
    evidence["eval_duration_s"] = round(body.get("eval_duration", 0) / 1e9, 2)
    evidence["load_duration_s"] = round(body.get("load_duration", 0) / 1e9, 2)
    evidence["vram_free_min_during_mb"] = min(samples) if samples else None
    evidence["vram_free_after_mb"] = _smi_free_mb()
    evidence["ollama_ps"] = _ollama_ps()

    ps = evidence["ollama_ps"] or ""
    if "CPU/GPU" in ps:
        verdict = "gpu-partial-offload"
    elif "100% GPU" in ps:
        verdict = "gpu-full"
    elif not evidence["ollama_ps"]:
        verdict = "unknown-offload"
    elif "GPU" in ps:
        verdict = "gpu-offload-reported"
    else:
        verdict = "cpu-or-unknown"
    evidence["verdict"] = verdict

    print(json.dumps(evidence, indent=2))
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            json.dump(evidence, handle, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

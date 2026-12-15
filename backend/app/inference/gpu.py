"""GPU detection and VRAM gating for local inference (Milestone 17-B).

Honest, read-only hardware probing: ``nvidia-smi`` presence plus VRAM
accounting. This module never loads models and never claims GPU compute it
did not measure — absence of ``nvidia-smi`` (or a failed probe) means
``available: False``, never a fabricated zero-GPU record.

Only the standard library is used so these checks run anywhere (CI, laptop,
container) without new dependencies.
"""

import csv
import io
import logging
import shutil
import subprocess

logger = logging.getLogger(__name__)

_SMI_QUERY = (
    "nvidia-smi",
    "--query-gpu=name,driver_version,memory.total,memory.free",
    "--format=csv,noheader,nounits",
)
_SMI_TIMEOUT_SECONDS = 10


def _parse_mib(raw: str) -> int | None:
    try:
        return int(float(raw.strip().rstrip("MiB").strip()))
    except (ValueError, AttributeError):
        return None


def parse_smi_csv(text: str) -> list[dict]:
    """Parse ``nvidia-smi --format=csv`` rows into GPU records.

    Tolerant of a header line, blank lines, and CRLF. Rows that do not carry
    usable VRAM numbers are skipped; an empty list means "no usable GPU data".
    """
    gpus: list[dict] = []
    reader = csv.reader(io.StringIO(text))
    for row in reader:
        cells = [c.strip() for c in row]
        if not cells or all(not c for c in cells):
            continue
        if len(cells) < 4:
            continue
        if cells[2].lower().startswith("memory") or cells[0].lower() == "name":
            continue  # header row
        total = _parse_mib(cells[2])
        free = _parse_mib(cells[3])
        if total is None or free is None:
            continue
        gpus.append({
            "name": cells[0],
            "driver_version": cells[1],
            "total_mb": total,
            "free_mb": free,
        })
    return gpus


def gpu_info(timeout: int = _SMI_TIMEOUT_SECONDS) -> dict:
    """Probe NVIDIA GPU presence and VRAM. Never raises.

    Returns ``{"available", "count", "primary", "gpus", "error"}`` where
    ``primary`` is the GPU with the most free VRAM (or None). ``available``
    is True only when at least one GPU row parsed successfully.
    """
    smi = shutil.which("nvidia-smi")
    if not smi:
        return {
            "available": False, "count": 0, "primary": None, "gpus": [],
            "error": "nvidia-smi not found on PATH",
        }
    try:
        proc = subprocess.run(
            [smi, *_SMI_QUERY[1:]],
            capture_output=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {
            "available": False, "count": 0, "primary": None, "gpus": [],
            "error": f"nvidia-smi timed out after {timeout}s",
        }
    except OSError as exc:
        return {
            "available": False, "count": 0, "primary": None, "gpus": [],
            "error": f"nvidia-smi could not run: {exc}",
        }
    if proc.returncode != 0:
        detail = proc.stderr.decode(errors="replace").strip()
        return {
            "available": False, "count": 0, "primary": None, "gpus": [],
            "error": f"nvidia-smi exited {proc.returncode}: {detail}",
        }
    gpus = parse_smi_csv(proc.stdout.decode(errors="replace"))
    if not gpus:
        return {
            "available": False, "count": 0, "primary": None, "gpus": [],
            "error": "nvidia-smi returned no usable GPU rows",
        }
    primary = max(gpus, key=lambda g: g["free_mb"])
    return {
        "available": True, "count": len(gpus), "primary": primary,
        "gpus": gpus, "error": None,
    }


def check_vram(min_mb: int, info: dict | None = None) -> dict:
    """Apply the VRAM gate. Advisory: callers decide whether to block.

    ``min_mb <= 0`` disables the gate (always ok). Returns
    ``{"ok", "message", "info"}``; ``ok`` is False when no GPU is visible or
    free VRAM is below the floor.
    """
    if min_mb <= 0:
        return {"ok": True, "message": "VRAM gate disabled", "info": info}
    info = info if info is not None else gpu_info()
    if not info.get("available"):
        return {
            "ok": False,
            "message": f"no NVIDIA GPU visible ({info.get('error')})",
            "info": info,
        }
    free = info["primary"]["free_mb"]
    if free < min_mb:
        return {
            "ok": False,
            "message": (
                f"insufficient free VRAM: {free} MiB available, "
                f"{min_mb} MiB required"
            ),
            "info": info,
        }
    return {
        "ok": True,
        "message": f"VRAM ok: {free} MiB free on {info['primary']['name']}",
        "info": info,
    }

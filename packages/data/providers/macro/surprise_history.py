"""Makro sürpriz geçmişi (dp_evidence: "sürpriz geçmiş sürpriz oynaklığıyla normalleşir").

Her eşleşen açıklamanın sürprizi (resmî gerçekleşen − takvim beklentisi, takvim biriminde)
kalıcı deftere bir kez yazılır. Bir seride en az MIN_N sürpriz birikince normalleştirme
ölçeği o sürprizlerin standart sapması olur; o zamana kadar seri tanımındaki ilk ölçek
(spec.sigma) kullanılır. Böylece ölçek koddan değil veriden gelir; değer uydurulmaz.
Fikstür (test) verisi deftere yazılmaz.
"""
from __future__ import annotations

import os
import statistics
from pathlib import Path
from typing import Any

from packages.ops.store import append_jsonl_rotating, read_jsonl_tail

MIN_N = 8


def path() -> Path:
    return Path(os.environ.get("MACRO_SURPRISE_HISTORY_PATH", "data/runtime/macro_surprise_history.jsonl"))


def _rows() -> list[dict[str, Any]]:
    return read_jsonl_tail(path(), 20_000)


def record(series_key: str, release_id: str, actual: float, expected: float) -> bool:
    """Sürprizi bir kez yaz (seri + açıklama kimliği). Yazıldıysa True."""
    key = f"{series_key}|{release_id}"
    if any(r.get("key") == key for r in _rows()):
        return False
    try:
        append_jsonl_rotating(path(), {"key": key, "series": series_key, "release": release_id,
                                       "actual": float(actual), "expected": float(expected),
                                       "surprise": float(actual) - float(expected)}, max_bytes=2_000_000)
    except (OSError, TypeError, ValueError):
        return False
    return True


def sigma(series_key: str) -> float | None:
    """Seri için ölçülen sürpriz oynaklığı; MIN_N'den az örnek ya da sıfır yayılım → None."""
    vals = [float(r["surprise"]) for r in _rows() if r.get("series") == series_key and r.get("surprise") is not None]
    if len(vals) < MIN_N:
        return None
    sd = statistics.stdev(vals)
    return sd if sd > 0 else None


def summary() -> dict[str, Any]:
    by: dict[str, list[float]] = {}
    for r in _rows():
        by.setdefault(str(r.get("series")), []).append(float(r.get("surprise") or 0.0))
    return {k: {"n": len(v), "sigma": round(statistics.stdev(v), 6) if len(v) >= MIN_N and statistics.stdev(v) > 0
                else None} for k, v in by.items()}


__all__ = ["MIN_N", "record", "sigma", "summary"]

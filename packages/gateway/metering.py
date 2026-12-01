"""Kullanım ölçümü (sv_billing): kiracı × gün × uç çağrı sayısı ve teslim edilen sinyal.

Aylık rapor faturalamaya girdi olur (ödeme sağlayıcısı bağlı değil; owner'ın hesabı).
"""
from __future__ import annotations

import json
import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from packages.ops.store import write_text_atomic

_LOCK = threading.Lock()


def path() -> Path:
    return Path(os.environ.get("GATEWAY_USAGE_PATH", "data/runtime/gateway_usage.json"))


def _load() -> dict[str, Any]:
    try:
        return json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def record(tenant_id: str, endpoint: str, *, signals: int = 0, now: datetime | None = None) -> int:
    """Çağrıyı say; bugünkü toplam çağrıyı döndür."""
    day = (now or datetime.now(UTC)).date().isoformat()
    with _LOCK:
        data = _load()
        row = data.setdefault(day, {}).setdefault(tenant_id, {"calls": 0, "signals": 0, "by_endpoint": {}})
        row["calls"] += 1
        row["signals"] += int(signals)
        row["by_endpoint"][endpoint] = int(row["by_endpoint"].get(endpoint, 0)) + 1
        path().parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(path(), json.dumps(data, ensure_ascii=False))
        return int(row["calls"])


def calls_today(tenant_id: str, now: datetime | None = None) -> int:
    day = (now or datetime.now(UTC)).date().isoformat()
    return int(((_load().get(day) or {}).get(tenant_id) or {}).get("calls") or 0)


def usage(tenant_id: str | None = None, month: str | None = None) -> dict[str, Any]:
    """Ay (YYYY-MM) için kiracı başına toplamlar; ``tenant_id`` verilirse yalnız o kiracı."""
    month = month or datetime.now(UTC).strftime("%Y-%m")
    out: dict[str, dict[str, Any]] = {}
    for day, tenants in sorted(_load().items()):
        if not day.startswith(month):
            continue
        for tid, row in tenants.items():
            if tenant_id and tid != tenant_id:
                continue
            agg = out.setdefault(tid, {"calls": 0, "signals": 0, "days": 0, "by_endpoint": {}})
            agg["calls"] += int(row.get("calls") or 0)
            agg["signals"] += int(row.get("signals") or 0)
            agg["days"] += 1
            for ep, n in (row.get("by_endpoint") or {}).items():
                agg["by_endpoint"][ep] = agg["by_endpoint"].get(ep, 0) + int(n)
    return {"month": month, "tenants": out}


__all__ = ["calls_today", "record", "usage"]

"""Kiracı kaydı (sv_gateway): anahtar özeti, plan, kapsam; oran sınırı ve kota."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from packages.data.registry.loader import CONFIG_DIR
from packages.ops.store import write_text_atomic

PLANS_FILE = CONFIG_DIR / "plans_v1.0.yaml"
KEY_PREFIX = "ey_"
_LOCK = threading.Lock()
_HITS: dict[str, deque] = {}


def path() -> Path:
    return Path(os.environ.get("GATEWAY_TENANTS_PATH", "data/runtime/gateway_tenants.json"))


def plans() -> dict[str, dict[str, Any]]:
    try:
        return (yaml.safe_load(PLANS_FILE.read_text(encoding="utf-8")) or {}).get("plans") or {}
    except (OSError, yaml.YAMLError):
        return {}


def _load() -> dict[str, dict[str, Any]]:
    try:
        return json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(data: dict[str, dict[str, Any]]) -> None:
    path().parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path(), json.dumps(data, ensure_ascii=False))


def _digest(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def create(name: str, plan: str) -> tuple[dict[str, Any], str]:
    """Kiracı oluştur (yalnız owner). Düz anahtar YALNIZ burada döner; saklanmaz."""
    if plan not in plans():
        raise ValueError(f"bilinmeyen plan: {plan}")
    name = str(name or "").strip()[:80]
    if not name:
        raise ValueError("ad gerekli")
    key = KEY_PREFIX + secrets.token_urlsafe(24)
    tid = "t_" + secrets.token_hex(6)
    row = {"id": tid, "name": name, "plan": plan, "key_sha256": _digest(key), "key_hint": key[:7],
           "created_at": datetime.now(UTC).isoformat(), "active": True}
    with _LOCK:
        data = _load()
        data[tid] = row
        _save(data)
    return public(row), key


def revoke(tenant_id: str) -> dict[str, Any] | None:
    with _LOCK:
        data = _load()
        row = data.get(tenant_id)
        if row is None:
            return None
        row["active"] = False
        row["revoked_at"] = datetime.now(UTC).isoformat()
        _save(data)
    return public(row)


def public(row: dict[str, Any]) -> dict[str, Any]:
    return {k: row.get(k) for k in ("id", "name", "plan", "key_hint", "created_at", "active", "revoked_at")}


def list_public() -> list[dict[str, Any]]:
    return [public(r) for r in sorted(_load().values(), key=lambda r: str(r.get("created_at")))]


def authenticate(key: str | None) -> dict[str, Any] | None:
    """Etkin kiracı ya da None (sabit zamanlı karşılaştırma)."""
    if not key or not key.startswith(KEY_PREFIX):
        return None
    d = _digest(key)
    for row in _load().values():
        if row.get("active") and hmac.compare_digest(str(row.get("key_sha256")), d):
            return row
    return None


def scopes(tenant: dict[str, Any]) -> set[str]:
    return set((plans().get(str(tenant.get("plan"))) or {}).get("scopes") or [])


def allow_rate(tenant: dict[str, Any], now: float | None = None) -> bool:
    """Dakika başına kayan pencere (süreç içi)."""
    limit = int((plans().get(str(tenant.get("plan"))) or {}).get("rate_per_min") or 0)
    now = time.monotonic() if now is None else now
    with _LOCK:
        q = _HITS.setdefault(str(tenant.get("id")), deque())
        while q and now - q[0] >= 60.0:
            q.popleft()
        if limit and len(q) >= limit:
            return False
        q.append(now)
    return True


def daily_quota(tenant: dict[str, Any]) -> int:
    return int((plans().get(str(tenant.get("plan"))) or {}).get("daily_calls") or 0)


def reset_rate() -> None:
    with _LOCK:
        _HITS.clear()


__all__ = [
    "allow_rate",
    "authenticate",
    "create",
    "daily_quota",
    "list_public",
    "plans",
    "public",
    "reset_rate",
    "revoke",
    "scopes",
]

"""Anahtar envanteri ve döndürme kaydı (hedef mimari op_secrets).

Env defterinde ``secret`` türündeki her anahtar için: tanımlı mı, geri çevrilemez kısa
parmak izi (SHA-256'nın ilk 8 hanesi) ve parmak izi değiştikçe tutulan döndürme kaydı.
Değerin kendisi hiçbir yere yazılmaz, döndürülmez, loglanmaz. Kayıt
``SECRET_ROTATIONS_PATH`` (varsayılan data/runtime/secret_rotations.json).

Şifreli kasa: bu bilgisayarda anahtarlar Windows DPAPI kasasında (packages/ops/vault.py).
Süreç başına kapsam yok: API, tick ve öğrenme tek süreç ağacında aynı ortamı görür.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from packages.ops.env_registry import REGISTRY
from packages.ops.store import write_text_atomic

_LOCK = threading.Lock()


def names() -> list[str]:
    return sorted(k for k, kind in REGISTRY.items() if kind == "secret")


def _path() -> Path:
    return Path(os.environ.get("SECRET_ROTATIONS_PATH", "data/runtime/secret_rotations.json"))


def fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]


def _load() -> dict[str, Any]:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def record_rotations(now: datetime | None = None) -> dict[str, Any]:
    """Parmak izi değişen anahtarı döndürme olarak kaydet; ilk görüleni başlat."""
    at = (now or datetime.now(UTC)).isoformat()
    with _LOCK:
        ledger = _load()
        changed = False
        for name in names():
            value = os.environ.get(name, "").strip()
            fp = fingerprint(value) if value else None
            row = ledger.get(name)
            if row is None:
                if fp:
                    ledger[name] = {"fingerprint": fp, "first_seen": at, "rotations": []}
                    changed = True
                continue
            if fp != row.get("fingerprint"):
                row.setdefault("rotations", []).append({"at": at, "from": row.get("fingerprint"), "to": fp})
                row["rotations"] = row["rotations"][-20:]
                row["fingerprint"] = fp
                changed = True
        if changed:
            write_text_atomic(_path(), json.dumps(ledger, ensure_ascii=False, indent=2))
        return ledger


def status(now: datetime | None = None) -> dict[str, Any]:
    """Ekran/defter görünümü: anahtar başına tanımlı mı, parmak izi, son döndürme (değer yok)."""
    ledger = record_rotations(now)
    rows = {}
    for name in names():
        row = ledger.get(name) or {}
        rot = row.get("rotations") or []
        rows[name] = {
            "set": bool(os.environ.get(name, "").strip()),
            "fingerprint": row.get("fingerprint"),
            "first_seen": row.get("first_seen"),
            "last_rotated": rot[-1]["at"] if rot else None,
            "rotations": len(rot),
        }
    return {"count": len(rows), "set": sum(1 for r in rows.values() if r["set"]), "secrets": rows}


__all__ = ["fingerprint", "names", "record_rotations", "status"]

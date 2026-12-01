"""Kullanıcı risk tercihleri (hedef mimari st_profile) — yalnız sıkılaştırır.

Owner'ın kendi limitleri, izleme listesi ve yasak varlıkları
(`data/runtime/user_profile.json`, USER_PROFILE_PATH). RiskGate günlük zarar,
en büyük düşüş ve açık pozisyon sınırında genel eşik ile profilin KÜÇÜĞÜNÜ
kullanır; yasak varlıkta hiçbir yol (karar motoru, manuel emir, ekleme, ters
çevirme, bekleyen emir) pozisyon açmaz. Profil bir sınırı gevşetemez: genel
eşikten gevşek değer yazılamaz (Iron Law 2). Kişiye özel al/sat önerisi değildir;
çıktı risk görünümüdür. Dosya yoksa profil boştur ve davranış genel eşiklerle aynıdır.
"""
from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from packages.ops.store import write_text_atomic

LIMIT_KEYS = ("max_daily_loss_pct", "max_drawdown_pct", "max_open_positions")
LIST_KEYS = ("banned_symbols", "watchlist")


class ProfileError(ValueError):
    pass


def _path() -> Path:
    return Path(os.environ.get("USER_PROFILE_PATH", "data/runtime/user_profile.json"))


def _empty() -> dict[str, Any]:
    return {**{k: None for k in LIMIT_KEYS}, **{k: [] for k in LIST_KEYS}, "updated_at": None}


def load() -> dict[str, Any]:
    """Profil; dosya yoksa boş. Okunamayan dosyada yasak listesi korunamayacağı
    için tüm yeni açılışlar durur (fail-closed) — `unreadable` True döner."""
    path = _path()
    if not path.exists():
        return _empty()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("profil sözlük değil")
    except (OSError, ValueError):
        return {**_empty(), "unreadable": True}
    out = _empty()
    for k in LIMIT_KEYS:
        if raw.get(k) is not None:
            out[k] = raw[k]
    for k in LIST_KEYS:
        out[k] = sorted({str(s).strip().upper() for s in raw.get(k) or [] if str(s).strip()})
    out["updated_at"] = raw.get("updated_at")
    return out


def effective_limits(risk_gates: dict[str, Any], prof: dict[str, Any] | None = None) -> dict[str, Any]:
    """Genel risk_gates + profil: her limitte daha sıkı olan."""
    prof = load() if prof is None else prof
    th = dict(risk_gates)
    for k in LIMIT_KEYS:
        v = prof.get(k)
        if v is not None and k in th:
            th[k] = min(th[k], type(th[k])(v))
        elif v is not None:
            th[k] = v
    return th


def ban_reason(symbol: str | None, prof: dict[str, Any] | None = None) -> str | None:
    prof = load() if prof is None else prof
    if prof.get("unreadable"):
        return "Kullanıcı profili okunamıyor — yeni pozisyon yok"
    if symbol and str(symbol).upper() in prof.get("banned_symbols", []):
        return f"Kullanıcı profili: {str(symbol).upper()} yasak varlık listesinde"
    return None


def save(update: dict[str, Any], risk_gates: dict[str, Any]) -> dict[str, Any]:
    """Profili günceller; genel eşikten gevşek ya da geçersiz değer ProfileError."""
    cur = load()
    cur.pop("unreadable", None)
    for k in LIMIT_KEYS:
        if k not in update:
            continue
        v = update[k]
        if v is None:
            cur[k] = None
            continue
        try:
            num = int(v) if k == "max_open_positions" else float(v)
        except (TypeError, ValueError) as exc:
            raise ProfileError(f"{k} sayı olmalı") from exc
        if not num > 0:
            raise ProfileError(f"{k} sıfırdan büyük olmalı")
        if k in risk_gates and num > risk_gates[k]:
            raise ProfileError(f"{k} genel sınırdan ({risk_gates[k]}) gevşek olamaz")
        cur[k] = num
    for k in LIST_KEYS:
        if k in update:
            if not isinstance(update[k], list):
                raise ProfileError(f"{k} liste olmalı")
            cur[k] = sorted({str(s).strip().upper() for s in update[k] if str(s).strip()})
    cur["updated_at"] = datetime.now(UTC).isoformat()
    write_text_atomic(_path(), json.dumps(cur, ensure_ascii=False, indent=2))
    return cur


__all__ = ["LIMIT_KEYS", "LIST_KEYS", "ProfileError", "ban_reason", "effective_limits", "load", "save"]

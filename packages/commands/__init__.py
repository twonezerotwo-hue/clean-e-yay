"""Komut servisi (sv_command; owner kararı 1 Aralık 2026: unify).

Ekrandan, sohbetten ya da sesten gelen her kâğıt işlem komutu aynı iki adımdan geçer:
``prepare`` (özet + tek kullanımlık 4 haneli kod, 2 dakika geçerli) → ``confirm`` (kod).
Kod yalnız önerildiği kanaldan (sohbet ya da ekran) kabul edilir ve yürütmeden önce
düşer; ikinci onay işlem açmaz. Yürütme yine mevcut yollardan geçer (RiskGate,
kullanıcı profili, denetim kaydı); servis yalnız öneri deposunu ve onay kuralını tek
yerde tutar. Yürütücüler komut türüne göre kayıtlıdır (``register``).
"""
from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Callable
from typing import Any

TTL_SEC = 120
_LOCK = threading.Lock()
_PROPOSALS: dict[str, dict[str, Any]] = {}
_EXECUTORS: dict[str, Callable[[dict], Any]] = {}


def register(kind: str, executor: Callable[[dict], Any]) -> None:
    _EXECUTORS[kind] = executor


def _expire(now: float) -> None:
    for code in [c for c, p in _PROPOSALS.items() if now - p["ts"] >= TTL_SEC]:
        del _PROPOSALS[code]


def prepare(kind: str, payload: dict, *, source: str, message: str = "") -> str:
    """Öneriyi kaydet, onay kodunu döndür."""
    if kind not in _EXECUTORS:
        raise KeyError(kind)
    now = time.time()
    with _LOCK:
        _expire(now)
        code = f"{secrets.randbelow(10_000):04d}"
        while code in _PROPOSALS:
            code = f"{secrets.randbelow(10_000):04d}"
        _PROPOSALS[code] = {"kind": kind, "payload": payload, "source": source, "ts": now, "message": message[:120]}
    return code


def peek(code: str, *, source: str) -> dict | None:
    """Geçerli ve bu kanaldan önerilmiş öneri (yürütmez)."""
    with _LOCK:
        _expire(time.time())
        prop = _PROPOSALS.get(code)
        return dict(prop) if prop and prop["source"] == source else None


def confirm(code: str, *, source: str) -> tuple[dict, Any] | None:
    """Kodu tüket ve yürüt: (öneri, yürütücü sonucu); geçersizse None."""
    with _LOCK:
        _expire(time.time())
        prop = _PROPOSALS.get(code)
        if prop is None or prop["source"] != source:
            return None
        del _PROPOSALS[code]  # tek kullanımlık: yürütmeden ÖNCE düşer
    return prop, _EXECUTORS[prop["kind"]](prop["payload"])


def clear() -> None:
    with _LOCK:
        _PROPOSALS.clear()


__all__ = ["TTL_SEC", "clear", "confirm", "peek", "prepare", "register"]

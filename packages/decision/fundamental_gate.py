"""Temel analiz kapısı (kh_fund) — owner onayı 1 Aralık 2026 ("geri kalan her işi bitir").

Temel sinyal (packages/data/providers/fundamentals: bilanço sürprizi 14 gün, rehberlik /
FDA / durdurulan çalışma 30 gün) bir hisseye yön ve güç verir. Bu kapı YALNIZ ENGELLER:
taze temel sinyal adayın TERSİNİ gösteriyorsa (güç ≥ MIN_STRENGTH) o yönde açılış yok.
Sektör ETF'ine yansıyan güç (dörtte bir) de aynı eşikle sayılır. Aynı yönlü sinyal hiçbir
şeyi büyütmez. Not: 1 Aralık'ta yalnız 3 olay var; önceden yazılmış kural "8 olaydan önce
öneri yok" yön kanıtı içindi — bu kapı yön vermez, yalnız çelişen açılışı durdurur.
"""
from __future__ import annotations

from typing import Any

MIN_STRENGTH = 0.3
_CACHE: dict[str, Any] = {"mtime": None, "by_symbol": {}}


def _by_symbol() -> dict[str, dict]:
    from packages.data.providers import fundamentals

    p = fundamentals.path()
    try:
        mtime = p.stat().st_mtime
    except OSError:
        return {}
    if _CACHE["mtime"] != mtime:
        try:
            _CACHE["by_symbol"] = (fundamentals.report() or {}).get("by_symbol") or {}
        except Exception:
            _CACHE["by_symbol"] = {}
        _CACHE["mtime"] = mtime
    return _CACHE["by_symbol"]


def conflict(symbol: str, side: str) -> dict[str, Any] | None:
    """Adayın tersini gösteren taze temel sinyal; yoksa None."""
    want = "bullish" if side == "long" else "bearish"
    for sym, row in _by_symbol().items():
        sig = (row or {}).get("signal") or {}
        direction = sig.get("direction")
        if direction not in {"bullish", "bearish"} or direction == want:
            continue
        if sym == symbol and float(sig.get("strength") or 0) >= MIN_STRENGTH:
            return {"source_symbol": sym, "direction": direction, "strength": sig.get("strength"),
                    "parts": [p.get("source") for p in sig.get("parts") or []], "via": "stock"}
        if sig.get("sector_etf") == symbol and float(sig.get("sector_strength") or 0) >= MIN_STRENGTH:
            return {"source_symbol": sym, "direction": direction, "strength": sig.get("sector_strength"),
                    "parts": [p.get("source") for p in sig.get("parts") or []], "via": "sector"}
    return None


__all__ = ["MIN_STRENGTH", "conflict"]

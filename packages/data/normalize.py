"""Tek normalleştirme adımı (hedef mimari dp_norm).

Bütün fiyat kaynaklarından gelen anlık fiyatlar, anlık görüntüye girmeden önce burada tek
kez normalleşir:
- kanonik sembol (boşluksuz, büyük harf);
- UTC zaman damgası (saat dilimi olmayan değer UTC sayılır, diğerleri UTC'ye çevrilir);
- sonlu fiyat: NaN/sonsuz/sıfır altı fiyat "veri yok" olur (uydurma değer üretilmez);
- açık birim: USD, USD/ozt (troy ons), USD/bbl (varil), USD/lb (libre), USD/MMBtu,
  USc/lb (sent/libre), index (endeks puanı) ya da % (getiri).
Karar kurallarını değiştirmez; yalnız biçimi tek yerde sabitler.
"""
from __future__ import annotations

import math
from datetime import UTC
from typing import Any

UNITS: dict[str, str] = {
    "XAUUSD": "USD/ozt", "XAGUSD": "USD/ozt",
    "BRENT": "USD/bbl", "WTI": "USD/bbl",
    "COPPER": "USD/lb", "NATGAS": "USD/MMBtu", "SUGAR": "USc/lb",
    "DXY": "index", "VIX": "index", "SP500": "index", "CPI": "index", "MOVE": "index",
    "US10Y": "%", "US02Y": "%", "US05Y": "%", "US30Y": "%",
}


def unit_for(symbol: str) -> str:
    """Sembolün birimi; listede yoksa USD (kripto, hisse, ETF)."""
    return UNITS.get(str(symbol).strip().upper(), "USD")


def quote(q: Any) -> Any:
    """Tek fiyatı normalleştir (aynı nesneyi döndürür, alanları yerinde düzeltir)."""
    q.symbol = str(q.symbol).strip().upper()
    ts = getattr(q, "ts", None)
    if ts is not None:
        q.ts = ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts.astimezone(UTC)
    price = getattr(q, "price", None)
    if price is not None and (not isinstance(price, int | float) or not math.isfinite(price) or price < 0):
        q.price = None
        q.verified = False
        q.status = "DATA_UNAVAILABLE"
        q.error = (q.error + "; " if q.error else "") + "non_finite_price"
    q.unit = unit_for(q.symbol)
    return q


def quotes(items: list[Any]) -> list[Any]:
    return [quote(q) for q in items]


__all__ = ["UNITS", "quote", "quotes", "unit_for"]

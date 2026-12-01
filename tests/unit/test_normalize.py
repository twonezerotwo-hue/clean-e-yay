"""dp_norm: tek normalleştirme adımı — sembol, UTC, sonlu fiyat, açık birim."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from packages.data import normalize
from packages.data.types import PriceQuote


def test_quote_normalization_and_units():
    q = PriceQuote(symbol=" xauusd ", price=2650.5, ts=datetime(2026, 12, 1, 15, 0, tzinfo=timezone(timedelta(hours=3))),
                   source="yfinance", verified=True, status="OK")
    normalize.quote(q)
    assert q.symbol == "XAUUSD" and q.unit == "USD/ozt" and q.ts.utcoffset() == timedelta(0) and q.ts.hour == 12
    naive = normalize.quote(PriceQuote(symbol="US10Y", price=4.2, ts=datetime(2026, 12, 1, 9, 0)))
    assert naive.ts.tzinfo is not None and naive.unit == "%"
    assert normalize.unit_for("BRENT") == "USD/bbl" and normalize.unit_for("NVDA") == "USD"


def test_non_finite_price_becomes_unavailable_never_invented():
    bad = normalize.quote(PriceQuote(symbol="BTCUSD", price=float("nan"), source="x", verified=True, status="OK"))
    assert bad.price is None and bad.verified is False and bad.status == "DATA_UNAVAILABLE"
    assert "non_finite_price" in bad.error
    ok = normalize.quote(PriceQuote(symbol="BTCUSD", price=60000.0, status="OK", verified=True))
    assert ok.price == 60000.0 and ok.status == "OK" and ok.unit == "USD"

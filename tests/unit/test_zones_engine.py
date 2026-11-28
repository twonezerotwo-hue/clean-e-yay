"""T5 (grup 8): bölge (zones) motoru — deterministik destek/direnç kümeleri, konum etiketi."""
from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

from packages.data.types import OHLCVBar
from packages.zones import engine


def _bar(i: int, c: float) -> OHLCVBar:
    return OHLCVBar(symbol="TEST", timeframe="1d", ts=datetime(2024, 1, 1, tzinfo=UTC) + timedelta(days=i),
                    open=c, high=c + 0.5, low=c - 0.5, close=c, volume=1000)


def _wave(n: int = 80) -> list[OHLCVBar]:
    # 100 ± 5 sinüs: tepeler ~105 (direnç), dipler ~95 (destek).
    return [_bar(i, 100.0 + 5.0 * math.sin(i / 3.0)) for i in range(n)]


def test_insufficient_bars_is_unavailable():
    out = engine.analyze([_bar(i, 100.0) for i in range(5)], timeframe="1d")
    assert out.validity == "unavailable"
    assert out.diagnostics and out.diagnostics[0].startswith("insufficient_bars")


def test_wave_produces_support_and_resistance_clusters():
    out = engine.analyze(_wave(), timeframe="1d")
    assert out.validity == "sane"
    kinds = {z.kind for z in out.zones}
    assert kinds == {"support", "resistance"}
    res = [z for z in out.zones if z.kind == "resistance"]
    sup = [z for z in out.zones if z.kind == "support"]
    assert min(z.price_low for z in res) > max(z.price_high for z in sup)
    assert out.nearest_zone is not None and out.nearest_zone.distance_pct is not None


def test_location_breakout_and_breakdown():
    bars = _wave()
    assert engine.analyze(bars, timeframe="1d", current_price=200.0).location == "breakout"
    assert engine.analyze(bars, timeframe="1d", current_price=50.0).location == "breakdown"


def test_invalid_current_price_is_unavailable():
    out = engine.analyze(_wave(), timeframe="1d", current_price=0.0)
    assert out.validity == "unavailable"
    assert "invalid_current_price" in out.diagnostics


def test_deterministic():
    a = engine.analyze(_wave(), timeframe="1d").model_dump()
    b = engine.analyze(_wave(), timeframe="1d").model_dump()
    assert a == b

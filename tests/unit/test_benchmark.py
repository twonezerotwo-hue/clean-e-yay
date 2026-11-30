"""Performans kanıtı: en büyük düşüş (R), maliyet sonrası net getiri ve al-tut kıyası."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from packages.data.types import OHLCVBar
from packages.learning import benchmark

T0 = datetime(2026, 6, 1, tzinfo=UTC)


def _o(r, pnl, opened, closed, symbol="BTCUSD"):
    return SimpleNamespace(r_multiple=r, pnl=pnl, symbol=symbol,
                           opened_at=opened.isoformat(), closed_at=closed.isoformat())


def test_max_drawdown_follows_close_order():
    rows = [_o(1.0, 100, T0, T0 + timedelta(days=1)), _o(-2.0, -200, T0, T0 + timedelta(days=2)),
            _o(-1.0, -100, T0, T0 + timedelta(days=3)), _o(3.0, 300, T0, T0 + timedelta(days=4))]
    assert benchmark.max_drawdown_r(rows) == -3.0
    assert benchmark.max_drawdown_r([]) is None


def test_profit_factor_and_cvar():
    rows = [SimpleNamespace(r_multiple=r) for r in [2.0, -1.0, 1.0, -1.0, None]]
    assert benchmark.profit_factor(rows) == 1.5                # 3 / 2
    assert benchmark.profit_factor([SimpleNamespace(r_multiple=1.0)]) is None  # kayıp yok
    assert benchmark.cvar_r(rows) is None                      # 20 işlemden az → tahmin yok
    tail = [SimpleNamespace(r_multiple=float(r)) for r in [-3, -2] + [1] * 38]
    assert benchmark.cvar_r(tail) == -2.5                      # 40 × %5 = 2 en kötü işlem


def test_buy_and_hold_uses_disk_prices_and_costs(monkeypatch):
    from packages.data.providers.ohlcv import cache
    bars = [OHLCVBar(symbol="BTCUSD", timeframe="1d", ts=T0 + timedelta(days=i), open=100 + i,
                     high=100 + i, low=100 + i, close=100.0 + i, volume=1.0) for i in range(11)]
    monkeypatch.setattr(cache, "load", lambda s, tf: SimpleNamespace(bars=bars))
    monkeypatch.setattr(benchmark, "cost_r", lambda: 0.1)
    rows = [_o(1.0, 500.0, T0, T0 + timedelta(days=10))]       # risk 500$ → maliyet 50$
    out = benchmark.buy_and_hold(rows, 100_000.0)
    assert out["benchmark_return_pct"] == 10.0                 # 100 → 110
    assert out["system_net_return_pct"] == 0.45                # (500 − 50) / 100k
    monkeypatch.setattr(cache, "load", lambda s, tf: None)
    assert benchmark.buy_and_hold(rows, 100_000.0) is None     # fiyat yok → uydurma yok


def test_significance_and_regime_calibration():
    rows = [SimpleNamespace(r_multiple=r, pnl=r, regime="NEUTRAL", predicted_confidence=0.6)
            for r in (1.0, 0.5, -0.5, 1.5, 0.8, -0.2, 1.1, 0.9)]
    sig = benchmark.significance(rows)
    assert sig["n"] == 8 and sig["mean_r"] == 0.6375 and sig["t_stat"] > 2 and sig["p_value"] < 0.05
    assert benchmark.significance(rows[:1]) is None
    cal = benchmark.regime_calibration(rows)
    assert cal["NEUTRAL"] == {"n": 8, "predicted": 0.6, "actual": 0.75, "gap": 0.15}

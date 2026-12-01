"""src_crypto: Kraken WebSocket mumları REST ile aynı biçimde önbelleğe girer; eksiksiz
önbellek taze tutulur, boşluk REST'e bırakılır."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from packages.data.providers.ohlcv import cache, kraken_ws
from packages.data.types import OHLCVBar

T0 = datetime(2026, 12, 1, tzinfo=UTC)
STEP = timedelta(minutes=15)


@pytest.fixture(autouse=True)
def _iso(tmp_path, monkeypatch):
    monkeypatch.setenv("OHLCV_CACHE_DIR", str(tmp_path))
    kraken_ws._CURRENT.clear()
    kraken_ws._LAST_TOUCH.clear()


def _bar(i: int, close: float = 100.0, source: str = "kraken_spot") -> OHLCVBar:
    return OHLCVBar(symbol="BTCUSD", timeframe="15m", ts=T0 + i * STEP, open=close, high=close + 1,
                    low=close - 1, close=close, volume=2.0, source=source, verified=True)


def _row(i: int, close: float) -> dict:
    begin = (T0 + i * STEP).isoformat().replace("+00:00", "Z")
    return {"symbol": "BTC/USD", "interval": 15, "interval_begin": begin, "open": close, "high": close + 1,
            "low": close - 1, "close": close, "volume": 2.0}


def test_to_bar_matches_rest_shape_and_rejects_bad_candles():
    bar = kraken_ws.to_bar("BTCUSD", "15m", {**_row(3, 100.0), "begin": T0 + 3 * STEP})
    assert bar == _bar(3)
    assert kraken_ws.to_bar("BTCUSD", "15m", {**_row(3, 100.0), "low": 200.0}) is None


def test_closed_candle_is_appended_gap_and_foreign_cache_untouched():
    cache.save("BTCUSD", "15m", [_bar(0), _bar(1)])
    assert kraken_ws.apply_closed("BTCUSD", "15m", _bar(2, 105.0)) == "merged"
    assert [b.close for b in cache.load("BTCUSD", "15m").bars] == [100.0, 100.0, 105.0]
    assert kraken_ws.apply_closed("BTCUSD", "15m", _bar(5)) == "gap"            # 3, 4 eksik → REST
    assert kraken_ws.apply_closed("BTCUSD", "15m", _bar(1)) == "old"
    cache.save("ETHUSD", "15m", [_bar(0, source="coingecko")])
    assert kraken_ws.apply_closed("ETHUSD", "15m", _bar(1)) == "no_cache"


def test_stream_closes_previous_candle_and_touches_complete_cache(monkeypatch):
    cache.save("BTCUSD", "15m", [_bar(0), _bar(1)])
    snap = {"channel": "ohlc", "type": "snapshot", "data": [_row(2, 101.0), _row(3, 102.0)]}
    actions = kraken_ws.handle(snap, now=1000.0)
    kinds = [a[0] for a in actions]
    assert kinds == ["close", "touch"]                    # 2 kapandı (3 oluşuyor); sonra bir dokunma
    assert actions[1][3] == T0 + 3 * STEP                 # en yeni mumla
    kraken_ws.apply(actions)
    cached = cache.load("BTCUSD", "15m")
    assert [b.close for b in cached.bars] == [100.0, 100.0, 101.0]
    assert kraken_ws.status()["touched"] >= 1             # kapanıştan sonra önbellek eksiksiz
    upd = {"channel": "ohlc", "type": "update", "data": [_row(3, 103.0)]}
    assert kraken_ws.handle(upd, now=1010.0) == []         # aynı mum, dokunma aralığı dolmadı
    acts = kraken_ws.handle(upd, now=1100.0)
    assert acts == [("touch", "BTCUSD", "15m", T0 + 3 * STEP)]
    assert kraken_ws.touch("BTCUSD", "15m", T0 + 3 * STEP) == "touched"
    assert kraken_ws.touch("BTCUSD", "15m", T0 + 5 * STEP) == "incomplete"   # 3, 4 henüz yok
    assert kraken_ws.handle({"channel": "heartbeat"}, now=1200.0) == []

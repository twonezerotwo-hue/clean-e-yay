"""st_ts + dp_features: zaman serisi deposu — geçmiş yeniden yazılmaz, nokta-zaman sorgu,
eski JSONL arşivi içe alınır; özellikler bar başına bir kez, sürümlü."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from packages.data import features, timeseries
from packages.data.providers.ohlcv import history
from packages.data.types import OHLCVBar

T0 = datetime(2026, 11, 1, tzinfo=UTC)


def _bar(i: int, close: float = 100.0) -> OHLCVBar:
    return OHLCVBar(symbol="TESTUSD", timeframe="1h", ts=T0 + timedelta(hours=i), open=close, high=close,
                    low=close, close=close, volume=1.0, source="test", verified=True)


def test_history_never_rewritten_and_point_in_time():
    first = int((T0 + timedelta(hours=10)).timestamp())
    assert timeseries.put_bars("TESTUSD", "1h", [_bar(0), _bar(1)], first_seen=first) == 2
    assert timeseries.put_bars("TESTUSD", "1h", [_bar(1, close=999.0), _bar(2)], first_seen=first + 3600) == 1
    bars = timeseries.get_bars("TESTUSD", "1h")
    assert [b.close for b in bars] == [100.0, 100.0, 100.0]          # bar 1 yeniden yazılmadı
    early = timeseries.get_bars("TESTUSD", "1h", as_of=T0 + timedelta(hours=10, minutes=30))
    assert [b.ts for b in early] == [_bar(0).ts, _bar(1).ts]          # bar 2 o an bilinmiyordu


def test_legacy_jsonl_is_imported_and_identical(tmp_path, monkeypatch):
    monkeypatch.setenv("BAR_HISTORY_DIR", str(tmp_path))
    lines = [json.dumps(_bar(i).model_dump(mode="json")) for i in range(3)]
    lines.append(json.dumps(_bar(1, close=150.0).model_dump(mode="json")))  # aynı ts: son satır kazanır
    (tmp_path / "TESTUSD_1h.jsonl").write_text("\n".join(lines), encoding="utf-8")
    bars = history.load("TESTUSD", "1h")
    assert [b.close for b in bars] == [100.0, 150.0, 100.0]
    assert bars[0] == _bar(0)                                        # model birebir aynı
    # İçe alınan arşiv barı kapanışında bilinmiş sayılır.
    assert timeseries.get_bars("TESTUSD", "1h", as_of=T0 + timedelta(minutes=30)) == []
    assert len(timeseries.get_bars("TESTUSD", "1h", as_of=T0 + timedelta(hours=1))) == 1
    # Yeni kapanmış barlar yalnız depoya yazılır; JSONL değişmez.
    before = (tmp_path / "TESTUSD_1h.jsonl").read_text(encoding="utf-8")
    assert history.append_new("TESTUSD", "1h", [_bar(i) for i in range(6)]) == 2
    assert (tmp_path / "TESTUSD_1h.jsonl").read_text(encoding="utf-8") == before
    assert len(history.load("TESTUSD", "1h")) == 5


def test_read_does_not_create_store(tmp_path, monkeypatch):
    monkeypatch.setenv("BAR_HISTORY_DIR", str(tmp_path / "empty"))
    assert history.load("NOPE", "1d") == [] and history.last_ts("NOPE", "1d") is None
    assert not (tmp_path / "empty").exists()


def test_features_once_per_bar_and_versioned(monkeypatch):
    monkeypatch.delenv("TEST_USE_MOCK", raising=False)
    tech = SimpleNamespace(ts=T0, rsi=55.0, macd=0.1, atr=2.0, ema_stack="bullish", score=60.0,
                           bars_used=400, source="test", status="OK")
    vol = SimpleNamespace(realized_vol=0.5, rv_short=0.4, rv_medium=0.5, rv_long=0.6, vol_zscore=-1.0,
                          regime="LOW", vol_state="squeeze")
    snap = SimpleNamespace(technicals_by_tf={"BTCUSD": {"1h": tech}}, volatility={"BTCUSD": {"1h": vol}},
                           derivatives={})
    monkeypatch.setattr(features, "version", lambda: "fs1:aaa")
    assert features.record(snap) == 1
    tech.rsi = 70.0                                                  # aynı bar, sonraki tick
    assert features.record(snap) == 0                                # bar başına bir kez
    monkeypatch.setattr(features, "version", lambda: "fs1:bbb")      # kod değişti → yeni sürüm
    assert features.record(snap) == 1
    rows = timeseries.get_features("BTCUSD", "1h", version="fs1:aaa")
    assert rows[0]["technical"]["rsi"] == 55.0 and rows[0]["volatility"]["regime"] == "LOW"
    assert rows[0]["derivatives"] is None
    assert timeseries.get_features("BTCUSD", "1h", as_of=T0 - timedelta(days=1)) == []


def test_fixture_mode_writes_no_features(monkeypatch):
    monkeypatch.setenv("TEST_USE_MOCK", "true")
    snap = SimpleNamespace(technicals_by_tf={"BTCUSD": {"1h": {"ts": T0.isoformat(), "rsi": 50}}})
    assert features.record(snap) == 0

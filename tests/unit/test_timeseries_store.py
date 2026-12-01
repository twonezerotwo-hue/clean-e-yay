"""st_ts + dp_features: zaman serisi deposu — geçmiş yeniden yazılmaz, nokta-zaman sorgu,
eski JSONL arşivi içe alınır; özellikler revizyonlu ve sürümlü, karar depodan okur."""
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


def _snap(rsi: float = 55.0, funding: float = 0.0001, obs: datetime = T0):
    tech = SimpleNamespace(ts=T0, rsi=rsi, macd=0.1, atr=2.0, ema_stack="bullish", score=60.0,
                           bars_used=400, source="test", status="OK")
    vol = SimpleNamespace(realized_vol=0.5, rv_short=0.4, rv_medium=0.5, rv_long=0.6, vol_zscore=-1.0,
                          regime="LOW", vol_state="squeeze")
    deriv = SimpleNamespace(ts=obs, funding_rate=funding, funding_annualized=0.1, open_interest_usd=1e9,
                            oi_change_pct=1.0, squeeze_proxy=10.0, squeeze_level="NONE", funding_bias="neutral")
    return SimpleNamespace(technicals_by_tf={"BTCUSD": {"1h": tech}}, volatility={"BTCUSD": {"1h": vol}},
                           derivatives={"BTCUSD": deriv})


def test_features_revisions_and_versions(monkeypatch):
    monkeypatch.delenv("TEST_USE_MOCK", raising=False)
    monkeypatch.setattr(features, "version", lambda: "fs2:aaa")
    t1, t2 = T0 + timedelta(minutes=5), T0 + timedelta(minutes=40)
    snap = _snap()
    monkeypatch.setattr(timeseries, "_now", lambda: int(t1.timestamp()))
    assert features.record(snap) == 2                                # bar satırı + türev serisi
    assert features.record(snap) == 0                                # aynı değer tekrar yazılmaz
    snap.technicals_by_tf["BTCUSD"]["1h"].rsi = 70.0                 # bar sonrası veri düzeltmesi
    monkeypatch.setattr(timeseries, "_now", lambda: int(t2.timestamp()))
    assert features.record(snap) == 1                                # yeni revizyon
    rows = timeseries.get_features("BTCUSD", "1h", version="fs2:aaa")
    assert [r["technical"]["rsi"] for r in rows] == [70.0, 55.0]     # son revizyon önce
    assert rows[0]["volatility"]["regime"] == "LOW" and "derivatives" not in rows[0]
    early = timeseries.get_features("BTCUSD", "1h", as_of=t1 + timedelta(minutes=1))
    assert [r["technical"]["rsi"] for r in early] == [55.0]          # o an bilinen
    deriv = timeseries.get_features("BTCUSD", features.DERIV_TF)
    assert deriv[0]["derivatives"]["funding_rate"] == 0.0001
    monkeypatch.setattr(features, "version", lambda: "fs2:bbb")      # kod değişti → yeni sürüm
    assert features.record(snap) == 2
    assert timeseries.get_features("BTCUSD", "1h", as_of=T0 - timedelta(days=1)) == []


def test_decision_reads_latest_revision(monkeypatch):
    """Karar depodan okur: depodaki son revizyon görüntüye işlenir, eski `technicals`
    aynı nesneyi tutuyorsa o da güncellenir; değer zaten aynıysa `changed` 0."""
    from packages.data.ingestion.pipeline import MarketSnapshot
    from packages.data.types import DerivativesSnapshot, TechnicalSnapshot, VolatilitySnapshot

    monkeypatch.delenv("TEST_USE_MOCK", raising=False)
    monkeypatch.setattr(features, "version", lambda: "fs2:aaa")
    tech = TechnicalSnapshot(symbol="BTCUSD", timeframe="1d", rsi=55.0, macd=0.1, atr=2.0, ema_stack="bullish",
                             score=60.0, ts=T0, source="test", bars_used=400)
    vol = VolatilitySnapshot(symbol="BTCUSD", timeframe="1d", realized_vol=0.5, regime="LOW", ts=T0)
    der = DerivativesSnapshot(symbol="BTCUSD", funding_rate=0.0001, ts=T0)
    snap = MarketSnapshot(snapshot_id="s", generated_at=T0, prices=[], technicals={"BTCUSD": tech},
                          headlines=[], catalysts=[], rotation=None, quality=None,  # type: ignore[arg-type]
                          technicals_by_tf={"BTCUSD": {"1d": tech}}, volatility={"BTCUSD": {"1d": vol}},
                          derivatives={"BTCUSD": der})
    monkeypatch.setattr(timeseries, "_now", lambda: int(T0.timestamp()))
    out, st = features.decision_snapshot(snap)
    assert st["mode"] == "store" and st["cells"] == st["read"] == 2 and st["changed"] == 0
    assert out.technicals_by_tf["BTCUSD"]["1d"] == tech and out.derivatives["BTCUSD"] == der
    # Depoda daha yeni bir revizyon varsa (ör. aynı barın düzeltmesi) karar onu kullanır.
    key = ("BTCUSD", "1d", T0, "fs2:aaa")
    row = timeseries.latest_feature_rows([key])[key]
    row["technical"]["rsi"] = 61.0
    monkeypatch.setattr(timeseries, "_now", lambda: int((T0 + timedelta(hours=2)).timestamp()))
    timeseries.put_features("BTCUSD", "1d", T0, "fs2:aaa", row)
    monkeypatch.setattr(timeseries, "put_feature_rows", lambda rows, computed_at=None: 0)
    out, st = features.decision_snapshot(snap)
    assert st["changed"] == 1
    assert out.technicals_by_tf["BTCUSD"]["1d"].rsi == 61.0 and out.technicals["BTCUSD"].rsi == 61.0
    assert snap.technicals_by_tf["BTCUSD"]["1d"].rsi == 55.0          # girdi görüntü değişmez


def test_decision_snapshot_fixture_mode_untouched(monkeypatch):
    monkeypatch.setenv("TEST_USE_MOCK", "true")
    snap = _snap()
    out, st = features.decision_snapshot(snap)
    assert out is snap and st == {"mode": "fixture"}
    assert timeseries.get_features("BTCUSD", "1h") == []


def test_old_feature_table_migrates(tmp_path, monkeypatch):
    """Eski şema (bar başına tek satır) açılışta revizyonlu tabloya taşınır, satırlar korunur."""
    import sqlite3

    monkeypatch.setenv("BAR_HISTORY_DIR", str(tmp_path / "old"))
    (tmp_path / "old").mkdir()
    con = sqlite3.connect(tmp_path / "old" / timeseries.DB_NAME)
    con.execute("CREATE TABLE features (symbol TEXT NOT NULL, tf TEXT NOT NULL, bar_ts INTEGER NOT NULL, "
                "version TEXT NOT NULL, computed_at INTEGER NOT NULL, data TEXT NOT NULL, "
                "PRIMARY KEY (symbol, tf, bar_ts, version)) WITHOUT ROWID")
    con.execute("INSERT INTO features VALUES (?, ?, ?, ?, ?, ?)",
                ("BTCUSD", "1h", int(T0.timestamp()), "fs1:x", int(T0.timestamp()),
                 json.dumps({"technical": {"rsi": 50.0}})))
    con.commit()
    con.close()
    rows = timeseries.get_features("BTCUSD", "1h")
    assert rows and rows[0]["technical"]["rsi"] == 50.0
    assert timeseries.put_features("BTCUSD", "1h", T0, "fs1:x", {"technical": {"rsi": 51.0}})
    assert len(timeseries.get_features("BTCUSD", "1h")) == 2
    timeseries.close_all()


def test_derivative_revisions_pruned(monkeypatch):
    monkeypatch.delenv("TEST_USE_MOCK", raising=False)
    monkeypatch.setattr(features, "version", lambda: "fs2:aaa")
    monkeypatch.setattr(timeseries, "_now", lambda: int(T0.timestamp()))
    features.record(_snap())
    assert timeseries.prune_features(features.DERIV_TF, T0 + timedelta(days=31)) == 1
    assert timeseries.get_features("BTCUSD", features.DERIV_TF) == []
    assert len(timeseries.get_features("BTCUSD", "1h")) == 1          # bar özellikleri silinmez


def test_tick_falls_back_to_snapshot(monkeypatch):
    from apps.tick_worker import main as tick

    def boom(snap, **_):
        raise OSError("disk")

    monkeypatch.setattr(features, "decision_snapshot", boom)
    snap = object()
    out, st = tick._features_from_store(snap)
    assert out is snap and st == {"mode": "fallback", "error": "OSError"}


def test_fixture_mode_writes_no_features(monkeypatch):
    monkeypatch.setenv("TEST_USE_MOCK", "true")
    snap = SimpleNamespace(technicals_by_tf={"BTCUSD": {"1h": {"ts": T0.isoformat(), "rsi": 50}}})
    assert features.record(snap) == 0

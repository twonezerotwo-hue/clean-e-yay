"""kh_trigger + dp_snapshot: tur bar kapanışında / makro açıklamada / olayda erken koşar;
toplu tarama güvenlik ağı; iki tur arası en az MIN_GAP_SEC; güçlü haber etiketi olay olur."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from packages.ops import tick_trigger as tt


def test_next_bar_close_picks_largest_tf_on_shared_boundary():
    at, tf = tt.next_bar_close(datetime(2026, 12, 2, 3, 59, 50, tzinfo=UTC))
    assert at == datetime(2026, 12, 2, 4, 0, tzinfo=UTC) and tf == "4h"
    at, tf = tt.next_bar_close(datetime(2026, 12, 2, 23, 50, tzinfo=UTC))
    assert at == datetime(2026, 12, 3, 0, 0, tzinfo=UTC) and tf == "1d"
    at, tf = tt.next_bar_close(datetime(2026, 12, 2, 10, 3, tzinfo=UTC))
    assert at == datetime(2026, 12, 2, 10, 15, tzinfo=UTC) and tf == "15m"


def test_plan_prefers_bar_close_over_sweep(monkeypatch):
    monkeypatch.setattr(tt, "next_release", lambda now, horizon_h=2.0: None)
    end = datetime(2026, 12, 2, 10, 14, 50, tzinfo=UTC)
    at, reason = tt.plan(end, 60, now=end)
    assert reason == "bar_close:15m" and at == datetime(2026, 12, 2, 10, 15, 20, tzinfo=UTC)
    end = datetime(2026, 12, 2, 10, 3, tzinfo=UTC)
    at, reason = tt.plan(end, 30, now=end)
    assert reason == "sweep" and at == end + timedelta(seconds=30)


def test_plan_release_and_min_gap(monkeypatch):
    end = datetime(2026, 12, 2, 13, 29, 50, tzinfo=UTC)
    monkeypatch.setattr(tt, "next_release",
                        lambda now, horizon_h=2.0: (datetime(2026, 12, 2, 13, 30, tzinfo=UTC), "CPI"))
    monkeypatch.setattr(tt, "SETTLE_SEC", 600)
    at, reason = tt.plan(end, 300, now=end)
    assert reason == "release:CPI" and at == datetime(2026, 12, 2, 13, 30, 45, tzinfo=UTC)
    monkeypatch.setattr(tt, "next_release", lambda now, horizon_h=2.0: (end - timedelta(seconds=10), "geç"))
    at, _ = tt.plan(end, 300, now=end)
    assert at >= end + timedelta(seconds=tt.MIN_GAP_SEC)


def test_event_watch_sees_only_trigger_types():
    from packages.events import log as event_log

    w = tt.EventWatch()
    assert w.poll() == []
    event_log.append("tick.complete", {"status": "ok"})
    assert w.poll() == []
    tt.request("test", ["BTCUSD"])
    rows = w.poll()
    assert [r["type"] for r in rows] == ["tick.trigger"] and rows[0]["payload"]["symbols"] == ["BTCUSD"]
    assert w.poll() == []


def test_record_counts_reasons_per_day():
    now = datetime(2026, 12, 2, 10, tzinfo=UTC)
    tt.record("bar_close:15m", now)
    tt.record("bar_close:1h", now)
    tt.record("sweep", now)
    st = tt.status()
    assert st["counts"] == {"bar_close": 2, "sweep": 1} and st["last_reason"] == "sweep"
    tt.record("event:news.labeled", now + timedelta(days=1))
    assert tt.status()["counts"] == {"event": 1}


def test_strong_news_label_becomes_event():
    from packages.agent import news_analyst
    from packages.events import log as event_log

    w = tt.EventWatch()
    news_analyst._announce([
        {"key": "a1", "title": "Tankers", "labels": [{"symbol": "BRENT", "direction": "bullish", "strength": 0.8}]},
        {"key": "a2", "title": "Weak", "labels": [{"symbol": "WTI", "direction": "bullish", "strength": 0.3}]},
        {"key": "a3", "title": "Neutral", "labels": [{"symbol": "XLE", "direction": "neutral", "strength": 0.9}]},
    ])
    news_analyst._announce([{"key": "a1", "title": "Tankers",
                             "labels": [{"symbol": "BRENT", "direction": "bullish", "strength": 0.8}]}])
    rows = w.poll()
    assert [(r["type"], r["payload"]["symbols"]) for r in rows] == [("news.labeled", ["BRENT"])]
    assert event_log.last_id() == rows[0]["id"]


def test_wait_next_returns_on_event_or_sweep(monkeypatch):
    import asyncio

    monkeypatch.setattr(tt, "next_release", lambda now, horizon_h=2.0: None)
    monkeypatch.setattr(tt, "next_bar_close", lambda now: (now + timedelta(hours=1), "1h"))
    monkeypatch.setattr(tt, "POLL_SEC", 0.05)

    async def scenario():
        stop = asyncio.Event()
        w = tt.EventWatch()
        now = datetime.now(UTC)
        r1 = await tt.wait_next(stop, w, last_end=now, interval_sec=30,
                                sweep_at=now + timedelta(seconds=0.2), min_gap=0.0)
        tt.request("haber", ["BRENT"])
        now = datetime.now(UTC)
        r2 = await tt.wait_next(stop, w, last_end=now, interval_sec=30,
                                sweep_at=now + timedelta(seconds=30), min_gap=0.0)
        stop.set()
        r3 = await tt.wait_next(stop, w, last_end=now, interval_sec=30, min_gap=0.0)
        return r1, r2, r3

    assert asyncio.run(scenario()) == ("sweep", "event:tick.trigger", "stop")

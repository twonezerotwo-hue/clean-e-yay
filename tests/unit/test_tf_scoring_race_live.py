"""T1 (grup 8): teknik oy yarışı canlı oyu ölçer; tabanlar hep yukarı / hep aşağı / plasebo;
hüküm gün kümeli aralıkla."""
from __future__ import annotations

import json

import pytest

from packages.learning import tf_scoring_race as race


def _row(i: int, sym: str, live: float | None, v4: float | None, day: int = 1) -> dict:
    return {"ts": f"2026-11-{day:02d}T12:00:00+00:00", "symbol": sym, "speaker_tf": "4h",
            "regime": "DOWN", "bar_ts": f"2026-11-{day:02d}T{(i % 6) * 4:02d}:00:00+00:00",
            "price_at": 100.0, "v4_dir": v4, "backup_dir": None, "live_dir": live, "_fwd": None}


@pytest.fixture
def fwd(monkeypatch):
    store: dict[tuple, float] = {}
    monkeypatch.setattr(race, "_forward_pct", lambda r: store.get((r["symbol"], r["bar_ts"])))
    return store


def test_live_call_band():
    assert race._live_call({"live_dir": 0.05}) == 0      # 50±5 kararsız
    assert race._live_call({"live_dir": 0.2}) == 1
    assert race._live_call({"live_dir": -0.3}) == -1
    assert race._live_call({"live_dir": None}) == 0


def test_placebo_is_deterministic_and_follows_long_share():
    rows = [{"symbol": f"S{i}", "bar_ts": str(i)} for i in range(400)]
    a = [race._placebo_call(r, 0.25) for r in rows]
    assert a == [race._placebo_call(r, 0.25) for r in rows]
    share = sum(1 for c in a if c > 0) / len(a)
    assert 0.15 < share < 0.35


def test_score_designs_and_baselines(fwd):
    rows = []
    for d in range(1, 11):
        for i in range(6):
            r = _row(i, f"S{i}", live=-0.4, v4=0.3, day=d)
            fwd[(r["symbol"], r["bar_ts"])] = -2.0  # piyasa düşüyor
            rows.append(r)
    out = race._score(rows, band=0.5)
    des = out["designs"]
    assert des["live"]["hit_rate"] == 1.0 and des["v4"]["hit_rate"] == 0.0
    assert des["baseline"]["hit_rate"] == 0.0 and des["always_down"]["hit_rate"] == 1.0
    assert des["placebo"]["decisive"] == len(rows)
    assert set(out["by_day"]) and all(v["live"][1] == 6 for v in out["by_day"].values())


def test_evaluate_status_behind_when_v4_clearly_worse(fwd, monkeypatch, tmp_path):
    rows = []
    for d in range(1, 21):
        for i in range(6):
            r = _row(i, f"S{i}", live=-0.4, v4=0.3, day=d)
            fwd[(r["symbol"], r["bar_ts"])] = -2.0
            rows.append(r)
    monkeypatch.setattr(race, "read_ledger", lambda limit=race._MAX_READ: rows)
    rep = race.evaluate()
    assert rep["race_status"] == "V4_BEHIND"
    assert rep["v4_minus_live_ci"][1] < 0
    assert rep["beats_market"]["live"] is False  # hep aşağı ile eşit → geçmiyor
    assert "gölgede" in rep["note"]


def test_evaluate_collecting_when_few_days(fwd, monkeypatch):
    rows = [_row(i, "S0", live=0.4, v4=0.4, day=1) for i in range(3)]
    for r in rows:
        fwd[(r["symbol"], r["bar_ts"])] = 1.0
    monkeypatch.setattr(race, "read_ledger", lambda limit=race._MAX_READ: rows)
    assert race.evaluate()["race_status"] == "COLLECTING"


def test_backfill_live_from_decision_records(tmp_path, monkeypatch):
    ledger = tmp_path / "race.jsonl"
    monkeypatch.setenv("TF_SCORING_RACE_LEDGER", str(ledger))
    old = {"ts": "2026-11-05T12:30:00+00:00", "symbol": "BTCUSD", "speaker_tf": "4h",
           "bar_ts": "2026-11-05T08:00:00+00:00", "price_at": 100.0, "v4_dir": -0.2}
    stale = dict(old, symbol="ETHUSD")
    ledger.write_text(json.dumps(old) + "\n" + json.dumps(stale) + "\n", encoding="utf-8")
    from packages.decision import record

    recs = {"2026-11-05": [{"ts": "2026-11-05T12:00:00+00:00", "cells": [
        {"symbol": "BTCUSD", "timeframe": "4h", "modules": [{"name": "touche", "score": 30.0}]},
        {"symbol": "ETHUSD", "timeframe": "4h", "modules": [{"name": "touche", "score": 70.0}]}]}],
        "2026-11-04": [{"ts": "2026-11-04T01:00:00+00:00", "cells": []}]}
    monkeypatch.setattr(record, "load_day", lambda day: recs.get(day, []))
    assert race.backfill_live() == 2
    rows = race.read_ledger()
    assert rows[0]["live_dir"] == -0.4 and rows[1]["live_dir"] == 0.4
    assert race.backfill_live() == 0  # bir kez

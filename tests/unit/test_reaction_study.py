"""rs_newsstudy: bilanço tepkisi ve yön matrisi düzeltme önerisi — salt ölçüm, owner onayı."""
from __future__ import annotations

from datetime import date, timedelta

from packages.learning import reaction_study as rs

D0 = date(2026, 11, 2)   # Pazartesi


def _closes(series: dict[int, float]) -> dict[date, float]:
    return {D0 + timedelta(days=k): v for k, v in series.items()}


def test_earnings_windows_and_abnormal_return():
    stock = _closes({0: 100, 1: 100, 2: 110, 3: 99})
    etf = _closes({0: 50, 1: 50, 2: 51, 3: 50})
    closes_of = {"NVDA": stock, "XLK": etf}.get
    events = [
        {"symbol": "NVDA", "sector_etf": "XLK", "date": (D0 + timedelta(days=1)).isoformat(), "hour": "amc",
         "eps_surprise_pct": 10.0, "revenue_surprise_pct": 5.0},      # +%10 − %2 sektör → isabet
        {"symbol": "NVDA", "sector_etf": "XLK", "date": (D0 + timedelta(days=3)).isoformat(), "hour": "bmo",
         "eps_surprise_pct": 8.0, "revenue_surprise_pct": 0.0},       # −%10 → ıska
        {"symbol": "NVDA", "sector_etf": "XLK", "date": (D0 + timedelta(days=2)).isoformat(), "hour": "amc",
         "eps_surprise_pct": 0.1, "revenue_surprise_pct": 0.0},       # sürpriz yok → sayılmaz
    ]
    out = rs.earnings_reactions(events, closes_of=closes_of)
    assert out["n"] == 2 and out["hit_rate"] == 0.5
    first = out["events"][0]
    assert first["reaction_pct"] == 10.0 and first["sector_pct"] == 2.0 and first["abnormal_pct"] == 8.0
    assert out["proposal"]["status"] == "INSUFFICIENT"


def test_low_hit_rate_yields_owner_proposal_only():
    stock = _closes({k: 100 - k for k in range(20)})                # hep düşüyor
    events = [{"symbol": "X", "date": (D0 + timedelta(days=k)).isoformat(), "hour": "bmo",
               "eps_surprise_pct": 15.0, "revenue_surprise_pct": 5.0} for k in range(1, 11)]
    out = rs.earnings_reactions(events, closes_of={"X": stock}.get)
    assert out["n"] == 10 and out["hit_rate"] == 0.0
    assert out["proposal"]["status"] == "PENDING_OWNER"


def test_macro_matrix_review_flags_only_with_enough_events():
    rec = {"family": "jobs", "outcome": {"direction": "low"}, "expected": {"DXY": -1, "XAUUSD": 1},
           "realized": {"1d": {"moves": {"DXY": 0.5, "XAUUSD": -0.5}}}}
    few = rs.macro_matrix_review([rec] * 2)                           # 2 olay: öneri yok
    assert few["proposals"] == [] and few["buckets"][0]["hit_rate"] == 0.0
    one = {**rec, "expected": {f"A{i}": 1 for i in range(8)},
           "realized": {"1d": {"moves": {f"A{i}": -0.5 for i in range(8)}}}}
    assert rs.macro_matrix_review([one])["proposals"] == []          # tek olay, çok varlık
    many = rs.macro_matrix_review([rec] * 4)                          # 8 skorlu varlık hareketi
    assert many["proposals"] and many["proposals"][0]["status"] == "PENDING_OWNER"

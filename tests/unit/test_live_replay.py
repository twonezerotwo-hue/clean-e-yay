"""rs_backtest: kayıtlı ham girdiler canlı karar koduna verilince aynı karar çıkar (deterministik)."""
from __future__ import annotations

import pytest


@pytest.fixture
def mock_data(monkeypatch):
    monkeypatch.setenv("TEST_USE_MOCK", "true")
    monkeypatch.setenv("PRICE_USE_MOCK", "true")


def test_replay_reproduces_recorded_decisions(mock_data):
    from datetime import datetime

    from apps.tick_worker.main import _causal_reconstruction_payload
    from packages.data.ingestion.pipeline import build_snapshot
    from packages.data.types import TechnicalSnapshot
    from packages.decision.engine import decide_matrix
    from packages.learning import live_replay
    from packages.learning.news_event_study import _snapshot_from_reconstruction
    from packages.risk.engine import RiskInput

    live = build_snapshot()
    payload = _causal_reconstruction_payload(live)
    as_of = datetime.fromisoformat(payload["generated_at"])
    risk = RiskInput(dqs_score=live.quality.score, equity_usd=100_000.0, peak_equity_usd=100_000.0,
                     daily_pnl_usd=0.0, open_position_count=0)
    symbols = ["BTCUSD", "XAUUSD"]
    with live_replay.frozen_clock(as_of):          # "kayıtlı" karar: aynı girdi, aynı an
        snap = _snapshot_from_reconstruction(payload, payload, as_of)
        snap.technicals_by_tf = {s: {tf: TechnicalSnapshot(**v) for tf, v in per.items()}
                                 for s, per in (payload.get("technicals_by_tf") or {}).items()} or None
        _, _, decisions = decide_matrix(symbols, snap, risk, open_positions=[], timeframes=["1h", "1d"])
    doc = {
        "causal_reconstruction": payload,
        "dqs": {"score": snap.quality.score},
        "paper_state_summary": {"equity_usd": 100_000.0, "peak_equity_usd": 100_000.0, "daily_pnl_usd": 0.0,
                                "open_position_count": 0},
        "decision_matrix": {"cells": [{"symbol": d.symbol, "timeframe": d.timeframe,
                                        "candidate_action": d.candidate_action,
                                        "consensus_score": d.consensus.score} for d in decisions]},
    }
    rows = live_replay.replay_doc(doc)
    assert rows and len(rows) == len(decisions)
    assert all(r["recorded"] == r["replayed"] for r in rows)
    assert max(r["score_diff"] for r in rows) < 1e-6


def test_run_if_due_writes_once(monkeypatch):
    from packages.learning import live_replay

    monkeypatch.setattr(live_replay, "run", lambda limit=None: {"cells": 0, "candidate_parity": None})
    assert live_replay.run_if_due(now=1_000_000.0)["status"] == "OK"
    assert live_replay.latest()["status"] == "OK"
    assert live_replay.run_if_due()["status"] == "SKIP_FRESH"

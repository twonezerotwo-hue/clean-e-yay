"""Karar zinciri ucu (ui_cockpit + kh_explain): sinyal → gerekçe → risk → onay, salt okuma."""
from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from apps.api.routers import decision as decision_router
from packages.paper.state import ManualReady


class _FakeView:
    def __init__(self, ps):
        self.ps = ps
        self.snap = SimpleNamespace(snapshot_id="snap-1")

    def matrix(self):
        return {
            "generated_at": "2026-11-30T12:00:00+00:00",
            "risk_gate": {"action": "HOLD"},
            "decision_source": {"source": "tick"},
            "cells": [
                {"symbol": "BTCUSD", "timeframe": "1d", "direction": "bearish", "consensus_score": 27.5,
                 "candidate_action": "open_short", "action": "hold", "blocked_by": ["concentration_guard"],
                 "reason": "aynı-yön yığını", "lifecycle_state": "PAPER_OPEN", "paper_action": "none"},
                {"symbol": "BTCUSD", "timeframe": "4h", "direction": "bullish", "consensus_score": 61.0,
                 "candidate_action": "open_long", "action": "open_long", "blocked_by": [],
                 "lifecycle_state": "MANUAL_READY", "paper_action": "manual_ready"},
                {"symbol": "XAUUSD", "timeframe": "1d", "direction": "neutral"},
            ],
        }

    def explain(self, symbol, timeframe):
        if timeframe == "1d":
            return {"drivers": [{"module": "touche", "lean": -9.0}], "against": [{"module": "news", "lean": 2.0}],
                    "blocker": "concentration_guard", "route": None, "why_now": "düşüş 27.5 — bekle"}
        return None


def test_chain_joins_signal_explanation_risk_and_approval(monkeypatch):
    now = datetime.now(UTC).isoformat()
    ps = SimpleNamespace(manual_ready=[ManualReady(id="m1", symbol="BTCUSD", timeframe="4h", side="long",
                                                   requested_at=now, size_multiplier=1.0)])
    monkeypatch.setattr(decision_router.read_model, "current", lambda: _FakeView(ps))
    out = decision_router.get_decision_chain("btcusd")
    assert out["symbol"] == "BTCUSD" and out["snapshot_id"] == "snap-1"
    assert [r["timeframe"] for r in out["timeframes"]] == ["1d", "4h"]      # yalnız istenen sembol
    d1, h4 = out["timeframes"]
    assert d1["explanation"]["drivers"][0]["label"] == "teknik"             # modül adı Türkçe
    assert d1["explanation"]["against"][0]["label"] == "haber"
    assert d1["risk"]["blocked_by"] == ["concentration_guard"]
    assert d1["approval"]["manual"] is None
    assert h4["explanation"] == {"drivers": [], "against": [], "blocker": None, "why_now": None}
    assert h4["approval"]["manual"]["manual_id"] == "m1"
    assert h4["approval"]["manual"]["expires_at"]

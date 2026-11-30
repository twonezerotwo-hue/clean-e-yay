"""rs_hypo: ölçümlerden sınanabilir hipotez; yetkisiz, kapı gevşetme önermez."""
from __future__ import annotations

from packages.learning import hypotheses as h


def test_hypotheses_from_each_source_are_testable_and_powerless():
    sections = {
        "subsignal_scorecard": {"per_timeframe": {"15m": {"signals": {
            "vwap_fade": {"n": 400, "hit_rate": 0.56, "edge_pct": 0.05, "stable": True, "verdict": "EDGE"},
            "trend": {"n": 900, "hit_rate": 0.5, "edge_pct": 0.0, "stable": True, "verdict": "FLAT"},
            "rsi": {"n": 10, "hit_rate": 0.3, "edge_pct": -0.2, "stable": False, "verdict": "INVERSE"}}}}},
        "gate_counterfactual": {"window_days": 7, "by_first_blocker": {
            "confidence_floor": {"n": 894, "mean_net_r": -0.23}, "ev_gate": {"n": 40, "mean_net_r": 0.12},
            "opened": {"n": 50, "mean_net_r": 0.3}}},
        "owner_feedback": {"decisions": {"expired": {"fwd_scored": 2096, "fwd_hit_share": 0.5687,
                                                     "mean_fwd_ret_pct": 0.46}}},
        "champion_replay": {"verdict": "NO_DIFFERENCE", "candidate_version": "1.19.0",
                            "champion_version": "1.18.0", "samples": 10011, "candidate_minus_champion_ci95": [0, 0]},
    }
    out = h.generate(sections)
    assert out["authority"] == "none"
    srcs = [x["source"] for x in out["hypotheses"]]
    assert srcs == ["subsignal_scorecard", "gate_counterfactual", "owner_feedback", "champion_replay"]
    gate = out["hypotheses"][1]
    assert "ev_gate" in gate["claim"] and "gevşetme değil" in gate["test"]
    assert all(x["test"] and x["id"].startswith("hyp_") for x in out["hypotheses"])
    assert h.generate(sections)["hypotheses"][0]["id"] == out["hypotheses"][0]["id"]   # kimlik içerikten


def test_no_evidence_no_hypothesis():
    assert h.generate({})["count"] == 0

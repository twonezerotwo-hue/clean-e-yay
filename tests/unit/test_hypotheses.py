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


def test_hypotheses_are_tested_automatically():
    """rs_hypo: her hipotez kendi sınamasından kendiliğinden geçer; sonuç da yetkisiz."""
    up = {f"2026-11-{d:02d}": 0.2 + 0.01 * d for d in range(1, 9)}
    mixed = {f"2026-11-{d:02d}": (0.4 if d % 2 else -0.5) for d in range(1, 9)}
    gates = {"window_days": 8, "by_first_blocker": {
        "ev_gate": {"n": 80, "mean_net_r": 0.25, "day_means": up},
        "news_gate": {"n": 80, "mean_net_r": 0.05, "day_means": mixed},
        "thin": {"n": 40, "mean_net_r": 0.3, "day_means": {"2026-11-01": 0.3}}}}
    assert h.test_gate("ev_gate", gates)["verdict"] == "SUPPORTED"
    assert h.test_gate("news_gate", gates)["verdict"] in {"UNCONFIRMED", "REJECTED"}
    assert h.test_gate("thin", gates)["verdict"] == "INSUFFICIENT"
    # Süresi dolan adaylar: %57 isabet ama piyasa zaten %60 düştü → plaseboyu geçmez.
    fb = {"decisions": {"expired": {"fwd_scored": 2000, "fwd_hit_share": 0.57,
                                    "fwd_up_share": 0.40, "fwd_long_share": 0.10}}}
    res = h.test_feedback(fb)
    assert res["verdict"] == "REJECTED" and res["always_down"] == 0.6
    strong = {"decisions": {"expired": {"fwd_scored": 2000, "fwd_hit_share": 0.66,
                                        "fwd_up_share": 0.50, "fwd_long_share": 0.5}}}
    assert h.test_feedback(strong)["verdict"] == "SUPPORTED"
    rep = {"candidate_version": "1.19.0", "walk_forward": {"proposals": [
        {"to_version": "1.19.0", "in_sample": {"gain": 0.0}, "out_of_sample": {"gain": 0.0}}]}}
    assert h.test_replay(rep)["verdict"] == "REJECTED"
    out = h.generate({"gate_counterfactual": gates})
    assert out["verdicts"] and all("result" in x for x in out["hypotheses"])

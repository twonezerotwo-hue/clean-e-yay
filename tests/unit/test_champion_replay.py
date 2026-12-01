"""ln_champ: aday ağırlık karar kaydından replay ile şampiyona karşı."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from packages.learning import champion_replay as cr

T0 = datetime(2026, 11, 1, tzinfo=UTC)
CHAMP = {"NEUTRAL": {"touche": 0.5, "news": 0.5}}
CAND = {"NEUTRAL": {"touche": 0.9, "news": 0.1}}


def _bars():
    # 1d serisi: 60 gün, her gün +%1 (yukarı piyasa).
    ts = [T0 + timedelta(days=i) for i in range(60)]
    closes = [100.0 * 1.01 ** i for i in range(60)]
    return lambda sym, tf: (ts, closes) if tf == "1d" else ([], [])


def _records():
    out = []
    for i in range(40):
        # touche doğru yönde (yukarı), news ters; şampiyon 50/50 → nötr, aday touche'ye yaslanır → long
        out.append({"ts": (T0 + timedelta(days=i, hours=1)).isoformat(), "cells": [
            {"symbol": f"S{j}", "timeframe": "1d", "score": 50.0,
             "modules": [{"name": "touche", "weight": 0.5, "score": 70.0},
                         {"name": "news", "weight": 0.5, "score": 30.0}]} for j in range(6)]})
    return out


def test_regime_inferred_from_recorded_weights(monkeypatch):
    monkeypatch.setattr(cr, "_weight_tables", lambda: [CHAMP, {"CRISIS": {"touche": 0.2, "news": 0.8}}])
    assert cr.infer_regime({"touche": 0.5, "news": 0.5}, cr._weight_tables()) == "NEUTRAL"
    assert cr.infer_regime({"touche": 0.21, "news": 0.79}, cr._weight_tables()) == "CRISIS"
    assert cr.infer_regime({"touche": 0.7, "news": 0.3}, cr._weight_tables()) is None


def test_candidate_beats_champion_on_same_rows(monkeypatch):
    monkeypatch.setattr(cr, "_weight_tables", lambda: [CHAMP])
    monkeypatch.setattr(cr, "MIN_SAMPLES", 50)
    # şampiyon news'e yaslanır (skor 42 → short, piyasa yukarı → yanlış); aday touche'ye (66 → long, doğru)
    champion = {"NEUTRAL": {"touche": 0.3, "news": 0.7}}
    rep = cr.compare(_records(), CAND, _bars(), champion=champion, candidate_version="c", champion_version="a")
    assert rep["samples"] == 240                              # 40 gün × 6 sembol, bar başına bir
    assert rep["overall"]["champion"] == [240, 0.0]
    assert rep["overall"]["candidate"] == [240, 1.0]
    assert rep["overall"]["always_down"] == [240, 0.0]
    assert rep["recompute_agreement"] == 1.0                  # kayıttaki 50/50 → skor 50 → kayıtla aynı
    assert rep["candidate_minus_champion_ci95"] == [1.0, 1.0] and rep["verdict"] == "CANDIDATE_BETTER"
    same = cr.compare(_records(), CHAMP, _bars(), champion=CHAMP)
    assert same["verdict"] == "INSUFFICIENT"                  # 50/50 hiç yön vermez


def test_run_if_due_skips_without_pending_or_when_fresh(tmp_path, monkeypatch):
    from packages.learning import rebalance_store

    monkeypatch.setattr(rebalance_store, "load", lambda: {"current": {"status": "APPROVED"}})
    assert cr.run_if_due()["status"] == "NO_CANDIDATE"
    monkeypatch.setattr(rebalance_store, "load", lambda: {"current": {"status": "PENDING", "to_version": "9.9"}})
    out = tmp_path / "cr.json"
    monkeypatch.setenv("CHAMPION_REPLAY_PATH", str(out))
    out.write_text(json.dumps({"candidate_version": "9.9", "generated_at": datetime.now(UTC).isoformat()}), encoding="utf-8")
    assert cr.run_if_due()["status"] == "SKIP_FRESH"
    assert cr.viewmodel()["candidate_version"] == "9.9"


def test_walk_forward_scores_each_proposal_before_and_after(monkeypatch):
    monkeypatch.setattr(cr, "_weight_tables", lambda: [CHAMP])
    monkeypatch.setattr(cr, "MIN_SAMPLES", 10)
    champion = {"NEUTRAL": {"touche": 0.3, "news": 0.7}}
    monkeypatch.setattr(cr, "_weights_of", lambda v: champion if v == "1.0" else None)
    t = (T0 + timedelta(days=20)).isoformat()
    props = [
        {"generated_at": t, "from_version": "1.0", "to_version": "1.1", "status": "REJECTED",
         "proposed_yaml": {"regimes": CAND}},
        {"generated_at": t, "from_version": "1.0", "to_version": "1.1b", "status": "REJECTED",
         "proposed_yaml": {"regimes": CAND}},                          # aynı gün → sayılmaz
        {"generated_at": t, "from_version": "yok", "proposed_yaml": {"regimes": CAND}},
    ]
    rep = cr.walk_forward(props, _records(), _bars(), window_days=10)
    assert len(rep["proposals"]) == 1 and rep["scored"] == 1
    row = rep["proposals"][0]
    assert row["in_sample"]["samples"] == 60 and row["out_of_sample"]["samples"] == 60   # 10 gün × 6
    assert row["in_sample"]["gain"] == 1.0 and row["out_of_sample"]["gain"] == 1.0
    assert rep["overfit_gap"] == 0.0 and rep["oos_improved_share"] == 1.0

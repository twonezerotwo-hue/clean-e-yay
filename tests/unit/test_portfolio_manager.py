"""kh_portfolio + kh_ev: tema bütçesi (yalnız engeller), açılış sırası EV'ye göre, ek maliyet
yalnız artar (funding ödenirse, piyasa etkisi)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from packages.decision import portfolio


def _p(symbol: str, side: str) -> SimpleNamespace:
    return SimpleNamespace(symbol=symbol, side=side, size_usd=1000.0, id=f"{symbol}-{side}")


def test_themes_from_config_and_registry():
    assert portfolio.theme_of("BTCUSD") == portfolio.theme_of("DODO") == "crypto"
    assert portfolio.theme_of("XLE") == "energy"
    assert portfolio.theme_of("COPPER") == "industrial_metals"      # kayıttaki varlık sınıfı
    assert portfolio.theme_of("NOPE") == "NOPE"


def test_theme_budget_counts_same_direction_only():
    pos = [_p("BTCUSD", "long"), _p("ETHUSD", "long"), _p("XAUUSD", "long")]
    assert portfolio.theme_full("DODO", "long", pos) == (True, 2, 2)
    assert portfolio.theme_full("DODO", "short", pos) == (False, 0, 2)
    assert portfolio.theme_full("XAGUSD", "long", pos) == (False, 1, 2)


def test_open_order_ranks_candidates_by_ev():
    ds = [SimpleNamespace(symbol="A", action="hold", expected_value=None),
          SimpleNamespace(symbol="B", action="open_long", expected_value=0.10),
          SimpleNamespace(symbol="C", action="open_short", expected_value=0.40),
          SimpleNamespace(symbol="D", action="open_long", expected_value=None),
          SimpleNamespace(symbol="E", action="hold", expected_value=0.9)]
    assert [d.symbol for d in portfolio.open_order(ds)] == ["C", "B", "D", "A", "E"]


def test_funding_only_when_paid(monkeypatch):
    monkeypatch.setattr(portfolio, "_adv_usd", lambda s: None)
    snap = SimpleNamespace(derivatives={"BTCUSD": SimpleNamespace(funding_rate=0.0001, verified=True)})
    long = portfolio.extra_cost_pct("BTCUSD", "long", "1d", snap, 2500)
    assert long["funding"] == pytest.approx(0.0001 * 36.6 / 8)
    assert portfolio.extra_cost_pct("BTCUSD", "short", "1d", snap, 2500)["funding"] == 0.0   # alıyor: indirim yok
    unverified = SimpleNamespace(derivatives={"BTCUSD": SimpleNamespace(funding_rate=0.01, verified=False)})
    assert portfolio.extra_cost_pct("BTCUSD", "long", "1d", unverified, 2500)["funding"] == 0.0


def test_impact_square_root_and_skip(monkeypatch):
    monkeypatch.setattr(portfolio, "_adv_usd", lambda s: 1_000_000.0)
    monkeypatch.setattr(portfolio, "_daily_vol", lambda s: 0.04)
    snap = SimpleNamespace(derivatives={})
    assert portfolio.extra_cost_pct("DODO", "long", "1h", snap, 10_000)["impact"] == pytest.approx(0.004)
    assert portfolio.extra_cost_pct("BRENT", "long", "1h", snap, 10_000)["impact"] == 0.0   # vadeli hacim


def test_engine_theme_gate_holds_third_leg(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPER_STATE_PATH", str(tmp_path / "paper.json"))
    from packages.consensus.engine import ConsensusResult, ModuleScore
    from packages.data.ingestion.pipeline import build_snapshot
    from packages.decision import engine as dec
    from packages.regime.classifier import classify
    from packages.risk.engine import RiskDecision

    snap = build_snapshot(["BTCUSD"])
    fake = ConsensusResult(symbol="BTCUSD", score=85.0, direction="bullish", confluence_aligned=True,
                           dominant_module="touche",
                           modules=[ModuleScore(name="touche", score=85.0, weight=1.0, contribution=85.0)])
    monkeypatch.setattr(dec, "build_consensus", lambda *a, **kw: fake)
    monkeypatch.setattr(dec, "_concentration_cfg", lambda: {"enabled": False})
    risk = RiskDecision(action="HOLD", reason="ok", evidence=[])
    two = [_p("ETHUSD", "long"), _p("DODO", "long")]
    d = dec.decide_for_symbol("BTCUSD", snap, classify(snap), risk, open_positions=two, equity_usd=100_000)
    assert d.action == "hold" and "theme_budget" in d.blocked_by and "crypto" in d.reason
    one = [_p("ETHUSD", "long"), _p("DODO", "short")]
    d = dec.decide_for_symbol("BTCUSD", snap, classify(snap), risk, open_positions=one, equity_usd=100_000)
    assert "theme_budget" not in d.blocked_by


def test_open_risk_and_budget_factor():
    pos = [SimpleNamespace(symbol="BTCUSD", side="long", size_usd=10_000.0, entry_price=100.0, sl=97.0),
           SimpleNamespace(symbol="XAUUSD", side="short", size_usd=2_000.0, entry_price=50.0, sl=None)]
    assert portfolio.open_risk_usd(pos) == pytest.approx(300.0 + 2_000.0 * 0.05)
    one = [pos[0]]
    assert portfolio.risk_budget_factor(one, 100_000, 100.0) == 1.0          # 300 + 100 ≤ 600
    assert portfolio.risk_budget_factor(one, 100_000, 600.0) == pytest.approx(0.5)   # yer 300 / 600
    assert portfolio.risk_budget_factor(pos, 100_000, 400.0) == pytest.approx(0.5)  # 400 açık, yer 200
    assert portfolio.risk_budget_factor([], 0, 50.0) == 1.0


def test_engine_risk_budget_shrinks_or_blocks(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPER_STATE_PATH", str(tmp_path / "paper.json"))
    from packages.consensus.engine import ConsensusResult, ModuleScore
    from packages.data.ingestion.pipeline import build_snapshot
    from packages.decision import engine as dec
    from packages.regime.classifier import classify
    from packages.risk.engine import RiskDecision

    snap = build_snapshot(["BTCUSD"])
    fake = ConsensusResult(symbol="BTCUSD", score=85.0, direction="bullish", confluence_aligned=True,
                           dominant_module="touche",
                           modules=[ModuleScore(name="touche", score=85.0, weight=1.0, contribution=85.0)])
    monkeypatch.setattr(dec, "build_consensus", lambda *a, **kw: fake)
    monkeypatch.setattr(dec, "_concentration_cfg", lambda: {"enabled": False})
    monkeypatch.setattr(dec.correlation_veto, "assess", lambda *a, **k: {})
    risk = RiskDecision(action="HOLD", reason="ok", evidence=[])
    free = dec.decide_for_symbol("BTCUSD", snap, classify(snap), risk, open_positions=[], equity_usd=100_000)
    full = [SimpleNamespace(symbol="XLV", side="short", size_usd=30_000.0, entry_price=100.0, sl=102.0, id="x")]
    d = dec.decide_for_symbol("BTCUSD", snap, classify(snap), risk, open_positions=full, equity_usd=100_000)
    assert "portfolio_risk_budget" in d.blocked_by and d.size_multiplier == 0.0
    assert "portfolio_risk_budget" not in free.blocked_by

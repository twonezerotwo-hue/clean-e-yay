"""st_profile: kullanıcı risk tercihleri yalnız sıkılaştırır; yasak varlık açılmaz."""
from __future__ import annotations

import json

import pytest

from packages.paper import lifecycle
from packages.paper.state import PaperState
from packages.risk import profile
from packages.risk.engine import RiskInput, evaluate

GATES = {"max_daily_loss_pct": 0.02, "max_drawdown_pct": 0.08, "max_open_positions": 6}


@pytest.fixture(autouse=True)
def prof_path(tmp_path, monkeypatch):
    path = tmp_path / "user_profile.json"
    monkeypatch.setenv("USER_PROFILE_PATH", str(path))
    return path


def test_empty_profile_keeps_global_limits():
    assert profile.load()["banned_symbols"] == []
    assert profile.effective_limits(GATES) == GATES
    assert profile.ban_reason("BTCUSD") is None


def test_save_accepts_only_tighter_limits():
    with pytest.raises(profile.ProfileError, match="gevşek"):
        profile.save({"max_daily_loss_pct": 0.03}, GATES)
    with pytest.raises(profile.ProfileError, match="sıfırdan büyük"):
        profile.save({"max_open_positions": 0}, GATES)
    saved = profile.save({"max_daily_loss_pct": 0.01, "max_open_positions": 3,
                          "banned_symbols": ["dodo ", "DODO"], "watchlist": ["xauusd"]}, GATES)
    assert saved["banned_symbols"] == ["DODO"] and saved["watchlist"] == ["XAUUSD"]
    eff = profile.effective_limits(GATES)
    assert eff["max_daily_loss_pct"] == 0.01 and eff["max_open_positions"] == 3 and eff["max_drawdown_pct"] == 0.08
    assert "yasak" in profile.ban_reason("dodo")


def test_risk_gate_uses_the_tighter_profile_limit(monkeypatch):
    inp = RiskInput(dqs_score=90.0, equity_usd=100_000.0, peak_equity_usd=100_000.0,
                    daily_pnl_usd=-1_500.0, open_position_count=0)
    assert evaluate(inp).action == "HOLD"                     # genel sınır %2: -1.500 $ geçer
    profile.save({"max_daily_loss_pct": 0.01}, GATES)
    assert evaluate(inp).action == "RISK_REDUCE"              # profil %1: -1.500 $ durdurur


def test_unreadable_profile_blocks_new_opens(prof_path):
    prof_path.write_text("{bozuk", encoding="utf-8")
    assert "okunamıyor" in profile.ban_reason("BTCUSD")


@pytest.mark.usefixtures("seed_ohlcv_reference")
def test_banned_symbol_never_opens(prof_path):
    prof_path.write_text(json.dumps({"banned_symbols": ["BTCUSD"]}), encoding="utf-8")
    pos, decision = lifecycle.attempt_open(
        PaperState(equity_usd=25_000.0, peak_equity_usd=25_000.0), symbol="BTCUSD", side="long", entry_price=60_000.0, size_multiplier=0.35,
        timeframe="1d", open_reason="test", snapshot_id="snap::t", data_verified=True,
    )
    assert pos is None and decision["reason"] == "profile_banned"


def test_profile_api_round_trip():
    from fastapi.testclient import TestClient

    from apps.api.main import app

    c = TestClient(app)
    assert c.put("/api/v1/risk/profile", json={"max_drawdown_pct": 0.5}).status_code == 422
    r = c.put("/api/v1/risk/profile", json={"max_drawdown_pct": 0.05, "banned_symbols": ["eth"]})
    assert r.status_code == 200
    body = c.get("/api/v1/risk/profile").json()
    assert body["effective"]["max_drawdown_pct"] == 0.05 and body["global"]["max_drawdown_pct"] == 0.08
    assert body["profile"]["banned_symbols"] == ["ETH"]

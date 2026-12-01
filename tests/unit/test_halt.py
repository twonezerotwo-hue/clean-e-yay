"""G5 — Daily-loss / Max-DD halt testleri.

- Daily loss breach → DAILY_LOSS halt aktif (KILL_SWITCH seviyesi).
- Max DD breach → MAX_DRAWDOWN halt aktif (RISK_REDUCE seviyesi).
- Halt aktif → risk engine escalate eder, yeni paper pozisyon açılmaz.
- KILL_SWITCH halt → flatten_all (KILL_SWITCH_EXIT) — paper-safe; fiyatı
  olmayan pozisyon kapatılmaz (mock fiyat yok).
- DAILY_LOSS UTC gün dönümünde otomatik kapanır; MAX_DRAWDOWN yalnızca owner
  reset endpoint'i ile kapanır.
- DQS BLOCKED → trade yok (halt'ten bağımsız). Hepsi offline.
"""
from __future__ import annotations

import importlib

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def fresh_env(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPER_STATE_PATH", str(tmp_path / "paper.json"))
    monkeypatch.setenv("RISK_HALT_PATH", str(tmp_path / "halts.json"))
    monkeypatch.setenv("CALIBRATION_STORE_PATH", str(tmp_path / "platt.json"))
    monkeypatch.setenv("REBALANCE_STORE_PATH", str(tmp_path / "rebalance.json"))
    monkeypatch.setenv("WEIGHTS_MANIFEST_PATH", str(tmp_path / "weights_active.json"))
    monkeypatch.setenv("WEIGHTS_OUTPUT_DIR", str(tmp_path / "weights_out"))
    from packages.paper import state as ps
    importlib.reload(ps)
    return ps


def _risk_input(
    *,
    equity: float = 100_000,
    peak: float = 100_000,
    daily_pnl: float = 0.0,
    dqs: float = 100.0,
    open_count: int = 0,
):
    from packages.risk.engine import RiskInput
    return RiskInput(
        dqs_score=dqs,
        equity_usd=equity,
        peak_equity_usd=peak,
        daily_pnl_usd=daily_pnl,
        open_position_count=open_count,
    )


def _position(
    ps, *, symbol: str = "BTCUSD", side: str = "long", size_usd: float = 10_000,
    price: float = 100.0,
):
    return ps.Position(
        id=f"{symbol}-{side}",
        symbol=symbol,
        side=side,
        entry_price=price,
        current_price=price,
        size_usd=size_usd,
        sl=None,
        tp=None,
        opened_at="2026-06-11T00:00:00+00:00",
    )


# ---------------- halt store ----------------

def test_daily_loss_breach_activates_halt(fresh_env) -> None:
    from packages.risk import halt
    # %2 limit: 100k equity → -2000; -2500 breach
    active = halt.sync(_risk_input(daily_pnl=-2500))
    assert len(active) == 1
    assert active[0].type == "DAILY_LOSS"
    assert active[0].level == "RISK_REDUCE"  # H11: yeni pozisyon yok, gün sonu kalkar
    # Persist edildi
    assert halt.active_halts()[0].type == "DAILY_LOSS"


def test_max_dd_breach_activates_halt(fresh_env) -> None:
    from packages.risk import halt
    # %8 DD limiti: peak 100k, equity 91k → %9 breach
    active = halt.sync(_risk_input(equity=91_000, peak=100_000))
    assert len(active) == 1
    assert active[0].type == "MAX_DRAWDOWN"
    assert active[0].level == "KILL_SWITCH"  # H11: kapat + owner reset


def test_halt_is_idempotent_and_sticky(fresh_env) -> None:
    from packages.risk import halt
    halt.sync(_risk_input(daily_pnl=-2500))
    halt.sync(_risk_input(daily_pnl=-2500))  # aynı tip tekrar açılmaz
    assert len(halt.load().events) == 1
    # Aynı gün içinde breach geçse de halt aktif kalır (gün dönümü ayrı test)
    active = halt.sync(_risk_input(daily_pnl=0.0))
    assert len(active) == 1
    assert active[0].active is True


def test_owner_reset_clears_halts(fresh_env) -> None:
    from packages.risk import halt
    halt.sync(_risk_input(daily_pnl=-2500, equity=91_000, peak=100_000))
    assert len(halt.active_halts()) == 2
    cleared = halt.owner_reset()
    assert len(cleared) == 2
    assert halt.active_halts() == []
    # Geçmiş korunur
    assert all(e.cleared_by == "owner_reset" for e in halt.load().events)


# ---------------- risk engine entegrasyonu ----------------

def test_engine_escalates_on_active_daily_halt(fresh_env) -> None:
    from packages.risk import halt
    from packages.risk.engine import evaluate
    halt.sync(_risk_input(daily_pnl=-2500))
    # Breach geçti ama halt gün boyu sürer → RISK_REDUCE (yeni pozisyon yok)
    d = evaluate(_risk_input(daily_pnl=0.0))
    assert d.action == "RISK_REDUCE"
    assert "halt" in d.reason


def test_engine_escalates_on_active_dd_halt(fresh_env) -> None:
    from packages.risk import halt
    from packages.risk.engine import evaluate
    halt.sync(_risk_input(equity=91_000, peak=100_000))
    d = evaluate(_risk_input(equity=100_000, peak=100_000))
    assert d.action == "KILL_SWITCH"


def test_engine_unchanged_without_halt(fresh_env) -> None:
    from packages.risk.engine import evaluate
    d = evaluate(_risk_input())
    assert d.action == "HOLD"


def test_dqs_blocked_beats_everything(fresh_env) -> None:
    """DQS düşük → KILL_SWITCH; halt olsun olmasın trade yok."""
    from packages.risk.engine import evaluate
    d = evaluate(_risk_input(dqs=40.0))
    assert d.action == "KILL_SWITCH"


# ---------------- paper-safe davranış ----------------

def test_flatten_all_closes_positions_with_price(fresh_env) -> None:
    from packages.paper.lifecycle import flatten_all
    ps = fresh_env
    state = ps.load()
    state.open_positions.append(_position(ps, symbol="BTCUSD"))
    state.open_positions.append(_position(ps, symbol="ETHUSD"))
    closed = flatten_all(state, {"BTCUSD": 105.0})  # ETH fiyatı yok
    assert len(closed) == 1
    assert closed[0].close_reason == "KILL_SWITCH_EXIT"
    # Fiyatı olmayan pozisyon açık kalır (mock fiyat uydurulmaz)
    assert [p.symbol for p in state.open_positions] == ["ETHUSD"]


def test_halt_active_no_new_positions_via_tick(fresh_env) -> None:
    """H11 — Daily-loss breach'li state → tick: halt aktive olur, yeni açılış yok,
    mevcut pozisyon KAPANMAZ (zorla kapanış yalnız max-DD KILL_SWITCH'te)."""
    ps = fresh_env
    state = ps.load()
    state.daily_pnl_usd = -5000.0  # %2 limitin çok üstünde
    from datetime import UTC, datetime
    state.daily_anchor_date = datetime.now(UTC).date().isoformat()
    # entry/current fiyat mock provider'ın BTCUSD taban fiyatıyla (68000,
    # packages/data/providers/price/mock.py) UYUMLU olmalı — testler
    # TEST_USE_MOCK=true ile çalışır (bkz. kök conftest.py) ve price_sanity
    # guard'ı gerçek/mock fiyata göre >%30 "imkansız sıçrama" gördüğünde
    # current_price'ı GÜNCELLEMEZ (DATA_POLICY) — pozisyon sonsuza dek
    # EXIT_PENDING'de kalır, flatten_all hiç gerçekleşmez. 100.0 sentetik
    # fiyatı bu yüzden testi kilitliyordu.
    state.open_positions.append(_position(ps, symbol="BTCUSD", price=68_000.0))
    ps.save(state)

    # T1 — tek tick yolu worker (POST /paper-trading/tick kaldırıldı).
    import asyncio

    from apps.tick_worker import main as tick_worker
    from packages.ops import heartbeat

    asyncio.run(tick_worker.run_once())
    assert heartbeat.load("tick_worker")["status"] != "FAILED"

    from packages.risk import halt
    assert any(h.type == "DAILY_LOSS" for h in halt.active_halts())
    after = ps.load()
    assert [p.symbol for p in after.open_positions] == ["BTCUSD"]  # yeni yok, eski duruyor
    assert not any(
        t.close_reason == "KILL_SWITCH_EXIT" for t in after.recent_trades
    )


def test_dd_halt_flattens_and_blocks(fresh_env) -> None:
    """H11 — Max-DD halt (KILL_SWITCH) → mevcut pozisyon KILL_SWITCH_EXIT ile kapanır,
    yeni açılış yok; owner reset'e kadar sürer."""
    ps = fresh_env
    state = ps.load()
    state.equity_usd = 90_000.0
    state.peak_equity_usd = 100_000.0  # DD %10 ≥ %8
    state.open_positions.append(_position(ps, symbol="BTCUSD", price=68_000.0))
    ps.save(state)

    # T1 — tek tick yolu worker (POST /paper-trading/tick kaldırıldı).
    import asyncio

    from apps.tick_worker import main as tick_worker
    from packages.events import bus
    from packages.ops import heartbeat

    published: list[tuple[str, dict]] = []
    real_publish = bus.publish
    bus.publish = lambda kind, payload=None, **_kw: published.append((kind, payload or {}))
    try:
        asyncio.run(tick_worker.run_once())
    finally:
        bus.publish = real_publish
    assert heartbeat.load("tick_worker")["status"] != "FAILED"

    after = ps.load()
    assert after.open_positions == []
    assert any(t.close_reason == "KILL_SWITCH_EXIT" for t in after.recent_trades)
    # sv_stream: kapanış SSE olayı tick.complete'ten hemen sonra akar.
    kinds = [k for k, _ in published]
    assert "tick.complete" in kinds and "position.closed" in kinds
    assert kinds.index("position.closed") > kinds.index("tick.complete")
    closed = dict(published)["position.closed"]
    assert closed["symbol"] == "BTCUSD" and closed["reason"] == "KILL_SWITCH_EXIT"


def test_daily_halt_clears_on_utc_day_rollover(fresh_env) -> None:
    """H11 — önceki UTC günün DAILY_LOSS halt'i kendiliğinden kalkar; MAX_DRAWDOWN kalmaz."""
    from packages.risk import halt
    state = halt.HaltState(events=[
        halt.HaltEvent(id="d", type="DAILY_LOSS", level="RISK_REDUCE",
                       started_at="2020-01-01T10:00:00+00:00", reason="x"),
        halt.HaltEvent(id="m", type="MAX_DRAWDOWN", level="KILL_SWITCH",
                       started_at="2020-01-01T10:00:00+00:00", reason="y"),
    ])
    halt.save(state)
    assert [h.type for h in halt.active_halts()] == ["MAX_DRAWDOWN"]  # okuma da filtreler
    active = halt.sync(_risk_input())
    assert [h.type for h in active] == ["MAX_DRAWDOWN"]
    daily = next(e for e in halt.load().events if e.type == "DAILY_LOSS")
    assert daily.active is False and daily.cleared_by == "day_rollover"


def test_stale_daily_pnl_cannot_rebreach_after_utc_rollover(fresh_env) -> None:
    """Eski günün negatif PnL'i yeni güne RiskGate/halt olarak taşınmaz."""
    from packages.risk import halt
    inp = _risk_input(daily_pnl=-5000)
    inp.daily_anchor_date = "2020-01-01"
    assert halt.sync(inp) == []
    assert halt.metrics(inp)["daily_pnl_usd"] == 0.0


def test_legacy_halt_levels_are_normalized(fresh_env) -> None:
    """H11 öncesi diske yazılmış (ters) seviyeler okurken güncel politikaya çevrilir."""
    from packages.risk import halt
    legacy = {"events": [
        {"id": "m", "type": "MAX_DRAWDOWN", "level": "RISK_REDUCE",
         "started_at": "2020-01-01T10:00:00+00:00", "reason": "y", "evidence": [],
         "active": True, "cleared_at": None, "cleared_by": None},
    ]}
    st = halt.HaltState.from_dict(legacy)
    assert st.events[0].level == "KILL_SWITCH"


# ---------------- endpoints ----------------

def test_halts_endpoint_and_owner_reset(fresh_env) -> None:
    from packages.risk import halt
    halt.sync(_risk_input(daily_pnl=-2500))

    from apps.api.main import app
    client = TestClient(app)

    r = client.get("/api/v1/risk/halts")
    assert r.status_code == 200
    body = r.json()
    assert body["halt_active"] is True
    assert body["active"][0]["type"] == "DAILY_LOSS"
    assert "daily_loss_ratio" in body["metrics"]
    assert "drawdown_ratio" in body["metrics"]

    r2 = client.post("/api/v1/risk/halts/reset")
    assert r2.status_code == 200
    assert r2.json()["cleared_count"] == 1

    r3 = client.get("/api/v1/risk/halts")
    assert r3.json()["halt_active"] is False
    # Timeline'da geçmiş event durur
    assert r3.json()["timeline"][0]["cleared_by"] == "owner_reset"


def test_halts_metrics_ratios(fresh_env) -> None:
    from packages.risk import halt
    m = halt.metrics(_risk_input(equity=96_000, peak=100_000, daily_pnl=-960))
    # daily limit = %2 × 96k = 1920; loss 960 → ratio 0.5
    assert m["daily_loss_ratio"] == pytest.approx(0.5)
    # DD = 4% / 8% → ratio 0.5
    assert m["drawdown_ratio"] == pytest.approx(0.5)


# ---------------- F1/F2 (21 Kasım 2026, revizyon grubu 2) ----------------

def _state_input(ps):
    from packages.risk.engine import risk_input_from_state
    return risk_input_from_state(ps.load(), 100.0)


def test_owner_reset_rebases_peak_so_dd_halt_stays_cleared(fresh_env, tmp_path, monkeypatch) -> None:
    """F1 — eski kod: sıfırlama tepe sermayeye dokunmuyordu, sonraki tick fren yeniden kuruluyordu."""
    monkeypatch.setenv("COMPLIANCE_LOG_PATH", str(tmp_path / "compliance.jsonl"))
    from packages.risk import engine, halt
    ps = fresh_env
    st = ps.load()
    st.equity_usd, st.peak_equity_usd = 91_000.0, 100_000.0
    ps.save(st)
    assert [h.type for h in halt.sync(_state_input(ps))] == ["MAX_DRAWDOWN"]
    assert [e.type for e in halt.owner_reset()] == ["MAX_DRAWDOWN"]
    assert ps.load().peak_equity_usd == 91_000.0
    assert halt.sync(_state_input(ps)) == []
    assert engine.evaluate(_state_input(ps)).action == "HOLD"
    assert "HALT_RESET_PEAK_REBASED" in (tmp_path / "compliance.jsonl").read_text(encoding="utf-8")
    # Sıfırlamadan sonra yeni %8+ düşüş freni yeniden kurar.
    st = ps.load()
    st.equity_usd = 83_000.0
    ps.save(st)
    assert [h.type for h in halt.sync(_state_input(ps))] == ["MAX_DRAWDOWN"]


def test_paper_reset_also_clears_halts(fresh_env, tmp_path, monkeypatch) -> None:
    """F1 — eski kod: tam kâğıt sıfırlaması fren kaydına dokunmuyordu, fren açık kalıyordu."""
    monkeypatch.setenv("PAPER_ARCHIVE_DIR", str(tmp_path / "archive"))
    from packages.paper import maintenance
    from packages.risk import halt
    halt.sync(_risk_input(equity=90_000, peak=100_000))
    assert halt.active_halts()
    res = maintenance.reset_state("test")
    assert res.status == "ok" and "risk_halts->cleared" in res.changes
    assert halt.active_halts() == []
    assert halt.load().events[0].cleared_by == "paper_reset"


def test_open_position_drawdown_persists_halt(fresh_env) -> None:
    """F2 — eski kod: açık pozisyon düşüşü %9'da RiskGate kapanıyordu ama fren kurulmuyordu."""
    from packages.risk import engine, halt
    from packages.risk.engine import RiskInput
    inp = RiskInput(dqs_score=100, equity_usd=100_000, peak_equity_usd=100_000,
                    daily_pnl_usd=0, open_position_count=2, mtm_equity_usd=91_000)
    halts = halt.sync(inp)
    assert [h.type for h in halts] == ["MAX_DRAWDOWN"]
    assert halts[0].evidence[0].startswith("DD(mtm) 9.0%")
    assert halt.metrics(inp)["drawdown_pct"] == pytest.approx(0.09)
    assert engine.evaluate(inp).action == "KILL_SWITCH"
    # Açık pozisyon kârı freni gevşetemez: gerçekleşmiş düşüş %9 → yine fren.
    halt.owner_reset()
    up = RiskInput(dqs_score=100, equity_usd=91_000, peak_equity_usd=100_000,
                   daily_pnl_usd=0, open_position_count=2, mtm_equity_usd=120_000)
    assert halt.drawdown(up) == (pytest.approx(0.09), "DD")


def test_open_position_loss_in_ledger_trips_halt(fresh_env) -> None:
    """F2 — defterdeki açık pozisyon zararı (%9) fren kaydını kurar; tick KILL_SWITCH frenini görünce kapatır."""
    ps = fresh_env
    state = ps.load()
    state.equity_usd = state.peak_equity_usd = 100_000.0
    pos = _position(ps, symbol="BTCUSD", price=68_000.0, size_usd=60_000)
    pos.current_price = 68_000.0 * 0.85  # -%15 × 60k = -9k açık zarar
    state.open_positions.append(pos)
    ps.save(state)
    from packages.risk import halt
    assert halt.drawdown(_state_input(ps))[0] == pytest.approx(0.09)
    assert [h.type for h in halt.sync(_state_input(ps))] == ["MAX_DRAWDOWN"]

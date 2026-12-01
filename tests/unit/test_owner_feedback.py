"""ln_feedback: owner'ın onay/ret/kenara koyma kararı ve gerekçesi sonuçla birlikte karnede."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from packages.learning import owner_feedback as fb
from packages.paper import manual_queue
from packages.paper.state import ManualReady, PaperState

T0 = datetime(2026, 11, 1, tzinfo=UTC)


def _bars(sym, tf):
    ts = [T0 + timedelta(days=i) for i in range(30)]
    return ts, [100.0 * 1.01 ** i for i in range(30)]       # hep yukarı


def _q(mid, side, day, did=None):
    return {"action": "MANUAL_READY_QUEUED", "position_id": mid, "symbol": "BTCUSD", "timeframe": "1d",
            "side": side, "reason": "owner_approval", "decision_id": did,
            "timestamp": (T0 + timedelta(days=day, hours=1)).isoformat()}


def test_summary_joins_decision_note_and_outcome():
    events = [
        _q("a", "long", 1, "dec_a"), _q("b", "short", 2), _q("c", "long", 3),
        {"action": "MANUAL_READY_APPROVED", "position_id": "pos1", "manual_id": "a", "decision_id": "dec_a",
         "symbol": "BTCUSD", "timeframe": "1d", "side": "long", "note": "trend net", "timestamp": "t1"},
        {"action": "MANUAL_READY_REJECTED", "position_id": "b", "manual_id": "b", "symbol": "BTCUSD",
         "timeframe": "1d", "side": "short", "note": "haber riski", "timestamp": "t2"},
        {"action": "MANUAL_READY_EXPIRED", "position_id": "c", "symbol": "BTCUSD", "timeframe": "1d",
         "side": "long", "timestamp": "t3"},
    ]
    out = fb.summarize(events, {"dec_a": 1.4}, _bars)
    d = out["decisions"]
    assert d["approved"] == {"n": 1, "scored": 1, "mean_net_r": 1.4, "win_share": 1.0, "fwd_scored": 1,
                             "mean_fwd_ret_pct": round((1.01 ** 5 - 1) * 100, 4), "fwd_hit_share": 1.0,
                             "fwd_up_share": 1.0, "fwd_long_share": 1.0}
    assert d["rejected"]["fwd_hit_share"] == 0.0 and d["rejected"]["mean_fwd_ret_pct"] < 0   # short, piyasa yukarı
    assert d["rejected"]["fwd_up_share"] == 1.0 and d["rejected"]["fwd_long_share"] == 0.0  # plasebo için piyasa yönü
    assert d["expired"]["n"] == 1 and out["owner_acted_share"] == round(2 / 3, 4)
    assert [n["note"] for n in out["recent_notes"]] == ["haber riski", "trend net"]


def test_untouched_queue_is_called_out():
    out = fb.summarize([_q("c", "long", 3), {"action": "MANUAL_READY_EXPIRED", "position_id": "c",
                                              "symbol": "BTCUSD", "timeframe": "1d", "side": "long"}], {}, _bars)
    assert out["owner_acted_share"] == 0.0 and "dokunmadı" in out["note"]


def test_reject_records_owner_note(monkeypatch):
    recorded = []
    monkeypatch.setattr(manual_queue.audit, "record", lambda action, **f: recorded.append((action, f)))
    ps = PaperState(equity_usd=25_000.0, peak_equity_usd=25_000.0)
    ps.manual_ready = [ManualReady(id="m1", symbol="ETHUSD", timeframe="1h", side="long",
                                   requested_at=T0.isoformat(), size_multiplier=0.35)]
    assert manual_queue.reject(ps, "m1", note="  çok   geç" + chr(10) + " giriş ")
    action, fields = recorded[-1]
    assert action == "MANUAL_READY_REJECTED" and fields["note"] == "çok geç giriş" and fields["manual_id"] == "m1"

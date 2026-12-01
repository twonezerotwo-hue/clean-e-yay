"""kh_signals — owner onaylı alt-sinyal susturma (config/signal_mutes_v1.0.yaml).

Susturulan çift karne EDGE dese bile touche_backup ağırlığı almaz; susturulmayan
çiftlerde karne kuralı (yalnız EDGE) aynen sürer. Bugünkü karneyle ağırlıklar
değişmez (karar aynı).
"""
from __future__ import annotations

from packages.scoring import tf_scoring_v2 as v2


def _card(tf: str, rows: dict[str, tuple[str, float]]) -> dict:
    return {"per_timeframe": {tf: {"signals": {
        n: {"verdict": vd, "edge_ratio": r} for n, (vd, r) in rows.items()}}}}


def test_owner_mute_list_is_the_approved_four():
    m = v2.muted_signals()
    assert m["15m"] == {"bollinger_fade"}
    assert m["1h"] == {"candle_rejection", "fib_retracement"}
    assert m["1d"] == {"volume_thrust"}
    # Yürüyen testi geçemeyen 1d mum reddi susturulmadı.
    assert "candle_rejection" not in m["1d"]
    cfg = v2.mutes_config()
    assert cfg["approved_by"] == "owner" and cfg["approved_at"] == "2026-12-01"


def test_muted_pair_gets_no_weight_even_if_edge():
    card = _card("1d", {"volume_thrust": ("EDGE", 0.4), "rsi_extreme": ("EDGE", 0.137)})
    assert v2.signal_weights(card, "1d") == {"rsi_extreme": 0.137}


def test_unmuted_pair_keeps_scorecard_rule():
    card = _card("1d", {"candle_rejection": ("EDGE", 0.2)})
    assert v2.signal_weights(card, "1d") == {"candle_rejection": 0.2}
    card = _card("1d", {"candle_rejection": ("INVERSE", -0.12)})
    assert v2.signal_weights(card, "1d") == {}


def test_todays_scorecard_weights_unchanged():
    """27 Kasım karnesinin DIRECTION TF'leri: susturma öncesi ve sonrası aynı ağırlık."""
    card = {"per_timeframe": {
        "4h": {"signals": {"vwap_fade": {"verdict": "EDGE", "edge_ratio": 0.452},
                           "rsi_extreme": {"verdict": "INVERSE", "edge_ratio": -0.176},
                           "candle_rejection": {"verdict": "FLAT", "edge_ratio": -0.083}}},
        "1d": {"signals": {"rsi_extreme": {"verdict": "EDGE", "edge_ratio": 0.137},
                           "candle_rejection": {"verdict": "INVERSE", "edge_ratio": -0.123},
                           "volume_thrust": {"verdict": "INVERSE", "edge_ratio": -0.226}}},
    }}
    assert v2.signal_weights(card, "4h") == {"vwap_fade": 0.452}
    assert v2.signal_weights(card, "1d") == {"rsi_extreme": 0.137}


def test_missing_mute_file_only_restricts(tmp_path, monkeypatch):
    """Dosya yoksa susturma yok ama karne kuralı sürer (yeni oy doğmaz)."""
    monkeypatch.setattr(v2, "MUTES_FILE", tmp_path / "yok.yaml")
    monkeypatch.setattr(v2, "_mutes_cache", None)
    assert v2.muted_signals() == {}
    card = _card("1d", {"volume_thrust": ("INVERSE", -0.2)})
    assert v2.signal_weights(card, "1d") == {}


def test_endpoint_reports_mutes(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from apps.api.main import app
    from packages.learning import subsignal_scorecard as ss

    monkeypatch.setattr(ss, "_ART", str(tmp_path / "yok.json"))
    body = TestClient(app).get("/api/v1/learning/subsignal-scorecard").json()
    assert body["muted"]["1h"] == ["candle_rejection", "fib_retracement"]
    assert body["muted_approved_at"] == "2026-12-01"

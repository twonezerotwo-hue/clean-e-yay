"""op_obs: gözlem panosu — alarm geçmişi ve doğruluğu, açıklama yakalama, tek uç."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from packages.ops import alerts, observability

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def test_alert_episodes_are_recorded_and_scored(monkeypatch, tmp_path):
    monkeypatch.setenv("OPS_ALERTS_STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setenv("NOTIFICATIONS_PATH", str(tmp_path / "notifs.json"))
    monkeypatch.setenv("NOTIFY_QUIET_HOURS", "off")
    found = {"tick_slow": {"priority": "high", "title": "Tick yavaşladı", "body": "x"}}
    monkeypatch.setattr(alerts, "collect", lambda now=None: dict(found))
    alerts.evaluate(NOW)                                  # açıldı
    found.clear()
    alerts.evaluate(NOW + timedelta(minutes=5))           # 5 dk sonra düzeldi → çırpınma
    rows = [json.loads(x) for x in observability.history_path().read_text(encoding="utf-8").splitlines()]
    assert [r["event"] for r in rows] == ["raised", "resolved"] and rows[1]["duration_sec"] == 300
    acc = observability.alert_accuracy(NOW + timedelta(hours=1))
    assert acc["episodes"] == 1 and acc["flapping_share"] == 1.0
    assert acc["by_key"]["tick_slow"]["mean_duration_min"] == 5.0


def test_release_capture_and_detection_lag(monkeypatch):
    from packages.learning import event_outcomes

    rel = NOW - timedelta(days=2)
    events = {
        "a": {"release_ts": rel.isoformat(), "importance": "high",
              "outcome": {"direction": "low", "headlines": [{"ts": (rel + timedelta(minutes=12)).isoformat()}]}},
        "b": {"release_ts": rel.isoformat(), "importance": "high", "outcome": {}},
        "c": {"release_ts": (NOW - timedelta(days=60)).isoformat(), "importance": "high", "outcome": {}},
    }
    monkeypatch.setattr(event_outcomes, "_load", lambda: {"events": events})
    out = observability.release_capture(NOW)
    assert out["released"] == 2 and out["captured"] == 1 and out["capture_share"] == 0.5
    assert out["median_detection_min"] == 12.0


def test_report_endpoint_shape():
    from fastapi.testclient import TestClient

    from apps.api.main import create_app

    body = TestClient(create_app()).get("/api/v1/system/observability").json()
    assert {"tick", "providers", "quota", "streams", "learning", "alerts", "releases"} <= set(body)

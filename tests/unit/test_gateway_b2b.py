"""sv_gateway + sv_billing + ui_b2b: kiracı anahtarı (yalnız özet saklanır), kapsam, oran sınırı,
günlük kota, kullanım ölçümü, lisans kapısı ve sahip yönetim uçları."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from packages.gateway import content, metering, tenants


@pytest.fixture
def client(monkeypatch):
    from apps.api.main import app

    monkeypatch.delenv("API_AUTH_TOKEN", raising=False)
    tenants.reset_rate()
    return TestClient(app)


def _publish(monkeypatch, symbols=("BTCUSD",)):
    from packages.decision import tick_artifact

    decisions = [SimpleNamespace(symbol=s, timeframe="1d", action="open_long", confidence=0.61,
                                 consensus=SimpleNamespace(direction="bullish", score=63.456)) for s in symbols]
    monkeypatch.setattr(tick_artifact, "latest", lambda: tick_artifact.TickMatrix(
        snapshot_id="s1", symbols=tuple(symbols), regime=None, risk=None, decisions=tuple(decisions)))
    snap = SimpleNamespace(technicals_by_tf={s: {"1d": SimpleNamespace(source="kraken_spot")} for s in symbols})
    import packages.data.ingestion.pipeline as pipeline
    monkeypatch.setattr(pipeline, "get_cached_snapshot", lambda *a, **k: snap)


def test_key_stored_only_as_hash_and_revocable():
    row, key = tenants.create("Acme", "embed")
    raw = tenants.path().read_text(encoding="utf-8")
    assert key.startswith("ey_") and key not in raw and "key_sha256" not in row
    assert tenants.authenticate(key)["id"] == row["id"]
    assert tenants.authenticate("ey_wrong") is None and tenants.authenticate(None) is None
    assert tenants.revoke(row["id"])["active"] is False
    assert tenants.authenticate(key) is None
    with pytest.raises(ValueError):
        tenants.create("X", "gold")


def test_signals_need_key_scope_and_license(client, monkeypatch):
    _publish(monkeypatch)
    assert client.get("/api/b2b/v1/signals").status_code == 401
    _, key = tenants.create("Widget", "embed")
    body = client.get("/api/b2b/v1/signals", headers={"x-api-key": key}).json()
    assert body["signals"] == [{"symbol": "BTCUSD", "timeframe": "1d", "source": "kraken", "status": "license_pending",
                                "reason": content.TEXT["tr"]["license"]}]
    assert "price" not in json.dumps(body)
    assert client.get("/api/b2b/v1/evidence", headers={"x-api-key": key}).status_code == 403   # plan kapsamı
    from packages.ops import licenses
    monkeypatch.setattr(licenses, "display_allowed", lambda f, audience="owner": f == "kraken")
    body = client.get("/api/b2b/v1/signals?lang=en", headers={"x-api-key": key}).json()
    sig = body["signals"][0]
    assert sig["status"] == "ok" and sig["direction_label"] == "bullish" and sig["score"] == 63.46
    assert sig["action_label"] == "long candidate" and body["delivered"] == 1


def test_rate_limit_quota_and_metering(client, monkeypatch):
    _publish(monkeypatch)
    row, key = tenants.create("Small", "embed")
    monkeypatch.setattr(tenants, "plans", lambda: {"embed": {"rate_per_min": 2, "daily_calls": 3, "scopes": ["signals"]}})
    h = {"x-api-key": key}
    assert [client.get("/api/b2b/v1/signals", headers=h).status_code for _ in range(3)] == [200, 200, 429]
    tenants.reset_rate()
    assert client.get("/api/b2b/v1/signals", headers=h).status_code == 200
    assert client.get("/api/b2b/v1/signals", headers=h).status_code == 429          # günlük kota 3
    usage = client.get("/api/b2b/v1/usage", headers=h).json()
    assert usage["calls_today"] == 3 and usage["tenants"][row["id"]]["by_endpoint"] == {"signals": 3}
    assert metering.usage()["tenants"][row["id"]]["calls"] == 3


def test_owner_admin_endpoints(client):
    created = client.post("/api/v1/gateway/tenants", json={"name": "Bank", "plan": "pro"}).json()
    assert created["api_key"].startswith("ey_") and created["tenant"]["plan"] == "pro"
    listing = client.get("/api/v1/gateway/tenants").json()
    assert [t["name"] for t in listing["tenants"]] == ["Bank"] and "key_sha256" not in json.dumps(listing)
    assert set(listing["plans"]) == {"embed", "basic", "pro"}
    assert client.post("/api/v1/gateway/tenants", json={"name": "x", "plan": "nope"}).status_code == 422
    tid = created["tenant"]["id"]
    assert client.post(f"/api/v1/gateway/tenants/{tid}/revoke").json()["tenant"]["active"] is False
    assert client.post("/api/v1/gateway/tenants/t_yok/revoke").status_code == 404


def test_owner_writes_need_token_when_configured(client, monkeypatch):
    monkeypatch.setenv("API_AUTH_TOKEN", "s3cret")
    assert client.post("/api/v1/gateway/tenants", json={"name": "Bank", "plan": "pro"}).status_code == 401
    ok = client.post("/api/v1/gateway/tenants", json={"name": "Bank", "plan": "pro"},
                     headers={"Authorization": "Bearer s3cret"})
    assert ok.status_code == 200


def test_fetcher_mapping():
    assert content.fetcher_of("kraken_spot") == "kraken"
    assert content.fetcher_of("resampled:1h", "yfinance") == "yfinance"
    assert content.fetcher_of(None) is None

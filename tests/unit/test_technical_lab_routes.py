"""T5 (grup 8): teknik laboratuvar uçları (79) — yanıt şekli, boş veri ve bilinmeyen sembol.
Uçlar salt okur; bar kaynağı sahte barlarla değiştirilir."""
from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from packages.data.types import OHLCVBar

_PER_TF_ROUTES = ("elliott", "zones", "volume", "vwap", "liquidity-sweep", "exhaustion",
                  "location-score", "trigger")


def _bars(symbol: str, timeframe: str, n: int = 160) -> list[OHLCVBar]:
    step = {"15m": timedelta(minutes=15), "1h": timedelta(hours=1), "4h": timedelta(hours=4)}.get(
        timeframe, timedelta(days=1))
    out = []
    for i in range(n):
        c = 100.0 + 6.0 * math.sin(i / 4.0) + 0.05 * i
        out.append(OHLCVBar(symbol=symbol, timeframe=timeframe if timeframe in ("15m", "1h", "4h", "1d", "1w") else "1d",
                            ts=datetime(2026, 6, 1, tzinfo=UTC) + step * i, open=c - 0.3, high=c + 0.8,
                            low=c - 0.8, close=c, volume=1000 + 10 * i))
    return out


@pytest.fixture
def client(monkeypatch):
    from apps.api.main import app
    from apps.api.routers import technical
    from packages.data.providers import ohlcv

    def fake_get_bars(symbol, timeframe="1d"):
        return [] if symbol.upper() == "NOPE" else _bars(symbol.upper(), timeframe)

    monkeypatch.setattr(technical.ohlcv, "get_bars", fake_get_bars)
    monkeypatch.setattr(ohlcv, "get_bars", fake_get_bars)
    return TestClient(app)


@pytest.mark.parametrize("route", _PER_TF_ROUTES)
def test_per_timeframe_routes_return_analysis(client, route):
    r = client.get(f"/api/v1/technical/{route}/BTCUSD", params={"timeframe": "1d"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert isinstance(body, dict) and body


@pytest.mark.parametrize("route", _PER_TF_ROUTES)
def test_per_timeframe_routes_handle_missing_bars(client, route):
    r = client.get(f"/api/v1/technical/{route}/NOPE", params={"timeframe": "4h"})
    assert r.status_code == 200, r.text
    assert isinstance(r.json(), dict)


def test_chart_route_shape_and_limit(client):
    r = client.get("/api/v1/technical/chart/btcusd", params={"timeframe": "1h", "limit": 50})
    assert r.status_code == 200
    body = r.json()
    assert body["symbol"] == "BTCUSD" and body["timeframe"] == "1h" and body["bars_used"] == 50
    assert body["last_price"] is not None


def test_chart_route_unknown_timeframe_falls_back_to_1d_and_empty_symbol(client):
    r = client.get("/api/v1/technical/chart/NOPE", params={"timeframe": "7m"})
    assert r.status_code == 200
    body = r.json()
    assert body["timeframe"] == "1d" and body["bars_used"] == 0 and body["last_price"] is None


def test_chart_route_rejects_out_of_range_limit(client):
    assert client.get("/api/v1/technical/chart/BTCUSD", params={"limit": 5}).status_code == 422


def test_insight_route(client):
    r = client.get("/api/v1/technical/insight/BTCUSD")
    assert r.status_code == 200
    assert isinstance(r.json(), dict)


def test_agent_matrix_is_observe_only(client):
    r = client.get("/api/v1/technical/agent-matrix")
    assert r.status_code == 200
    body = r.json()
    assert body["source"] == "agent_shadow" and body["execution_authority"] == "observe_only"
    assert "snapshot_id" in body


def test_analysis_asset_route(client):
    r = client.get("/api/v1/analysis/asset/BTCUSD")
    assert r.status_code == 200
    assert isinstance(r.json(), dict)

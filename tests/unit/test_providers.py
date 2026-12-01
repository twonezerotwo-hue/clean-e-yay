"""G1.1 — runtime mock-yasağı politikası testleri.

- Runtime'da live başarısız → DATA_UNAVAILABLE (mock dönmez).
- FRED_API_KEY yoksa → quote None / DATA_UNAVAILABLE.
- Test fixture (TEST_USE_MOCK=true) hâlâ mock quote döner ama
  verified=False, status="MOCK".
- /data/snapshot crash etmez, sahte fiyat üretmez.
"""
from __future__ import annotations

import pytest


@pytest.fixture
def runtime(monkeypatch):
    """Test mock fixture'ını kapat; live-only runtime simüle et."""
    monkeypatch.delenv("TEST_USE_MOCK", raising=False)
    monkeypatch.delenv("PRICE_USE_MOCK", raising=False)
    from packages.data.providers import price
    price.reset_provider_status()
    return price


def _kill_live_providers(monkeypatch, price_mod) -> None:
    monkeypatch.setattr(price_mod.coingecko, "get_quote", lambda s: None)
    monkeypatch.setattr(price_mod.yfinance, "get_quote", lambda s: None)
    monkeypatch.setattr(price_mod.fred, "get_quote", lambda s: None)
    monkeypatch.setattr(price_mod.twelvedata, "get_quote", lambda s: None)
    monkeypatch.setattr(price_mod.alphavantage, "get_quote", lambda s: None)
    monkeypatch.setattr(price_mod.finnhub, "get_quote", lambda s: None)


def test_test_mode_returns_mock_with_mock_status() -> None:
    from packages.data.providers import price
    q = price.get_quote("BTCUSD")
    assert q.source == "mock"
    assert q.status == "MOCK"
    assert q.verified is False
    assert q.price is not None and q.price > 0


def test_runtime_live_failure_returns_data_unavailable(runtime, monkeypatch) -> None:
    _kill_live_providers(monkeypatch, runtime)
    q = runtime.get_quote("BTCUSD")
    assert q.price is None
    assert q.verified is False
    assert q.status == "DATA_UNAVAILABLE"
    assert q.source == "coingecko"
    assert q.error

    status = runtime.get_provider_status()
    assert status["coingecko"]["status"] == "degraded"
    # Mock dağıtılmadı.
    assert status["mock"]["calls"] == 0


def test_runtime_unmapped_symbol_returns_data_unavailable(runtime) -> None:
    q = runtime.get_quote("UNKNOWN_X")
    assert q.price is None
    assert q.status == "DATA_UNAVAILABLE"
    assert q.verified is False
    assert q.error
    # Evren dışı sembol sağlayıcı hatası sayılmaz: hiçbir satır bozulmaz.
    assert all(row["status"] != "degraded" for row in runtime.get_provider_status().values())


def test_candidate_assets_share_price_and_ohlcv_source_mapping() -> None:
    from packages.data.providers import price
    from packages.data.providers.ohlcv import yfinance as ohlcv_yfinance

    # Discovery adayının panelde görünür olup paper ön-kontrolünde kaybolmaması
    # için spot fiyat ve teknik bar aynı sembolü kapsamalıdır.
    candidates = ("CVX", "NATGAS", "SUGAR", "WTI", "COPPER", "XLE", "XLK", "XLV", "XLP")
    assert all(symbol in price.yfinance.SUPPORTED for symbol in candidates)
    assert all(symbol in ohlcv_yfinance.SUPPORTED for symbol in candidates)


def test_fred_missing_api_key_yields_none(monkeypatch) -> None:
    monkeypatch.delenv("FRED_API_KEY", raising=False)
    from packages.data.providers.price import fred
    assert fred.get_quote("US10Y") is None


def test_fred_via_orchestrator_explains_missing_key(runtime, monkeypatch) -> None:
    monkeypatch.delenv("FRED_API_KEY", raising=False)
    q = runtime.get_quote("US10Y")
    assert q.price is None
    assert q.status == "DATA_UNAVAILABLE"
    assert q.error and "FRED_API_KEY" in q.error


def test_dqs_blocked_when_all_prices_none(runtime, monkeypatch) -> None:
    _kill_live_providers(monkeypatch, runtime)
    from packages.data.ingestion import pipeline as pl
    pl._CACHE.clear()
    snap = pl.build_snapshot(["BTCUSD", "ETHUSD", "XAUUSD"])
    assert snap.quality.status == "BLOCKED"
    assert snap.quality.score < 40
    assert all(p.price is None for p in snap.prices)


def test_data_snapshot_endpoint_runtime_blocked(runtime, monkeypatch) -> None:
    _kill_live_providers(monkeypatch, runtime)
    from packages.data.ingestion import pipeline as pl
    pl._CACHE.clear()

    from fastapi.testclient import TestClient
    from apps.api.main import app

    client = TestClient(app)
    r = client.get("/api/v1/data/snapshot")
    assert r.status_code == 200
    body = r.json()
    assert body["dqs"]["status"] == "BLOCKED"
    assert all(p["price"] is None for p in body["prices"])
    assert body["mode"]["mock_mode"] is False
    assert body["mode"]["mock_warning"] is False


def test_paper_tick_no_open_when_data_unavailable(
    runtime, monkeypatch, tmp_path
) -> None:
    _kill_live_providers(monkeypatch, runtime)
    monkeypatch.setenv("PAPER_STATE_PATH", str(tmp_path / "blocked.json"))
    import importlib
    from packages.paper import state as st
    importlib.reload(st)

    from packages.data.ingestion import pipeline as pl
    pl._CACHE.clear()

    # T1 — tek tick yolu worker (POST /paper-trading/tick kaldırıldı). run_once
    # istisnayı yutar (FAILED heartbeat) — sessiz çökme yeşil görünmesin.
    import asyncio

    from apps.tick_worker import main as tick_worker
    from packages.ops import heartbeat

    asyncio.run(tick_worker.run_once())
    assert heartbeat.load("tick_worker")["status"] != "FAILED"
    assert st.load().open_positions == []  # veri yokken pozisyon açılmadı


def test_data_snapshot_endpoint_test_mode() -> None:
    from packages.data.ingestion import pipeline as pl
    pl._CACHE.clear()

    from fastapi.testclient import TestClient
    from apps.api.main import app

    client = TestClient(app)
    r = client.get("/api/v1/data/snapshot")
    assert r.status_code == 200
    body = r.json()
    assert body["mode"]["mock_mode"] is True
    assert body["mode"]["test_mock"] is True
    assert body["mode"]["mock_warning"] is False
    assert any(p["status"] == "MOCK" for p in body["prices"])


def test_runtime_explicit_mock_sets_banner(monkeypatch) -> None:
    monkeypatch.delenv("TEST_USE_MOCK", raising=False)
    monkeypatch.setenv("PRICE_USE_MOCK", "true")
    from packages.data.providers import price
    price.reset_provider_status()

    from packages.data.ingestion import pipeline as pl
    pl._CACHE.clear()

    from fastapi.testclient import TestClient
    from apps.api.main import app

    client = TestClient(app)
    r = client.get("/api/v1/data/snapshot")
    assert r.status_code == 200
    body = r.json()
    assert body["mode"]["mock_mode"] is True
    assert body["mode"]["mock_warning"] is True
    assert any("MOCK MODE" in w for w in body["warnings"])


def test_price_and_bar_yahoo_tables_are_one_object() -> None:
    from packages.data.providers.ohlcv import yfinance as ohlcv_yfinance
    from packages.data.providers.price import yfinance as price_yfinance

    assert price_yfinance._SYMBOL_MAP is ohlcv_yfinance._SYMBOL_MAP


def test_yahoo_parser_drops_inconsistent_candles() -> None:
    from packages.data.providers.ohlcv import yfinance as ohlcv_yfinance

    result = {
        "timestamp": [1_700_000_000, 1_700_003_600, 1_700_007_200],
        "indicators": {"quote": [{
            "open": [10.0, 10.0, 10.0], "high": [11.0, 9.5, 11.0],
            "low": [9.0, 9.0, 10.5], "close": [10.5, 10.2, 10.6], "volume": [1, 1, 1],
        }]},
    }
    bars = ohlcv_yfinance._parse_bars(result, "XLRE", "1d")
    assert [b.close for b in bars] == [10.5]  # tepe < kapanış ve dip > açılış olanlar atıldı


def test_derived_4h_bars_reach_the_disk_cache(tmp_path, monkeypatch) -> None:
    """Kripto dışı 4h 1h'den türetilir; disk okuyucuları (kapanış/yapısal stop) bulsun."""
    from datetime import UTC, datetime, timedelta

    from packages.data.providers import ohlcv
    from packages.data.providers.ohlcv import cache
    from packages.data.types import OHLCVBar

    monkeypatch.setenv("OHLCV_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("TEST_USE_MOCK", "false")
    start = datetime(2026, 11, 2, 0, tzinfo=UTC)
    hourly = [OHLCVBar(symbol="XAUUSD", timeframe="1h", ts=start + timedelta(hours=i), open=100 + i,
                       high=101 + i, low=99 + i, close=100.5 + i, volume=1.0, source="yfinance", verified=True)
              for i in range(48)]
    monkeypatch.setattr(ohlcv, "_native_bars", lambda symbol, tf: hourly if tf == "1h" else [])
    bars = ohlcv.get_bars("XAUUSD", "4h")
    cached = cache.load("XAUUSD", "4h")
    assert bars and cached is not None
    assert [b.close for b in cached.bars] == [b.close for b in bars]
    assert all(b.source == "resampled:1h" for b in cached.bars)

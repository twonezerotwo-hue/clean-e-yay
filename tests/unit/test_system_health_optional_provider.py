"""Opsiyonel sağlayıcı (options_deribit) API sağlığını degraded yapmaz (29 Kasım 2026)."""
from __future__ import annotations

from packages.ops import system_health


def test_options_deribit_is_observational_in_api_health():
    out = system_health._provider_summary({"options_deribit": {"status": "degraded"}, "yahoo": {"status": "ok"}})
    assert out["degraded_count"] == 0
    assert out["observational_degraded_sources"] == ["options_deribit"]


def test_tick_and_api_agree_on_optional_providers():
    from apps.tick_worker.main import OPTIONAL_PROVIDERS

    for name in ("options_deribit", "macro_bls", "calendar_web"):
        assert name in OPTIONAL_PROVIDERS
        out = system_health._provider_summary({name: {"status": "down"}})
        assert out["degraded_count"] == 0, name

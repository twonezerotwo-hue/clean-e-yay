"""op_license: kaynak kaydındaki her fetcher'ın lisans özeti var."""
from __future__ import annotations

from packages.ops import licenses


def test_every_registered_fetcher_has_a_license_row():
    assert licenses.missing() == []


def test_license_rows_use_known_values():
    for name, row in licenses.load().items():
        assert row.get("provider"), name
        assert isinstance(row.get("personal_use"), bool), name
        for key in ("commercial_use", "third_party_display", "redistribution"):
            assert row.get(key) in licenses.VALUES, (name, key, row.get(key))


def test_third_party_display_only_when_explicitly_allowed():
    assert licenses.display_allowed("yfinance", "owner") is True
    assert licenses.display_allowed("yfinance", "third_party") is False
    assert licenses.display_allowed("bls_public_api", "third_party") is True
    assert licenses.display_allowed("volatility", "third_party") is False
    assert licenses.display_allowed("unknown_source", "owner") is False

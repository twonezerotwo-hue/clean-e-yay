"""op_secrets: anahtar envanteri — tanımlı mı, parmak izi, döndürme kaydı; değer asla yazılmaz."""
from __future__ import annotations

import json
from datetime import UTC, datetime

from packages.ops import secrets


def test_inventory_and_rotation_never_store_values(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRET_ROTATIONS_PATH", str(tmp_path / "rot.json"))
    for name in secrets.names():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test-value-1")
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    st = secrets.status(t0)
    assert st["set"] == 1 and st["secrets"]["GROQ_API_KEY"]["set"] is True
    assert st["secrets"]["BENZINGA_API_KEY"] == {"set": False, "fingerprint": None, "first_seen": None,
                                                 "last_rotated": None, "rotations": 0}
    assert st["secrets"]["GROQ_API_KEY"]["fingerprint"] == secrets.fingerprint("gsk-test-value-1")
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test-value-2")             # anahtar döndürüldü
    st = secrets.status(datetime(2026, 12, 2, tzinfo=UTC))
    assert st["secrets"]["GROQ_API_KEY"]["rotations"] == 1
    assert st["secrets"]["GROQ_API_KEY"]["last_rotated"].startswith("2026-12-02")
    assert secrets.status()["secrets"]["GROQ_API_KEY"]["rotations"] == 1  # aynı değer: yeni kayıt yok
    raw = (tmp_path / "rot.json").read_text(encoding="utf-8") + json.dumps(st)
    assert "gsk-test-value" not in raw                                  # değer hiçbir yerde yok


def test_registry_snapshot_carries_no_secret_values(tmp_path, monkeypatch):
    from packages.ops import registry

    monkeypatch.setenv("SECRET_ROTATIONS_PATH", str(tmp_path / "rot.json"))
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-secret-xyz")
    snap = registry.snapshot()
    assert snap["secrets"]["secrets"]["TAVILY_API_KEY"]["set"] is True
    assert "tvly-secret-xyz" not in json.dumps(snap, default=str)

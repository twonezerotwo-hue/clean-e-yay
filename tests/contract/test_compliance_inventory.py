"""op_compliance: saklama envanteri koddaki varsayılanlarla aynı; kapsam Iron Law'larla uyumlu."""
from __future__ import annotations

import yaml

from packages.data.registry.loader import CONFIG_DIR
from packages.ops.env_registry import REGISTRY

INV = yaml.safe_load((CONFIG_DIR / "compliance_v1.0.yaml").read_text(encoding="utf-8"))


def test_scope_matches_iron_laws():
    sc = INV["scope"]
    assert sc["real_orders"] is False and sc["personal_advice"] is False


def test_retention_defaults_match_code(monkeypatch):
    from packages import notifications
    from packages.data import snapshot_store
    from packages.decision import record
    from packages.ops import backup
    from packages.paper import audit

    for name in ("DECISION_RECORD_RETENTION_DAYS", "BACKUP_RETENTION_DAYS", "SNAPSHOT_STORE_MAX"):
        monkeypatch.delenv(name, raising=False)
    ret = INV["retention"]
    assert ret["decision_record"]["code_default"] == record._retention_days()
    assert ret["backups"]["code_default"] == backup._retention_days()
    assert ret["snapshots"]["code_default"] == snapshot_store.DEFAULT_MAX_SNAPSHOTS
    assert ret["notifications"]["code_default"] == notifications.MAX_NOTIFICATIONS
    assert ret["paper_audit"]["code_default"] == audit.DEFAULT_MAX_BYTES
    from packages.events import log as event_log

    assert ret["event_log"]["code_default"] == event_log.MAX_BYTES
    from packages.data.providers import fundamentals

    assert ret["fund_events"]["code_default"] == fundamentals.EVENTS_MAX_BYTES
    for row in ret.values():
        assert row["env"] is None or row["env"] in REGISTRY


def test_disclaimers_in_both_languages():
    assert "tavsiyesi değildir" in INV["disclaimers"]["tr"] and "not investment advice" in INV["disclaimers"]["en"]

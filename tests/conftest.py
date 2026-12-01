"""Tüm testler için ortak yalıtım: kalıcı olay günlüğü (dp_bus) ve zaman serisi deposu
(st_ts) her testte geçici klasöre yazar; testler canlı data/runtime'a dokunmaz."""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolated_event_log(tmp_path, monkeypatch):
    monkeypatch.setenv("EVENT_LOG_PATH", str(tmp_path / "event_log.jsonl"))
    monkeypatch.setenv("EVENT_OFFSETS_PATH", str(tmp_path / "event_offsets.json"))
    # Zaman serisi deposu (st_ts) da her testte geçici klasörde; test kendi dizinini verebilir.
    monkeypatch.setenv("BAR_HISTORY_DIR", str(tmp_path / "bar_history"))
    # Yeni veri kaynakları (src_alt, src_ref, src_fund) da geçici klasöre yazar.
    for name, file in (("ALT_DATA_PATH", "alt_data.json"), ("REFERENCE_DATA_PATH", "reference_data.json"),
                       ("FUNDAMENTALS_PATH", "fundamentals.json"), ("FUND_EVENTS_PATH", "fund_events.jsonl"),
                       ("OPS_ALERT_HISTORY_PATH", "ops_alert_history.jsonl"),
                       ("AGENT_EVAL_LOG_PATH", "agent_eval_log.jsonl"),
                       ("PUSH_SUBSCRIPTIONS_PATH", "push_subscriptions.json"), ("VAPID_KEY_PATH", "vapid.pem"),
                       ("MFA_PATH", "mfa.json"), ("SECRETS_VAULT_PATH", "secrets_vault.json"),
                       ("LIVE_REPLAY_PATH", "live_replay.json"),
                       ("NEWS_AGENT_LABELS_PATH", "news_agent_labels.jsonl"), ("RISK_AUDIT_PATH", "risk_audit.json"),
                       ("PROVIDER_CONNECTOR_PATH", "provider_connector.json"),
                       ("AGENT_RUNS_PATH", "agent_runs.jsonl"), ("CHART_REVIEWS_PATH", "chart_reviews.jsonl"),
                       ("NEWS_LABEL_RACE_PATH", "news_label_race.json"), ("TICK_TRIGGER_PATH", "tick_trigger.json"),
                       ("FILING_SUMMARIES_PATH", "filing_summaries.json"),
                       ("MACRO_SURPRISE_HISTORY_PATH", "macro_surprise_history.jsonl"),
                       ("GATEWAY_TENANTS_PATH", "gateway_tenants.json"), ("GATEWAY_USAGE_PATH", "gateway_usage.json")):
        monkeypatch.setenv(name, str(tmp_path / file))
    # Testler yeni kaynaklar için ağa çıkmaz (test modu açılmamış testlerde de); kendi
    # testleri sahte yanıtla izni açar.
    from packages.data.providers import alt, fundamentals, reference, sources_common

    for mod in (sources_common, alt, reference, fundamentals):
        monkeypatch.setattr(mod, "network_allowed", lambda: False)
    # Tek bağlayıcı (dp_connect): devre kesici durumu testler arasında taşınmaz.
    from packages.data.providers import connector

    monkeypatch.setenv("PROVIDER_RETRY_DELAY_SEC", "0")
    connector.reset()
    yield
    connector.reset()
    from packages.data import timeseries

    timeseries.close_all()

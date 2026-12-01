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
                       ("FUNDAMENTALS_PATH", "fundamentals.json"), ("FUND_EVENTS_PATH", "fund_events.jsonl")):
        monkeypatch.setenv(name, str(tmp_path / file))
    yield
    from packages.data import timeseries

    timeseries.close_all()

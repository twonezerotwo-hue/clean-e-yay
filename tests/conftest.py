"""Tüm testler için ortak yalıtım: kalıcı olay günlüğü (dp_bus) her testte geçici klasöre
yazar; testler canlı ``data/runtime/event_log.jsonl``'a olay eklemez."""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolated_event_log(tmp_path, monkeypatch):
    monkeypatch.setenv("EVENT_LOG_PATH", str(tmp_path / "event_log.jsonl"))
    monkeypatch.setenv("EVENT_OFFSETS_PATH", str(tmp_path / "event_offsets.json"))

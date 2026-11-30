"""dp_bus: kalıcı olay günlüğü — kimlik, tekilleştirme, tür süzgeci, kaldığı yerden devam."""
from __future__ import annotations

import asyncio

import pytest

from packages.events import EventBus
from packages.events import log as event_log


def test_ids_increase_and_keys_dedupe():
    a = event_log.append("tick.complete", {"n": 1})
    b = event_log.append("position.opened", {"id": "p1"}, key="position.opened:p1")
    assert a and b and b["id"] > a["id"]
    assert event_log.append("position.opened", {"id": "p1"}, key="position.opened:p1") is None
    # Süreç yeniden başlasa da (hafıza sıfır) anahtar günlükten hatırlanır.
    event_log._STATE.update(path=None, last_id=0, size=None)
    assert event_log.append("position.opened", {"id": "p1"}, key="position.opened:p1") is None
    c = event_log.append("tick.complete", {"n": 2})
    assert c["id"] > b["id"]


def test_read_since_filters_types_and_order():
    first = event_log.append("tick.complete", {})
    event_log.append("notification.new", {"id": "n1"})
    event_log.append("position.closed", {"id": "p1"})
    rows = event_log.read_since(first["id"], types=["position.closed", "notification.new"])
    assert [r["type"] for r in rows] == ["notification.new", "position.closed"]
    assert event_log.read_since(rows[-1]["id"]) == []


def test_consume_resumes_after_crash():
    for i in range(3):
        event_log.append("tick.complete", {"n": i})
    seen: list[int] = []

    def flaky(row):
        if row["payload"]["n"] == 1 and not seen.count(-1):
            seen.append(-1)
            raise RuntimeError("çökme")
        seen.append(row["payload"]["n"])

    with pytest.raises(RuntimeError):
        event_log.consume("worker", flaky)
    assert seen == [0, -1]                       # ilk olay işlendi, ikincide çöktü
    assert event_log.consume("worker", flaky) == 2
    assert seen == [0, -1, 1, 2]                 # kaldığı yerden; ilk olay tekrar gelmedi
    assert event_log.consume("worker", flaky) == 0


def test_bus_publish_persists_and_skips_duplicates():
    bus = EventBus()
    bus.publish("position.closed", {"id": "p9"}, key="position.closed:p9")
    bus.publish("position.closed", {"id": "p9"}, key="position.closed:p9")
    rows = event_log.read_since(0, types=["position.closed"])
    assert len(rows) == 1 and rows[0]["payload"]["id"] == "p9"


def test_sse_replays_missed_events_with_type_filter():
    from apps.api.routers import stream

    before = event_log.append("tick.complete", {})
    event_log.append("tick.complete", {})
    closed = event_log.append("position.closed", {"id": "p2"})

    class _Req:
        headers = {"last-event-id": str(before["id"])}
        query_params = {"types": "position.closed"}

        async def is_disconnected(self):
            return True

    async def run():
        return [frame async for frame in stream._event_stream(_Req())]

    frames = asyncio.run(run())
    assert frames[0].startswith("event: hello")
    assert frames[1:] == [f'id: {closed["id"]}\nevent: position.closed\ndata: {{"id": "p2"}}\n\n']

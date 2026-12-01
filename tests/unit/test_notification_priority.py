"""ag_notify: tekrar birleştirme, önem sırası, sessiz saat özeti."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

import packages.notifications as notif

DAY = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)      # İstanbul 15:00
NIGHT = datetime(2026, 11, 30, 23, 0, tzinfo=UTC)    # İstanbul 02:00
MORNING = datetime(2026, 12, 1, 5, 0, tzinfo=UTC)    # İstanbul 08:00


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(notif, "NOTIFICATIONS_PATH", tmp_path / "n.jsonl")
    monkeypatch.setenv("NOTIFICATIONS_HELD_PATH", str(tmp_path / "held.jsonl"))
    monkeypatch.delenv("NOTIFY_QUIET_HOURS", raising=False)
    published: list[str] = []
    monkeypatch.setattr(notif, "_publish", lambda n: published.append(n.id))
    return published


def _n(title, priority="medium", at=DAY, **kw):
    return notif.Notification(id=notif.make_id(title), ts=at.isoformat(), type="ops_alert",
                              priority=priority, title=title, body_short="b", body_long="", **kw)


def test_repeat_merges_into_one_row_and_keeps_id(store):
    first = _n("Kota doldu")
    notif.append_many([first], now=DAY)
    notif.append_many([_n("Kota doldu", at=DAY + timedelta(minutes=20))], now=DAY)
    notif.append_many([_n("Başka", at=DAY + timedelta(minutes=21))], now=DAY)
    notif.append_many([_n("Kota doldu", at=DAY + timedelta(minutes=30))], now=DAY)
    rows = notif.list_recent(10)
    assert [r.title for r in rows] == ["Kota doldu", "Başka"]
    assert rows[0].id == first.id and rows[0].repeats == 2
    assert store == [first.id, rows[1].id]          # tekrar yeniden yayılmaz
    # 60 dakikadan eski ya da okunmuş tekrar yeni satır açar
    notif.append_many([_n("Kota doldu", at=DAY + timedelta(hours=2))], now=DAY)
    assert [r.title for r in notif.list_recent(10)].count("Kota doldu") == 2


def test_priority_sort_is_stable_by_recency():
    notif.append_many([_n("a", "low"), _n("b", "critical"), _n("c", "medium"), _n("d", "critical")], now=DAY)
    assert [r.title for r in notif.list_recent(10, sort="priority")] == ["d", "b", "c", "a"]
    assert [r.title for r in notif.list_recent(10)] == ["d", "c", "b", "a"]


def test_quiet_hours_hold_medium_and_low_then_digest(store):
    assert notif.in_quiet_hours(NIGHT) and not notif.in_quiet_hours(DAY)
    notif.append_many([_n("SL yakın", "high", NIGHT), _n("Kart doluyor", "medium", NIGHT),
                       _n("Bölge", "low", NIGHT), _n("Kart doluyor", "medium", NIGHT + timedelta(minutes=5))],
                      now=NIGHT)
    assert [r.title for r in notif.list_recent(10)] == ["SL yakın"]      # yüksek hemen düşer
    assert notif.flush_quiet_digest(NIGHT) is None                        # gece özet yok
    digest = notif.flush_quiet_digest(MORNING)
    assert digest is not None and digest.type == "quiet_digest"
    assert digest.title == "Sessiz saat özeti: 2 bildirim" and "(×2)" in digest.body_long
    rows = notif.list_recent(10)
    assert rows[0].id == digest.id and not rows[0].ack
    assert {r.title for r in rows if r.ack} == {"Kart doluyor", "Bölge"}   # geçmişte, okunmuş
    assert notif.flush_quiet_digest(MORNING) is None                      # bir kez
    assert store[-1] == digest.id


def test_quiet_hours_setting_can_be_changed_or_disabled(monkeypatch):
    monkeypatch.setenv("NOTIFY_QUIET_HOURS", "22-06")
    assert notif.in_quiet_hours(datetime(2026, 11, 30, 20, 0, tzinfo=UTC))   # İstanbul 23:00
    assert not notif.in_quiet_hours(datetime(2026, 11, 30, 4, 0, tzinfo=UTC))  # İstanbul 07:00
    monkeypatch.setenv("NOTIFY_QUIET_HOURS", "off")
    assert not notif.in_quiet_hours(NIGHT)

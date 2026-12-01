"""Notification module — append-only JSONL log + read/ack.

Mimari: salt-gözlemleyici. Karar vermez, state'i mutate etmez. Her bildirim
deterministic kurallarla `detector.py`'da tetiklenir; bu modül yalnız depolar
ve sunar.

Depolama: `data/runtime/notifications.jsonl` — son 200 saklı (rotation),
PAPER_SAFE, gitignored. Yeniden başlatmada okunur.

Önceliklendirme (hedef mimari ag_notify):
- Tekrar birleştirme: son 60 dakikada okunmamış aynı bildirim (tür + başlık +
  pozisyon + kart) varsa yeni satır açılmaz; eskisi `repeats` sayısı artarak en
  üste taşınır, kimliği aynı kalır (ekran yeniden seslendirmez).
- Önem sırası: `list_recent(sort="priority")` kritik → yüksek → orta → düşük.
- Sessiz saat (NOTIFY_QUIET_HOURS, varsayılan "00-07" İstanbul saati): orta ve
  düşük önemli bildirimler bekletme dosyasına yazılır; sessiz saat bitince tek
  bir özet bildirimi düşer, bekletilenler okunmuş olarak geçmişe eklenir.
  Kritik ve yüksek önemliler her zaman hemen düşer.
"""
from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from packages.ops.store import write_text_atomic

NOTIFICATIONS_PATH = Path(
    os.environ.get("NOTIFICATIONS_PATH", "data/runtime/notifications.jsonl")
)
MAX_NOTIFICATIONS = 200
REPEAT_WINDOW_SEC = 3600
PRIORITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}
_HOLDABLE = {"medium", "low"}
_ISTANBUL = timezone(timedelta(hours=3))   # Türkiye 2016'dan beri yaz saati uygulamıyor

_LOCK = threading.Lock()

Priority = str  # "critical" | "high" | "medium" | "low"
NotificationType = str
# Sabit enum (string olarak — kanonik):
#   ticket_created · ticket_expiring · ticket_expired · ticket_blocked
#   recheck_exit_recommend · recheck_reduce
#   risk_gate_changed · risk_kill_switch
#   catalyst_imminent · dqs_dropped
#   position_near_sl · position_near_tp
#   event_outcome (açıklanan olayın sonucu/tepkisi ve planlanmamış piyasa şoku — market_shock.py)
#   risk_audit (risk denetçisi ajanı: yoğunlaşma, çelişen pozisyon, veri anomalisi — packages/agent/risk_auditor.py)


@dataclass
class Notification:
    id: str
    ts: str
    type: NotificationType
    priority: Priority
    title: str
    body_short: str
    body_long: str
    ticket_id: str | None = None
    position_id: str | None = None
    signal_id: str | None = None
    # Same snapshot/state identity used by the visual and voice brief.
    brief_id: str | None = None
    actions: list[dict[str, str]] = field(default_factory=list)
    ack: bool = False
    repeats: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _held_path() -> Path:
    return Path(os.environ.get("NOTIFICATIONS_HELD_PATH", "data/runtime/notifications_held.jsonl"))


def _quiet_window() -> tuple[int, int] | None:
    raw = os.environ.get("NOTIFY_QUIET_HOURS", "00-07").strip()
    try:
        start, end = (int(x) for x in raw.split("-", 1))
    except ValueError:
        return None
    if not (0 <= start <= 23 and 0 <= end <= 24) or start == end:
        return None
    return start, end


def in_quiet_hours(now: datetime | None = None) -> bool:
    win = _quiet_window()
    if win is None:
        return False
    hour = (now or datetime.now(UTC)).astimezone(_ISTANBUL).hour
    start, end = win
    return start <= hour < end if start < end else (hour >= start or hour < end)


def _read_all(path: Path | None = None) -> list[Notification]:
    path = path or NOTIFICATIONS_PATH
    if not path.exists():
        return []
    out: list[Notification] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
                out.append(Notification(
                    id=str(d.get("id", "")),
                    ts=str(d.get("ts", "")),
                    type=str(d.get("type", "")),
                    priority=str(d.get("priority", "medium")),
                    title=str(d.get("title", "")),
                    body_short=str(d.get("body_short", "")),
                    body_long=str(d.get("body_long", "")),
                    ticket_id=d.get("ticket_id"),
                    position_id=d.get("position_id"),
                    signal_id=d.get("signal_id"),
                    brief_id=d.get("brief_id"),
                    actions=list(d.get("actions", [])),
                    ack=bool(d.get("ack", False)),
                    repeats=int(d.get("repeats", 0) or 0),
                ))
            except (json.JSONDecodeError, ValueError, TypeError):
                continue
    except OSError:
        return []
    return out


def _write_all(items: list[Notification], path: Path | None = None) -> None:
    payload = "\n".join(json.dumps(n.to_dict(), default=str) for n in items[-MAX_NOTIFICATIONS:])
    write_text_atomic(path or NOTIFICATIONS_PATH, payload + ("\n" if payload else ""))


def _key(n: Notification) -> tuple:
    return (n.type, n.title, n.position_id, n.ticket_id)


def _merge_or_add(items: list[Notification], notif: Notification) -> Notification:
    """Son REPEAT_WINDOW_SEC içinde okunmamış aynı bildirim varsa onu birleştirip
    en üste taşır (kimlik aynı); yoksa yenisini ekler. Listeye giren kaydı döner."""
    cutoff = _ts_epoch(notif.ts) - REPEAT_WINDOW_SEC
    for i in range(len(items) - 1, -1, -1):
        old = items[i]
        if _ts_epoch(old.ts) < cutoff:
            break
        if not old.ack and _key(old) == _key(notif):
            del items[i]
            old.repeats += 1
            old.ts = notif.ts
            old.body_short, old.body_long = notif.body_short, notif.body_long
            items.append(old)
            return old
    items.append(notif)
    return notif


def _digest(held: list[Notification], now: datetime) -> Notification:
    held = sorted(held, key=lambda n: (PRIORITY_ORDER.get(n.priority, 9), n.ts))
    counts: dict[str, int] = {}
    for n in held:
        counts[n.priority] = counts.get(n.priority, 0) + 1
    head = ", ".join(f"{k} {counts[k]}" for k in sorted(counts, key=lambda k: PRIORITY_ORDER.get(k, 9)))
    lines = [f"• {n.title}" + (f" (×{n.repeats + 1})" if n.repeats else "") for n in held[:10]]
    if len(held) > 10:
        lines.append(f"… ve {len(held) - 10} bildirim daha")
    return Notification(
        id=make_id("quiet_digest"), ts=now.isoformat(), type="quiet_digest", priority="medium",
        title=f"Sessiz saat özeti: {len(held)} bildirim",
        body_short=f"Gece bekletilen bildirimler ({head}).",
        body_long="\n".join(lines),
    )


def flush_quiet_digest(now: datetime | None = None) -> Notification | None:
    """Sessiz saat bittiyse bekletilenleri tek özet bildirimine çevirir."""
    now = now or datetime.now(UTC)
    if in_quiet_hours(now):
        return None
    with _LOCK:
        held = _read_all(_held_path())
        if not held:
            return None
        digest = _digest(held, now)
        items = _read_all()
        for n in held:
            n.ack = True
            items.append(n)
        items.append(digest)
        _write_all(items)
        _write_all([], _held_path())
    _publish(digest)
    return digest


def _publish(notif: Notification) -> None:
    """SSE: yeni bildirimi UI'a anında push'la. Bus yoksa sessiz."""
    try:
        from packages.events import bus as _bus

        _bus.publish(
            "notification.new",
            {"id": notif.id, "type": notif.type, "priority": notif.priority,
             "title": notif.title, "body_short": notif.body_short},
            key=f"notification:{notif.id}",
        )
    except Exception:
        pass


def append(notif: Notification) -> None:
    """Yeni bildirim ekle (tekrar birleşir, sessiz saatte orta/düşük bekletilir)."""
    append_many([notif])


def append_many(notifs: list[Notification], now: datetime | None = None) -> None:
    flush_quiet_digest(now)
    if not notifs:
        return
    shown: list[Notification] = []
    with _LOCK:
        items = _read_all()
        held = _read_all(_held_path())
        held_before = len(held)
        for n in notifs:
            if n.priority in _HOLDABLE and in_quiet_hours(_ts_dt(n.ts) or now):
                _merge_or_add(held, n)
                continue
            entry = _merge_or_add(items, n)
            if entry is n:
                shown.append(n)
        _write_all(items)
        if held or held_before:
            _write_all(held, _held_path())
    for n in shown:
        _publish(n)


def _ts_dt(ts: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(ts)
    except (ValueError, TypeError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _ts_epoch(ts: str) -> float:
    """ISO ts → epoch saniye; parse edilemezse 0.0 (eski/bilinmeyen sayılır)."""
    try:
        return datetime.fromisoformat(ts).timestamp()
    except (ValueError, TypeError):
        return 0.0


def list_recent(
    limit: int = 50,
    unread_only: bool = False,
    max_age_seconds: float | None = None,
    sort: str = "time",
) -> list[Notification]:
    """Son bildirimler (yeniden eskiye). max_age_seconds verilirse `ts`'i bu
    yaştan eski olan (veya ts'i geçersiz) bildirimler ELENİR — böylece bayat
    backlog "taze" gibi yüzeye çıkmaz. sort="priority": önem, sonra yenilik."""
    with _LOCK:
        items = _read_all()
    if max_age_seconds is not None:
        cutoff = datetime.now(UTC).timestamp() - max_age_seconds
        items = [n for n in items if _ts_epoch(n.ts) >= cutoff]
    if unread_only:
        items = [n for n in items if not n.ack]
    recent = items[-limit:][::-1]  # newest first
    if sort == "priority":
        recent.sort(key=lambda n: PRIORITY_ORDER.get(n.priority, 9))   # kararlı sıralama: yenilik korunur
    return recent


def unread_count() -> int:
    with _LOCK:
        return sum(1 for n in _read_all() if not n.ack)


def mark_ack(notif_id: str) -> bool:
    with _LOCK:
        items = _read_all()
        for n in items:
            if n.id == notif_id:
                n.ack = True
                _write_all(items)
                return True
    return False


def mark_all_ack() -> int:
    with _LOCK:
        items = _read_all()
        n = sum(1 for x in items if not x.ack)
        for x in items:
            x.ack = True
        _write_all(items)
        return n


def make_id(type_: str) -> str:
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
    return f"notif_{ts}_{type_}"


__all__ = [
    "Notification",
    "append",
    "append_many",
    "flush_quiet_digest",
    "in_quiet_hours",
    "list_recent",
    "make_id",
    "mark_ack",
    "mark_all_ack",
    "unread_count",
]

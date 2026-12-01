"""Olay tetikleyici (kh_trigger) ve toplu tarama (dp_snapshot) — tick ne zaman koşar.

Owner onayı 1 Aralık 2026 ("hedef mimarinin geri kalan her işini hallet bitir"). Eskiden
tick her turdan sonra sabit TICK_INTERVAL_SEC bekliyordu; bar kapanışı turun rastgele bir
anına denk geliyordu. Şimdi tick şunlardan HANGİSİ ÖNCE gelirse o an koşar:
- bar kapanışı: 15m / 1h / 4h / 1d sınırı + sağlayıcının kapanmış barı yayımlaması için
  SETTLE_SEC (kapanan barın kararı ortalama yarım tur erken);
- makro açıklama: takvimdeki açıklama anı + RELEASE_SETTLE_SEC;
- olay: olay günlüğünde haber analistinin güçlü etiketi (``news.labeled``) ya da açık istek
  (``tick.trigger``) — süreçler arası;
- toplu tarama: son turdan bu yana TICK_INTERVAL_SEC (güvenlik ağı; olay kaçarsa).
Her tetik aynı ``run_once`` yolunu çağırır (tek karar hattı). Karar mantığı değişmez,
yalnız zamanlama. İki tur arası en az MIN_GAP_SEC.
"""
from __future__ import annotations

import json
import os
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from packages.ops.store import write_text_atomic

BAR_TF_SEC = {"15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}
SETTLE_SEC = 20
RELEASE_SETTLE_SEC = 45
MIN_GAP_SEC = 5
POLL_SEC = 2.0
EVENT_TYPES = ("news.labeled", "tick.trigger")


def status_path() -> Path:
    return Path(os.environ.get("TICK_TRIGGER_PATH", "data/runtime/tick_trigger.json"))


def next_bar_close(now: datetime) -> tuple[datetime, str]:
    """En yakın bar sınırı (UTC'ye hizalı) ve o sınırda kapanan en büyük zaman dilimi."""
    ts = now.timestamp()
    best: tuple[float, str] | None = None
    for tf, sec in BAR_TF_SEC.items():
        nxt = (int(ts // sec) + 1) * sec
        if best is None or nxt < best[0] or (nxt == best[0] and sec > BAR_TF_SEC[best[1]]):
            best = (nxt, tf)
    assert best is not None
    return datetime.fromtimestamp(best[0], UTC), best[1]


def next_release(now: datetime, horizon_h: float = 2.0) -> tuple[datetime, str] | None:
    """Takvimdeki bir sonraki makro açıklama (yalnız saati bilinen; gün ortası tahmini hariç)."""
    try:
        from packages.data.providers import calendar

        events = calendar.events_in_window(now, past_hours=0.0, future_hours=horizon_h)
    except Exception:
        return None
    best: tuple[datetime, str] | None = None
    for ev in events:
        rel = calendar.release_time_utc(ev)
        if rel is None or rel[1] == "default_noon" or rel[0] <= now:
            continue
        if best is None or rel[0] < best[0]:
            best = (rel[0], str(ev.get("name") or ev.get("event") or "makro"))
    return best


def plan(last_end: datetime, interval_sec: float, now: datetime | None = None, *,
         sweep_at: datetime | None = None, min_gap: float = MIN_GAP_SEC) -> tuple[datetime, str]:
    """Bir sonraki tur anı ve nedeni (olay günlüğü hariç; o ayrıca yoklanır). ``sweep_at``
    verilmezse son turdan ``interval_sec`` sonra; tur bitişinden en az ``min_gap`` sonra."""
    now = now or datetime.now(UTC)
    sweep = sweep_at or last_end + timedelta(seconds=interval_sec)
    cands: list[tuple[datetime, str]] = [(sweep, "sweep")]
    bar, tf = next_bar_close(now)
    cands.append((bar + timedelta(seconds=SETTLE_SEC), f"bar_close:{tf}"))
    rel = next_release(now)
    if rel is not None:
        cands.append((rel[0] + timedelta(seconds=RELEASE_SETTLE_SEC), f"release:{rel[1]}"))
    floor = last_end + timedelta(seconds=min_gap)
    at, reason = min(cands, key=lambda c: c[0])
    return max(at, floor), reason


async def wait_next(stop: Any, watch: EventWatch, *, last_end: datetime, interval_sec: float,
                    sweep_at: datetime | None = None, min_gap: float = MIN_GAP_SEC) -> str:
    """Bir sonraki tura kadar bekle (stop olursa hemen döner); turu başlatan nedeni döndür.
    Hem supervisor hem tek başına tick_worker bunu kullanır (tek tetik mantığı)."""
    import asyncio

    wake_at, reason = plan(last_end, interval_sec, sweep_at=sweep_at, min_gap=min_gap)
    pending: str | None = None
    while not stop.is_set():
        events = watch.poll()
        if events:
            pending = f"event:{events[-1].get('type')}"
        now = datetime.now(UTC)
        if pending and (now - last_end).total_seconds() >= min_gap:
            return pending
        if now >= wake_at:
            return reason
        try:
            await asyncio.wait_for(stop.wait(), timeout=min(POLL_SEC, max(0.05, (wake_at - now).total_seconds())))
        except TimeoutError:
            pass
    return "stop"


class EventWatch:
    """Olay günlüğünü yoklar; dosya boyu değişmedikçe okumaz."""

    def __init__(self) -> None:
        from packages.events import log as event_log

        self._log = event_log
        self._size = self._stat()
        try:
            self.last_id = event_log.last_id()
        except Exception:
            self.last_id = 0

    def _stat(self) -> int:
        try:
            return self._log.path().stat().st_size
        except OSError:
            return -1

    def poll(self) -> list[dict]:
        size = self._stat()
        if size == self._size:
            return []
        self._size = size
        try:
            rows = self._log.read_since(self.last_id, types=EVENT_TYPES)
        except Exception:
            return []
        if rows:
            self.last_id = rows[-1]["id"]
        return rows


def request(reason: str, symbols: list[str] | None = None) -> None:
    """Başka süreçten erken tur iste (ör. güçlü haber etiketi)."""
    try:
        from packages.events import log as event_log

        event_log.append("tick.trigger", {"reason": reason, "symbols": symbols or []})
    except Exception:
        pass


def record(reason: str, now: datetime | None = None) -> None:
    """Tetik nedenini say (gözlem panosu); asla raise etmez."""
    now = now or datetime.now(UTC)
    p = status_path()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if data.get("day") != now.date().isoformat():
        data = {"day": now.date().isoformat(), "counts": {}}
    counts = Counter(data.get("counts") or {})
    counts[reason.split(":", 1)[0]] += 1
    data.update(counts=dict(counts), last_reason=reason, last_at=now.isoformat())
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(p, json.dumps(data, ensure_ascii=False))
    except OSError:
        pass


def status() -> dict[str, Any]:
    try:
        return json.loads(status_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


__all__ = ["EventWatch", "next_bar_close", "next_release", "plan", "record", "request", "status", "wait_next"]

"""Kalıcı olay günlüğü (hedef mimari dp_bus).

Bus'a yayımlanan her olay önce buraya yazılır: artan tamsayı kimlik, UTC zaman, tür,
isteğe bağlı tekilleştirme anahtarı ve yük. Böylece
- aynı olay (aynı ``key``) iki kez yayılmaz;
- bağlantısı kopan ekran ``Last-Event-ID`` ile kaçırdığı olayları geri alır;
- sunucu tarafı tüketici (``consume``) ofsetini diske yazar, çökme sonrası kaldığı
  yerden devam eder;
- okuyan yalnız ilgilendiği türleri ister (``types``).

Salt altyapı: karar, kapı ya da deftere dokunmaz. Günlük 8 MiB'ta döner, bir önceki
nesil (``.1``) korunur. Süreçler arası yazım dosya kilidiyle sıralanır.
"""
from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from packages.ops.store import (
    append_jsonl_rotating,
    flock_acquire,
    flock_release,
    write_text_atomic,
)

MAX_BYTES = 8 * 1024 * 1024
KEY_MEMORY = 4096
REPLAY_LIMIT = 500

_LOCK = threading.Lock()
_STATE: dict[str, Any] = {"path": None, "last_id": 0, "keys": deque(maxlen=KEY_MEMORY), "keyset": set()}


def path() -> Path:
    return Path(os.environ.get("EVENT_LOG_PATH", "data/runtime/event_log.jsonl"))


def _offsets_path() -> Path:
    return Path(os.environ.get("EVENT_OFFSETS_PATH", "data/runtime/event_offsets.json"))


def _rows(p: Path) -> list[dict]:
    out: list[dict] = []
    for f in (p.with_name(p.name + ".1"), p):
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue  # yarım satır (çökme anı) atlanır
            if isinstance(row, dict) and isinstance(row.get("id"), int):
                out.append(row)
    return out


def _sync_state(p: Path) -> None:
    """Başka süreç ya da önceki çalıştırmanın yazdıklarını hafızaya al (son kimlik + anahtarlar).
    Dosya boyu son yazdığımızla aynıysa yeniden okunmaz (her yayında tam okuma yok)."""
    size = _size(p)
    if _STATE["path"] == str(p) and _STATE.get("size") == size:
        return
    rows = _rows(p)
    last = max((r["id"] for r in rows), default=0)
    keys = deque((r["key"] for r in rows if r.get("key")), maxlen=KEY_MEMORY)
    same = _STATE["path"] == str(p)
    _STATE.update(path=str(p), last_id=max(last, _STATE["last_id"] if same else 0),
                  keys=keys, keyset=set(keys), size=size)


def _size(p: Path) -> int:
    try:
        return p.stat().st_size
    except OSError:
        return -1


def append(type: str, payload: dict[str, Any] | None = None, key: str | None = None) -> dict | None:
    """Olayı günlüğe yaz ve kaydı döndür; ``key`` daha önce görüldüyse None (tekrar)."""
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        lock = open(p.with_name(p.name + ".lock"), "a+b")  # flock_release kapatır
        flock_acquire(lock)
        try:
            _sync_state(p)
            if key and key in _STATE["keyset"]:
                return None
            eid = max(_STATE["last_id"] + 1, int(time.time() * 1000))
            rec = {"id": eid, "ts": datetime.now(UTC).isoformat(), "type": type, "key": key,
                   "payload": payload or {}}
            append_jsonl_rotating(p, rec, max_bytes=MAX_BYTES)
            _STATE["last_id"] = eid
            _STATE["size"] = _size(p)
            if key:
                if len(_STATE["keys"]) == KEY_MEMORY:
                    _STATE["keyset"].discard(_STATE["keys"][0])
                _STATE["keys"].append(key)
                _STATE["keyset"].add(key)
            return rec
        finally:
            flock_release(lock)


def read_since(after_id: int | None, types: Iterable[str] | None = None,
               limit: int = REPLAY_LIMIT) -> list[dict]:
    """``after_id``'den sonraki olaylar (eskiden yeniye), istenirse yalnız ``types``."""
    wanted = set(types) if types else None
    rows = [r for r in _rows(path())
            if r["id"] > (after_id or 0) and (wanted is None or r.get("type") in wanted)]
    rows.sort(key=lambda r: r["id"])
    return rows[:limit]


def last_id() -> int:
    return max((r["id"] for r in _rows(path())), default=0)


def _offsets() -> dict[str, int]:
    try:
        data = json.loads(_offsets_path().read_text(encoding="utf-8"))
        return {str(k): int(v) for k, v in data.items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def offset(consumer: str) -> int:
    return _offsets().get(consumer, 0)


def consume(consumer: str, handler: Callable[[dict], None], types: Iterable[str] | None = None,
            limit: int = REPLAY_LIMIT) -> int:
    """Tüketicinin ofsetinden sonraki olayları sırayla işle; her başarılı olaydan sonra
    ofset diske yazılır (çökme sonrası kaldığı yerden; işlenen olay tekrar gelmez).
    Handler hata verirse durur, o olay bir sonraki çağrıda yeniden denenir."""
    done = 0
    for row in read_since(offset(consumer), types, limit):
        handler(row)
        offsets = _offsets()
        offsets[consumer] = row["id"]
        write_text_atomic(_offsets_path(), json.dumps(offsets, ensure_ascii=False, indent=2))
        done += 1
    return done


__all__ = ["MAX_BYTES", "append", "consume", "last_id", "offset", "path", "read_since"]

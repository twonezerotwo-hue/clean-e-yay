"""Tek bağlayıcı (dp_connect): sağlayıcıların bütün HTTP istekleri buradan geçer.

- **Devre kesici (host başına).** Art arda 5 bağlantı ya da sunucu hatasında host
  60 sn kapanır; kapalıyken yeniden açılıp yine düşerse süre ikiye katlanır (en çok
  15 dk). Süre dolunca istek yeniden denenir (yarı açık): başarı devreyi kapatır,
  hata yeniden açar. Açık devrede istek ağa çıkmaz, ``CircuitOpen`` atılır. Bu bir
  ``URLError`` olduğu için her çağıran onu ağ hatası gibi yakalar; önbelleğe ya da
  zincirdeki sonraki kaynağa düşer. Böylece zaman aşımı beklenmez. Sahte veri
  üretilmez.
- **Tek yeniden deneme.** Yalnız GET isteklerinde ve geçici hatada (HTTP
  500/502/503/504, bağlantı koptu ya da reddedildi) kısa beklemeyle bir kez yapılır.
  Zaman aşımı (zaten pahalı), 429 (sınırı zorlar) ve diğer 4xx yeniden denenmez.
- **Host sağlığı.** 429 dışındaki 4xx yanıtları hostun ayakta olduğunu gösterir;
  hata sayacını sıfırlar.
- **Kota.** Ücretsiz plan sayaçları ``quota.py``'de kalır. ``status()`` kota ile
  devre durumunu tek görünümde verir (``/system/observability``).

Sayaçlar her süreçte bellekte tutulur. En çok 30 sn'de bir, devre durumu değişince
hemen, ``data/runtime/provider_connector.json`` içindeki kendi süreç bölümüne yazılır.
``status()`` bütün süreçleri birleştirir. Karar mantığı yoktur: aynı yanıt aynı
veriyi verir; yalnız çökmüş bir hosta istek atılmaz.
"""
from __future__ import annotations

import atexit
import http.client
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from packages.ops.store import file_lock, write_text_atomic

FAIL_THRESHOLD = 5
BASE_COOLDOWN_SEC = 60.0
MAX_COOLDOWN_SEC = 900.0
FLUSH_EVERY_SEC = 30.0
STALE_SECTION_SEC = 6 * 3600
_RETRY_HTTP = frozenset({500, 502, 503, 504})
_RETRY_OS = (ConnectionResetError, ConnectionRefusedError, ConnectionAbortedError, http.client.RemoteDisconnected)
_COUNTS = ("calls", "ok", "client_errors", "failures", "retries", "short_circuited", "opened")


class CircuitOpen(urllib.error.URLError):
    """Host devresi açık: istek ağa çıkmadı (çağıran ağ hatası gibi ele alır)."""

    def __init__(self, host: str):
        super().__init__(f"circuit_open:{host}")
        self.host = host


_LOCK = threading.Lock()
_HOSTS: dict[str, dict[str, Any]] = {}
_LAST_FLUSH = [0.0]
_clock = time.monotonic  # testler sahte saatle değiştirir


def _path() -> Path:
    return Path(os.environ.get("PROVIDER_CONNECTOR_PATH", "data/runtime/provider_connector.json"))


def _retry_delay() -> float:
    try:
        return max(0.0, float(os.environ.get("PROVIDER_RETRY_DELAY_SEC", "0.4")))
    except ValueError:
        return 0.4


def _wall() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _row(host: str) -> dict[str, Any]:
    row = _HOSTS.get(host)
    if row is None:
        row = {k: 0 for k in _COUNTS}
        row.update(consecutive=0, open_until=0.0, cooldown=0.0, latency_ms_sum=0.0,
                   last_error=None, last_error_at=None, last_ok_at=None, opened_at=None)
        _HOSTS[host] = row
    return row


def host_of(target: urllib.request.Request | str) -> str:
    url = target.full_url if isinstance(target, urllib.request.Request) else str(target)
    return (urllib.parse.urlsplit(url).hostname or "unknown").lower()


def _classify(exc: BaseException) -> tuple[bool, bool]:
    """(host sağlığı hatası mı, yeniden denenir mi)."""
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code in _RETRY_HTTP:
            return True, True
        return exc.code == 429 or exc.code >= 500, False
    if isinstance(exc, urllib.error.URLError):
        return True, isinstance(exc.reason, _RETRY_OS)
    if isinstance(exc, _RETRY_OS):
        return True, True
    if isinstance(exc, OSError):  # zaman aşımı dahil
        return True, False
    return False, False


def _describe(exc: BaseException) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return f"http_{exc.code}"
    if isinstance(exc, urllib.error.URLError):
        return f"url:{type(exc.reason).__name__}"
    return type(exc).__name__


def allow(host: str) -> bool:
    """Devre kapalı ya da süresi dolmuş (yarı açık) ise True."""
    with _LOCK:
        row = _row(host)
        if row["open_until"] and _clock() < row["open_until"]:
            row["short_circuited"] += 1
            return False
        return True


def _record_failure(host: str, exc: BaseException) -> None:
    changed = False
    with _LOCK:
        row = _row(host)
        row["failures"] += 1
        row["consecutive"] += 1
        row["last_error"], row["last_error_at"] = _describe(exc), _wall()
        now = _clock()
        # Açıkken süren isteklerin hatası süreyi yeniden katlamaz; yalnız kapalı ya da
        # yarı açık devre (süre dolmuş) açılır.
        if row["consecutive"] >= FAIL_THRESHOLD and now >= row["open_until"]:
            row["cooldown"] = min(MAX_COOLDOWN_SEC, row["cooldown"] * 2) if row["cooldown"] else BASE_COOLDOWN_SEC
            row["open_until"] = now + row["cooldown"]
            row["opened"] += 1
            row["opened_at"] = _wall()
            changed = True
    _maybe_flush(force=changed)


def _record_ok(host: str, latency_ms: float, *, client_error: bool = False) -> None:
    with _LOCK:
        row = _row(host)
        row["client_errors" if client_error else "ok"] += 1
        changed = bool(row["cooldown"])
        row.update(consecutive=0, open_until=0.0, cooldown=0.0, last_ok_at=_wall())
        row["latency_ms_sum"] += latency_ms
    _maybe_flush(force=changed)


def urlopen(request: urllib.request.Request | str, *, timeout: float, retry: bool = True) -> Any:
    """``urllib.request.urlopen`` yerine: devre kesici, tek yeniden deneme ve sayaç."""
    host = host_of(request)
    if not allow(host):
        raise CircuitOpen(host)
    method = request.get_method() if isinstance(request, urllib.request.Request) else "GET"
    attempts = 2 if retry and method == "GET" else 1
    for attempt in range(attempts):
        with _LOCK:
            _row(host)["calls"] += 1
        started = time.perf_counter()
        try:
            resp = urllib.request.urlopen(request, timeout=timeout)
        except Exception as exc:
            health, transient = _classify(exc)
            if not health:
                if isinstance(exc, urllib.error.HTTPError):
                    _record_ok(host, (time.perf_counter() - started) * 1000, client_error=True)
                raise
            _record_failure(host, exc)
            if transient and attempt + 1 < attempts and allow(host):
                with _LOCK:
                    _row(host)["retries"] += 1
                if isinstance(exc, urllib.error.HTTPError):
                    try:
                        exc.close()
                    except Exception:
                        pass
                time.sleep(_retry_delay())
                continue
            raise
        _record_ok(host, (time.perf_counter() - started) * 1000)
        return resp
    raise AssertionError("unreachable")  # pragma: no cover


def _snapshot() -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    with _LOCK:
        now = _clock()
        for host, row in _HOSTS.items():
            is_open = bool(row["open_until"]) and now < row["open_until"]
            done = row["ok"] + row["client_errors"]
            out[host] = {
                **{k: row[k] for k in _COUNTS},
                "consecutive": row["consecutive"],
                "state": "open" if is_open else ("half_open" if row["cooldown"] else "closed"),
                "open_for_sec": round(row["open_until"] - now, 1) if is_open else 0.0,
                "cooldown_sec": row["cooldown"],
                "avg_latency_ms": round(row["latency_ms_sum"] / done, 1) if done else None,
                "last_error": row["last_error"], "last_error_at": row["last_error_at"],
                "last_ok_at": row["last_ok_at"], "opened_at": row["opened_at"],
            }
    return out


def _proc_label() -> str:
    parts = Path(sys.argv[0] or "python").parts
    return "/".join(parts[-3:]) if parts else "python"


def _load(path: Path) -> dict[str, Any]:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def flush() -> None:
    """Bu sürecin bölümünü dosyaya yaz; 6 saatten eski süreç bölümlerini at."""
    _LAST_FLUSH[0] = _clock()
    path = _path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        hosts = _snapshot()
        with file_lock(path.with_name(path.name + ".lock")):
            procs = _load(path).get("processes")
            procs = procs if isinstance(procs, dict) else {}
            cutoff = time.time() - STALE_SECTION_SEC
            procs = {k: v for k, v in procs.items()
                     if isinstance(v, dict) and float(v.get("updated_epoch") or 0) >= cutoff}
            procs[str(os.getpid())] = {"updated_epoch": time.time(), "updated_at": _wall(),
                                       "process": _proc_label(), "hosts": hosts}
            write_text_atomic(path, json.dumps({"processes": procs}, ensure_ascii=False, sort_keys=True))
    except (OSError, TypeError, ValueError):
        return  # durum yazılamazsa veri akışı durmaz


def _maybe_flush(*, force: bool = False) -> None:
    if force or _clock() - _LAST_FLUSH[0] >= FLUSH_EVERY_SEC:
        flush()


def status() -> dict[str, Any]:
    """Bütün süreçlerin host durumu (toplanmış) ve ücretsiz kota kullanımı."""
    from packages.data.providers import quota

    procs = _load(_path()).get("processes")
    procs = dict(procs) if isinstance(procs, dict) else {}
    procs[str(os.getpid())] = {"process": _proc_label(), "hosts": _snapshot()}  # bu süreç: canlı
    merged: dict[str, dict[str, Any]] = {}
    for key, section in procs.items():
        if not isinstance(section, dict):
            continue
        for host, row in (section.get("hosts") or {}).items():
            if not isinstance(row, dict):
                continue
            m = merged.setdefault(host, {**{k: 0 for k in _COUNTS}, "state": "closed", "open_in": [],
                                         "last_error": None, "last_error_at": None})
            for k in _COUNTS:
                m[k] += int(row.get(k) or 0)
            state = row.get("state")
            if state == "open":
                m["state"] = "open"
                m["open_in"].append(section.get("process") or key)
            elif state == "half_open" and m["state"] == "closed":
                m["state"] = "half_open"
            if (row.get("last_error_at") or "") > (m["last_error_at"] or ""):
                m["last_error"], m["last_error_at"] = row.get("last_error"), row.get("last_error_at")
    return {
        "hosts": dict(sorted(merged.items())),
        "open": sorted(h for h, m in merged.items() if m["state"] == "open"),
        "policy": {"fail_threshold": FAIL_THRESHOLD, "cooldown_sec": [BASE_COOLDOWN_SEC, MAX_COOLDOWN_SEC],
                   "retry": "GET; HTTP 500/502/503/504 ya da bağlantı koptu → 1 kez"},
        "quota": quota.usage(),
    }


def _flush_at_exit() -> None:
    if _HOSTS:
        flush()


def reset() -> None:
    """Bellek durumunu sıfırla (testler)."""
    with _LOCK:
        _HOSTS.clear()
    _LAST_FLUSH[0] = 0.0


atexit.register(_flush_at_exit)

__all__ = ["CircuitOpen", "allow", "flush", "host_of", "reset", "status", "urlopen"]

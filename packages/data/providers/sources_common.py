"""Yeni dış veri kaynakları için ortak yardımcı (src_alt, src_ref, src_fund).

- ``get_json``: zaman aşımlı, anahtarsız/okuma-only istek; hata None (asla raise etmez).
- ``Refresher``: her kaynağın kendi yenileme aralığı; başarısız çekimde son iyi veri
  ``stale`` etiketiyle korunur, uydurma değer üretilmez. Sonuç tek JSON dosyasına.
- Test/fikstür modunda (``TEST_USE_MOCK``) ağa çıkılmaz.

Karar zincirine bağlı değildir: bu kaynaklar kanıt ve ekran içindir.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from packages.data.providers import connector
from packages.ops.store import write_text_atomic

UA = "E-yAy research client (paper trading, read-only)"
TIMEOUT_SEC = 20.0


def network_allowed() -> bool:
    from packages.data.providers.ohlcv import is_fixture_mode

    return not is_fixture_mode()


def get_json(url: str, *, headers: dict[str, str] | None = None, data: bytes | None = None,
             timeout: float = TIMEOUT_SEC) -> Any:
    if not network_allowed():
        return None
    hdrs = {"User-Agent": UA, "Accept": "application/json", **(headers or {})}
    if data is not None:
        hdrs.setdefault("Content-Type", "application/json")
    try:
        req = urllib.request.Request(url, headers=hdrs, data=data)
        with connector.urlopen(req, timeout=timeout) as resp:
            return json.load(resp)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def get_text(url: str, *, headers: dict[str, str] | None = None, timeout: float = TIMEOUT_SEC,
             max_bytes: int = 4_000_000) -> str | None:
    """Metin/HTML gövde (en çok ``max_bytes``); hata ya da test modunda None. SEC, Accept
    başlığı olmayan isteği 403 ile reddeder."""
    if not network_allowed():
        return None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,*/*", **(headers or {})})
        with connector.urlopen(req, timeout=timeout) as resp:
            return resp.read(max_bytes).decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


class Refresher:
    """Kaynak başına aralıklı yenileme; durum ve son iyi veri tek dosyada."""

    def __init__(self, path: Path):
        self.path = path
        try:
            self.state: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.state = {}
        self.state.setdefault("sources", {})

    def run(self, name: str, every_sec: float, fetch: Callable[[], Any], force: bool = False) -> dict:
        row = self.state["sources"].get(name) or {}
        last = float(row.get("attempted_epoch") or 0.0)
        if not force and time.time() - last < every_sec:
            return row
        if not network_allowed():
            return row
        value = None
        error = None
        try:
            value = fetch()
        except Exception as exc:  # kaynak sınırı: tek kaynağın hatası diğerlerini durdurmaz
            error = f"{type(exc).__name__}: {exc}"[:200]
        row = dict(row)
        row["attempted_epoch"] = time.time()
        if value is None:
            row["status"] = "STALE" if row.get("data") is not None else "UNAVAILABLE"
            row["error"] = error or "no data"
        else:
            row.update(status="OK", error=None, data=value, fetched_at=now_iso())
        self.state["sources"][name] = row
        return row

    def save(self) -> dict:
        self.state["generated_at"] = now_iso()
        write_text_atomic(self.path, json.dumps(self.state, ensure_ascii=False, indent=1, default=str))
        return self.state


def load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


__all__ = ["UA", "Refresher", "get_json", "get_text", "load", "network_allowed", "now_iso"]

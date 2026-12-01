"""Bar arşivi — kanıt-büyütme katmanı (İZOLE, salt-veri; karar yok).

Neden: provider'lar TF başına sınırlı pencere döner (`_MAX_BARS`, örn. 15m'de
400 bar ≈ 4 gün) ve eski barlar ATILIR. Sinyal karnesi (subsignal_scorecard v2)
bu yüzden 15m/1h'de "INSUFFICIENT" kalıyor — kanıt fiziken büyüyemiyor. Bu
katman her taze çekilen KAPANMIŞ barı kalıcı JSONL arşivine ekler; karne,
arşiv + canlı barları birleştirip her hafta kendiliğinden daha uzun pencereyle
ölçer (10/10 kanıt hedefinin veri bacağı).

Sözleşme:
- Her zaman açık (eski BAR_HISTORY_ENABLED bayrağı 23 Kasım 2026'da kalktı; iki
  ortamda da açıktı). Testler arşivi oturuma özel geçici klasöre yazar.
- ASLA raise etmez; arşiv hatası veri akışını/karneyi durduramaz.
- Yalnız KAPANMIŞ barlar arşivlenir (son bar oluşum hâlinde olabilir → hariç).
- Fixture barlar arşive GİREMEZ (çağıran `is_fixture_mode` bekçisiyle sarar).
- Çok-süreç dublikasyonu okumada çözülür: `load()` ts-bazlı tekilleştirir.
- st_ts (1 Aralık 2026): depo artık zaman serisi deposu (packages/data/timeseries.py,
  SQLite, nokta-zaman sorgulu). Eski JSONL dosyaları ilk okumada içe alınır; yeni
  barlar yalnız depoya yazılır. Arayüz (append_new/load/merged) aynı.
"""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime
from pathlib import Path

from packages.data import timeseries
from packages.data.types import OHLCVBar

_LOCK = threading.Lock()
# (symbol, tf) -> arşivdeki en yeni bar ts'i (süreç içi hızlı yol)
_LAST_TS: dict[tuple[str, str], datetime | None] = {}


def _dir() -> Path:
    return timeseries.data_dir()


def _path(symbol: str, timeframe: str) -> Path:
    """Eski JSONL arşiv dosyası (içe alma kaynağı)."""
    return timeseries.jsonl_path(symbol, timeframe)


def append_new(symbol: str, timeframe: str, bars: list[OHLCVBar]) -> int:
    """Arşivden yeni olan KAPANMIŞ barları ekle; eklenen sayısını döndür.
    Veri yok → 0 (no-op). Asla raise etmez."""
    if len(bars) < 2:
        return 0
    closed = bars[:-1]  # son bar hâlâ oluşuyor olabilir → arşive girmez
    key = (symbol, timeframe)
    try:
        with _LOCK:
            last = _LAST_TS.get(key)
            if last is None:
                last = timeseries.last_ts(symbol, timeframe)
            fresh = [b for b in closed if last is None or b.ts > last]
            if not fresh:
                _LAST_TS[key] = last
                return 0
            added = timeseries.put_bars(symbol, timeframe, fresh)
            _LAST_TS[key] = fresh[-1].ts
            return added
    except (OSError, ValueError, TypeError, sqlite3.Error):
        return 0


def put(symbol: str, timeframe: str, bars: list[OHLCVBar]) -> int:
    """Geçmiş barları ekle (backfill); arşivde olan bar zamanı korunur. Asla raise etmez."""
    try:
        with _LOCK:
            _LAST_TS.pop((symbol, timeframe), None)
            return timeseries.put_bars(symbol, timeframe, bars)
    except (OSError, ValueError, TypeError, sqlite3.Error):
        return 0


def load(symbol: str, timeframe: str, as_of: datetime | None = None) -> list[OHLCVBar]:
    """Arşivlenmiş barlar (ts-tekil, sıralı); ``as_of`` verilirse yalnız o an bilinenler.
    Asla raise etmez."""
    try:
        return timeseries.get_bars(symbol, timeframe, as_of=as_of)
    except (OSError, ValueError, TypeError, sqlite3.Error):
        return []


def last_ts(symbol: str, timeframe: str) -> datetime | None:
    """Arşivdeki en yeni bar zamanı; yoksa None. Asla raise etmez."""
    try:
        return timeseries.last_ts(symbol, timeframe)
    except (OSError, ValueError, TypeError, sqlite3.Error):
        return None


def signature(symbol: str, timeframe: str) -> tuple | None:
    """Seri değişince değişen ucuz imza (önbellek anahtarı için). Asla raise etmez."""
    try:
        return timeseries.signature(symbol, timeframe)
    except (OSError, ValueError, TypeError, sqlite3.Error):
        return None


def merged(archive: list[OHLCVBar], live: list[OHLCVBar]) -> list[OHLCVBar]:
    """Arşiv + canlı barları ts-bazlı birleştir (canlı kazanır — en taze OHLC).
    Arşiv boşken canlıyı AYNEN döndürür (karne v2 davranışı değişmez)."""
    if not archive:
        return live
    by_ts = {b.ts: b for b in archive}
    by_ts.update({b.ts: b for b in live})
    return [by_ts[k] for k in sorted(by_ts)]


__all__ = ["append_new", "last_ts", "load", "merged", "put", "signature"]

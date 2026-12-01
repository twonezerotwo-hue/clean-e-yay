"""Zaman serisi deposu (hedef mimari st_ts + dp_features) — tek SQLite dosyası.

Bar arşivi ve kararın kullandığı özellikler burada; nokta-zaman sorgulanır:
- ``bars``: (sembol, TF, bar zamanı) başına tek satır; ilk görüldüğü an
  (``first_seen``) tutulur, geçmiş yeniden yazılmaz. ``as_of`` verilirse yalnız o an
  bilinen barlar döner (içe alınan eski arşiv barı bar kapanışında bilinmiş sayılır).
- ``features``: tick'in karar için kullandığı teknik, oynaklık ve türev değerleri.
  (sembol, TF, bar zamanı, sürüm) başına REVİZYONLU: değer değişince yeni satır,
  hesaplandığı anla (``computed_at``); aynı değer tekrar yazılmaz. Karar en son
  revizyonu okur (dp_features, 1 Aralık 2026); ``as_of`` o an bilineni verir.
- Eski JSONL arşivi (``<SEMBOL>_<TF>.jsonl``) ilk okumada içe alınır; dosya
  değişirse yeniden alınır (testler ve golden replay arşivi böyle tohumlar).

Konum ``BAR_HISTORY_DIR`` (varsayılan data/runtime/bar_history) altında
``timeseries.sqlite``. Okuma dosya yoksa oluşturmaz. Canlı barlar sağlayıcı
önbelleğinden gelir; kararın özellikleri ise bu depodan geri okunur.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from packages.data.types import OHLCVBar

DB_NAME = "timeseries.sqlite"
TF_SECONDS = {"15m": 900, "1h": 3600, "4h": 14400, "1d": 86400, "1w": 604800}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS bars (
  symbol TEXT NOT NULL, tf TEXT NOT NULL, ts INTEGER NOT NULL,
  open REAL, high REAL, low REAL, close REAL, volume REAL,
  first_seen INTEGER, raw TEXT NOT NULL,
  PRIMARY KEY (symbol, tf, ts)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS imports (file TEXT PRIMARY KEY, size INTEGER, mtime REAL);
CREATE TABLE IF NOT EXISTS features (
  symbol TEXT NOT NULL, tf TEXT NOT NULL, bar_ts INTEGER NOT NULL, version TEXT NOT NULL,
  computed_at INTEGER NOT NULL, data TEXT NOT NULL,
  PRIMARY KEY (symbol, tf, bar_ts, version, computed_at)
) WITHOUT ROWID;
"""

_LOCK = threading.RLock()
_CONNS: dict[str, sqlite3.Connection] = {}


def data_dir() -> Path:
    return Path(os.environ.get("BAR_HISTORY_DIR", "data/runtime/bar_history"))


def db_path() -> Path:
    return data_dir() / DB_NAME


def jsonl_path(symbol: str, timeframe: str) -> Path:
    safe = "".join(ch for ch in symbol if ch.isalnum() or ch in "-_") or "UNKNOWN"
    return data_dir() / f"{safe}_{timeframe}.jsonl"


def _conn(create: bool = True) -> sqlite3.Connection | None:
    p = db_path()
    key = os.path.abspath(p)
    if not p.exists():
        if not create:
            return None
        stale = _CONNS.pop(key, None)  # dosya silinmiş: bayat bağlantıyı bırak
        if stale is not None:
            stale.close()
    conn = _CONNS.get(key)
    if conn is None:
        p.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(p, timeout=30, check_same_thread=False)
        conn.executescript(_SCHEMA)
        _migrate_features(conn)
        _CONNS[key] = conn
    return conn


_FEATURES_DDL = """CREATE TABLE {name} (
  symbol TEXT NOT NULL, tf TEXT NOT NULL, bar_ts INTEGER NOT NULL, version TEXT NOT NULL,
  computed_at INTEGER NOT NULL, data TEXT NOT NULL,
  PRIMARY KEY (symbol, tf, bar_ts, version, computed_at)
) WITHOUT ROWID"""


def _features_has_revisions(conn: sqlite3.Connection) -> bool:
    return any(r[1] == "computed_at" and r[5] > 0 for r in conn.execute("PRAGMA table_info(features)"))


def _migrate_features(conn: sqlite3.Connection) -> None:
    """Eski ``features`` (bar başına tek satır) → revizyonlu tablo; satırlar korunur.
    Süreçler yarışırsa yazma kilidini alan taşır, öteki yeniden bakıp çıkar."""
    if _features_has_revisions(conn):
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        if not _features_has_revisions(conn):
            conn.execute("DROP TABLE IF EXISTS features_rev")
            conn.execute(_FEATURES_DDL.format(name="features_rev"))
            conn.execute("INSERT INTO features_rev SELECT symbol, tf, bar_ts, version, computed_at, data FROM features")
            conn.execute("DROP TABLE features")
            conn.execute("ALTER TABLE features_rev RENAME TO features")
        conn.commit()
    except sqlite3.Error:
        conn.rollback()
        raise


def close_all() -> None:
    """Açık bağlantıları kapat (testler geçici klasörü silebilsin)."""
    with _LOCK:
        for conn in _CONNS.values():
            conn.close()
        _CONNS.clear()


def _epoch(ts: datetime) -> int:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return int(ts.timestamp())


def _now() -> int:
    return int(datetime.now(UTC).timestamp())


def _row(bar: OHLCVBar, first_seen: int | None, symbol: str | None = None, timeframe: str | None = None) -> tuple:
    return (symbol or bar.symbol, timeframe or bar.timeframe, _epoch(bar.ts), bar.open, bar.high, bar.low,
            bar.close, bar.volume, first_seen, json.dumps(bar.model_dump(mode="json")))


def _sync_jsonl(conn: sqlite3.Connection, symbol: str, timeframe: str) -> None:
    """Eski/tohum JSONL arşivini içe al. Dosya o serinin içe alınmış kısmı için tek
    kaynaktır: dosya değişince daha önce ondan gelen satırlar dosyadakiyle yeniden kurulur
    (aynı bar zamanında son satır kazanır — eski ``load`` ile aynı). Depoya canlı yazılmış
    satırlar (ilk görülme anı dolu) korunur."""
    f = jsonl_path(symbol, timeframe)
    try:
        st = f.stat()
    except OSError:
        return
    seen = conn.execute("SELECT size, mtime FROM imports WHERE file = ?", (str(f),)).fetchone()
    if seen and seen[0] == st.st_size and seen[1] == st.st_mtime:
        return
    rows = []
    try:
        with f.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(_row(OHLCVBar.model_validate(json.loads(line)), None, symbol, timeframe))
                except (json.JSONDecodeError, ValueError):
                    continue
    except OSError:
        return
    with conn:
        conn.execute("DELETE FROM bars WHERE symbol = ? AND tf = ? AND first_seen IS NULL", (symbol, timeframe))
        conn.executemany(
            "INSERT INTO bars VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(symbol, tf, ts) DO UPDATE SET "
            "open=excluded.open, high=excluded.high, low=excluded.low, close=excluded.close, "
            "volume=excluded.volume, raw=excluded.raw",
            rows,
        )
        conn.execute("INSERT OR REPLACE INTO imports VALUES (?,?,?)", (str(f), st.st_size, st.st_mtime))


def put_bars(symbol: str, timeframe: str, bars: list[OHLCVBar], first_seen: int | None = None) -> int:
    """Barları ekle; zaten olan bar zamanı DEĞİŞMEZ (geçmiş yeniden yazılmaz). Eklenen sayı."""
    if not bars:
        return 0
    with _LOCK:
        conn = _conn()
        _sync_jsonl(conn, symbol, timeframe)
        seen = first_seen if first_seen is not None else _now()
        before = conn.total_changes
        with conn:
            conn.executemany("INSERT OR IGNORE INTO bars VALUES (?,?,?,?,?,?,?,?,?,?)",
                             [_row(b, seen) for b in bars])
        return conn.total_changes - before


def last_ts(symbol: str, timeframe: str) -> datetime | None:
    with _LOCK:
        conn = _conn(create=jsonl_path(symbol, timeframe).exists())
        if conn is None:
            return None
        _sync_jsonl(conn, symbol, timeframe)
        row = conn.execute("SELECT MAX(ts) FROM bars WHERE symbol = ? AND tf = ?", (symbol, timeframe)).fetchone()
    return datetime.fromtimestamp(row[0], UTC) if row and row[0] is not None else None


def signature(symbol: str, timeframe: str) -> tuple | None:
    """Serinin değişip değişmediğini anlamak için ucuz imza: bar sayısı, son bar zamanı,
    son ilk-görülme ve içe alınacak JSONL dosyasının boyu/zamanı."""
    f = jsonl_path(symbol, timeframe)
    try:
        st = f.stat()
        file_sig: tuple | None = (st.st_size, int(st.st_mtime))
    except OSError:
        file_sig = None
    with _LOCK:
        conn = _conn(create=False)
        if conn is None:
            return file_sig and (file_sig, 0, None, None)
        row = conn.execute("SELECT COUNT(*), MAX(ts), MAX(first_seen) FROM bars WHERE symbol = ? AND tf = ?",
                           (symbol, timeframe)).fetchone()
    return (file_sig, *row)


def get_bars(symbol: str, timeframe: str, start: datetime | None = None, end: datetime | None = None,
             as_of: datetime | None = None) -> list[OHLCVBar]:
    """Sıralı barlar; ``as_of`` verilirse yalnız o an bilinenler (nokta-zaman)."""
    with _LOCK:
        conn = _conn(create=jsonl_path(symbol, timeframe).exists())
        if conn is None:
            return []
        _sync_jsonl(conn, symbol, timeframe)
        sql = "SELECT raw FROM bars WHERE symbol = ? AND tf = ?"
        args: list[Any] = [symbol, timeframe]
        if start is not None:
            sql += " AND ts >= ?"
            args.append(_epoch(start))
        if end is not None:
            sql += " AND ts <= ?"
            args.append(_epoch(end))
        if as_of is not None:
            sql += " AND COALESCE(first_seen, ts + ?) <= ?"
            args += [TF_SECONDS.get(timeframe, 0), _epoch(as_of)]
        rows = conn.execute(sql + " ORDER BY ts", args).fetchall()
    out = []
    for (raw,) in rows:
        try:
            out.append(OHLCVBar.model_validate(json.loads(raw)))
        except (json.JSONDecodeError, ValueError):
            continue
    return out


_LATEST_SQL = ("SELECT data FROM features WHERE symbol = ? AND tf = ? AND bar_ts = ? AND version = ? "
               "ORDER BY computed_at DESC LIMIT 1")


def put_feature_rows(rows: list[tuple[str, str, datetime, str, dict[str, Any]]],
                     computed_at: datetime | None = None) -> int:
    """(sembol, TF, bar zamanı, sürüm, özellikler) satırlarını tek işlemde yaz; yalnız
    son revizyondan farklı olanlar yeni revizyon olur. Yazılan satır sayısı."""
    if not rows:
        return 0
    with _LOCK:
        conn = _conn()
        at = _epoch(computed_at) if computed_at else _now()
        n = 0
        with conn:
            for symbol, timeframe, bar_ts, version, data in rows:
                blob = json.dumps(data, ensure_ascii=False, default=str)
                prev = conn.execute(_LATEST_SQL, (symbol, timeframe, _epoch(bar_ts), version)).fetchone()
                if prev is not None and prev[0] == blob:
                    continue
                # Aynı saniyede ikinci revizyon öncekinin yerine geçer (son değer kazanır).
                conn.execute("INSERT OR REPLACE INTO features VALUES (?,?,?,?,?,?)",
                             (symbol, timeframe, _epoch(bar_ts), version, at, blob))
                n += 1
        return n


def put_features(symbol: str, timeframe: str, bar_ts: datetime, version: str, data: dict[str, Any],
                 computed_at: datetime | None = None) -> bool:
    """Bir bar için özellik revizyonu yaz (son revizyonla aynıysa yazılmaz). Yazıldıysa True."""
    return put_feature_rows([(symbol, timeframe, bar_ts, version, data)], computed_at) == 1


def latest_feature_rows(keys: list[tuple[str, str, datetime, str]]) -> dict[tuple, dict[str, Any]]:
    """(sembol, TF, bar zamanı, sürüm) → en son revizyonun özellikleri; olmayan anahtar dönmez."""
    with _LOCK:
        conn = _conn(create=False)
        if conn is None:
            return {}
        out: dict[tuple, dict[str, Any]] = {}
        for key in keys:
            symbol, timeframe, bar_ts, version = key
            row = conn.execute(_LATEST_SQL, (symbol, timeframe, _epoch(bar_ts), version)).fetchone()
            if row is not None:
                out[key] = json.loads(row[0])
        return out


def prune_features(timeframe: str, older_than: datetime) -> int:
    """Bir seride ``older_than``'dan önce hesaplanmış revizyonları sil (türev serisinin saklama süresi)."""
    with _LOCK:
        conn = _conn(create=False)
        if conn is None:
            return 0
        with conn:
            cur = conn.execute("DELETE FROM features WHERE tf = ? AND computed_at < ?",
                               (timeframe, _epoch(older_than)))
        return cur.rowcount


def get_features(symbol: str, timeframe: str, as_of: datetime | None = None, version: str | None = None,
                 limit: int = 200) -> list[dict[str, Any]]:
    """Özellik revizyonları (yeniden eskiye; aynı barda son revizyon önce); ``as_of`` o an
    hesaplanmış olanlarla sınırlar."""
    with _LOCK:
        conn = _conn(create=False)
        if conn is None:
            return []
        sql = "SELECT bar_ts, version, computed_at, data FROM features WHERE symbol = ? AND tf = ?"
        args: list[Any] = [symbol, timeframe]
        if as_of is not None:
            sql += " AND computed_at <= ?"
            args.append(_epoch(as_of))
        if version is not None:
            sql += " AND version = ?"
            args.append(version)
        rows = conn.execute(sql + " ORDER BY bar_ts DESC, computed_at DESC LIMIT ?", [*args, limit]).fetchall()
    return [{"bar_ts": datetime.fromtimestamp(b, UTC).isoformat(), "version": v,
             "computed_at": datetime.fromtimestamp(c, UTC).isoformat(), **json.loads(d)}
            for b, v, c, d in rows]


def stats() -> dict[str, Any]:
    """Depo özeti: dosya boyu, bar ve özellik satırı, kapsanan seri sayısı."""
    with _LOCK:
        conn = _conn(create=False)
        if conn is None:
            return {"bars": 0, "features": 0, "series": 0, "bytes": 0}
        bars = conn.execute("SELECT COUNT(*), COUNT(DISTINCT symbol || '|' || tf) FROM bars").fetchone()
        feats = conn.execute("SELECT COUNT(*) FROM features").fetchone()[0]
    return {"bars": bars[0], "series": bars[1], "features": feats, "bytes": db_path().stat().st_size}


__all__ = ["TF_SECONDS", "close_all", "db_path", "get_bars", "get_features", "jsonl_path", "last_ts",
           "latest_feature_rows", "prune_features", "put_bars", "put_feature_rows", "put_features", "signature",
           "stats"]

"""R1 — disk snapshot store (gerçek replay temeli).

Karar/dashboard snapshot'larını disk'e **atomik** yazar; replay endpoint'leri
buradan okur. Sahte backtest YOK — yalnızca gerçekten kaydedilmiş state inspect
edilir.

PAPER_SAFE / NO_EXECUTION: store hiçbir emir üretmez, hiçbir karar hesaplamaz,
RiskGate'i çağırmaz, live provider'a gitmez. Yalnızca dict yazar/okur.

Kurallar:
- Depo tek SQLite dosyası (`<SNAPSHOT_STORE_PATH>/snapshots.sqlite`, hedef mimari st_ts):
  gövde zlib ile sıkıştırılmış JSON (~10 kat küçük), zaman anahtarı ve id indeksli;
  yazım tek işlem (yarım kayıt görünmez).
- Klasöre bırakılan eski `<ts>__<id>.json` dosyaları ilk erişimde içe alınır ve
  silinir (taşıma); okunamayan dosya `.bad` olur, crash yok.
- `latest()` en yeni okunabilir snapshot'ı döner; `get(id)` id ile okur.
- Testte `SNAPSHOT_STORE_PATH` env'i temp dir'e ayarlanır; live data gerekmez.

ARCHITECTURE §3'te `packages/data/snapshot_store.py` olarak zaten tanımlıydı;
bu modül o sözleşmeyi dolduruyor (yeni mimari katman değil).
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import zlib
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

SCHEMA_VERSION = 1
DEFAULT_DIR = "data/runtime/snapshots"
DEFAULT_MAX_SNAPSHOTS = 500
DB_NAME = "snapshots.sqlite"

_SAFE = re.compile(r"[^A-Za-z0-9_.-]")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, ts_key TEXT NOT NULL, snapshot_id TEXT NOT NULL,
  generated_at TEXT, recorded_at INTEGER NOT NULL, body BLOB NOT NULL);
CREATE INDEX IF NOT EXISTS snapshots_ts ON snapshots(ts_key, seq);
CREATE INDEX IF NOT EXISTS snapshots_id ON snapshots(snapshot_id);
"""


def _dir() -> Path:
    return Path(os.environ.get("SNAPSHOT_STORE_PATH", DEFAULT_DIR))


def _max_snapshots() -> int:
    try:
        return max(1, int(os.environ.get("SNAPSHOT_STORE_MAX", DEFAULT_MAX_SNAPSHOTS)))
    except ValueError:
        return DEFAULT_MAX_SNAPSHOTS


def _safe_id(snapshot_id: str) -> str:
    """Path-traversal güvenli parça ('snap::abc' → 'snap__abc')."""
    return _SAFE.sub("_", snapshot_id or "unknown")[:80]


def _ts_key(generated_at: str) -> str:
    """Leksikografik sıralanabilir zaman anahtarı (bozuk girdiye toleranslı)."""
    return _SAFE.sub("", generated_at or "")[:32] or "00000000"


def _connect(create: bool) -> sqlite3.Connection | None:
    d = _dir()
    db = d / DB_NAME
    legacy = d.exists() and any(d.glob("*.json"))
    if not db.exists() and not (create or legacy):
        return None
    try:
        d.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db, timeout=30)
        conn.executescript(_SCHEMA)
        if legacy:
            _import_files(conn, d)
    except (OSError, sqlite3.Error):
        return None  # kilit/disk hatası: okuyan "kayıt yok" görür, çağıran patlamaz
    return conn


def _import_files(conn: sqlite3.Connection, d: Path) -> None:
    """Eski dosya deposunu taşı: okunan dosya tabloya girer ve silinir."""
    for src in sorted(d.glob("*.json")):
        p = src.with_suffix(".importing")
        try:
            src.replace(p)  # sahiplen: aynı anda taşıyan ikinci süreç dosyayı bulamaz, ikilenmez
        except OSError:
            continue
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(doc, dict) or not doc.get("snapshot_id"):
                raise ValueError("not a snapshot")
        except (OSError, ValueError, UnicodeDecodeError):
            try:
                p.replace(p.with_suffix(".bad"))
            except OSError:
                pass
            continue
        with conn:
            conn.execute("INSERT INTO snapshots (ts_key, snapshot_id, generated_at, recorded_at, body) "
                         "VALUES (?,?,?,?,?)", (p.name.split("__", 1)[0], str(doc["snapshot_id"]),
                                                str(doc.get("generated_at") or ""), int(p.stat().st_mtime),
                                                _pack(doc)))
        p.unlink(missing_ok=True)


def _pack(doc: dict) -> bytes:
    return zlib.compress(json.dumps(doc, ensure_ascii=False, default=str).encode("utf-8"), 6)


def _unpack(blob: bytes) -> dict | None:
    try:
        data = json.loads(zlib.decompress(blob).decode("utf-8"))
    except (zlib.error, ValueError, UnicodeDecodeError):
        return None  # bozuk → atla (crash yok)
    return data if isinstance(data, dict) else None


def _first(sql: str, args: tuple = ()) -> dict | None:
    conn = _connect(create=False)
    if conn is None:
        return None
    with closing(conn):
        try:
            for (blob,) in conn.execute(sql, args):
                doc = _unpack(blob)
                if doc is not None:
                    return doc
        except sqlite3.Error:
            return None
    return None


def _all(sql: str, args: tuple = ()) -> list[dict]:
    conn = _connect(create=False)
    if conn is None:
        return []
    with closing(conn):
        try:
            return [d for (blob,) in conn.execute(sql, args) if (d := _unpack(blob)) is not None]
        except sqlite3.Error:
            return []


def record(payload: dict) -> str | None:
    """Snapshot'ı tek işlemde yazar; snapshot_id döner (başarısızsa None).

    Aynı snapshot_id zaten en güncel kayıtsa tekrar yazmaz (tick tekrarında
    çoğalmayı önler). Store yazımı ASLA çağıranı patlatmaz.
    """
    if not isinstance(payload, dict):
        return None
    sid = str(payload.get("snapshot_id") or "")
    if not sid:
        return None
    body = dict(payload)
    body.setdefault("schema_version", SCHEMA_VERSION)
    gen = str(body.get("generated_at") or "")
    try:
        conn = _connect(create=True)
        if conn is None:
            return None
        with closing(conn):
            last = conn.execute("SELECT snapshot_id FROM snapshots ORDER BY ts_key DESC, seq DESC LIMIT 1").fetchone()
            if last is not None and last[0] == sid:
                return sid  # zaten en güncel — duplicate yazma
            with conn:
                conn.execute("INSERT INTO snapshots (ts_key, snapshot_id, generated_at, recorded_at, body) "
                             "VALUES (?,?,?,?,?)", (_ts_key(gen), sid, gen, int(time.time()), _pack(body)))
                conn.execute("DELETE FROM snapshots WHERE seq NOT IN (SELECT seq FROM snapshots "
                             "ORDER BY ts_key DESC, seq DESC LIMIT ?)", (_max_snapshots(),))
    except (OSError, sqlite3.Error):
        return None
    return sid


def latest() -> dict | None:
    """En yeni OKUNABİLİR snapshot (bozuk kayıtlar atlanır)."""
    return _first("SELECT body FROM snapshots ORDER BY ts_key DESC, seq DESC")


def get(snapshot_id: str) -> dict | None:
    """Verilen snapshot_id için en yeni okunabilir kayıt; yoksa None."""
    return _first("SELECT body FROM snapshots WHERE snapshot_id = ? ORDER BY ts_key DESC, seq DESC",
                  (str(snapshot_id),))


def count() -> int:
    """Depodaki snapshot sayısı."""
    conn = _connect(create=False)
    if conn is None:
        return 0
    with closing(conn):
        try:
            return int(conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0])
        except sqlite3.Error:
            return 0


def all_docs() -> list[dict]:
    """Tüm OKUNABİLİR snapshot'lar kronolojik (en eski → en yeni) sırada.

    R2 replay/backtest runner buradan okur; bozuk kayıtlar atlanır. Live data
    refetch YOK — yalnızca diskten.
    """
    return _all("SELECT body FROM snapshots ORDER BY ts_key, seq")


def _key(ts: datetime) -> str:
    return ts.astimezone(UTC).strftime("%Y-%m-%dT%H%M%S")


def nearest(target: datetime, *, side: str, max_gap_seconds: float) -> dict | None:
    """`target`'a en yakın snapshot — `side="before"` (<= target) ya da `"after"`;
    `max_gap_seconds` dışındaysa None. Olay-sonrası takibin geriye dönük ölçümü için."""
    if target.tzinfo is None:
        target = target.replace(tzinfo=UTC)
    gap = timedelta(seconds=max_gap_seconds)
    if side == "before":
        return _first("SELECT body FROM snapshots WHERE substr(ts_key,1,17) BETWEEN ? AND ? "
                      "ORDER BY ts_key DESC, seq DESC", (_key(target - gap), _key(target)))
    return _first("SELECT body FROM snapshots WHERE substr(ts_key,1,17) BETWEEN ? AND ? "
                  "ORDER BY ts_key, seq", (_key(target), _key(target + gap)))


def recent(n: int) -> list[dict]:
    """En yeni `n` okunabilir snapshot (yeniden eskiye)."""
    return _all("SELECT body FROM snapshots ORDER BY ts_key DESC, seq DESC LIMIT ?", (max(0, int(n)),))


def list_ids() -> list[str]:
    conn = _connect(create=False)
    if conn is None:
        return []
    with closing(conn):
        try:
            return [r[0] for r in conn.execute("SELECT snapshot_id FROM snapshots ORDER BY ts_key, seq")]
        except sqlite3.Error:
            return []


def status() -> dict:
    """Store özeti — replay endpoint/panel için (read-only)."""
    latest_doc = latest()
    db = _dir() / DB_NAME
    return {
        "snapshot_count": count(),
        "latest_snapshot_id": (latest_doc or {}).get("snapshot_id"),
        "latest_generated_at": (latest_doc or {}).get("generated_at"),
        "schema_version": SCHEMA_VERSION,
        "store_dir": str(_dir()),
        "store_bytes": db.stat().st_size if db.exists() else 0,
    }


__all__ = [
    "SCHEMA_VERSION",
    "all_docs",
    "count",
    "get",
    "latest",
    "list_ids",
    "nearest",
    "recent",
    "record",
    "status",
]

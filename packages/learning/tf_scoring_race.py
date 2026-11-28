"""Teknik oy YARIŞI (İZOLE, salt-gözlem).

v4 (owner formülü, 12 Temmuz 2026) 31 Ekim 2026'dan beri canlı karara girmiyor (b07de72);
canlı teknik oy zemin motorudur (consensus touche). Bu modül her yeni konuşan-bar
kapanışında v4, yedek motor ve CANLI oyun yönünü fiyat damgasıyla DEFTERE yazar, ufuk
dolunca gerçekleşen ileri-getiriyle ÇÖZER ve şu satırları puanlar:

    live         canlı teknik oy (karar kaydındaki touche skoru, |skor−50| > 5)
    v4           owner formülü (gölge)
    backup       touche_backup (v2 motor, gölge)
    baseline     hep yukarı (al-tut)
    always_down  hep aşağı
    placebo      canlı oyun long/short oranında rastgele yön (satıra bağlı, tekrarlanabilir)

Hüküm (race_status) v4 ile canlı oyun isabet farkının gün kümeli %95 aralığına bakar:
V4_AHEAD (alt sınır > 0), V4_BEHIND (üst sınır < 0), NO_DIFFERENCE, örneklem azsa
COLLECTING. Ayrıca her satırın piyasa yönünü (hep yukarı ya da hep aşağının iyisi)
geçip geçmediği yazılır. v4'ü canlıya almak owner kararıdır (karar çekirdeği); burada
OTOMATİK hiçbir şey yok. (26 Kasım 2026'ya dek yarış canlı oyu hiç ölçmüyordu ve tabanı
yalnız al-tuttu; düşen piyasada "V4_AHEAD" yanıltıcıydı.)

Sözleşme:
- Defter append-only JSONL; çözüm STATELESS: rapor her koşuda son N satırı arşive karşı
  yeniden çözer. Eski satırlara canlı oy bir kez karar kaydından eklenir.
- Karneyle AYNI birleşik pencere (arşiv + canlı) + AYNI ufuk → tutarlı ölçüm.
- ASLA raise etmez; canlı skora/karara/paper'a SIFIR dokunuş.

PAPER_SAFE / NO_EXECUTION.
"""
from __future__ import annotations

import hashlib
import json
import os
import random
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path

from packages.data.registry.loader import load_thresholds
from packages.learning import promotion_rail as rail
from packages.learning import tf_scoring_shadow
from packages.ops.store import write_text_atomic

_LEDGER = "data/runtime/tf_scoring_race.jsonl"
_REPORT = "data/runtime/tf_scoring_race_report.json"
_ENGINE = "tf_scoring_race_v2"

# Konuşan TF → ileri-getiri ufku (bar). subsignal_scorecard._HORIZON ile AYNI
# değerler (aynı ölçüm bilimi); konuşmacı yalnız 1d/4h olur.
_HORIZON = {"1d": 5, "4h": 6}
# Rejim → konuşan TF (v2.regime_directed ile aynı eşleme).
_SPEAKER = {"UP": "1d", "DOWN": "4h"}
# Çözümde okunacak azami satır (defter büyüse de bellek/pencere sınırlı).
_MAX_READ = 5000

# Canlı oyun "kararsız" bandı: touche skoru 50±5 içindeyse yön çağrısı sayılmaz.
_LIVE_NEUTRAL = 0.1
# Gün kümeli bootstrap tekrar sayısı (tohumlu, tekrarlanabilir).
_BOOT = 1000

_DEFAULTS = {
    "min_resolved": 30,       # kararlı çözülmüş v4 çağrısı (verdict eşiği)
    "neutral_band_pct": 0.5,  # |ileri-getiri| bu bandın altındaysa "kararsız" (elenir)
}


def cfg() -> dict:
    try:
        raw = load_thresholds().get("tf_scoring_race") or {}
        return {
            "min_resolved": max(1, int(raw.get("min_resolved", _DEFAULTS["min_resolved"]))),
            "neutral_band_pct": max(
                0.0, float(raw.get("neutral_band_pct", _DEFAULTS["neutral_band_pct"]))
            ),
        }
    except (OSError, KeyError, ValueError, TypeError):
        return dict(_DEFAULTS)


def ledger_path() -> Path:
    return Path(os.environ.get("TF_SCORING_RACE_LEDGER", _LEDGER))


def report_path() -> Path:
    return Path(os.environ.get("TF_SCORING_RACE_REPORT", _REPORT))


# ── defter yazımı ────────────────────────────────────────────────────────────

def _tail(path: Path, limit: int) -> list[str]:
    """Dosyanın son `limit` satırı (sondan chunk'la; tam-dosya okuma yok)."""
    try:
        size = path.stat().st_size
    except OSError:
        return []
    if size == 0:
        return []
    chunks: list[bytes] = []
    newlines = 0
    try:
        with path.open("rb") as fh:
            pos = size
            while pos > 0 and newlines <= limit:
                step = min(1_048_576, pos)
                pos -= step
                fh.seek(pos)
                chunk = fh.read(step)
                chunks.append(chunk)
                newlines += chunk.count(b"\n")
    except OSError:
        return []
    data = b"".join(reversed(chunks)).decode("utf-8", errors="replace")
    return data.splitlines()[-max(1, limit):]


def read_ledger(limit: int = _MAX_READ) -> list[dict]:
    """Son `limit` defter satırı (en yeni en sonda); bozuk satır atlanır."""
    path = ledger_path()
    if not path.exists():
        return []
    out: list[dict] = []
    for line in _tail(path, limit):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def _live_votes(now: datetime | None = None, days: int = 1) -> dict[tuple[str, str], tuple[str, float]]:
    """Canlı teknik oy: karar kaydında her (sembol, TF) için touche modül skoru (0–100) ve
    damgası; son `days` gün + bugün, en yeni değer kazanır."""
    from packages.decision import record

    now = now or datetime.now(UTC)
    out: dict[tuple[str, str], tuple[str, float]] = {}
    for back in range(days, -1, -1):
        day = (now - timedelta(days=back)).date().isoformat()
        for rec in record.load_day(day):
            ts = str(rec.get("ts") or "")
            for cell in rec.get("cells") or []:
                for mod in cell.get("modules") or []:
                    if mod.get("name") == "touche" and mod.get("score") is not None:
                        out[(cell.get("symbol"), cell.get("timeframe"))] = (ts, float(mod["score"]))
    return out


def _live_dir(votes: dict, symbol: str, tf: str, at: str) -> float | None:
    """`at` anındaki canlı oy yönü (−1..+1): o anda ya da öncesinde, en çok 3 saat eski."""
    hit = votes.get((symbol, tf))
    if hit is None:
        return None
    ts, score = hit
    try:
        if ts > at or (datetime.fromisoformat(at) - datetime.fromisoformat(ts)).total_seconds() > 3 * 3600:
            return None
    except (TypeError, ValueError):
        return None
    return round((score - 50.0) / 50.0, 4)


def append_ledger(artifact: dict | None = None) -> int:
    """Üretici artifact'ından her sembolün konuşan-bar çağrısını deftere ekle.

    (symbol, speaker_tf, bar_ts) bazında DEDUPE: aynı bar için ikinci kez yazmaz
    (5-dk cycle'lar aynı barı tekrar tekrar üretir). Yalnız yeni kapanan bar →
    yeni satır. best-effort; asla raise etmez. Eklenen satır sayısını döner."""
    if artifact is None:
        artifact = _load_producer_artifact()
    per_symbol = (artifact or {}).get("per_symbol") or {}
    if not per_symbol:
        return 0
    recent = read_ledger(200)
    seen = {(r.get("symbol"), r.get("speaker_tf"), r.get("bar_ts")) for r in recent}
    votes = _live_votes()
    now_iso = datetime.now(UTC).isoformat()
    rows: list[dict] = []
    for sym, r in per_symbol.items():
        if r.get("status") != "OK":
            continue
        v4_dir = r.get("direction_v4")
        backup_dir = r.get("direction_backup")
        if v4_dir is None and backup_dir is None:
            continue  # iki motor da yön üretemedi → yazacak bir şey yok
        regime = ((r.get("regime") or {}).get("regime")) if r.get("regime") else None
        speaker = r.get("speaker_tf") or _SPEAKER.get(regime or "")
        mark = (r.get("bar_marks") or {}).get(speaker or "")
        if not speaker or not mark or mark.get("close") in (None, 0):
            continue
        key = (sym, speaker, mark.get("ts"))
        if key in seen:
            continue
        seen.add(key)
        rows.append({
            "ts": now_iso,
            "symbol": sym,
            "speaker_tf": speaker,
            "regime": regime,
            "bar_ts": mark.get("ts"),
            "price_at": mark.get("close"),
            "v4_dir": v4_dir,          # owner formülü (gölge)
            "backup_dir": backup_dir,  # yedek motor (gölge)
            "live_dir": _live_dir(votes, sym, speaker, now_iso),  # canlı teknik oy
        })
    if rows:
        _write_ledger(rows)
    return len(rows)


def _write_ledger(rows: list[dict]) -> None:
    try:
        path = ledger_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass  # gözlem ASLA cycle'ı kesmez


def backfill_live(rows: list[dict] | None = None) -> int:
    """Canlı oy alanı olmayan eski satırlara (26 Kasım 2026 öncesi) bir kez karar kaydından
    canlı oyu ekler ve defteri atomik yeniden yazar. Kayıt yoksa alan None olur (bir
    daha denenmez). Eklenen (None olmayan) satır sayısını döner; asla raise etmez."""
    try:
        path = ledger_path()
        if not path.exists():
            return 0
        lines = path.read_text(encoding="utf-8").splitlines()
        objs = []
        for line in lines:
            try:
                obj = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                continue
            if isinstance(obj, dict):
                objs.append(obj)
        todo = [o for o in objs if "live_dir" not in o]
        if not todo:
            return 0
        from packages.decision import record

        events: list[tuple[str, str, str, float]] = []
        days = sorted({str(o.get("ts", ""))[:10] for o in todo if o.get("ts")})
        if days:
            start = datetime.fromisoformat(days[0]) - timedelta(days=1)
            day = start
            end = datetime.fromisoformat(days[-1])
            while day <= end:
                for rec in record.load_day(day.date().isoformat()):
                    ts = str(rec.get("ts") or "")
                    for cell in rec.get("cells") or []:
                        for mod in cell.get("modules") or []:
                            if mod.get("name") == "touche" and mod.get("score") is not None:
                                events.append((ts, cell.get("symbol"), cell.get("timeframe"), float(mod["score"])))
                day += timedelta(days=1)
        events.sort()
        filled = 0
        latest: dict = {}
        j = 0
        for o in sorted(todo, key=lambda r: str(r.get("ts", ""))):
            at = str(o.get("ts", ""))
            while j < len(events) and events[j][0] <= at:
                ts, sym, tf, score = events[j]
                latest[(sym, tf)] = (ts, score)
                j += 1
            o["live_dir"] = _live_dir(latest, o.get("symbol"), o.get("speaker_tf"), at)
            filled += o["live_dir"] is not None
        write_text_atomic(path, "".join(json.dumps(o, ensure_ascii=False) + "\n" for o in objs))
        return filled
    except Exception:  # gözlem ASLA cycle'ı kesmez
        return 0


def _load_producer_artifact() -> dict:
    try:
        path = tf_scoring_shadow.artifact_path()
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    return {}


# ── çözümleme + puanlama ─────────────────────────────────────────────────────

@lru_cache(maxsize=512)
def _bars(symbol: str, tf: str) -> tuple[list, dict[str, int]]:
    """Sembol+TF barlarını BİR KEZ yükle (tur-içi memo).

    Defter binlerce satır olsa da aynı (sembol, tf) için tek okuma yapılır —
    satır-başına `get_bars` çağrısı (her çağrıda arşiv okuma/yazma) 68 sn
    sürüyordu. `ts→indeks` eşlemesiyle de satır çözümü O(1) olur (doğrusal
    tarama yok). `evaluate()` başında cache temizlenir (taze veri)."""
    from packages.data.providers.ohlcv import get_bars, history

    try:
        bars = history.merged(history.load(symbol, tf), get_bars(symbol, tf) or [])
    except Exception:
        bars = []
    return bars, {b.ts.isoformat(): i for i, b in enumerate(bars)}


def _forward_pct(row: dict) -> float | None:
    """Defter satırının konuşan-bar'ından `H` bar sonraki gerçekleşen ileri-getiri
    (%). Arşivde yeterli ileri bar yoksa None (henüz ÇÖZÜLMEDİ — dürüst)."""
    tf = row.get("speaker_tf")
    horizon = _HORIZON.get(tf or "")
    base = row.get("price_at")
    if horizon is None or not base:
        return None
    try:
        bars, index = _bars(row["symbol"], tf)
    except Exception:
        return None
    idx = index.get(row.get("bar_ts"))
    if idx is None or idx + horizon >= len(bars):
        return None
    fwd = bars[idx + horizon].close
    return (fwd - base) / base * 100.0


def _sign(x: float | None) -> int:
    if x is None or x == 0:
        return 0
    return 1 if x > 0 else -1


def _blank_design() -> dict:
    return {"decisive": 0, "hits": 0, "returns": []}


_NAMES = ("live", "v4", "backup", "baseline", "always_down", "placebo")


def _live_call(row: dict) -> int:
    d = row.get("live_dir")
    if d is None or abs(float(d)) <= _LIVE_NEUTRAL:
        return 0
    return 1 if d > 0 else -1


def _placebo_call(row: dict, p_up: float) -> int:
    """Satıra bağlı (sembol + bar) tekrarlanabilir rastgele yön; long olasılığı = canlı
    oyun long payı."""
    h = hashlib.sha1(f"{row.get('symbol')}|{row.get('bar_ts')}".encode()).hexdigest()[:8]
    return 1 if int(h, 16) / 2**32 < p_up else -1


def _score(rows: list[dict], band: float) -> dict:
    """Çözülebilen satırları altı tasarım için puanla. `band` altı hareket kararsız
    (elenir — düz piyasada yön çağrısı notlanamaz). Bir motor o satırda yön
    üretmemişse (sign 0) o satırı atlar (dürüst sayım). Gün kümeli bootstrap için
    gün başına v4 ve canlı isabet/sayı da toplanır."""
    designs = {n: _blank_design() for n in _NAMES}
    per_regime: dict[str, dict] = {}
    by_day: dict[str, dict[str, list[int]]] = {}
    resolved = 0
    solved: list[tuple[dict, float]] = []
    for row in rows:
        fwd = _forward_pct(row)
        if fwd is None:
            continue
        resolved += 1
        if abs(fwd) < band:
            continue  # kararsız — hiçbir tasarım notlanmaz
        solved.append((row, fwd))
    live_calls = [_live_call(r) for r, _ in solved]
    decisive_live = [c for c in live_calls if c != 0]
    p_up = (sum(1 for c in decisive_live if c > 0) / len(decisive_live)) if decisive_live else 0.5
    for (row, fwd), live in zip(solved, live_calls, strict=True):
        calls = {
            "live": live,
            "v4": _sign(row.get("v4_dir")),
            "backup": _sign(row.get("backup_dir")),
            "baseline": 1,       # hep yukarı (al-tut)
            "always_down": -1,   # hep aşağı
            "placebo": _placebo_call(row, p_up),
        }
        day = str(row.get("bar_ts") or "")[:10]
        dbucket = by_day.setdefault(day, {"v4": [0, 0], "live": [0, 0]})
        reg = row.get("regime") or "?"
        rbucket = per_regime.setdefault(reg, {n: _blank_design() for n in _NAMES})
        for name, call in calls.items():
            if call == 0:
                continue  # yön yok → o motor bu satırı atlar
            aligned = fwd if call > 0 else -fwd
            for tgt in (designs[name], rbucket[name]):
                tgt["decisive"] += 1
                tgt["hits"] += 1 if aligned > 0 else 0
                tgt["returns"].append(aligned)
            if name in dbucket:
                dbucket[name][0] += 1 if aligned > 0 else 0
                dbucket[name][1] += 1
    return {
        "resolved": resolved,
        "by_day": by_day,
        "designs": {k: _summ(v) for k, v in designs.items()},
        "per_regime": {
            reg: {k: _summ(v) for k, v in d.items()} for reg, d in sorted(per_regime.items())
        },
    }


def _summ(d: dict) -> dict:
    n = d["decisive"]
    returns = d["returns"]
    return {
        "decisive": n,
        "hits": d["hits"],
        "hit_rate": round(d["hits"] / n, 4) if n else None,
        "avg_return_pct": round(sum(returns) / n, 4) if n else None,
    }


def _diff_ci(by_day: dict[str, dict[str, list[int]]]) -> tuple[float, float] | None:
    """v4 eksi canlı isabet farkının gün kümeli %95 bootstrap aralığı (tohumlu)."""
    days = [d for d, v in by_day.items() if v["v4"][1] and v["live"][1]]
    if len(days) < 5:
        return None
    rng = random.Random(7)
    diffs = []
    for _ in range(_BOOT):
        smp = [by_day[d] for d in rng.choices(days, k=len(days))]
        v4h, v4n = sum(x["v4"][0] for x in smp), sum(x["v4"][1] for x in smp)
        lh, ln = sum(x["live"][0] for x in smp), sum(x["live"][1] for x in smp)
        diffs.append(v4h / v4n - lh / ln)
    diffs.sort()
    return round(diffs[int(0.025 * _BOOT)], 4), round(diffs[int(0.975 * _BOOT) - 1], 4)


def evaluate() -> dict:
    """Yarış raporu (pure-ish; defter + arşiv okur). Owner girdisi; otomatik aksiyon YOK.

    `race_status`: COLLECTING (v4 ya da canlı örneklemi eşik altı) | V4_AHEAD (v4−canlı
    isabet farkının gün kümeli %95 alt sınırı > 0) | V4_BEHIND (üst sınır < 0) |
    NO_DIFFERENCE."""
    c = cfg()
    _bars.cache_clear()  # tur-içi memo: bu koşu için taze barlar
    rows = read_ledger()
    scored = _score(rows, c["neutral_band_pct"])
    designs = scored["designs"]
    v4_d, bak_d, base_d, live_d = designs["v4"], designs["backup"], designs["baseline"], designs["live"]
    market = max((designs["baseline"]["hit_rate"] or 0.0), (designs["always_down"]["hit_rate"] or 0.0))

    beats_backup = _beats(v4_d["avg_return_pct"], bak_d["avg_return_pct"])
    beats_baseline = _beats(v4_d["avg_return_pct"], base_d["avg_return_pct"])
    beats_live = _beats(v4_d["hit_rate"], live_d["hit_rate"])
    beats_market = {n: (None if designs[n]["hit_rate"] is None else designs[n]["hit_rate"] > market)
                    for n in ("live", "v4", "backup", "placebo")}
    ci = _diff_ci(scored["by_day"])
    # Canlı oy yalnız karar kaydının başladığı 30 Ekim 2026'dan beri ölçülebilir; adil kıyas
    # için aynı satırlarda (canlı oyu bilinen) tasarımlar ayrıca.
    same = _score([r for r in rows if r.get("live_dir") is not None], c["neutral_band_pct"])["designs"]

    if min(v4_d["decisive"], live_d["decisive"]) < c["min_resolved"] or ci is None:
        race_status = "COLLECTING"
    elif ci[0] > 0:
        race_status = "V4_AHEAD"
    elif ci[1] < 0:
        race_status = "V4_BEHIND"
    else:
        race_status = "NO_DIFFERENCE"

    checks = {
        "resolved_decisive": rail.count_check(v4_d["decisive"], c["min_resolved"]),
        "ci_disjoint": rail.wilson_check(
            v4_d["hits"], v4_d["decisive"], rate_key="v4_hit_rate"
        ),
    }
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "engine": _ENGINE,
        # Anahtar `race_status` (endpoint zarfının OK/NO_DATA `status`'uyla
        # çakışmasın — worker-meta *_status deseni).
        "race_status": race_status,
        "ledger_rows": len(rows),
        "resolved": scored["resolved"],
        "designs": designs,
        "per_regime": scored["per_regime"],
        "beats_backup": beats_backup,
        "beats_baseline": beats_baseline,
        "beats_live": beats_live,
        "market_hit_rate": round(market, 4),
        "beats_market": beats_market,
        "v4_minus_live_ci": list(ci) if ci else None,
        "same_rows": {n: same[n] for n in ("live", "v4", "baseline", "always_down", "placebo")},
        "checks": checks,
        "config": c,
        "note": (
            "v4 31 Ekim 2026'dan beri gölgede; canlı teknik oy zemin motoru (touche). "
            "Karne: v4 canlıdan iyi mi (gün kümeli %95 aralık), ikisi piyasa yönünü "
            "(hep yukarı / hep aşağının iyisi) ve plaseboyu geçiyor mu. v4'ü canlıya "
            "almak owner kararı (karar çekirdeği). Otomatik aksiyon YOK."
        ),
    }


def _beats(a: float | None, b: float | None) -> bool | None:
    if a is None or b is None:
        return None
    return a > b


def _write_report(payload: dict) -> None:
    try:
        path = report_path()
        write_text_atomic(path, json.dumps(payload, ensure_ascii=False, indent=2))
    except OSError:
        pass


def run() -> dict:
    """learning_worker adımı (üreticiyle AYNI kapı): defteri güncelle → çöz +
    raporla → yaz. Üretici flag'i KAPALIYKEN tam no-op. Rapor yazar, karar
    vermez (geri-alma owner'ın tek-satır flag'i)."""
    if not tf_scoring_shadow.enabled():
        return {"status": "DISABLED"}
    backfilled = backfill_live()
    appended = append_ledger()
    report = evaluate()
    _write_report(report)
    return {
        "status": "OK",
        "appended": appended,
        "backfilled_live": backfilled,
        "ledger_rows": report["ledger_rows"],
        "resolved": report["resolved"],
        "race_status": report["race_status"],
    }


__all__ = [
    "append_ledger",
    "backfill_live",
    "cfg",
    "evaluate",
    "ledger_path",
    "read_ledger",
    "report_path",
    "run",
]

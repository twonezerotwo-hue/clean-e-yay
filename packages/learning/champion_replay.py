"""Şampiyon / aday kayıttan replay (hedef mimari ln_champ) — salt ölçüm.

Bekleyen ağırlık önerisi (aday), karar kaydındaki GERÇEK modül skorlarıyla yeniden
oynatılır ve canlı ağırlıkla (şampiyon) aynı örneklerde kıyaslanır. İkinci bir
karar hattı yoktur; aday hiçbir şeyi değiştirmez, sonuç owner'ın terfi kararına
kanıttır (Iron Law 6).

Örnek: her (sembol, TF, bar) için o bardaki ilk kayıt (bar başına bir örnek).
Hücrenin rejimi, kayıttaki normalize ağırlıkların hangi sürüm × rejim tablosuna
uyduğundan çıkarılır (uymayan hücre sayılmaz). Şampiyon bugünkü canlı ağırlık,
aday öneri; ikisi de aynı kayıtlı modül skorlarına uygulanır. Kayıttaki ağırlıkla
yeniden hesaplanan skorun kayıtlı yönle uyumu (`recompute_agreement`) replay'in
sadakat ölçüsüdür. Yön: skor ≥ 55 long, ≤ 45 short.
Sonuç: alt-sinyal karnesiyle aynı ufuktaki kapanış getirisi; ufukta gürültü
bandından küçük hareket sayılmaz. İsabet aday, şampiyon, aynı long payıyla
rastgele yön (plasebo) ve 'hep aşağı' için yan yana; aday − şampiyon farkı gün
kümeli %95 bootstrap aralığıyla.
"""
from __future__ import annotations

import bisect
import hashlib
import json
import os
import random
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from packages.data.registry.loader import CONFIG_DIR
from packages.ops.store import write_text_atomic

_ENGINE = "champion_replay_v1"
HORIZON = {"15m": 8, "1h": 8, "4h": 6, "1d": 5}          # alt-sinyal karnesiyle aynı
NOISE_BAND_PCT = {"15m": 0.1, "1h": 0.2, "4h": 0.5, "1d": 0.5}
BULL, BEAR = 55.0, 45.0
MATCH_TOL = 0.02
MIN_SAMPLES = 200


def _out_path() -> Path:
    return Path(os.environ.get("CHAMPION_REPLAY_PATH", "data/runtime/champion_replay.json"))


def _weight_tables() -> list[dict[str, dict[str, float]]]:
    tables = []
    for f in sorted(CONFIG_DIR.glob("weights_v*.yaml")):
        try:
            regs = (yaml.safe_load(f.read_text(encoding="utf-8")) or {}).get("regimes") or {}
        except (OSError, yaml.YAMLError):
            continue
        tables.append({r: {m: float(w) for m, w in (ws or {}).items()} for r, ws in regs.items()})
    return tables


def _norm(ws: dict[str, float], names: list[str]) -> dict[str, float] | None:
    tot = sum(ws.get(n, 0.0) for n in names)
    return {n: ws.get(n, 0.0) / tot for n in names} if tot > 0 else None


def infer_regime(cell_w: dict[str, float], tables: list[dict[str, dict[str, float]]]) -> str | None:
    names = sorted(cell_w)
    best, best_d = None, MATCH_TOL
    for table in tables:
        for regime, ws in table.items():
            nw = _norm(ws, names)
            if nw is None:
                continue
            d = sum(abs(nw[n] - cell_w[n]) for n in names)
            if d <= best_d:
                best, best_d = regime, d
    return best


def _score(weights: dict[str, float], scores: dict[str, float | None]) -> float | None:
    tot = sum(weights.get(n, 0.0) for n in scores)
    if tot <= 0:
        return None
    return sum(weights.get(n, 0.0) * (50.0 if s is None else float(s)) for n, s in scores.items()) / tot


def _call(score: float | None) -> int:
    if score is None:
        return 0
    return 1 if score >= BULL else (-1 if score <= BEAR else 0)


def _hit(rows: list[dict], key: str) -> list:
    """[yön verilen örnek sayısı, isabet]."""
    d = [r for r in rows if r[key] != 0]
    return [len(d), round(sum((r["ret"] > 0) == (r[key] > 0) for r in d) / len(d), 4)] if d else [0, None]


def samples(records: list[dict], candidate: dict[str, dict[str, float]], bars_of,
            champion: dict[str, dict[str, float]]) -> list[dict]:
    """Kayıtlardan bar başına bir örnek: şampiyon ve aday yönü + ileri getiri."""
    tables = _weight_tables()
    seen: set[tuple] = set()
    rows: list[dict] = []
    for rec in records:
        try:
            t = datetime.fromisoformat(str(rec["ts"]).replace("Z", "+00:00"))
        except (KeyError, ValueError):
            continue
        for c in rec.get("cells") or []:
            sym, tf = c.get("symbol"), c.get("timeframe")
            if tf not in HORIZON or not c.get("modules"):
                continue
            ts_list, closes = bars_of(sym, tf)
            k = bisect.bisect_right(ts_list, t) - 1
            if k < 0 or (sym, tf, k) in seen or k + HORIZON[tf] >= len(closes):
                continue
            seen.add((sym, tf, k))
            cell_w = {m["name"]: float(m.get("weight") or 0.0) for m in c["modules"]}
            scores = {m["name"]: m.get("score") for m in c["modules"]}
            regime = infer_regime(cell_w, tables) if sum(cell_w.values()) > 0 else None
            if regime is None or regime not in candidate or regime not in champion:
                continue
            ret = (closes[k + HORIZON[tf]] / closes[k] - 1.0) * 100.0
            if abs(ret) < NOISE_BAND_PCT[tf]:
                continue
            rows.append({
                "tf": tf, "sym": sym, "k": k, "day": str(rec["ts"])[:10], "regime": regime, "ret": ret,
                "champion": _call(_score(champion[regime], scores)),
                "replayed": _call(_score(cell_w, scores)), "recorded": _call(c.get("score")),
                "candidate": _call(_score(candidate[regime], scores)),
            })
    return rows


def _placebo(rows: list[dict]) -> None:
    called = [r for r in rows if r["champion"] != 0]
    p_up = sum(r["champion"] > 0 for r in called) / len(called) if called else 0.5
    for r in rows:
        h = int(hashlib.sha1(f"{r['sym']}|{r['tf']}|{r['k']}".encode()).hexdigest()[:8], 16) / 2**32
        r["placebo"] = 1 if h < p_up else -1
        r["always_down"] = -1


def _diff_ci(rows: list[dict], seed: int = 7, n: int = 1000) -> tuple[float | None, float | None]:
    days: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        days[r["day"]].append(r)
    keys = sorted(days)
    if len(keys) < 5:
        return None, None
    rnd = random.Random(seed)
    diffs = []
    for _ in range(n):
        smp = [r for d in rnd.choices(keys, k=len(keys)) for r in days[d]]
        a, b = _hit(smp, "candidate")[1], _hit(smp, "champion")[1]
        if a is not None and b is not None:
            diffs.append(a - b)
    if len(diffs) < n // 2:
        return None, None
    diffs.sort()
    return round(diffs[int(0.025 * len(diffs))], 4), round(diffs[int(0.975 * len(diffs)) - 1], 4)


def compare(records: list[dict], candidate: dict[str, dict[str, float]], bars_of, *,
            champion: dict[str, dict[str, float]],
            candidate_version: str | None = None, champion_version: str | None = None) -> dict[str, Any]:
    rows = samples(records, candidate, bars_of, champion)
    _placebo(rows)
    per_tf = {}
    for tf in HORIZON:
        rs = [r for r in rows if r["tf"] == tf]
        if rs:
            per_tf[tf] = {k: _hit(rs, k) for k in ("champion", "candidate", "placebo", "always_down")}
    lo, hi = _diff_ci(rows)
    if len(rows) < MIN_SAMPLES or lo is None:
        verdict = "INSUFFICIENT"
    elif lo > 0:
        verdict = "CANDIDATE_BETTER"
    elif hi < 0:
        verdict = "CANDIDATE_WORSE"
    else:
        verdict = "NO_DIFFERENCE"
    agree = sum(r["replayed"] == r["recorded"] for r in rows) / len(rows) if rows else None
    return {
        "engine": _ENGINE, "generated_at": datetime.now(UTC).isoformat(),
        "champion_version": champion_version, "candidate_version": candidate_version,
        "samples": len(rows), "recompute_agreement": round(agree, 4) if agree is not None else None,
        "overall": {k: _hit(rows, k) for k in ("champion", "candidate", "placebo", "always_down")},
        "per_timeframe": per_tf,
        "candidate_minus_champion_ci95": [lo, hi],
        "verdict": verdict,
    }


def _records(days: int) -> list[dict]:
    from packages.decision import record

    today = datetime.now(UTC).date()
    out: list[dict] = []
    for i in range(days, -1, -1):
        out.extend(record.load_day((today - timedelta(days=i)).isoformat()))
    return out


def _bars_of():
    from packages.data.providers.ohlcv import history

    cache: dict[tuple[str, str], tuple[list, list]] = {}

    def get(sym: str, tf: str) -> tuple[list, list]:
        if (sym, tf) not in cache:
            try:
                b = history.load(sym, tf)
            except Exception:
                b = []
            cache[(sym, tf)] = ([x.ts for x in b], [x.close for x in b])
        return cache[(sym, tf)]
    return get


def run(days: int = 30) -> dict[str, Any] | None:
    """Bekleyen ağırlık önerisini kayıttan replay eder ve sonucu yazar; öneri yoksa None."""
    from packages.data.registry.loader import active_weights_version, load_active_weights
    from packages.learning import rebalance_store

    pending = rebalance_store.load().get("current") or {}
    regimes = (pending.get("proposed_yaml") or {}).get("regimes") if pending.get("status") == "PENDING" else None
    if not regimes:
        return None
    candidate = {r: {m: float(w) for m, w in ws.items()} for r, ws in regimes.items()}
    active = load_active_weights().get("regimes") or {}
    champion = {r: {m: float(w) for m, w in ws.items()} for r, ws in active.items()}
    rep = compare(_records(days), candidate, _bars_of(), champion=champion,
                  candidate_version=pending.get("to_version"), champion_version=active_weights_version())
    rep["window_days"] = days
    write_text_atomic(_out_path(), json.dumps(rep, ensure_ascii=False, indent=2))
    return rep


def _when(value: Any) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _wf_path() -> Path:
    return _out_path().with_name("walk_forward.json")


def _weights_of(version: str | None) -> dict[str, dict[str, float]] | None:
    f = CONFIG_DIR / f"weights_v{version}.yaml"
    if not version or not f.exists():
        return None
    regs = (yaml.safe_load(f.read_text(encoding="utf-8")) or {}).get("regimes") or {}
    return {r: {m: float(w) for m, w in (ws or {}).items()} for r, ws in regs.items()}


def walk_forward(proposals: list[dict], records: list[dict], bars_of, *, window_days: int = 14,
                 max_proposals: int = 8) -> dict[str, Any]:
    """Yürüyen test (ln_walk): her geçmiş öneri, üretildiği andan ÖNCEKİ pencerede
    (eğitim, örneklem içi) ve SONRAKİ pencerede (sınama, örneklem dışı) kendi şampiyonuna
    karşı aynı skorlamayla oynatılır. Örneklem içi kazanç dışarıda kayboluyorsa öneri
    aşırı uyumludur. Günde en çok bir öneri (en yenisi) sayılır."""
    by_day: dict[str, dict] = {}
    for prop in proposals:
        day = str(prop.get("generated_at") or "")[:10]
        if _when(prop.get("generated_at")) and (prop.get("proposed_yaml") or {}).get("regimes") and day not in by_day:
            by_day[day] = prop
    rows = []
    for day in sorted(by_day, reverse=True)[:max_proposals]:
        prop = by_day[day]
        champion = _weights_of(prop.get("from_version"))
        if champion is None:
            continue
        cand = {r: {m: float(w) for m, w in ws.items()} for r, ws in prop["proposed_yaml"]["regimes"].items()}
        t = _when(prop["generated_at"])
        lo, hi = t - timedelta(days=window_days), t + timedelta(days=window_days)
        before = [r for r in records if (w := _when(r.get("ts"))) and lo <= w < t]
        after = [r for r in records if (w := _when(r.get("ts"))) and t <= w < hi]
        res = {}
        for name, recs in (("in_sample", before), ("out_of_sample", after)):
            smp = samples(recs, cand, bars_of, champion)
            a, b = _hit(smp, "candidate"), _hit(smp, "champion")
            res[name] = {"samples": len(smp), "candidate": a, "champion": b,
                         "gain": round(a[1] - b[1], 4) if a[1] is not None and b[1] is not None else None}
        rows.append({"generated_at": prop["generated_at"], "from_version": prop.get("from_version"),
                     "to_version": prop.get("to_version"), "status": prop.get("status"), **res})
    gains = [(r["in_sample"]["gain"], r["out_of_sample"]["gain"]) for r in rows
             if r["in_sample"]["gain"] is not None and r["out_of_sample"]["gain"] is not None
             and r["out_of_sample"]["samples"] >= MIN_SAMPLES]
    def mean(xs: list[float]) -> float | None:
        return round(sum(xs) / len(xs), 4) if xs else None

    is_g, oos_g = mean([g[0] for g in gains]), mean([g[1] for g in gains])
    return {
        "engine": _ENGINE, "generated_at": datetime.now(UTC).isoformat(), "window_days": window_days,
        "proposals": rows, "scored": len(gains),
        "mean_in_sample_gain": is_g, "mean_out_of_sample_gain": oos_g,
        "overfit_gap": round(is_g - oos_g, 4) if is_g is not None and oos_g is not None else None,
        "oos_improved_share": round(sum(g[1] > 0 for g in gains) / len(gains), 4) if gains else None,
    }


def run_walk_forward_if_due(*, now: datetime | None = None, interval_days: int = 7) -> dict[str, Any]:
    from packages.learning import rebalance_store

    now = now or datetime.now(UTC)
    try:
        prev = json.loads(_wf_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        prev = {}
    prev_at = _when(prev.get("generated_at")) if isinstance(prev, dict) else None
    if prev_at and (now - prev_at).total_seconds() < interval_days * 86400:
        return {"status": "SKIP_FRESH"}
    stamps = [w for p in rebalance_store.history(50) if (w := _when(p.get("generated_at")))]
    if not stamps:
        return {"status": "NO_CANDIDATE"}
    proposals = list(rebalance_store.history(50))
    span = (now - min(stamps)).days + 15
    rep = walk_forward(proposals, _records(min(span, 90)), _bars_of())
    write_text_atomic(_wf_path(), json.dumps(rep, ensure_ascii=False, indent=2))
    return {"status": "OK", "scored": rep["scored"], "overfit_gap": rep["overfit_gap"]}


def run_if_due(days: int = 30, *, now: datetime | None = None) -> dict[str, Any]:
    """Günde en çok bir kez; aynı aday için 24 saatten taze rapor varsa atlar."""
    from packages.learning import rebalance_store

    pending = rebalance_store.load().get("current") or {}
    if pending.get("status") != "PENDING":
        return {"status": "NO_CANDIDATE"}
    prev = latest() or {}
    now = now or datetime.now(UTC)
    prev_at = _when(prev.get("generated_at")) if isinstance(prev, dict) else None
    age = (now - prev_at).total_seconds() if prev_at else None
    if prev.get("candidate_version") == pending.get("to_version") and age is not None and age < 24 * 3600:
        return {"status": "SKIP_FRESH", "age_sec": int(age)}
    rep = run(days)
    return {"status": "OK", "verdict": rep.get("verdict"), "samples": rep.get("samples")} if rep else {"status": "NO_CANDIDATE"}


def viewmodel() -> dict[str, Any]:
    rep = latest() or {"status": "NO_DATA", "verdict": None}
    try:
        rep["walk_forward"] = json.loads(_wf_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rep["walk_forward"] = None
    return rep


def latest() -> dict[str, Any] | None:
    try:
        return json.loads(_out_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


__all__ = ["compare", "infer_regime", "latest", "run", "run_if_due", "run_walk_forward_if_due",
           "samples", "viewmodel", "walk_forward"]

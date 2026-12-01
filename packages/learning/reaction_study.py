"""Bilanço tepkisi ve yön matrisi düzeltme önerisi (hedef mimari rs_newsstudy) — salt ölçüm.

1. Bilanço tepkisi: işlem evrenindeki hisselerin raporlanan bilançolarında sürpriz yönü
   (EPS %60, gelir %40 — temel kanıtla aynı ölçek) sonraki günlük tepkiyi bildi mi?
   Tepki penceresi: piyasa kapanışı sonrası (amc) rapor → rapor günü kapanışından ertesi
   işlem günü kapanışına; açılış öncesi (bmo) → önceki kapanıştan rapor günü kapanışına;
   saat bilinmiyorsa iki günlük pencere. Sektör ETF'inin aynı penceredeki getirisi düşülür
   (anormal getiri).
2. Makro yön matrisi: olay-sonrası takipte (event_outcomes) aile × sonuç bazında en uzun
   ufukta beklenen yön yeterli olayla çoğunlukla tutmuyorsa düzeltme ÖNERİSİ üretilir.

Hiçbiri matrisi, ağırlığı ya da kapıyı değiştirmez: öneriler ``PENDING_OWNER`` durumunda
kalır (owner onayıyla uygulanır).
"""
from __future__ import annotations

import json
from datetime import UTC, date, datetime
from typing import Any

MIN_EARNINGS = 8
MIN_MACRO_SCORED = 6
MIN_MACRO_EVENTS = 3
LOW_HIT = 0.4


def _score(eps: float | None, rev: float | None) -> float:
    clip = lambda x: max(-1.0, min(1.0, x))  # noqa: E731
    return 0.6 * clip((eps or 0.0) / 20.0) + 0.4 * clip((rev or 0.0) / 10.0)


def _closes(symbol: str) -> dict[date, float]:
    from packages.data.providers.ohlcv import cache, history

    cached = cache.load(symbol, "1d")
    bars = history.merged(history.load(symbol, "1d"), list(cached.bars) if cached else [])
    return {b.ts.date(): float(b.close) for b in bars if b.close}


def _window(closes: dict[date, float], day: date, hour: str | None) -> tuple[date, date] | None:
    days = sorted(closes)
    before = [d for d in days if d < day]
    after = [d for d in days if d > day]
    if hour == "amc":
        start, end = (day if day in closes else (before[-1] if before else None)), (after[0] if after else None)
    elif hour == "bmo":
        start, end = (before[-1] if before else None), (day if day in closes else (after[0] if after else None))
    else:
        start, end = (before[-1] if before else None), (after[0] if after else None)
    return (start, end) if start and end and start < end else None


def _ret(closes: dict[date, float], w: tuple[date, date]) -> float | None:
    a, b = closes.get(w[0]), closes.get(w[1])
    return round((b / a - 1.0) * 100.0, 3) if a and b else None


def earnings_events() -> list[dict]:
    """Bilanço olayları: şirket verisi raporu + nokta-zaman olay defteri (tekil)."""
    from packages.data.providers import fundamentals

    out: dict[tuple[str, str], dict] = {}
    rep = fundamentals.report()
    for sym, row in (rep.get("by_symbol") or {}).items():
        for e in (row.get("earnings") or {}).get("reported") or []:
            out[(sym, str(e.get("date")))] = {"symbol": sym, "sector_etf": row.get("sector_etf"), **e}
    try:
        for line in fundamentals.events_path().read_text(encoding="utf-8").splitlines():
            ev = json.loads(line)
            if ev.get("type") == "earnings":
                key = (ev["symbol"], str(ev.get("date")))
                sector = (((rep.get("by_symbol") or {}).get(ev["symbol"]) or {}).get("sector_etf"))
                out.setdefault(key, {"sector_etf": sector, **ev})
    except (OSError, ValueError, KeyError):
        pass
    return sorted(out.values(), key=lambda e: (e["symbol"], str(e.get("date"))))


def earnings_reactions(events: list[dict], closes_of=_closes) -> dict[str, Any]:
    memo: dict[str, dict[date, float]] = {}

    def closes(sym: str) -> dict[date, float]:
        if sym not in memo:
            memo[sym] = closes_of(sym)
        return memo[sym]

    rows = []
    for e in events:
        try:
            day = date.fromisoformat(str(e.get("date")))
        except ValueError:
            continue
        score = _score(e.get("eps_surprise_pct"), e.get("revenue_surprise_pct"))
        w = _window(closes(e["symbol"]), day, e.get("hour"))
        if w is None or abs(score) < 0.05:
            continue
        ret = _ret(closes(e["symbol"]), w)
        etf = e.get("sector_etf")
        etf_ret = _ret(closes(etf), w) if etf else None
        if ret is None:
            continue
        abnormal = round(ret - etf_ret, 3) if etf_ret is not None else ret
        rows.append({"symbol": e["symbol"], "date": day.isoformat(), "hour": e.get("hour"),
                     "surprise_score": round(score, 3), "reaction_pct": ret, "sector_pct": etf_ret,
                     "abnormal_pct": abnormal, "hit": (abnormal > 0) == (score > 0)})
    n = len(rows)
    hits = sum(1 for r in rows if r["hit"])
    pos = [r["abnormal_pct"] for r in rows if r["surprise_score"] > 0]
    neg = [r["abnormal_pct"] for r in rows if r["surprise_score"] < 0]
    hit_rate = round(hits / n, 3) if n else None
    if n < MIN_EARNINGS:
        proposal = {"status": "INSUFFICIENT", "n": n, "need": MIN_EARNINGS}
    elif hit_rate is not None and hit_rate < LOW_HIT:
        proposal = {"status": "PENDING_OWNER", "rule": "pozitif bilanço sürprizi → olumlu",
                    "suggestion": "kuralı nötrle (sürpriz yönü tepkiyi bilmiyor)", "n": n, "hit_rate": hit_rate}
    else:
        proposal = {"status": "NO_CHANGE", "n": n, "hit_rate": hit_rate}
    return {"events": rows, "n": n, "hit_rate": hit_rate,
            "mean_abnormal_positive": round(sum(pos) / len(pos), 3) if pos else None,
            "mean_abnormal_negative": round(sum(neg) / len(neg), 3) if neg else None,
            "proposal": proposal}


def macro_matrix_review(records: list[dict]) -> dict[str, Any]:
    """Aile × sonuç: en uzun ufukta isabet düşükse düzeltme önerisi (owner onayı)."""
    from packages.learning import event_outcomes

    summary = event_outcomes.summary(records)
    proposals, rows = [], []
    for b in summary.get("buckets") or []:
        hz = b.get("horizons") or {}
        if not hz:
            continue
        name = "1d" if "1d" in hz else sorted(hz)[-1]
        h = hz[name]
        row = {"family": b["family"], "direction": b["direction"], "events": b["events"], "horizon": name,
               "scored": h.get("scored"), "hit_rate": h.get("hit_rate")}
        rows.append(row)
        # Tek olayın birçok varlığı tek kanıt sayılmaz: en az 3 olay ve 6 skorlu hareket.
        if (b["events"] >= MIN_MACRO_EVENTS and (h.get("scored") or 0) >= MIN_MACRO_SCORED
                and (h.get("hit_rate") or 0) < LOW_HIT):
            proposals.append({**row, "status": "PENDING_OWNER",
                              "suggestion": f"{b['family']}:{b['direction']} için beklenen yönleri ters çevir ya da nötrle"})
    return {"buckets": rows, "proposals": proposals}


def report(now: datetime | None = None) -> dict[str, Any]:
    from packages.learning import event_outcomes

    try:
        records = list((event_outcomes._load().get("events") or {}).values())
    except Exception:
        records = []
    return {"generated_at": (now or datetime.now(UTC)).isoformat(), "authority": "none",
            "earnings": earnings_reactions(earnings_events()), "macro_matrix": macro_matrix_review(records),
            "note": "Salt ölçüm; matris, ağırlık ve kapılar owner onayı olmadan değişmez."}


__all__ = ["earnings_reactions", "macro_matrix_review", "report"]

"""Haber etiketi yarışı (kh_newstag ölçümü) — haber analisti ajanı vs mevcut sınıflandırıcı.

Owner 1 Aralık 2026'da m_kh_newstag için "ölçmeye devam" dedi: ajanın alıntılı etiketi
iki hafta mevcut sınıflandırıcıyla yan yana ölçülür. Bu modül o ölçümün kendisidir.
Salt ölçüm; karar zincirine bağlı değildir, haber oyunu değiştirmez.

ÖNCEDEN YAZILMIŞ ÖLÇÜT (1 Aralık 2026, sonuç görülmeden):
- Eşleşme: aynı makale (adres sorgusuz ve küçük harf, yoksa başlık) ve aynı sembol;
  ikisinin de yönü var (nötr hariç). Ajan etiketinin alıntısı en az 6 harfli kelime
  (fiyat bandı alıntısı sayılmaz; eski satırlar da bu kuralla süzülür).
- Başlangıç: sınıflandırıcı kaydındaki haber zamanı; 1h barlarda bu andan sonra açılan
  ilk barın açılışı. Bitiş: başlangıç + ufuk sonrası ilk barın açılışı. Ana ufuk 24 saat
  (ikincil 4 saat). İsabet: yön işareti = getiri işareti; sıfır getiri sayılmaz.
- Okuma: 15 Aralık 2026'dan sonra VE en az 60 çözülmüş 24 saatlik eşleşme.
- AGENT_BETTER: ajan isabeti − sınıflandırıcı isabeti farkının gün kümeli %95 bootstrap
  alt sınırı > 0 VE ajan isabeti hem plasebodan (aynı yukarı payıyla rastgele yön) hem
  "hep aşağı"dan yüksek. Değilse NO_EVIDENCE (haber oyu olduğu gibi kalır).
Sonuç owner'ın "ajan etiketini haber oyuna bağla" kararına kanıttır (Iron Law 6).

İkincil (ölçüte girmez): sınıflandırıcının etiketlemediği makalelerde ajanın kendi isabeti
(başlangıç = etiketleme anı, yani geç ve temkinli) — ajan ek kapsama getiriyor mu.
"""
from __future__ import annotations

import bisect
import json
import os
import random
import re
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from packages.ops.store import read_jsonl_tail, write_text_atomic

READOUT_AFTER = datetime(2026, 12, 15, tzinfo=UTC)
MIN_PAIRS = 60
HORIZONS_H = (24, 4)
MIN_QUOTE_WORDS = 6
INTERVAL_SEC = 3600
_SEED = 20261201


def path() -> Path:
    return Path(os.environ.get("NEWS_LABEL_RACE_PATH", "data/runtime/news_label_race.json"))


def _ledger_path() -> Path:
    return Path(os.environ.get("NEWS_EVENT_LEDGER_PATH", "data/runtime/news_event_ledger.jsonl"))


def _url_key(url: str) -> str:
    try:
        u = urlsplit(str(url or "").strip())
    except ValueError:
        return ""
    return f"{u.netloc.lower()}{u.path.rstrip('/').lower()}" if u.netloc else ""


def _title_key(title: str) -> str:
    return re.sub(r"\W+", " ", str(title or "")).strip().casefold()


def _ts(value: Any) -> datetime | None:
    try:
        ts = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def _quote_words(quote: str) -> int:
    return len(re.findall(r"[^\W\d_]{2,}", quote or ""))


def pairs(agent_rows: list[dict], ledger_rows: list[dict]) -> tuple[list[dict], dict[str, int]]:
    """Eşleşen (makale, sembol) çiftleri: ajan yönü, sınıflandırıcı yönü, haber zamanı."""
    by_url: dict[str, dict] = {}
    by_title: dict[str, dict] = {}
    for e in ledger_rows:
        if not isinstance(e.get("symbols"), dict) or _ts(e.get("ts")) is None:
            continue
        if _url_key(e.get("url")):
            by_url.setdefault(_url_key(e.get("url")), e)
        if _title_key(e.get("title")):
            by_title.setdefault(_title_key(e.get("title")), e)
    out: list[dict] = []
    stats = {"agent_articles": len(agent_rows), "matched_articles": 0, "weak_quotes": 0, "neutral": 0}
    for row in agent_rows:
        e = by_url.get(_url_key(row.get("url"))) or by_title.get(_title_key(row.get("title")))
        if e is None:
            continue
        stats["matched_articles"] += 1
        for lab in row.get("labels") or []:
            if _quote_words(str(lab.get("quote") or "")) < MIN_QUOTE_WORDS:
                stats["weak_quotes"] += 1
                continue
            a = {"bullish": 1, "bearish": -1}.get(str(lab.get("direction")))
            w = (e.get("symbols") or {}).get(lab.get("symbol"))
            if a is None or not w:
                stats["neutral"] += int(a is None)
                continue
            out.append({"symbol": lab["symbol"], "t0": _ts(e["ts"]), "agent": a, "classifier": 1 if w > 0 else -1,
                        "title": str(e.get("title") or "")[:160]})
    return out, stats


class _Bars:
    """1h arşiv barları, sembol başına bir kez yüklenir (ağ yok)."""

    def __init__(self) -> None:
        self._cache: dict[str, tuple[list[float], list[float]]] = {}

    def _load(self, symbol: str) -> tuple[list[float], list[float]]:
        if symbol not in self._cache:
            from packages.data.providers.ohlcv import history

            bars = history.load(symbol, "1h")
            self._cache[symbol] = ([b.ts.timestamp() for b in bars], [float(b.open) for b in bars])
        return self._cache[symbol]

    def ret(self, symbol: str, t0: datetime, hours: int) -> float | None:
        stamps, opens = self._load(symbol)
        i = bisect.bisect_left(stamps, t0.timestamp())
        j = bisect.bisect_left(stamps, (t0 + timedelta(hours=hours)).timestamp())
        if i >= len(stamps) or j >= len(stamps) or j <= i or not opens[i]:
            return None
        return (opens[j] - opens[i]) / opens[i]


def _hit_rate(xs: list[int]) -> float | None:
    return round(sum(xs) / len(xs), 4) if xs else None


def _diff_ci(rows: list[dict], n_boot: int = 2000) -> list[float] | None:
    """Ajan − sınıflandırıcı isabet farkı, gün kümeli %95 bootstrap aralığı."""
    days: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        days[r["t0"].date().isoformat()].append(r)
    keys = sorted(days)
    if len(keys) < 2:
        return None
    rng = random.Random(_SEED)
    diffs = []
    for _ in range(n_boot):
        sample = [r for _ in keys for r in days[rng.choice(keys)]]
        diffs.append(sum(r["agent_hit"] - r["classifier_hit"] for r in sample) / len(sample))
    diffs.sort()
    return [round(diffs[int(0.025 * n_boot)], 4), round(diffs[int(0.975 * n_boot) - 1], 4)]


def agent_only(agent_rows: list[dict], ledger_rows: list[dict]) -> list[dict]:
    """Sınıflandırıcının kaydında olmayan makalelerde ajanın yönlü etiketleri (t0 = etiketleme anı)."""
    known = {_url_key(e.get("url")) for e in ledger_rows} | {_title_key(e.get("title")) for e in ledger_rows}
    out = []
    for row in agent_rows:
        if _url_key(row.get("url")) in known or _title_key(row.get("title")) in known:
            continue
        t0 = datetime.fromtimestamp(float(row.get("labeled_at") or 0), UTC)
        for lab in row.get("labels") or []:
            a = {"bullish": 1, "bearish": -1}.get(str(lab.get("direction")))
            if a is not None and _quote_words(str(lab.get("quote") or "")) >= MIN_QUOTE_WORDS:
                out.append({"symbol": lab["symbol"], "t0": t0, "agent": a})
    return out


def evaluate_agent_only(items: list[dict], bars: Any, hours: int) -> dict[str, Any]:
    hits, ups, a_ups = [], [], []
    for p in items:
        r = bars.ret(p["symbol"], p["t0"], hours)
        if r is None or r == 0:
            continue
        hits.append(int((p["agent"] > 0) == (r > 0)))
        ups.append(int(r > 0))
        a_ups.append(int(p["agent"] > 0))
    if not hits:
        return {"labels": len(items), "resolved": 0}
    real_up, a_up = sum(ups) / len(ups), sum(a_ups) / len(a_ups)
    return {"labels": len(items), "resolved": len(hits), "agent_hit": _hit_rate(hits),
            "placebo_hit": round(a_up * real_up + (1 - a_up) * (1 - real_up), 4),
            "always_down_hit": round(1 - real_up, 4)}


def evaluate(matched: list[dict], bars: Any, hours: int) -> dict[str, Any]:
    rows = []
    for p in matched:
        r = bars.ret(p["symbol"], p["t0"], hours)
        if r is None or r == 0:
            continue
        up = r > 0
        rows.append({**p, "ret": r, "agent_hit": int((p["agent"] > 0) == up),
                     "classifier_hit": int((p["classifier"] > 0) == up), "up": int(up)})
    if not rows:
        return {"pairs": len(matched), "resolved": 0}
    real_up = sum(r["up"] for r in rows) / len(rows)
    a_up = sum(1 for r in rows if r["agent"] > 0) / len(rows)
    return {
        "pairs": len(matched), "resolved": len(rows), "days": len({r["t0"].date() for r in rows}),
        "agent_hit": _hit_rate([r["agent_hit"] for r in rows]),
        "classifier_hit": _hit_rate([r["classifier_hit"] for r in rows]),
        "agree_share": round(sum(1 for r in rows if r["agent"] == r["classifier"]) / len(rows), 4),
        "placebo_hit": round(a_up * real_up + (1 - a_up) * (1 - real_up), 4),
        "always_down_hit": round(1 - real_up, 4),
        "diff_ci": _diff_ci(rows),
    }


def verdict(main: dict[str, Any], now: datetime) -> str:
    if now < READOUT_AFTER or int(main.get("resolved") or 0) < MIN_PAIRS:
        return "COLLECTING"
    ci = main.get("diff_ci")
    a = main.get("agent_hit") or 0.0
    if ci and ci[0] > 0 and a > (main.get("placebo_hit") or 1.0) and a > (main.get("always_down_hit") or 1.0):
        return "AGENT_BETTER"
    return "NO_EVIDENCE"


def compute(now: datetime | None = None, bars: Any = None) -> dict[str, Any]:
    from packages.agent import news_analyst

    now = now or datetime.now(UTC)
    agent_rows = read_jsonl_tail(news_analyst.path(), 20_000)
    ledger_rows = read_jsonl_tail(_ledger_path(), 30_000)
    matched, stats = pairs(agent_rows, ledger_rows)
    bars = bars or _Bars()
    horizons = {f"{h}h": evaluate(matched, bars, h) for h in HORIZONS_H}
    only = agent_only(agent_rows, ledger_rows)
    return {
        "generated_at": now.isoformat(), "status": verdict(horizons["24h"], now),
        "readout_after": READOUT_AFTER.date().isoformat(), "min_pairs": MIN_PAIRS, **stats,
        "horizons": horizons,
        "agent_only": {f"{h}h": evaluate_agent_only(only, bars, h) for h in HORIZONS_H},
        "note": ("Ajan etiketi vs sınıflandırıcı, aynı makale ve sembol. Ölçüt önceden yazıldı; "
                 "karar zincirine bağlı değil."),
    }


def run_if_due(now: datetime | None = None) -> dict[str, Any]:
    p = path()
    try:
        if time.time() - p.stat().st_mtime < INTERVAL_SEC:
            return {"status": "SKIP_FRESH"}
    except OSError:
        pass
    rep = compute(now)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, json.dumps(rep, ensure_ascii=False))
    return rep


def report() -> dict[str, Any]:
    try:
        return json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"status": "NO_DATA"}


__all__ = ["agent_only", "compute", "evaluate", "evaluate_agent_only", "pairs", "report", "run_if_due", "verdict"]

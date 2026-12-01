"""Şirket ve sektör verisi (hedef mimari src_fund + dp_fund + kh_fund) — karara girmez.

İşlem evrenindeki tekil hisseler (özel eklenen Yahoo hisseleri; ör. NVDA, TEM, CLNN)
için resmi ve ücretsiz kaynaklar:
- SEC EDGAR: CIK, şirket adı, sektör kodu (SIC) ve son 120 günün dosyaları (8-K,
  10-Q, 10-K ...). Sektör kodu hisseyi sektör ETF'ine bağlar (ör. yarı iletken → XLK,
  ilaç/biyoteknoloji/tıbbi laboratuvar → XLV).
- Finnhub (owner anahtarı): bilanço tarihleri, hisse başı kâr ve gelir beklentisi ile
  gerçekleşen → sürpriz yüzdesi.
- openFDA: şirketin cihaz izinleri (510k) ve ilaç başvuru kararları.
- ClinicalTrials.gov: sponsor olduğu çalışmaların durumu, son güncelleme, sonuç yayını.
- USAspending: son 365 günün federal sözleşmeleri (adet, tutar).

Nokta-zaman: yeni olay (bilanço sonucu, dosya, FDA kararı, çalışma durumu) ilk
görüldüğü anla ``FUND_EVENTS_PATH`` defterine bir kez yazılır.

Temel analiz kanıtı (kh_fund): bilanço sürprizi ve FDA/çalışma olaylarından hisse için
yön ve güç, sektör ETF'ine dörtte bir ağırlıkla yansıtılır. YETKİSİ YOKTUR: oy, ağırlık,
kapı ya da boyuta girmez; karara bağlanması ölçüm ve owner kararı ister.
"""
from __future__ import annotations

import html
import json
import os
import re
import urllib.parse
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from packages.data.providers.sources_common import (
    Refresher,
    get_json,
    get_text,
    load,
    network_allowed,
    now_iso,
)
from packages.ops.store import append_jsonl_rotating

EVERY = {"sec_map": 7 * 86400, "sec": 12 * 3600, "earnings": 12 * 3600, "fda": 86400, "trials": 86400,
         "contracts": 7 * 86400, "guidance": 12 * 3600}
FILING_FORMS = {"8-K", "10-Q", "10-K", "6-K", "20-F", "S-1", "S-3", "DEF 14A"}
EVENTS_MAX_BYTES = 4 * 1024 * 1024


def path() -> Path:
    return Path(os.environ.get("FUNDAMENTALS_PATH", "data/runtime/fundamentals.json"))


def events_path() -> Path:
    return Path(os.environ.get("FUND_EVENTS_PATH", "data/runtime/fund_events.jsonl"))


def stocks() -> dict[str, str]:
    """İşlem evrenindeki tekil hisseler: sembol → Yahoo ticker (özel eklenen hisseler)."""
    from packages.data.registry import custom_assets

    return {a.symbol: str(a.ticker).upper() for a in custom_assets.all_custom()
            if a.provider == "yfinance" and "trade" in (a.roles or [])}


def sector_etf(sic: Any) -> str | None:
    """SEC sektör kodundan sektör ETF'i (yalnız evrendeki sektör ETF'leri)."""
    try:
        code = int(sic)
    except (TypeError, ValueError):
        return None
    if code in (3570, 3571, 3572, 3576, 3577, 3661, 3663, 3669, 3672, 3674, 3679) or 7370 <= code <= 7379:
        return "XLK"
    if 2833 <= code <= 2836 or 3841 <= code <= 3845 or code in (3826, 5047, 5122, 8000, 8011, 8060, 8062,
                                                               8071, 8090, 8093, 8731):
        return "XLV"
    if code in (1311, 1381, 1382, 1389, 2911, 4922, 4923, 5171, 5172):
        return "XLE"
    if 2000 <= code <= 2099 or code in (2840, 2844, 5140, 5141, 5411, 5912):
        return "XLP"
    return None


_SUFFIXES = {"inc", "corp", "corporation", "co", "company", "ltd", "limited", "plc", "holdings", "holding",
             "group", "the", "sa", "nv", "ag", "llc", "lp", "class", "de"}


def _name_word(name: str | None) -> str | None:
    """Arama adı: şirket adı ekleri (Inc, Corp ...) atılmış tam ad; tek kelimelik genel
    eşleşmeler (ör. 'space') alakasız çalışma ve sözleşme getirmesin."""
    words = [w.lower() for w in re.findall(r"[A-Za-z0-9]+", name or "")]
    core = [w for w in words if w not in _SUFFIXES]
    return " ".join(core) if core else (words[0] if words else None)


def _pct(actual: Any, est: Any) -> float | None:
    try:
        a, e = float(actual), float(est)
    except (TypeError, ValueError):
        return None
    return round((a - e) / abs(e) * 100.0, 2) if e else None


# ── kaynaklar ────────────────────────────────────────────────────────────────
def sec_map() -> dict[str, dict] | None:
    data = get_json("https://www.sec.gov/files/company_tickers.json")
    if not isinstance(data, dict) or not data:
        return None
    wanted = set(stocks().values())
    out = {}
    for row in data.values():
        t = str(row.get("ticker", "")).upper()
        if t in wanted:
            out[t] = {"cik": int(row["cik_str"]), "title": row.get("title")}
    return out


def sec_company(cik: int, today: date) -> dict | None:
    data = get_json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")
    if not isinstance(data, dict):
        return None
    rec = (data.get("filings") or {}).get("recent") or {}
    since = (today - timedelta(days=120)).isoformat()
    filings = []
    for i, form in enumerate(rec.get("form") or []):
        filed = (rec.get("filingDate") or [None])[i] if i < len(rec.get("filingDate") or []) else None
        if form in FILING_FORMS and filed and filed >= since:
            filings.append({"form": form, "filed": filed, "accession": rec["accessionNumber"][i],
                            "items": (rec.get("items") or [""] * (i + 1))[i] or None,
                            "description": (rec.get("primaryDocDescription") or [""] * (i + 1))[i] or None})
    return {"name": data.get("name"), "sic": data.get("sic"), "sic_description": data.get("sicDescription"),
            "sector_etf": sector_etf(data.get("sic")), "filings": filings[:25]}


def earnings(ticker: str, today: date) -> dict | None:
    key = os.environ.get("FINNHUB_API_KEY", "").strip()
    if not key:
        return None
    q = urllib.parse.urlencode({"from": (today - timedelta(days=400)).isoformat(),
                                "to": (today + timedelta(days=120)).isoformat(), "symbol": ticker, "token": key})
    data = get_json(f"https://finnhub.io/api/v1/calendar/earnings?{q}")
    rows = (data or {}).get("earningsCalendar") if isinstance(data, dict) else None
    if rows is None:
        return None
    rows = sorted(rows, key=lambda r: str(r.get("date")))
    reported = [{"date": r.get("date"), "hour": r.get("hour"), "quarter": r.get("quarter"), "year": r.get("year"),
                 "eps_actual": r.get("epsActual"), "eps_estimate": r.get("epsEstimate"),
                 "eps_surprise_pct": _pct(r.get("epsActual"), r.get("epsEstimate")),
                 "revenue_actual": r.get("revenueActual"), "revenue_estimate": r.get("revenueEstimate"),
                 "revenue_surprise_pct": _pct(r.get("revenueActual"), r.get("revenueEstimate"))}
                for r in rows if r.get("epsActual") is not None]
    upcoming = [r for r in rows if r.get("epsActual") is None and str(r.get("date")) >= today.isoformat()]
    nxt = upcoming[0] if upcoming else None
    return {"reported": reported[-4:],
            "next": nxt and {"date": nxt.get("date"), "hour": nxt.get("hour"), "eps_estimate": nxt.get("epsEstimate"),
                             "revenue_estimate": nxt.get("revenueEstimate")}}


def fda(word: str, today: date) -> dict:
    since = (today - timedelta(days=365)).strftime("%Y%m%d")
    dev = get_json("https://api.fda.gov/device/510k.json?" + urllib.parse.urlencode(
        {"search": f'applicant:"{word}"', "sort": "decision_date:desc", "limit": 10}))
    devices = [{"k_number": r.get("k_number"), "device": r.get("device_name"), "decision": r.get("decision_description"),
                "date": f"{r['decision_date'][:4]}-{r['decision_date'][4:6]}-{r['decision_date'][6:8]}"
                if len(str(r.get("decision_date") or "")) == 8 else r.get("decision_date")}
               for r in (dev or {}).get("results") or [] if str(r.get("decision_date") or "") >= since]
    drugs_raw = get_json("https://api.fda.gov/drug/drugsfda.json?" + urllib.parse.urlencode(
        {"search": f'sponsor_name:"{word}"', "limit": 10}))
    drugs = []
    for app in (drugs_raw or {}).get("results") or []:
        for sub in app.get("submissions") or []:
            d = str(sub.get("submission_status_date") or "")
            if d >= since:
                drugs.append({"application": app.get("application_number"), "type": sub.get("submission_type"),
                              "status": sub.get("submission_status"), "date": f"{d[:4]}-{d[4:6]}-{d[6:8]}"})
    return {"devices": devices, "drugs": sorted(drugs, key=lambda r: r["date"], reverse=True)[:10]}


def trials(word: str, today: date) -> dict | None:
    q = urllib.parse.urlencode({"query.spons": word, "pageSize": 50,
                                "fields": "NCTId,BriefTitle,OverallStatus,Phase,LastUpdatePostDate,ResultsFirstPostDate"})
    data = get_json(f"https://clinicaltrials.gov/api/v2/studies?{q}")
    if not isinstance(data, dict):
        return None
    since = (today - timedelta(days=90)).isoformat()
    studies, by_status = [], {}
    for s in data.get("studies") or []:
        p = s.get("protocolSection") or {}
        ident, status = p.get("identificationModule") or {}, p.get("statusModule") or {}
        st = status.get("overallStatus")
        by_status[st] = by_status.get(st, 0) + 1
        upd = (status.get("lastUpdatePostDateStruct") or {}).get("date")
        res = (status.get("resultsFirstPostDateStruct") or {}).get("date")
        if (upd or "") >= since:
            studies.append({"nct": ident.get("nctId"), "title": ident.get("briefTitle"), "status": st,
                            "phase": (p.get("designModule") or {}).get("phases"), "updated": upd, "results_posted": res})
    return {"by_status": by_status, "recent": studies[:15]}


def contracts(word: str, today: date) -> dict | None:
    body = json.dumps({"filters": {"recipient_search_text": [word], "award_type_codes": ["A", "B", "C", "D"],
                                   "time_period": [{"start_date": (today - timedelta(days=365)).isoformat(),
                                                    "end_date": today.isoformat()}]},
                       "fields": ["Award ID", "Recipient Name", "Award Amount", "Awarding Agency", "Start Date"],
                       "limit": 50, "sort": "Award Amount", "order": "desc"}).encode()
    data = get_json("https://api.usaspending.gov/api/v2/search/spending_by_award/", data=body)
    if not isinstance(data, dict) or "results" not in data:
        return None
    rows = data["results"] or []
    total = sum(float(r.get("Award Amount") or 0.0) for r in rows)
    return {"awards": len(rows), "capped": len(rows) >= 50, "total_usd": round(total, 0),
            "top": [{"agency": r.get("Awarding Agency"), "usd": r.get("Award Amount"), "start": r.get("Start Date")}
                    for r in rows[:3]]}


# ── rehberlik (dp_fund): sonuç 8-K'sının (madde 2.02) basın bülteninden ─────────
_GUIDE_KEY = re.compile(r"\b(guidance|outlook|expects?|expected|anticipates?|forecasts?|reaffirm\w*|reiterat\w*)\b", re.I)
_GUIDE_TOPIC = re.compile(r"revenue|gross margin|operating margin|EPS|earnings per share|net income|"
                          r"adjusted EBITDA|sales", re.I)
_LEGAL = re.compile(r"forward-looking|safe harbor|could differ|risks and uncertainties|does not provide guidance", re.I)
_GUIDE_WORD = re.compile(r"\b(guidance|outlook)\b", re.I)
_DIRECTIONS = (
    ("lowered", re.compile(r"\b(lower\w*|reduc\w*|cut\w*|withdr[ae]w\w*|below (?:the |its )?(?:prior|previous))\b", re.I)),
    ("raised", re.compile(r"\b(increas\w*|rais\w*|boost\w*|above (?:the |its )?(?:prior|previous))\b", re.I)),
    ("reaffirmed", re.compile(r"\b(reaffirm\w*|reiterat\w*|maintain\w*)\b", re.I)),
)


def classify_guidance(text: str) -> dict | None:
    """Beklenti cümleleri ve yönü: yön kelimesi 'guidance/outlook'a 60 karakter yakın olmalı
    (geçmiş dönemin 'gelir arttı' cümlesi yükseltme sayılmaz). Yön yoksa 'issued'."""
    text = re.sub(r"\s+", " ", text)
    windows, last = [], -999
    for m in _GUIDE_KEY.finditer(text):
        if m.start() - last < 200:
            continue
        w = text[max(0, m.start() - 120): m.start() + 260]
        if _GUIDE_TOPIC.search(w) and not _LEGAL.search(w):
            windows.append(w)
            last = m.start()
    if not windows:
        return None
    found = set()
    for w in windows:
        for g in _GUIDE_WORD.finditer(w):
            near = w[max(0, g.start() - 60): g.end() + 60]
            for name, rx in _DIRECTIONS:
                if rx.search(near):
                    found.add(name)
    direction = next((n for n, _ in _DIRECTIONS if n in found), "issued")
    return {"direction": direction, "snippets": [w.strip()[:300] for w in windows[:3]]}


def guidance(cik: int, filing: dict) -> dict | None:
    acc = str(filing.get("accession") or "").replace("-", "")
    base = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc}"
    idx = get_json(f"{base}/index.json")
    items = ((idx or {}).get("directory") or {}).get("item") or []
    docs = sorted((i for i in items if str(i.get("name", "")).lower().endswith((".htm", ".html"))
                   and not re.match(r"(R\d+|.*index.*)\.htm", str(i.get("name")), re.I)),
                  key=lambda i: -int(i.get("size") or 0))
    if not docs:
        return None
    body = get_text(f"{base}/{docs[0]['name']}")
    if not body:
        return None
    found = classify_guidance(html.unescape(re.sub(r"<[^>]+>", " ", body)))
    if found is None:
        return {"filed": filing.get("filed"), "accession": filing.get("accession"), "direction": "none",
                "snippets": []}
    return {"filed": filing.get("filed"), "accession": filing.get("accession"), **found}


# ── temel analiz kanıtı (kh_fund) ────────────────────────────────────────────
def _clip(x: float) -> float:
    return max(-1.0, min(1.0, x))


def signal(row: dict, today: date) -> dict | None:
    """Hisse için yön ve güç: bilanço sürprizi (14 gün), FDA kararı ve çalışma olayları (30 gün)."""
    parts = []
    last = ((row.get("earnings") or {}).get("reported") or [None])[-1]
    if last and last.get("date") and (today - date.fromisoformat(last["date"])).days <= 14:
        eps, rev = last.get("eps_surprise_pct"), last.get("revenue_surprise_pct")
        if eps is not None or rev is not None:
            score = 0.6 * _clip((eps or 0.0) / 20.0) + 0.4 * _clip((rev or 0.0) / 10.0)
            parts.append({"source": "earnings", "score": round(score, 3), "eps_surprise_pct": eps,
                          "revenue_surprise_pct": rev, "date": last["date"]})
    recent = (today - timedelta(days=30)).isoformat()
    g = row.get("guidance") or {}
    if (g.get("filed") or "") >= recent and g.get("direction") in {"raised", "lowered"}:
        parts.append({"source": "guidance", "score": 0.3 if g["direction"] == "raised" else -0.4,
                      "direction": g["direction"], "filed": g.get("filed")})
    f = row.get("fda") or {}
    if any((d.get("date") or "") >= recent for d in (f.get("devices") or []) + (f.get("drugs") or [])):
        parts.append({"source": "fda", "score": 0.5})
    for s in (row.get("trials") or {}).get("recent") or []:
        if (s.get("updated") or "") >= recent and s.get("status") in {"TERMINATED", "SUSPENDED", "WITHDRAWN"}:
            parts.append({"source": "trial_stopped", "score": -0.5, "nct": s.get("nct")})
    if not parts:
        return None
    total = _clip(sum(p["score"] for p in parts))
    direction = "bullish" if total > 0.15 else "bearish" if total < -0.15 else "neutral"
    return {"direction": direction, "strength": round(abs(total), 3), "parts": parts,
            "sector_etf": row.get("sector_etf"), "sector_strength": round(abs(total) * 0.25, 3)}


# ── nokta-zaman olay defteri (dp_fund) ───────────────────────────────────────
def _events(symbol: str, row: dict) -> list[tuple[str, dict]]:
    out = []
    for e in (row.get("earnings") or {}).get("reported") or []:
        out.append((f"{symbol}|earnings|{e.get('date')}", {"type": "earnings", **e}))
    for f in row.get("filings") or []:
        out.append((f"{symbol}|filing|{f.get('accession')}", {"type": "filing", **f}))
    g = row.get("guidance") or {}
    if g.get("accession") and g.get("direction") not in {None, "none"}:
        out.append((f"{symbol}|guidance|{g['accession']}", {"type": "guidance", **g}))
    fd = row.get("fda") or {}
    for d in fd.get("devices") or []:
        out.append((f"{symbol}|fda_device|{d.get('k_number')}", {"type": "fda_device", **d}))
    for d in fd.get("drugs") or []:
        out.append((f"{symbol}|fda_drug|{d.get('application')}|{d.get('date')}", {"type": "fda_drug", **d}))
    for s in (row.get("trials") or {}).get("recent") or []:
        out.append((f"{symbol}|trial|{s.get('nct')}|{s.get('status')}", {"type": "trial", **s}))
    return out


def _known_keys() -> set[str]:
    keys: set[str] = set()
    p = events_path()
    for f in (p.with_name(p.name + ".1"), p):
        try:
            for line in f.read_text(encoding="utf-8").splitlines():
                try:
                    keys.add(json.loads(line)["key"])
                except (ValueError, KeyError, TypeError):
                    continue
        except OSError:
            continue
    return keys


def record_events(by_symbol: dict[str, dict]) -> int:
    known, n, seen = _known_keys(), 0, now_iso()
    for symbol, row in by_symbol.items():
        for key, ev in _events(symbol, row):
            if key in known:
                continue
            append_jsonl_rotating(events_path(), {"key": key, "symbol": symbol, "first_seen": seen, **ev},
                                  max_bytes=EVENTS_MAX_BYTES)
            known.add(key)
            n += 1
    return n


def collect(force: bool = False, today: date | None = None) -> dict:
    if not network_allowed():
        return load(path())
    today = today or datetime.now(UTC).date()
    r = Refresher(path())
    tickers = stocks()
    cmap = (r.run("sec_map", EVERY["sec_map"], sec_map, force=force).get("data") or {})

    def per_symbol(fn) -> dict | None:
        out = {}
        for sym, t in tickers.items():
            info = cmap.get(t) or {}
            value = fn(sym, t, info)
            if value is not None:
                out[sym] = value
        return out or None

    r.run("sec", EVERY["sec"], lambda: per_symbol(
        lambda s, t, i: sec_company(i["cik"], today) if i.get("cik") else None), force=force)
    r.run("earnings", EVERY["earnings"], lambda: per_symbol(lambda s, t, i: earnings(t, today)), force=force)
    r.run("fda", EVERY["fda"], lambda: per_symbol(
        lambda s, t, i: fda(w, today) if (w := _name_word(i.get("title"))) else None), force=force)
    r.run("trials", EVERY["trials"], lambda: per_symbol(
        lambda s, t, i: trials(w, today) if (w := _name_word(i.get("title"))) else None), force=force)
    def _guidance(sym: str, info: dict) -> dict | None:
        sec = ((r.state["sources"].get("sec") or {}).get("data") or {}).get(sym) or {}
        earn = [f for f in sec.get("filings") or [] if f.get("form") == "8-K" and "2.02" in (f.get("items") or "")]
        return guidance(info["cik"], earn[0]) if earn and info.get("cik") else None

    r.run("guidance", EVERY["guidance"], lambda: per_symbol(lambda s, t, i: _guidance(s, i)), force=force)
    r.run("contracts", EVERY["contracts"], lambda: per_symbol(
        lambda s, t, i: contracts(w, today) if (w := _name_word(i.get("title"))) else None), force=force)

    src = r.state["sources"]
    by_symbol = {}
    for sym in tickers:
        sec = (src.get("sec", {}).get("data") or {}).get(sym) or {}
        by_symbol[sym] = {"name": sec.get("name"), "sic": sec.get("sic"), "sic_description": sec.get("sic_description"),
                          "sector_etf": sec.get("sector_etf"), "filings": sec.get("filings") or [],
                          "earnings": (src.get("earnings", {}).get("data") or {}).get(sym),
                          "fda": (src.get("fda", {}).get("data") or {}).get(sym),
                          "trials": (src.get("trials", {}).get("data") or {}).get(sym),
                          "contracts": (src.get("contracts", {}).get("data") or {}).get(sym),
                          "guidance": (src.get("guidance", {}).get("data") or {}).get(sym)}
        by_symbol[sym]["signal"] = signal(by_symbol[sym], today)
    r.state["by_symbol"] = by_symbol
    r.state["authority"] = "none"
    r.state["new_events"] = record_events(by_symbol)
    return r.save()


def report() -> dict:
    """Son toplama + dosya özetleri (kh_fund; özetteki sayılar kaynaktan doğrulanır)."""
    rep = load(path())
    try:
        from packages.agent import filing_analyst

        summaries = filing_analyst.by_symbol()
    except Exception:
        summaries = {}
    for sym, rows in summaries.items():
        if isinstance(rep.get("by_symbol"), dict) and sym in rep["by_symbol"]:
            rep["by_symbol"][sym] = {**rep["by_symbol"][sym], "summaries": rows}
    return rep


__all__ = ["collect", "earnings", "record_events", "report", "sector_etf", "signal", "stocks"]

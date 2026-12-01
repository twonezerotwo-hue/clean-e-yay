"""Duyarlılık ve zincir verisi (hedef mimari src_alt) — karara girmez, kanıt.

Ücretsiz, anahtarsız kaynaklar:
- DefiLlama stablecoins: ABD dolarına sabit stablecoin toplam arzı ve 1/7/30 günlük
  değişimi (kripto piyasasına giren/çıkan nakit vekili).
- blockchain.com charts: Bitcoin günlük onaylı işlem sayısı ve hash oranı.
- mempool.space: bekleyen işlem sayısı, boyutu ve önerilen ücretler.
- Alternative.me: kripto Korku/Açgözlülük endeksi (değer, sınıf, 7 gün ortalaması).
- FRED (anahtarsız CSV): yüksek getiri spread'i, St. Louis stres, Chicago finansal koşullar,
  Fed bilançosu, gecelik ters repo; ABD Hazinesi FiscalData: TGA. Türetilmiş net likidite =
  Fed bilançosu − TGA − ters repo (dp_evidence, 1 Aralık 2026; 25 Kasım'da okuyucusu
  olmadığı için silinen toplayıcı, Piyasa Dışı Kanıt panelinde okuyucuyla geri geldi).
- CFTC COT (Socrata): spekülatif net pozisyon ve açık pozisyona oranı (altın, gümüş, bakır,
  WTI, BTC, ETH, S&P). 16 Kasım sınamasında yön bilgisi çıkmadı; yalnız bağlam.

Borsa giriş/çıkış akışları (exchange netflow) ücretsiz ve resmi bir kaynakta yok; eksik
olarak raporlanır. Sonuç ``ALT_DATA_PATH`` (varsayılan data/runtime/alt_data.json).
"""
from __future__ import annotations

import os
import urllib.parse
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from packages.data.providers.sources_common import (
    Refresher,
    get_json,
    get_text,
    load,
    network_allowed,
)

EVERY = {"stablecoins": 6 * 3600, "btc_onchain": 3600, "mempool": 900, "fear_greed": 6 * 3600,
         "credit_liquidity": 6 * 3600, "cot": 24 * 3600}
FRED_SERIES: dict[str, str] = {
    "BAMLH0A0HYM2": "Yüksek getiri tahvil spread'i (%)",
    "STLFSI4": "St. Louis finansal stres endeksi",
    "NFCI": "Chicago finansal koşullar endeksi",
    "WALCL": "Fed bilançosu (milyon $)",
    "RRPONTSYD": "Gecelik ters repo (milyar $)",
}
CFTC_MARKETS: dict[str, str] = {"088691": "XAUUSD", "084691": "XAGUSD", "085692": "COPPER", "067651": "WTI",
                                "133741": "BTCUSD", "146021": "ETHUSD", "13874A": "SP500"}


def path() -> Path:
    return Path(os.environ.get("ALT_DATA_PATH", "data/runtime/alt_data.json"))


def _pct(now: float, before: float | None) -> float | None:
    return round((now - before) / before * 100.0, 3) if before else None


def stablecoins() -> dict[str, Any] | None:
    data = get_json("https://stablecoins.llama.fi/stablecoins?includePrices=false")
    assets = (data or {}).get("peggedAssets") if isinstance(data, dict) else None
    if not assets:
        return None

    def total(key: str) -> float:
        return sum(float(((a.get(key) or {}).get("peggedUSD")) or 0.0)
                   for a in assets if a.get("pegType") == "peggedUSD")

    now = total("circulating")
    if now <= 0:
        return None
    top = sorted(((a.get("symbol"), float((a.get("circulating") or {}).get("peggedUSD") or 0.0))
                  for a in assets if a.get("pegType") == "peggedUSD"), key=lambda x: -x[1])[:5]
    return {"total_usd": round(now, 0), "change_1d_pct": _pct(now, total("circulatingPrevDay")),
            "change_7d_pct": _pct(now, total("circulatingPrevWeek")),
            "change_30d_pct": _pct(now, total("circulatingPrevMonth")),
            "top": [{"symbol": s, "usd": round(v, 0)} for s, v in top]}


def _chart(name: str) -> list[float]:
    data = get_json(f"https://api.blockchain.info/charts/{name}?timespan=30days&format=json")
    values = (data or {}).get("values") if isinstance(data, dict) else None
    return [float(v["y"]) for v in values or [] if isinstance(v, dict) and v.get("y") is not None]


def btc_onchain() -> dict[str, Any] | None:
    tx = _chart("n-transactions")
    hr = _chart("hash-rate")
    if not tx and not hr:
        return None

    def summary(vals: list[float]) -> dict[str, Any] | None:
        if not vals:
            return None
        last7 = vals[-7:]
        return {"last": round(vals[-1], 2), "avg_7d": round(sum(last7) / len(last7), 2),
                "avg_30d": round(sum(vals) / len(vals), 2)}

    return {"transactions_per_day": summary(tx), "hash_rate_th_s": summary(hr)}


def mempool() -> dict[str, Any] | None:
    pool = get_json("https://mempool.space/api/mempool")
    fees = get_json("https://mempool.space/api/v1/fees/recommended")
    if not isinstance(pool, dict) or not isinstance(fees, dict):
        return None
    return {"pending_tx": pool.get("count"), "pending_vsize": pool.get("vsize"),
            "fee_fastest_sat_vb": fees.get("fastestFee"), "fee_hour_sat_vb": fees.get("hourFee")}


def fear_greed() -> dict[str, Any] | None:
    data = get_json("https://api.alternative.me/fng/?limit=7")
    rows = (data or {}).get("data") if isinstance(data, dict) else None
    if not rows:
        return None
    vals = [int(r["value"]) for r in rows if str(r.get("value", "")).isdigit()]
    if not vals:
        return None
    return {"value": vals[0], "classification": rows[0].get("value_classification"),
            "avg_7d": round(sum(vals) / len(vals), 1)}


def _num(v: Any) -> float | None:
    try:
        out = float(v)
    except (TypeError, ValueError):
        return None
    return out if out == out else None


def fred_csv(series_id: str) -> list[tuple[str, float]]:
    """FRED anahtarsız CSV: [(tarih, değer)] eskiden yeniye; boş değer atlanır."""
    text = get_text(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={urllib.parse.quote(series_id)}",
                    headers={"Accept": "text/csv,*/*"})
    rows: list[tuple[str, float]] = []
    for line in (text or "").splitlines()[1:]:
        parts = line.split(",")
        if len(parts) == 2 and _num(parts[1]) is not None:
            rows.append((parts[0], float(parts[1])))
    return rows


def _latest_and_4w(rows: list[tuple[str, float]]) -> dict[str, Any] | None:
    if not rows:
        return None
    day, value = rows[-1]
    cutoff = (date.fromisoformat(day) - timedelta(days=28)).isoformat()
    prev = next((v for d, v in reversed(rows) if d <= cutoff), None)
    return {"date": day, "value": value, "change_4w": round(value - prev, 4) if prev is not None else None}


def tga() -> dict[str, Any] | None:
    url = ("https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/dts/"
           "operating_cash_balance?sort=-record_date&page%5Bsize%5D=60")
    rows = [r for r in ((get_json(url) or {}).get("data") or []) if "Closing Balance" in str(r.get("account_type"))]
    vals = [(r["record_date"], _num(r.get("open_today_bal"))) for r in rows if _num(r.get("open_today_bal")) is not None]
    if not vals:
        return None
    day, latest = vals[0]
    week = next((v for d, v in vals if d <= (date.fromisoformat(day) - timedelta(days=7)).isoformat()), None)
    return {"date": day, "tga_musd": latest, "change_1w_musd": round(latest - week, 1) if week is not None else None}


def credit_liquidity() -> dict[str, Any] | None:
    """FRED kredi/stres/likidite serileri + TGA + net likidite (milyon $)."""
    series = {}
    for sid, label in FRED_SERIES.items():
        row = _latest_and_4w(fred_csv(sid))
        if row:
            series[sid] = {"label": label, **row}
    t = tga()
    if not series and not t:
        return None
    out: dict[str, Any] = {"series": series, "tga": t}
    walcl, rrp = (series.get("WALCL") or {}).get("value"), (series.get("RRPONTSYD") or {}).get("value")
    if walcl is not None and rrp is not None and t:
        out["net_liquidity_musd"] = round(walcl - t["tga_musd"] - rrp * 1000.0, 1)
        out["net_liquidity_formula"] = "Fed bilançosu − TGA − ters repo"
    return out


def cot() -> dict[str, Any] | None:
    codes = ",".join(f"'{c}'" for c in CFTC_MARKETS)
    qs = urllib.parse.urlencode({"$where": f"cftc_contract_market_code in({codes})",
                                 "$order": "report_date_as_yyyy_mm_dd DESC", "$limit": len(CFTC_MARKETS) * 3})
    rows = get_json(f"https://publicreporting.cftc.gov/resource/6dca-aqww.json?{qs}") or []
    by_code: dict[str, list[dict]] = {}
    for row in rows if isinstance(rows, list) else []:
        by_code.setdefault(str(row.get("cftc_contract_market_code")), []).append(row)
    out: dict[str, Any] = {}
    for code, symbol in CFTC_MARKETS.items():
        hist = by_code.get(code) or []
        if not hist:
            continue

        def _net(r: dict) -> tuple[float | None, float | None]:
            lo, sh, oi = (_num(r.get(k)) for k in ("noncomm_positions_long_all", "noncomm_positions_short_all",
                                                     "open_interest_all"))
            if lo is None or sh is None:
                return None, None
            return lo - sh, (round(100.0 * (lo - sh) / oi, 2) if oi else None)

        net, pct = _net(hist[0])
        prev = _net(hist[1])[0] if len(hist) > 1 else None
        out[symbol] = {"report_date": str(hist[0].get("report_date_as_yyyy_mm_dd") or "")[:10], "net": net,
                       "net_pct_oi": pct, "change_1w": (net - prev) if net is not None and prev is not None else None}
    return out or None


FETCHERS = {"stablecoins": stablecoins, "btc_onchain": btc_onchain, "mempool": mempool,
            "fear_greed": fear_greed, "credit_liquidity": credit_liquidity, "cot": cot}


def collect(force: bool = False) -> dict:
    if not network_allowed():
        return load(path())
    r = Refresher(path())
    for name, fetch in FETCHERS.items():
        r.run(name, EVERY[name], fetch, force=force)
    r.state["missing"] = ["exchange_netflow (ücretsiz resmi kaynak yok)"]
    return r.save()


def report() -> dict:
    return load(path())


__all__ = ["FETCHERS", "collect", "report"]

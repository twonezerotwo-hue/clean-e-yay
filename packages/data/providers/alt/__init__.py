"""Duyarlılık ve zincir verisi (hedef mimari src_alt) — karara girmez, kanıt.

Ücretsiz, anahtarsız kaynaklar:
- DefiLlama stablecoins: ABD dolarına sabit stablecoin toplam arzı ve 1/7/30 günlük
  değişimi (kripto piyasasına giren/çıkan nakit vekili).
- blockchain.com charts: Bitcoin günlük onaylı işlem sayısı ve hash oranı.
- mempool.space: bekleyen işlem sayısı, boyutu ve önerilen ücretler.
- Alternative.me: kripto Korku/Açgözlülük endeksi (değer, sınıf, 7 gün ortalaması).

Borsa giriş/çıkış akışları (exchange netflow) ücretsiz ve resmi bir kaynakta yok; eksik
olarak raporlanır. Sonuç ``ALT_DATA_PATH`` (varsayılan data/runtime/alt_data.json).
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from packages.data.providers.sources_common import Refresher, get_json, load, network_allowed

EVERY = {"stablecoins": 6 * 3600, "btc_onchain": 3600, "mempool": 900, "fear_greed": 6 * 3600}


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


FETCHERS = {"stablecoins": stablecoins, "btc_onchain": btc_onchain, "mempool": mempool,
            "fear_greed": fear_greed}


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

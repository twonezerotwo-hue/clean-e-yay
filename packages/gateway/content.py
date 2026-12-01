"""B2B içerik (ui_b2b): sinyal, kanıt ve karne — lisans kapılı, TR/EN.

Sinyal tick'in yayımladığı son karar matrisinden okunur (karar yeniden hesaplanmaz). Her
sinyalin türediği veri kaynağı (teknik hücrenin `source`'u) lisans envanterinde başkalarına
gösterime açık değilse sinyal "license_pending" olarak işaretlenir, yön ve skor verilmez.
Ham fiyat hiç verilmez; yalnız türetilmiş yön, skor ve aday eylem.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

TEXT = {
    "tr": {"bullish": "yükseliş", "bearish": "düşüş", "neutral": "nötr", "hold": "bekle", "open_long": "alış adayı",
           "open_short": "satış adayı", "license": "Veri lisansı başkalarına gösterime izin vermiyor",
           "note": "Kâğıt işlem karar desteği; yatırım tavsiyesi değildir."},
    "en": {"bullish": "bullish", "bearish": "bearish", "neutral": "neutral", "hold": "hold", "open_long": "long candidate",
           "open_short": "short candidate", "license": "Data licence does not allow third-party display",
           "note": "Paper-trading decision support; not investment advice."},
}


def _t(lang: str) -> dict[str, str]:
    return TEXT.get(lang if lang in TEXT else "tr", TEXT["tr"])


def fetcher_of(source: str | None, base_source: str | None = None) -> str | None:
    """Teknik hücre kaynağı → lisans envanterindeki fetcher adı."""
    s = str(source or "")
    if s.startswith("resampled:"):
        s = str(base_source or "")
    if not s:
        return None
    return {"kraken_spot": "kraken"}.get(s, s)


def _display_ok(fetcher: str | None) -> bool:
    if not fetcher:
        return False
    try:
        from packages.ops import licenses

        return licenses.display_allowed(fetcher, "third_party")
    except Exception:
        return False


def signals(lang: str = "tr") -> dict[str, Any]:
    from packages.data.ingestion.pipeline import get_cached_snapshot
    from packages.decision import tick_artifact

    tm = tick_artifact.latest()
    if tm is None:
        return {"status": "NO_DATA", "signals": [], "note": _t(lang)["note"]}
    try:
        tech_all = get_cached_snapshot().technicals_by_tf or {}
    except Exception:
        tech_all = {}
    t = _t(lang)
    out = []
    for d in tm.decisions:
        if d.timeframe == "1w":
            continue
        by_tf = tech_all.get(d.symbol) or {}
        cell = by_tf.get(d.timeframe)
        base = (by_tf.get("1h") or by_tf.get("1d"))
        fetcher = fetcher_of(getattr(cell, "source", None), getattr(base, "source", None))
        row: dict[str, Any] = {"symbol": d.symbol, "timeframe": d.timeframe, "source": fetcher}
        if not _display_ok(fetcher):
            out.append({**row, "status": "license_pending", "reason": t["license"]})
            continue
        direction = getattr(d.consensus, "direction", "neutral")
        out.append({**row, "status": "ok", "direction": direction, "direction_label": t.get(direction, direction),
                    "score": round(float(d.consensus.score), 2), "action": d.action,
                    "action_label": t.get(d.action, d.action),
                    "confidence": round(float(d.confidence), 3) if d.confidence is not None else None})
    return {"status": "OK", "generated_at": datetime.now(UTC).isoformat(), "snapshot_id": tm.snapshot_id,
            "signals": out, "delivered": sum(1 for r in out if r["status"] == "ok"), "note": t["note"]}


def evidence(lang: str = "tr") -> dict[str, Any]:
    """Şirket temel sinyalleri (SEC/FDA/klinik kaynaklı; lisans kapılı)."""
    from packages.data.providers import fundamentals

    t = _t(lang)
    rows = []
    for sym, row in ((fundamentals.report() or {}).get("by_symbol") or {}).items():
        sig = (row or {}).get("signal") or {}
        parts = [p.get("source") for p in sig.get("parts") or []]
        fetchers = {"earnings": "finnhub", "guidance": "sec_edgar", "fda": "openfda", "trial_stopped": "clinicaltrials_gov"}
        srcs = sorted({fetchers.get(p, p) for p in parts if p})
        if not sig or not srcs:
            continue
        if not all(_display_ok(s) for s in srcs):
            rows.append({"symbol": sym, "status": "license_pending", "sources": srcs, "reason": t["license"]})
            continue
        rows.append({"symbol": sym, "status": "ok", "direction": sig.get("direction"),
                     "direction_label": t.get(str(sig.get("direction")), sig.get("direction")),
                     "strength": sig.get("strength"), "parts": parts, "sources": srcs})
    return {"status": "OK", "evidence": rows, "note": t["note"]}


def scorecard(lang: str = "tr") -> dict[str, Any]:
    """Sistemin kendi performans karnesi (türetilmiş istatistik; üçüncü taraf verisi değil)."""
    from packages.learning.summary import build_summary

    try:
        rep = build_summary().get("performance_readiness") or {}
    except Exception:
        rep = {}
    crit = {c.get("id"): c for c in rep.get("criteria") or []}
    pick = ("clean_sample", "positive_expectancy", "net_of_costs", "significant_edge", "walk_forward")
    return {"status": "OK" if rep else "NO_DATA", "score": rep.get("score"), "readiness": rep.get("status"),
            "criteria": [{"id": k, "passed": (crit.get(k) or {}).get("passed"), "value": (crit.get(k) or {}).get("value")}
                         for k in pick if k in crit],
            "note": _t(lang)["note"]}


__all__ = ["evidence", "fetcher_of", "scorecard", "signals"]

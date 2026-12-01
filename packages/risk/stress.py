"""Stres testi ve kuyruk riski (hedef mimari: ln_stress) — salt rapor.

Açık paper pozisyonlarına arşivdeki GERÇEK günlük getirileri uygular:
- Tarihsel portföy günlük P&L dağılımı (pozisyonlar o günlerde tutulsaydı) →
  VaR 95/99 ve CVaR 95/99 (beklenen kuyruk kaybı), % başlangıç sermayesi.
- En kötü tarihsel gün ve en kötü ardışık 5 gün.
- Pozisyon başına en ters tek gün.
Sonuç günlük zarar sınırıyla (risk_gates.max_daily_loss_pct) kıyaslanır ve
aşılıyorsa uyarı verir; limit DEĞİŞTİRMEZ, RiskGate'e dokunmaz.

Adlandırılmış senaryolar (config/stress_scenarios_v1.0.yaml: 2008, COVID, 2022 faiz
şoku, FTX, Ağustos 2024) açık kitaba o dönemin gerçek sembol getirilerini uygular;
senaryo kaybı en büyük düşüş sınırıyla (max_drawdown_pct), en ters tek gün günlük
sınırla kıyaslanır. `limit_suggestion` açık kitabın iki sınıra da sığması için
maruziyet ölçeği ÖNERİR (≤ 1); hiçbir şeyi uygulamaz.

Fiyat yalnız diskten (bar arşivi + OHLCV önbelleği); ağ yok. Arşivi olmayan
pozisyon rapora girmez ve `unpriced` listesinde görünür (uydurma yok).
"""
from __future__ import annotations

from datetime import date
from functools import lru_cache
from itertools import pairwise
from typing import Any

import yaml

from packages.data.registry.loader import CONFIG_DIR, load_thresholds

_MIN_DAYS = 60


def _daily_returns(symbol: str) -> dict[date, float]:
    from packages.data.providers.ohlcv import cache, history

    try:
        cached = cache.load(symbol, "1d")
        bars = history.merged(history.load(symbol, "1d"), list(cached.bars) if cached else [])
    except Exception:
        return {}
    out: dict[date, float] = {}
    for prev, cur in pairwise(bars):
        if prev.close:
            out[cur.ts.date()] = cur.close / prev.close - 1.0
    return out


def _tail(losses: list[float], q: float) -> tuple[float, float]:
    """(VaR, CVaR) — kayıp olarak pozitif değer; q = 0.95 / 0.99."""
    ordered = sorted(losses, reverse=True)
    k = max(1, round(len(ordered) * (1.0 - q)))
    return ordered[k - 1], sum(ordered[:k]) / k


@lru_cache(maxsize=1)
def _scenario_table() -> dict[str, dict]:
    with open(CONFIG_DIR / "stress_scenarios_v1.0.yaml", encoding="utf-8") as fh:
        return dict((yaml.safe_load(fh) or {}).get("scenarios") or {})


def scenarios(book: list[tuple[str, float]], equity: float, *, daily_limit_pct: float,
              dd_limit_pct: float) -> list[dict[str, Any]]:
    """Açık kitap (sembol, işaretli USD) her adlandırılmış senaryoda; kayıp % sermaye, pozitif."""
    out = []
    for name, sc in _scenario_table().items():
        shocks = sc.get("shocks") or {}
        covered = [(s, usd) for s, usd in book if s in shocks]
        window = sum(-usd * shocks[s]["window_pct"] for s, usd in covered) / equity
        # her pozisyonun penceredeki kendi en ters günü (long: en kötü, short: en iyi gün)
        worst_day = sum(-usd * (shocks[s]["worst_day_pct"] if usd > 0 else shocks[s]["best_day_pct"])
                        for s, usd in covered) / equity
        out.append({
            "name": name, "label": sc.get("label", name),
            "from": str(sc.get("from")), "to": str(sc.get("to")),
            "covered": sorted({s for s, _ in covered}),
            "uncovered": sorted({s for s, _ in book if s not in shocks}),
            "loss_pct": round(window, 3), "worst_day_loss_pct": round(worst_day, 3),
            "exceeds_drawdown_limit": window > dd_limit_pct,
            "exceeds_daily_limit": worst_day > daily_limit_pct,
        })
    return out


def limit_suggestion(cvar99: float | None, scen: list[dict], *, daily_limit_pct: float,
                     dd_limit_pct: float) -> dict[str, Any]:
    """Açık kitabın günlük ve düşüş sınırına sığması için maruziyet ölçeği önerisi (≤ 1)."""
    scales = {}
    if cvar99 and cvar99 > 0:
        scales["cvar_99"] = min(1.0, daily_limit_pct / cvar99)
    worst = max(scen, key=lambda r: r["loss_pct"], default=None)
    if worst and worst["loss_pct"] > 0:
        scales[worst["name"]] = min(1.0, dd_limit_pct / worst["loss_pct"])
    worst_day = max(scen, key=lambda r: r["worst_day_loss_pct"], default=None)
    if worst_day and worst_day["worst_day_loss_pct"] > 0:
        scales[worst_day["name"] + ":day"] = min(1.0, daily_limit_pct / worst_day["worst_day_loss_pct"])
    scale = min(scales.values(), default=1.0)
    return {
        "exposure_scale": round(scale, 3),
        "binding": min(scales, key=scales.__getitem__) if scale < 1.0 else None,
        "by_limit": {k: round(v, 3) for k, v in scales.items()},
        "note": ("Öneri: açık kitabı bu ölçeğe indirmek sınırları tarihsel kötü durumda korur; "
                 "uygulanmaz, karar owner'da." if scale < 1.0 else "Açık kitap iki sınıra da sığıyor."),
    }


def report(state: Any) -> dict[str, Any]:
    th = load_thresholds()
    equity = float(getattr(state, "equity_usd", 0.0) or 0.0)
    limit_pct = float((th.get("risk_gates") or {}).get("max_daily_loss_pct", 0.02)) * 100.0
    dd_pct = float((th.get("risk_gates") or {}).get("max_drawdown_pct", 0.08)) * 100.0
    positions = list(getattr(state, "open_positions", None) or [])
    exposures: list[tuple[str, float]] = []   # (sembol, işaretli USD maruziyet)
    unpriced: list[str] = []
    series: dict[str, dict[date, float]] = {}
    for p in positions:
        sym = p.symbol
        if sym not in series:
            series[sym] = _daily_returns(sym)
        if len(series[sym]) < _MIN_DAYS:
            unpriced.append(sym)
            continue
        sign = 1.0 if p.side == "long" else -1.0
        exposures.append((sym, sign * float(getattr(p, "size_usd", 0.0) or 0.0)))
    base = {
        "positions": len(positions), "priced": len(exposures), "unpriced": sorted(set(unpriced)),
        "equity_usd": round(equity, 2), "daily_loss_limit_pct": round(limit_pct, 3),
    }
    book = [(p.symbol, (1.0 if p.side == "long" else -1.0) * float(getattr(p, "size_usd", 0.0) or 0.0))
            for p in positions]
    scen = scenarios(book, equity, daily_limit_pct=limit_pct, dd_limit_pct=dd_pct) if positions and equity > 0 else []
    base["max_drawdown_limit_pct"] = round(dd_pct, 3)
    if not exposures or equity <= 0:
        out = {**base, "status": "NO_EXPOSURE" if not positions else "NO_DATA"}
        if scen:
            out["scenarios"] = scen
            out["limit_suggestion"] = limit_suggestion(None, scen, daily_limit_pct=limit_pct, dd_limit_pct=dd_pct)
        return out

    days = sorted(set.intersection(*(set(series[s]) for s, _ in exposures)))
    pnl = [sum(usd * series[s][d] for s, usd in exposures) for d in days]
    losses = [-x / equity * 100.0 for x in pnl]          # % sermaye, kayıp pozitif
    var95, cvar95 = _tail(losses, 0.95)
    var99, cvar99 = _tail(losses, 0.99)
    worst_i = max(range(len(losses)), key=losses.__getitem__)
    five = [sum(losses[i:i + 5]) for i in range(len(losses) - 4)] or [0.0]
    per_position = []
    for s, usd in exposures:
        worst = min(usd * r for r in series[s].values())
        per_position.append({"symbol": s, "exposure_usd": round(usd, 2),
                             "worst_day_pct": round(-worst / equity * 100.0, 3)})
    warn = cvar99 > limit_pct
    return {
        **base,
        "status": "OK",
        "days": len(days),
        "window": {"from": days[0].isoformat(), "to": days[-1].isoformat()},
        "var_95_pct": round(var95, 3), "cvar_95_pct": round(cvar95, 3),
        "var_99_pct": round(var99, 3), "cvar_99_pct": round(cvar99, 3),
        "worst_day_pct": round(losses[worst_i], 3), "worst_day": days[worst_i].isoformat(),
        "worst_5d_pct": round(max(five), 3),
        "per_position": per_position,
        "exceeds_daily_limit": warn,
        "scenarios": scen,
        "limit_suggestion": limit_suggestion(cvar99, scen, daily_limit_pct=limit_pct, dd_limit_pct=dd_pct),
        "note": (
            "Kuyruk kaybı (CVaR 99) günlük zarar sınırını aşıyor: açık kitap tarihsel kötü "
            "günde RiskGate frenine takılır." if warn else
            "Kuyruk kaybı günlük zarar sınırının içinde."
        ),
    }


__all__ = ["limit_suggestion", "report", "scenarios"]

"""Grafik ajanı (ag_chart) ve grafik incelemesi (kh_chart) — owner kararı 1 Aralık 2026:
ücretsiz yerel modelle başla.

Grafik ajanı: bir varlığın bir zaman dilimindeki mum grafiğini (chart_render, yalnız
standart kütüphane) yerel görsel modele (qwen2.5vl) gösterir; model formasyon, destek /
direnç seviyeleri ve yön eğilimi yazar. Doğrulama:
- yanıt kayıttaki şemaya uymalı (orkestratör);
- her seviye çizilen barların gerçek fiyat aralığında olmalı ve en az bir mumun dibine
  (destek) ya da tepesine (direnç) yakın olmalı; dayanaksız seviye atılır (uydurma yok).

Grafik incelemesi: etiketlenen varlıkların (son 48 saatte haber analistinin etiketlediği
ya da açık pozisyonu olan; yoksa sırayla evren) bütün zaman dilimleri incelenir ve ajanın
görüşü sistemin kendi teknik oyuyla (karar kaydındaki teknik modül skoru) karşılaştırılır.
Çelişki deterministik kodla yazılır. Sonuçlar kanıt defterine (chart_reviews.jsonl) gider;
KARAR VERMEZ, karar zincirine bağlı değildir.
"""
from __future__ import annotations

import base64
import os
import statistics
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from packages.ops.store import append_jsonl_rotating, read_jsonl_tail

TFS = ("15m", "1h", "4h", "1d")
BARS = {"15m": 96, "1h": 96, "4h": 90, "1d": 90}
TF_TEXT = {"15m": "15-minute", "1h": "1-hour", "4h": "4-hour", "1d": "daily"}
PER_RUN_DEFAULT = 2   # yerel görsel model çağrı başına ~45 sn (8 GB GPU, modeller yer değiştiriyor)
FAILED = frozenset({"no_model", "over_budget", "error", "blocked_input"})
TAG_WINDOW_H = 48
BULL, BEAR = 55.0, 45.0
SYSTEM = (
    "You are a chart reading assistant. Read only the candlestick image and the numbers given. "
    "Return only JSON with keys: pattern (one of uptrend, downtrend, range, double_top, double_bottom, "
    "head_shoulders, triangle, breakout, breakdown, none), levels (list of {price: number, kind: "
    "support|resistance}, at most 3, prices must be where candles actually turned), bias (bullish|bearish|"
    "neutral) and note (one short sentence in Turkish). Do not give trading advice."
)


def path() -> Path:
    return Path(os.environ.get("CHART_REVIEWS_PATH", "data/runtime/chart_reviews.jsonl"))


def _per_run() -> int:
    try:
        return max(0, int(os.environ.get("CHART_AGENT_PER_RUN", PER_RUN_DEFAULT)))
    except ValueError:
        return PER_RUN_DEFAULT


def grounded_levels(levels: Any, bars: list) -> tuple[list[dict], int]:
    """Seviye süzgeci: (kabul edilenler, atılan sayısı). Destek bir mum dibine, direnç bir mum
    tepesine yakın olmalı; tolerans barların medyan aralığının dörtte biri (en az %0,2)."""
    if not isinstance(levels, list) or not bars:
        return [], 0
    lows, highs = [b.low for b in bars], [b.high for b in bars]
    lo, hi = min(lows), max(highs)
    ranges = [(b.high - b.low) / b.close for b in bars if b.close]
    tol = max(0.002, 0.25 * statistics.median(ranges)) if ranges else 0.002
    ok, dropped = [], 0
    for item in levels[:5]:
        try:
            price = float(item["price"])
            kind = str(item["kind"]).strip().lower()
        except (KeyError, TypeError, ValueError):
            dropped += 1
            continue
        if kind not in {"support", "resistance"} or not lo <= price <= hi:
            dropped += 1
            continue
        touches = lows if kind == "support" else highs
        if not any(abs(t - price) / price <= tol for t in touches):
            dropped += 1
            continue
        ok.append({"price": round(price, 6), "kind": kind})
    return ok, dropped


def _lean(score: float | None) -> str | None:
    if score is None:
        return None
    return "bullish" if score >= BULL else "bearish" if score <= BEAR else "neutral"


def agreement(agent_bias: str, system_lean: str | None) -> str:
    if system_lean is None:
        return "no_system_view"
    if agent_bias == system_lean:
        return "agree"
    if {agent_bias, system_lean} == {"bullish", "bearish"}:
        return "contradict"
    return "partial"


def system_views(days: int = 2) -> dict[tuple[str, str], dict[str, Any]]:
    """Karar kaydından (sembol, TF) → sistemin son teknik oyu ve karar yönü."""
    from packages.decision import record

    out: dict[tuple[str, str], dict[str, Any]] = {}
    today = datetime.now(UTC).date()
    for d in range(days - 1, -1, -1):
        for entry in record.load_day((today - timedelta(days=d)).isoformat()):
            for cell in entry.get("cells") or []:
                tech = next((m for m in cell.get("modules") or [] if m.get("name") == "touche"), None)
                out[(cell.get("symbol"), cell.get("timeframe"))] = {
                    "technical_score": tech.get("score") if tech else None,
                    "decision_direction": cell.get("direction"), "at": entry.get("ts")}
    return out


def review(symbol: str, tf: str, bars: list, *, system: dict[str, Any] | None = None,
           client: Any = None) -> dict[str, Any] | None:
    """Tek grafik incelemesi. Bar yetmezse None; çağrı yapılamadıysa yalnız ``outcome``
    taşıyan kayıt (deftere yazılmaz, sonra yeniden denenir)."""
    from packages.agent import chart_render, orchestrator

    view = bars[-BARS.get(tf, 90):]
    if len(view) < 30:
        return None
    png, _scale = chart_render.render(view)
    last = view[-1]
    # Izgara değerleri verilmez: model onları seviye diye geri yazıyordu (1 Aralık denemesi).
    user = (f"{symbol} {TF_TEXT.get(tf, tf)} candlestick chart, last {len(view)} bars, oldest on the left. "
            f"Lowest low {min(b.low for b in view):.6g} (bottom of the candles), highest high "
            f"{max(b.high for b in view):.6g} (top of the candles), last close {last.close:.6g}.")
    res = orchestrator.call("chart_agent", SYSTEM, user, images=[base64.b64encode(png).decode()], client=client)
    if res.outcome in FAILED:
        return {"outcome": res.outcome}
    data = res.data if isinstance(res.data, dict) else {}
    valid = res.outcome == "ok"
    levels, dropped = grounded_levels(data.get("levels"), view) if valid else ([], 0)
    bias = str(data.get("bias") or "").lower() if valid else None
    sysv = system or {}
    lean = _lean(sysv.get("technical_score"))
    return {
        "symbol": symbol, "timeframe": tf, "bar_ts": last.ts.isoformat(), "reviewed_at": time.time(),
        "model": res.model, "outcome": res.outcome,
        "pattern": str(data.get("pattern") or "").lower() if valid else None,
        "bias": bias, "levels": levels, "dropped_levels": dropped,
        "note": str(data.get("note") or "")[:240] if valid else None,
        "system_technical_score": sysv.get("technical_score"), "system_lean": lean,
        "decision_direction": sysv.get("decision_direction"),
        "agreement": agreement(bias, lean) if bias else None,
    }


def _bars(symbol: str, tf: str) -> list:
    """Ağ yok: arşiv + sağlayıcı disk önbelleği (yalnız kapanmış barlar arşivde)."""
    from packages.data.providers.ohlcv import cache, history

    try:
        live = cache.load(symbol, tf)
        return history.merged(history.load(symbol, tf), list(live.bars) if live else [])
    except Exception:
        return []


def tagged_symbols(now: float | None = None) -> list[str]:
    """Son 48 saatte haber analistinin etiketlediği + açık pozisyonu olan semboller."""
    from packages.agent import news_analyst

    now = time.time() if now is None else now
    out: list[str] = []
    for row in reversed(read_jsonl_tail(news_analyst.path(), 500)):
        if now - float(row.get("labeled_at") or 0) > TAG_WINDOW_H * 3600:
            continue
        for lab in row.get("labels") or []:
            if lab.get("symbol") and lab["symbol"] not in out:
                out.append(lab["symbol"])
    try:
        from packages.paper import state as paper_state

        for p in paper_state.load().open_positions:
            if p.symbol not in out:
                out.append(p.symbol)
    except Exception:
        pass
    return out


def run(client: Any = None, limit: int | None = None) -> dict[str, Any]:
    """Etiketli varlıkların incelenmemiş son barlarını incele; özet döndür."""
    from packages.agent import orchestrator
    from packages.data.registry import assets as asset_registry

    limit = _per_run() if limit is None else limit
    if limit <= 0:
        return {"status": "OFF"}
    if client is None and not orchestrator.available("chart_agent"):
        return {"status": "NO_MODEL"}
    done = {f"{r.get('symbol')}|{r.get('timeframe')}|{r.get('bar_ts')}" for r in read_jsonl_tail(path(), 3000)
            if r.get("outcome")}
    last_seen: dict[str, float] = {}
    for r in read_jsonl_tail(path(), 3000):
        last_seen[r.get("symbol")] = max(last_seen.get(r.get("symbol"), 0.0), float(r.get("reviewed_at") or 0))
    tagged = tagged_symbols()
    rest = sorted(set(asset_registry.trade_symbols()) - set(tagged), key=lambda s: last_seen.get(s, 0.0))
    views = system_views()
    rows, contradictions, stopped = [], 0, None
    for sym in [*tagged, *rest]:
        for tf in TFS:
            if len(rows) >= limit:
                break
            bars = _bars(sym, tf)
            if len(bars) < 30 or f"{sym}|{tf}|{bars[-1].ts.isoformat()}" in done:
                continue
            row = review(sym, tf, bars, system=views.get((sym, tf)), client=client)
            if row is None:
                continue
            if row.get("outcome") in FAILED:   # model düştü / tavan doldu: bu turu bırak
                stopped = row["outcome"]
                break
            row["tagged"] = sym in tagged
            rows.append(row)
            contradictions += int(row.get("agreement") == "contradict")
        if len(rows) >= limit or stopped:
            break
    for row in rows:
        append_jsonl_rotating(path(), row, max_bytes=5_000_000)
    return {"status": "OK", "reviews": len(rows), "contradictions": contradictions, "tagged": len(tagged),
            **({"stopped": stopped} if stopped else {})}


def report(last: int = 400) -> dict[str, Any]:
    rows = [r for r in read_jsonl_tail(path(), last) if r.get("outcome")]
    if not rows:
        return {"status": "NO_DATA"}
    valid = [r for r in rows if r.get("outcome") == "ok"]
    compared = [r for r in valid if r.get("agreement") in {"agree", "partial", "contradict"}]
    kept = sum(len(r.get("levels") or []) for r in valid)
    dropped = sum(int(r.get("dropped_levels") or 0) for r in valid)
    latest: dict[str, dict] = {}
    for r in rows:
        latest[f"{r['symbol']}|{r['timeframe']}"] = r
    recent = sorted(latest.values(), key=lambda r: float(r.get("reviewed_at") or 0), reverse=True)[:8]
    return {
        "status": "OK", "reviews": len(rows), "valid_share": round(len(valid) / len(rows), 4),
        "grounded_level_share": round(kept / (kept + dropped), 4) if kept + dropped else None,
        "agreement": {k: sum(1 for r in compared if r["agreement"] == k) for k in ("agree", "partial", "contradict")},
        "recent": [{k: r.get(k) for k in ("symbol", "timeframe", "pattern", "bias", "system_lean", "agreement",
                                          "levels", "note", "reviewed_at", "tagged")} for r in recent],
    }


__all__ = ["agreement", "grounded_levels", "report", "review", "run", "system_views", "tagged_symbols"]

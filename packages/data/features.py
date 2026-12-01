"""Özellik deposu (hedef mimari dp_features) — kararın özellikleri buradan okunur.

Tick, anlık görüntüyü kurduktan hemen sonra karar için kullanılacak özellikleri depoya
yazar ve kararı depodan GERİ OKUNAN değerlerle verir (owner onayı 1 Aralık 2026,
karar listesi m_dp_features; şart: karar bayt-aynı kalmalı):
- teknik (RSI, MACD, ATR, EMA dizilimi, skor, bar sayısı, kaynak, durum) ve oynaklık
  (gerçekleşen oynaklık, z-skoru, rejim, durum): varlık × TF × bar zamanı;
- türev (funding, açık pozisyon, sıkışma): sembol başına ayrı seri (``deriv``), saat
  dilimine göre gruplanır; bara bağlı değildir, her gözlemde değişebilir.
Depo REVİZYONLUDUR: değer değişince yeni satır (bar kapandıktan sonra gelen veri
düzeltmesi dahil), aynı değer tekrar yazılmaz. Karar en son revizyonu okur, ``as_of``
araştırmada o an bilineni verir. Sürüm = özellik seti + kod commit'i.

Yazma ya da okuma düşerse karar anlık görüntüdeki değerlerle sürer (sebep tick
kalp atışında görünür); depo kararı asla durdurmaz. Fikstür (test) verisi canlı
depoya yazılmaz; golden replay kendi geçici deposunda bu yolu aynen koşar.
"""
from __future__ import annotations

import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from packages.data import timeseries

FEATURE_SET = "fs2"   # fs2 (1 Aralık 2026): revizyonlar + türev ayrı seri; fs1 bar başına ilk değer
DERIV_TF = "deriv"
TECHNICAL = ("rsi", "macd", "atr", "ema_stack", "score", "bars_used", "source", "status")
VOLATILITY = ("realized_vol", "rv_short", "rv_medium", "rv_long", "vol_zscore", "regime", "vol_state")
DERIVATIVES = ("funding_rate", "funding_annualized", "open_interest_usd", "oi_change_pct", "squeeze_proxy",
               "squeeze_level", "funding_bias")
_DERIV_RETENTION_ENV = "FEATURE_DERIV_RETENTION_DAYS"
_DERIV_RETENTION_DEFAULT = 30


def version() -> str:
    try:
        from packages.decision import record

        commit = str(record.versions().get("commit") or "unknown")[:12]
    except Exception:
        commit = "unknown"
    return f"{FEATURE_SET}:{commit}"


def _get(obj: Any, key: str) -> Any:
    return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)


def _pick(obj: Any, keys: tuple[str, ...]) -> dict[str, Any] | None:
    if obj is None:
        return None
    return {k: _get(obj, k) for k in keys}


def _ts(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _hour(ts: datetime) -> datetime:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return ts.replace(minute=0, second=0, microsecond=0)


def rows_from_snapshot(snap: Any) -> list[tuple[str, str, datetime, dict[str, Any]]]:
    """(sembol, TF, bar zamanı, özellikler). Bar zamanı olmayan hücre atlanır; türev
    satırları TF=``deriv`` ve gözlemin saat dilimiyle."""
    tech_all = _get(snap, "technicals_by_tf") or {}
    vol_all = _get(snap, "volatility") or {}
    deriv_all = _get(snap, "derivatives") or {}
    out = []
    for symbol, by_tf in tech_all.items():
        for tf, tech in (by_tf or {}).items():
            bar_ts = _ts(_get(tech, "ts"))
            if bar_ts is None:
                continue
            vol = (vol_all.get(symbol) or {}).get(tf) if isinstance(vol_all, dict) else None
            out.append((symbol, tf, bar_ts, {
                "technical": _pick(tech, TECHNICAL),
                "volatility": _pick(vol, VOLATILITY),
            }))
    if isinstance(deriv_all, dict):
        for symbol, deriv in deriv_all.items():
            obs = _ts(_get(deriv, "ts"))
            if deriv is None or obs is None:
                continue
            out.append((symbol, DERIV_TF, _hour(obs), {"derivatives": _pick(deriv, DERIVATIVES)}))
    return out


def _fixture() -> bool:
    from packages.data.providers.ohlcv import is_fixture_mode

    return is_fixture_mode()


def record(snap: Any) -> int:
    """Anlık görüntünün özelliklerini depoya yaz; yeni revizyon sayısı."""
    if _fixture():
        return 0
    ver = version()
    return timeseries.put_feature_rows([(s, tf, ts, ver, d) for s, tf, ts, d in rows_from_snapshot(snap)])


def _apply(model: Any, stored: dict[str, Any] | None, keys: tuple[str, ...]) -> tuple[Any, bool]:
    """Modelin özellik alanlarını depodaki değerle kur; (yeni model, değer farklı mıydı)."""
    if model is None or not stored:
        return model, False
    update = {k: stored[k] for k in keys if k in stored}
    differs = any(_get(model, k) != v for k, v in update.items())
    if hasattr(model, "model_copy"):
        return model.model_copy(update=update), differs
    if isinstance(model, dict):
        return {**model, **update}, differs
    return model, differs


def _hydrate(snap: Any, rows: list, stored: dict[tuple, dict], ver: str) -> tuple[Any, dict[str, int]]:
    tech_all = dict(_get(snap, "technicals_by_tf") or {})
    vol_all = dict(_get(snap, "volatility") or {})
    deriv_all = dict(_get(snap, "derivatives") or {})
    stats = {"cells": len(rows), "read": 0, "missing": 0, "changed": 0}
    swapped: dict[int, Any] = {}   # eski teknik nesne → depodan kurulan (eski `technicals` aynı nesneyi tutar)
    for symbol, tf, ts, _ in rows:
        data = stored.get((symbol, tf, ts, ver))
        if data is None:
            stats["missing"] += 1
            continue
        stats["read"] += 1
        if tf == DERIV_TF:
            new, diff = _apply(deriv_all.get(symbol), data.get("derivatives"), DERIVATIVES)
            deriv_all[symbol] = new
            stats["changed"] += int(diff)
            continue
        by_tf = dict(tech_all.get(symbol) or {})
        old_tech = by_tf.get(tf)
        new_tech, d1 = _apply(old_tech, data.get("technical"), TECHNICAL)
        if old_tech is not None:
            swapped[id(old_tech)] = new_tech
        by_tf[tf] = new_tech
        tech_all[symbol] = by_tf
        d2 = False
        vol_by_tf = vol_all.get(symbol)
        if isinstance(vol_by_tf, dict) and tf in vol_by_tf:
            vol_by_tf = dict(vol_by_tf)
            vol_by_tf[tf], d2 = _apply(vol_by_tf[tf], data.get("volatility"), VOLATILITY)
            vol_all[symbol] = vol_by_tf
        stats["changed"] += int(d1 or d2)
    if hasattr(snap, "__dataclass_fields__"):
        legacy = {sym: swapped.get(id(t), t) for sym, t in (_get(snap, "technicals") or {}).items()}
        snap = replace(snap, technicals=legacy, technicals_by_tf=tech_all or _get(snap, "technicals_by_tf"),
                       volatility=vol_all, derivatives=deriv_all)
    return snap, stats


def _prune_derivatives(now: datetime) -> None:
    try:
        days = int(os.environ.get(_DERIV_RETENTION_ENV, _DERIV_RETENTION_DEFAULT))
    except ValueError:
        days = _DERIV_RETENTION_DEFAULT
    if days > 0 and now.minute == 0:   # saatte bir kez yeter (tick saatin ilk dakikasında)
        timeseries.prune_features(DERIV_TF, now - timedelta(days=days))


def decision_snapshot(snap: Any, *, allow_fixture: bool = False) -> tuple[Any, dict[str, Any]]:
    """Özellikleri depoya yaz, depodan geri oku ve kararın kullanacağı anlık görüntüyü
    döndür. ``status``: hücre, yazılan revizyon, okunan, eksik ve değeri farklı çıkan
    sayıları. Fikstür modunda (golden hariç) depo kullanılmaz, görüntü aynen döner."""
    if _fixture() and not allow_fixture:
        return snap, {"mode": "fixture"}
    ver = version()
    rows = rows_from_snapshot(snap)
    written = timeseries.put_feature_rows([(s, tf, ts, ver, d) for s, tf, ts, d in rows])
    stored = timeseries.latest_feature_rows([(s, tf, ts, ver) for s, tf, ts, _ in rows])
    out, stats = _hydrate(snap, rows, stored, ver)
    if not allow_fixture:
        try:
            _prune_derivatives(datetime.now(UTC))
        except Exception:
            pass
    return out, {"mode": "store", "version": ver, "written": written, **stats}


__all__ = ["DERIV_TF", "FEATURE_SET", "decision_snapshot", "record", "rows_from_snapshot", "version"]

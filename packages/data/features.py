"""Özellik deposu (hedef mimari dp_features).

Tick'in karar için kullandığı anlık görüntüdeki özellikler — teknik (RSI, MACD, ATR,
EMA dizilimi, skor), oynaklık (gerçekleşen oynaklık, z-skoru, rejim) ve türev
(funding, açık pozisyon, sıkışma) — her varlık × TF için bar başına BİR KEZ, sürüm
etiketiyle zaman serisi deposuna yazılır. Sürüm = özellik seti + kod commit'i; kod
değişince aynı bar yeni sürümle yeniden kaydedilir. Nokta-zaman okunur
(``timeseries.get_features(as_of=...)``).

Salt kayıt: karar zinciri özellikleri bugün hâlâ anlık görüntüden okur; depo
araştırma, backtest ve ekran içindir. Fikstür (test) verisi yazılmaz.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from packages.data import timeseries

FEATURE_SET = "fs1"
TECHNICAL = ("rsi", "macd", "atr", "ema_stack", "score", "bars_used", "source", "status")
VOLATILITY = ("realized_vol", "rv_short", "rv_medium", "rv_long", "vol_zscore", "regime", "vol_state")
DERIVATIVES = ("funding_rate", "funding_annualized", "open_interest_usd", "oi_change_pct", "squeeze_proxy",
               "squeeze_level", "funding_bias")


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


def rows_from_snapshot(snap: Any) -> list[tuple[str, str, datetime, dict[str, Any]]]:
    """(sembol, TF, bar zamanı, özellikler) — bar zamanı olmayan hücre atlanır."""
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
                "derivatives": _pick(deriv_all.get(symbol) if isinstance(deriv_all, dict) else None, DERIVATIVES),
            }))
    return out


def record(snap: Any) -> int:
    """Anlık görüntünün özelliklerini depoya yaz; yeni yazılan satır sayısı."""
    from packages.data.providers.ohlcv import is_fixture_mode

    if is_fixture_mode():
        return 0
    ver = version()
    return sum(1 for sym, tf, ts, data in rows_from_snapshot(snap)
               if timeseries.put_features(sym, tf, ts, ver, data))


__all__ = ["FEATURE_SET", "record", "rows_from_snapshot", "version"]

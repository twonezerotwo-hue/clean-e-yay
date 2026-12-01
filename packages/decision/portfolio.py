"""Portföy yöneticisi (kh_portfolio) ve EV maliyet ekleri (kh_ev) — config/portfolio_v1.0.yaml.

- Tema bütçesi: aynı temada aynı yönde en çok N açık pozisyon (yalnız engeller).
- Açılış sırası: aynı turdaki adaylar risk başına beklenen değere (EV, R) göre büyükten
  küçüğe denenir; eskiden sembol sırasıyla ilk gelen yeri kapıyordu.
- Ek maliyet: kripto funding (yalnız ödenirse) + piyasa etkisi (karekök kuralı); EV'den düşülür.
Hepsi kısıtlayıcı: hiçbir aday bunlar yüzünden açılmaz hâle gelmez ya da büyümez.
"""
from __future__ import annotations

import math
from collections.abc import Iterable
from functools import lru_cache
from itertools import pairwise
from typing import Any

import yaml

from packages.data.registry.loader import CONFIG_DIR

CONFIG_FILE = CONFIG_DIR / "portfolio_v1.0.yaml"
STOPLESS_RISK = 0.05


@lru_cache(maxsize=1)
def config() -> dict[str, Any]:
    try:
        return yaml.safe_load(CONFIG_FILE.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}


@lru_cache(maxsize=256)
def theme_of(symbol: str) -> str:
    for theme, members in (config().get("themes") or {}).items():
        if symbol in (members or []):
            return str(theme)
    try:
        from packages.data.registry import assets as asset_registry

        cls = getattr(asset_registry.get(symbol), "asset_class", None)
        if cls:
            return str(cls)
    except Exception:
        pass
    return symbol


def _side(p: Any) -> str:
    return str(getattr(p, "side", "") or "").lower()


def theme_full(symbol: str, side: str, open_positions: Iterable[Any]) -> tuple[bool, int, int]:
    """(bütçe dolu mu, temada aynı yönde açık pozisyon, tavan)."""
    cap = int(config().get("max_same_direction") or 0)
    if cap <= 0:
        return False, 0, 0
    theme = theme_of(symbol)
    n = sum(1 for p in open_positions if _side(p) == side and theme_of(str(getattr(p, "symbol", ""))) == theme)
    return n >= cap, n, cap


def open_risk_usd(open_positions: Iterable[Any]) -> float:
    """Açık pozisyonların stopa kadar toplam riski (USD); stopsuz pozisyon en geniş stop
    tavanıyla (%5, timeframe_stops tavanı) sayılır."""
    total = 0.0
    for p in open_positions:
        size = float(getattr(p, "size_usd", 0.0) or 0.0)
        entry, sl = getattr(p, "entry_price", None), getattr(p, "sl", None)
        if entry and sl:
            total += size * abs(float(entry) - float(sl)) / float(entry)
        else:
            total += size * STOPLESS_RISK
    return total


def risk_budget_factor(open_positions: Iterable[Any], equity_usd: float, candidate_risk_usd: float) -> float:
    """Adayın boyut çarpanına uygulanacak tavan (0–1): bütçede yer kadar. Yalnız küçültür."""
    pct = float(config().get("max_open_risk_pct") or 0.0)
    if pct <= 0 or equity_usd <= 0 or candidate_risk_usd <= 0:
        return 1.0
    room = pct * equity_usd - open_risk_usd(open_positions)
    if room <= 0:
        return 0.0
    return min(1.0, room / candidate_risk_usd)


def open_order(decisions: list[Any]) -> list[Any]:
    """Açılış adayları önce, kendi içinde beklenen değere göre büyükten küçüğe; diğerleri
    eski sırada (kararları değiştirmez, yalnız kapasite dolarken kimin önce açılacağını)."""
    def key(item: tuple[int, Any]) -> tuple[int, float, int]:
        i, d = item
        is_open = getattr(d, "action", None) in ("open_long", "open_short")
        ev = getattr(d, "expected_value", None)
        ev = float(ev) if isinstance(ev, (int, float)) and math.isfinite(ev) else -math.inf
        return (0 if is_open else 1, -ev if is_open else 0.0, i)

    return [d for _, d in sorted(enumerate(decisions), key=key)]


def _adv_usd(symbol: str) -> float | None:
    """20 günlük ortalama işlem hacmi (USD); ağ yok, 1d disk önbelleği."""
    try:
        from packages.data.providers.ohlcv import cache

        live = cache.load(symbol, "1d")
        bars = list(live.bars)[-21:-1] if live else []
    except Exception:
        return None
    vals = [float(b.volume) * float(b.close) for b in bars if b.volume and b.close]
    return sum(vals) / len(vals) if len(vals) >= 10 else None


def _daily_vol(symbol: str) -> float | None:
    try:
        from packages.data.providers.ohlcv import cache

        live = cache.load(symbol, "1d")
        closes = [float(b.close) for b in (list(live.bars)[-21:] if live else []) if b.close]
    except Exception:
        return None
    rets = [math.log(b / a) for a, b in pairwise(closes) if a > 0 and b > 0]
    if len(rets) < 10:
        return None
    m = sum(rets) / len(rets)
    return math.sqrt(sum((r - m) ** 2 for r in rets) / (len(rets) - 1))


def extra_cost_pct(symbol: str, side: str, timeframe: str, snap: Any, size_usd: float) -> dict[str, float]:
    """Ek maliyetler (oran, fiyata göre): funding ve piyasa etkisi. Bilinmeyen kalem 0."""
    costs = config().get("costs") or {}
    out = {"funding": 0.0, "impact": 0.0}
    deriv = (getattr(snap, "derivatives", None) or {}).get(symbol)
    rate = getattr(deriv, "funding_rate", None) if deriv is not None else None
    if rate is not None and getattr(deriv, "verified", True):
        pays = (side == "long" and rate > 0) or (side == "short" and rate < 0)
        hold = float((costs.get("expected_hold_h") or {}).get(timeframe, 0.0))
        interval = float(costs.get("funding_interval_h") or 8.0)
        if pays and hold > 0:
            out["funding"] = abs(float(rate)) * hold / interval
    if symbol not in set(costs.get("impact_skip") or []) and size_usd > 0:
        adv, vol = _adv_usd(symbol), _daily_vol(symbol)
        if adv and vol and adv > 0:
            out["impact"] = float(costs.get("impact_coefficient", 1.0)) * vol * math.sqrt(size_usd / adv)
    return out


__all__ = ["config", "extra_cost_pct", "open_order", "open_risk_usd", "risk_budget_factor", "theme_full", "theme_of"]

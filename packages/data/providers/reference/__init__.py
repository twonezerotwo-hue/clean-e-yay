"""Borsa takvimleri ve kurumsal işlemler (hedef mimari src_ref) — karara girmez.

- Vadeli kontrat son işlem günleri (kurala dayalı, her yıl için hesaplanır):
  WTI (NYMEX CL): teslim ayından önceki ayın 25'inden 3 iş günü önce; 25'i iş günü
  değilse ondan önceki son iş gününden 3 iş günü önce. Brent (ICE BZ): teslim ayından
  iki ay önceki ayın son iş günü (İngiltere iş günü). Bakır, altın, gümüş (COMEX HG, GC,
  SI): teslim ayının sondan üçüncü iş günü; altın ve gümüşte yalnız aktif aylar. Fiyatlar Yahoo sürekli vadelisinden (CL=F, BZ=F, HG=F) geldiği
  için ön ay devri bu günlerde fiyat sıçraması yaratabilir; takvim bunu görünür kılar.
- ABD ve İngiltere borsa tatilleri kuraldan (yılbaşı, MLK, Başkanlar, Kutsal Cuma,
  Anma, Juneteenth, Bağımsızlık, İşçi, Şükran, Noel; İngiltere banka tatilleri).
- Hisse ve ETF temettü ve bölünmeleri (Yahoo grafik olayları).

Sonuç ``REFERENCE_DATA_PATH`` (varsayılan data/runtime/reference_data.json).
"""
from __future__ import annotations

import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from packages.data.providers.sources_common import Refresher, get_json, load, network_allowed

EVERY_ACTIONS = 24 * 3600


def path() -> Path:
    return Path(os.environ.get("REFERENCE_DATA_PATH", "data/runtime/reference_data.json"))


# ── tatiller ──────────────────────────────────────────────────────────────────
def _easter(year: int) -> date:
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month = (h + m - 7 * n + 114) // 31
    day = (h + m - 7 * n + 114) % 31 + 1
    return date(year, month, day)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    d = date(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    d = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _observed_us(d: date) -> date:
    return d - timedelta(days=1) if d.weekday() == 5 else d + timedelta(days=1) if d.weekday() == 6 else d


def us_holidays(year: int) -> set[date]:
    return {
        _observed_us(date(year, 1, 1)), _nth_weekday(year, 1, 0, 3), _nth_weekday(year, 2, 0, 3),
        _easter(year) - timedelta(days=2), _last_weekday(year, 5, 0), _observed_us(date(year, 6, 19)),
        _observed_us(date(year, 7, 4)), _nth_weekday(year, 9, 0, 1), _nth_weekday(year, 11, 3, 4),
        _observed_us(date(year, 12, 25)),
    }


def uk_holidays(year: int) -> set[date]:
    """İngiltere banka tatilleri (tek seferlik özel günler hariç)."""
    new_year = date(year, 1, 1)
    if new_year.weekday() >= 5:
        new_year += timedelta(days=7 - new_year.weekday())
    xmas_wd = date(year, 12, 25).weekday()
    if xmas_wd == 4:      # Cuma: Boxing Day pazartesiye
        xmas, boxing = date(year, 12, 25), date(year, 12, 28)
    elif xmas_wd == 5:    # Cumartesi: ikisi pazartesi-salıya
        xmas, boxing = date(year, 12, 27), date(year, 12, 28)
    elif xmas_wd == 6:    # Pazar: Boxing pazartesi, Noel salı
        xmas, boxing = date(year, 12, 27), date(year, 12, 26)
    else:
        xmas, boxing = date(year, 12, 25), date(year, 12, 26)
    easter = _easter(year)
    return {new_year, easter - timedelta(days=2), easter + timedelta(days=1), _nth_weekday(year, 5, 0, 1),
            _last_weekday(year, 5, 0), _last_weekday(year, 8, 0), xmas, boxing}


def _business(d: date, cal: str) -> bool:
    hols = us_holidays(d.year) if cal == "us" else uk_holidays(d.year)
    return d.weekday() < 5 and d not in hols


def _prev_business(d: date, cal: str) -> date:
    d -= timedelta(days=1)
    while not _business(d, cal):
        d -= timedelta(days=1)
    return d


def _month_shift(year: int, month: int, delta: int) -> tuple[int, int]:
    idx = year * 12 + (month - 1) + delta
    return idx // 12, idx % 12 + 1


# ── vadeli son işlem günleri ─────────────────────────────────────────────────
def wti_last_trade(year: int, month: int) -> date:
    y, m = _month_shift(year, month, -1)
    d = date(y, m, 25)
    if not _business(d, "us"):
        d = _prev_business(d, "us")
    for _ in range(3):
        d = _prev_business(d, "us")
    return d


def brent_last_trade(year: int, month: int) -> date:
    y, m = _month_shift(year, month, -2)
    d = date(y + (m == 12), m % 12 + 1, 1)
    return _prev_business(d, "uk")


def copper_last_trade(year: int, month: int) -> date:
    d = date(year + (month == 12), month % 12 + 1, 1)
    for _ in range(3):
        d = _prev_business(d, "us")
    return d


# sembol → (Yahoo sürekli seri, borsa, son işlem kuralı, takvim, aktif aylar; None = her ay)
CONTRACTS = {
    "WTI": ("CL=F", "NYMEX CL", wti_last_trade, "us", None),
    "BRENT": ("BZ=F", "ICE BZ", brent_last_trade, "uk", None),
    "COPPER": ("HG=F", "COMEX HG", copper_last_trade, "us", None),
    "XAUUSD": ("GC=F", "COMEX GC", copper_last_trade, "us", {2, 4, 6, 8, 10, 12}),  # sondan 3. iş günü
    "XAGUSD": ("SI=F", "COMEX SI", copper_last_trade, "us", {3, 5, 7, 9, 12}),
}


def _business_days_between(a: date, b: date, cal: str) -> int:
    n, d = 0, a
    while d < b:
        d += timedelta(days=1)
        if _business(d, cal):
            n += 1
    return n


def futures_calendar(today: date | None = None, count: int = 3) -> dict[str, Any]:
    today = today or datetime.now(UTC).date()
    out = {}
    for symbol, (ticker, venue, rule, cal, months) in CONTRACTS.items():
        rows, y, m = [], today.year, today.month
        while len(rows) < count:
            last = rule(y, m)
            if last >= today and (months is None or m in months):
                rows.append({"contract_month": f"{y}-{m:02d}", "last_trade": last.isoformat(),
                             "days": (last - today).days,
                             "business_days": _business_days_between(today, last, cal)})
            y, m = _month_shift(y, m, 1)
        front = rows[0]
        out[symbol] = {"ticker": ticker, "venue": venue, "front": front, "next": rows[1:],
                       "roll_window": front["business_days"] <= 5}
    return out


def upcoming_holidays(today: date | None = None, days: int = 60) -> dict[str, list[str]]:
    today = today or datetime.now(UTC).date()
    end = today + timedelta(days=days)
    out = {}
    for cal, fn in (("us", us_holidays), ("uk", uk_holidays)):
        hols = sorted(h for y in {today.year, end.year} for h in fn(y) if today <= h <= end)
        out[cal] = [h.isoformat() for h in hols]
    return out


# ── kurumsal işlemler ────────────────────────────────────────────────────────
def equity_tickers() -> dict[str, str]:
    """Sembol → Yahoo ticker: işlem evrenindeki ETF/hisse ve özel eklenen hisseler."""
    from packages.data.providers.ohlcv import yfinance
    from packages.data.registry import assets, custom_assets

    out = {}
    for sym in assets.trade_symbols():
        a = assets.get(sym)
        ticker = yfinance._SYMBOL_MAP.get(sym)
        if ticker and "=" not in ticker and not ticker.startswith("^") and                 getattr(a, "asset_class", None) in {"equity", "credit", "rates"}:
            out[sym] = ticker.upper()
    for c in custom_assets.all_custom():  # özel eklenen Yahoo hisseleri (ör. NVDA)
        if c.provider == "yfinance" and "trade" in (c.roles or ()):
            out[c.symbol] = str(c.ticker).upper()
    return out


def corporate_actions(ticker: str, since: date | None = None) -> dict[str, Any] | None:
    data = get_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range=5y&interval=1d&events=div,split",
                    headers={"User-Agent": "Mozilla/5.0"})
    try:
        events = (data["chart"]["result"][0] or {}).get("events") or {}
    except (KeyError, IndexError, TypeError):
        return None
    since = since or (datetime.now(UTC).date() - timedelta(days=730))

    def day(ts: Any) -> str:
        return datetime.fromtimestamp(int(ts), UTC).date().isoformat()

    divs = sorted(({"date": day(v["date"]), "amount": v.get("amount")} for v in (events.get("dividends") or {}).values()
                   if day(v["date"]) >= since.isoformat()), key=lambda r: r["date"])
    splits = sorted(({"date": day(v["date"]), "ratio": v.get("splitRatio")} for v in (events.get("splits") or {}).values()),
                    key=lambda r: r["date"])
    return {"dividends": divs[-12:], "splits": splits[-5:]}


def collect(force: bool = False) -> dict:
    if not network_allowed():
        return load(path())
    r = Refresher(path())
    tickers = equity_tickers()

    def actions() -> dict | None:
        out = {sym: corporate_actions(t) for sym, t in tickers.items()}
        return {k: v for k, v in out.items() if v is not None} or None

    r.run("corporate_actions", EVERY_ACTIONS, actions, force=force)
    r.state["futures"] = futures_calendar()
    r.state["holidays"] = upcoming_holidays()
    return r.save()


def report() -> dict:
    return load(path())


__all__ = ["CONTRACTS", "brent_last_trade", "collect", "copper_last_trade", "corporate_actions",
           "futures_calendar", "report", "uk_holidays", "upcoming_holidays", "us_holidays", "wti_last_trade"]

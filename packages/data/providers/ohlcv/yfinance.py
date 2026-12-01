"""Yahoo Finance chart OHLCV adapter — emtia/endeks/volatilite.

Doğrudan Yahoo chart endpoint'i (stdlib HTTP), yfinance paketi gerekmez.
Hata durumunda None döner; orchestrator cache'e döner, mock üretmez.

Native TF'ler: 15m / 1h / 1d / 1wk. 4h, orchestrator'da 1h'ten resample
edilir. Range'ler EMA(200) için yeterli bar verecek şekilde seçildi.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime

from packages.data.providers import connector
from packages.data.registry import custom_assets
from packages.data.types import OHLCVBar, Timeframe

API = "https://query1.finance.yahoo.com/v8/finance/chart"
SEARCH_API = "https://query2.finance.yahoo.com/v1/finance/search"
TIMEOUT_SEC = 6.0

_SYMBOL_MAP = {
    "XAUUSD": "GC=F",       # Gold futures
    "XAGUSD": "SI=F",       # Silver futures
    "BRENT":  "BZ=F",       # Brent crude
    "WTI":    "CL=F",        # West Texas Intermediate crude
    "COPPER": "HG=F",        # COMEX copper futures
    "NATGAS": "NG=F",       # Henry Hub natural-gas futures
    "SUGAR":  "SB=F",       # Sugar No. 11 futures
    "CVX":    "CVX",        # Chevron
    "DXY":    "DX-Y.NYB",   # Dollar index
    "VIX":    "^VIX",
    "SP500":  "^GSPC",
    "QQQ":    "QQQ",
    # P0 — rotasyon motorunun beklediği ETF bacakları (Yahoo ticker = sembol).
    # Eklenince rotation 9/9 seriyle çalışır: HYG/LQD kredi spread'i ve
    # TLT/SPY savunma rotasyonu canlıda aktif olur.
    "TLT":    "TLT",        # 20+ yıl ABD Hazine (savunma/faiz)
    "HYG":    "HYG",        # Yüksek getirili (HY) kredi
    "LQD":    "LQD",        # Yatırım yapılabilir (IG) kredi
    # K-0b (2026-07-04) — sektör rotasyon motorunun ETF bacakları (Yahoo
    # ticker = sembol). Yalnız OHLCV yönlendirmesi: snapshot/işlem evrenine
    # GİRMEZLER (assets.yaml değişmedi), likidite rotasyonuna EKLENMEZLER.
    "XLK":  "XLK",   # Teknoloji
    "XLE":  "XLE",   # Enerji
    "XLF":  "XLF",   # Finans
    "XLV":  "XLV",   # Sağlık
    "XLI":  "XLI",   # Sanayi
    "XLY":  "XLY",   # Tüketim (seçmeli)
    "XLP":  "XLP",   # Tüketim (temel)
    "XLU":  "XLU",   # Altyapı
    "XLB":  "XLB",   # Hammadde
    "XLRE": "XLRE",  # Emlak
    "XLC":  "XLC",   # İletişim
    "IYT":  "IYT",   # Ulaşım
}

SUPPORTED = custom_assets.DynamicSymbolSet(frozenset(_SYMBOL_MAP.keys()), "yfinance")

# TF → (yahoo interval, range)
_TF_PLAN: dict[str, tuple[str, str]] = {
    "15m": ("15m", "1mo"),
    "1h": ("1h", "1y"),
    "1d": ("1d", "2y"),
    "1w": ("1wk", "5y"),
}

NATIVE_TFS = frozenset(_TF_PLAN.keys())


def get_bars(symbol: str, timeframe: Timeframe) -> list[OHLCVBar] | None:
    ticker = _SYMBOL_MAP.get(symbol) or custom_assets.ticker_for(symbol, "yfinance")
    if ticker is None:
        return None
    return fetch_by_ticker(ticker, symbol, timeframe)


def _get_json(url: str) -> dict | None:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 clean-e-yay/0.1"})
    try:
        with connector.urlopen(req, timeout=TIMEOUT_SEC) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        return None


def _parse_bars(result: dict, symbol: str, timeframe: Timeframe) -> list[OHLCVBar]:
    try:
        timestamps = result["timestamp"]
        quote = result["indicators"]["quote"][0]
    except (KeyError, IndexError, TypeError):
        return []
    bars: list[OHLCVBar] = []
    for i, ts in enumerate(timestamps):
        try:
            o, h, lo, c = (
                quote["open"][i],
                quote["high"][i],
                quote["low"][i],
                quote["close"][i],
            )
        except (KeyError, IndexError, TypeError):
            continue
        if None in (o, h, lo, c):
            continue
        # Yahoo bazen dip > açılış/kapanış ya da tepe < açılış/kapanış olan mum verir;
        # düzeltilmez (uydurma yok), atılır.
        if not (lo <= min(o, c) and max(o, c) <= h):
            continue
        vol = None
        try:
            v = quote["volume"][i]
            vol = float(v) if v is not None else None
        except (KeyError, IndexError, TypeError):
            vol = None
        bars.append(
            OHLCVBar(
                symbol=symbol,
                timeframe=timeframe,
                ts=datetime.fromtimestamp(int(ts), tz=UTC),
                open=float(o),
                high=float(h),
                low=float(lo),
                close=float(c),
                volume=vol,
                source="yfinance",
                verified=True,
            )
        )
    return bars


def fetch_by_ticker(ticker: str, symbol: str, timeframe: Timeframe) -> list[OHLCVBar] | None:
    """`_SYMBOL_MAP`'i atlayıp doğrudan Yahoo ticker'ı ile çeker — yeni asset
    eklenmeden önce ticker'ı doğrulamak (probe) için kullanılır."""
    plan = _TF_PLAN.get(timeframe)
    if plan is None:
        return None
    interval, rng = plan
    data = _get_json(f"{API}/{ticker}?interval={interval}&range={rng}")
    try:
        result = data["chart"]["result"][0]
    except (KeyError, IndexError, TypeError):
        return None
    return _parse_bars(result, symbol, timeframe) or None


def fetch_chart(ticker: str, rng: str = "3mo") -> tuple[dict, list[OHLCVBar]] | None:
    """Ticker'ın kimliği (meta: instrumentType, longName/shortName, borsa) + günlük
    barları. Haber güdümlü keşifte sembol doğrulaması için; yoksa/hatalıysa None."""
    data = _get_json(f"{API}/{ticker}?interval=1d&range={rng}")
    try:
        result = data["chart"]["result"][0]
        meta = dict(result.get("meta") or {})
    except (KeyError, IndexError, TypeError, AttributeError):
        return None
    return meta, _parse_bars(result, ticker, "1d")


def search(query: str, count: int = 6) -> list[dict] | None:
    """Yahoo sembol araması (ad → ticker adayları). Hata → None."""
    q = urllib.parse.quote(query.strip()[:80])
    data = _get_json(f"{SEARCH_API}?q={q}&quotesCount={int(count)}&newsCount=0")
    if not isinstance(data, dict):
        return None
    out = []
    for item in data.get("quotes") or []:
        if not isinstance(item, dict) or not item.get("symbol"):
            continue
        out.append({
            "symbol": str(item["symbol"]),
            "type": str(item.get("quoteType") or ""),
            "exchange": str(item.get("exchange") or ""),
            "name": str(item.get("longname") or item.get("shortname") or ""),
        })
    return out

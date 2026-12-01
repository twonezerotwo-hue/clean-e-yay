"""Kraken WebSocket mum akışı (hedef mimari src_crypto).

Kraken REST'in verdiği gerçek mumların aynısı WebSocket v2 ``ohlc`` kanalından akar
(BTC, ETH; 15m/1h/1d/1w — 4h, 1h'den türetilir). Kapanan mum OHLCV önbelleğine REST
ile aynı biçimde (kaynak ``kraken_spot``, doğrulanmış) eklenir; Kraken bir bağlantıda
sembol başına tek aralığa izin verdiği için her aralık ayrı bağlantıdır; bağlantı sağlıklıyken ve
önbellek son kapanmış muma kadar eksiksizken önbellek dakikada bir taze sayılır. Böylece
tick REST'i yalnız boşluk olduğunda çağırır; bağlantı koparsa önbellek eskir ve eski REST
yolu kendiliğinden devreye girer.

Anahtar gerekmez, emir vermez, yalnız piyasa verisi. Açılması REST sağlayıcısıyla aynı
ayara bağlıdır (``EYAY_KRAKEN_OHLCV_ENABLED``); ayrı bir anahtarı yoktur.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from packages.data.providers.ohlcv import cache, kraken
from packages.data.types import OHLCVBar

URL = "wss://ws.kraken.com/v2"
WS_SYMBOLS = {"BTCUSD": "BTC/USD", "ETHUSD": "ETH/USD"}
TF_BY_INTERVAL = {15: "15m", 60: "1h", 1440: "1d", 10080: "1w"}
MAX_BARS = {"15m": 400, "1h": 1600, "1d": 600, "1w": 400}
TOUCH_EVERY_SEC = 60.0
IDLE_TIMEOUT_SEC = 60.0

_log = logging.getLogger("packages.data.kraken_ws")
_BY_PAIR = {v: k for k, v in WS_SYMBOLS.items()}
_CURRENT: dict[tuple[str, str], dict[str, Any]] = {}
_LAST_TOUCH: dict[tuple[str, str], float] = {}
_STATUS: dict[str, Any] = {"connections": {}, "messages": 0, "closed_candles": 0, "merged": 0,
                           "touched": 0, "gaps": 0, "last_message_at": None, "last_error": None,
                           "reconnects": 0}


def status() -> dict[str, Any]:
    out = dict(_STATUS)
    out["connections"] = dict(_STATUS["connections"])
    out["connected"] = bool(out["connections"]) and all(out["connections"].values())
    return out


def _parse_ts(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def to_bar(symbol: str, timeframe: str, candle: dict[str, Any]) -> OHLCVBar | None:
    """WS mumunu REST ile aynı kurallarla OHLCVBar'a çevir; geçersizse None."""
    try:
        o, h, low, c = (float(candle[k]) for k in ("open", "high", "low", "close"))
        volume = float(candle["volume"])
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(x) for x in (o, h, low, c, volume)):
        return None
    if min(o, h, low, c) <= 0 or volume < 0 or not (low <= min(o, c) and h >= max(o, c)):
        return None
    begin = candle.get("begin") or _parse_ts(candle.get("interval_begin"))
    if begin is None:
        return None
    return OHLCVBar(symbol=symbol, timeframe=timeframe, ts=begin, open=o, high=h, low=low, close=c,
                    volume=volume, source="kraken_spot", verified=True)


def _trusted(cached: cache.CachedBars | None) -> bool:
    return bool(cached and cached.bars and all(b.source == "kraken_spot" and b.verified for b in cached.bars))


def apply_closed(symbol: str, timeframe: str, bar: OHLCVBar) -> str:
    """Kapanan mumu önbelleğe ekle. Önbellek yoksa/başka kaynaktansa ya da arada eksik
    mum varsa dokunmaz (boşluğu REST doldurur)."""
    cached = cache.load(symbol, timeframe)
    if not _trusted(cached):
        return "no_cache"
    step = timedelta(minutes=kraken.INTERVALS[timeframe])
    last = cached.bars[-1].ts
    if bar.ts == last:
        bars = [*cached.bars[:-1], bar]
    elif bar.ts == last + step:
        bars = [*cached.bars, bar]
    elif bar.ts < last:
        return "old"
    else:
        return "gap"
    cache.save(symbol, timeframe, bars[-MAX_BARS[timeframe]:])
    return "merged"


def touch(symbol: str, timeframe: str, current_begin: datetime) -> str:
    """Bağlantı canlı ve önbellek son kapanmış muma (şu anki mumdan bir önceki) kadar
    eksiksizse önbelleği taze işaretle (yeniden yaz)."""
    cached = cache.load(symbol, timeframe)
    if not _trusted(cached):
        return "no_cache"
    step = timedelta(minutes=kraken.INTERVALS[timeframe])
    if cached.bars[-1].ts != current_begin - step:
        return "incomplete"
    cache.save(symbol, timeframe, cached.bars)
    return "touched"


def handle(msg: dict[str, Any], now: float) -> list[tuple]:
    """Bir WS mesajından yapılacak işler: ("close", sembol, tf, bar) ve ("touch", sembol, tf, başlangıç)."""
    if msg.get("channel") != "ohlc" or msg.get("type") not in {"snapshot", "update"}:
        return []
    actions: list[tuple] = []
    touches: dict[tuple[str, str], datetime] = {}
    rows = sorted((r for r in msg.get("data") or [] if isinstance(r, dict)),
                  key=lambda r: str(r.get("interval_begin")))
    for row in rows:
        symbol = _BY_PAIR.get(str(row.get("symbol")))
        tf = TF_BY_INTERVAL.get(int(row.get("interval") or 0))
        begin = _parse_ts(row.get("interval_begin"))
        if symbol is None or tf is None or begin is None:
            continue
        key = (symbol, tf)
        cur = _CURRENT.get(key)
        if cur is not None and begin < cur["begin"]:
            continue  # eski mum (sıra dışı)
        if cur is not None and begin > cur["begin"]:
            bar = to_bar(symbol, tf, cur)
            if bar is not None:
                actions.append(("close", symbol, tf, bar))
        _CURRENT[key] = {**row, "begin": begin}
        touches[key] = begin
    # Taze tutma, kapanışlar işlendikten sonra ve mesajdaki en yeni mumla yapılır.
    for key, begin in touches.items():
        if now - _LAST_TOUCH.get(key, 0.0) >= TOUCH_EVERY_SEC:
            _LAST_TOUCH[key] = now
            actions.append(("touch", key[0], key[1], begin))
    return actions


def apply(actions: list[tuple]) -> None:
    for action in actions:
        try:
            if action[0] == "close":
                _STATUS["closed_candles"] += 1
                result = apply_closed(action[1], action[2], action[3])
                if result == "merged":
                    _STATUS["merged"] += 1
                elif result == "gap":
                    _STATUS["gaps"] += 1
            elif action[0] == "touch" and touch(action[1], action[2], action[3]) == "touched":
                _STATUS["touched"] += 1
        except Exception:  # önbellek hatası akışı durdurmaz
            _log.debug("kraken ws apply failed", exc_info=True)


def _subscription(interval: int) -> str | None:
    pairs = [WS_SYMBOLS[s] for s in WS_SYMBOLS if kraken.enabled_for(s)]
    if not pairs:
        return None
    return json.dumps({"method": "subscribe", "params": {"channel": "ohlc", "symbol": pairs, "interval": interval}})


async def _rest(stop: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop.wait(), timeout=seconds)
    except TimeoutError:
        pass


async def run(stop: asyncio.Event) -> None:
    """Supervisor görevi: her aralık için bir bağlantı."""
    await asyncio.gather(*(_run_interval(stop, i) for i in TF_BY_INTERVAL))


async def _run_interval(stop: asyncio.Event, interval: int) -> None:
    """Bağlan, abone ol, mesajları işle; koparsa artan beklemeyle yeniden."""
    from websockets.asyncio.client import connect

    tf = TF_BY_INTERVAL[interval]
    backoff = 1.0
    while not stop.is_set():
        sub = _subscription(interval)
        if sub is None:
            await _rest(stop, 300.0)
            continue
        try:
            async with connect(URL, open_timeout=15, ping_interval=20, ping_timeout=20) as ws:
                await ws.send(sub)
                _STATUS["connections"][tf] = True
                backoff = 1.0
                while not stop.is_set():
                    raw = await asyncio.wait_for(ws.recv(), timeout=IDLE_TIMEOUT_SEC)
                    _STATUS["messages"] += 1
                    _STATUS["last_message_at"] = datetime.now(UTC).isoformat()
                    try:
                        msg = json.loads(raw)
                    except ValueError:
                        continue
                    actions = handle(msg, time.time()) if isinstance(msg, dict) else []
                    if actions:
                        await asyncio.to_thread(apply, actions)
        except Exception as exc:
            _STATUS["last_error"] = f"{tf} {type(exc).__name__}: {exc}"[:200]
            _STATUS["reconnects"] += 1
        _STATUS["connections"][tf] = False
        await _rest(stop, backoff)
        backoff = min(backoff * 2, 120.0)


__all__ = ["apply", "apply_closed", "handle", "run", "status", "to_bar", "touch"]

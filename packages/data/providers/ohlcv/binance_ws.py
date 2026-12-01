"""Binance WebSocket mum akışı (hedef mimari src_crypto) — Binance'in birincil olduğu kriptolar.

Kraken'in kapsamadığı ve Binance spot'un birincil gerçek mum kaynağı olduğu kriptolar (ör.
DODO) için mumlar ``data-stream.binance.vision`` (yalnız piyasa verisi) üzerinden akar.
Binance bir bağlantıda birden çok aralık verir; 15m/1h/1d/1w tek bağlantıdadır (4h, 1h'den
türetilir). Kapanan mum (``k.x``) önbelleğe REST ile aynı biçimde (``binance_spot``,
doğrulanmış) eklenir; akış sağlıklı ve önbellek eksiksizken önbellek taze sayılır, REST
yalnız boşluk doldurur. Bağlantı koparsa önbellek eskir ve REST devralır.

Anahtar gerekmez, emir vermez; açılması REST sağlayıcısıyla aynı ayara bağlıdır
(``EYAY_BINANCE_OHLCV_ENABLED``). AWS bölgesinden Binance erişilemezse akış bağlanamaz ve
yalnız durumu raporlar.
"""
from __future__ import annotations

import asyncio
import json
import math
import time
from datetime import UTC, datetime
from typing import Any

from packages.data.providers.ohlcv import binance, kraken, kraken_ws
from packages.data.types import OHLCVBar

BASE = "wss://data-stream.binance.vision/stream?streams="
TFS = ("15m", "1h", "1d", "1w")
IDLE_TIMEOUT_SEC = 300.0  # az işlem gören çiftlerde dakikalarca mesaj gelmeyebilir
TOUCH_EVERY_SEC = 60.0
_LAST_TOUCH: dict[tuple[str, str], float] = {}
_STATUS: dict[str, Any] = {"connected": False, "symbols": [], "messages": 0, "closed_candles": 0, "merged": 0,
                           "touched": 0, "gaps": 0, "last_error": None, "reconnects": 0}


def status() -> dict[str, Any]:
    return dict(_STATUS)


def symbols() -> dict[str, str]:
    """Binance'in birincil olduğu kriptolar: sembol → çift (Kraken kapsamadıkları)."""
    from packages.data.registry import custom_assets

    out = {}
    for c in custom_assets.all_custom():
        if c.symbol in kraken.PAIRS or not binance.enabled_for(c.symbol):
            continue
        pair = binance.pair_for(c.symbol)
        if pair:
            out[c.symbol] = pair
    return out


def stream_url(pairs: dict[str, str]) -> str | None:
    if not pairs:
        return None
    return BASE + "/".join(f"{p.lower()}@kline_{tf}" for p in pairs.values() for tf in TFS)


def to_bar(symbol: str, k: dict[str, Any]) -> OHLCVBar | None:
    try:
        o, h, low, c, v = (float(k[x]) for x in ("o", "h", "l", "c", "v"))
        ts = datetime.fromtimestamp(int(k["t"]) / 1000, tz=UTC)
        tf = str(k["i"])
    except (KeyError, TypeError, ValueError):
        return None
    if tf not in TFS or not all(math.isfinite(x) for x in (o, h, low, c, v)):
        return None
    if min(o, h, low, c) <= 0 or v < 0 or not (low <= min(o, c) and h >= max(o, c)):
        return None
    return OHLCVBar(symbol=symbol, timeframe=tf, ts=ts, open=o, high=h, low=low, close=c, volume=v,
                    source="binance_spot", verified=True)


def handle(msg: dict[str, Any], by_pair: dict[str, str], now: float) -> list[tuple]:
    data = msg.get("data") if isinstance(msg.get("data"), dict) else msg
    k = (data or {}).get("k") or {}
    symbol = by_pair.get(str(k.get("s", "")).upper())
    tf = str(k.get("i", ""))
    if not symbol or tf not in TFS:
        return []
    actions: list[tuple] = []
    if k.get("x"):
        bar = to_bar(symbol, k)
        if bar is not None:
            actions.append(("close", symbol, tf, bar))
    else:
        key = (symbol, tf)
        if now - _LAST_TOUCH.get(key, 0.0) >= TOUCH_EVERY_SEC:
            _LAST_TOUCH[key] = now
            begin = datetime.fromtimestamp(int(k.get("t", 0)) / 1000, tz=UTC)
            actions.append(("touch", symbol, tf, begin))
    return actions


def apply(actions: list[tuple]) -> None:
    for action in actions:
        try:
            if action[0] == "close":
                _STATUS["closed_candles"] += 1
                res = kraken_ws.apply_closed(action[1], action[2], action[3], source="binance_spot")
                if res == "merged":
                    _STATUS["merged"] += 1
                elif res == "gap":
                    _STATUS["gaps"] += 1
            elif kraken_ws.touch(action[1], action[2], action[3], source="binance_spot") == "touched":
                _STATUS["touched"] += 1
        except Exception:
            continue


async def run(stop: asyncio.Event) -> None:
    from websockets.asyncio.client import connect

    backoff = 1.0
    while not stop.is_set():
        pairs = symbols()
        url = stream_url(pairs)
        _STATUS["symbols"] = sorted(pairs)
        if url is None:
            await kraken_ws._rest(stop, 300.0)
            continue
        by_pair = {p.upper(): s for s, p in pairs.items()}
        try:
            async with connect(url, open_timeout=15, ping_interval=20, ping_timeout=20) as ws:
                _STATUS["connected"] = True
                backoff = 1.0
                while not stop.is_set():
                    raw = await kraken_ws.recv_or_stop(ws, stop, IDLE_TIMEOUT_SEC)
                    if raw is None:
                        break
                    _STATUS["messages"] += 1
                    try:
                        msg = json.loads(raw)
                    except ValueError:
                        continue
                    actions = handle(msg, by_pair, time.time()) if isinstance(msg, dict) else []
                    if actions:
                        await asyncio.to_thread(apply, actions)
        except Exception as exc:
            _STATUS["last_error"] = f"{type(exc).__name__}: {exc}"[:200]
            _STATUS["reconnects"] += 1
        _STATUS["connected"] = False
        await kraken_ws._rest(stop, backoff)
        backoff = min(backoff * 2, 120.0)


__all__ = ["apply", "handle", "run", "status", "stream_url", "symbols", "to_bar"]

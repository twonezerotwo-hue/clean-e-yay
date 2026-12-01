"""Mum grafiği → PNG (yalnız standart kütüphane; grafik ajanının görüntü girdisi).

Görsel model için sade bir çizim: koyu zemin, yeşil/kırmızı mumlar, isteğe bağlı
yatay seviye çizgileri ve hafif ızgara. Yazı yok (model fiyatı ayrıca metinle alır);
fiyat ölçeği sağ kenardaki ızgara çizgilerinin metinle verilen değerleridir.
Bağımlılık yok: piksel tamponu + zlib ile PNG.
"""
from __future__ import annotations

import struct
import zlib
from collections.abc import Sequence
from typing import Any

BG = (18, 20, 26)
GRID = (44, 48, 58)
UP = (38, 166, 91)
DOWN = (220, 68, 68)
LEVEL = (230, 190, 60)


class _Canvas:
    def __init__(self, w: int, h: int) -> None:
        self.w, self.h = w, h
        self.px = bytearray(bytes(BG) * (w * h))

    def rect(self, x0: int, y0: int, x1: int, y1: int, color: tuple[int, int, int]) -> None:
        x0, x1 = max(0, min(x0, x1)), min(self.w - 1, max(x0, x1))
        y0, y1 = max(0, min(y0, y1)), min(self.h - 1, max(y0, y1))
        c = bytes(color)
        for y in range(y0, y1 + 1):
            row = (y * self.w + x0) * 3
            self.px[row:row + (x1 - x0 + 1) * 3] = c * (x1 - x0 + 1)

    def png(self) -> bytes:
        raw = b"".join(b"\x00" + bytes(self.px[y * self.w * 3:(y + 1) * self.w * 3]) for y in range(self.h))

        def chunk(tag: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", self.w, self.h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def _get(bar: Any, k: str) -> float:
    return float(bar[k] if isinstance(bar, dict) else getattr(bar, k))


def render(bars: Sequence[Any], *, levels: Sequence[float] = (), width: int = 768, height: int = 432,
           grid_lines: int = 6) -> tuple[bytes, dict[str, Any]]:
    """Mumları çiz; (PNG baytları, ölçek bilgisi: en düşük/en yüksek fiyat ve ızgara değerleri)."""
    if not bars:
        raise ValueError("bar yok")
    lows = [_get(b, "low") for b in bars]
    highs = [_get(b, "high") for b in bars]
    lo, hi = min(lows), max(highs)
    if hi <= lo:
        hi = lo * 1.001 + 1e-9
    pad = (hi - lo) * 0.04
    lo, hi = lo - pad, hi + pad
    top, bottom, left, right = 10, height - 10, 8, width - 8

    def y(price: float) -> int:
        return round(bottom - (price - lo) / (hi - lo) * (bottom - top))

    c = _Canvas(width, height)
    grid = [lo + (hi - lo) * i / grid_lines for i in range(1, grid_lines)]
    for g in grid:
        c.rect(left, y(g), right, y(g), GRID)
    for lv in levels:
        if lo <= lv <= hi:
            c.rect(left, y(lv), right, y(lv) + 1, LEVEL)
    n = len(bars)
    step = (right - left) / n
    body = max(1, int(step * 0.6))
    for i, b in enumerate(bars):
        o, h, low, cl = _get(b, "open"), _get(b, "high"), _get(b, "low"), _get(b, "close")
        color = UP if cl >= o else DOWN
        cx = int(left + step * i + step / 2)
        c.rect(cx, y(h), cx, y(low), color)
        c.rect(cx - body // 2, y(max(o, cl)), cx - body // 2 + body - 1, y(min(o, cl)), color)
    scale = {"low": round(lo, 6), "high": round(hi, 6), "grid": [round(g, 6) for g in grid], "bars": n}
    return c.png(), scale


__all__ = ["render"]

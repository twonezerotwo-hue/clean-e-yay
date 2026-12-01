"""Olay güdümlü canlı replay (rs_backtest; owner kararı 1 Aralık 2026: yap).

Kayıtlı her anlık görüntünün ham girdileri (``causal_reconstruction``: fiyat, teknik,
haber, katalizör, türev, oynaklık, opsiyon, giriş bağlamı) o anın saatiyle canlı karar
koduna (``decide_matrix``) aynen verilir; çıkan aday yön ve skor kayıtlı kararla
karşılaştırılır. Ayrı backtest kodu yok: canlı hattın kendisi koşar. Uyumsuzluk,
kayıtlı girdilerin eksik kaldığı yeri gösterir (o anki öğrenilmiş ağırlık, kalibrasyon,
açık pozisyonlar ya da son kapı katmanı kayıtta yok). Salt ölçüm: emir, paper durumu
ve rejim hafızası yazılmaz (``persist_regime=False``).
"""
from __future__ import annotations

import json
import os
import statistics
import sys
import time as _time_mod
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

INTERVAL_SEC = 6 * 3600
LIMIT = 30


@contextmanager
def frozen_clock(at: datetime) -> Iterator[None]:
    """Paket modüllerindeki ``datetime``/``time`` adlarını ``at`` anına sabitle (geri alınır)."""
    real = datetime
    epoch = at.timestamp()

    class _Frozen(real):  # type: ignore[misc, valid-type]
        @classmethod
        def now(cls, tz=None):
            return real.fromtimestamp(epoch, tz or UTC) if tz else real.fromtimestamp(epoch, UTC).replace(tzinfo=None)

        @classmethod
        def utcnow(cls):
            return real.fromtimestamp(epoch, UTC).replace(tzinfo=None)

    class _Time:
        def __getattr__(self, name: str) -> Any:
            return getattr(_time_mod, name)

        @staticmethod
        def time() -> float:
            return epoch

    patched = []
    for name, mod in list(sys.modules.items()):
        if mod is None or not (name.startswith("packages.") or name.startswith("apps.")):
            continue
        if name == __name__:
            continue
        if getattr(mod, "datetime", None) is real:
            patched.append((mod, "datetime", real))
            mod.datetime = _Frozen  # type: ignore[attr-defined]
        if getattr(mod, "time", None) is _time_mod:
            patched.append((mod, "time", _time_mod))
            mod.time = _Time()  # type: ignore[attr-defined]
    try:
        yield
    finally:
        for mod, attr, orig in patched:
            setattr(mod, attr, orig)


def _as_of(raw: object) -> datetime | None:
    try:
        ts = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def _f(value: object) -> float | None:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def replay_doc(doc: dict) -> list[dict] | None:
    """Tek kayıtlı anlık görüntüyü canlı karar koduyla yeniden koş; hücre karşılaştırmaları."""
    from packages.data.types import TechnicalSnapshot
    from packages.decision.engine import decide_matrix
    from packages.learning.news_event_study import _snapshot_from_reconstruction
    from packages.risk.engine import risk_input_from_state

    rec = doc.get("causal_reconstruction") or {}
    cells = (doc.get("decision_matrix") or {}).get("cells") or []
    as_of = _as_of(rec.get("generated_at"))
    if not rec or not cells or as_of is None:
        return None
    ps = doc.get("paper_state_summary") or {}
    # Tek kurulum yeri (risk_input_from_state); kayıttaki defter özeti aynı alanları taşır.
    risk_in = risk_input_from_state(SimpleNamespace(  # type: ignore[arg-type]
        equity_usd=float(ps.get("equity_usd") or 0.0),
        peak_equity_usd=float(ps.get("peak_equity_usd") or ps.get("equity_usd") or 0.0),
        daily_pnl_usd=float(ps.get("daily_pnl_usd") or 0.0),
        open_positions=[None] * int(ps.get("open_position_count") or 0),
        daily_anchor_date=None, mtm_equity_usd=_f(ps.get("mtm_equity_usd")),
    ), float((doc.get("dqs") or {}).get("score") or 0.0))
    recorded = {(c.get("symbol"), c.get("timeframe")): c for c in cells}
    symbols = sorted({str(s) for s, _ in recorded})
    timeframes = sorted({str(t) for _, t in recorded})
    with frozen_clock(as_of):
        snap = _snapshot_from_reconstruction(rec, rec, as_of)
        snap.technicals_by_tf = {  # karar kodu TF başına model bekler; kayıtta düz sözlük
            str(sym): {str(tf): TechnicalSnapshot(**v) for tf, v in per.items() if isinstance(v, dict)}
            for sym, per in (rec.get("technicals_by_tf") or {}).items() if isinstance(per, dict)
        } or None
        _, _, decisions = decide_matrix(symbols, snap, risk_in, open_positions=[], timeframes=timeframes)
    out = []
    for d in decisions:
        c = recorded.get((d.symbol, d.timeframe))
        if c is None:
            continue
        rs, ls = _f(d.consensus.score), _f(c.get("consensus_score"))
        out.append({"symbol": d.symbol, "timeframe": d.timeframe,
                    "recorded": c.get("candidate_action"), "replayed": d.candidate_action,
                    "score_diff": abs(rs - ls) if rs is not None and ls is not None else None})
    return out


def run(limit: int | None = None) -> dict[str, Any]:
    """Depodaki (son ``limit``) anlık görüntüleri sırayla yeniden koş; uyum özeti."""
    from packages.data import snapshot_store

    docs = snapshot_store.all_docs()
    if limit:
        docs = docs[-limit:]
    rows: list[dict] = []
    replayed = failed = 0
    for doc in docs:
        try:
            got = replay_doc(doc)
        except Exception:  # tek görüntünün hatası ölçümü durdurmaz
            failed += 1
            continue
        if got is not None:
            replayed += 1
            rows.extend(got)
    diffs = [r["score_diff"] for r in rows if r["score_diff"] is not None]
    by_tf: dict[str, list[bool]] = defaultdict(list)
    for r in rows:
        by_tf[r["timeframe"]].append(r["recorded"] == r["replayed"])
    mismatch = [r for r in rows if r["recorded"] != r["replayed"]]
    return {
        "snapshots": len(docs), "replayed": replayed, "failed": failed, "cells": len(rows),
        "candidate_parity": round(1 - len(mismatch) / len(rows), 4) if rows else None,
        "score_within_1pt": round(sum(1 for x in diffs if x <= 1.0) / len(diffs), 4) if diffs else None,
        "median_score_diff": round(statistics.median(diffs), 3) if diffs else None,
        "parity_by_tf": {tf: round(sum(v) / len(v), 4) for tf, v in sorted(by_tf.items())},
        "examples": mismatch[:8],
    }


def path() -> Path:
    return Path(os.environ.get("LIVE_REPLAY_PATH", "data/runtime/live_replay.json"))


def latest() -> dict[str, Any]:
    try:
        return json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"status": "NO_DATA"}


def run_if_due(now: float | None = None) -> dict[str, Any]:
    """Öğrenme işçisinden: 6 saatte bir son 30 anlık görüntü yeniden koşulur."""
    from packages.ops.store import write_text_atomic

    now = _time_mod.time() if now is None else now
    p = path()
    if p.exists() and now - p.stat().st_mtime < INTERVAL_SEC:
        return {"status": "SKIP_FRESH"}
    out = {"status": "OK", "generated_at": datetime.fromtimestamp(now, UTC).isoformat(), **run(LIMIT)}
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, json.dumps(out, ensure_ascii=False, default=str))
    return out


__all__ = ["frozen_clock", "latest", "replay_doc", "run", "run_if_due"]

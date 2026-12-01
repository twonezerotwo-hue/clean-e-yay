"""İnsan geri bildirimi (hedef mimari ln_feedback) — owner kararı karneye döner.

Onay kuyruğuna düşen her aday için owner'ın ne yaptığı (onay, ret, kenara koyma ya
da hiç bakılmadan sürenin dolması) ve gerekçesi kâğıt denetim kaydından okunur;
adayın gerçekte ne yaptığı iki ölçüyle gelir: kuyruğa düştüğü andan itibaren alt-sinyal
karnesi ufkundaki yön-işaretli getiri (bar arşivinden, her aday için) ve varsa kapı
karşı-olgu defterindeki net R (karar anındaki stop/hedef planıyla). Böylece "owner'ın onayladıkları reddettiklerinden iyi
mi, bakılmadan düşenler ne kaçırdı" sorusu tek tabloda cevaplanır. Salt ölçüm;
hiçbir kuralı değiştirmez.
"""
from __future__ import annotations

import bisect
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

_DECISIONS = {
    "MANUAL_READY_APPROVED": "approved",
    "MANUAL_READY_REJECTED": "rejected",
    "MANUAL_READY_DISMISSED": "dismissed",
    "MANUAL_READY_EXPIRED": "expired",
}


def _counterfactual(days: set[str]) -> dict[str, float]:
    from packages.learning import gate_counterfactual

    out: dict[str, float] = {}
    for day in sorted(days):
        for r in gate_counterfactual.load_day(day):
            if r.get("decision_id") and r.get("net_r") is not None:
                out.setdefault(str(r["decision_id"]), float(r["net_r"]))
    return out


def _fwd_ret(q: dict, bars_of) -> float | None:
    """Kuyruğa düştüğü bardan ufuk sonuna yön-işaretli kapanış getirisi (%)."""
    from packages.learning.champion_replay import HORIZON

    tf, sym = q.get("timeframe"), q.get("symbol")
    if tf not in HORIZON or not sym:
        return None
    try:
        t = datetime.fromisoformat(str(q.get("timestamp")))
    except ValueError:
        return None
    ts_list, closes = bars_of(sym, tf)
    k = bisect.bisect_right(ts_list, t) - 1
    if k < 0 or k + HORIZON[tf] >= len(closes) or not closes[k]:
        return None
    sign = -1.0 if q.get("side") == "short" else 1.0
    return round(sign * (closes[k + HORIZON[tf]] / closes[k] - 1.0) * 100.0, 4)


def summarize(events: list[dict], net_r: dict[str, float], bars_of=None) -> dict[str, Any]:
    queued: dict[str, dict] = {}
    rows: list[dict] = []
    for e in events:
        act = e.get("action")
        if act == "MANUAL_READY_QUEUED":
            queued[str(e.get("position_id"))] = e
        elif act in _DECISIONS:
            mid = str(e.get("manual_id") or e.get("position_id"))
            q = queued.get(mid, {})
            did = e.get("decision_id") or q.get("decision_id")
            rows.append({
                "decision": _DECISIONS[act], "ts": e.get("timestamp"), "symbol": e.get("symbol"),
                "timeframe": e.get("timeframe"), "side": e.get("side"), "note": e.get("note"),
                "queue_reason": q.get("reason"), "decision_id": did,
                "net_r": net_r.get(str(did)) if did else None,
                "fwd_ret_pct": _fwd_ret(q, bars_of) if (q and bars_of) else None,
            })
    by: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by[r["decision"]].append(r)
    table = {}
    for name in ("approved", "rejected", "dismissed", "expired"):
        rs = by.get(name, [])
        scored = [r["net_r"] for r in rs if r["net_r"] is not None]
        fwd = [r["fwd_ret_pct"] for r in rs if r["fwd_ret_pct"] is not None]
        # Piyasa yönü (işaretsiz): long'da getiri aynı, short'ta ters — plasebo kıyası için.
        raw = [r["fwd_ret_pct"] if r["side"] != "short" else -r["fwd_ret_pct"]
               for r in rs if r["fwd_ret_pct"] is not None]
        longs = sum(1 for r in rs if r["fwd_ret_pct"] is not None and r["side"] != "short")
        table[name] = {
            "n": len(rs), "scored": len(scored),
            "mean_net_r": round(sum(scored) / len(scored), 4) if scored else None,
            "win_share": round(sum(x > 0 for x in scored) / len(scored), 4) if scored else None,
            "fwd_scored": len(fwd),
            "mean_fwd_ret_pct": round(sum(fwd) / len(fwd), 4) if fwd else None,
            "fwd_hit_share": round(sum(x > 0 for x in fwd) / len(fwd), 4) if fwd else None,
            "fwd_up_share": round(sum(x > 0 for x in raw) / len(raw), 4) if raw else None,
            "fwd_long_share": round(longs / len(fwd), 4) if fwd else None,
        }
    notes = [r for r in rows if r["note"]][-20:]
    acted = table["approved"]["n"] + table["rejected"]["n"] + table["dismissed"]["n"]
    return {
        "decisions": table,
        "owner_acted_share": round(acted / len(rows), 4) if rows else None,
        "recent_notes": notes[::-1],
        "note": ("Owner kuyruktaki adayların hiçbirine dokunmadı; hepsi süresi dolarak düştü."
                 if rows and not acted else None),
    }


def report(limit: int = 50_000) -> dict[str, Any]:
    from packages.paper import audit

    events = [e for e in audit.read_recent(limit) if str(e.get("action", "")).startswith("MANUAL_READY")]
    days: set[str] = set()
    for e in events:
        try:
            t = datetime.fromisoformat(str(e.get("timestamp")))
        except ValueError:
            continue
        days.update({t.date().isoformat(), (t + timedelta(days=1)).date().isoformat()})
    from packages.learning.champion_replay import _bars_of

    out = summarize(events, _counterfactual(days), _bars_of())
    out["events"] = len(events)
    return out


__all__ = ["report", "summarize"]

"""Risk denetçisi ajanı (ag_risk; owner kararı 1 Aralık 2026: ücretsiz modelle başla).

Bulguları deterministik kod çıkarır, model yalnız açıklar:
- gizli yoğunlaşma: farklı sembollerde ama aynı yönde yüksek korelasyonlu pozisyon kümesi
  (kümede en az 2 pozisyon, sermayenin ≥ %15'i);
- çelişen pozisyon: aynı sembolde ters yönlü açık pozisyonlar (farklı zaman dilimi);
- veri anomalisi: son anlık görüntüde doğrulanmamış ya da veri yok fiyatı, veya bir önceki
  görüntüye göre %8'den büyük sıçrama.
Açıklama kişisel defter içerdiği için yalnız yerel modelle yazılır (src_llm local_private);
yerel model yoksa kurallı metin. Yeni bulgu bildirim olur. KARAR VERMEZ, kapıları değiştirmez.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

from packages.ops.store import write_text_atomic

CLUSTER_MIN_PCT = 0.15
JUMP_PCT = 0.08


def path() -> Path:
    return Path(os.environ.get("RISK_AUDIT_PATH", "data/runtime/risk_audit.json"))


def _fp(kind: str, key: str) -> str:
    return hashlib.sha1(f"{kind}|{key}".encode()).hexdigest()[:12]


def findings(positions: list, equity_usd: float, clusters: list[dict], prices_now: list[dict],
             prices_prev: list[dict]) -> list[dict]:
    """Saf fonksiyon: deterministik bulgular."""
    out: list[dict] = []
    for c in clusters:
        if len(c.get("positions") or []) >= 2 and float(c.get("cluster_pct") or 0) >= CLUSTER_MIN_PCT:
            syms = ",".join(c["symbols"])
            out.append({"kind": "concentration", "severity": "high" if c.get("status") == "BREACH" else "medium",
                        "fp": _fp("concentration", syms),
                        "text": f"Gizli yoğunlaşma: {syms} aynı yönde ve yüksek korelasyonlu; toplam sermayenin "
                                f"%{float(c['cluster_pct']) * 100:.0f}'i."})
    sides: dict[str, set[str]] = {}
    for p in positions:
        sides.setdefault(p.symbol, set()).add(p.side)
    for sym, s in sorted(sides.items()):
        if len(s) > 1:
            out.append({"kind": "conflict", "severity": "high", "fp": _fp("conflict", sym),
                        "text": f"Çelişen pozisyon: {sym} için aynı anda long ve short açık (farklı zaman dilimleri)."})
    prev = {q["symbol"]: q.get("price") for q in prices_prev if q.get("price")}
    for q in prices_now:
        sym, price = q.get("symbol"), q.get("price")
        if not q.get("verified", True) or price is None:
            out.append({"kind": "data", "severity": "medium", "fp": _fp("data_missing", str(sym)),
                        "text": f"Veri anomalisi: {sym} fiyatı doğrulanmadı ya da yok ({q.get('status') or 'durum yok'})."})
        elif prev.get(sym) and abs(price / prev[sym] - 1) > JUMP_PCT:
            out.append({"kind": "data", "severity": "medium", "fp": _fp("data_jump", f"{sym}|{price}"),
                        "text": f"Veri anomalisi: {sym} bir önceki görüntüye göre %{(price / prev[sym] - 1) * 100:+.1f} sıçradı."})
    return out


def _explain(items: list[dict]) -> tuple[str, str | None]:
    text = " ".join(f["text"] for f in items) or "Risk denetiminde yeni bulgu yok."
    if not items:
        return text, None
    from packages.agent import orchestrator

    # Orkestratör: kayıtta privacy=private → yalnız yerel model; günlük tavan ve çalışma kaydı.
    res = orchestrator.call("risk_auditor", "Sen bir risk denetçisisin. Verilen bulguları 2-3 cümlede sade "
                            "Türkçeyle açıkla; yeni sayı uydurma, işlem önerme.", "BULGULAR:\n" + text)
    out = str(res.data or "").strip() if res.outcome == "ok" else ""
    return (out, res.model) if out else (text, None)


def run(now: float | None = None) -> dict[str, Any]:
    from packages.data import snapshot_store
    from packages.notifications import Notification, append, make_id
    from packages.paper import state as paper_state
    from packages.risk import correlation

    now = time.time() if now is None else now
    ps = paper_state.load()
    clusters = correlation.open_clusters(ps.open_positions, ps.equity_usd) if ps.open_positions else []
    recent = snapshot_store.recent(2)
    prices = [((d.get("data_snapshot") or {}).get("prices") or []) for d in recent]
    items = findings(ps.open_positions, ps.equity_usd, clusters, prices[0] if prices else [],
                     prices[1] if len(prices) > 1 else [])
    try:
        old = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = {}
    known = {f.get("fp") for f in old.get("findings") or []}
    new = [f for f in items if f["fp"] not in known]
    narrative, model = _explain(new) if new else (old.get("narrative") or "Risk denetiminde yeni bulgu yok.", old.get("model"))
    out = {"generated_at": now, "findings": items, "new": len(new), "narrative": narrative, "model": model}
    path().parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path(), json.dumps(out, ensure_ascii=False))
    for f in new:
        if f["severity"] == "high" or f["kind"] != "data":
            append(Notification(id=make_id("risk_audit"), ts=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
                                type="risk_audit", priority=f["severity"], title="Risk denetçisi",
                                body_short=f["text"][:140], body_long=narrative[:600]))
    return {"status": "OK", "findings": len(items), "new": len(new)}


def report() -> dict[str, Any]:
    try:
        return json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"status": "NO_DATA"}


__all__ = ["findings", "report", "run"]

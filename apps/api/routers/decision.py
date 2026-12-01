"""GET /api/v1/decision/matrix — T2 (symbol × timeframe) karar matrisi.

Frontend hesap yapmaz: hücre rozetleri (ACTIONABLE / NOT_ACTIONABLE /
SUSPENDED), candidate vs final ayrımı ve blocked_by backend ViewModel'inde
gelir. RiskGate global: KILL_SWITCH / halt / DQS BLOCKED → tüm hücreler
SUSPENDED.
"""
from __future__ import annotations

from fastapi import APIRouter

from packages.data.provenance import data_provenance
from packages.decision import read_model, shadow

router = APIRouter(tags=["decision"])


def _pick(cell: dict, keys: tuple[str, ...]) -> dict:
    return {k: cell.get(k) for k in keys}


@router.get("/decision/chain/{symbol}")
def get_decision_chain(symbol: str) -> dict:
    """Karar zinciri (ui_cockpit + kh_explain): sembolün her zaman dilimi için
    sinyal → gerekçe (açıklama paketi) → risk → onay, tek ViewModel'de.

    Salt okuma: matrisle aynı tick yayınını okur; karar, kapı ya da kuyruğa yazmaz.
    """
    from packages.decision.explain import MODULE_TR
    from packages.paper import manual_queue

    dv = read_model.current()
    view = dv.matrix()
    sym = symbol.strip().upper()
    queue = {(m.symbol, m.timeframe): m for m in manual_queue.active(dv.ps)}
    rows = []
    for cell in view.get("cells") or []:
        if cell.get("symbol") != sym:
            continue
        tf = cell.get("timeframe") or "1d"
        exp = dv.explain(sym, tf) or {}
        for key in ("drivers", "against"):
            exp[key] = [{**m, "label": MODULE_TR.get(m.get("module"), m.get("module"))}
                        for m in exp.get(key) or []]
        entry = queue.get((sym, tf))
        expires = manual_queue.expires_at(entry) if entry is not None else None
        rows.append({
            "timeframe": tf,
            "signal": _pick(cell, ("direction", "consensus_score", "directional_strength", "confidence",
                                   "calibrated_p_win", "dominant_module")),
            "explanation": _pick(exp, ("drivers", "against", "blocker", "why_now")),
            "risk": _pick(cell, ("candidate_action", "action", "blocked_by", "reason", "expected_value",
                                 "size_multiplier", "execution_state", "status")),
            "approval": {
                "lifecycle_state": cell.get("lifecycle_state"),
                "lifecycle_reason": cell.get("lifecycle_reason"),
                "paper_action": cell.get("paper_action"),
                "manual": None if entry is None else {
                    "manual_id": entry.id, "side": entry.side, "requested_at": entry.requested_at,
                    "expires_at": expires.isoformat() if expires else None,
                },
            },
        })
    return {
        "symbol": sym,
        "snapshot_id": dv.snap.snapshot_id,
        "generated_at": view.get("generated_at"),
        "risk_gate": view.get("risk_gate"),
        "decision_source": view.get("decision_source"),
        "timeframes": rows,
    }


@router.get("/decision/matrix")
def get_decision_matrix() -> dict:
    dv = read_model.current()
    snap, ps = dv.snap, dv.ps
    view = dv.matrix()
    view["mode"] = data_provenance(snap)
    # Version envelope: consumers can reject a matrix that belongs to a
    # different market snapshot or paper-state revision instead of mixing it
    # with newer prices/positions.
    view["snapshot_id"] = snap.snapshot_id
    view["snapshot_generated_at"] = snap.generated_at.isoformat()
    view["paper_state_revision"] = ps.revision
    return view


@router.get("/decision/shadow")
def get_shadow_comparison() -> dict:
    """Step 9 — latest live-vs-shadow comparison (observe-only).

    Thin read layer over the shadow log the tick_worker writes; it never runs the
    pipeline, never touches paper, and `affected_paper` is always false (Phase A).
    """
    return shadow.latest_viewmodel()

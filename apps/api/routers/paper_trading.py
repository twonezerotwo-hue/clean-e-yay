"""GET /api/v1/paper-trading/state + owner mutasyon endpoint'leri.

T1 (2026-07 dış denetim): POST /paper-trading/tick içindeki kopya karar motoru
KALDIRILDI — tek tick yolu apps/tick_worker (conflict gate + reentry guard dahil
birleşik kapılar orada). Ticket/recheck/bildirim üretimi de worker'a taşındı;
bu router yalnız okur (data/runtime/tickets.json) ve owner mutasyonlarını taşır.
"""
from __future__ import annotations

import math
from dataclasses import asdict
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from packages.data.ingestion.pipeline import build_snapshot
from packages.notifications import list_recent, mark_ack, mark_all_ack, unread_count
from packages.paper import audit as paper_audit
from packages.paper import (
    idea_order,
    maintenance,
    manual_order,
    manual_queue,
    news_setup,
    position_ops,
    reconciliation,
    ticket,
)
from packages.paper import state as paper_state
from packages.paper.guards import price_sanity, state_anomaly
from packages.paper.lifecycle import close_position
from packages.risk import halt as halt_store
from packages.risk.engine import risk_input_from_state

router = APIRouter(tags=["paper-trading"])


def _time_stop_status(p: paper_state.Position, now: datetime) -> tuple[str, int | None]:
    """UX1 — time-stop durumu backend'de; negatif geri sayım ÜRETİLMEZ.

    NONE → time-stop yok; ACTIVE → kalan saniye (>0); EXPIRED → süre geçti,
    kalan 0 (exit pending — fiyatla TIME_STOP_EXIT'te kapanır).
    """
    vu = getattr(p, "valid_until", None)
    if not vu:
        return "NONE", None
    try:
        deadline = datetime.fromisoformat(vu)
    except (ValueError, TypeError):
        return "NONE", None
    remaining = (deadline - now).total_seconds()
    if remaining <= 0:
        return "EXPIRED", 0
    return "ACTIVE", int(remaining)


def _duplicate_warning(ps: paper_state.PaperState) -> list[dict]:
    """P1 — savunmacı duplicate tespiti: aynı (symbol, timeframe) için birden
    fazla açık pozisyon (politika gereği normalde boş). Görünür uyarı için."""
    seen: dict[tuple[str, str], int] = {}
    for p in ps.open_positions:
        seen[(p.symbol, p.timeframe)] = seen.get((p.symbol, p.timeframe), 0) + 1
    return [
        {"symbol": sym, "timeframe": tf, "open_count": n}
        for (sym, tf), n in sorted(seen.items())
        if n > 1
    ]


def _serialize_state(ps: paper_state.PaperState) -> dict:
    now = datetime.now(UTC)
    open_pos = []
    unreal_total = 0.0
    for p in ps.open_positions:
        d = asdict(p)
        d["unrealized_pnl_usd"] = round(p.unrealized_pnl_usd, 2)
        ts_status, ts_remaining = _time_stop_status(p, now)
        d["time_stop_status"] = ts_status
        d["time_stop_seconds_remaining"] = ts_remaining
        unreal_total += d["unrealized_pnl_usd"]
        open_pos.append(d)
    # P1 — yeni girişler kapalı mı: aktif halt (KILL_SWITCH/RISK_REDUCE) varsa
    # yeni pozisyon açılmaz (read-only; risk hesaplamaz, persist halt'i okur).
    new_entries_disabled = bool(halt_store.active_halts())
    anomaly = state_anomaly.detect_state(ps)
    total_exposure_usd = round(sum(p.size_usd for p in ps.open_positions), 2)
    identity_reconciliation = reconciliation.reconcile(
        tickets=ticket.load_last(),
        positions=[asdict(p) for p in ps.open_positions],
        notifications=[n.to_dict() for n in list_recent(limit=200)],
    )
    return {
        "revision": ps.revision,
        "generated_at": now.isoformat(),
        "equity_usd": round(ps.equity_usd, 2),
        "realized_pnl_usd": round(ps.realized_pnl_usd, 2),
        "unrealized_pnl_usd": round(unreal_total, 2),
        "max_drawdown_pct": round(max(0.0, halt_store.drawdown(risk_input_from_state(ps, 100.0))[0]), 4),
        "sharpe_30d": 0.0,
        "total_exposure_usd": total_exposure_usd,
        "state_anomaly": {"detected": anomaly.detected, "reasons": anomaly.reasons},
        "open_positions": open_pos,
        "recent_trades": [asdict(t) for t in ps.recent_trades[-25:]],
        # P1 — additive lifecycle/audit yüzeyi (frontend hesap yapmaz).
        "new_entries_disabled": new_entries_disabled,
        "duplicate_warning": _duplicate_warning(ps),
        "audit_summary": paper_audit.summary(),
        "recent_audit_events": paper_audit.read_recent(20),
        "identity_reconciliation": identity_reconciliation,
        "manual_ready_count": len(manual_queue.active(ps, now)),
        "news_prepared_setups_count": len(
            [s for s in ps.news_prepared_setups if news_setup.is_live(s, now)]
        ),
        "news_prepared_setups": [news_setup.view(s, now) for s in ps.news_prepared_setups[-32:]],
        # Recheck (UX-A14): her tick'te decide_matrix yan ürünü. Boşsa henüz tick
        # atılmamış. Sadece öneri — otomatik kapatma YOK; çıkış SL/TP veya manuel.
        "position_rechecks": list(ps.last_rechecks),
        "last_recheck_at": ps.last_recheck_at,
    }


@router.get("/paper-trading/state")
def get_paper_state() -> dict:
    return _serialize_state(paper_state.load())


@router.get("/paper-trading/tickets")
def get_tickets() -> dict:
    """Aktif Trade Ticket'lar — broker'a manuel girmeden önce tek bakış kart.

    Son WORKER tick'inin actionable kararlarından türetilmiş (T1: üretici tick
    worker, bu endpoint data/runtime/tickets.json'dan okur); karar zincirine
    dokunmaz. insufficient_rr/invalid ticket'lar UI'da görünmez (filtreli döner).
    """
    data = ticket.load_last()
    visible = [t for t in data["tickets"] if t.get("status") == "active"]
    return {
        "tickets": visible,
        "total": len(visible),
        "last_built_at": data["built_at"],
    }


@router.get("/notifications")
def get_notifications(limit: int = 50, unread_only: bool = False, sort: str = "time") -> dict:
    """Bildirim listesi (en yeni önce; sort=priority → önem sırası). unread_only=true → sadece okunmamış."""
    items = list_recent(limit=limit, unread_only=unread_only, sort="priority" if sort == "priority" else "time")
    return {
        "notifications": [n.to_dict() for n in items],
        "unread_count": unread_count(),
        "total": len(items),
    }


@router.post("/notifications/{notif_id}/ack")
def ack_notification(notif_id: str) -> dict:
    """Bildirimi okundu işaretle."""
    ok = mark_ack(notif_id)
    return {"status": "ok" if ok else "not_found", "id": notif_id}


@router.post("/notifications/ack-all")
def ack_all_notifications() -> dict:
    """Tüm okunmamışları okundu işaretle."""
    n = mark_all_ack()
    return {"status": "ok", "marked": n}


class PushKeys(BaseModel):
    p256dh: str = Field(max_length=200)
    auth: str = Field(max_length=100)


class PushSubscriptionIn(BaseModel):
    endpoint: str = Field(max_length=1000)
    keys: PushKeys


class PushEndpointIn(BaseModel):
    endpoint: str = Field(max_length=1000)


@router.get("/notifications/push/key")
def push_key() -> dict:
    """Web Push (ui_voice): uygulama sunucusu anahtarı ve kayıtlı cihaz sayısı."""
    from packages.notifications import webpush

    return {"public_key": webpush.public_key(), "subscriptions": len(webpush.subscriptions())}


@router.post("/notifications/push/subscribe")
def push_subscribe(body: PushSubscriptionIn) -> dict:
    from packages.notifications import webpush

    try:
        n = webpush.subscribe(body.endpoint, body.keys.p256dh, body.keys.auth)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"status": "ok", "subscriptions": n}


@router.post("/notifications/push/unsubscribe")
def push_unsubscribe(body: PushEndpointIn) -> dict:
    from packages.notifications import webpush

    removed = webpush.unsubscribe(body.endpoint)
    return {"status": "ok" if removed else "not_found", "subscriptions": len(webpush.subscriptions())}


@router.post("/notifications/push/test")
def push_test() -> dict:
    """Kayıtlı cihazlara deneme bildirimi."""
    from packages.notifications import webpush

    out = webpush.send("E-yAy deneme bildirimi", "Telefon bildirimi çalışıyor.", "push-test")
    return {"status": "ok", **out}


@router.post("/paper-trading/positions/{position_id}/close")
def close_position_manual(position_id: str) -> dict:
    """Owner — tek açık pozisyonu manuel kapat (MANUAL exit). Paper-safe; broker yok.

    Güncel snapshot fiyatıyla kapatır (uydurma fiyat YOK — DATA_POLICY). Fiyat yok
    veya price-sanity dışıysa kapatma YAPILMAZ → 409; pozisyon olduğu gibi kalır
    (sonraki tick'te SL/TP/time-stop veya tekrar manuel denenebilir)."""
    # T3 — ağ çağrısı (snapshot) kilit DIŞINDA; oku→kapat→yaz tek kilit altında
    # (tick worker ile yarışta kapanış kaybolmaz). Raise → yazmadan bırakır.
    snap = build_snapshot()
    prices = {q.symbol: q.price for q in snap.prices if q.price is not None}
    with paper_state.transaction("api:manual_close") as ps:
        pos = next((p for p in ps.open_positions if p.id == position_id), None)
        if pos is None:
            raise HTTPException(status_code=404, detail="position_not_found")
        price = prices.get(pos.symbol)
        if price is None or price <= 0:
            raise HTTPException(status_code=409, detail="no_price_cannot_close")
        if price_sanity.price_sane_with_ohlcv_reason(pos.symbol, price, timeframe=pos.timeframe) is not None:
            raise HTTPException(status_code=409, detail="price_insane_cannot_close")
        trade = close_position(ps, pos, exit_price=price, reason="MANUAL")
    return {
        "status": "closed",
        "position_id": position_id,
        "symbol": trade.symbol,
        "side": trade.side,
        "exit_price": trade.exit_price,
        "pnl_usd": trade.pnl_usd,
    }


class RiskPlanRequest(BaseModel):
    sl: object | None = None
    tp: object | None = None


def _risk_plan_error(status_code: int, reason: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"status": "error", "reason": reason},
    )


def _parse_risk_price(value: object | None, field_name: str) -> tuple[float | None, str | None]:
    if value is None:
        return None, None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None, f"{field_name} geçerli bir sayı olmalı."
    price = float(value)
    if not math.isfinite(price):
        return None, f"{field_name} geçerli bir sayı olmalı."
    if price <= 0:
        return None, f"{field_name} sıfırdan büyük olmalı."
    return price, None


@router.patch("/paper-trading/positions/{position_id}/risk-plan")
def update_position_risk_plan(position_id: str, req: RiskPlanRequest):
    """Owner risk plan update for paper positions only.

    PAPER_SAFE / NO_EXECUTION: sadece local paper state SL/TP alanlarını günceller;
    broker emri üretmez ve karar motoru mantığına dokunmaz.
    """
    # T3 — explicit txn: hata dönüşleri yazmadan bırakır (abort commit sonrası no-op).
    txn = paper_state.begin("api:risk_plan")
    try:
        ps = txn.state
        pos = next((p for p in ps.open_positions if p.id == position_id), None)
        if pos is None:
            if any(t.id == position_id for t in ps.recent_trades):
                return _risk_plan_error(
                    400,
                    "Pozisyon kapalı olduğu için risk planı güncellenemez.",
                )
            return _risk_plan_error(404, "position_not_found")
        if getattr(pos, "lifecycle_status", "OPEN") != "OPEN":
            return _risk_plan_error(400, "Pozisyon açık durumda olmadığı için risk planı güncellenemez.")

        sl, sl_error = _parse_risk_price(req.sl, "SL")
        if sl_error:
            return _risk_plan_error(400, sl_error)
        tp, tp_error = _parse_risk_price(req.tp, "TP")
        if tp_error:
            return _risk_plan_error(400, tp_error)

        side_reason = position_ops.plan_side_error(pos, sl=sl, tp=tp)
        if side_reason:
            return _risk_plan_error(400, side_reason)

        old_sl = pos.sl
        old_tp = pos.tp
        pos.sl = sl
        pos.tp = tp
        paper_audit.record(
            "MANUAL_RISK_PLAN_UPDATE",
            position_id=pos.id,
            symbol=pos.symbol,
            timeframe=pos.timeframe,
            side=pos.side,
            old_sl=old_sl,
            old_tp=old_tp,
            sl=pos.sl,
            tp=pos.tp,
            reference_price=position_ops._reference(pos),
            paper_safe=True,
            no_execution=True,
        )
        txn.commit()
        return {
            "status": "updated",
            "position_id": pos.id,
            "symbol": pos.symbol,
            "sl": pos.sl,
            "tp": pos.tp,
            "paper_safe": True,
            "no_execution": True,
        }
    finally:
        txn.abort()


class ManualOrderRequest(BaseModel):
    symbol: str = Field(min_length=2, max_length=12)
    side: str
    size_usd: float = Field(gt=0)
    entry_price: float | None = None
    timeframe: str = "1d"
    order_type: str | None = None  # market | limit | stop | stop_limit (None → otomatik)
    limit_price: float | None = None  # stop_limit dolum fiyatı


@router.post("/paper-trading/positions/open")
def open_position_manual(req: ManualOrderRequest) -> dict:
    """Owner manuel emir — PATRON doğrudan pozisyon açar (AI değil, insan kararı).

    Sinyal motoru ve duplicate kontrolü owner akışında aranmaz; son RiskGate ve
    veri bütünlüğü güvenlikleri owner tarafından aşılamaz. Paper-safe — GERÇEK
    broker emri YOK; sadece kâğıt pozisyon."""
    try:
        res = manual_order.place(
            symbol=req.symbol, side=req.side, size_usd=req.size_usd,
            entry_price=req.entry_price, timeframe=req.timeframe,
            order_type=req.order_type, limit_price=req.limit_price,
        )
    except manual_order.ManualOrderError as exc:
        raise HTTPException(status_code=exc.code, detail=str(exc)) from exc
    return {"status": "ok", **res}


@router.post("/paper-trading/ideas/{symbol}/open")
def open_idea_paper_position(symbol: str) -> dict:
    """Fikir Panosu onayı → paper pozisyon (owner tıklaması). Gerçek broker emri YOK.

    Mantık `packages/paper/idea_order`'da: fikre özgü ön koşullar + MEVCUT `manual_order.place`
    (RiskGate / fiyat / price-sanity / bakiye) aynı defter kilidi altında. Doğrulama sonucu
    HTTP 200 + `status` (opened|blocked) + `state` + gerçek `reason` ile döner (engel bir
    hata değil, alan sonucudur — `manual-ready/approve` ile aynı desen)."""
    return idea_order.open_from_idea(symbol)


@router.get("/paper-trading/orders")
def list_pending_orders() -> dict:
    """Owner bekleyen (limit/stop) emirleri."""
    orders = manual_order.list_pending()
    return {"orders": orders, "total": len(orders)}


@router.delete("/paper-trading/orders/{order_id}")
def cancel_pending_order(order_id: str) -> dict:
    if not manual_order.cancel(order_id):
        raise HTTPException(status_code=404, detail="order_not_found")
    return {"status": "cancelled", "order_id": order_id}


@router.delete("/paper-trading/orders")
def cancel_all_pending_orders() -> dict:
    return {"status": "cancelled", "count": manual_order.cancel_all()}


@router.get("/paper-trading/manual-ready")
def get_manual_ready() -> dict:
    """P2 — owner-approval kuyruğu (read-only; frontend hesap yapmaz). Yalnız eskimemiş
    adaylar ve hâlâ etkin retler sayılır (kuyruk ömrü bir bar)."""
    ps = paper_state.load()
    now = datetime.now(UTC)
    return {
        "manual_ready": [asdict(m) for m in manual_queue.active(ps, now)],
        "rejected_count": manual_queue.active_rejection_count(ps, now),
    }


def _tf_atr(snap, symbol: str, timeframe: str) -> float | None:
    tech = ((snap.technicals_by_tf or {}).get(symbol) or {}).get(timeframe)
    atr = getattr(tech, "atr", None) if tech is not None else None
    return float(atr) if atr is not None and math.isfinite(atr) and atr > 0 else None


class OwnerNote(BaseModel):
    """Owner'ın onay/ret gerekçesi (isteğe bağlı) — karneye döner (ln_feedback)."""
    note: str | None = None


@router.post("/paper-trading/manual-ready/{manual_id}/approve")
def approve_manual_ready(manual_id: str, body: OwnerNote | None = None) -> dict:
    """P2 — owner onayı. Karar/guard mantığı manual_queue'da; RiskGate/DQS/KillSwitch
    açılış anında YENİDEN kontrol edilir (kuyrukta olmak otomatik güvenli değildir)."""
    # T3 — ağ çağrısı (snapshot) kilit DIŞINDA; onay mutasyonu tek kilit altında.
    snap = build_snapshot()
    prices = {q.symbol: q.price for q in snap.prices if q.price is not None}
    with paper_state.transaction("api:manual_ready_approve") as ps:
        risk_in = risk_input_from_state(ps, snap.quality.score)
        entry = next((m for m in ps.manual_ready if m.id == manual_id), None)
        result = manual_queue.approve(
            ps, manual_id,
            current_price=prices.get(entry.symbol) if entry else None,
            risk_input=risk_in,
            catalysts=snap.catalysts,
            atr=_tf_atr(snap, entry.symbol, entry.timeframe) if entry else None,
            note=body.note if body else None,
        )
        if result["status"] == "not_found":
            raise HTTPException(status_code=404, detail="not_found")
    return result


@router.post("/paper-trading/manual-ready/{manual_id}/reject")
def reject_manual_ready(manual_id: str, body: OwnerNote | None = None) -> dict:
    """P2 — owner reddi: kuyruktan çıkar + anti-spam rejection kaydı (re-queue block)."""
    with paper_state.transaction("api:manual_ready_reject") as ps:
        if not manual_queue.reject(ps, manual_id, note=body.note if body else None):
            raise HTTPException(status_code=404, detail="not_found")
    return {"status": "rejected"}


@router.post("/paper-trading/manual-ready/{manual_id}/dismiss")
def dismiss_manual_ready(manual_id: str, body: OwnerNote | None = None) -> dict:
    """P2 — kuyruktan çıkar (rejection KAYDETMEZ; sonraki tick'te yeniden düşebilir)."""
    with paper_state.transaction("api:manual_ready_dismiss") as ps:
        if not manual_queue.dismiss(ps, manual_id, note=body.note if body else None):
            raise HTTPException(status_code=404, detail="not_found")
    return {"status": "dismissed"}


# Test/dev: pozisyonları sıfırla
@router.post("/paper-trading/reset")
def reset() -> dict:
    """Tam kâğıt sıfırlaması — bakım sıfırlamasıyla aynı yol (D5): önce arşiv, sonra
    başlangıç defteri, aktif frenler kapanır. Eskiden arşiv almıyor, frenleri bırakıyordu."""
    res = maintenance.reset_state("api_reset")
    if res.status != "ok":
        raise HTTPException(status_code=500, detail="; ".join(res.errors) or "reset_failed")
    paper_audit.record("STATE_REPAIRED", reason="manual_reset")
    return _serialize_state(paper_state.load())


# ── Phase 2e — owner-admin maintenance (archive / repair / reset) ─────────────
# Thin HTTP layer: all logic lives in packages/paper/maintenance.py. Paper-safe,
# NO_EXECUTION — these never open/close/resize a trade and never touch a broker.


@router.post("/paper-trading/maintenance/archive")
def post_maintenance_archive(reason: str = "manual") -> dict:
    """Owner-admin — arşivle: mevcut paper state'in zaman damgalı kopyası (mutasyon yok)."""
    return maintenance.archive_state(reason).to_dict()


@router.post("/paper-trading/maintenance/repair")
def post_maintenance_repair(dry_run: bool = True) -> dict:
    """Owner-admin — onar: dry_run=true rapor (yazım yok); false önce arşivler, sonra yazar."""
    return maintenance.repair_state(dry_run=dry_run).to_dict()


@router.post("/paper-trading/maintenance/reset")
def post_maintenance_reset(reason: str = "owner_reset", preserve_learning: bool = True) -> dict:
    """Owner-admin — sıfırla: önce arşivler, sonra temiz initial state (learning/decision log korunur)."""
    return maintenance.reset_state(reason, preserve_learning=preserve_learning).to_dict()

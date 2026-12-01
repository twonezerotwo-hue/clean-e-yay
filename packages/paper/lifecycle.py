"""Paper trading lifecycle: open / tick (price update + SL/TP + time-stop) / close.

P1 — lifecycle state machine + audit trail. Pozisyon durumları:
OPEN → (EXPIRED_PENDING_PRICE | EXIT_PENDING | ERROR_STATE) → terminal Trade
(CLOSED | FORCE_CLOSED). Fiyat yoksa **fake fiyat uydurulmaz** (DATA_POLICY):
exit beklemeye alınır, sonraki tick'te fiyat gelince kapanır. Her open/close/
blocked/expired olayı `packages/paper/audit.py` ile audit log'a yazılır.

PAPER_SAFE / NO_EXECUTION: gerçek emir yok; RiskGate/halt yalnızca kısıtlayıcı.
"""
from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from packages.data.numeric import is_finite
from packages.data.registry.loader import config_provenance, load_thresholds
from packages.learning import decision_log
from packages.paper import audit, conviction, execution_sim, reentry_guard, sizing
from packages.paper.guards import price_sanity, state_anomaly
from packages.paper.signal_identity import build_audit_id
from packages.paper.state import PaperState, Position, Trade, utc_iso
from packages.risk import halt as halt_store
from packages.risk.trade_economics import (
    compute_fixed_targets,
    compute_structural_targets,
    compute_tf_targets,
    tf_targets_enabled,
    tf_trail_mult,
    tf_trailing_mults,
)

# Zorla kapanış nedenleri → terminal lifecycle_status=FORCE_CLOSED + ayrı audit
# aksiyonu (KILL_SWITCH_EXIT / RISK_REDUCE_EXIT). Diğerleri normal CLOSED.
_FORCE_CLOSE_REASONS = {"KILL_SWITCH_EXIT", "RISK_REDUCE_EXIT", "MANUAL"}
_FORCE_AUDIT_ACTION = {
    "KILL_SWITCH_EXIT": "KILL_SWITCH_EXIT",
    "RISK_REDUCE_EXIT": "RISK_REDUCE_EXIT",
}


def _open_config_provenance() -> dict | None:
    """Açılış anındaki config köken damgası; hata → None (kararı düşürmez)."""
    try:
        # D7 — risk kademeleri (boyut/stop/vade/trailing çarpanları) de damgada.
        return {**config_provenance(), "tiers_sha": conviction.tiers_sha()}
    except Exception:
        return None


def _timeframe_time_stop_hours(timeframe: str) -> int:
    """thresholds.timeframe_risk[tf].time_stop_hours; yoksa 0 (time-stop yok)."""
    cfg = load_thresholds().get("timeframe_risk") or {}
    pol = cfg.get(timeframe) or {}
    return int(pol.get("time_stop_hours", 0))


def _max_pos_usd() -> float:
    return float(load_thresholds()["paper_trading"]["max_position_usd"])


# P2 — kapanış-bazlı stop yardımcıları.
_TF_SECONDS = {"15m": 900, "1h": 3600, "4h": 14400, "1d": 86400, "1w": 604800}


def _disaster_stop_mult() -> float:
    """H2 (temizlik, owner kararı 2026-10-02: 2 birim) — kapanış-bazlı stop bar
    kapanışını beklerken fiyatın kaçabileceği tavan, açılış risk mesafesinin katı
    olarak. 2.0 → toplam kayıp ≈ en fazla 2R. ≤1.0 → acil fren = düz fitil stopu."""
    cfg = load_thresholds().get("exit_close_based_stop") or {}
    try:
        return max(1.0, float(cfg.get("disaster_mult", 2.0)))
    except (TypeError, ValueError):
        return 2.0


def _disaster_level(pos: Position, mult: float) -> float | None:
    """Acil fren seviyesi: SL'nin `mult-1` risk mesafesi ötesi (long: altı, short: üstü)."""
    return execution_sim.disaster_level(pos.side, pos.entry_price, pos.sl, mult)


def _structural_stop_cfg() -> dict:
    """Yapısal stop yerleşimi config'i (lookback, buffer_pct)."""
    return load_thresholds().get("exit_structural_stop") or {}


def _recent_bars_for_stop(symbol: str, timeframe: str, count: int = 15) -> list:
    """Yapısal stop için son barlar (ohlcv disk cache, ağ yok). Yoksa boş liste
    → çağıran ATR motoruna düşer (uydurma seviye yok). Saf/defansif."""
    try:
        from packages.data.providers.ohlcv import cache as ohlcv_cache
        cached = ohlcv_cache.load(symbol, timeframe)  # type: ignore[arg-type]
    except Exception:
        return []
    if not cached or not cached.bars:
        return []
    return list(cached.bars)[-count:]


def canonical_targets(
    symbol: str,
    side: str,
    entry_price: float,
    timeframe: str = "1d",
    atr: float | None = None,
    predicted_confidence: float | None = None,
    *,
    manual: bool = False,
):
    """Resolve the single SL/TP policy shared by tickets and lifecycle.

    A ticket is an explanation of the position that will be opened; it must
    never show levels different from the levels persisted by ``open_position``.
    Structural stops remain first choice, with the exact same TF/fixed fallback
    chain used by the paper lifecycle.
    """
    targets = None
    sscfg = _structural_stop_cfg()
    bars = _recent_bars_for_stop(symbol, timeframe)
    if bars:
        structural = compute_structural_targets(
            symbol,
            side,
            entry_price,
            highs=[float(b.high) for b in bars],
            lows=[float(b.low) for b in bars],
            timeframe=timeframe,
            atr=atr,
            predicted_confidence=predicted_confidence,
            manual=manual,
            lookback=int(sscfg.get("lookback", 10)),
            buffer_pct=float(sscfg.get("buffer_pct", 0.001)),
        )
        if structural.sl_basis != "invalid":
            targets = structural
    if targets is None:
        if tf_targets_enabled():
            targets = compute_tf_targets(
                symbol,
                side,
                entry_price,
                timeframe=timeframe,
                atr=atr,
                predicted_confidence=predicted_confidence,
                manual=manual,
            )
        else:
            targets = compute_fixed_targets(
                symbol,
                side,
                entry_price,
                predicted_confidence=predicted_confidence,
                manual=manual,
            )
    return targets


def _last_closed_close(
    symbol: str, timeframe: str, now: datetime, opened_at: str | None = None
) -> float | None:
    """Pozisyon TF'inin son KAPANMIŞ barının kapanışı (kapanış-bazlı SL tetiği).

    Forming (henüz kapanmamış) bar ATLANIR — yoksa kapanış-bazlı avantaj kaybolur
    (forming close ≈ tick). ohlcv 1d/TF disk cache okur (ağ yok). Cache yok/yetersiz/
    bilinmeyen TF → None (çağıran fitil davranışına düşer; uydurma yok). Saf/defansif.

    H1 (temizlik) — iki ek şart, sağlanmazsa None (fitil davranışı):
    - Bar pozisyon AÇILDIKTAN SONRA kapanmış olmalı. Önceden açılıştan önceki günün
      kapanışı stop tetikliyordu (BTCUSD 1d: 68,333'ten açılıp 1 dk sonra önceki
      kapanış 62,755'ten -2R ile stop).
    - Bar bayat olmamalı: kapanışı en fazla 2 TF süresi önce. Cache güncellenmezse
      günler önceki bir kapanış stop'u tetikleyip dolum fiyatı oluyordu."""
    tf_sn = _TF_SECONDS.get(timeframe)
    if tf_sn is None:
        return None
    opened_ts: float | None = None
    if opened_at:
        try:
            _o = datetime.fromisoformat(opened_at)
            opened_ts = (_o if _o.tzinfo else _o.replace(tzinfo=UTC)).timestamp()
        except (TypeError, ValueError):
            opened_ts = None
    try:
        from packages.data.providers.ohlcv import cache as ohlcv_cache
        cached = ohlcv_cache.load(symbol, timeframe)  # type: ignore[arg-type]
    except Exception:
        return None
    if not cached or not cached.bars:
        return None
    now_ts = now.timestamp()
    for b in reversed(cached.bars):
        ts = b.ts if b.ts.tzinfo else b.ts.replace(tzinfo=UTC)
        close_ts = ts.timestamp() + tf_sn
        if close_ts <= now_ts:  # bar kapanmış (açılış + TF süresi geçti)
            if opened_ts is not None and close_ts <= opened_ts:
                return None  # pozisyondan önce kapanmış bar stop tetikleyemez
            if now_ts - close_ts > 2 * tf_sn:
                return None  # bayat cache — fitil davranışına düş
            return float(b.close) if b.close and b.close > 0 else None
    return None


# H7 — Trade.exit_policy damgası: bu sürümle kapanan işlemler H1–H3 düzeltmeli
# çıkış mantığından geçti. Öğrenme, eski (0) kapanışlardaki hata kayıplarını ayırır.
EXIT_POLICY_VERSION = 2


def round_trip_cost_frac(symbol: str) -> float:
    """Gidiş-dönüş maliyet oranı (komisyon + spread) — EV kapısıyla aynı tablo
    (`ev_gate.round_trip_cost_pct`, % fiyat; owner onayı 31 Ekim 2026). Tablo yoksa 0."""
    table = (load_thresholds().get("ev_gate") or {}).get("round_trip_cost_pct") or {}
    try:
        return max(0.0, float(table.get(symbol, table.get("default", 0.0)))) / 100.0
    except (TypeError, ValueError):
        return 0.0


def _new_id(symbol: str, opened_at: str) -> str:
    return hashlib.sha1(f"{symbol}|{opened_at}".encode()).hexdigest()[:10]


def _ensure_daily_anchor(state: PaperState) -> None:
    # F1-4 — gün çapası UTC: sistemin geri kalanı (opened_at/closed_at/audit)
    # UTC damgalı; date.today() lokal gün kullanınca gün sınırında daily-loss
    # reset'i UTC'ye göre saatlerce kayıyordu.
    today = datetime.now(UTC).date().isoformat()
    if state.daily_anchor_date != today:
        state.daily_anchor_date = today
        state.daily_pnl_usd = 0.0


def open_position(
    state: PaperState,
    *,
    symbol: str,
    side: str,
    entry_price: float,
    size_multiplier: float,
    fingerprint: str | None = None,
    data_verified: bool = False,
    predicted_confidence: float | None = None,
    raw_confidence: float | None = None,
    confidence_source: str | None = None,
    timeframe: str = "1d",
    open_reason: str | None = None,
    snapshot_id: str | None = None,
    signal_id: str | None = None,
    decision_id: str | None = None,
    news_setup_id: str | None = None,
    news_event_id: str | None = None,
    news_evidence_id: str | None = None,
    scale_in: bool = False,
    open_dqs: float | None = None,
    open_risk_action: str | None = None,
    open_session_action: str | None = None,
    open_session_phase: str | None = None,
    open_session_reason: str | None = None,
    open_session_size_multiplier: float | None = None,
    open_session_primary_market_open: bool | None = None,
    open_session_evidence: str | None = None,
    manual: bool = False,
    size_usd_override: float | None = None,
    atr: float | None = None,
    module_contributions: dict[str, float] | None = None,
    open_blocked_by: list[str] | None = None,
) -> Position:
    # Konviksiyon kademesi (kalibre p(win) → risk çarpanları). Zayıf konviksiyon:
    # küçük boyut + YAKIN stop + KISA vade + sıkı trailing. Floor (min_open_confidence)
    # decide_for_symbol'da uygulanır; burası açılan pozisyonun risk profilini biçer.
    # MANUEL (owner) emir: kademe çarpanı uygulanmaz; boyutu owner belirler.
    tier = conviction.tier_for(None) if manual else conviction.tier_for(predicted_confidence)
    # SL/TP motoru seçimi: thresholds.timeframe_targets.enabled true ise TF-duyarlı
    # compute_tf_targets (ATR-çapalı + floor/cap; ATR yoksa TF-ölçekli fallback);
    # false ise mevcut compute_fixed_targets (sembol-bazlı sabit-% + tier). Geri
    # dönüş tek flag ile — bozulma yok. shadow.evaluate_symbol her iki motoru
    # her tick yan yana hesaplar, yani aktivasyon öncesi tam gözlem var.
    # P2 parça-2 — YAPISAL stop yerleşimi (flag default OFF → aşağıdaki ATR motoru,
    # bayt-aynı). Açıkken sl = son N-bar dip/tepe (owner "son dip altı"); yapı
    # geçersiz/bar yok → ATR motoruna düşer (uydurma seviye yok).
    targets = canonical_targets(
        symbol,
        side,
        entry_price,
        timeframe=timeframe,
        atr=atr,
        predicted_confidence=predicted_confidence,
        manual=manual,
    )
    sl, tp = targets.sl, targets.tp
    if size_usd_override is not None:
        # Owner manuel emir: tam dolar tutarı (kademe/sizing baypas). Sayı olmayan ya da
        # sıfır/negatif tutar reddedilir (P0 kalan madde, D6): max(0, NaN) sıfır boyutlu,
        # sonsuz tutar sonsuz pozisyon açardı.
        if not is_finite(size_usd_override) or float(size_usd_override) <= 0:
            raise ValueError(f"geçersiz pozisyon tutarı: {size_usd_override!r}")
        size = float(size_usd_override)
    else:
        # Canonical sizing: deterministic multiplier → USD (no AI boost; capped).
        # Kademe size_mult tabanı yalnızca KÜÇÜLTÜR (≤1.0 kademelerde).
        size = sizing.compute_size_usd(
            size_multiplier * tier.size_mult, max_position_usd=_max_pos_usd()
        )
    opened_at = utc_iso()
    # T2 — TF time-stop: 15m kısa (6sa), 1d uzun (672sa); 0 → time-stop yok.
    # Kademe time_mult ile kısalır (zayıf konviksiyon = kısa vade).
    stop_hours = _timeframe_time_stop_hours(timeframe) * tier.time_mult
    valid_until = (
        (datetime.now(UTC) + timedelta(hours=stop_hours)).isoformat()
        if stop_hours > 0
        else None
    )
    # TF-farkında trailing (forensics: düz trailing higher-TF'de erken çıkıp kârı
    # geri veriyor). Flag OFF → mult (1.0,1.0), düz değer birebir (bayt-aynı). Eski
    # (düz) değerler shadow olarak OPENED audit'ine yazılır (paraşüt + kıyas).
    _trail_dist_mult, _trail_act_mult = tf_trailing_mults(timeframe)
    _trail_dist_flat = tier.trail_distance * tf_trail_mult(timeframe)
    _trail_act_flat = conviction.trail_activate()
    pos = Position(
        id=_new_id(f"{symbol}|{timeframe}", opened_at),
        symbol=symbol,
        side=side,
        entry_price=entry_price,
        current_price=entry_price,
        size_usd=round(size, 2),
        sl=sl,
        tp=tp,
        opened_at=opened_at,
        fingerprint=fingerprint,
        data_verified=bool(data_verified),
        predicted_confidence=predicted_confidence,
        raw_confidence=raw_confidence,
        confidence_source=confidence_source,
        timeframe=timeframe,
        valid_until=valid_until,
        lifecycle_status="OPEN",
        time_stop_expired=False,
        pending_exit_reason=None,
        open_reason=open_reason,
        snapshot_id=snapshot_id,
        signal_id=signal_id,
        decision_id=decision_id,
        news_setup_id=news_setup_id,
        news_event_id=news_event_id,
        news_evidence_id=news_evidence_id,
        scale_in=bool(scale_in),
        open_dqs=open_dqs,
        open_risk_action=open_risk_action,
        # Config köken damgası — açılış anındaki weights/thresholds SHA (denetim:
        # yeniden-üretilebilirlik). Hata → None (kararı asla düşürmez).
        open_config_provenance=_open_config_provenance(),
        open_session_action=open_session_action,
        open_session_phase=open_session_phase,
        open_session_reason=open_session_reason,
        open_session_size_multiplier=open_session_size_multiplier,
        open_session_primary_market_open=open_session_primary_market_open,
        open_session_evidence=open_session_evidence,
        tier="MANUAL" if manual else tier.name,
        # CP4 slice 3 — öğrenilen per-TF trailing gevşemesi. Flag OFF → tf_trail_mult
        # 1.0 döner, trail_distance birebir tier.trail_distance (bayt-aynı). MANUEL
        # emirde de uygulanır (timeframe'e bağlı, tier'dan bağımsız çarpan).
        trail_distance_pct=_trail_dist_flat * _trail_dist_mult,
        trail_activate_pct=_trail_act_flat * _trail_act_mult,
        trail_peak=entry_price,
        trail_active=False,
        open_risk_pct=(round(abs(entry_price - sl) / entry_price, 6)
                       if sl is not None and entry_price > 0 else None),
        marked_at=opened_at,
        # F1-3 — consensus modül katkı vektörü (manuel/legacy açılışta None).
        open_module_contributions=module_contributions,
        open_blocked_by=list(open_blocked_by) if open_blocked_by is not None else None,
    )
    state.open_positions.append(pos)
    audit.record(
        "OPENED",
        position_id=pos.id,
        symbol=symbol,
        timeframe=timeframe,
        side=side,
        tier=tier.name,
        price_used=pos.entry_price,
        size=pos.size_usd,
        reason=open_reason,
        fingerprint=fingerprint,
        snapshot_id=snapshot_id,
        signal_id=signal_id,
        decision_id=decision_id,
        audit_id=build_audit_id(snapshot_id, decision_id, signal_id),
        news_setup_id=news_setup_id,
        news_event_id=news_event_id,
        news_evidence_id=news_evidence_id,
        scale_in=bool(scale_in),
        # TF-farkında trailing shadow (eski düz değer paraşüt + kıyas): canlı
        # kullanılan vs eski-düz. Flag OFF iken ikisi eşit (bayt-aynı gözlem).
        trail_distance_used=round(pos.trail_distance_pct, 5),
        trail_distance_flat=round(_trail_dist_flat, 5),
        trail_activate_used=round(pos.trail_activate_pct, 5),
        trail_activate_flat=round(_trail_act_flat, 5),
    )
    return pos


def find_open(state: PaperState, symbol: str, timeframe: str) -> Position | None:
    """Aynı (symbol, timeframe) için açık pozisyon (yön fark etmez); yoksa None."""
    for p in state.open_positions:
        if p.symbol == symbol and p.timeframe == timeframe:
            return p
    return None


def evaluate_open(
    state: PaperState, *, symbol: str, timeframe: str, side: str, scale_in: bool = False
) -> dict:
    """P1 — duplicate / scale-in politikası (saf, yan etkisiz).

    Aynı (symbol, timeframe) için **yön fark etmeksizin** ikinci pozisyon
    AÇILMAZ — `scale_in=True` explicit verilmedikçe. Bu, hedge/flip'i bilinçli
    olarak engeller (en güvenli politika). Farklı timeframe serbest.
    """
    existing = find_open(state, symbol, timeframe)
    if existing is None:
        return {"allowed": True, "duplicate": False, "reason": None}
    if scale_in:
        return {
            "allowed": True, "duplicate": True, "reason": "scale_in",
            "existing_side": existing.side,
        }
    reason = (
        "duplicate_same_tf" if existing.side == side
        else "opposite_dir_same_tf_no_hedge"
    )
    return {
        "allowed": False, "duplicate": True, "reason": reason,
        "existing_side": existing.side,
    }


def _reentry_key(symbol: str, side: str, timeframe: str, identity: str | None) -> str:
    """Kilitli otomatik denemenin kimliği (fiyat anahtarda yok)."""
    return "|".join((str(symbol), str(side), str(timeframe), str(identity or "legacy")))


def _reentry_block_seen(state: PaperState, key: str, reason: str) -> bool:
    return any(
        row.get("key") == key and row.get("reason") == reason
        for row in getattr(state, "reentry_blocked_attempts", None) or []
    )


def _remember_reentry_block(state: PaperState, key: str, reason: str) -> None:
    """Kilitli sinyal başına tek satır; liste sınırlı (son 128)."""
    if _reentry_block_seen(state, key, reason):
        return
    rows = list(getattr(state, "reentry_blocked_attempts", None) or [])
    rows.append({"key": key, "reason": reason, "at": utc_iso()})
    state.reentry_blocked_attempts = rows[-128:]


def attempt_open(
    state: PaperState,
    *,
    symbol: str,
    side: str,
    entry_price: float | None,
    size_multiplier: float,
    timeframe: str = "1d",
    scale_in: bool = False,
    open_reason: str | None = None,
    snapshot_id: str | None = None,
    signal_id: str | None = None,
    decision_id: str | None = None,
    news_setup_id: str | None = None,
    news_event_id: str | None = None,
    news_evidence_id: str | None = None,
    fingerprint: str | None = None,
    data_verified: bool = False,
    predicted_confidence: float | None = None,
    raw_confidence: float | None = None,
    confidence_source: str | None = None,
    open_dqs: float | None = None,
    open_risk_action: str | None = None,
    open_session_action: str | None = None,
    open_session_phase: str | None = None,
    open_session_reason: str | None = None,
    open_session_size_multiplier: float | None = None,
    open_session_primary_market_open: bool | None = None,
    open_session_evidence: str | None = None,
    atr: float | None = None,
    module_contributions: dict[str, float] | None = None,
    apply_reentry_guard: bool = False,
    open_blocked_by: list[str] | None = None,
) -> tuple[Position | None, dict]:
    """P1 — tek açılış giriş noktası: denetim → blocked/opened + audit.

    Fiyat yok/≤0 → OPEN_BLOCKED(no_price) (fake fiyat YOK). Duplicate (scale_in
    değilse) → OPEN_BLOCKED. Aksi halde `open_position`. tick_worker ve paper
    router AYNI yoldan açar (drift yok). Döner: (Position|None, decision).

    `apply_reentry_guard` (2026-07-11): YALNIZ tik-worker otomatik sinyal açılışı
    True verir → kapanış sonrası aynı yöne bayat-sinyal tekrar-girişi engellenir
    (bkz. reentry_guard). Owner manuel açılış / manual_ready onayı default False
    (guard uygulanmaz — owner override).

    Aynı kilitli sinyal (sembol, yön, TF, sinyal kimliği) zaten denetim kaydına
    yazıldıysa tekrar yazılmaz: karar yine "engellendi" döner, yalnız kayıt
    gürültüsü kesilir. Sinyal değişince ya da kilit açılınca normal yol işler.
    """
    pre_rg: dict = {}
    reentry_key = _reentry_key(symbol, side, timeframe, signal_id or fingerprint or decision_id)
    if apply_reentry_guard:
        try:
            pre_rg = reentry_guard.assess(
                state, symbol=symbol, side=side, timeframe=timeframe,
                fingerprint=fingerprint, now=datetime.now(UTC),
                cfg=load_thresholds().get("reentry_guard") or {},
            )
        except Exception:  # guard kararı asla düşürmez
            pre_rg = {}
        reason = pre_rg.get("reason") or "reentry_locked"
        if pre_rg.get("locked") and _reentry_block_seen(state, reentry_key, reason):
            return None, {
                "allowed": False, "duplicate": True,
                "reason": "reentry_locked_duplicate_suppressed",
                "reentry_guard": {**pre_rg, "suppressed": True},
            }
    audit.record(
        "OPEN_ATTEMPT", symbol=symbol, timeframe=timeframe, side=side,
        price_used=entry_price, reason=open_reason, snapshot_id=snapshot_id,
        signal_id=signal_id, decision_id=decision_id, news_setup_id=news_setup_id, news_event_id=news_event_id,
        news_evidence_id=news_evidence_id,
        scale_in=bool(scale_in),
    )
    if entry_price is None or entry_price <= 0:
        decision = {"allowed": False, "duplicate": False, "reason": "no_price"}
        audit.record(
            "OPEN_BLOCKED", symbol=symbol, timeframe=timeframe, side=side,
            reason="no_price", snapshot_id=snapshot_id,
            signal_id=signal_id, decision_id=decision_id, news_setup_id=news_setup_id, news_event_id=news_event_id,
            news_evidence_id=news_evidence_id,
        )
        return None, decision
    # Kullanıcı profili (st_profile): yasak varlık hiçbir yoldan açılmaz.
    from packages.risk import profile as user_profile

    banned = user_profile.ban_reason(symbol)
    if banned is not None:
        decision = {"allowed": False, "duplicate": False, "reason": "profile_banned"}
        audit.record(
            "OPEN_BLOCKED", symbol=symbol, timeframe=timeframe, side=side,
            reason="profile_banned", detail=banned, snapshot_id=snapshot_id,
            signal_id=signal_id, decision_id=decision_id, news_setup_id=news_setup_id, news_event_id=news_event_id,
            news_evidence_id=news_evidence_id,
        )
        return None, decision
    # Price sanity (absolute bounds): cross-pair contamination / absurd price must
    # not open a position. Restrictive-only; never opens.
    sane_reason = price_sanity.price_sane_with_ohlcv_reason(
        symbol, entry_price, timeframe=timeframe
    )
    if sane_reason is not None:
        decision = {"allowed": False, "duplicate": False, "reason": "price_insane"}
        audit.record(
            "OPEN_BLOCKED", symbol=symbol, timeframe=timeframe, side=side,
            reason="price_insane", detail=sane_reason, price_used=entry_price,
            snapshot_id=snapshot_id,
            signal_id=signal_id, decision_id=decision_id, news_setup_id=news_setup_id, news_event_id=news_event_id,
            news_evidence_id=news_evidence_id,
        )
        return None, decision
    # A zero multiplier is a valid non-entry decision, never a valid paper
    # position.  Reject it before `open_position` so an old sizing path cannot
    # create a phantom zero-dollar position that occupies the open-position cap.
    planned_size = sizing.compute_size_usd(
        size_multiplier, max_position_usd=_max_pos_usd()
    )
    if planned_size <= 0:
        decision = {"allowed": False, "duplicate": False, "reason": "zero_size"}
        audit.record(
            "OPEN_BLOCKED",
            symbol=symbol,
            timeframe=timeframe,
            side=side,
            reason="zero_size",
            snapshot_id=snapshot_id,
            signal_id=signal_id, decision_id=decision_id, news_setup_id=news_setup_id, news_event_id=news_event_id,
            news_evidence_id=news_evidence_id,
        )
        return None, decision
    # State anomaly: corrupt accounting (equity/realized/daily PnL absurd) blocks
    # NEW opens only — existing position management/close stays possible.
    anomaly = state_anomaly.detect_state(state)
    if anomaly.detected:
        decision = {
            "allowed": False, "duplicate": False, "reason": "state_anomaly",
            "anomaly_reasons": anomaly.reasons,
        }
        audit.record(
            "OPEN_BLOCKED", symbol=symbol, timeframe=timeframe, side=side,
            reason="state_anomaly", detail="; ".join(anomaly.reasons),
            snapshot_id=snapshot_id, decision_id=decision_id,
        )
        return None, decision
    decision = evaluate_open(
        state, symbol=symbol, timeframe=timeframe, side=side, scale_in=scale_in
    )
    if not decision["allowed"]:
        audit.record(
            "OPEN_BLOCKED", symbol=symbol, timeframe=timeframe, side=side,
            reason=decision["reason"], snapshot_id=snapshot_id, duplicate=True,
            signal_id=signal_id, news_setup_id=news_setup_id, news_event_id=news_event_id,
        )
        return None, decision
    # Tekrar-giriş kilidi (2026-07-11) — YALNIZ otomatik sinyal açılışına. Kapanış
    # sonrası (owner MANUAL / kârlı otomatik) aynı yöne bayat-sinyal geri-girişi:
    # taze bar geçene VE sinyal değişene kadar engellenir. Saf; raise etmez.
    if apply_reentry_guard:
        rg = pre_rg
        if rg:
            decision["reentry_guard"] = rg
            if rg.get("locked"):
                _remember_reentry_block(state, reentry_key, rg.get("reason") or "reentry_locked")
                audit.record(
                    "OPEN_BLOCKED", symbol=symbol, timeframe=timeframe, side=side,
                    reason=rg.get("reason") or "reentry_locked", snapshot_id=snapshot_id,
                    signal_id=signal_id, decision_id=decision_id, news_setup_id=news_setup_id, news_event_id=news_event_id,
                    news_evidence_id=news_evidence_id,
                )
                decision["allowed"] = False
                decision["reason"] = rg.get("reason") or "reentry_locked"
                return None, decision
    pos = open_position(
        state, symbol=symbol, side=side, entry_price=entry_price,
        size_multiplier=size_multiplier, fingerprint=fingerprint,
        data_verified=data_verified, predicted_confidence=predicted_confidence,
        raw_confidence=raw_confidence, confidence_source=confidence_source,
        timeframe=timeframe, open_reason=open_reason, snapshot_id=snapshot_id,
        signal_id=signal_id, decision_id=decision_id, news_setup_id=news_setup_id, news_event_id=news_event_id,
        news_evidence_id=news_evidence_id,
        scale_in=scale_in, open_dqs=open_dqs, open_risk_action=open_risk_action,
        open_session_action=open_session_action,
        open_session_phase=open_session_phase,
        open_session_reason=open_session_reason,
        open_session_size_multiplier=open_session_size_multiplier,
        open_session_primary_market_open=open_session_primary_market_open,
        open_session_evidence=open_session_evidence,
        atr=atr,
        module_contributions=module_contributions,
        open_blocked_by=open_blocked_by,
    )
    return pos, decision


def close_position(
    state: PaperState,
    pos: Position,
    *,
    exit_price: float,
    reason: str,
    close_size: float | None = None,
    closed_at: str | None = None,
) -> Trade:
    # close_size verilmişse ve pozisyon boyutundan küçükse KISMİ kapatma: o kadar
    # realize edilir, pozisyon kalan boyutla AÇIK kalır. Aksi halde tam kapatma.
    # closed_at: yalnız kesinti telafisi verir (çıkışın gerçekleştiği bar zamanı).
    full = close_size is None or close_size >= pos.size_usd - 1e-6
    realized_size = pos.size_usd if full else float(close_size)
    closed_at = closed_at or utc_iso()
    # F1-5 — kısmi kapanışta trade id benzersiz olmalı: aynı pos.id ile birden çok
    # Trade üretmek decision_log kurtarma dedupe'unda (outcomes_from_state,
    # trade_id bazlı) kısmi leg'lerden birini düşürüyordu. Tam kapanış pos.id'yi
    # birebir korur (mevcut davranış); kısmi leg türetilmiş deterministik id alır.
    trade_id = (
        pos.id
        if full
        else hashlib.sha1(f"{pos.id}|{closed_at}|{realized_size}".encode()).hexdigest()[:10]
    )
    # F1-1 — açılış risk mesafesi (R-multiple paydası): |entry−SL|/entry.
    # SL'siz/legacy pozisyon → None (uydurma yok; R hesaplanamaz, outcome'da None).
    # D4 — R paydası açılıştaki risk; legacy pozisyonda kapanıştaki stoptan.
    open_risk_pct = getattr(pos, "open_risk_pct", None)
    if open_risk_pct is None:
        open_risk_pct = (
            round(abs(pos.entry_price - pos.sl) / pos.entry_price, 6)
            if pos.sl is not None and pos.entry_price > 0
            else None
        )
    # Realized fill P&L — formalized in execution_sim (no broker; paper fill math).
    # D2 — kâr/zarar NET: fiyat sonucundan gidiş-dönüş maliyet (EV kapısıyla aynı
    # tablo) düşülür. Sermaye, günlük zarar ve düşüş net görür; brüt ayrıca saklanır.
    gross = execution_sim.realized_pnl(pos.side, pos.entry_price, exit_price, realized_size)
    cost = realized_size * round_trip_cost_frac(pos.symbol)
    pnl = gross - cost
    lifecycle_status = "FORCE_CLOSED" if reason in _FORCE_CLOSE_REASONS else "CLOSED"
    trade = Trade(
        id=trade_id,
        symbol=pos.symbol,
        side=pos.side,
        entry_price=pos.entry_price,
        exit_price=exit_price,
        pnl_usd=round(pnl, 2),
        opened_at=pos.opened_at,
        closed_at=closed_at,
        close_reason=reason,
        fingerprint=pos.fingerprint,
        data_verified=pos.data_verified,
        predicted_confidence=pos.predicted_confidence,
        raw_confidence=pos.raw_confidence,
        confidence_source=pos.confidence_source,
        timeframe=pos.timeframe,
        lifecycle_status=lifecycle_status,
        open_reason=pos.open_reason,
        snapshot_id=pos.snapshot_id,
        signal_id=pos.signal_id,
        decision_id=pos.decision_id,
        news_setup_id=pos.news_setup_id,
        news_event_id=pos.news_event_id,
        news_evidence_id=pos.news_evidence_id,
        open_dqs=pos.open_dqs,
        open_risk_action=pos.open_risk_action,
        open_blocked_by=getattr(pos, "open_blocked_by", None),
        exploration=bool(getattr(pos, "exploration", False)),
        exit_policy=EXIT_POLICY_VERSION,
        open_config_provenance=getattr(pos, "open_config_provenance", None),
        open_session_action=pos.open_session_action,
        open_session_phase=pos.open_session_phase,
        open_session_reason=pos.open_session_reason,
        open_session_size_multiplier=pos.open_session_size_multiplier,
        open_session_primary_market_open=pos.open_session_primary_market_open,
        open_session_evidence=pos.open_session_evidence,
        mae_pct=pos.mae_pct,
        mfe_pct=pos.mfe_pct,
        open_risk_pct=open_risk_pct,
        open_module_contributions=pos.open_module_contributions,
        # Exit-forensics — kapanan dilimin $ büyüklüğü (kısmi legde realized_size).
        size_usd=round(realized_size, 2),
        gross_pnl_usd=round(gross, 2),
        cost_usd=round(cost, 2),
    )
    state.recent_trades.append(trade)
    # Signal attribution: kapanan trade'in karar izini kalıcı decision_log'a yaz
    # (best-effort; lifecycle'ı kesmez).
    decision_log.record_close(trade)
    if full:
        state.open_positions = [p for p in state.open_positions if p.id != pos.id]
    else:
        # Kısmi: pozisyon kalan boyutla açık kalır (trailing peak/SL korunur).
        pos.size_usd = round(pos.size_usd - realized_size, 2)
    state.realized_pnl_usd = round(state.realized_pnl_usd + trade.pnl_usd, 2)
    _ensure_daily_anchor(state)
    state.daily_pnl_usd = round(state.daily_pnl_usd + trade.pnl_usd, 2)
    state.equity_usd = round(state.equity_usd + trade.pnl_usd, 2)
    if state.equity_usd > state.peak_equity_usd:
        state.peak_equity_usd = state.equity_usd
    audit.record(
        _FORCE_AUDIT_ACTION.get(reason, "CLOSED"),
        trade_id=trade.id,
        position_id=pos.id,
        symbol=pos.symbol,
        timeframe=pos.timeframe,
        side=pos.side,
        reason=reason,
        price_used=exit_price,
        size=realized_size,
        pnl=trade.pnl_usd,
        lifecycle_status=lifecycle_status,
        snapshot_id=pos.snapshot_id,
        signal_id=pos.signal_id,
        decision_id=pos.decision_id,
        audit_id=build_audit_id(pos.snapshot_id, pos.decision_id, pos.signal_id),
        open_reason=pos.open_reason,
    )
    return trade


def _valid_position(pos: Position) -> bool:
    """Pozisyon alanları tutarlı mı (ERROR_STATE guard'ı)."""
    try:
        return (
            pos.entry_price is not None and pos.entry_price > 0
            and pos.size_usd is not None and pos.size_usd > 0
            and pos.side in ("long", "short")
        )
    except (TypeError, ValueError):
        return False


def _set_status(pos: Position, status: str, pending_reason: str | None = None) -> None:
    pos.lifecycle_status = status
    pos.pending_exit_reason = pending_reason


def _time_stop_due(pos: Position, now: datetime) -> bool:
    if not pos.valid_until:
        return False
    try:
        return now >= datetime.fromisoformat(pos.valid_until)
    except ValueError:
        return False


def _update_excursions(pos: Position, price: float) -> None:
    """Pozisyon süresince MAE/MFE'yi monoton ilerlet (yakıt: tf_target_trainer).

    MAE = entry'ye göre ters yönde gördüğü en uç hareket (%, pozitif sayı).
    MFE = entry'ye göre lehte gördüğü en uç hareket (%, pozitif sayı).
    Saf hesap; tick fiyatı güvenli (price_sanity'den geçmiş) varsayılır.
    """
    if pos.entry_price <= 0 or price <= 0:
        return
    diff = (price - pos.entry_price) / pos.entry_price * 100.0
    favorable = diff if pos.side == "long" else -diff
    adverse = -diff if pos.side == "long" else diff
    if favorable > pos.mfe_pct:
        pos.mfe_pct = round(favorable, 4)
    if adverse > pos.mae_pct:
        pos.mae_pct = round(adverse, 4)


def _trailing_breached(pos: Position, price: float) -> bool:
    """Trailing stop: lehteki tepe fiyatı (highwater) izler. Pozisyon
    trail_activate kadar lehe geçince DEVREYE girer; sonra tepe fiyattan
    trail_distance kadar geri çekilirse exit verir. Sadece kârı korur —
    açılış stop'unu (SL) gevşetmez, asla zarara doğru genişlemez."""
    dist = pos.trail_distance_pct
    if not dist or pos.entry_price <= 0:
        return False
    act = pos.trail_activate_pct or 0.0
    if pos.side == "long":
        if pos.trail_peak is None or price > pos.trail_peak:
            pos.trail_peak = price
        if (pos.trail_peak - pos.entry_price) / pos.entry_price >= act:
            pos.trail_active = True
        return bool(pos.trail_active and price <= pos.trail_peak * (1 - dist))
    # short
    if pos.trail_peak is None or price < pos.trail_peak:
        pos.trail_peak = price
    if (pos.entry_price - pos.trail_peak) / pos.entry_price >= act:
        pos.trail_active = True
    return bool(pos.trail_active and price >= pos.trail_peak * (1 + dist))


def _pending_triggered(order, price: float) -> bool:
    """Limit: long fiyat ≤ tetik / short ≥ tetik. Stop & stop_limit: long ≥ tetik /
    short ≤ tetik."""
    if order.order_type == "limit":
        return price <= order.trigger_price if order.side == "long" else price >= order.trigger_price
    return price >= order.trigger_price if order.side == "long" else price <= order.trigger_price


def _pending_fill_held_reason(state: PaperState, order) -> str | None:
    """T4 — dolum ANI taze güvenlik (dış denetim P1-7).

    Bekleyen emir owner niyetidir ama GECİKMİŞ niyettir: emir verildiği andaki
    koşullar dolum anında geçerli olmayabilir (owner ekranda değilken kill-switch
    devreye girmiş olabilir). Bu yüzden dolum anında yalnız-kısıtlayıcı üç taze
    kontrol yapılır; koşul geçene dek emir BEKLEMEDE kalır (iptal YOK):
      * aktif halt (KILL_SWITCH/RISK_REDUCE) — halt sırasında yeni pozisyon doğmaz;
      * hesap anomalisi — bozuk muhasebe üstüne dolum yapılmaz;
      * duplicate (aynı symbol+timeframe açık pozisyon) — kazara katlama önlenir
        (owner isterse scale-in'i bilinçli, ayrı aksiyonla yapar).
    Tekrar-giriş kilidi owner-muafiyet kuralı gereği BURADA YOKTUR."""
    if not is_finite(order.size_usd) or float(order.size_usd) <= 0:
        return "invalid_size"
    if halt_store.active_halts():
        return "active_halt"
    anomaly = state_anomaly.detect_state(state)
    if anomaly.detected:
        return "state_anomaly:" + ",".join(anomaly.reasons[:2])
    if any(
        p.symbol == order.symbol and p.timeframe == order.timeframe
        for p in state.open_positions
    ):
        return "duplicate_same_tf"
    return None


def trigger_pending_orders(
    state: PaperState, prices: dict[str, float], now: datetime | None = None,
    *, open_gate: Callable[[PaperState], str | None] | None = None,
) -> list[Position]:
    """Bekleyen limit/stop emirleri güncel fiyatla kontrol et; tetiklenenleri
    pozisyona çevir (tetik fiyatından doldur) ve kuyruktan çıkar. Fiyat yoksa/
    geçersizse atlanır (uydurma fiyat YOK). Tetiklenmiş ama güvensiz koşuldaki
    emir beklemede tutulur (bkz. `_pending_fill_held_reason`).

    D3 (22 Kasım 2026): dolum yeni pozisyon açar, bu yüzden açılış kapısından geçer.
    `open_gate(state)` engel sebebini (ya da None) döner; tick işçisi
    `manual_order.risk_block` (defter + snapshot DQS + olay riski) verir. Kapı
    verilmezse emir DOLMAZ, beklemede kalır (RiskGate'siz dolum yok)."""
    opened: list[Position] = []
    for o in list(state.pending_orders):
        price = prices.get(o.symbol)
        if price is None or price <= 0:
            continue
        if not price_sanity.tick_price_usable(o.symbol, price, o.trigger_price):
            continue
        if not _pending_triggered(o, float(price)):
            continue
        held = _pending_fill_held_reason(state, o)
        if held is None:
            from packages.risk import profile as user_profile

            gate = open_gate(state) if open_gate is not None else "risk_gate_unavailable"
            gate = gate or user_profile.ban_reason(o.symbol)
            held = f"risk_gate:{gate}" if gate is not None else None
        if held is not None:
            # Audit yalnız sebep DEĞİŞİNCE (her 30 sn tick'te spam olmasın).
            if o.last_held_reason != held:
                o.last_held_reason = held
                audit.record(
                    "PENDING_HELD", position_id=o.id, symbol=o.symbol, side=o.side,
                    price_used=float(price), reason=held,
                )
            continue
        if o.last_held_reason is not None:
            o.last_held_reason = None
        # stop_limit: tetik sonrası limit fiyatından dolar; diğerleri tetik fiyatından.
        fill_price = (
            o.limit_price if (o.order_type == "stop_limit" and o.limit_price) else o.trigger_price
        )
        pos = open_position(
            state,
            symbol=o.symbol,
            side=o.side,
            entry_price=float(fill_price),
            size_multiplier=0.0,
            manual=True,
            size_usd_override=float(o.size_usd),
            timeframe=o.timeframe,
            open_reason=f"pending_{o.order_type}",
            snapshot_id=getattr(o, "snapshot_id", None),
            signal_id=getattr(o, "signal_id", None),
            decision_id=getattr(o, "decision_id", None),
            news_setup_id=getattr(o, "news_setup_id", None),
            news_event_id=getattr(o, "news_event_id", None),
            news_evidence_id=getattr(o, "news_evidence_id", None),
        )
        state.pending_orders = [x for x in state.pending_orders if x.id != o.id]
        audit.record(
            "PENDING_FILLED", position_id=pos.id, symbol=o.symbol, side=o.side,
            price_used=pos.entry_price, size=pos.size_usd, reason=o.order_type,
            snapshot_id=pos.snapshot_id, signal_id=pos.signal_id,
            decision_id=pos.decision_id, news_setup_id=pos.news_setup_id,
            news_event_id=pos.news_event_id, news_evidence_id=pos.news_evidence_id,
        )
        opened.append(pos)
    return opened


# Uyku/kesinti telafisi (owner kararı 2026-11-11). Tick 30 sn'de bir fiyat görür;
# bilgisayar uyurken pozisyonu kimse izlemez ve uyanıştaki ilk tick o anki fiyatla
# karar verirdi (17 Ağu BTC: 56 sa kesinti → −8,2R). Telafi, `marked_at` ile şimdi
# arasında TAMAMEN kapanmış barları canlı tick sırasıyla oynatır. Normal çalışmada
# iki tick arasında tamamen kapanmış bar olmaz → hiçbir şey değişmez.
_GAP_PATH_TFS = ("15m", "1h")


def _bar_ts(b) -> float:
    return (b.ts if b.ts.tzinfo else b.ts.replace(tzinfo=UTC)).timestamp()


def _bar_ok(b) -> bool:
    try:
        return 0 < b.low <= min(b.open, b.close) and b.high >= max(b.open, b.close)
    except TypeError:
        return False


def _cached_bars(symbol: str, timeframe: str) -> list:
    """OHLCV disk önbelleği (ağ yok); geçersiz bar atlanır, yoksa boş liste."""
    try:
        from packages.data.providers.ohlcv import cache as ohlcv_cache
        cached = ohlcv_cache.load(symbol, timeframe)  # type: ignore[arg-type]
    except Exception:
        return []
    return [b for b in cached.bars if _bar_ok(b)] if cached and cached.bars else []


def _gap_path(symbol: str, timeframe: str, since_ts: float, now_ts: float) -> tuple[list, int]:
    """Kaçan aralığın yol barları: `since`ten sonra AÇILIP `now`dan önce KAPANMIŞ barlar.
    Pozisyon TF'inden ince/eşit önbelleklerden aralığın başını kapsayan, sonra en geç
    biten, sonra en ince olan seçilir. Yok → ([], 0)."""
    tf_sn = _TF_SECONDS.get(timeframe)
    best: tuple[tuple, list, int] | None = None
    for ptf in _GAP_PATH_TFS:
        p_sn = _TF_SECONDS[ptf]
        if tf_sn is None or p_sn > tf_sn:
            break
        bars = _cached_bars(symbol, ptf)
        win = [b for b in bars if _bar_ts(b) >= since_ts and _bar_ts(b) + p_sn <= now_ts]
        if not win:
            continue
        key = (_bar_ts(bars[0]) <= since_ts, _bar_ts(win[-1]) + p_sn, -p_sn)
        if best is None or key > best[0]:
            best = (key, win, p_sn)
    return (best[1], best[2]) if best else ([], 0)


def replay_gap_bars(
    pos: Position, path: list, path_sec: int, tf_bars: list, *, since_ts: float,
    disaster_mult: float,
) -> tuple[str, float, float, bool] | None:
    """Kaçan yol barlarını canlı tick sırasıyla oynat → (neden, dolum, zaman_ts, acil_fren)
    veya None. Bar içi yol: yükselen bar O→L→H→C, düşen O→H→L→C (4h tezgâhında
    gerçek çıkışlarla sınandı). Her noktada canlı sıra: acil fren → SL → TP → trailing;
    SL kapanış-bazlıdır (TF barı kapanınca, dolum kapanışta), TF barı yoksa canlıdaki
    gibi fitil. Süre stopu bar sınırında. Dolum seviyede; bar seviyenin ötesinde
    açıldıysa açılışta. Ağ/disk yok; pozisyonun trailing, MAE/MFE, current_price ve
    marked_at alanlarını canlı tick'in yapacağı gibi ilerletir."""
    long = pos.side == "long"
    tf_sn = _TF_SECONDS.get(pos.timeframe, 0)

    def _iso(s: str | None) -> float | None:
        try:
            d = datetime.fromisoformat(str(s))
        except (TypeError, ValueError):
            return None
        return (d if d.tzinfo else d.replace(tzinfo=UTC)).timestamp()

    opened_ts = _iso(pos.opened_at) or since_ts
    due_ts = _iso(pos.valid_until) if pos.valid_until else None
    # Canlı `_last_closed_close` kuralı: açılıştan sonra kapanmış, en çok 2 TF eski
    # son TF kapanışı varsa SL ona bakar; yoksa fitil stopu.
    closes = sorted(
        (_bar_ts(b) + tf_sn, float(b.close)) for b in tf_bars
        if tf_sn and _bar_ok(b) and _bar_ts(b) + tf_sn > opened_ts
    )
    lvl = _disaster_level(pos, disaster_mult)

    def beyond(p: float, level: float | None, adverse: bool) -> bool:
        if level is None:
            return False
        return (p <= level if long else p >= level) if adverse else (p >= level if long else p <= level)

    last = pos.current_price
    ci = 0
    latest: tuple[float, float] | None = None
    for b in path:
        t0 = _bar_ts(b)
        while ci < len(closes) and closes[ci][0] <= t0:  # TF kapanışları bar sınırında görülür
            latest = closes[ci]
            ci += 1
        sl_trig = latest[1] if latest is not None and t0 - latest[0] <= 2 * tf_sn else None
        pts = (b.open, b.low, b.high, b.close) if b.close >= b.open else (b.open, b.high, b.low, b.close)
        for n, p in enumerate(pts):
            p = float(p)
            if not price_sanity.tick_price_usable(pos.symbol, p, last):
                continue
            last = p
            opening = n == 0
            at = t0 if opening else t0 + path_sec
            _update_excursions(pos, p)
            if beyond(p, lvl, True):
                return "SL_HIT", p if opening else float(lvl), at, True
            if sl_trig is not None:
                if beyond(sl_trig, pos.sl, True):
                    return "SL_HIT", sl_trig, at, False
            elif beyond(p, pos.sl, True):
                return "SL_HIT", p if opening else float(pos.sl), at, False
            if beyond(p, pos.tp, False):
                return "TP_HIT", p if opening else float(pos.tp), at, False
            if _trailing_breached(pos, p):
                d = float(pos.trail_distance_pct or 0.0)
                level = pos.trail_peak * (1 - d) if long else pos.trail_peak * (1 + d)
                return "TRAILING_STOP_EXIT", p if opening else level, at, False
            if opening and due_ts is not None and t0 >= due_ts:
                return "TIME_STOP_EXIT", p, t0, False
        pos.current_price = last
        pos.marked_at = datetime.fromtimestamp(t0 + path_sec, UTC).isoformat()
    return None


def _replay_gap(state: PaperState, pos: Position, now: datetime) -> Trade | None:
    """Kesinti sonrası ilk tick: kaçan barları oynat; çıkış olduysa o bar zamanıyla kapat."""
    if not pos.marked_at:
        return None
    try:
        _m = datetime.fromisoformat(pos.marked_at)
        since_ts = (_m if _m.tzinfo else _m.replace(tzinfo=UTC)).timestamp()
    except ValueError:
        return None
    now_ts = (now if now.tzinfo else now.replace(tzinfo=UTC)).timestamp()
    if now_ts - since_ts < _TF_SECONDS[_GAP_PATH_TFS[0]]:
        return None  # en ince bar bile sığmaz → önbellek okunmaz (normal 30 sn tick)
    path, path_sec = _gap_path(pos.symbol, pos.timeframe, since_ts, now_ts)
    if not path:
        return None
    since_iso = pos.marked_at
    hit = replay_gap_bars(
        pos, path, path_sec, _cached_bars(pos.symbol, pos.timeframe),
        since_ts=since_ts, disaster_mult=_disaster_stop_mult(),
    )
    audit.record(
        "GAP_REPLAY", position_id=pos.id, symbol=pos.symbol, timeframe=pos.timeframe,
        side=pos.side, reason=f"exit:{hit[0]}" if hit else "no_exit", since=since_iso,
        bars=len(path), path_seconds=path_sec,
        until=datetime.fromtimestamp(_bar_ts(path[-1]) + path_sec, UTC).isoformat(),
    )
    if hit is None:
        return None
    reason, fill, at_ts, disaster = hit
    if disaster:
        audit.record(
            "DISASTER_STOP", position_id=pos.id, symbol=pos.symbol,
            timeframe=pos.timeframe, reason="disaster_stop", price_used=fill,
        )
    return close_position(
        state, pos, exit_price=fill, reason=reason,
        closed_at=datetime.fromtimestamp(at_ts, UTC).isoformat(),
    )


def tick(
    state: PaperState,
    prices: dict[str, float],
    now: datetime | None = None,
    *,
    open_gate: Callable[[PaperState], str | None] | None = None,
) -> list[Trade]:
    """Pozisyon fiyatlarını günceller; SL/TP'ye değen veya time-stop'u
    dolan pozisyonları kapatır.

    T2 — time-stop (TIME_STOP_EXIT) için de güncel fiyat şarttır; fiyatı
    olmayan pozisyon kapatılmaz (mock fiyat yok — DATA_POLICY), sonraki
    tick'te tekrar denenir.
    """
    now = now or datetime.now(UTC)
    # Önce bekleyen limit/stop emirleri tetikle (yeni pozisyonlar aynı tick'te yönetilir).
    trigger_pending_orders(state, prices, now, open_gate=open_gate)
    closed: list[Trade] = []
    for pos in list(state.open_positions):
        # P1 — bozuk pozisyon → ERROR_STATE; kapatma denenmez (fake fiyat YOK).
        if not _valid_position(pos):
            # A zero-sized position has no financial exposure and cannot produce
            # a meaningful price-based close.  Older sizing paths could leave
            # one in the open book; keeping it there permanently made the
            # dashboard report phantom positions and blocked the position cap.
            # Retire only this deterministic, non-financial corruption case.
            # Invalid prices/sides remain quarantined in ERROR_STATE so we never
            # invent a fill price or silently alter an actual position.
            try:
                zero_size = pos.size_usd is not None and float(pos.size_usd) <= 0
            except (TypeError, ValueError):
                zero_size = False
            if zero_size and pos.entry_price is not None and pos.entry_price > 0 and pos.side in ("long", "short"):
                audit.record(
                    "STATE_REPAIRED",
                    position_id=pos.id,
                    symbol=pos.symbol,
                    timeframe=pos.timeframe,
                    side=pos.side,
                    reason="retired_zero_size_position",
                    size=0.0,
                    pnl=0.0,
                    lifecycle_status="FORCE_CLOSED",
                )
                state.open_positions = [p for p in state.open_positions if p.id != pos.id]
                continue
            if pos.lifecycle_status != "ERROR_STATE":
                _set_status(pos, "ERROR_STATE")
                audit.record(
                    "ERROR", position_id=pos.id, symbol=pos.symbol,
                    timeframe=pos.timeframe, reason="invalid_position_fields",
                )
            continue
        # Kesinti telafisi: son yönetimden bu yana tamamen kapanmış bar varsa önce onlar.
        replayed = _replay_gap(state, pos, now)
        if replayed is not None:
            closed.append(replayed)
            continue
        due = _time_stop_due(pos, now)
        pos.time_stop_expired = due
        price = prices.get(pos.symbol)
        # Price sanity: a contaminated tick (out of bounds AND a large jump vs the
        # last price) is treated as "no usable price" — never close/manage on
        # garbage. The next in-range tick resumes normal handling.
        if price is not None and not price_sanity.tick_price_usable(
            pos.symbol, price, pos.current_price
        ):
            price = None
        if price is None or price <= 0:
            # Fiyat yok: time-stop dolduysa EXPIRED_PENDING_PRICE — fake fiyatla
            # kapatma YOK (DATA_POLICY). Geçişte bir kez audit (spam yok).
            if due and pos.lifecycle_status != "EXPIRED_PENDING_PRICE":
                _set_status(pos, "EXPIRED_PENDING_PRICE", "TIME_STOP_EXIT")
                audit.record(
                    "TIME_STOP_EXPIRED", position_id=pos.id, symbol=pos.symbol,
                    timeframe=pos.timeframe, reason="no_price_exit_pending",
                )
                audit.record(
                    "EXIT_PENDING", position_id=pos.id, symbol=pos.symbol,
                    timeframe=pos.timeframe, reason="TIME_STOP_EXIT",
                )
            continue
        pos.current_price = price
        pos.marked_at = now.isoformat()
        _update_excursions(pos, price)
        # Kapanış-bazlı SL: SL tetiği tick yerine son KAPANMIŞ bar kapanışı
        # (fitil-avı bağışık). Kapanış yoksa None → fitil davranışı (güvenli
        # fallback). TP her zaman tick `price` ile (kâr al fitille; owner kuralı
        # yalnız STOP).
        sl_trig = _last_closed_close(pos.symbol, pos.timeframe, now, pos.opened_at)
        # H2 — acil fren: bar kapanışı beklenirken fiyat (fitil) açılış riskinin
        # `disaster_mult` katına ulaşırsa beklemeden çık.
        lvl = _disaster_level(pos, _disaster_stop_mult())
        if lvl is not None and (
            (pos.side == "long" and price <= lvl) or (pos.side == "short" and price >= lvl)
        ):
            audit.record(
                "DISASTER_STOP", position_id=pos.id, symbol=pos.symbol,
                timeframe=pos.timeframe, reason="disaster_stop", price_used=price,
            )
            closed.append(close_position(state, pos, exit_price=price, reason="SL_HIT"))
            continue
        # SL/TP kontrol — formalized fill simulation (fill at observed tick price).
        fill = execution_sim.simulate_exit_fill(
            side=pos.side, entry_price=pos.entry_price, sl=pos.sl, tp=pos.tp,
            size_usd=pos.size_usd, price=price, sl_trigger_price=sl_trig,
        )
        if fill is not None:
            closed.append(
                close_position(state, pos, exit_price=fill.fill_price, reason=fill.reason)
            )
            continue
        # Trailing stop — SL/TP değmediyse kâr-koruma çıkışı (kademe trail_distance'ı).
        if _trailing_breached(pos, price):
            closed.append(
                close_position(state, pos, exit_price=price, reason="TRAILING_STOP_EXIT")
            )
            continue
        if due:
            # Fiyat geldi → bekleyen time-stop'u şimdi kapat (EXPIRED→CLOSED).
            closed.append(
                close_position(state, pos, exit_price=price, reason="TIME_STOP_EXIT")
            )
            continue
        # Normal aktif — bekleyen exit varsa temizle (OPEN'a dön).
        if pos.lifecycle_status != "OPEN":
            _set_status(pos, "OPEN")
    return closed


def flatten_all(
    state: PaperState, prices: dict[str, float], *, reason: str = "KILL_SWITCH_EXIT"
) -> list[Trade]:
    """G5 — KILL_SWITCH halt: tüm açık pozisyonları kapat (KILL_SWITCH_EXIT).

    Sadece risk azaltıcı; fiyatı olmayan pozisyon **EXIT_PENDING**'e alınır
    (mock fiyat uydurulmaz — DATA_POLICY), bir sonraki tick'te tekrar denenir.
    """
    closed: list[Trade] = []
    for pos in list(state.open_positions):
        price = prices.get(pos.symbol)
        # Don't realize PnL at a contaminated price even under KILL_SWITCH — hold
        # to EXIT_PENDING and retry on the next in-range tick.
        if price is not None and not price_sanity.tick_price_usable(
            pos.symbol, price, pos.current_price
        ):
            price = None
        if price is None or price <= 0:
            if pos.lifecycle_status != "EXIT_PENDING":
                _set_status(pos, "EXIT_PENDING", reason)
                audit.record(
                    "EXIT_PENDING", position_id=pos.id, symbol=pos.symbol,
                    timeframe=pos.timeframe, reason=reason,
                )
            continue
        _update_excursions(pos, price)
        closed.append(close_position(state, pos, exit_price=price, reason=reason))
    return closed

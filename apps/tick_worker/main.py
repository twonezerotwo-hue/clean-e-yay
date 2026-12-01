"""Tick worker — 30sn döngü.

Çalıştırma:
    python -m apps.tick_worker.main
veya:
    python apps/tick_worker/main.py

API ile aynı state.json dosyasını paylaşır; HTTP'ye ihtiyacı yok.
"""
from __future__ import annotations

import asyncio
import atexit
import ctypes
import logging
import os
import signal
import time
import uuid
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

# API and workers must resolve the same provider credentials.  This call is
# before provider imports/first use and never overrides explicit shell env.
from packages.ops.env import load_repo_dotenv

load_repo_dotenv(skip_pytest=True)

# httpx üzerinden API'yi çağırmak yerine paketleri doğrudan çağırıyoruz —
# böylece worker API'ye bağımlı değil.
# Provider imports intentionally follow dotenv loading so credentials are
# available during module initialization.
# ruff: noqa: E402
from packages.agent.brief_id import build_brief_id
from packages.causal.engine import build_shadow
from packages.data import snapshot_store
from packages.data.ingestion.pipeline import build_snapshot, publish_tick_snapshot
from packages.data.ingestion.pipeline import last_snapshot_parts as pipeline_parts
from packages.data.provenance import data_provenance
from packages.data.registry import assets as asset_registry
from packages.decision import (
    agent_pipeline,
    conflict_gate,
    final_gate,
    shadow,
    shadow_activation,
    tick_artifact,
)
from packages.decision.cockpit import (
    finalize_matrix_view,
)
from packages.decision.engine import decide_matrix, matrix_view
from packages.learning import (
    calibration_audit,
    event_outcomes,
    missed_opportunity,
    tf_calibration,
    tf_weight_trainer,
)
from packages.notifications import append_many
from packages.notifications import detector as notif_detector
from packages.ops import heartbeat
from packages.paper import manual_queue, news_setup, ticket
from packages.paper import state as paper_state
from packages.paper.lifecycle import _ensure_daily_anchor, attempt_open, flatten_all
from packages.paper.lifecycle import tick as price_tick
from packages.paper.manual_order import risk_block as manual_risk_block
from packages.paper.recheck import compute_rechecks
from packages.paper.signal_identity import build_signal_id
from packages.risk import halt as halt_store
from packages.risk.engine import risk_input_from_state
from packages.world_state.engine import build as build_world_state

WORKER_NAME = "tick_worker"
LOCK_PATH = Path(os.environ.get("TICK_WORKER_LOCK_PATH", "data/runtime/tick_worker.lock"))
_LOCK_FD: int | None = None

# T1 — tick'ler arası gözlem diff'i (yeni-ticket / recheck-değişimi / risk-gate /
# DQS-düşüşü bildirimleri). Eski API tick motorundan taşındı; süreç ömrü yeter,
# restart'ta sıfırlanması bildirim kaçırtmaz (ilk tick yeni baseline kurar).
_PREV_STATE: dict = {"ticket_ids": set(), "verdicts": {}, "risk_action": None, "dqs": None}


def _utc_iso() -> str:
    return datetime.now(UTC).isoformat()


def _model_json(value):
    """Serialize existing provider models for the canonical snapshot store."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _model_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_model_json(item) for item in value]
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if hasattr(value, "dict"):
        return value.dict()
    return asdict(value) if hasattr(value, "__dataclass_fields__") else value


def _causal_reconstruction_payload(snap) -> dict:
    """Persist raw as-of inputs in snapshot_store for later replay.

    This is additive to the existing full snapshot store; the compact
    World-State archive keeps references only and does not duplicate payloads.
    """
    return {
        "causal_reconstruction_schema_version": 2,
        "snapshot_id": snap.snapshot_id,
        "generated_at": snap.generated_at.isoformat(),
        "prices": [_model_json(item) for item in snap.prices],
        "technicals": {key: _model_json(value) for key, value in snap.technicals.items()},
        "technicals_by_tf": _model_json(snap.technicals_by_tf) if snap.technicals_by_tf else None,
        "headlines": [_model_json(item) for item in snap.headlines],
        "catalysts": [_model_json(item) for item in snap.catalysts],
        "rotation": _model_json(snap.rotation),
        "quality": _model_json(snap.quality),
        "warnings": list(snap.warnings),
        "provider_status": snap.provider_status or {},
        "flow_observations": list(snap.flow_observations or []),
        "derivatives": _model_json(getattr(snap, "derivatives", {})),
        "volatility": _model_json(getattr(snap, "volatility", {})),
        "options": _model_json(getattr(snap, "options", {})),
        "catalyst_impacts": _model_json(getattr(snap, "catalyst_impacts", [])),
        # Giriş kalitesi v2 (mode != off): tekrar oynatma aynı bağlamla karar üretebilsin.
        # Kapalıyken anahtar HİÇ yazılmaz (payload bayt-aynı).
        **({"entry_contexts": snap.entry_contexts} if getattr(snap, "entry_contexts", None) else {}),
        "market_data_as_of": snap.market_data_as_of,
        "events_available_as_of": snap.events_available_as_of,
        "statements_available_as_of": snap.statements_available_as_of,
        "macro_available_as_of": snap.macro_available_as_of,
        "expectations_as_of": snap.expectations_as_of,
        "flow_available_as_of": snap.flow_available_as_of,
        "ingested_at": snap.ingested_at,
        "provenance_domains": _model_json(getattr(snap, "provenance_domains", {})),
    }


# S1-4 — gözlemsel/opsiyonel sağlayıcılar: karar yolunda zorunlu olmayan
# kaynakların erişim sorunu worker'ı DEGRADED yapmaz. DQS ve teknik veri
# kapıları yine kendi tazelik/doğrulama kurallarıyla çalışır; kaynak adı
# heartbeat degraded_reasons'ta ve system-health görünümünde kalır.
OPTIONAL_PROVIDERS = frozenset({
    "options_deribit",
    "macro_bls",
    "ohlcv_coingecko",
    "calendar_web",  # herkese açık beklenti takvimi: doğrulanmamış gözlem kaynağı
})


def _degraded_providers(snap) -> tuple[list[str], list[str]]:
    """(kritik, opsiyonel) arızalı sağlayıcı adları."""
    critical: list[str] = []
    optional: list[str] = []
    for name, info in (getattr(snap, "provider_status", None) or {}).items():
        raw = info.get("status") if isinstance(info, dict) else info
        if str(raw or "").lower() in {"degraded", "down"}:
            (optional if name in OPTIONAL_PROVIDERS else critical).append(name)
    return sorted(critical), sorted(optional)


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        # A PID can be reused after a worker dies.  The previous check only
        # asked Windows whether the number existed, so a reused PID belonging
        # to an unrelated process could freeze the tick loop forever.  Verify
        # that the live process is still a Python worker before honouring the
        # lock.  This remains compatible with the unit-test's live Python PID.
        access = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION
        handle = ctypes.windll.kernel32.OpenProcess(access, False, pid)
        if handle:
            try:
                size = ctypes.c_ulong(32768)
                buffer = ctypes.create_unicode_buffer(size.value)
                query = ctypes.windll.kernel32.QueryFullProcessImageNameW
                query.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulong)]
                query.restype = ctypes.c_bool
                if query(handle, 0, buffer, ctypes.byref(size)):
                    executable = os.path.basename(buffer.value).casefold()
                    if executable not in {"python.exe", "pythonw.exe"}:
                        return False
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
            return True
        return False
    try:
        os.kill(pid, 0)
    except (OSError, SystemError):
        return False
    return True


def _release_single_instance() -> None:
    global _LOCK_FD
    if _LOCK_FD is not None:
        try:
            os.close(_LOCK_FD)
        except OSError:
            pass
        _LOCK_FD = None
    try:
        raw = LOCK_PATH.read_text(encoding="utf-8").strip()
        if raw.split("|", 1)[0] == str(os.getpid()):
            LOCK_PATH.unlink(missing_ok=True)
    except OSError:
        pass


def _acquire_single_instance() -> None:
    """Prevent parallel tick workers from writing divergent paper state."""
    if os.environ.get("TICK_WORKER_DISABLE_LOCK", "").strip().lower() in {"1", "true", "yes"}:
        return
    global _LOCK_FD
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    while True:
        try:
            _LOCK_FD = os.open(str(LOCK_PATH), os.O_CREAT | os.O_EXCL | os.O_RDWR)
            os.write(_LOCK_FD, f"{os.getpid()}|{_utc_iso()}".encode())
            atexit.register(_release_single_instance)
            return
        except FileExistsError:
            try:
                raw = LOCK_PATH.read_text(encoding="utf-8").strip()
                pid = int(raw.split("|", 1)[0] or "0")
            except (OSError, ValueError):
                pid = 0
            if _pid_alive(pid):
                raise RuntimeError(f"tick_worker already running pid={pid}") from None
            try:
                LOCK_PATH.unlink(missing_ok=True)
            except OSError as exc:
                raise RuntimeError(f"stale tick_worker lock cannot be removed: {LOCK_PATH}") from exc


def _snapshot_record(
    snap,
    view: dict,
    risk,
    ps,
    *,
    world_state=None,
    causal_evidence=None,
) -> dict:
    """R1 — disk snapshot store payload'u (gerçek state; sahte backtest yok)."""
    canonical_evidence = {
        "snapshot_id": snap.snapshot_id,
        "world_state": world_state.to_dict() if world_state is not None else None,
        "causal": causal_evidence.to_dict() if causal_evidence is not None else None,
    }
    return {
        "schema_version": snapshot_store.SCHEMA_VERSION,
        "snapshot_id": snap.snapshot_id,
        "generated_at": snap.generated_at.isoformat(),
        "mode": data_provenance(snap),
        "dqs": {"score": snap.quality.score, "status": snap.quality.status},
        "provider_status": snap.provider_status or {},
        "data_snapshot": {
            "prices": [
                {
                    "symbol": q.symbol,
                    "price": q.price,
                    "verified": q.verified,
                    "status": getattr(q, "status", None),
                }
                for q in snap.prices
            ],
            "warnings": list(snap.warnings)[:8],
        },
        "causal_reconstruction": _causal_reconstruction_payload(snap),
        # Canonical evidence is persisted beside (not instead of) the legacy
        # reconstruction payload so replay consumers can read one as-of world
        # and causal context without rebuilding a different tick.
        "canonical_evidence": canonical_evidence,
        "decision_matrix": view,
        "risk_state": {
            "action": risk.action,
            "reason": risk.reason,
            "evidence": list(risk.evidence),
        },
        "paper_state_summary": {
            "equity_usd": round(ps.equity_usd, 2),
            "peak_equity_usd": round(ps.peak_equity_usd, 2),
            "daily_pnl_usd": round(ps.daily_pnl_usd, 2),
            "realized_pnl_usd": round(ps.realized_pnl_usd, 2),
            # F2-1 — MTM salt-gözlem: açık pozisyonların mark-to-market toplamı.
            # RiskGate hâlâ realized equity görür; bu alanlar bant gözlemi içindir.
            "unrealized_pnl_usd": round(ps.unrealized_pnl_usd, 2),
            "mtm_equity_usd": round(ps.mtm_equity_usd, 2),
            "open_position_count": len(ps.open_positions),
            "open_positions": [
                {
                    "symbol": p.symbol,
                    "side": p.side,
                    "timeframe": getattr(p, "timeframe", "1d"),
                    "size_usd": round(p.size_usd, 2),
                }
                for p in ps.open_positions
            ],
        },
    }

log = logging.getLogger("tick_worker")

INTERVAL = int(os.environ.get("TICK_INTERVAL_SEC", "30"))
_STOP = asyncio.Event()


def _log_stage_timings(
    t0: float, t_snap: float, t_decide: float, t_commit: float, t_end: float
) -> None:
    """B5 — tick aşama süreleri (hiç ölçülmüyordu; hangi fazın zaman yediği
    görünsün). SALT-GÖZLEM: yalnız log — karar/zamanlamayı etkilemez."""
    log.info(
        "tick aşama süreleri: snapshot=%.1fs karar=%.1fs paper=%.1fs gözlem=%.1fs toplam=%.1fs",
        t_snap - t0, t_decide - t_snap, t_commit - t_decide, t_end - t_commit, t_end - t0,
    )


def _install_signals() -> None:
    # When embedded in another process (e.g. FastAPI lifespan), the host owns
    # signals. Set TICK_SKIP_SIGNAL_HANDLERS=1 to opt out cleanly.
    if os.environ.get("TICK_SKIP_SIGNAL_HANDLERS", "").strip() in {"1", "true", "yes"}:
        return
    loop = asyncio.get_event_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _STOP.set)
        except NotImplementedError:
            pass


def _closed_event(cls) -> tuple[str, dict]:
    """sv_stream: kapanan işlem için SSE olayı (UI ve sesli uyarı dinleyebilir)."""
    return ("position.closed", {
        "id": cls.id, "symbol": cls.symbol, "side": cls.side, "timeframe": cls.timeframe,
        "pnl_usd": round(float(cls.pnl_usd), 2), "reason": cls.close_reason})


def _features_from_store(snap):
    """dp_features: özellikleri depoya yaz ve kararın görüntüsünü depodan kur.
    Hata → görüntü aynen (karar durmaz), durum ``fallback``."""
    try:
        from packages.data import features as feature_store

        out, status = feature_store.decision_snapshot(snap)
        if status.get("changed"):
            log.warning("feature store: %s cell(s) differ from snapshot", status["changed"])
        return out, status
    except Exception as exc:
        log.warning("feature store read failed, deciding on snapshot: %s", exc)
        return snap, {"mode": "fallback", "error": type(exc).__name__}


async def run_once() -> None:
    # O1 — her cycle heartbeat: başta RUNNING, sonda OK/DEGRADED; istisnada FAILED.
    # Worker ASLA gerçek emir üretmez; heartbeat yalnızca gözlemler.
    run_id = uuid.uuid4().hex[:12]
    started_at = _utc_iso()
    t0 = time.monotonic()
    heartbeat.record(WORKER_NAME, status="RUNNING", run_id=run_id, started_at=started_at)
    decisions_generated = 0
    paper_actions = 0
    stream_events: list[tuple[str, dict]] = []   # sv_stream: pozisyon açılış/kapanış olayları
    snapshots_written = 0
    # Her tick'te taze okunur — kullanıcı runtime'da custom trade asset
    # eklerse bir sonraki cycle'da otomatik dahil olur (process restart gerekmez).
    MATRIX_SYMBOLS = asset_registry.trade_symbols()
    txn = None  # T3 — istisna yolunda abort için görünür olmalı
    try:
        snap = build_snapshot()
        # dp_features: kararın özellikleri depodan — önce yazılır, sonra geri okunur
        # (revizyonlu; owner şartı karar bayt-aynı). Depo düşerse görüntü aynen sürer.
        snap, feature_status = _features_from_store(snap)
        publish_tick_snapshot(snap)  # ekran/YZ aynı anı okur (aynı süreç)
        t_snap = time.monotonic()  # B5 — aşama süresi görünürlüğü
        # Canonical pre-decision world context.  World/news evidence is built
        # from the same immutable snapshot before the paper route is entered;
        # the causal fusion below still consumes the current tick's technical
        # decisions because its technical-confirmation field is decision-aware.
        # This removes the old one-tick lag without creating a second snapshot
        # or a second decision engine.
        news_world = build_world_state(snap)
        tick_artifact.publish_world(snap, news_world)  # ekran aynı dünya durumunu okur
        # T3 — defter mutasyon bölümü (oku→kapat/aç→yaz) süreçler-arası kilit
        # altında: API'nin owner mutasyonlarıyla yarışta kayıt kaybolmaz.
        # Snapshot (ağ) kilitten ÖNCE alınır; commit ilk save noktasında.
        txn = paper_state.begin("tick")
        ps = txn.state
        # Gün dönümünü risk değerlendirmesinden önce uygula; eski günün PnL'i
        # yeni günün açılışlarını kilitlememeli ve dashboard'a da sıfır olarak
        # yansımalıdır.
        _ensure_daily_anchor(ps)
        prices = {q.symbol: q.price for q in snap.prices if q.price is not None}
        verified_flags = {q.symbol: q.verified for q in snap.prices}
        # D3 — bekleyen emir dolumu da açılış kapısından geçer (owner emri gibi).
        closed = price_tick(ps, prices, open_gate=lambda st: manual_risk_block(st, snap))
        for cls in closed:
            log.info("close: %s %s pnl=%.2f reason=%s", cls.symbol, cls.side, cls.pnl_usd, cls.close_reason)
            stream_events.append(_closed_event(cls))

        risk_in = risk_input_from_state(ps, snap.quality.score)

        # G5 — halt durumunu oku/persist et; KILL_SWITCH halt → flatten,
        # yeni trade açma (risk engine halt'i KILL_SWITCH/RISK_REDUCE'a çevirir).
        halts = halt_store.sync(risk_in)
        if any(h.level == "KILL_SWITCH" for h in halts):
            for cls in flatten_all(ps, prices):
                log.info(
                    "halt flatten: %s %s pnl=%.2f reason=%s",
                    cls.symbol, cls.side, cls.pnl_usd, cls.close_reason,
                )
                stream_events.append(_closed_event(cls))
            risk_in = risk_input_from_state(ps, snap.quality.score)
        if halts:
            log.warning("active halts: %s", [h.type for h in halts])

        # T2 — (symbol, timeframe) karar uzayı; fingerprint TF segmenti taşır,
        # 1w decide_matrix içinde paper_execution=false ile hold'a düşer.
        _regime, _risk, decisions = decide_matrix(
            MATRIX_SYMBOLS,
            snap,
            risk_in,
            open_positions=ps.open_positions,
            persist_regime=True,  # H10 — rejim hafızasının tek yazarı tick
        )
        # Okuma yüzeyleri (cockpit, matris, brifing, YZ) aynı snapshot için bu
        # kararı kullanır; kararı yeniden hesaplamazlar.
        tick_artifact.publish(snap, MATRIX_SYMBOLS, regime=_regime, risk=_risk, decisions=decisions)
        decisions_generated = len(decisions)
        t_decide = time.monotonic()  # B5 — aşama süresi görünürlüğü
        now = datetime.now(UTC)
        causal_evidence = None

        # Canonical news/causal preparation belongs before the execution route.
        # The previous order committed the paper book first and refreshed this
        # queue afterwards, so a fresh event could only support a position on
        # the next tick.  Keep the same RiskGate/attempt_open path, but arm the
        # current snapshot inside the existing transaction first.
        try:
            news_legacy = {
                f"{d.symbol}|{d.timeframe}": {
                    "score": d.consensus.score,
                    "direction": d.consensus.direction,
                    "timeframe": d.timeframe,
                }
                for d in decisions
            }
            news_shadow = build_shadow(
                news_world,
                MATRIX_SYMBOLS,
                technicals=snap.technicals_by_tf or snap.technicals,
                prices={quote.symbol: quote for quote in snap.prices},
                volatility=snap.volatility,
                legacy_scores=news_legacy,
            )
            causal_evidence = news_shadow
            news_setup.sync(
                ps,
                causal_shadow=news_shadow.to_dict(),
                world_state=news_world.to_dict(),
                prices=prices,
                decisions=decisions,
                risk_action=_risk.action,
                snapshot_id=snap.snapshot_id,
                now=now,
            )
        except Exception:
            # News preparation is restrictive context, never a reason to take
            # the worker down.  RiskGate and technical readiness remain the
            # final authorities if the optional evidence path is unavailable.
            log.exception("news prepared setup refresh failed before execution (tick devam ediyor)")

        # Recheck state is prepared before the opening pass. Ticket and
        # notification state is deliberately emitted *after* attempt_open;
        # otherwise a signal could be audible while RiskGate/session/duplicate
        # checks rejected the corresponding paper position.
        try:
            rechecks = compute_rechecks(ps.open_positions, decisions)
            ps.last_rechecks = [r.to_dict() for r in rechecks]
            ps.last_recheck_at = now.isoformat()
        except Exception:
            log.exception("recheck yüzeyi üretimi başarısız — tick devam ediyor")

        # Olay-sonrası takip (salt-gözlem): takvim olayı açıklanınca sonucu
        # başlıklardan çıkarır, beklenen vs gerçekleşen asset tepkisini ölçer,
        # bildirim üretir. Karar zincirine ve event-risk kapısına dokunmaz.
        try:
            event_notifs = event_outcomes.track(prices=prices, headlines=snap.headlines, now=now)
            if event_notifs:
                append_many(event_notifs)
        except Exception:
            log.exception("olay-sonrası takip başarısız — tick devam ediyor")

        # Faz 8 — Conflict Gate: eski sistemin önerisini yeni Conflict Resolver'ın
        # verdict'iyle, trade_profile bazlı kademeli sıkılıkla süzer. enabled=false
        # (varsayılan) ise hiçbir şey hesaplanmaz, davranış değişmez (fail-open).
        gate_cfg = conflict_gate.load_config()
        conflict_by_symbol: dict[str, dict] = {}
        conflict_precompute_failed = False
        if gate_cfg.enabled:
            try:
                gate_views = agent_pipeline.build_agent_matrix(MATRIX_SYMBOLS, risk_action=_risk.action)
                for gv in gate_views:
                    gv_symbol = getattr(gv, "symbol", None)
                    if gv_symbol:
                        conflict_by_symbol[gv_symbol] = shadow.evaluate_symbol(
                            gv, fingerprint=None, risk_action=_risk.action, dqs_status=snap.quality.status
                        )
            except Exception:
                # K3 (29 Kasım 2026): hata turunda kapı kapalı geçer — sert kapılı
                # profillerde yeni açılış yok; sebep heartbeat'te (DEGRADED).
                log.exception("conflict gate precompute failed — bu tur sert kapılı profillerde açılış yok")
                conflict_by_symbol = conflict_gate.fail_closed_verdicts(MATRIX_SYMBOLS)
                conflict_precompute_failed = True

        # Keep the ticket linked while the same signal is already open; a
        # duplicate-open rejection must not make the position's ticket vanish.
        opened_by_signal: dict[str, str] = {
            str(getattr(pos, "signal_id", "")): pos.id
            for pos in ps.open_positions
            if getattr(pos, "signal_id", None)
        }
        opened_cells: set[tuple[str, str]] = set()  # bu turda pozisyon açılan hücreler
        # Bu turda açılışı tetikleyen haber eşleşmeleri (sembol, TF, yön) → kart aynı teyitle kurulur.
        activated_news: dict[tuple[str, str, str], dict] = {}
        # Son kapı tek yerde (packages.decision.final_gate): yürütmeye hazır →
        # teknik veri → teknik teyit → haber etkisi → seans/conflict gate rotası.
        # Sonuçlar yayınlanır; ekran aynı kapı sonucunu gösterir.
        final_results: dict[tuple[str, str], final_gate.FinalGate] = {}
        # kh_portfolio: aynı turdaki adaylar risk başına EV'ye göre denenir (kapasite
        # dolarken en iyi aday önce); karar ve kapılar aynı, yalnız deneme sırası.
        from packages.decision import portfolio as _portfolio

        for d in _portfolio.open_order(decisions):
            fg = final_gate.evaluate(
                d,
                snap=snap,
                setups=ps.news_prepared_setups,
                prices=prices,
                verified_flags=verified_flags,
                now=now,
                regime=_regime,
                gate_cfg=gate_cfg,
                conflict_by_symbol=conflict_by_symbol,
            )
            final_results[(d.symbol, d.timeframe)] = fg
            if fg.blocker == "no_candidate":
                continue
            if fg.blocker == "execution_gate":
                log.info(
                    "execution hold: %s %s %s state=%s ev=%s blocked_by=%s",
                    d.symbol, d.timeframe, d.action,
                    fg.detail.get("execution_state"), d.expected_value, d.blocked_by,
                )
                continue
            if fg.blocker == "technical_data":
                log.info(
                    "technical data hold: %s %s %s — technical cell degraded or stale",
                    d.symbol, d.timeframe, d.action,
                )
                continue
            if fg.blocker == "technical_confirmation":
                log.info(
                    "technical confirmation hold: %s %s %s — %s",
                    d.symbol, d.timeframe, d.action, fg.reason,
                )
                continue
            if fg.blocker == "macro_confluence":
                log.info(
                    "macro confluence hold: %s %s %s — %s",
                    d.symbol, d.timeframe, d.action, fg.reason,
                )
                continue
            # Haber/dünya kurulumunun rolü (owner kararı 2026-10-30: conflict_reduce —
            # haber yoksa nötr, TERS yönlü kurulum boyutu küçültür, aynı yönlü eşleşme
            # yalnız kanıt kimliği). Yalnız kısıtlar; büyütmez.
            news_effect = fg.news_effect or {}
            news_match = news_effect.get("match")
            news_size = float(news_effect.get("size_multiplier", 1.0))
            if fg.blocker in {"news_confluence", "news_conflict"}:
                log.info("news hold: %s %s %s — %s", d.symbol, d.timeframe, d.action, fg.reason)
                continue
            if news_effect.get("conflict") is not None:
                log.info(
                    "news conflict reduce: %s %s %s — %s", d.symbol, d.timeframe, d.action, news_effect["reason"],
                )
            if fg.route == "block":  # seans ya da conflict gate
                continue
            routed = fg.gate
            side = fg.side
            news_setup_id = str((news_match or {}).get("setup_id") or "") or None
            news_event_id = str((news_match or {}).get("event_id") or "") or None
            news_evidence_id = str((news_match or {}).get("evidence_id") or "") or None
            signal_id = build_signal_id(
                symbol=d.symbol,
                timeframe=d.timeframe,
                side=side,
                fingerprint=d.fingerprint,
                decision_id=getattr(d, "decision_id", None),
                news_setup_id=news_setup_id,
                news_event_id=news_event_id,
            )
            if routed.route == "manual_ready":
                manual_queue.route_to_manual_ready(
                    ps, symbol=d.symbol, timeframe=d.timeframe, side=side,
                    size_multiplier=d.size_multiplier * routed.effective_multiplier * news_size,
                    requested_price=prices.get(d.symbol),
                    reason=routed.reason if news_effect["conflict"] is None
                    else f"{routed.reason} · {news_effect['reason']}",
                    fingerprint=d.fingerprint,
                    snapshot_id=snap.snapshot_id,
                    signal_id=signal_id,
                    decision_id=getattr(d, "decision_id", None),
                    news_setup_id=news_setup_id,
                    news_event_id=news_event_id,
                    news_evidence_id=news_evidence_id,
                )
                continue
            # P1 — açılış tek yoldan (attempt_open): duplicate/scale-in politikası +
            # fiyat denetimi + audit ortak. Seans çarpanı kısıtlayıcı + attribution.
            # ATR'yi per-TF teknik snapshot'tan çek; lifecycle TF-targets enabled
            # iken bunu compute_tf_targets'a aktarır, değilse görmezden gelir.
            # Tema bütçesi aynı turda açılanları da sayar (karar anında görülmeyen kardeşler).
            theme_full, theme_n, theme_cap = _portfolio.theme_full(d.symbol, side, ps.open_positions)
            if theme_full:
                d.blocked_by.append("theme_budget")
                log.info("theme budget hold: %s %s %s — %s temasında %s/%s", d.symbol, d.timeframe, side,
                         _portfolio.theme_of(d.symbol), theme_n, theme_cap)
                continue
            tf_atr: float | None = None
            tech_by_tf = (snap.technicals_by_tf or {}).get(d.symbol) or {}
            tech = tech_by_tf.get(d.timeframe)
            if tech is not None and tech.atr is not None and tech.atr > 0:
                tf_atr = float(tech.atr)
            pos, open_decision = attempt_open(
                ps,
                symbol=d.symbol,
                side=side,
                entry_price=prices.get(d.symbol),
                size_multiplier=d.size_multiplier * routed.effective_multiplier * news_size,
                timeframe=d.timeframe,
                open_reason=" · ".join(
                    part for part in (
                        d.reason,
                        f"news_confluence:{news_match.get('event_id') or news_match.get('setup_id')}"
                        if news_match else None,
                        news_effect["reason"] if news_effect["conflict"] is not None else None,
                    ) if part
                ),
                snapshot_id=snap.snapshot_id,
                signal_id=signal_id,
                decision_id=getattr(d, "decision_id", None),
                news_setup_id=news_setup_id,
                news_event_id=news_event_id,
                news_evidence_id=news_evidence_id,
                fingerprint=d.fingerprint,
                data_verified=verified_flags.get(d.symbol, False),
                predicted_confidence=d.confidence,
                raw_confidence=d.raw_confidence,
                confidence_source=d.confidence_source,
                # H5 (temizlik) — açılış anındaki DQS + RiskGate kararı. Önceden
                # geçirilmiyordu: decision_log'da 247/247 risk_action_missing.
                open_dqs=snap.quality.score,
                open_risk_action=_risk.action,
                # H6 — kapı atfı.
                open_blocked_by=list(d.blocked_by),
                atr=tf_atr,
                # F1-3 — modül katkı vektörü (score×weight): dominant_module tek-modül
                # attribution'unun ham verisi; kapanışta decision_log'a taşınır.
                module_contributions={
                    m.name: m.contribution for m in d.consensus.modules
                },
                # Tekrar-giriş kilidi YALNIZ otomatik sinyal açılışına (owner manuel
                # açılış / manual_ready onayı muaf).
                apply_reentry_guard=True,
                **routed.session_attribution,
            )
            if pos is not None:
                opened_by_signal[signal_id] = pos.id
                opened_cells.add((d.symbol, d.timeframe))
                paper_actions += 1
                stream_events.append(("position.opened", {
                    "id": pos.id, "symbol": pos.symbol, "side": pos.side, "timeframe": pos.timeframe,
                    "size_usd": round(float(pos.size_usd), 2), "decision_id": pos.decision_id}))
                if news_match:
                    news_setup.mark_activated(ps, news_setup_id, now=now)
                    activated_news[(pos.symbol, pos.timeframe, pos.side)] = dict(news_match)
                log.info(
                    "open: %s %s %s @ %.4f size=%.0f valid_until=%s",
                    pos.symbol, pos.timeframe, pos.side, pos.entry_price, pos.size_usd,
                    pos.valid_until,
                )
                # Observe-only: kalibrasyon sıçramasını + faktörleri ledger'a yaz
                # (karar/sizing değişmez; best-effort, tick'i düşürmez).
                calibration_audit.record_open(
                    d, pos, regime=getattr(_regime, "label", None)
                )
            # Tekrar-giriş kilidi bu açılışı engellediyse logla.
            rg = (open_decision or {}).get("reentry_guard")
            if rg and rg.get("locked"):
                log.info(
                    "reentry_guard BLOK: %s %s %s (armed_by=%s, %s) — açılış engellendi",
                    d.symbol, d.timeframe, side, rg.get("armed_by"), rg.get("reason"),
                )

        tick_artifact.publish_final(snap, final_results)  # ekran aynı kapı sonucunu okur
        # Kalıcı karar kaydı (hedef mimari 4. aşama): değişen hücreler + bu turda
        # pozisyon açılan hücreler (decision_id zinciri) + saatlik tam kopya. Salt
        # kayıt; yazılamazsa tick sürer.
        try:
            from packages.decision import record as decision_record

            decision_record.append(snap, decisions, final_results, now=now,
                                   risk_action=_risk.action, opened=opened_cells)
        except Exception:
            log.exception("karar kaydı yazılamadı (tick devam ediyor)")
        txn.commit()  # T3 — persist the paper mutation before any notification.
        t_commit = time.monotonic()  # B5 — aşama süresi görünürlüğü

        # T1 — one truthful surface: only successfully opened paper positions
        # create active tickets and audible notifications. Rechecks/risk/DQS
        # notifications remain observational and are appended alongside them.
        observer_failed = False
        try:
            seen_ticket_ids = set(_PREV_STATE["ticket_ids"])
            if not seen_ticket_ids:
                seen_ticket_ids = {
                    str(row.get("id"))
                    for row in (ticket.load_last().get("tickets") or [])
                    if row.get("status") == "active" and row.get("id")
                }
            tickets = ticket.build_tickets_from_decisions(
                decisions,
                snap,
                ps,
                only_signal_ids=set(opened_by_signal),
                position_ids_by_signal=opened_by_signal,
                activated_confluence=activated_news,
                brief_id=build_brief_id(
                    getattr(snap, "snapshot_id", None),
                    getattr(ps, "revision", None),
                ),
            )
            ticket_dicts = [t.to_dict() for t in tickets]
            ticket.save_last(ticket_dicts)
            notifs = []
            notifs += notif_detector.detect_new_tickets(seen_ticket_ids, ticket_dicts)
            notifs += notif_detector.detect_expiring_tickets(ticket_dicts)
            notifs += notif_detector.detect_recheck_changes(_PREV_STATE["verdicts"], ps.last_rechecks)
            notifs += notif_detector.detect_risk_gate_change(
                _PREV_STATE["risk_action"], _risk.action, _risk.reason,
            )
            notifs += notif_detector.detect_dqs_drop(
                _PREV_STATE["dqs"], snap.quality.score if snap.quality else None,
            )
            if notifs:
                append_many(notifs)
            _PREV_STATE["ticket_ids"] = {t["id"] for t in ticket_dicts if t.get("status") == "active"}
            _PREV_STATE["verdicts"] = {r["position_id"]: r["verdict"] for r in ps.last_rechecks}
            _PREV_STATE["risk_action"] = _risk.action
            _PREV_STATE["dqs"] = snap.quality.score if snap.quality else None
        except Exception:
            observer_failed = True
            log.exception("gözlem yüzeyi (ticket/recheck/bildirim) üretimi başarısız — tick devam ediyor")

        # Step 9 — controlled activation (OBSERVATION mode). Run the NEW agent
        # pipeline in shadow and persist a comparison vs. the live engine. Runs
        # AFTER paper is saved and never receives paper state — with
        # affect_decision:false it cannot move paper. Best-effort: never breaks tick.
        try:
            shadow_cfg = shadow.load_config()
            if shadow_cfg.enabled:
                # tf_weights trust verdict (read-only; worker owns paper state `ps`).
                # Surfaced in the record so applying PRIOR weights stays data-driven.
                try:
                    cal_report = tf_calibration.calibration_report(state=ps)
                    cal_summary = shadow.calibration_summary(cal_report)
                except Exception:
                    cal_report = {}
                    cal_summary = {}
                # Trust-gated live tf_weights application: only when calibration trusts.
                try:
                    live_tf_weights = tf_weight_trainer.resolve_live_tf_weights(cal_report)
                except Exception:
                    live_tf_weights = None
                shadow_record = shadow.observe(
                    MATRIX_SYMBOLS,
                    snapshot_id=snap.snapshot_id,
                    risk_action=_risk.action,
                    live_decisions=decisions,
                    cfg=shadow_cfg,
                    calibration=cal_summary,
                    tf_weights=live_tf_weights,
                    dqs_status=snap.quality.status,
                )
                shadow.record(shadow_record)
                # Faz 2 — Missed Opportunity: açılmayan valid setup'ları (shadow
                # CANDIDATE_OPEN ama canlı açmadı) TTL boyunca izle; paper'a ASLA
                # dokunmaz, ayrı best-effort → gözlem tick'i kesmez. enabled=false
                # iken inert (boş özet). Faz 4 conflict-gate kararına veri toplar.
                try:
                    mo = missed_opportunity.scan_and_track(shadow_record)
                    if mo.get("tracked_new") or mo.get("resolved"):
                        log.info(
                            "missed_opp: +%d izleme, %d çözüldü, %d aktif",
                            mo["tracked_new"], mo["resolved"], mo["active"],
                        )
                except Exception:
                    log.exception("missed_opp scan failed (tick devam ediyor)")
                if shadow.affects_paper(shadow_cfg):
                    # Phase B — controlled activation: route shadow entries to
                    # manual_ready ONLY (never auto-open; RiskGate re-runs at owner
                    # approval). Inert under the shipped affect_decision:false config.
                    # T3 — ana commit SONRASI çalışır: bayat ps'e yazmak yerine
                    # kendi kısa transaction'ında taze state'e ekler.
                    with paper_state.transaction("tick:shadow_activation") as ps_sa:
                        queued = shadow_activation.activate(
                            ps_sa,
                            MATRIX_SYMBOLS,
                            risk_action=_risk.action,
                            prices=prices,
                            snapshot_id=snap.snapshot_id,
                            cfg=shadow_cfg,
                            tf_weights=live_tf_weights,
                        )
                    if queued:
                        log.info(
                            "shadow activation: %d entry → manual_ready", len(queued)
                        )
        except Exception:
            log.exception("shadow observe failed (tick devam ediyor)")

        # R1 — kararı disk snapshot store'a kaydet (replay temeli). Store yazımı
        # ASLA tick'i patlatmaz; başarısızsa loglanır ve döngü devam eder.
        try:
            view = matrix_view(_regime, _risk, decisions, snap, MATRIX_SYMBOLS)
            view = finalize_matrix_view(view, snap, ps)
            view["mode"] = data_provenance(snap)
            sid = snapshot_store.record(
                _snapshot_record(
                    snap,
                    view,
                    _risk,
                    ps,
                    world_state=news_world,
                    causal_evidence=causal_evidence,
                )
            )
            if sid:
                snapshots_written = 1
                log.info("snapshot stored: %s (count=%d)", sid, snapshot_store.count())
        except Exception:
            log.exception("snapshot store record failed (tick devam ediyor)")

        # DEGRADED: veri/sağlayıcı bozuk ya da aktif halt var (yine de cycle tamam).
        # S1-4: opsiyonel sağlayıcı arızası (options_deribit) tek başına DEGRADED
        # YAPMAZ; sebepler degraded_reasons'ta her durumda görünür.
        crit_providers, opt_providers = _degraded_providers(snap)
        reasons: list[str] = []
        if str(snap.quality.status) in {"BLOCKED", "DEGRADED"}:
            reasons.append(f"dqs:{snap.quality.status}")
        reasons.extend(f"halt:{h.type}" for h in halts)
        reasons.extend(f"provider:{n}" for n in crit_providers)
        reasons.extend(f"provider_optional:{n}" for n in opt_providers)
        if observer_failed:
            reasons.append("observer:ticket_notification")
        if conflict_precompute_failed:
            reasons.append("conflict_gate:precompute_failed")
        if feature_status.get("mode") == "fallback":
            reasons.append("feature_store:fallback")  # bilgi: karar anlık görüntüyle sürdü
        degraded = (
            str(snap.quality.status) in {"BLOCKED", "DEGRADED"}
            or bool(halts)
            or bool(crit_providers)
            or observer_failed
            or conflict_precompute_failed
        )
        t_end = time.monotonic()
        _log_stage_timings(t0, t_snap, t_decide, t_commit, t_end)
        heartbeat.record(
            WORKER_NAME,
            status="DEGRADED" if degraded else "OK",
            run_id=run_id,
            started_at=started_at,
            completed_at=_utc_iso(),
            snapshots_written=snapshots_written,
            decisions_generated=decisions_generated,
            paper_actions=paper_actions,
            duration_ms=int((time.monotonic() - t0) * 1000),
            # F2-1 — MTM salt-gözlem (RiskGate girdisi değil; bkz. _snapshot_record).
            unrealized_pnl_usd=round(ps.unrealized_pnl_usd, 2),
            mtm_equity_usd=round(ps.mtm_equity_usd, 2),
            degraded_reasons=reasons,
            stages={"snapshot": t_snap - t0, "decide": t_decide - t_snap,
                    "paper": t_commit - t_decide, "observe": t_end - t_commit, "total": t_end - t0,
                    # Snapshot parçaları (25 Kasım 2026): süre dalgalanmasının kaynağı görünsün.
                    **{f"snapshot.{k}": v for k, v in pipeline_parts().items()}},
        )
        # SSE: cockpit'in canlı nabzı — UI bu event'i alınca brief/decision/
        # paper cache'lerini invalidate eder.
        try:
            from packages.events import bus as _bus

            _bus.publish(
                "tick.complete",
                {
                    "status": "degraded" if degraded else "ok",
                    "decisions": decisions_generated,
                    "paper_actions": paper_actions,
                    "duration_ms": int((time.monotonic() - t0) * 1000),
                },
            )
            for kind, payload in stream_events:
                _bus.publish(kind, payload, key=f"{kind}:{payload.get('id')}")
        except Exception:
            log.debug("event bus publish failed", exc_info=True)
    except Exception as exc:  # tick loop'u öldürmez — FAILED heartbeat yaz, devam et
        # T3 — açık kalan defter transaction'ını yazmadan bırak (commit edildiyse
        # no-op); kilit sızıntısı API'nin owner mutasyonlarını süresiz bloklardı.
        if txn is not None:
            txn.abort()
        heartbeat.record(
            WORKER_NAME,
            status="FAILED",
            run_id=run_id,
            started_at=started_at,
            completed_at=_utc_iso(),
            last_error=repr(exc),
            snapshots_written=snapshots_written,
            decisions_generated=decisions_generated,
            paper_actions=paper_actions,
            duration_ms=int((time.monotonic() - t0) * 1000),
        )
        log.exception("tick run_once failed: %s", exc)


async def run() -> None:
    _install_signals()
    log.info("tick_worker started, interval=%ds", INTERVAL)
    # kh_trigger + dp_snapshot: tur bar kapanışında, makro açıklamada ya da olay günlüğündeki
    # güçlü haber etiketinde erken koşar; INTERVAL toplu tarama (güvenlik ağı) olarak kalır.
    from packages.ops import tick_trigger

    watch = tick_trigger.EventWatch()
    reason = "start"
    while not _STOP.is_set():
        tick_trigger.record(reason)
        try:
            await run_once()
        except Exception as exc:
            log.exception("tick failed: %s", exc)
        last_end = datetime.now(UTC)
        wake_at, reason = tick_trigger.plan(last_end, INTERVAL)
        pending: str | None = None
        while not _STOP.is_set():
            events = watch.poll()
            if events:
                pending = f"event:{events[-1].get('type')}"
            now = datetime.now(UTC)
            if pending and (now - last_end).total_seconds() >= tick_trigger.MIN_GAP_SEC:
                reason = pending
                break
            if now >= wake_at:
                break
            wait = min(tick_trigger.POLL_SEC, max(0.05, (wake_at - now).total_seconds()))
            try:
                await asyncio.wait_for(_STOP.wait(), timeout=wait)
            except TimeoutError:
                pass
    log.info("tick_worker stopped")


if __name__ == "__main__":
    from packages.ops.logsetup import configure_logging

    configure_logging()
    _acquire_single_instance()
    try:
        asyncio.run(run())
    finally:
        _release_single_instance()

"""RiskEngine — tek kopya. Hard gates dahil.

Eski projedeki `risk_engine.py` (services/) + `engine/risk_engine.py` duplikatı
burada birleştirildi. Action sıralaması (priority):

  HOLD < WATCH < HEDGE_INCREASE < NO_POSITION_INCREASE < RISK_REDUCE < KILL_SWITCH

G5: aktif halt (daily-loss / max-DD, file-backed) ek candidate olarak
okunur — sadece kısıtlayıcı; mevcut gate'leri gevşetmez. Halt yalnızca
owner reset ile kalkar.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from packages.data.numeric import is_finite
from packages.data.registry.loader import load_thresholds
from packages.risk import halt as halt_store

if TYPE_CHECKING:
    from packages.paper.state import PaperState

RiskAction = Literal[
    "HOLD",
    "WATCH",
    "HEDGE_INCREASE",
    "NO_POSITION_INCREASE",
    "RISK_REDUCE",
    "KILL_SWITCH",
]

PRIORITY: dict[RiskAction, int] = {
    "HOLD": 0,
    "WATCH": 1,
    "HEDGE_INCREASE": 2,
    "NO_POSITION_INCREASE": 3,
    "RISK_REDUCE": 4,
    "KILL_SWITCH": 5,
}


@dataclass
class RiskInput:
    dqs_score: float
    equity_usd: float
    peak_equity_usd: float
    daily_pnl_usd: float
    open_position_count: int
    # S2-1 (F2-1 gate bağlama) — mark-to-market equity (açık pozisyonlar dahil).
    # None = ölçüm yok (eski çağıranlar, API yolları) → davranış birebir eski.
    # Yalnız tick_worker doldurur; drawdown kontrolü min(realized, mtm) ile
    # SIKILAŞIR (asla gevşemez).
    mtm_equity_usd: float | None = None
    # Gerçek PaperState yolları UTC gün çapası taşır. Boş bırakılması legacy
    # çağrıların davranışını korur.
    daily_anchor_date: str | None = None


def risk_input_from_state(ps: PaperState, dqs_score: float) -> RiskInput:
    """Defter durumundan RiskInput — tek kurulum yeri.

    Tick, API, brifing ve manuel emir yolları aynı alanları elle kopyalıyordu;
    yeni bir alan eklendiğinde kopyalardan biri eksik kalabiliyordu. Bütün
    çağıranlar buradan kurar; değerler birebir aynıdır.
    """
    return RiskInput(
        dqs_score=dqs_score,
        equity_usd=ps.equity_usd,
        peak_equity_usd=ps.peak_equity_usd,
        daily_pnl_usd=ps.daily_pnl_usd,
        open_position_count=len(ps.open_positions),
        daily_anchor_date=ps.daily_anchor_date,
        mtm_equity_usd=ps.mtm_equity_usd,
    )


@dataclass
class RiskDecision:
    action: RiskAction
    reason: str
    evidence: list[str]


def evaluate(
    inp: RiskInput,
    event_candidates: list[tuple[RiskAction, str, list[str]]] | None = None,
) -> RiskDecision:
    """Risk gate kararı.

    `event_candidates` (P0 — olay riski) yalnızca **kısıtlayıcı** ek aday
    listesidir (packages.risk.event_risk üretir). Diğer adaylarla aynı havuza
    girer ve max-priority seçilir; yani DQS KILL_SWITCH / halt her zaman event
    riskini ezer (bypass yok), event riski de hiçbir gate'i gevşetemez.
    """
    from packages.risk import profile  # kullanıcı profili yalnız sıkılaştırır (st_profile)

    th = profile.effective_limits(load_thresholds()["risk_gates"])
    candidates: list[tuple[RiskAction, str, list[str]]] = []

    # 0) Girdi sayı değilse kapı kapanır. NaN ile her karşılaştırma yanlıştır:
    #    aşağıdaki "DQS < 55", "zarar ≤ limit", "DD ≥ sınır" denetimlerinin hepsi
    #    sessizce geçilirdi (bozuk veriyle kapı açık kalırdı).
    broken = [
        name for name, value in (
            ("dqs_score", inp.dqs_score), ("equity_usd", inp.equity_usd),
            ("peak_equity_usd", inp.peak_equity_usd), ("daily_pnl_usd", inp.daily_pnl_usd),
        ) if not is_finite(value)
    ] + (["mtm_equity_usd"] if inp.mtm_equity_usd is not None and not is_finite(inp.mtm_equity_usd) else [])
    if broken:
        return RiskDecision(
            action="KILL_SWITCH",
            reason="Risk girdisi sayı değil — karar yok",
            evidence=[f"{name} sayı değil" for name in broken],
        )

    # 1) DQS — düşükse karar yok
    if inp.dqs_score < 55:
        candidates.append(
            ("KILL_SWITCH", "Veri kalitesi karar için yetersiz", [f"DQS {inp.dqs_score:.1f} < 55"])
        )

    # 2) Günlük zarar — H11 (owner kararı 2026-10-02, dokümana uyum): yeni pozisyon
    #    YOK, açık pozisyonlar kalır; halt UTC gün dönümünde kendiliğinden kalkar.
    #    (Önceden KILL_SWITCH'ti: küçük kayıpta sert, büyük kayıpta yumuşak.)
    daily_pnl_usd = halt_store.effective_daily_pnl(inp)
    daily_limit = -th["max_daily_loss_pct"] * inp.equity_usd
    if daily_pnl_usd <= daily_limit:
        candidates.append(
            (
                "RISK_REDUCE",
                "Günlük zarar limiti aşıldı — bugün yeni pozisyon yok",
                [f"daily pnl {daily_pnl_usd:.0f} ≤ {daily_limit:.0f}"],
            )
        )

    # 3) Max drawdown — fren deposuyla TEK ölçü (halt.drawdown): efektif equity =
    # min(realized, mtm). Açık pozisyonlar eriyorsa fren realized kapanışı
    # BEKLEMEZ; MTM kârı gate'i asla gevşetemez (yalnız sıkılaştırır).
    dd, dd_label = halt_store.drawdown(inp)
    if inp.peak_equity_usd > 0 and dd >= th["max_drawdown_pct"]:
        # H11 — max DD = KILL_SWITCH: pozisyonlar kapanır, owner reset'e kadar durur.
        candidates.append(
            (
                "KILL_SWITCH",
                "Maksimum drawdown sınırı aşıldı — owner reset gerekli",
                [f"{dd_label} {dd:.1%} ≥ {th['max_drawdown_pct']:.0%}"],
            )
        )

    # 4) Çok fazla açık pozisyon — 2026-07-04: hardcoded 6 → owner-tunable
    #    (risk_gates.max_open_positions). Default aynı (6); davranış bayt-aynı.
    max_open = int(th.get("max_open_positions", 6))
    if inp.open_position_count >= max_open:
        candidates.append(
            (
                "NO_POSITION_INCREASE",
                "Açık pozisyon sayısı yüksek",
                [f"{inp.open_position_count} pozisyon ≥ limit {max_open}"],
            )
        )

    # 5) Hafif uyarılar
    if inp.dqs_score < 70:
        candidates.append(("WATCH", "DQS marjinal", [f"DQS {inp.dqs_score:.1f}"]))

    # 6) G5 — aktif halt (persist edilmiş; sadece owner reset ile kalkar).
    #    Sadece kısıtlayıcı candidate ekler, mevcut gate'leri etkilemez.
    for h in halt_store.active_halts():
        candidates.append(
            (
                h.level,  # DAILY_LOSS→RISK_REDUCE (gün sonu kalkar), MAX_DRAWDOWN→KILL_SWITCH
                f"{h.type} halt aktif — owner reset gerekli",
                [h.reason, *h.evidence],
            )
        )

    # 7) P0 — Olay riski (event_risk). Yalnızca kısıtlayıcı; aynı havuza eklenir,
    #    max-priority seçimi DQS/halt KILL_SWITCH'i asla ezdirmez.
    for action, reason, evidence in event_candidates or []:
        candidates.append((action, reason, list(evidence)))

    if not candidates:
        return RiskDecision(action="HOLD", reason="Risk kapısı açık.", evidence=[])

    # En yüksek öncelikli olanı seç
    best = max(candidates, key=lambda c: PRIORITY[c[0]])
    return RiskDecision(action=best[0], reason=best[1], evidence=best[2])


def evaluate_for_open(inp: RiskInput, catalysts, *, now=None) -> RiskDecision:
    """Pozisyon açan ya da büyüten HER yolun RiskGate'i: defter girdisi + olay riski.

    Karar motoru, owner'ın elle emri, ekleme ve ters çevirme, onay kuyruğu aynı
    fonksiyonu çağırır: yüksek etkili veri penceresi (ve açıklama sonrası soğuma)
    hepsinde yeni pozisyonu durdurur (21 Kasım 2026, revizyon grubu 2 F4)."""
    from packages.risk import event_risk  # event_risk → engine; döngüyü kırar

    return evaluate(inp, event_candidates=event_risk.risk_candidates(list(catalysts or []), now=now))

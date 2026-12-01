"""State-grounded chat — kullanıcı sorularını mevcut backend state'iyle yanıtlar.

Akış: injection guard → deterministik grounded yanıt (her zaman üretilir)
→ LLM varsa aynı bağlamla daha akıcı anlatım. LLM yoksa/başarısızsa
deterministik yanıt döner; state'te olmayan şey UYDURULMAZ.
"""
from __future__ import annotations

import copy
import hashlib
import re
import time

from packages import commands
from packages.agent import canonical_context as ctx_mod
from packages.agent.llm import budget, cache, guard, system_memory, web_search
from packages.agent.llm import client as llm_client
from packages.notifications import list_recent as list_notifications
from packages.ops import compliance

_SYMBOL_ALIASES = {
    "btc": "BTCUSD",
    "bitcoin": "BTCUSD",
    "eth": "ETHUSD",
    "ethereum": "ETHUSD",
    "xau": "XAUUSD",
    "altın": "XAUUSD",
    "gold": "XAUUSD",
    "xag": "XAGUSD",
    "gümüş": "XAGUSD",
    "silver": "XAGUSD",
}

# İşlem evreni (otomatik işlem yalnızca bunlarda).
_TRADE_UNIVERSE = {"BTCUSD", "ETHUSD", "XAUUSD", "XAGUSD"}

# Geçici (ephemeral) teknik analiz için DESTEKLENEN sembol alias'ları —
# işlem evreni + provider'da çekilebilen diğer varlıklar.
_ANALYZE_ALIASES = {
    **_SYMBOL_ALIASES,
    "sp500": "SP500", "s&p": "SP500", "spx": "SP500", "hisse": "SP500",
    "stocks": "SP500", "borsa": "SP500",
    "qqq": "QQQ", "nasdaq": "QQQ",
    "brent": "BRENT", "petrol": "BRENT", "oil": "BRENT",
    "tlt": "TLT", "tahvil": "TLT", "bond": "TLT", "bonds": "TLT",
    "dxy": "DXY", "dolar endeks": "DXY", "dollar index": "DXY",
    "vix": "VIX", "korku endeks": "VIX",
    "hyg": "HYG", "lqd": "LQD",
}

# Analiz niyeti — sembol + bu kelimelerden biri → ephemeral teknik analiz.
# "veri/göster/durum/bilgi/özet" veri-isteme kalıpları da buradadır: "btc nin
# verilerini ver" neden-işlem-yok'a düşüp "verileri yok" gibi saçma cevap
# üretmesin (owner bug raporu 2026-07-03).
_ANALYZE_INTENT = (
    "analiz", "teknik", "incele", "yorumla", "yorum", "rsi", "trend",
    "nasıl görün", "nasil gorun", "ne durumda", "grafik", "momentum",
    "fiyat", "kaç para", "kac para", "ne kadar", "değer", "deger", "kaça",
    "veri", "göster", "goster", "durum", "bilgi", "detay", "özet", "ozet",
)

# Destek/direnç niyeti — sembol + bu kelimelerden biri → multi-TF Fibonacci
# destek/direnç taraması (gerçek OHLCV swing'lerinden, uydurma seviye yok).
_SR_INTENT = ("destek", "direnç", "direnc", "support", "resistance")

_TIMEFRAMES = ("15m", "1h", "4h", "1d", "1w")

# Yön eşiği (consensus.bullish_min) — config tek kaynak, hardcode etme.
def _directional_threshold() -> float:
    try:
        from packages.data.registry.loader import load_thresholds

        return float(load_thresholds().get("consensus", {}).get("bullish_min", 55))
    except Exception:
        return 55.0


_SCORE_DIRECTIONAL = _directional_threshold()

_SIDE_TR = {"long": "alış", "short": "satış", "open_long": "alış", "open_short": "satış"}

# Sesli okuma + Türkçe akıcılık için: İngilizce/teknik etiketleri Türkçeye çevir.
_REGIME_TR = {
    "OFFENSIVE": "atak", "NEUTRAL": "nötr", "DEFENSIVE": "savunmacı", "CRISIS": "kriz",
}
_RISK_ACTION_TR = {
    "HOLD": "beklemede", "WATCH": "izlemede",
    "NO_POSITION_INCREASE": "yeni pozisyon açma durduruldu",
    "RISK_REDUCE": "riski azalt", "HEDGE_INCREASE": "korunmayı artır",
    "KILL_SWITCH": "acil durdurma",
}

# Karar motorunun makine kodları kanıt zincirinde kalır; kullanıcıya ve LLM'e
# aynı kontrollerin anlaşılır Türkçe karşılığını gösteririz. Bilinmeyen bir kodu
# ham haliyle sızdırmak yerine güvenli bir genel açıklamaya düşeriz.
_BLOCKER_TR = {
    "concentration_guard": "pozisyon yoğunluğu sınırı",
    "confidence_floor": "sinyal güveni alt sınırı",
    "correlation_veto": "varlıklar arası ilişki/korelasyon sınırı",
    "entry_quality_v2:entry_quality": "giriş kalitesi teyit koşulu",
    "NO_POSITION_INCREASE": "yeni pozisyon açma sınırı",
    "RISK_REDUCE": "risk azaltma sınırı",
    "price_sanity": "fiyat doğrulama sınırı",
    "data_quality": "veri kalitesi sınırı",
    "dqs": "veri kalitesi sınırı",
}


def _humanize_blocker(value: object) -> str:
    """Makine kaynaklı blocker kodunu doğal, kısa bir açıklamaya çevirir."""
    raw = str(value or "").strip()
    if not raw:
        return "ek bir risk/veri kontrolü"
    if raw in _BLOCKER_TR:
        return _BLOCKER_TR[raw]
    # Bazı sağlayıcılar aynı kodu büyük/küçük harf veya prefix ile taşır.
    normalized = raw.casefold()
    for code, label in _BLOCKER_TR.items():
        if normalized == code.casefold() or normalized.endswith(f":{code.casefold()}"):
            return label
    return "ek bir risk/veri kontrolü"


def _humanized_blockers(values: object, limit: int = 5) -> list[str]:
    """Sıralı, tekrarsız ve kullanıcıya uygun blocker listesi."""
    result: list[str] = []
    seen: set[str] = set()
    for value in values if isinstance(values, (list, tuple, set)) else []:
        label = _humanize_blocker(value)
        if label not in seen:
            seen.add(label)
            result.append(label)
        if len(result) >= limit:
            break
    return result


def _regime_tr(label: str | None) -> str:
    return _REGIME_TR.get((label or "").upper(), label or "bilinmiyor")


def _risk_tr(action: str | None) -> str:
    return _RISK_ACTION_TR.get((action or "").upper(), action or "?")


def _money(x) -> str:
    try:
        return f"${float(x):,.0f}"
    except (TypeError, ValueError):
        return "?"


def _positions_phrase(ctx: dict) -> str:
    """Açık pozisyonları patron diline çevirir (jargon yok)."""
    pos = ctx["paper"]["open_positions"]
    if not pos:
        return "açık pozisyonun yok"
    if len(pos) == 1:
        p = pos[0]
        side = _SIDE_TR.get(p.get("side", ""), p.get("side", ""))
        return f"1 açık pozisyonun var ({p['symbol']} {side}, {_money(p['size_usd'])})"
    total = sum(p.get("size_usd", 0) for p in pos)
    return f"{len(pos)} açık pozisyonun var (toplam {_money(total)})"


def _detect_symbol(folded: str) -> str | None:
    for alias, sym in _SYMBOL_ALIASES.items():
        if alias in folded:
            return sym
    return None


def _detect_timeframe(folded: str) -> str | None:
    for tf in _TIMEFRAMES:
        if tf in folded:
            return tf
    return None


def _detect_analyze_symbol(folded: str) -> str | None:
    """Geçici teknik analiz için desteklenen sembol (geniş alias seti)."""
    for alias, sym in _ANALYZE_ALIASES.items():
        if alias in folded:
            return sym
    return None


def _asset_analysis_answer(symbol: str) -> tuple[str, list[str]]:
    """Ephemeral teknik analiz — mevcut pipeline'ı sembol için on-demand çalıştırır."""
    from packages.analysis.ephemeral import analyze_symbol

    a = analyze_symbol(symbol)
    if not a.get("available"):
        return (
            f"{symbol} için on-demand veri kaynağı yok ({a.get('reason', '')}). "
            "Desteklenenlerde teknik analiz yapabilirim: BTC, ETH, Altın, Gümüş, "
            "SP500, QQQ, Brent, Tahvil (TLT), DXY, VIX.",
            ["analysis:unavailable"],
        )
    tf = a["timeframes"]
    parts = [f"{symbol} geçici teknik analiz (gözlemci):"]
    parts.append(f"Genel skor {a['overall_score']}/100 → {a['overall_direction']}.")
    if a.get("last_price") is not None:
        parts.append(f"Son fiyat {a['last_price']:,.2f}.")
    mom = a.get("momentum_pct") or {}
    mom_str = ", ".join(f"{k} {v:+.1f}%" for k, v in mom.items() if v is not None)
    if mom_str:
        parts.append(f"Momentum: {mom_str}.")
    for t, d in tf.items():
        rsi = f"RSI {d['rsi']}" if d.get("rsi") is not None else "RSI yok"
        parts.append(
            f"{t}: skor {d['score']} ({d['direction']}), {rsi}, EMA {d.get('ema_stack') or '—'}."
        )
    parts.append("Not: işlem evreni dışı / gözlemci — otomatik işlem yok.")
    evidence = [f"analysis:{symbol}", f"score:{a['overall_score']}"]
    evidence += [f"tf:{t}:{d['score']}" for t, d in tf.items()]
    return " ".join(parts), evidence


def _support_resistance_answer(symbol: str) -> tuple[str, list[str]]:
    """Tüm zaman dilimlerinde gerçek OHLCV swing'lerinden destek/direnç taraması.

    packages/data/providers/technical/fibonacci.py kullanır — uydurma seviye
    yok, veri yetersizse o zaman dilimi atlanır (DATA_POLICY).
    """
    from packages.data.providers.ohlcv import get_bars
    from packages.data.providers.technical import fibonacci

    fib_tf_map = {"4h": "4H", "1d": "1D"}
    parts = [f"{symbol} destek/direnç (gerçek swing'lerden, tüm zaman dilimleri):"]
    evidence = [f"sr:{symbol}"]
    found_any = False
    for tf, fib_tf in fib_tf_map.items():
        bars = get_bars(symbol, tf)
        if not bars:
            continue
        current = float(bars[-1].close) if bars[-1].close is not None else None
        result = fibonacci.analyze(bars, timeframe=fib_tf, current_price=current)
        if result.validity == "unavailable" or not result.levels:
            parts.append(f"{tf}: yeterli veri/swing yok.")
            continue
        found_any = True
        supports = sorted(
            (lvl for lvl in result.levels if lvl.role == "support"),
            key=lambda lvl: lvl.distance_pct or 9e9,
        )
        resistances = sorted(
            (lvl for lvl in result.levels if lvl.role == "resistance"),
            key=lambda lvl: lvl.distance_pct or 9e9,
        )
        bits = []
        if supports:
            s = supports[0]
            bits.append(f"en yakın destek {s.price:,.4f} (%{s.distance_pct:.2f} aşağıda)")
            evidence.append(f"sr:{symbol}:{tf}:support:{s.price}")
        if resistances:
            r = resistances[0]
            bits.append(f"en yakın direnç {r.price:,.4f} (%{r.distance_pct:.2f} yukarıda)")
            evidence.append(f"sr:{symbol}:{tf}:resistance:{r.price}")
        if bits:
            parts.append(f"{tf} ({result.trend_direction or 'bilinmiyor'}): " + ", ".join(bits) + ".")
        else:
            parts.append(f"{tf}: seviyeler nötr bölgede, anlamlı destek/direnç ayrışmıyor.")
    if not found_any:
        return (
            f"{symbol} için destek/direnç hesaplanamadı — yeterli OHLCV verisi yok.",
            [f"sr:{symbol}:unavailable"],
        )
    parts.append("Not: gözlemci teknik kanıt — otomatik işlem üretmez.")
    return " ".join(parts), evidence


def _cells_for(ctx: dict, symbol: str, timeframe: str | None) -> list[dict]:
    cells = ctx["matrix"]["top_cells"] + ctx["matrix"]["candidate_vs_final_diffs"]
    # top_cells ve diffs farklı şekilli — normalize et (symbol/timeframe/final/blocked_by).
    seen: set[tuple[str, str]] = set()
    out: list[dict] = []
    for c in cells:
        key = (c["symbol"], c["timeframe"])
        if c["symbol"] != symbol or key in seen:
            continue
        if timeframe and c["timeframe"] != timeframe:
            continue
        seen.add(key)
        out.append(c)
    return out


def _fmt_cell(c: dict) -> str:
    blocked = ", ".join(_humanized_blockers(c.get("blocked_by") or []))
    final = c.get("final", c.get("action", "?"))
    cand = c.get("candidate", "?")
    base = f"{c['symbol']} {c['timeframe']}: aday {cand} → final {final}"
    if blocked:
        base += f" (blocked_by: {blocked})"
    elif c.get("reason"):
        base += f" ({c['reason']})"
    return base


def _suspended_note(ctx: dict) -> str | None:
    if not ctx_mod.no_actionable_decision(ctx):
        return None
    rg = ctx["matrix"]["risk_gate"] or {}
    if ctx["dqs"]["status"] == "BLOCKED":
        return (
            f"Şu an işlem yapılamıyor: veri kalitesi engelli (puan {ctx['dqs']['score']:.0f}) — "
            "doğrulanmış veri yetersiz olduğu için yeni karar üretilmiyor."
        )
    return (
        f"Şu an yeni işlem yapılamıyor: risk kapısı kısıtlayıcı — "
        f"{_risk_tr(rg.get('action'))} ({rg.get('reason')})."
    )


def _missing_data_answer(ctx: dict) -> tuple[str, list[str]]:
    missing: list[str] = []
    for name, meta in (ctx.get("provider_issues") or {}).items():
        missing.append(f"{name}: {meta.get('status', 'sorunlu')}")
    missing += list(ctx["dqs"]["notes"])
    missing += [w for w in ctx.get("warnings") or [] if "DEGRADED" in w]
    if not missing:
        return (
            "State'e göre kritik veri eksiği görünmüyor; tüm sağlayıcılar OK.",
            [f"dqs:{ctx['dqs']['status']}"],
        )
    listing = "; ".join(missing[:6])
    return (
        f"Eksik/sorunlu veri: {listing}. DQS {ctx['dqs']['status']} "
        f"({ctx['dqs']['score']:.0f}).",
        [f"missing:{m}" for m in missing[:6]],
    )


def _risk_gate_answer(ctx: dict) -> tuple[str, list[str]]:
    rg = ctx["matrix"]["risk_gate"] or {}
    action = rg.get("action")
    if action in (None, "HOLD") and not ctx["halt"]["active"] and not ctx["matrix"]["blocked_by_reasons"]:
        return (
            "Risk tarafında seni durduran bir şey yok: kapı açık (HOLD), aktif halt "
            "yok ve adayları kesen bir kural çalışmıyor. Engel sinyal gücünde, riskte değil.",
            [f"risk_gate:{action}"],
        )
    if action == "HOLD":
        parts = ["Risk kapısı açık (HOLD)."]
    else:
        parts = [f"Risk kapısı şu an {action} ({rg.get('reason')})."]
    evidence = [f"risk_gate:{action}"]
    if ctx["halt"]["active"]:
        halts = ", ".join(f"{h['type']}→{h['level']}" for h in ctx["halt"]["events"])
        parts.append(f"Üstüne aktif halt var ({halts}) — bunu yalnızca senin manuel reset'in açar.")
        evidence += [f"halt:{h['type']}" for h in ctx["halt"]["events"]]
    blocked = ctx["matrix"]["blocked_by_reasons"]
    if blocked:
        parts.append(
            "Asıl seni durduran, adayları kesen şu kontroller: "
            + ", ".join(_humanized_blockers(blocked))
            + "."
        )
        evidence += [f"blocked_by:{b}" for b in blocked[:5]]
    return " ".join(parts), evidence


_BLOCKER_PRIORITY = (
    "NO_POSITION_INCREASE",
    "RISK_REDUCE",
    "concentration_guard",
    "confidence_floor",
    "correlation_veto",
    "entry_quality_v2:entry_quality",
    "price_sanity",
    "data_quality",
    "dqs",
)


def _main_blocker_answer(ctx: dict) -> tuple[str, list[str]]:
    """"Neden işlem yok/açılmıyor?" sorusunun tek, net açıklaması.

    Chat bildirimindeki genel bakış yerine aynı karar matrisi ve RiskGate
    durumunu kullanır. Ham kodlar yalnızca evidence'ta kalır; kullanıcıya
    okunabilir neden ve varsa etkilenen adaylar gösterilir.
    """
    matrix = ctx.get("matrix") or {}
    dqs = ctx.get("dqs") or {}
    halt = ctx.get("halt") or {}
    evidence: list[str] = [f"snapshot:{ctx.get('snapshot_id', '?')}"]

    if dqs.get("status") == "BLOCKED":
        evidence.append("dqs:BLOCKED")
        return (
            f"Ana engel veri kalitesi: DQS {float(dqs.get('score') or 0):.0f}. "
            "Doğrulanmış veri yetersiz olduğu için yeni pozisyon açmıyorum.",
            evidence,
        )
    if halt.get("active"):
        events = halt.get("events") or []
        evidence += [f"halt:{e.get('type', '?')}" for e in events[:4]]
        return (
            "Ana engel aktif güvenlik durdurması. Sistem yeni girişleri kilitledi; "
            "mevcut pozisyonlar yönetilmeye devam eder.",
            evidence,
        )

    raw_blocked = list(matrix.get("blocked_by_reasons") or [])
    ordered = sorted(
        raw_blocked,
        key=lambda value: _BLOCKER_PRIORITY.index(value)
        if value in _BLOCKER_PRIORITY else len(_BLOCKER_PRIORITY),
    )
    if ordered:
        labels = _humanized_blockers(ordered)
        evidence += [f"blocked_by:{value}" for value in ordered[:5]]
        actions = matrix.get("paper_actions") or []
        if actions:
            affected = ", ".join(
                f"{a.get('symbol', '?')} {a.get('timeframe', '?')} "
                f"{_SIDE_TR.get(a.get('paper_action', ''), a.get('paper_action', ''))}"
                for a in actions[:4]
            )
            lead = f"{affected} sinyali oluşmuş olsa da "
        else:
            lead = "Sinyal adayları oluşmuş olsa da "
        extra = f" Ek kontroller: {', '.join(labels[1:4])}." if len(labels) > 1 else ""
        return (
            f"İşlem açılmasını şu an {labels[0]} durduruyor. {lead}"
            "bu kontrol geçilmeden paper pozisyonu açılmıyor."
            + extra,
            evidence,
        )

    # Matrix'te blocker yoksa karar gerçekten giriş eşiği/teyit bekliyordur;
    # bunu risk kilidi gibi sunmayız.
    evidence.append("matrix:no_blocker")
    return (
        "Aktif bir risk kilidi görünmüyor. Şu anda işlem açılmamasının nedeni, "
        "hiçbir adayın yön eşiği ve teknik teyidi birlikte tamamlamamış olması.",
        evidence,
    )


def _why_no_trade_answer(ctx: dict, symbol: str, timeframe: str | None) -> tuple[str, list[str]]:
    note = _suspended_note(ctx)
    cells = _cells_for(ctx, symbol, timeframe)
    if note:
        return (
            f"{symbol} için pozisyon açılmadı çünkü {note}",
            [f"dqs:{ctx['dqs']['status']}", "matrix:suspended"],
        )
    if not cells:
        # diff yoksa sembol matrix evreninde mi?
        if symbol not in (ctx["matrix"]["symbols"] or []):
            return (
                f"{symbol} decision matrix evreninde değil — bu sembol için "
                "state'te karar verisi yok.",
                ["matrix:symbols"],
            )
        return (
            f"{symbol} için gate'lerce kesilen bir aday yok: consensus eşiği "
            "aşılmadı (yön sinyali zayıf) ya da hücre zaten actionable.",
            [f"matrix:{symbol}"],
        )
    lines = [_fmt_cell(c) for c in cells[:5]]
    return (
        f"{symbol} kararının gerekçesi hücre bazında: " + " | ".join(lines),
        [f"matrix:{_fmt_cell(c)}" for c in cells[:5]],
    )


def _open_positions_clause(ctx: dict) -> str:
    """'İşlem yok' yanılgısını giderir: kısıt yalnızca YENİ girişi durdurur,
    mevcut pozisyonlar açık kalır ve yönetilir."""
    n = len(ctx["paper"]["open_positions"])
    if not n:
        return ""
    return (
        f"Bu 'işlem yok', YALNIZCA yeni giriş yok demek — mevcut {n} pozisyonun "
        "açık ve SL/TP/time-stop ile yönetiliyor."
    )


def _waiting_answer(ctx: dict) -> tuple[str, list[str]]:
    note = _suspended_note(ctx)
    if note:
        missing, _ = _missing_data_answer(ctx)
        pos = _open_positions_clause(ctx)
        body = f"{note} {pos}".strip()
        return (
            f"{body} Agent'ın beklediği şey: kısıtların kalkması. {missing}",
            [f"dqs:{ctx['dqs']['status']}"],
        )
    actions = ctx["matrix"]["paper_actions"]
    blocked = ctx["matrix"]["blocked_by_reasons"]
    if actions:
        acts = ", ".join(
            f"{a['symbol']} {a['timeframe']} {_SIDE_TR.get(a['paper_action'], a['paper_action'])}"
            for a in actions[:4]
        )
        ev = [f"paper_action:{a['symbol']}:{a['timeframe']}" for a in actions[:4]]
        if blocked:
            readable_blocked = _humanized_blockers(blocked)
            return (
                f"Sinyaller oluştu ({acts}) ama şu kurallar paper'da gerçek açılışı "
                f"engelliyor: {', '.join(readable_blocked)}. Bu yüzden ekranda 'işlem yok' "
                "görüyorsun — engeller kalkmadan pozisyon açılmaz.",
                ev + [f"blocked_by:{b}" for b in blocked[:4]],
            )
        return (
            f"İşleme hazır sinyal var: {acts}. Risk kapısı onaylayınca paper "
            "tarafında açılır.",
            ev,
        )
    diffs = ctx["matrix"]["candidate_vs_final_diffs"]
    if diffs:
        lines = " | ".join(_fmt_cell(d) for d in diffs[:3])
        return (
            f"İzleme modundayım: adaylar oluştu ama risk kapıları kesiyor — {lines}. "
            "Bu engeller kalkana kadar pozisyon açmıyorum.",
            [f"matrix:{_fmt_cell(d)}" for d in diffs[:3]],
        )
    return (
        "İzleme modundayım: hiçbir adayın yön gücü işlem eşiğini geçmedi, yani "
        "daha güçlü bir sinyal bekliyorum. Zorlama işlem yok.",
        [f"regime:{ctx['matrix']['regime']}"],
    )


def _best_cell(ctx: dict) -> dict | None:
    cells = ctx["matrix"]["top_cells"]
    return max(cells, key=lambda c: c.get("score") or 0) if cells else None


def _overview_answer(ctx: dict) -> tuple[str, list[str]]:
    """30 saniyelik piyasa bülteni — dünya piyasası/ekonomi haberi okuyan üslup;
    yalnızca state'teki gerçek manşet + makro rejim + portföy (uydurma yok)."""
    m = ctx["matrix"]
    news = [h for h in (ctx.get("news") or []) if h]
    note = _suspended_note(ctx)
    parts: list[str] = ["Piyasa bülteni."]

    parts.append(f"Piyasa rejimi {_regime_tr(m['regime'])}.")

    # Dünya piyasası & ekonomi manşetleri (gerçek, state'ten).
    if news:
        parts.append("Masada öne çıkan başlıklar: " + " · ".join(h[:80] for h in news[:3]) + ".")

    if note:
        parts.append(note)

    best = _best_cell(ctx)
    if best:
        score = best.get("score") or 0
        gap = _SCORE_DIRECTIONAL - score
        if gap <= 0:
            parts.append(
                f"En güçlü kanaat {best['symbol']} {best['timeframe']}: skor "
                f"{score:.0f}/{_SCORE_DIRECTIONAL:.0f} ile yön eşiğini geçti."
            )
        else:
            parts.append(
                f"En güçlü aday {best['symbol']} {best['timeframe']}: skor {score:.0f}/{_SCORE_DIRECTIONAL:.0f}, "
                f"eşiğe {gap:.1f} puan var — henüz tetik yok."
            )

    parts.append(
        f"Portföy tarafında {_positions_phrase(ctx)}; kasada {_money(ctx['paper']['equity_usd'])}."
    )
    evidence = [f"snapshot:{ctx['snapshot_id']}", f"dqs:{ctx['dqs']['status']}"]
    evidence += [f"news:{h[:40]}" for h in news[:2]]
    return " ".join(parts), evidence


def _opportunity_answer(ctx: dict) -> tuple[str, list[str]]:
    """'İşleme en yakın aday?' / '15 dakikalık fırsat var mı?' — net cevap."""
    note = _suspended_note(ctx)
    best = _best_cell(ctx)
    if not best:
        return ("Şu an matris boş, değerlendirilecek bir aday yok.", ["matrix:empty"])
    score = best.get("score") or 0
    gap = _SCORE_DIRECTIONAL - score
    sym, tf = best["symbol"], best["timeframe"]
    if gap <= 0:
        msg = (
            f"İşleme en yakın aday {sym} {tf}: skor {score:.0f}/{_SCORE_DIRECTIONAL:.0f} ile yön eşiğini geçti. "
            "Risk kapısından da geçerse paper tick'te uygulanır."
        )
    else:
        msg = (
            f"İşleme en yakın aday {sym} {tf}: skor {score:.0f}/{_SCORE_DIRECTIONAL:.0f} — eşiğe {gap:.1f} puan kaldı, "
            "yani fırsata yakınız ama henüz tetiklenmedi."
        )
    if note:
        msg += f" Yalnız şunu da bil: {note}"
    return msg, [f"matrix:{sym}/{tf}:{score:.0f}"]


def _news_answer(ctx: dict) -> tuple[str, list[str]]:
    """Haber özeti — başlıklar bağlamdır; tek başına işlem üretmez."""
    news = list(ctx.get("news") or [])
    if not news:
        return ("Akışta yeni öne çıkan haber yok.", ["news:none"])
    listing = " • ".join(h[:90] for h in news[:3])
    return (
        f"Öne çıkan başlıklar: {listing}. Haber yalnızca bağlamdır; sembol etkisi "
        "doğrulanmadan tek başına işlem açtırmaz.",
        [f"news:{h[:40]}" for h in news[:3]],
    )


_LIVE_WEB_DIRECT = (
    "son dakika", "son haber", "son 1 saat", "son bir saat", "guncel haber",
    "güncel haber", "latest news", "breaking news",
)
_LIVE_WEB_NEWS_WORDS = ("haber", "news", "manset", "manşet", "baslik", "başlık", "guncel", "güncel")
_LIVE_WEB_TIME_WORDS = ("bugun", "bugün", "son", "yeni", "az once", "az önce", "simdi", "şimdi")
_LIVE_WEB_SUBJECTS = (
    "trump", "israil", "israel", "iran", "abd", "amerika", "fed", "fomc",
    "powell", "rusya", "russia", "ukrayna", "ukraine", "cin", "china",
    "bitcoin", "btc", "altin", "altın", "petrol", "oil",
)
_LIVE_WEB_SPEECH = ("ne dedi", "aciklama", "açıklama", "konustu", "konuştu", "statement", "said")


def _is_live_web_question(folded: str) -> bool:
    """Only route genuinely current/public-world questions to live web search."""
    if any(k in folded for k in _LIVE_WEB_DIRECT):
        return True
    has_news_word = any(k in folded for k in _LIVE_WEB_NEWS_WORDS)
    has_time_word = any(k in folded for k in _LIVE_WEB_TIME_WORDS)
    has_subject = any(k in folded for k in _LIVE_WEB_SUBJECTS)
    has_speech = any(k in folded for k in _LIVE_WEB_SPEECH)
    return (has_news_word and (has_time_word or has_subject)) or (has_subject and has_speech)


def _web_topic_for(folded: str) -> str:
    if any(k in folded for k in ("btc", "bitcoin", "borsa", "fed", "fomc", "piyasa", "market", "altin", "altın", "petrol", "oil")):
        return "finance"
    return "news"


def _web_news_answer(message: str, ctx: dict) -> tuple[str, list[str]]:
    """Live public news answer; read-only and source-linked."""
    folded = message.casefold()
    result = web_search.search(
        message,
        topic=_web_topic_for(folded),
        time_range="day" if any(k in folded for k in ("son", "bugun", "bugün", "simdi", "şimdi")) else "week",
        max_results=5,
    )
    fallback, fallback_ev = _news_answer(ctx)
    has_fallback = "news:none" not in fallback_ev
    if result.error:
        if result.error == "missing_api_key":
            prefix = "Canli web aramasi su an aktif degil (yapilandirma eksik)."
        else:
            prefix = f"Canli web aramasi su an alinamadi ({result.error})."
        if has_fallback:
            return (
                f"{prefix} Bunun yerine arka plandaki en guncel haber akisindan aktarabilirim: {fallback}",
                [f"web:tavily:{result.error}", *fallback_ev],
            )
        return (
            f"{prefix} Suanda elimde aktarabilecegim baska bir haber kaynagi da yok.",
            [f"web:tavily:{result.error}", *fallback_ev],
        )
    if not result.answer and not result.results:
        if has_fallback:
            return (
                f"Canli web aramasi bu soru icin sonuc dondurmedi. Bunun yerine arka plandaki haber akisindan aktarabilirim: {fallback}",
                ["web:tavily:no_results", *fallback_ev],
            )
        return (
            "Canli web aramasi bu soru icin sonuc dondurmedi ve elimde baska bir haber kaynagi yok.",
            ["web:tavily:no_results", *fallback_ev],
        )

    lines: list[str] = []
    if result.answer:
        lines.append(f"Kisa sonuc: {result.answer}")
    for idx, hit in enumerate(result.results[:3], 1):
        stamp = f" ({hit.published_date})" if hit.published_date else ""
        snippet = f" - {hit.content[:180].rstrip()}" if hit.content else ""
        lines.append(f"{idx}. {hit.title}{stamp}{snippet} Kaynak: {hit.url}")
    usage = f" Tavily kredi: {result.usage_credits}." if result.usage_credits is not None else ""
    return (
        "Canli web ozeti (emir/karar uretmez): " + " ".join(lines) + usage,
        ["web:tavily:live_search", *[f"web:{hit.url}" for hit in result.results[:3]]],
    )


_CONTEXT_ONLY_NOTE = (
    " Bu dimensiyon karar zincirinde yalnızca kısıtlayıcı/bağlamdır — "
    "asla pozisyon büyütmez ve RiskGate'i gevşetmez."
)


def _options_answer(ctx: dict) -> tuple[str, list[str]]:
    opts = (ctx.get("deep_data") or {}).get("options") or []
    if not opts:
        return (
            "Options state'te dikkat çeken bir IV/skew rejimi yok (rejim NORMAL "
            "ya da veri doğrulanmadı) — options gate şu an kısıt üretmiyor.",
            ["deep_data:options:none"],
        )
    parts, ev = [], []
    for o in opts[:3]:
        proxy = " (25Δ skew proxy — gerçek greeks değil)" if o.get("is_proxy") else ""
        parts.append(
            f"{o['symbol']}: rejim {o['regime']}, ATM IV {o['atm_iv']}, "
            f"IV-RV {o['iv_rv_spread']}, skew {o['skew_25d']}{proxy}"
        )
        ev.append(f"options:{o['symbol']} {o['regime']}")
    return "Options zekâsı: " + " | ".join(parts) + "." + _CONTEXT_ONLY_NOTE, ev


def _volatility_answer(ctx: dict) -> tuple[str, list[str]]:
    vol = (ctx.get("deep_data") or {}).get("volatility") or []
    if not vol:
        return (
            "Realized volatilite state'te kısıtlayıcı bir rejim göstermiyor "
            "(NORMAL/LOW veya veri doğrulanmadı) — volatilite gate kısıt üretmiyor.",
            ["deep_data:volatility:none"],
        )
    parts, ev = [], []
    for v in vol[:3]:
        parts.append(
            f"{v['symbol']}/{v['timeframe']}: rejim {v['regime']}, durum "
            f"{v['vol_state']}, z-skor {v['vol_zscore']}"
        )
        ev.append(f"volatility:{v['symbol']}/{v['timeframe']} {v['regime']}")
    return (
        "Volatilite zekâsı: " + " | ".join(parts) + "." + _CONTEXT_ONLY_NOTE,
        ev,
    )


def _derivatives_answer(ctx: dict) -> tuple[str, list[str]]:
    derivs = (ctx.get("deep_data") or {}).get("derivatives") or []
    if not derivs:
        return (
            "Kripto türev verisi (funding/OI/squeeze) state'te kısıtlayıcı sinyal "
            "göstermiyor ya da doğrulanmadı — türev gate kısıt üretmiyor.",
            ["deep_data:derivatives:none"],
        )
    parts, ev = [], []
    for d in derivs[:3]:
        proxy = " (squeeze proxy — gerçek liquidation değil)" if d.get("is_proxy") else ""
        parts.append(
            f"{d['symbol']}: squeeze {d['squeeze_level']}, funding bias "
            f"{d['funding_bias']}{proxy}"
        )
        ev.append(f"derivatives:{d['symbol']} {d['squeeze_level']}")
    return "Türev zekâsı: " + " | ".join(parts) + "." + _CONTEXT_ONLY_NOTE, ev


def _rotation_answer(ctx: dict) -> tuple[str, list[str]]:
    rot = (ctx.get("deep_data") or {}).get("rotation") or {}
    if rot.get("status") != "OK":
        return (
            f"Sermaye rotasyonu şu an {rot.get('status', 'UNAVAILABLE')} — "
            "yeterli doğrulanmış veri yok, mock skor üretilmez.",
            [f"rotation:{rot.get('status', 'UNAVAILABLE')}"],
        )
    ev_lines = "; ".join(rot.get("evidence") or []) or "—"
    return (
        f"Sermaye rotasyonu: yön {rot.get('direction')} (skor {rot.get('score')}). "
        f"Kanıt: {ev_lines}.",
        [f"rotation:{rot.get('direction')} {rot.get('score')}"],
    )


def _catalyst_answer(ctx: dict) -> tuple[str, list[str]]:
    cats = (ctx.get("deep_data") or {}).get("catalysts") or []
    if not cats:
        return (
            "Doğrulanmış, yarı-ömrü dolmamış ve kısıtlayıcı bir katalizör (haber "
            "etkisi) state'te yok — catalyst gate kısıt üretmiyor.",
            ["deep_data:catalysts:none"],
        )
    parts, ev = [], []
    for c in cats[:3]:
        assets = ", ".join(c.get("affected_assets") or []) or "genel"
        parts.append(
            f"{c['event_type']} → {c['actionability']} ({assets}; yarı-ömür "
            f"{c.get('half_life_minutes')}dk)"
        )
        ev.append(f"catalyst:{c['event_type']} {c['actionability']}")
    return "Catalyst zekâsı: " + " | ".join(parts) + "." + _CONTEXT_ONLY_NOTE, ev


def _tickets_answer(ctx: dict | None = None) -> tuple[str, list[str]]:
    # Kartlar tick worker'ın yazdığı data/runtime/tickets.json'dan (ekranla aynı
    # kaynak). Eskiden var olmayan bir router değişkenini içe aktarıyordu: cevap
    # her zaman "aktif kart yok" oluyordu.
    try:
        from packages.paper import ticket

        tickets = list((ticket.load_last() or {}).get("tickets") or [])
    except Exception:
        tickets = []
    active = [t for t in tickets if t.get("status") == "active"]
    if not active:
        msg = (
            "Şu an aktif Trade Ticket (kâğıt işlem kartı) yok — yeni bir sinyal ya "
            "gate'lere takıldı ya da yön eşiğini aşamadı."
        )
        # Pozisyon var ama ticket yok → görünür çelişkiyi açıkla.
        if ctx and ctx["paper"]["open_positions"]:
            msg += (
                f" Bu arada {_positions_phrase(ctx)}; ticket sadece YENİ sinyal için "
                "üretilir, mevcut açık pozisyon ondan ayrı bir şeydir."
            )
        return (msg, ["tickets:none"])
    parts = []
    ev = []
    for t in active[:4]:
        s = t.get("summary", {}) or {}
        side_label = "AL" if t.get("side") == "long" else "SAT"
        parts.append(
            f"{t.get('symbol')} {side_label} {t.get('timeframe', '?').upper()}: "
            f"entry {s.get('entry_price')}, SL {s.get('stop_loss')}, "
            f"TP {s.get('take_profit')}, R/R 1:{s.get('rr_ratio', 0):.1f}, "
            f"güven {int((s.get('confidence_calibrated') or 0) * 100)}%"
        )
        ev.append(f"ticket:{t.get('id')}")
    return "Aktif Trade Ticket'lar: " + " | ".join(parts) + ".", ev


def _book_audit_answer() -> tuple[str, list[str]]:
    """Açık kitap yapısal denetimi (book_audit) — canlı kitaptaki mantık hatalarını
    (zıt yön, aşırı yoğunlaşma, çok-TF kopya, korelasyon kümesi, tek-yön) patron
    diline çevirir. mistake_memory yalnız kapalı işlemleri öğrenir; bu canlı kitabı
    okur."""
    from packages.learning import book_audit

    vm = book_audit.summary_viewmodel()
    lessons = vm.get("lessons") or []
    if vm.get("clean") or not lessons:
        return (
            f"Açık kitabın yapısal olarak temiz — {vm.get('open_positions', 0)} pozisyonda "
            "belirgin mantık hatası (zıt yön, aşırı yoğunlaşma, çok-TF kopya, tek-yön) yok.",
            ["book_audit:clean"],
        )
    counts = vm.get("counts") or {}
    parts = [
        f"Açık kitap denetimi: {counts.get('CRITICAL', 0)} kritik, {counts.get('WARNING', 0)} uyarı "
        f"({vm.get('open_positions', 0)} pozisyon, kitap {_money(vm.get('book_total_usd'))})."
    ]
    ev = ["book_audit:flagged"]
    for lesson in lessons[:5]:
        parts.append(f"• {lesson['title']}: {lesson['detail']} → {lesson['suggested_action']}")
        ev.append(f"book_audit:{lesson['code']}")
    parts.append(
        "Not: bu gözlem + aktif self-conflict guard; zıt-yön açılışı engellenir, "
        "diğer bulgular uyarıdır — karar zincirine ek otomatik işlem üretmez."
    )
    return " ".join(parts), ev


def _learning_answer() -> tuple[str, list[str]]:
    """Öğrenme özeti — tekrar eden zayıf kalıplar (mistake_memory) + açık kitap
    denetimi başlığı. 'ne öğrendin / kalibrasyon / tekrar eden hatam var mı' gibi."""
    from packages.learning import book_audit, mistake_memory

    mems = mistake_memory.summary()
    flagged = []
    for m in mems:
        verdict = mistake_memory._verdict_for(m, m.fingerprint)
        if verdict.action in ("AVOID", "WARNING"):
            flagged.append((m, verdict))
    parts: list[str] = []
    ev = ["learning:summary"]
    if flagged:
        top = flagged[:3]
        parts.append(
            "Tekrar eden zayıf kalıplar (kapanan işlemlerden): "
            + "; ".join(
                f"{m.fingerprint} (win %{m.win_rate * 100:.0f}, {v.action.lower()})" for m, v in top
            )
            + "."
        )
        ev += [f"mistake:{m.fingerprint}" for m, _ in top]
    else:
        parts.append(
            "Kapanan işlemlerde tekrar eden belirgin hata kalıbı yok "
            "(yeterli veri yok ya da win-rate kabul edilebilir)."
        )
    vm = book_audit.summary_viewmodel()
    counts = vm.get("counts") or {}
    if not vm.get("clean"):
        parts.append(
            f"Açık kitapta {counts.get('CRITICAL', 0)} kritik / {counts.get('WARNING', 0)} uyarı "
            "yapısal bulgu var — ayrıntı için 'kitap denetimi' diyebilirsin."
        )
        ev.append("book_audit:has_findings")
    else:
        parts.append("Açık kitap yapısal olarak temiz.")
    return " ".join(parts), ev


def _notifications_answer() -> tuple[str, list[str]]:
    items = list_notifications(limit=8, unread_only=False)
    if not items:
        return ("Henüz bildirim yok.", ["notifications:none"])
    parts = []
    ev = []
    for n in items[:5]:
        prefix = "[okunmadı] " if not n.ack else ""
        parts.append(f"{prefix}{n.title} — {n.body_short}")
        ev.append(f"notif:{n.id}")
    return "Son bildirimler: " + " | ".join(parts) + ".", ev


# Bekleyen manuel emir (tek-owner sistem; süreç ömrü). Brain yön sorduğunda burada
# saklanır; sonraki "al/sat" mesajı bununla tamamlanır. 3 dk sonra geçersiz.
_PENDING_ORDER: dict | None = None
_PENDING_TTL_SEC = 180

# Sohbetten kâğıt işlemi onay koduyla (owner kararı 17 Kasım 2026). Komut önce
# öneriye döner; işlem yalnız "onayla <kod>" ile yapılır. Kod tek kullanımlık,
# 2 dk geçerli ve yalnız önerinin göründüğü sohbetten kabul edilir: istemcinin
# gönderdiği geçmişin son ajan cevabı "Onay kodu <kod>" ile başlamalı. Kod metnin
# başında durur; istemci her turun ilk 500 karakterini gönderir. Öneri deposu ve onay
# kuralı ekranla ortak komut servisinde (packages/commands, sv_command).
_CONFIRM_RE = re.compile(r"^\s*onayla\s+(\d{4})\s*[.!]*\s*$")

# Soru, danışma ve dilek cümleleri hiçbir zaman işlem değildir ("ETH'yi yarıya
# kadar satmalı mıyım?", "BTC ters çevirir mi sence?", "gümüşte %50 kapatsam mı?").
_QUESTION_RE = re.compile(
    r"\?|\b(?:m[ıiuü](?:yım|yim|yum|yüm|sın|sin|sun|sün|yız|yiz|yuz|yüz|dır|dir|dur|dür)?"
    r"|sence|acaba|neden|niye|nasıl|olur|olsa|olabilir|gerekir"
    r"|alsam|satsam|açsam|acsam|kapatsam|eklesem|artırsam|arttırsam|büyütsem|çevirsem"
    r"|alsak|satsak|açsak|kapatsak|açalım mı|acalim mi"
    r"|\w*(?:malı|meli)(?:yım|yim|yız|yiz)?)\b"
)


def _is_question(folded: str) -> bool:
    return _QUESTION_RE.search(folded) is not None


def _propose(kind: str, payload: dict, summary: str, tag: str, message: str) -> tuple[str, list[str]]:
    code = commands.prepare(kind, payload, source="chat", message=message)
    return (
        f"Onay kodu {code}. {summary} Yapmamı istiyorsan 2 dakika içinde 'onayla {code}' yaz; "
        "başka bir şey yazarsan hiçbir işlem yapılmaz.",
        [tag],
    )


def _confirm(code: str, history: list[dict] | None) -> tuple[str, list[str]]:
    invalid = ("Bu onay kodu geçersiz ya da süresi dolmuş; hiçbir işlem yapılmadı. Komutu yeniden yaz.",
               ["confirm:invalid"])
    if commands.peek(code, source="chat") is None:
        return invalid
    last_agent = next(
        (str((t or {}).get("text") or "") for t in reversed(history or []) if (t or {}).get("role") == "agent"),
        "",
    )
    if not last_agent.lstrip().startswith(f"Onay kodu {code}"):
        return ("Bu kod bu sohbette verilmedi; hiçbir işlem yapılmadı.", ["confirm:foreign"])
    done = commands.confirm(code, source="chat")  # tek kullanımlık: yürütmeden ÖNCE düşer
    if done is None:
        return invalid
    prop, (text, evidence) = done
    return text, [*evidence, f"confirmed:{prop['message']}"]


def _bare_side(folded: str) -> str | None:
    f = folded.strip().rstrip(".!? ").strip()
    if f in ("al", "alış", "alis", "long", "buy", "alalım", "alalim", "uzun"):
        return "long"
    if f in ("sat", "satış", "satis", "short", "sell", "kısa", "kisa"):
        return "short"
    return None


def _parse_amount(folded: str) -> float | None:
    """'10 bin', '10k', '10000', '10.000' → dolar tutarı."""
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(bin|k|milyon|m)\b", folded)
    if m:
        # Çarpan dalında nokta ONDALIK'tır (2.5 bin = 2500), thousand-sep değil.
        base = float(m.group(1).replace(",", "."))
        return base * (1_000_000 if m.group(2) in ("milyon", "m") else 1000)
    m = re.search(r"(\d[\d.\s]{2,}\d|\d{3,})", folded)
    if m:
        digits = re.sub(r"[.\s]", "", m.group(1))
        if digits.isdigit():
            return float(digits)
    return None


_PRICE_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:dolar|usd|\$)?\s*['’`]?(?:dan|den|tan|ten)\b")


def _parse_entry_price(folded: str) -> float | None:
    """'56 dolardan' / '56'dan' / '56 seviyesinden' → giriş (tetik) fiyatı."""
    m = _PRICE_RE.search(folded)
    if m:
        return float(m.group(1).replace(",", "."))
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:seviye|fiyat)", folded)
    if m:
        return float(m.group(1).replace(",", "."))
    return None


def _parse_manual_order(folded: str) -> dict | None:
    """Owner emri mi? (sembol + tutar + emir niyeti). side belirsizse None döner
    (sorulur). entry_price varsa limit/stop, yoksa market. Dönen: {symbol, side,
    size_usd, entry_price}."""
    # Soru/olasılık cümleleri emir değildir. Özellikle "2000 dolar BTC alsam
    # ne olur?" gibi bir danışma sorusu, sembol+tutar+"al" eşleşmesiyle canlı
    # paper pozisyonuna dönüşmemelidir. Emir yalnız açık ve doğrudan bir komut
    # olarak yazıldığında ayrıştırılır; yönün sonradan sorulması (_PENDING_ORDER)
    # mevcut kontrollü akışta devam eder.
    if _is_question(folded):
        return None
    if not re.search(r"\b(al|sat|aç|ac|emir|pozisyon|işlem aç|islem ac|long|short|buy|sell)\b", folded):
        return None
    sym = _detect_analyze_symbol(folded)
    price = _parse_entry_price(folded)
    # Tutar: fiyat token'ını ('56 dolardan') çıkardıktan sonra ara — karışmasın.
    amt = _parse_amount(_PRICE_RE.sub(" ", folded) if price else folded)
    if sym is None or amt is None:
        return None
    side: str | None = None
    if "satın al" in folded or "satin al" in folded or "satınal" in folded:
        side = "long"
    elif re.search(r"\bsat\w*\b|\bshort\b|\bsell\b", folded):
        side = "short"
    elif re.search(r"\bal\b|\blong\b|\bbuy\b", folded):
        side = "long"
    return {"symbol": sym, "side": side, "size_usd": amt, "entry_price": price}


def _manual_order_answer(parsed: dict) -> tuple[str, list[str]]:
    from packages.paper import manual_order

    sym = parsed["symbol"]
    size = parsed["size_usd"]
    side = parsed["side"]
    price = parsed.get("entry_price")
    if side is None:
        global _PENDING_ORDER
        _PENDING_ORDER = {"symbol": sym, "size": size, "price": price, "ts": time.time()}
        return (
            f"{sym} için {size:.0f} dolarlık emir anladım ama yönü belirsiz — "
            "alış mı satış mı? 'al' ya da 'sat' diye yaz.",
            ["manual_order:need_side"],
        )
    try:
        r = manual_order.place(symbol=sym, side=side, size_usd=size, entry_price=price)
    except manual_order.ManualOrderError as exc:
        return (f"Emir açılamadı: {exc}.", ["manual_order:rejected"])
    yon = "alış" if r["side"] == "long" else "satış"
    if r["kind"] == "market":
        return (
            f"Emrini açtım (patron yetkisiyle, risk kapısını geçtim): {r['symbol']} {yon}, "
            f"{r['size_usd']:.0f} dolar, giriş {r['entry_price']:.2f}. "
            f"Zarar-kes {r['sl']:.2f}, kâr-al {r['tp']:.2f}. Kâğıt üzerinde pozisyon — gerçek emir yok.",
            [f"manual_order:{r['position_id']}"],
        )
    tip = "limit" if r["kind"] == "limit" else "stop"
    return (
        f"Bekleyen {tip} emri kurdum: {r['symbol']} {yon}, {r['size_usd']:.0f} dolar, "
        f"tetik fiyatı {r['trigger_price']:.2f} (şu an {r['market']:.2f}). "
        f"Fiyat tetiğe gelince otomatik açılacak. 'emirleri listele' / 'iptal et' diyebilirsin.",
        [f"pending_order:{r['order_id']}"],
    )


def _order_proposal(parsed: dict, message: str) -> tuple[str, list[str]]:
    """Manuel emir komutu → öneri (yön belirsizse önce yön sorulur)."""
    if parsed.get("side") is None:
        return _manual_order_answer(parsed)
    yon = "alış" if parsed["side"] == "long" else "satış"
    price = parsed.get("entry_price")
    nasil = f"tetik fiyatı {price:.2f} olan bekleyen emir" if price else "piyasa fiyatından"
    summary = f"{parsed['symbol']} {yon}, {parsed['size_usd']:.0f} dolar, {nasil} açacağım."
    return _propose("order", parsed, summary, "manual_order:proposed", message)


def _parse_pct(folded: str) -> float | None:
    """'%2' / 'yüzde 2' / '2%' / '1.5' → yüzde değeri (2 = %2)."""
    m = re.search(r"%\s*(\d+(?:[.,]\d+)?)|yüzde\s*(\d+(?:[.,]\d+)?)|(\d+(?:[.,]\d+)?)\s*%", folded)
    if m:
        return float(next(g for g in m.groups() if g).replace(",", "."))
    m = re.search(r"\b(\d+(?:[.,]\d+)?)\b", folded)
    return float(m.group(1).replace(",", ".")) if m else None


def _parse_position_op(folded: str) -> dict | None:
    """Pozisyon yönetimi komutu (sembol şart). op: flip|trailing|partial|scale|sltp.
    Soru cümlesi komut değildir (None)."""
    if _is_question(folded):
        return None
    sym = _detect_analyze_symbol(folded)
    if sym is None:
        return None
    if re.search(r"ters[ie]?\s*çevir|tersine|\bflip\b|yönünü değiştir", folded):
        return {"op": "flip", "ref": sym}
    if re.search(r"trailing|takip stop|iz süren|takip eden stop", folded):
        pct = _parse_pct(folded)
        return {"op": "trailing", "ref": sym, "pct": pct}
    if re.search(r"\bekle\b|arttır|artır|büyüt|üstüne ekle|scale", folded):
        amt = _parse_amount(folded)
        return {"op": "scale", "ref": sym, "size_usd": amt}
    if re.search(r"kapat|sat|azalt|küçült", folded) and re.search(
        r"yarı|çeyrek|%|yüzde|kısmi|partial|\d", folded
    ):
        if "yarı" in folded:
            return {"op": "partial", "ref": sym, "fraction": 0.5}
        if "çeyrek" in folded:
            return {"op": "partial", "ref": sym, "fraction": 0.25}
        if re.search(r"%|yüzde", folded):
            pct = _parse_pct(folded)
            return {"op": "partial", "ref": sym, "fraction": (pct / 100) if pct else None}
        amt = _parse_amount(folded)
        if amt is not None:
            return {"op": "partial", "ref": sym, "size_usd": amt}
    if re.search(r"\bstop\b|\bsl\b|zarar.?kes|stop.?loss", folded):
        return {"op": "sltp", "ref": sym, "sl": _parse_amount(folded)}
    if re.search(r"\btp\b|kar.?al|kâr.?al|take.?profit|hedef", folded):
        return {"op": "sltp", "ref": sym, "tp": _parse_amount(folded)}
    return None


def _position_op_answer(p: dict) -> tuple[str, list[str]]:
    from packages.paper import position_ops as PO

    ref = p["ref"]
    op = p["op"]
    try:
        if op == "flip":
            r = PO.flip(ref)
            yon = "alış" if r["new_side"] == "long" else "satış"
            return (
                f"{r['symbol']} pozisyonunu ters çevirdim → şimdi {yon}, {r['size_usd']:.0f} dolar, "
                f"giriş {r['entry_price']:.2f}. Kapanan kâr-zarar {r['closed_pnl_usd']:.2f} dolar.",
                ["pos_op:flip"],
            )
        if op == "trailing":
            if not p.get("pct"):
                return ("Trailing mesafesini yüzde olarak yaz (ör. '%2').", ["pos_op:need_pct"])
            r = PO.set_trailing(ref, distance_pct=p["pct"] / 100)
            return (
                f"{r['symbol']} pozisyonuna takip eden stop ekledim: %{p['pct']:.1f} "
                f"(tepe {r['trail_peak']:.2f}). Lehe gidince kârı kilitler.",
                ["pos_op:trailing"],
            )
        if op == "scale":
            if not p.get("size_usd"):
                return ("Ne kadar ekleyeyim? Tutarı yaz (ör. '2 bin').", ["pos_op:need_amt"])
            r = PO.scale_in(ref, p["size_usd"])
            return (
                f"{r['symbol']} pozisyonuna ekledim → yeni boyut {r['size_usd']:.0f} dolar, "
                f"ortalama giriş {r['avg_entry']:.2f}.",
                ["pos_op:scale"],
            )
        if op == "partial":
            r = PO.partial_close(ref, fraction=p.get("fraction"), size_usd=p.get("size_usd"))
            return (
                f"{r['symbol']} pozisyonundan {r['closed_usd']:.0f} dolar kapattım "
                f"(kâr-zarar {r['pnl_usd']:.2f}). Kalan {r['remaining_usd']:.0f} dolar.",
                ["pos_op:partial"],
            )
        if op == "sltp":
            r = PO.modify_sltp(ref, sl=p.get("sl"), tp=p.get("tp"))
            return (
                f"{r['symbol']} pozisyonunu güncelledim: zarar-kes {r['sl']}, kâr-al {r['tp']}.",
                ["pos_op:sltp"],
            )
    except PO.PositionOpError as exc:
        return (f"İşlem yapılamadı: {exc}.", ["pos_op:rejected"])
    return ("Komutu anlayamadım.", ["pos_op:unknown"])


def _position_op_proposal(p: dict, message: str) -> tuple[str, list[str]]:
    """Pozisyon komutu → öneri. Eksik bilgi varsa önce o sorulur (öneri açılmaz)."""
    ref, op = p["ref"], p["op"]
    if op == "trailing" and not p.get("pct"):
        return ("Trailing mesafesini yüzde olarak yaz (ör. '%2').", ["pos_op:need_pct"])
    if op in ("scale", "partial") and not (p.get("size_usd") or p.get("fraction")):
        return ("Tutarı ya da oranı yaz (ör. '2 bin' ya da '%50').", ["pos_op:need_amt"])
    if op == "sltp" and p.get("sl") is None and p.get("tp") is None:
        return ("Fiyatı yaz (ör. 'BTC stop 95000').", ["pos_op:need_amt"])
    if op == "flip":
        summary = f"{ref} pozisyonunu kapatıp aynı boyutla ters yönde açacağım (RiskGate'ten geçerse)."
    elif op == "trailing":
        summary = f"{ref} pozisyonuna %{p['pct']:.1f} takip eden stop koyacağım."
    elif op == "scale":
        summary = f"{ref} pozisyonuna {p['size_usd']:.0f} dolar ekleyeceğim (RiskGate'ten geçerse)."
    elif op == "partial" and p.get("fraction"):
        summary = f"{ref} pozisyonunun %{p['fraction'] * 100:.0f}'ini kapatacağım."
    elif op == "partial":
        summary = f"{ref} pozisyonundan {p['size_usd']:.0f} dolar kapatacağım."
    else:
        parts = [f"zarar-kes {p['sl']}" if p.get("sl") is not None else "",
                 f"kâr-al {p['tp']}" if p.get("tp") is not None else ""]
        summary = f"{ref} pozisyonunda {' ve '.join(x for x in parts if x)} yapacağım."
    return _propose("pos_op", p, summary, "pos_op:proposed", message)


def _cancel_answer(payload: dict) -> tuple[str, list[str]]:
    from packages.paper import manual_order

    if payload.get("all"):
        n = manual_order.cancel_all()
        return (f"{n} bekleyen emrin tümünü iptal ettim.", ["pending:cancel_all"])
    if manual_order.cancel(payload["id"]):
        return (f"{payload['id']} numaralı bekleyen emri iptal ettim.", ["pending:cancel"])
    return (f"{payload['id']} numaralı bekleyen emir artık yok.", ["pending:cancel_gone"])


def _pending_orders_answer(folded: str, message: str = "") -> tuple[str, list[str]]:
    from packages.paper import manual_order

    # İptal mi? (soru cümlesi iptal etmez; iptal de onay kodu ister)
    if re.search(r"\bipt[ae]l\b|\bvazgeç\b|\bsil\b|\bkaldır\b", folded) and not _is_question(folded):
        if re.search(r"\b(hep|tüm|tum|hepsi)\w*\b", folded):
            return _propose("cancel", {"all": True}, "Bekleyen emirlerin tümünü iptal edeceğim.",
                            "pending:proposed", message)
        # tek id
        m = re.search(r"\b([0-9a-f]{6,10})\b", folded)
        if m and any(o["id"] == m.group(1) for o in manual_order.list_pending()):
            return _propose("cancel", {"id": m.group(1)},
                            f"{m.group(1)} numaralı bekleyen emri iptal edeceğim.", "pending:proposed", message)
        return (
            "Hangi emri iptal edeyim? 'tümünü iptal' ya da emir numarasını yaz "
            "('emirleri listele' ile görebilirsin).",
            ["pending:cancel_need_id"],
        )
    # Listele
    orders = manual_order.list_pending()
    if not orders:
        return ("Bekleyen emrin yok.", ["pending:none"])
    lines = []
    for o in orders[:8]:
        yon = "alış" if o["side"] == "long" else "satış"
        lines.append(
            f"{o['id']}: {o['symbol']} {yon} {o['size_usd']:.0f}$, "
            f"{o['order_type']} tetik {o['trigger_price']:.2f}"
        )
    return ("Bekleyen emirler: " + " | ".join(lines), ["pending:list"])


def _grounded_answer(message: str, ctx: dict, history: list[dict] | None = None) -> tuple[str, list[str]]:
    folded = message.casefold()
    confirm = _CONFIRM_RE.match(folded)
    if confirm is not None:
        return _confirm(confirm.group(1), history)
    symbol = _detect_symbol(folded)
    timeframe = _detect_timeframe(folded)
    # Bekleyen emir + sadece yön ("al"/"sat") → önceki emri tamamla (chat hafızası).
    global _PENDING_ORDER
    if _PENDING_ORDER is not None:
        bs = _bare_side(folded)
        if bs and (time.time() - _PENDING_ORDER["ts"] < _PENDING_TTL_SEC):
            order = {
                "symbol": _PENDING_ORDER["symbol"],
                "side": bs,
                "size_usd": _PENDING_ORDER["size"],
                "entry_price": _PENDING_ORDER.get("price"),
            }
            _PENDING_ORDER = None
            return _order_proposal(order, message)
        if time.time() - _PENDING_ORDER["ts"] >= _PENDING_TTL_SEC:
            _PENDING_ORDER = None
    # Owner manuel emir — "BTC'ye 10 bin al" gibi komut. EN ÖNCE (action niyeti).
    # Kâğıt durumunu değiştiren her komut önce öneridir; "onayla <kod>" ile yapılır.
    manual = _parse_manual_order(folded)
    if manual is not None:
        return _order_proposal(manual, message)
    # Bekleyen emirleri listele / iptal.
    if re.search(r"bekleyen emir|emirleri|emir listele|açık emir|acik emir", folded) or (
        re.search(r"\bipt[ae]l\b", folded) and "emir" in folded
    ):
        return _pending_orders_answer(folded, message)
    # Pozisyon yönetimi — SL/TP, trailing, kısmi kapat, scale-in, flip.
    pos_op = _parse_position_op(folded)
    if pos_op is not None:
        return _position_op_proposal(pos_op, message)
    if any(k in folded for k in ("ticket", "tiket", "sinyal listesi", "aktif sinyal")):
        return _tickets_answer(ctx)
    if any(k in folded for k in ("bildirim", "notification", "uyarı", "uyari", "alarm")):
        return _notifications_answer()
    memory = system_memory.answer(message)
    if memory is not None:
        return memory
    # Açık kitap yapısal denetimi (book_audit) — canlı kitaptaki mantık hataları.
    if any(
        k in folded
        for k in ("kitap denet", "yapısal", "yapisal", "kendine karşı", "kendine karsi",
                  "self-conflict", "self conflict", "zıt yön", "zit yon", "yoğunlaş",
                  "yogunlas", "kitabımda", "kitabimda", "mantık hata", "mantik hata",
                  "aşırı pozisyon", "asiri pozisyon", "çok tf", "cok tf", "tek yön", "tek yon")
    ):
        return _book_audit_answer()
    # Öğrenme / kalibrasyon / tekrar eden hata özeti.
    if any(
        k in folded
        for k in ("ne öğrendin", "ne ogrendin", "öğrenme", "ogrenme", "tekrar eden hata",
                  "mistake", "hata hafıza", "hata hafiza", "kalibrasyon", "calibration",
                  "neyi öğrendin", "neyi ogrendin")
    ):
        return _learning_answer()
    # Fırsat / en yakın aday — sembolden bağımsız "işleme yakın olan ne?" sorusu.
    if any(
        k in folded
        for k in ("fırsat", "firsat", "opportunity", "en yakın aday", "en yakin aday",
                  "yakın aday", "yakin aday", "aday hangi", "işleme yakın", "isleme yakin")
    ):
        return _opportunity_answer(ctx)
    if _is_live_web_question(folded):
        return _web_news_answer(message, ctx)
    if any(k in folded for k in ("haber", "news", "manşet", "manset", "başlık", "baslik")):
        return _news_answer(ctx)
    if any(k in folded for k in ("eksik", "missing", "hangi veri")):
        return _missing_data_answer(ctx)
    # Ana engel soruları genel bültene düşmemeli: kullanıcı aynı cevapta
    # karar matrisi, RiskGate ve etkilenmiş adayları görmeli.
    if any(
        k in folded
        for k in (
            "en büyük engel", "en buyuk engel", "ana engel", "ne engelliyor",
            "işlem açmıyor", "islem acmiyor", "işlem açılmıyor", "islem acilmiyor",
            "pozisyon açılmıyor", "pozisyon acilmiyor", "neden işlem yok",
            "neden islem yok", "neden pozisyon yok",
        )
    ):
        return _main_blocker_answer(ctx)
    # v2.7 deep-data niyetleri (RiskGate/why fallback'inden ÖNCE — "volatility
    # neden kısıtladı?" gibi sorular ilgili dimensiyona gitsin).
    if any(k in folded for k in ("options", "opsiyon", "skew", "implied", "term structure")):
        return _options_answer(ctx)
    if any(k in folded for k in ("volatilite", "volatility", "oynaklık", "realized vol", "vol rejim")):
        return _volatility_answer(ctx)
    if any(k in folded for k in ("türev", "turev", "derivative", "funding", "open interest", "squeeze")):
        return _derivatives_answer(ctx)
    if any(k in folded for k in ("rotasyon", "rotation", "sermaye akış", "capital rotation")):
        return _rotation_answer(ctx)
    if any(k in folded for k in ("katalizör", "katalizor", "catalyst", "haber etkisi", "yarı ömür", "half-life", "half life")):
        return _catalyst_answer(ctx)
    if any(
        k in folded
        for k in ("riskgate", "risk gate", "risk kapısı", "risk kapisi", "engelledi",
                  "engelliyor", "engelle", "blocked", "ne durduruyor", "ne engel")
    ):
        return _risk_gate_answer(ctx)
    # Geçici teknik analiz: desteklenen sembol + analiz niyeti, VEYA işlem
    # evreni dışı bir sembol (onun için "neden işlem yok" mantığı yoktur).
    analyze_sym = _detect_analyze_symbol(folded)
    if analyze_sym and any(k in folded for k in _SR_INTENT):
        return _support_resistance_answer(analyze_sym)
    if analyze_sym and (
        any(k in folded for k in _ANALYZE_INTENT) or analyze_sym not in _TRADE_UNIVERSE
    ):
        return _asset_analysis_answer(analyze_sym)
    if symbol and any(
        k in folded for k in ("neden", "niye", "açmadın", "açılmadı", "hold", "why")
    ):
        return _why_no_trade_answer(ctx, symbol, timeframe)
    # Sembolsüz "neden işlem yok / ne bekliyorsun" → genel bekleme gerekçesi.
    if any(
        k in folded
        for k in ("bekliyor", "ne yapıyor", "waiting", "durum ne", "niye işlem",
                  "niye islem")
    ):
        return _waiting_answer(ctx)
    # Çıplak sembol (niyet eşleşmedi): kullanıcı büyük ihtimalle o varlığın
    # durumunu/verisini istiyor → teknik analiz. "Neden açmadın?" tarzı sorular
    # yukarıda symbol+neden dalında zaten yakalanıyor.
    if symbol:
        return _asset_analysis_answer(symbol)
    # Hiçbir niyet eşleşmedi → genel durum özeti. "intent:overview" işareti,
    # answer() içinde LLM'e "soruya özel kural bulunamadı; soruyu bağlam
    # JSON'undan kendin yanıtla" talimatına dönüşür — her eşleşmeyen sorunun
    # aynı bülteni papağanlaması bu yüzden biter.
    text, ev = _overview_answer(ctx)
    return text, [*ev, "intent:overview"]


# LLM'in "veri yok" tarzı reddi — canlı web bulgusu varken bu PROVABLY yanlış.
_DENIAL_MARKERS = (
    "veri yok", "bilgi yok", "haber yok", "veri bulunam", "bilgi bulunam",
    "no data", "no information", "elimde", "bulunmuyor",
)


def _llm_dropped_findings(llm_text: str, grounded: str, live_evidence: bool) -> bool:
    """Zayıf/itaatsiz LLM, deterministik yanıttaki GERÇEK bulguları çöpe atıp
    'veri yok' dediyse True. Yalnız canlı web bulgusu VARKEN (live_evidence) ve
    deterministik yanıt kendisi 'yok' demiyorken tetiklenir — yüksek isabet, düşük
    yanlış-pozitif (örn. 'açık pozisyonun yok' gibi meşru cevapları vurmaz)."""
    if not live_evidence:
        return False
    low = llm_text.casefold()
    grounded_low = grounded.casefold()
    said_denial = any(m in low for m in _DENIAL_MARKERS)
    grounded_has_findings = not any(m in grounded_low for m in _DENIAL_MARKERS)
    return said_denial and grounded_has_findings


# Sohbet geçmişi: prompt'a giren tur/karakter sınırı (bağlam şişmesin).
_HISTORY_MAX_TURNS = 8
_HISTORY_MAX_CHARS = 300

# Chat üretim sıcaklığı — 0.2 şablon gibi tekrar eden cümleler üretiyordu;
# persona raporları (report.py) 0.2'de kalır, sohbet biraz daha doğal akar.
_CHAT_TEMPERATURE = 0.6

# Cache anahtar sürümü — prompt/yönlendirme değişince artır ki file-backed
# cache'teki (2 saat TTL) eski üsluptaki cevaplar dönmesin.
_PROMPT_VERSION = "v6-context-is-data"

# Side-effect'li owner komutları (emir aç/iptal, pozisyon op'u): cevap
# DETERMİNİSTİK kalır, LLM parafrazına GİRMEZ — sayı/SL-TP bozulmaz, cevap
# anında döner (owner şikayeti 2026-07-03: chat "1. sınıf his" vermiyor).
_DETERMINISTIC_EVIDENCE_PREFIXES = ("manual_order:", "pending_order:", "pending:", "pos_op:", "confirm:")
# Bu etiketler soru/eksik bilgi demektir, kâğıt durumunu değiştirmez; geri kalan
# her komut etiketi (yeni eklenenler dahil) denetim kaydına düşer.
_CHAT_NO_EFFECT = frozenset({
    "manual_order:need_side", "pos_op:need_pct", "pos_op:need_amt", "pos_op:unknown",
    "pending:cancel_need_id", "pending:none", "pending:list",
    # Öneri henüz işlem değildir; işlem "onayla <kod>" ile yapılınca kayda girer.
    "manual_order:proposed", "pos_op:proposed", "pending:proposed",
})
# Geçersiz/başka sohbetten onay denemesi de kayda "failed" olarak girer.
_CHAT_REJECTED = frozenset({"manual_order:rejected", "pos_op:rejected", "confirm:invalid", "confirm:foreign"})


def _audit_chat_command(message: str, evidence: list[str]) -> None:
    """Sohbetten çalışan kâğıt komutlarını denetim kaydına yazar.

    HTTP katmanı /chat'i komut saymaz (sohbetin çoğu soru); emir aç/iptal ve
    pozisyon işlemleri ise burada, gerçekleştikleri yerde kayda girer.
    """
    # Onaylanan işlemde kayıt, onaylanan komutun kendisini de taşır.
    origin = next((e[len("confirmed:"):] for e in evidence if e.startswith("confirmed:")), None)
    text = f"{origin} ({message.strip()})" if origin else message
    for tag in evidence:
        if not tag.startswith(_DETERMINISTIC_EVIDENCE_PREFIXES) or tag in _CHAT_NO_EFFECT:
            continue
        compliance.record_event(
            action="CHAT_COMMAND",
            detail={"result": tag, "message": text[:200]},
            actor="chat",
            outcome="failed" if tag in _CHAT_REJECTED else "ok",
        )


def _screen(message: str) -> dict | None:
    """Injection guard — reddedildiyse hazır ChatResponse döner, yoksa None."""
    refusal = guard.screen(message)
    if refusal is None:
        return None
    return {
        "answer": refusal,
        "refused": True,
        "evidence_used": ["safety:prompt_injection_guard"],
        "llm": {"mode": llm_client.get_mode(), "model": None, "source": "guard",
                "cached": False},
    }


def _history_messages(history: list[dict] | None) -> list[dict]:
    """Son konuşma turlarını GERÇEK rollerle mesaj listesine çevirir.

    Yalnızca anlatım bağlamıdır — karar zincirine girmez. Kullanıcı turları
    injection guard'dan geçirilir; şüpheli tur sessizce atlanır.
    """
    msgs: list[dict] = []
    for turn in (history or [])[-_HISTORY_MAX_TURNS:]:
        role = str((turn or {}).get("role") or "")
        text = " ".join(str((turn or {}).get("text") or "").split())[:_HISTORY_MAX_CHARS]
        if not text or role not in ("user", "agent"):
            continue
        if role == "user" and guard.screen(text) is not None:
            continue
        msgs.append({"role": "user" if role == "user" else "assistant", "content": text})
    return msgs


# src_llm (owner kararı 1 Aralık 2026, local_private): kişisel defter içeren soru/cevap yalnız
# yerel modele gider. Kanıt etiketi, soru, deterministik cevap ya da geçmiş defterden söz
# ediyorsa özeldir (temkinli: şüphede özel). Özel olmayan sorularda uzak sağlayıcı yalnız
# defter alanları çıkarılmış bağlamı görür.
_PRIVATE_EVIDENCE_PREFIXES = ("paper:", "paper_audit:", "mistake:", "outcome:", "learning:", "notif:",
                              "notifications:", "decision_log:", "ticket", "intent:overview")
# Kullanıcının yazdığı metin için geniş, sistemin yazdığı metin için dar (kalıp cümleler
# "asla pozisyon büyütmez" gibi defter bilgisi taşımaz).
_PRIVATE_WORDS = re.compile(r"pozisyon|portf[oö]y|bakiye|kasa(?:m|n|da|nda|mda)?|equity|pnl|k[aâ]r[ıi]m|zarar|"
                            r"işlem(?:ler)?im|islem(?:ler)?im|defter|hesab|position|portfolio|balance", re.I)
_PRIVATE_MARKERS = re.compile(r"pozisyonun|kasada|portföy tarafında", re.I)


def _is_private(message: str, evidence: list[str], grounded: str, hist_msgs: list[dict]) -> bool:
    if any(e.startswith(p) for e in evidence for p in _PRIVATE_EVIDENCE_PREFIXES):
        return True
    user_text = " ".join([message, *(m["content"] for m in hist_msgs if m.get("role") == "user")])
    system_text = " ".join([grounded, *(m["content"] for m in hist_msgs if m.get("role") != "user")])
    return bool(_PRIVATE_WORDS.search(user_text) or _PRIVATE_MARKERS.search(system_text))


def _prepare(message: str, history: list[dict] | None) -> dict:
    """Ortak hazırlık — _grounded_answer TAM 1 KEZ çalışır (side-effect güvenliği).

    answer() ve stream_answer() aynı hazırlığı paylaşır; fallback dallarında hep
    buradaki grounded kullanılır, ikinci çağrı YAPILMAZ (manuel emir çifte açılmasın).
    """
    ctx = ctx_mod.build_canonical_context()
    grounded, evidence = _grounded_answer(message, ctx, history)
    _audit_chat_command(message, evidence)
    live_evidence = any(e.startswith("web:tavily") or e.startswith("web:http") for e in evidence)
    hist_msgs = _history_messages(history)
    mode = llm_client.get_mode()
    digest = ctx_mod.context_digest(ctx)
    msg_hash = hashlib.sha1(message.casefold().strip().encode("utf-8")).hexdigest()[:12]
    hist_text = "\n".join(f"{m['role']}: {m['content']}" for m in hist_msgs)
    hist_hash = (
        f"|h:{hashlib.sha1(hist_text.encode('utf-8')).hexdigest()[:8]}" if hist_text else ""
    )
    live_bucket = f"|live:{int(time.time() // 900)}" if live_evidence else ""
    return {
        "ctx": ctx,
        "grounded": grounded,
        "evidence": evidence,
        "live_evidence": live_evidence,
        "generic": "intent:overview" in evidence,
        "private": _is_private(message, evidence, grounded, hist_msgs),
        "deterministic_only": any(
            e.startswith(p) for e in evidence for p in _DETERMINISTIC_EVIDENCE_PREFIXES
        ),
        "hist_msgs": hist_msgs,
        "mode": mode,
        "cache_key": f"chat|{_PROMPT_VERSION}|{mode}|{digest}|{msg_hash}{hist_hash}{live_bucket}",
        "base": {
            "refused": False,
            "evidence_used": evidence,
            "snapshot_id": ctx["snapshot_id"],
        },
    }


def _no_client_reason(prep: dict) -> str:
    if prep["mode"] == "off":
        return "llm_off"
    return "private_local_only" if prep.get("private", False) else "no_api_key"


def _fallback_response(prep: dict, reason: str, model: str | None = None) -> dict:
    return {
        **prep["base"],
        "answer": prep["grounded"],
        "llm": {"mode": prep["mode"], "model": model, "source": "fallback",
                "cached": False, "fallback_reason": reason},
    }


def _prompt_context(ctx: dict, private: bool = False) -> str:
    """LLM bağlamında karar kodlarını kullanıcı diline çevir.

    Ham kodlar API evidence alanında kalır; modelin prompt'una girmeleri, modelin
    bunları cevapta aynen tekrarlamasına ve kullanıcıyı kodlarla karşılamasına yol
    açıyordu. Derin kopya, karar state'ini ve golden replay'i değiştirmez.
    """
    safe = copy.deepcopy(ctx if private else ctx_mod.public_context(ctx))
    matrix = safe.get("matrix") or {}
    matrix["blocked_by_reasons"] = _humanized_blockers(matrix.get("blocked_by_reasons") or [])
    for key in ("top_cells", "candidate_vs_final_diffs"):
        for cell in matrix.get(key) or []:
            cell["blocked_by"] = _humanized_blockers(cell.get("blocked_by") or [])
    safe["matrix"] = matrix
    return ctx_mod.context_for_prompt(safe)


def _chat_messages(prep: dict, message: str) -> list[dict]:
    """LLM'e giden GERÇEK çok-turlu mesaj dizisi: system + history + final user.

    Grounded bulgular final user mesajında FAKT bloğu olarak verilir — LLM'e hazır
    cümle değil ham fakt taşırız; cevabı soruya göre kendisi kurar.
    """
    live = prep["live_evidence"]
    source_label = (
        "STATE BAGLAMI + deterministik bulgularda kaynak URL'leri verilen CANLI WEB BULGULARI"
        if live else "STATE BAGLAMI"
    )
    scope_rule = (
        "Yanitini YALNIZCA state baglami ve kaynakli web bulgularina dayandir."
        if live else "Yanitini YALNIZCA bu state baglamina dayandir."
    )
    if prep["generic"]:
        findings_label = (
            "Soruya ozel kural eslesmedi; asagidaki metin yalnizca GENEL durum ozetidir"
        )
        task_rule = (
            "SORUYU yukaridaki state baglamindaki (JSON) verilerden KENDIN yanitla; "
            "genel ozeti ancak soruyla dogrudan ilgiliyse kullan, olduğu gibi tekrarlama. "
            "Soru state ile cevaplanamiyorsa bunu durustce soyle ve state'in soru hakkinda "
            "soyleyebildigi en yakin bilgiyi ver."
        )
    else:
        findings_label = "FAKTLER — sistemin bu soru icin topladigi kanit-temelli bulgular"
        task_rule = (
            "FAKTLER'deki somut bilgiyi (baslik, sayi, kaynak) MUTLAKA koru ama fakt "
            "metnini kelime kelime kopyalama; ayni bilgiyi SORUYA cevap olacak sekilde "
            "kendi dogal cumlelerinle yaz. Fakt varken 'veri yok' deme; 'state'te yok' "
            "ifadesini SADECE faktlerde de gercekten hic bilgi olmayan konular icin kullan."
        )
    translate_rule = (
        " Ingilizce baslik/ozetleri TURKCEYE CEVIREREK aktar; Ingilizce cumleyi oldugu "
        "gibi kopyalama (kaynak adi/URL kalabilir)."
        if live else ""
    )
    user = (
        f"{source_label}:\n"
        f"{_prompt_context(prep['ctx'], prep.get('private', False))}\n\n"
        f"{findings_label}:\n{prep['grounded']}\n\n"
        f"KULLANICI SORUSU: {message}\n\n"
        f"GOREV: Kullanicinin sorusunu dogrudan yanitla. {task_rule}{translate_rule} "
        f"{scope_rule} Karar/islem onerme. Kisa, akici Turkce yanit ver."
    )
    return [
        {"role": "system", "content": guard.SYSTEM_RULES},
        *prep["hist_msgs"],
        {"role": "user", "content": user},
    ]


def _flatten_messages(messages: list[dict]) -> tuple[str, str]:
    """Mesaj dizisini non-stream complete(system, user) imzasına indirger."""
    system = messages[0]["content"]
    hist = messages[1:-1]
    final = messages[-1]["content"]
    if hist:
        lines = "\n".join(
            ("Kullanici: " if m["role"] == "user" else "Sen: ") + m["content"] for m in hist
        )
        final = f"ONCEKI KONUSMA (eskiden yeniye; baglam icindir):\n{lines}\n\n{final}"
    return system, final


def _clean_llm_result(prep: dict, comp) -> dict:
    """Başarılı LLM çıktısını sonuca çevirir + cache'e yazar; bulgu düşürdüyse
    deterministik cevaba döner (cache YAZILMAZ)."""
    if _llm_dropped_findings(comp.text, prep["grounded"], prep["live_evidence"]):
        # Güvenlik ağı: LLM (özellikle zayıf yerel model) canlı web bulgularını çöpe
        # atıp "veri yok" derse, deterministik özet (gerçek bulguları taşır) döner.
        return _fallback_response(prep, "llm_dropped_findings", model=comp.model)
    result = {
        "answer": comp.text,
        "llm": {"mode": prep["mode"], "model": comp.model, "source": "llm",
                "cached": False, "fallback_reason": None},
    }
    from packages.learning import agent_eval

    agent_eval.observe("chat", comp.text, f"{_prompt_context(prep['ctx'], prep.get('private', False))}\n{prep['grounded']}",
                       model=comp.model, source=getattr(comp, "source", None),
                       tokens=getattr(comp, "input_tokens", 0) + getattr(comp, "output_tokens", 0))
    cache.put(prep["cache_key"], result)
    return {**prep["base"], **result}


def answer(message: str, history: list[dict] | None = None) -> dict:
    """Chat yanıtı — her zaman state-grounded; LLM sadece anlatımı akıcılaştırır."""
    refusal = _screen(message)
    if refusal is not None:
        return refusal

    prep = _prepare(message, history)
    if prep["deterministic_only"]:
        return _fallback_response(prep, "deterministic_command")

    client = llm_client.get_chat_client(private=prep.get("private", False))
    if client is None:
        return _fallback_response(prep, _no_client_reason(prep))

    cached = cache.get(prep["cache_key"])
    if cached is not None:
        return {**prep["base"], **cached, "llm": {**(cached.get("llm") or {}), "cached": True}}

    messages = _chat_messages(prep, message)
    system, user = _flatten_messages(messages)
    max_out = budget.max_tokens_per_request()
    est = (len(system) + len(user)) // 4 + max_out
    # Bütçe dolduysa ücretli sağlayıcılar zincirden çıkar; yerel model varsa onunla sürer.
    gated = budget.gate(client, est)
    comp = gated.complete(system, user, max_out, _CHAT_TEMPERATURE) if gated is not None else None
    if comp is None:
        reason = "budget_exceeded" if gated is None else "llm_error"
        return _fallback_response(prep, reason)
    budget.record(comp.input_tokens + comp.output_tokens, comp.source)
    return _clean_llm_result(prep, comp)


def stream_answer(message: str, history: list[dict] | None = None):
    """SSE chat akışı — (event, payload) çiftleri üretir; her akış "done" ile biter.

    Event sözleşmesi (apps/api/routers/chat.py bunu SSE frame'lerine çevirir):
      status {stage, source} → meta {snapshot_id, evidence_used, refused}
      → delta {text}* → done {tam ChatResponse}. "done" OTORİTEDİR: frontend
    biriken delta metnini done.answer ile DEĞİŞTİRİR — bulgu-düşürme/kesinti
    düzeltmeleri ayrı mekanizma gerektirmez.
    """
    refusal = _screen(message)
    if refusal is not None:
        yield ("done", refusal)
        return

    yield ("status", {"stage": "context", "source": None})
    prep = _prepare(message, history)
    yield ("status", {"stage": "grounded", "source": None})
    yield (
        "meta",
        {
            "snapshot_id": prep["base"]["snapshot_id"],
            "evidence_used": prep["evidence"],
            "refused": False,
        },
    )

    if prep["deterministic_only"]:
        yield ("done", _fallback_response(prep, "deterministic_command"))
        return

    client = llm_client.get_chat_client(private=prep.get("private", False))
    if client is None:
        yield ("done", _fallback_response(prep, _no_client_reason(prep)))
        return

    cached = cache.get(prep["cache_key"])
    if cached is not None:
        # Cache-hit'te delta akıtılmaz — anında tam cevap (sahte akış yasak).
        yield ("done", {**prep["base"], **cached,
                        "llm": {**(cached.get("llm") or {}), "cached": True}})
        return

    messages = _chat_messages(prep, message)
    max_out = budget.max_tokens_per_request()
    est = sum(len(m["content"]) for m in messages) // 4 + max_out
    client = budget.gate(client, est)  # dolu bütçede yalnız yerel sağlayıcı kalır
    if client is None:
        yield ("done", _fallback_response(prep, "budget_exceeded"))
        return

    yield ("status", {"stage": "llm", "source": getattr(client, "name", None)})
    comp = None
    streamed_any = False
    for kind, payload in client.stream(messages, max_out, _CHAT_TEMPERATURE):
        if kind == "delta":
            streamed_any = True
            yield ("delta", {"text": payload})
        elif kind == "done":
            comp = payload
    if comp is None:
        # Hiç parça gelmediyse LLM hatası; parça geldiyse akış ortası kesinti.
        # İki durumda da done.answer = grounded (frontend REPLACE eder).
        yield ("done", _fallback_response(
            prep, "llm_stream_interrupted" if streamed_any else "llm_error"
        ))
        return
    used = comp.input_tokens + comp.output_tokens
    budget.record(used if used > 0 else est, comp.source)
    yield ("done", _clean_llm_result(prep, comp))


# Sohbet komutlarının yürütücüleri ortak komut servisinde (sv_command).
commands.register("order", _manual_order_answer)
commands.register("pos_op", _position_op_answer)
commands.register("cancel", _cancel_answer)

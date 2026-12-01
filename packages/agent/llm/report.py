"""Persona bölümleri — Market Analyst / Risk Officer / Macro Strategist.

Her persona kompakt state bağlamını okur ve narrative-only bölüm üretir:
summary / concerns / evidence_used / missing_data / actionability /
what_would_change_my_mind.

LLM yoksa (off, anahtar yok, bütçe doldu, network hatası) deterministik
fallback bölümleri üretilir — sistem her koşulda çalışır.
`evidence_used` HER ZAMAN koddan doldurulur (LLM'in kanıt uydurmasına
izin verilmez).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from packages.agent import canonical_context as ctx_mod
from packages.agent.llm import budget, cache
from packages.agent.llm import client as llm_client
from packages.agent.llm.guard import SYSTEM_RULES
from packages.decision.cockpit import compute_main_blocker


def _main_blocker(ctx: dict) -> dict:
    """UX1 — tek ana engel (no "veya"); cockpit ile aynı mantık."""
    rg = ctx["matrix"].get("risk_gate") or {}
    return compute_main_blocker(
        dqs_status=ctx["dqs"]["status"],
        risk_action=rg.get("action"),
        risk_reason=rg.get("reason"),
        halt_active=bool(ctx["halt"]["active"]),
        provider_down=bool(ctx.get("provider_issues")),
    )

PERSONAS = ("analyst", "risk_officer", "macro_strategist")

_PERSONA_TITLES = {
    "analyst": "Market Analyst",
    "risk_officer": "Risk Officer",
    "macro_strategist": "Macro Strategist",
}

_PERSONA_BRIEFS = {
    "analyst": (
        "Market Analyst olarak decision matrix'in en güçlü hücrelerini, "
        "candidate vs final farklarını ve timeframe'ler arası tutarlılığı "
        "değerlendir. `technical_gate` ham verisini (momentum_lean = gate öncesi "
        "ham yön, gated_bias, direction_score, location_gate, location_evidence) "
        "ilgiliyse kendi cümlelerinle yorumla; location_gate <1 konum cezası, >1 "
        "teyit anlamına gelir ve yalnızca güveni şekillendirir, trade açmaz. "
        "`news_intel.decision_check`: canlı aday işlemi haber öngörüsü teyit mi ediyor, "
        "çelişiyor mu — bunu değerlendirmene kat; `shadow_scorecard` örneği azsa bunu söyle. "
        "`review_recommendations` / `top_ideas` keşif adaylarıdır; incelemeye değer olanı an, "
        "işlem önerme (haber girdisi karara yalnız gölge olarak bağlı)."
    ),
    "risk_officer": (
        "Risk Officer olarak RiskGate, halt, korelasyon cluster'ları ve "
        "blocked_by nedenlerini eleştirel gözle değerlendir; neyin trade'i "
        "engellediğini açıkla. deep_data içindeki options stresi (IV/skew/"
        "term structure), realized volatilite rejimi, türev funding/squeeze "
        "ve catalyst half-life kapılarını da itiraz gerekçesi olarak kullan "
        "— bunlar yalnızca kısıtlayıcıdır, asla pozisyon büyütmez. "
        "`news_intel.decision_check` içinde relation=conflict olan (haber öngörüsü adayın "
        "tersine) satırları itiraz gerekçesi olarak değerlendir."
    ),
    "macro_strategist": (
        "Macro Strategist olarak rejimi, haber/katalizör bağlamını ve "
        "1w/1d üst-timeframe bias'ının alt timeframe'lere etkisini "
        "değerlendir. deep_data içindeki volatilite rejimi, options IV/skew "
        "stresi, sermaye rotasyonu ve catalyst half-life'ı senaryona kat. "
        "`news_intel.discovery_chains` (olay → sonuç → etkilenen varlık) ve "
        "`registry_forecasts` (kayıtlı varlıkların haber öngörüsü) senaryonun parçasıdır."
    ),
}


@dataclass
class PersonaSection:
    persona: str
    title: str
    summary: str
    concerns: list[str] = field(default_factory=list)
    evidence_used: list[str] = field(default_factory=list)
    missing_data: list[str] = field(default_factory=list)
    actionability: str = ""
    what_would_change_my_mind: str = ""
    source: str = "fallback"   # "llm" | "fallback"
    model: str | None = None


# ---------- ortak kanıt/eksik-veri çıkarımı (her zaman deterministik) ----------

def _deep_evidence(persona: str, ctx: dict) -> list[str]:
    """v2.7 deep-data kanıtı (options/volatilite/türev/catalyst/rotation).

    Kanıt HER ZAMAN koddan gelir — LLM uyduramaz. Sadece state'te fiilen
    bulunan (matrix_view tarafından kısıtlayıcı olarak işaretlenmiş) dimensiyonlar
    eklenir; yoksa boş döner (uydurma yok)."""
    dd = ctx.get("deep_data") or {}
    ev: list[str] = []
    if persona == "risk_officer":
        for o in dd.get("options", [])[:2]:
            ev.append(f"options:{o['symbol']} {o['regime']}")
        for v in dd.get("volatility", [])[:2]:
            ev.append(f"volatility:{v['symbol']}/{v['timeframe']} {v['regime']}/{v['vol_state']}")
        for d in dd.get("derivatives", [])[:2]:
            ev.append(f"derivatives:{d['symbol']} {d['squeeze_level']}/{d['funding_bias']}")
        for c in dd.get("catalysts", [])[:2]:
            ev.append(f"catalyst:{c['event_type']} {c['actionability']}")
    elif persona == "macro_strategist":
        rot = dd.get("rotation") or {}
        if rot.get("status") == "OK":
            ev.append(f"rotation:{rot.get('direction')} {rot.get('score')}")
        for v in dd.get("volatility", [])[:2]:
            ev.append(f"volatility:{v['symbol']} {v['regime']}")
        for o in dd.get("options", [])[:1]:
            ev.append(f"options:{o['symbol']} {o['regime']}")
    return ev


def _evidence_for(persona: str, ctx: dict) -> list[str]:
    m = ctx["matrix"]
    ev: list[str] = [f"snapshot:{ctx['snapshot_id']}", f"dqs:{ctx['dqs']['status']}"]
    if persona == "analyst":
        ev += [
            f"matrix:{c['symbol']}:{c['timeframe']} {c['candidate']}→{c['final']} ({c['score']:.0f})"
            for c in m["top_cells"][:4]
        ]
        # Top-down konum kapısı kanıtı (koddan; LLM uyduramaz).
        for g in (ctx.get("technical_gate") or [])[:3]:
            loc = " ".join(g.get("location_evidence") or []) or "konum"
            ev.append(
                f"gate:{g['symbol']}:{g['timeframe']} {g['momentum_lean']} momentum ×"
                f"{g['location_gate']:.2f} {g['effect']} [{loc}]"
            )
    elif persona == "risk_officer":
        rg = m["risk_gate"] or {}
        ev.append(f"risk_gate:{rg.get('action')} — {rg.get('reason')}")
        if ctx["halt"]["active"]:
            ev += [f"halt:{h['type']}@{h['level']}" for h in ctx["halt"]["events"]]
        ev += [f"blocked_by:{b}" for b in m["blocked_by_reasons"][:4]]
        ev += [
            f"cluster:{cl.get('status')} {cl.get('cluster_pct')}"
            for cl in (ctx["correlation_clusters"] or [])[:2]
        ]
    else:  # macro_strategist
        ev.append(f"regime:{m['regime']}")
        ev += [f"news:{t}" for t in ctx["news"][:2]]
        ev += [f"catalyst:{c['title']}" for c in ctx["catalysts"][:2]]
    ev += _deep_evidence(persona, ctx)
    ev += _news_evidence(persona, ctx)
    return ev


def _news_evidence(persona: str, ctx: dict) -> list[str]:
    """Haber istihbaratı kanıtı (koddan; LLM uyduramaz). Owner kararı 2026-10-05."""
    ni = ctx.get("news_intel") or {}
    checks = ni.get("decision_check") or []
    ev: list[str] = []
    if persona == "analyst":
        ev += [f"news_check:{c['symbol']}:{c['timeframe']} {c['side']} × haber {c['forecast']}"
               f"({c['strength']}) {c['relation']}" for c in checks[:2]]
        ev += [f"review:{r['symbol']} — {r['chain']}" for r in (ni.get("review_recommendations") or [])[:2]]
    elif persona == "risk_officer":
        ev += [f"news_conflict:{c['symbol']}:{c['timeframe']} {c['side']} × haber {c['forecast']}({c['strength']})"
               for c in checks if c["relation"] == "conflict"][:2]
    else:
        ev += [f"news_forecast:{f['symbol']} {f['direction']}({f['strength']})"
               for f in (ni.get("registry_forecasts") or [])[:2]]
        ev += [f"news_chain:{d['headline'][:60]} → {', '.join(d['assets'][:3])}"
               for d in (ni.get("discovery_chains") or [])[:2]]
    return ev


def _missing_for(ctx: dict) -> list[str]:
    missing: list[str] = []
    for name, meta in (ctx.get("provider_issues") or {}).items():
        missing.append(f"provider {name}: {meta.get('status', 'sorunlu')}")
    missing += [n for n in ctx["dqs"]["notes"] if n]
    missing += [w for w in ctx.get("warnings") or [] if "DEGRADED" in w]
    return missing[:6]


def _actionability(ctx: dict) -> str:
    if ctx_mod.no_actionable_decision(ctx):
        blocker = _main_blocker(ctx)
        detail = f" ({blocker['detail']})" if blocker["detail"] else ""
        return (
            f"no_actionable_decision — ana engel: {blocker['label']}{detail}; "
            "hiçbir timeframe'de yeni paper aksiyonu yok."
        )
    actions = ctx["matrix"]["paper_actions"]
    if actions:
        acts = ", ".join(
            f"{a['symbol']} {a['timeframe']} {a['paper_action']}" for a in actions[:4]
        )
        return f"paper aksiyonu mümkün: {acts} (final yetki RiskGate'te)."
    return "izleme modu — hiçbir hücre actionable değil, paper aksiyonu yok."


# ---------- deterministik fallback bölümleri ----------

def _fallback_summary(persona: str, ctx: dict) -> str:
    m = ctx["matrix"]
    if persona == "analyst":
        if not m["top_cells"]:
            return "Decision matrix boş — değerlendirilecek hücre yok."
        top = m["top_cells"][0]
        diffs = len(m["candidate_vs_final_diffs"])
        return (
            f"En güçlü kanaat {top['symbol']} {top['timeframe']} "
            f"{top['direction']} (skor {top['score']:.0f}, final {top['final']}). "
            f"{diffs} hücrede candidate ile final ayrıştı (gate'ler kesti)."
        )
    if persona == "risk_officer":
        rg = m["risk_gate"] or {}
        halt_txt = (
            "Aktif halt VAR: "
            + ", ".join(f"{h['type']}→{h['level']}" for h in ctx["halt"]["events"])
            if ctx["halt"]["active"]
            else "Aktif halt yok"
        )
        return (
            f"RiskGate: {rg.get('action')} — {rg.get('reason')}. {halt_txt}. "
            f"DQS {ctx['dqs']['status']} ({ctx['dqs']['score']:.0f})."
        )
    regime = m["regime"]
    news = "; ".join(ctx["news"][:2]) or "öne çıkan başlık yok"
    dd = ctx.get("deep_data") or {}
    extra = ""
    vol = dd.get("volatility") or []
    if vol:
        extra += f" Volatilite: {vol[0]['symbol']} {vol[0]['regime']}/{vol[0]['vol_state']}."
    rot = dd.get("rotation") or {}
    if rot.get("status") == "OK" and rot.get("direction") not in (None, "neutral"):
        extra += f" Rotasyon: {rot.get('direction')} (skor {rot.get('score')})."
    return f"Makro rejim {regime}. Gündem: {news}.{extra}"


def _deep_concerns(persona: str, ctx: dict) -> list[str]:
    """deep-data kaynaklı kısıtlayıcı itirazlar (yalnızca dikkat çeken rejimler)."""
    dd = ctx.get("deep_data") or {}
    out: list[str] = []
    if persona == "risk_officer":
        for o in dd.get("options", []):
            if o["regime"] in {"PUT_SKEW_STRESS", "CALL_SKEW_EUPHORIA", "TERM_STRESS", "RICH_VOL"}:
                proxy = " (skew proxy)" if o.get("is_proxy") else ""
                out.append(f"options stresi {o['symbol']}: {o['regime']}{proxy}")
        for v in dd.get("volatility", []):
            if v["regime"] in {"ELEVATED", "EXTREME"} or v["vol_state"] in {"shock", "expansion"}:
                out.append(f"volatilite {v['symbol']}/{v['timeframe']}: {v['regime']}/{v['vol_state']}")
        for d in dd.get("derivatives", []):
            if d["squeeze_level"] in {"HIGH", "ELEVATED"}:
                out.append(f"türev squeeze {d['symbol']}: {d['squeeze_level']} (funding {d['funding_bias']})")
        for c in dd.get("catalysts", []):
            if c["actionability"] in {"NO_POSITION_INCREASE", "CAUTION"}:
                out.append(f"catalyst {c['event_type']}: {c['actionability']}")
    else:  # macro_strategist
        for v in dd.get("volatility", []):
            if v["regime"] in {"ELEVATED", "EXTREME"}:
                out.append(f"yüksek volatilite rejimi {v['symbol']}/{v['timeframe']}: {v['regime']}")
        for o in dd.get("options", []):
            if o["regime"] in {"PUT_SKEW_STRESS", "TERM_STRESS"}:
                out.append(f"options downside stresi {o['symbol']}: {o['regime']}")
        er = dd.get("event_risk") or {}
        if er.get("restrictive"):
            out.append(f"olay riski {er.get('level')} → {er.get('action')}")
    return out[:4]


def _fallback_concerns(persona: str, ctx: dict) -> list[str]:
    m = ctx["matrix"]
    concerns: list[str] = []
    if persona == "analyst":
        for d in m["candidate_vs_final_diffs"][:3]:
            concerns.append(
                f"{d['symbol']} {d['timeframe']}: {d['candidate']} adayı "
                f"{d['final']}'a düştü ({', '.join(d['blocked_by']) or d['reason']})"
            )
        # Top-down konum kapısı — YALNIZCA LLM kapalı fallback'te deterministik
        # insan cümlesi üretilir (LLM yolunda model ham faktlardan kendi yorumunu yapar).
        for g in (ctx.get("technical_gate") or [])[:2]:
            concerns.append(ctx_mod._humanize_gate(g))
    elif persona == "risk_officer":
        concerns += [f"blocked_by: {b}" for b in m["blocked_by_reasons"][:3]]
        for cl in (ctx["correlation_clusters"] or [])[:2]:
            if cl.get("status") in {"WARNING", "BREACH"}:
                concerns.append(f"korelasyon cluster {cl.get('status')}: {cl.get('symbols')}")
        if ctx["paper"]["daily_pnl_usd"] < 0:
            concerns.append(f"günlük PnL negatif: {ctx['paper']['daily_pnl_usd']}")
        concerns += _deep_concerns("risk_officer", ctx)
        for c in ((ctx.get("news_intel") or {}).get("decision_check") or []):
            if c["relation"] == "conflict":
                concerns.append(f"haber öngörüsü {c['symbol']} {c['timeframe']} {c['side']} adayıyla çelişiyor "
                                f"({c['forecast']}, güç {c['strength']}) — gölge, karar değişmedi")
                break
    else:
        if m["suspended"]:
            concerns.append("Matrix SUSPENDED — makro görüş aksiyona çevrilemez.")
        for c in ctx["catalysts"][:2]:
            if c.get("importance") == "high":
                concerns.append(f"yüksek önemli katalizör: {c['title']}")
        concerns += _deep_concerns("macro_strategist", ctx)
    if not concerns:
        concerns.append("Mevcut state'te öne çıkan ek endişe yok.")
    return concerns


def _fallback_change_mind(persona: str, ctx: dict) -> str:
    if ctx_mod.no_actionable_decision(ctx):
        blocker = _main_blocker(ctx)
        if blocker["code"] in ("DQS_BLOCKED", "PROVIDER_DOWN"):
            return "DQS'in OK'e dönmesi (yeterli doğrulanmış veri)."
        if blocker["code"] == "HALT":
            return "Aktif halt'ın owner reset ile kalkması."
        return f"{blocker['label']} kısıtının kalkması."
    if persona == "analyst":
        return "Timeframe'ler arası yön uyumunun bozulması veya skorların 50'ye gerilemesi."
    if persona == "risk_officer":
        return "Yeni halt/cluster ihlali oluşması ya da mevcut blokların temizlenmesi."
    return "Rejim etiketinin değişmesi veya yüksek önemli yeni katalizör."


def _fallback_section(persona: str, ctx: dict) -> PersonaSection:
    return PersonaSection(
        persona=persona,
        title=_PERSONA_TITLES[persona],
        summary=_fallback_summary(persona, ctx),
        concerns=_fallback_concerns(persona, ctx),
        evidence_used=_evidence_for(persona, ctx),
        missing_data=_missing_for(ctx),
        actionability=_actionability(ctx),
        what_would_change_my_mind=_fallback_change_mind(persona, ctx),
        source="fallback",
        model=None,
    )


# ---------- LLM yolu ----------

_SECTION_MARKERS = (
    ("SUMMARY:", "summary"),
    ("CONCERNS:", "concerns"),
    ("MISSING_DATA:", "missing_data"),
    ("ACTIONABILITY:", "actionability"),
    ("WHAT_WOULD_CHANGE_MY_MIND:", "what_would_change_my_mind"),
)


def _parse_llm_text(text: str) -> dict | None:
    """Marker bazlı gevşek parse; SUMMARY yoksa None (fallback'e düş)."""
    out: dict[str, str] = {}
    current: str | None = None
    for line in text.splitlines():
        stripped = line.strip()
        matched = False
        for marker, key in _SECTION_MARKERS:
            if stripped.upper().startswith(marker):
                current = key
                out[key] = stripped[len(marker):].strip()
                matched = True
                break
        if not matched and current and stripped:
            out[current] = (out[current] + "\n" + stripped).strip()
    if not out.get("summary"):
        return None
    return out


def _to_list(block: str) -> list[str]:
    items = [ln.strip().lstrip("-•").strip() for ln in (block or "").splitlines()]
    return [i for i in items if i]


def _llm_prompt(persona: str, ctx: dict) -> tuple[str, str]:
    system = SYSTEM_RULES
    user = (
        f"{_PERSONA_BRIEFS[persona]}\n\n"
        "STATE BAĞLAMI (tek bilgi kaynağın budur):\n"
        f"{ctx_mod.context_for_prompt(ctx)}\n\n"
        "Şu formatta yanıt ver (başka hiçbir şey yazma):\n"
        "SUMMARY: <2-3 cümle özet>\n"
        "CONCERNS:\n- <endişe>\n"
        "MISSING_DATA:\n- <eksik veri; yoksa 'yok'>\n"
        "ACTIONABILITY: <tek cümle; karar önerme, sadece mevcut durumu söyle>\n"
        "WHAT_WOULD_CHANGE_MY_MIND: <tek cümle>"
    )
    return system, user


def _estimate_tokens(system: str, user: str, max_out: int) -> int:
    return (len(system) + len(user)) // 4 + max_out


def _llm_section(persona: str, ctx: dict, client, prompt_ctx: dict | None = None) -> tuple[PersonaSection | None, int]:
    """(section, kullanılan_token). Başarısızsa (None, 0) → fallback. prompt_ctx: modele giden bağlam."""
    system, user = _llm_prompt(persona, ctx if prompt_ctx is None else prompt_ctx)
    max_out = budget.max_tokens_per_request()
    client = budget.gate(client, _estimate_tokens(system, user, max_out))  # dolu bütçede yalnız yerel
    if client is None:
        return None, 0
    comp = client.complete(system, user, max_out)
    if comp is None:
        return None, 0
    used = comp.input_tokens + comp.output_tokens
    budget.record(used, comp.source)
    parsed = _parse_llm_text(comp.text)
    if parsed is None:
        return None, used
    from packages.learning import agent_eval

    agent_eval.observe(f"persona:{persona}", comp.text, user, model=comp.model, source=comp.source, tokens=used)
    return (
        PersonaSection(
            persona=persona,
            title=_PERSONA_TITLES[persona],
            summary=parsed.get("summary", ""),
            concerns=_to_list(parsed.get("concerns", "")),
            evidence_used=_evidence_for(persona, ctx),
            missing_data=_to_list(parsed.get("missing_data", "")) or _missing_for(ctx),
            actionability=parsed.get("actionability") or _actionability(ctx),
            what_would_change_my_mind=parsed.get("what_would_change_my_mind", ""),
            source="llm",
            model=comp.model,
        ),
        used,
    )


# ---------- giriş noktası ----------

def build_persona_sections(ctx: dict | None = None) -> tuple[list[dict], dict]:
    """(persona bölümleri, llm meta). Bölümler dict (API/cache-serializable).

    no_actionable_decision modunda da bölümler üretilir — ama actionability
    her personada 'no_actionable_decision' der (LLM'e de bağlamla gider).
    """
    ctx = ctx or ctx_mod.build_canonical_context()
    digest = ctx_mod.context_digest(ctx)
    mode = llm_client.get_mode()
    cache_key = f"report|{mode}|{digest}"

    cached = cache.get(cache_key)
    if cached is not None:
        meta = dict(cached.get("llm") or {})
        meta["cached"] = True
        return list(cached.get("sections") or []), meta

    # src_llm local_private: tam bağlam (defter dahil) yalnız yerel modele; yerel yoksa uzak
    # sağlayıcı defter alanları çıkarılmış bağlamı görür.
    client = llm_client.get_client(private=True)
    prompt_ctx = ctx
    if client is None:
        client = llm_client.get_client()
        prompt_ctx = ctx_mod.public_context(ctx)
    tokens_used = 0
    sections: list[PersonaSection] = []
    any_llm = False
    fallback_reason: str | None = None
    if client is None:
        fallback_reason = "llm_off" if mode == "off" else "no_api_key"

    for persona in PERSONAS:
        section = None
        if client is not None:
            section, used = _llm_section(persona, ctx, client, prompt_ctx)
            tokens_used += used
            if section is not None:
                any_llm = True
            elif fallback_reason is None:
                fallback_reason = (
                    "budget_exceeded"
                    if budget.gate(client, budget.max_tokens_per_request()) is None
                    else "llm_error"
                )
        sections.append(section or _fallback_section(persona, ctx))

    meta = {
        "mode": mode,
        "model": getattr(client, "model", None) if any_llm else None,
        "source": "llm" if any_llm else "fallback",
        "fallback_reason": None if any_llm else fallback_reason,
        "cached": False,
        "tokens_used": tokens_used,
        "budget": budget.status(),
    }
    payload = {"sections": [asdict(s) for s in sections], "llm": meta}
    cache.put(cache_key, payload)
    return payload["sections"], meta

"""World-state narrative synthesis for the existing cockpit flow.

This module is deliberately downstream of the canonical snapshot, world-state,
causal shadow and risk gate.  It does not fetch news, calculate a signal, size
an order, or write any decision state.  The LLM may rewrite the bounded
evidence into Turkish prose; structured asset/scenario/forecast fields always
come from backend data and a deterministic fallback is used on every failure.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import threading
from collections.abc import Iterable, Mapping
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from packages.agent.llm import budget, cache
from packages.agent.llm import client as llm_client
from packages.agent.llm.guard import SYSTEM_RULES

_MARKERS = (
    ("TITLE:", "title"),
    ("SUMMARY:", "summary"),
    ("WHY_IT_MATTERS:", "why_it_matters"),
    ("WHAT_TO_WATCH:", "what_to_watch"),
    ("INVALIDATORS:", "invalidators"),
)
_MAX_HEADLINES = 5
_MAX_EVENTS = 5
_MAX_ASSETS = 12
_MAX_FORECASTS = 16
_MAX_TIMELINE = 18
_TIMELINE_LOOKBACK_HOURS = 48

# The event ledger is an existing shadow-only observation store.  Keep a small
# stat-keyed cache here so cockpit polling does not reread the JSONL file on
# every request.  This cache is narrative-only: it never feeds a decision,
# gate, position or order.
_TIMELINE_CACHE_LOCK = threading.Lock()
_TIMELINE_CACHE_KEY: tuple[str, int, int] | None = None
_TIMELINE_CACHE_ROWS: list[dict[str, Any]] = []
_FORECAST_CACHE_KEY: tuple[str, int, int] | None = None
_FORECAST_CACHE_ROWS: list[dict[str, Any]] = []

# Dünya olay-tipi kodları → kullanıcıya dönük Türkçe etiket. Ham kod (ör.
# GEOPOLITICAL_ESCALATION / MILITARY_ESCALATION) panelde GÖSTERİLMEZ; bilinmeyen
# kod için insan-okur bir yedeğe düşülür (kod hiçbir zaman olduğu gibi basılmaz).
_EVENT_TYPE_LABELS: dict[str, str] = {
    "NUCLEAR_ESCALATION": "Nükleer tırmanma",
    "CEASEFIRE": "Ateşkes",
    "PEACE_TALKS": "Barış görüşmeleri",
    "SANCTIONS": "Yaptırım",
    "SANCTIONS_RELIEF": "Yaptırım hafiflemesi",
    "CHOKEPOINT_THREAT": "Boğaz tehdidi",
    "CHOKEPOINT_DISRUPTION": "Boğaz kesintisi",
    "SHIPPING_ATTACK": "Gemi saldırısı",
    "PORT_DISRUPTION": "Liman kesintisi",
    "PIPELINE_DISRUPTION": "Boru hattı kesintisi",
    "AIRSTRIKE": "Hava saldırısı",
    "MISSILE_ATTACK": "Füze saldırısı",
    "ENERGY_INFRASTRUCTURE_ATTACK": "Enerji altyapısı saldırısı",
    "DRONE_ATTACK": "İHA saldırısı",
    "GROUND_OFFENSIVE": "Kara harekâtı",
    "TRADE_RESTRICTION": "Ticaret kısıtlaması",
    "MILITARY_DEESCALATION": "Askeri gerilim azalması",
    "MILITARY_ESCALATION": "Askeri tırmanma",
    "GEOPOLITICAL_ESCALATION": "Jeopolitik tırmanma",
    "rumor_unverified": "Söylenti (doğrulanmamış)",
    "WORLD_STATE": "Dünya durumu",
    "UNKNOWN": "Bilinmeyen olay",
}


def _event_type_label(code: Any) -> str:
    """Olay-tipi kodunu kullanıcıya dönük Türkçe etikete çevir; bilinmeyeni
    olduğu gibi basma, boşluklu başlık biçimine indir."""
    key = str(code or "").strip()
    if key in _EVENT_TYPE_LABELS:
        return _EVENT_TYPE_LABELS[key]
    return key.replace("_", " ").strip().title() or "Bilinmeyen olay"


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if is_dataclass(value):
        return _jsonable(asdict(value))
    if hasattr(value, "model_dump"):
        try:
            return _jsonable(value.model_dump(mode="json"))
        except (TypeError, ValueError):
            pass
    if hasattr(value, "to_dict"):
        try:
            return _jsonable(value.to_dict())
        except (TypeError, ValueError):
            pass
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _row(value: Any) -> dict[str, Any]:
    normalized = _jsonable(value)
    return dict(normalized) if isinstance(normalized, Mapping) else {}


def _number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _list_text(value: Any, limit: int = 6) -> list[str]:
    if isinstance(value, str):
        return [value] if value else []
    return [str(item) for item in (value or ()) if item][:limit]


def _parse_timestamp(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _timeline_phase(title: str) -> tuple[str, str]:
    """Classify an observed headline for an explanatory event chain.

    This is intentionally a conservative presentation label, not a sentiment
    or trading signal.  Reversal/denial language wins over generic peace words
    so a headline such as “peace hopes fade” is not shown as a confirmation.
    """
    text = " ".join(str(title or "").casefold().split())
    reversal_terms = (
        "peace hopes fade", "no ceasefire", "denies", "denied", "reject",
        "no negotiation", "no negotiations", "no talks", "counter", "senate", "congress", "attack", "strike", "missile",
        "blockade", "escalat", "war continues", "sanction", "sell-off", "selloff", "market sell-off",
        "plunge", "plunges", "slump", "tumble", "tumbles", "falls", "fall", "drops", "drop",
        "risk-off", "risk off", "funding slowdown", "batter risk", "retreat from risk",
    )
    # Do not treat ordinary business headlines such as "without a China
    # deal" or "crypto deals" as peace signals.  A generic ``deal`` token is
    # therefore intentionally excluded; the explicit ``peace``/``ceasefire``
    # terms above still classify a real peace deal correctly.
    peace_terms = (
        "ceasefire", "peace", "talks", "negotiat", "truce", "resume",
        "end war", "war will end", "agreement",
    )
    if any(term in text for term in reversal_terms):
        return "REVERSAL_OR_ESCALATION", "Karşı açıklama / gerilim"
    if any(term in text for term in peace_terms):
        return "PEACE_SIGNAL", "Barış / ateşkes sinyali"
    return "NEWS", "Piyasa haberi"


def _read_timeline_ledger() -> list[dict[str, Any]]:
    """Read the existing news event ledger once per file change."""
    global _TIMELINE_CACHE_KEY, _TIMELINE_CACHE_ROWS
    path = Path(os.environ.get("NEWS_EVENT_LEDGER_PATH", "data/runtime/news_event_ledger.jsonl"))
    try:
        stat = path.stat()
        key = (str(path.resolve()), int(stat.st_mtime_ns), int(stat.st_size))
    except OSError:
        return []
    with _TIMELINE_CACHE_LOCK:
        if key == _TIMELINE_CACHE_KEY:
            return list(_TIMELINE_CACHE_ROWS)
    rows: list[dict[str, Any]] = []
    try:
        # The ledger is capped by the learning module.  The read cap is an
        # additional safety valve for corrupted/legacy oversized files.
        with path.open("r", encoding="utf-8") as stream:
            for index, line in enumerate(stream):
                if index >= 12_000:
                    break
                try:
                    row = json.loads(line)
                except (TypeError, ValueError):
                    continue
                if not isinstance(row, Mapping):
                    continue
                title = str(row.get("title") or "").strip()
                timestamp = _parse_timestamp(row.get("ts"))
                symbols = row.get("symbols")
                if not title or timestamp is None or not isinstance(symbols, Mapping):
                    continue
                phase, phase_label = _timeline_phase(title)
                rows.append({
                    "id": str(row.get("id") or f"ledger-{index}"),
                    "ts": timestamp.isoformat(),
                    "source": str(row.get("source") or "Bilinmeyen kaynak")[:80],
                    "source_family": str(row.get("source_family") or "")[:80],
                    "title": title[:240],
                    "sentiment": str(row.get("sentiment") or "neutral"),
                    "asset_impact": {str(key): value for key, value in symbols.items()},
                    "phase": phase,
                    "phase_label": phase_label,
                    "url": str(row.get("url") or "")[:500],
                    "_timestamp": timestamp,
                })
    except OSError:
        rows = []
    with _TIMELINE_CACHE_LOCK:
        _TIMELINE_CACHE_KEY = key
        _TIMELINE_CACHE_ROWS = rows
    return list(rows)


def _read_forecast_headlines() -> list[dict[str, Any]]:
    """Read the existing 72-hour forecast headline store for prior-day context."""
    global _FORECAST_CACHE_KEY, _FORECAST_CACHE_ROWS
    path = Path(os.environ.get("NEWS_FORECAST_PATH", "data/runtime/news_forecast.json"))
    try:
        stat = path.stat()
        key = (str(path.resolve()), int(stat.st_mtime_ns), int(stat.st_size))
    except OSError:
        return []
    with _TIMELINE_CACHE_LOCK:
        if key == _FORECAST_CACHE_KEY:
            return list(_FORECAST_CACHE_ROWS)
    rows: list[dict[str, Any]] = []
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        headlines = state.get("headlines") if isinstance(state, Mapping) else {}
        if isinstance(headlines, Mapping):
            for identifier, item in headlines.items():
                if not isinstance(item, Mapping):
                    continue
                title = str(item.get("title") or "").strip()
                timestamp = _parse_timestamp(item.get("ts"))
                impact = item.get("impact")
                if not title or timestamp is None:
                    continue
                phase, phase_label = _timeline_phase(title)
                # Actor/election/war statements are useful context even when
                # the classifier did not map them to a ticker.  Ordinary
                # non-directional market noise remains excluded.
                if not isinstance(impact, Mapping):
                    impact = {}
                if not impact and phase == "NEWS":
                    continue
                rows.append({
                    "id": f"forecast:{identifier}",
                    "ts": timestamp.isoformat(),
                    "source": str(item.get("source") or "Bilinmeyen kaynak")[:80],
                    "source_family": str(item.get("source_family") or "")[:80],
                    "title": title[:240],
                    "sentiment": str(item.get("sentiment") or "neutral"),
                    "asset_impact": {str(key): value for key, value in impact.items()},
                    "phase": phase,
                    "phase_label": phase_label,
                    "url": str(item.get("url") or "")[:500],
                    "_timestamp": timestamp,
                })
    except (OSError, TypeError, ValueError):
        rows = []
    with _TIMELINE_CACHE_LOCK:
        _FORECAST_CACHE_KEY = key
        _FORECAST_CACHE_ROWS = rows
    return list(rows)


def _event_timeline(
    headlines: Iterable[Any] | None,
    *,
    now: datetime | None = None,
    lookback_hours: int = _TIMELINE_LOOKBACK_HOURS,
    limit: int = _MAX_TIMELINE,
) -> list[dict[str, Any]]:
    """Return a bounded recent chain, preserving the prior-day phase change."""
    current = (now or datetime.now(UTC)).astimezone(UTC)
    cutoff = current - timedelta(hours=lookback_hours)
    source_rows = _read_timeline_ledger() + _read_forecast_headlines()
    # The forecast store is populated from the same RSS snapshot as the event
    # ledger.  Collapse that intentional overlap so one story is not counted
    # twice in the user-facing chain.
    unique: dict[str, dict[str, Any]] = {}
    for row in source_rows:
        timestamp = row.get("_timestamp", current)
        if not cutoff <= timestamp <= current + timedelta(minutes=5):
            continue
        key = " ".join(str(row.get("title") or "").casefold().split())
        unique.setdefault(key, row)
    rows = list(unique.values())
    seen = {str(row.get("id")) for row in rows}
    seen_titles = {" ".join(str(row.get("title") or "").casefold().split()) for row in rows}
    # Include a just-arrived snapshot headline even when the off-tick ledger
    # has not recorded it yet.  This keeps the brief honest and responsive.
    for item in headlines or ():
        row = _row(item)
        title = str(row.get("title") or "").strip()
        timestamp = _parse_timestamp(row.get("ts"))
        if not title or timestamp is None or timestamp < cutoff or timestamp > current + timedelta(minutes=5):
            continue
        title_key = " ".join(title.casefold().split())
        identifier = str(row.get("id") or f"snapshot-{timestamp.isoformat()}-{title[:32]}")
        if identifier in seen or title_key in seen_titles:
            continue
        phase, phase_label = _timeline_phase(title)
        rows.append({
            "id": identifier,
            "ts": timestamp.isoformat(),
            "source": str(row.get("source") or "Bilinmeyen kaynak")[:80],
            "source_family": str(row.get("source_family") or "")[:80],
            "title": title[:240],
            "sentiment": str(row.get("sentiment") or "neutral"),
            "asset_impact": row.get("asset_impact") or {},
            "phase": phase,
            "phase_label": phase_label,
            "url": str(row.get("url") or "")[:500],
            "_timestamp": timestamp,
        })
        seen.add(identifier)
        seen_titles.add(title_key)
    if not rows:
        return []
    rows.sort(key=lambda row: row.get("_timestamp", current))
    # Keep both the newest snapshot and the prior-day/phase-change context;
    # taking only the last N records would hide the first side of a reversal.
    selected: list[dict[str, Any]] = []
    selected_ids: set[str] = set()

    def add(candidates: Iterable[dict[str, Any]], count: int) -> None:
        # Callers pass candidates in newest-first order; taking from the
        # front preserves the intended recent/phase context.
        for row in list(candidates)[:count]:
            identifier = str(row.get("id"))
            if identifier not in selected_ids:
                selected.append(row)
                selected_ids.add(identifier)

    add(reversed(rows), 8)
    prior_day = [row for row in rows if row.get("_timestamp", current).date() < current.date()]
    add(reversed(prior_day), 6)
    phase_rows = [row for row in rows if row.get("phase") != "NEWS"]
    add(reversed(phase_rows), 8)
    add(reversed(rows), max(0, limit - len(selected)))
    selected.sort(key=lambda row: row.get("_timestamp", current), reverse=True)
    output: list[dict[str, Any]] = []
    for row in selected[:limit]:
        clean = {key: value for key, value in row.items() if not key.startswith("_")}
        output.append(clean)
    return output


def _timeline_summary(rows: Iterable[Mapping[str, Any]] | None) -> str:
    items = [dict(row) for row in (rows or ())]
    if not items:
        return "Olay zinciri için yeterli yapılandırılmış haber kaydı yok."
    peace = [row for row in items if row.get("phase") == "PEACE_SIGNAL"]
    reversal = [row for row in items if row.get("phase") == "REVERSAL_OR_ESCALATION"]
    if peace and reversal:
        peace_ts = min(str(row.get("ts") or "") for row in peace)
        reversal_ts = min(str(row.get("ts") or "") for row in reversal)
        if peace_ts <= reversal_ts:
            return (
                "Önce barış/ateşkes beklentisi taşıyan açıklamalar, ardından karşı açıklama "
                "veya gerilim haberleri görüldü; ilk piyasa yönü bu nedenle tersine dönebilir. "
                "Fiyat tepkisi ayrıca teknik verilerle teyit edilmelidir."
            )
        return (
            "Gerilim haberleri baskınken barış sinyalleri de geldi; haber akışı karışık ve yön "
            "teyidi gerekiyor. Fiyat tepkisi ayrıca teknik verilerle doğrulanmalıdır."
        )
    if peace:
        return "Barış/ateşkes sinyalleri izleniyor; kalıcılık için bağımsız teyit ve fiyat verisi bekleniyor."
    if reversal:
        return "Karşı açıklama veya gerilim haberleri baskın; ilk haber etkisinin devamı teyit edilmedi."
    return "Yeni haber akışı kaydedildi; henüz belirgin bir karşıt olay zinciri oluşmadı."


def _headline_rows(headlines: Iterable[Any] | None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    source_rows = list(headlines or ())
    try:
        from packages.data.providers.news.article_enrichment import cached

        article_rows = cached(getattr(item, "url", None) or _row(item).get("url") for item in source_rows)
    except Exception:
        article_rows = {}
    for item in source_rows:
        row = _row(item)
        title = str(row.get("title") or "").strip()
        if not title:
            continue
        output = {
            "title": title[:240],
            "source": str(row.get("source") or "unknown")[:80],
            "verified": bool(row.get("verified", False)),
            "event_type": str(row.get("event_type") or "UNKNOWN"),
        }
        url = str(row.get("url") or "").strip()
        article = article_rows.get(url)
        if not article and str(row.get("article_summary") or "").strip():
            summary = str(row.get("article_summary") or "").strip()
            if len(summary) >= 80:
                article = {"status": "RSS_SUMMARY", "excerpt": summary[:600]}
        if article:
            output["article_excerpt"] = str(article.get("excerpt") or "")[:600]
            output["article_status"] = str(article.get("status") or "OK")
            output["article_fetched_at"] = article.get("fetched_at")
        rows.append(output)
    return rows[:_MAX_HEADLINES]


def _world_rows(world_state: Any) -> dict[str, Any]:
    world = _row(world_state)
    graph = _row(world.get("graph_context"))
    physical = _row(world.get("physical_commodity"))
    scenario = _row(world.get("scenario_report"))
    discovery = _row(world.get("asset_discovery"))
    events = [_row(item) for item in (world.get("geopolitical_events") or ())]
    events = [
        {
            "event_id": str(item.get("event_id") or ""),
            "event_type": str(item.get("event_type") or "UNKNOWN"),
            "region": item.get("region"),
            "status": item.get("status"),
            "severity": item.get("severity"),
            "source_confidence": item.get("source_confidence"),
            "confirmed_action": bool(item.get("confirmed_action", False)),
            "evidence": _list_text(item.get("evidence"), 4),
        }
        for item in events
    ][: _MAX_EVENTS]
    return {
        "data_quality": str(world.get("data_quality") or "UNAVAILABLE"),
        "confidence": world.get("confidence"),
        "missing_inputs": _list_text(world.get("missing_inputs"), 8),
        "events": events,
        "graph": {
            "version": graph.get("graph_version"),
            "entities": _list_text(graph.get("entity_ids"), 12),
            "affected_assets": _list_text(graph.get("affected_assets"), _MAX_ASSETS),
            "factor_channels": _list_text(graph.get("factor_channels"), 10),
            "warnings": _list_text(graph.get("warnings"), 6),
        },
        "physical": {
            "status": physical.get("status"),
            "warnings": _list_text(physical.get("warnings"), 6),
            "assessments": physical.get("assessments") or {},
        },
        "scenario": {
            "status": scenario.get("status"),
            "events": scenario.get("events") or [],
            "warnings": _list_text(scenario.get("warnings"), 6),
        },
        "discovery": {
            "status": discovery.get("status"),
            "candidate_count": discovery.get("candidate_count", 0),
            "candidates": (discovery.get("candidates") or [])[:_MAX_ASSETS],
            "warnings": _list_text(discovery.get("warnings"), 6),
        },
    }


def _forecast_rows(causal_shadow: Any) -> list[dict[str, Any]]:
    shadow = _row(causal_shadow)
    rows: list[dict[str, Any]] = []
    for item in shadow.get("forecasts") or ():
        row = _row(item)
        if not row.get("symbol") or row.get("horizon") not in {"1d", "1w"}:
            continue
        rows.append({
            "symbol": str(row["symbol"]),
            "horizon": str(row["horizon"]),
            "available": bool(row.get("available", False)),
            "directional_bias": str(row.get("directional_bias") or "UNKNOWN"),
            "confidence": row.get("confidence"),
            "current_price": row.get("current_price"),
            "point_estimate": row.get("point_estimate"),
            "p10": row.get("p10"),
            "p50": row.get("p50"),
            "p90": row.get("p90"),
            "missing_inputs": _list_text(row.get("missing_inputs"), 5),
        })
    return rows[:_MAX_FORECASTS]


def _evidence(
    *,
    headlines: Iterable[Any] | None,
    world_state: Any,
    causal_shadow: Any,
    portfolio_risk: Any,
    risk_gate: Mapping[str, Any] | None,
    dqs: Mapping[str, Any] | None,
) -> dict[str, Any]:
    world = _world_rows(world_state)
    headline_items = list(headlines or ())
    timeline = _event_timeline(headline_items)
    graph_assets = set(world["graph"]["affected_assets"])
    scenario_assets: set[str] = set()
    for event in world["scenario"]["events"]:
        for scenario in (_row(event).get("scenarios") or ()):
            scenario_assets.update(str(symbol).upper() for symbol in (_row(scenario).get("affected_assets") or {}))
    assets = sorted(graph_assets | scenario_assets)[:_MAX_ASSETS]
    forecast_rows = [
        row for row in _forecast_rows(causal_shadow)
        if str(row["symbol"]).upper() in set(assets)
    ]
    portfolio = _row(portfolio_risk)
    gate = _row(risk_gate)
    quality = _row(dqs)
    payload = {
        "headlines": _headline_rows(headline_items),
        "event_timeline": timeline,
        "timeline_summary": _timeline_summary(timeline),
        "world": world,
        "forecast_bands": forecast_rows,
        "portfolio": {
            "status": portfolio.get("status"),
            "gross_exposure_pct": portfolio.get("gross_exposure_pct"),
            "net_exposure_pct": portfolio.get("net_exposure_pct"),
            "concentration_hhi": portfolio.get("concentration_hhi"),
            "thesis_conflicts": (portfolio.get("thesis_conflicts") or [])[:4],
        },
        "risk_gate": {"action": gate.get("action"), "reason": gate.get("reason")},
        "dqs": {"status": quality.get("status"), "score": quality.get("score")},
        "affected_assets": assets,
    }
    return payload


def _stable_digest(payload: Mapping[str, Any]) -> str:
    # Generated timestamps are intentionally absent from the payload.  A new
    # LLM call is caused by changed evidence, not by a dashboard poll.
    raw = json.dumps(_jsonable(payload), sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _event_title(payload: Mapping[str, Any]) -> str:
    events = payload.get("world", {}).get("events") or []
    if events:
        first = _row(events[0])
        return _event_type_label(first.get("event_type"))
    headlines = payload.get("headlines") or []
    return "Yeni haber akışı" if headlines else "Yeni doğrulanmış dünya olayı yok"


def _missing_data(payload: Mapping[str, Any]) -> list[str]:
    world = _row(payload.get("world"))
    missing = list(world.get("missing_inputs") or [])
    graph = _row(world.get("graph"))
    missing.extend(str(item) for item in graph.get("warnings") or ())
    physical = _row(world.get("physical"))
    for assessment in (physical.get("assessments") or {}).values():
        missing.extend(str(item) for item in (_row(assessment).get("missing_inputs") or ()))
    for row in payload.get("forecast_bands") or ():
        if not row.get("available"):
            missing.extend(str(item) for item in row.get("missing_inputs") or ())
    dqs = _row(payload.get("dqs"))
    if dqs.get("status") in {"BLOCKED", "DEGRADED"}:
        missing.append(f"dqs:{dqs['status']}")
    return list(dict.fromkeys(item for item in missing if item))[:12]


def _evidence_used(payload: Mapping[str, Any]) -> list[str]:
    used: list[str] = []
    for headline in payload.get("headlines") or ():
        used.append(f"headline:{str(_row(headline).get('title') or '')[:80]}")
    for row in (payload.get("event_timeline") or ())[:4]:
        item = _row(row)
        used.append(
            f"timeline:{item.get('source') or 'unknown'}:{str(item.get('title') or '')[:70]}"
        )
    for event in _row(payload.get("world")).get("events") or ():
        row = _row(event)
        used.append(f"event:{row.get('event_id') or _event_type_label(row.get('event_type'))}")
    graph = _row(_row(payload.get("world")).get("graph"))
    if graph.get("version"):
        used.append(f"world_graph:{graph['version']}")
    scenario = _row(_row(payload.get("world")).get("scenario"))
    if scenario.get("status"):
        used.append(f"scenario:{scenario['status']}")
    for row in payload.get("forecast_bands") or ():
        if row.get("available"):
            used.append(f"forecast:{row['symbol']}/{row['horizon']}")
    return list(dict.fromkeys(used))[:16]


def _actionability(payload: Mapping[str, Any]) -> str:
    gate = _row(payload.get("risk_gate"))
    dqs = _row(payload.get("dqs"))
    if dqs.get("status") == "BLOCKED":
        return "NO_ACTION_DATA_BLOCKED"
    if gate.get("action") and gate.get("action") != "HOLD":
        return f"NO_ACTION_RISK_GATE_{gate['action']}"
    if payload.get("affected_assets"):
        return "OBSERVE_ONLY"
    return "NO_ACTION_NO_VERIFIED_IMPACT"


def _fallback(payload: Mapping[str, Any], *, reason: str) -> dict[str, Any]:
    world = _row(payload.get("world"))
    events = world.get("events") or []
    headlines = payload.get("headlines") or []
    assets = list(payload.get("affected_assets") or [])
    graph = _row(world.get("graph"))
    channels = list(graph.get("factor_channels") or [])
    if events:
        first = _row(events[0])
        summary = (
            f"{_event_type_label(first.get('event_type'))} için doğrulanmış kanıt bulundu. "
            f"Kaynak güveni {first.get('source_confidence') if first.get('source_confidence') is not None else 'belirsiz'}; "
            f"etkilenen adaylar: {', '.join(assets) if assets else 'henüz eşleşmedi'}."
        )
    elif headlines:
        summary = f"Yeni haber akışında {len(headlines)} başlık var; yapılandırılmış jeopolitik eşleşme henüz kesinleşmedi."
    else:
        summary = "Yeni doğrulanmış dünya olayı veya haber başlığı bulunamadı."
    why = (
        f"İzlenen kanallar: {', '.join(channels)}."
        if channels else "Etki kanalı için yeterli yapılandırılmış bağlantı yok."
    )
    watch = _missing_data(payload) or ["Yeni bağımsız kaynak doğrulaması", "emtia fiyat/volatilite verisi"]
    invalidators: list[str] = []
    for event in world.get("scenario", {}).get("events") or []:
        for scenario in _row(event).get("scenarios") or ():
            invalidators.extend(_row(scenario).get("invalidators") or ())
    return {
        "status": "OK" if events or headlines else "NO_EVENT",
        "trigger": "WORLD_EVENT" if events else "NEWS_SCAN" if headlines else "NO_EVENT",
        "source": "fallback",
        "model": None,
        "title": _event_title(payload),
        "summary": summary,
        "event_timeline": payload.get("event_timeline") or [],
        "timeline_summary": payload.get("timeline_summary") or "",
        "why_it_matters": why,
        "what_to_watch": list(dict.fromkeys(str(item) for item in watch))[:8],
        "invalidators": list(dict.fromkeys(str(item) for item in invalidators))[:8],
        "affected_assets": assets,
        "scenario_report": world.get("scenario"),
        "forecast_bands": payload.get("forecast_bands") or [],
        "actionability": _actionability(payload),
        "execution": "NO_EXECUTION",
        "evidence_used": _evidence_used(payload),
        "missing_data": _missing_data(payload),
        "warnings": [reason] if reason else [],
        "llm": {"mode": llm_client.get_mode(), "source": "fallback", "cached": False, "tokens_used": 0},
    }


def _parse(text: str) -> dict[str, Any] | None:
    out: dict[str, Any] = {}
    current: str | None = None
    for line in text.splitlines():
        value = line.strip()
        matched = False
        for marker, key in _MARKERS:
            if value.upper().startswith(marker):
                current = key
                out[key] = value[len(marker):].strip()
                matched = True
                break
        if not matched and current and value:
            out[current] = f"{out.get(current, '')}\n{value}".strip()
    if not str(out.get("summary") or "").strip():
        return None
    for key in ("what_to_watch", "invalidators"):
        out[key] = [line.strip().lstrip("-•").strip() for line in str(out.get(key) or "").splitlines() if line.strip()]
    return out


def _prompt(payload: Mapping[str, Any]) -> tuple[str, str]:
    system = SYSTEM_RULES + (
        " Ek kural: Bu dünya raporu sayısal işlem hedefi veya emir üretmez. "
        "Yalnızca verilen kanıtı Türkçe özetle; verilen JSON'da bulunmayan bir "
        "olay, ülke, fiyat, hedef veya kesinlik uydurma."
    )
    user = (
        "Aşağıdaki yapılandırılmış backend kanıtını yönetici özeti olarak açıkla. "
        "Yalnızca şu biçimi kullan; başka satır yazma:\n"
        "TITLE: <kısa başlık>\nSUMMARY: <2-3 cümle>\n"
        "WHY_IT_MATTERS: <etki zinciri; kesinlik iddiası yok>\n"
        "WHAT_TO_WATCH:\n- <izlenecek veri veya teyit>\n"
        "INVALIDATORS:\n- <senaryoyu geçersiz kılacak kanıt; yoksa yok>\n\n"
        f"BACKEND_EVIDENCE:\n{json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)}"
    )
    return system, user


def build_world_brief(
    *,
    headlines: Iterable[Any] | None = None,
    world_state: Any = None,
    causal_shadow: Any = None,
    portfolio_risk: Any = None,
    risk_gate: Mapping[str, Any] | None = None,
    dqs: Mapping[str, Any] | None = None,
    allow_llm: bool = True,
) -> dict[str, Any]:
    """Return one cached narrative view over verified world evidence.

    This function is safe to call from polling endpoints: unchanged evidence
    hits the existing file cache and does not spend tokens or call a provider.
    """
    payload = _evidence(
        headlines=headlines,
        world_state=world_state,
        causal_shadow=causal_shadow,
        portfolio_risk=portfolio_risk,
        risk_gate=risk_gate,
        dqs=dqs,
    )
    digest = _stable_digest(payload)
    # The first-screen cockpit must not wait for local LLM inference. Keep a
    # separate cache namespace so a deferred fallback never masks a later
    # full narrative request from the detailed world-brief panel.
    cache_key = f"world-brief|{digest}|{'llm' if allow_llm else 'fallback'}"
    cached = cache.get(cache_key)
    if cached is not None:
        cached = dict(cached)
        meta = dict(cached.get("llm") or {})
        meta["cached"] = True
        cached["llm"] = meta
        return cached

    fallback = _fallback(payload, reason="llm_off")
    if not payload["headlines"] and not _row(payload["world"]).get("events"):
        cache.put(cache_key, fallback)
        return fallback

    if not allow_llm:
        fallback["llm"]["fallback_reason"] = "llm_deferred"
        cache.put(cache_key, fallback)
        return fallback

    enabled = os.environ.get("WORLD_BRIEF_LLM_ENABLED", "1").strip().lower() not in {"0", "false", "no", "off"}
    mode = llm_client.get_mode()
    client = llm_client.get_client() if enabled else None
    if client is None:
        fallback["llm"]["fallback_reason"] = "llm_disabled" if not enabled else ("llm_off" if mode == "off" else "no_api_key")
        cache.put(cache_key, fallback)
        return fallback

    system, user = _prompt(payload)
    max_tokens = min(budget.max_tokens_per_request(), 500)
    estimated = (len(system) + len(user)) // 4 + max_tokens
    client = budget.gate(client, estimated)  # dolu bütçede yalnız yerel sağlayıcı kalır
    if client is None:
        fallback["llm"]["fallback_reason"] = "budget_exceeded"
        cache.put(cache_key, fallback)
        return fallback
    try:
        completion = client.complete(system, user, max_tokens)
    except Exception:
        completion = None
    if completion is None:
        fallback["llm"]["fallback_reason"] = "llm_error"
        cache.put(cache_key, fallback)
        return fallback
    used = completion.input_tokens + completion.output_tokens
    budget.record(used, completion.source)
    parsed = _parse(completion.text)
    if parsed is None:
        fallback["llm"]["fallback_reason"] = "invalid_format"
        fallback["llm"]["tokens_used"] = used
        cache.put(cache_key, fallback)
        return fallback
    from packages.learning import agent_eval

    agent_eval.observe("world_brief", completion.text, user, model=completion.model, source=completion.source,
                       tokens=used)
    result = dict(fallback)
    for key in ("title", "summary", "why_it_matters"):
        if parsed.get(key):
            result[key] = str(parsed[key])[:1200]
    for key in ("what_to_watch", "invalidators"):
        if parsed.get(key):
            result[key] = [str(item)[:240] for item in parsed[key]][:8]
    result["source"] = "llm"
    result["model"] = completion.model
    result["llm"] = {
        "mode": mode,
        "source": "llm",
        "model": completion.model,
        "cached": False,
        "tokens_used": used,
        "fallback_reason": None,
    }
    # Structured evidence is always backend-owned; the model cannot replace it.
    result["affected_assets"] = payload["affected_assets"]
    result["event_timeline"] = payload.get("event_timeline") or []
    result["timeline_summary"] = payload.get("timeline_summary") or ""
    result["scenario_report"] = _row(payload["world"]).get("scenario")
    result["forecast_bands"] = payload["forecast_bands"]
    result["evidence_used"] = _evidence_used(payload)
    result["missing_data"] = _missing_data(payload)
    result["actionability"] = _actionability(payload)
    result["execution"] = "NO_EXECUTION"
    cache.put(cache_key, result)
    return result


__all__ = ["build_world_brief"]

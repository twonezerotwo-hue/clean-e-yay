"""Gözlemlenebilirlik panosu (hedef mimari op_obs) — tek uç, salt okuma.

Bir yerde: tick aşama süreleri (p50/p95), sağlayıcı başına başarı oranı (çağrı ve yedeğe
düşme), ücretsiz kota kullanımı, maliyet (uzak YZ token kullanımı ve günlük bütçe), canlı
akışlar, öğrenme turunun son durumu; ayrıca
- alarm doğruluğu: alarm geçmişinden (açıldı/düzeldi) son 7 günde dönem sayısı, ortalama
  süre ve "çırpınma" payı (10 dakikadan kısa sürüp kendiliğinden düzelen dönem — gürültü
  alarmı vekili), tekrar hatırlatma sayısı;
- kritik açıklama yakalama: son 30 günün önemli takvim olaylarından sonucu yakalananların
  payı ve açıklamadan ilk doğrulayıcı başlığa kadar geçen süre (tespit gecikmesi, medyan dk).
Karar, kapı ya da alarm kurallarını değiştirmez.
"""
from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Any

FLAP_SEC = 600


def history_path() -> Path:
    return Path(os.environ.get("OPS_ALERT_HISTORY_PATH", "data/runtime/ops_alert_history.jsonl"))


def _parse(ts: Any) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(ts))
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except (TypeError, ValueError):
        return None


def alert_accuracy(now: datetime, days: int = 7) -> dict[str, Any]:
    since = now - timedelta(days=days)
    rows = []
    p = history_path()
    for f in (p.with_name(p.name + ".1"), p):
        try:
            rows += [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()]
        except (OSError, ValueError):
            continue
    per: dict[str, dict[str, Any]] = {}
    for r in rows:
        at = _parse(r.get("at"))
        if at is None or at < since:
            continue
        k = per.setdefault(str(r.get("key")), {"raised": 0, "resolved": 0, "repeats": 0, "durations": []})
        ev = r.get("event")
        if ev == "raised":
            k["raised"] += 1
        elif ev == "repeat":
            k["repeats"] += 1
        elif ev == "resolved":
            k["resolved"] += 1
            if r.get("duration_sec") is not None:
                k["durations"].append(float(r["duration_sec"]))
    out, all_d = {}, []
    for key, k in sorted(per.items()):
        d = k.pop("durations")
        all_d += d
        out[key] = {**k, "mean_duration_min": round(sum(d) / len(d) / 60, 1) if d else None,
                    "flapping_share": round(sum(1 for x in d if x < FLAP_SEC) / len(d), 3) if d else None}
    return {"window_days": days, "by_key": out, "episodes": sum(v["raised"] for v in out.values()),
            "flapping_share": round(sum(1 for x in all_d if x < FLAP_SEC) / len(all_d), 3) if all_d else None}


def release_capture(now: datetime, days: int = 30) -> dict[str, Any]:
    from packages.learning import event_outcomes

    try:
        records = list((event_outcomes._load().get("events") or {}).values())
    except Exception:
        records = []
    since = now - timedelta(days=days)
    released, captured, lags = 0, 0, []
    for r in records:
        rel = _parse(r.get("release_ts"))
        if rel is None or rel < since or rel > now or str(r.get("importance", "high")).lower() != "high":
            continue
        released += 1
        outcome = r.get("outcome") or {}
        if outcome.get("direction") in {"low", "high"}:
            captured += 1
            seen = [t for t in (_parse(h.get("ts")) for h in outcome.get("headlines") or []) if t and t >= rel]
            if seen:
                lags.append((min(seen) - rel).total_seconds() / 60)
    return {"window_days": days, "released": released, "captured": captured,
            "capture_share": round(captured / released, 3) if released else None,
            "median_detection_min": round(median(lags), 1) if lags else None}


def providers() -> dict[str, Any]:
    from packages.data.ingestion.pipeline import get_cached_snapshot

    try:
        status = dict(getattr(get_cached_snapshot(), "provider_status", None) or {})
    except Exception:
        status = {}
    out = {}
    for name, st in sorted(status.items()):
        st = st if isinstance(st, dict) else getattr(st, "__dict__", {})
        calls, fb = int(st.get("calls") or 0), int(st.get("fallbacks") or 0)
        out[name] = {"status": st.get("status"), "calls": calls, "fallbacks": fb,
                     "success_share": round(1 - fb / calls, 3) if calls else None,
                     "last_success_at": st.get("last_success_at"), "last_error": st.get("last_error")}
    ok = [v for v in out.values() if str(v["status"]).lower() == "ok"]
    return {"count": len(out), "ok": len(ok), "by_provider": out}


def _binance_status() -> dict[str, Any]:
    from packages.data.providers.ohlcv import binance_ws

    return binance_ws.status()


def _cost() -> dict[str, Any]:
    """Maliyet: bugünkü uzak YZ token kullanımı ve günlük bütçe (veri kaynakları ücretsiz plan)."""
    try:
        from packages.agent.llm import budget

        used, cap = budget.used_tokens(), budget.daily_budget()
        return {"llm_tokens_today": used, "llm_daily_budget": cap,
                "llm_budget_share": round(used / cap, 3) if cap else None}
    except Exception:
        return {}


def report(now: datetime | None = None) -> dict[str, Any]:
    from packages.data.providers import connector, quota
    from packages.data.providers.ohlcv import kraken_ws
    from packages.ops import metrics

    now = now or datetime.now(UTC)
    try:
        from packages.learning import run_store

        last_run = run_store.load() or {}
    except Exception:
        last_run = {}
    tick = metrics.tick_metrics()
    return {
        "generated_at": now.isoformat(),
        "tick": {"status": tick.get("status"), "samples": tick.get("samples"),
                 "total_sec": (tick.get("stages_sec") or {}).get("total"),
                 "trigger": _trigger()},
        "providers": providers(),
        "quota": quota.usage(),
        "connectors": {k: v for k, v in connector.status().items() if k != "quota"},
        "streams": {"kraken_ws": kraken_ws.status(), "binance_ws": _binance_status()},
        "cost": _cost(),
        "learning": {k: last_run.get(k) for k in ("status", "completed_at", "duration_ms")}
                    | {"errors": len(last_run.get("errors") or [])},
        "alerts": alert_accuracy(now),
        "releases": release_capture(now),
        "agents": _agents(),
    }


def _trigger() -> dict[str, Any]:
    """Olay tetikleyici (kh_trigger): bugün turları ne başlattı."""
    try:
        from packages.ops import tick_trigger

        return tick_trigger.status()
    except Exception:
        return {}


def _agents() -> dict[str, Any]:
    """Ajan orkestratörü (ag_orch) + grafik ajanı/incelemesi (ag_chart, kh_chart)."""
    try:
        from packages.agent import chart_agent, orchestrator
        from packages.learning import news_label_race

        race = news_label_race.report()
        main = (race.get("horizons") or {}).get("24h") or {}
        return {**orchestrator.status(), "chart": chart_agent.report(),
                "news_race": {"status": race.get("status"), "readout_after": race.get("readout_after"),
                              "min_pairs": race.get("min_pairs"), "pairs": main.get("pairs"),
                              "resolved": main.get("resolved"), "agent_hit": main.get("agent_hit"),
                              "classifier_hit": main.get("classifier_hit"), "placebo_hit": main.get("placebo_hit")}}
    except Exception:
        return {}


__all__ = ["alert_accuracy", "history_path", "providers", "release_capture", "report"]

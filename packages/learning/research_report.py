"""Araştırma raporu (hedef mimari rs_reports) — tek, sürümlü, tekrar üretilebilir.

Performans kanıtı, alt-sinyal karnesi, şampiyon/aday replay ve yürüyen test, stres
senaryoları, kapı karşı-olgu özeti ve rejim görünümü tek belgede; başında üreten
kodun ve yapılandırmanın sürümü (commit, eşik özeti, ağırlık sürümü) ve içeriğin
özeti (`report_id`). Aynı girdilerle aynı `report_id` çıkar. JSON ve uzun biçimli
CSV (bölüm, anahtar yolu, değer) olarak dışa aktarılır. Salt okuma; karara dokunmaz.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any


def _performance() -> Any:
    from packages.learning.summary import build_summary

    return build_summary().get("performance_readiness")


def _subsignal() -> Any:
    from packages.learning import subsignal_scorecard

    return json.loads(subsignal_scorecard.artifact_path().read_text(encoding="utf-8"))


def _replay() -> Any:
    from packages.learning import champion_replay

    return champion_replay.viewmodel()


def _stress() -> Any:
    from packages.paper import state as paper_state
    from packages.risk import stress

    return stress.report(paper_state.load())


def _gates(days: int = 7) -> Any:
    """Son günlerde çözülen adaylar: açılanlar ve ilk engele göre ortalama net R."""
    from datetime import timedelta

    from packages.learning import gate_counterfactual

    today = datetime.now(UTC).date()
    rows: list[tuple[str, dict]] = []
    for i in range(days):
        day = (today - timedelta(days=i)).isoformat()
        rows.extend((day, r) for r in gate_counterfactual.load_day(day))
    by_gate: dict[str, list[float]] = {}
    by_day: dict[str, dict[str, list[float]]] = {}
    for day, r in rows:
        if r.get("net_r") is None:
            continue
        key = "opened" if r.get("opened") else str((r.get("blocked_by") or [r.get("final_blocker") or "?"])[0])
        parts = key.split(":")
        if len(parts) >= 3 and parts[-1].rstrip("s").isdigit():   # market_closed:15m:10800s → market_closed
            key = parts[0]
        by_gate.setdefault(key, []).append(float(r["net_r"]))
        by_day.setdefault(key, {}).setdefault(day, []).append(float(r["net_r"]))
    # Gün kümeli sınama için gün başına ortalama (rs_hypo).
    return {"window_days": days, "resolved": sum(len(v) for v in by_gate.values()),
            "by_first_blocker": {k: {"n": len(v), "mean_net_r": round(sum(v) / len(v), 4),
                                     "day_means": {d: round(sum(x) / len(x), 4) for d, x in sorted(by_day[k].items())}}
                                 for k, v in sorted(by_gate.items())}}


def _feedback() -> Any:
    from packages.learning import owner_feedback

    return owner_feedback.report()


def _agent_eval() -> Any:
    from packages.learning import agent_eval

    return agent_eval.evaluate()


def _reactions() -> Any:
    from packages.learning import reaction_study

    return reaction_study.report()


def _live_replay() -> Any:
    from packages.learning import live_replay

    return live_replay.latest()


def _news_agent() -> Any:
    from packages.agent import news_analyst

    return news_analyst.report()


def _risk_audit() -> Any:
    from packages.agent import risk_auditor

    return risk_auditor.report()


def _regime() -> Any:
    from packages.decision import read_model
    from packages.regime import report as regime_report

    return regime_report.current_view(read_model.current())


SECTIONS: dict[str, Callable[[], Any]] = {
    "performance": _performance,
    "subsignal_scorecard": _subsignal,
    "champion_replay": _replay,
    "live_replay": _live_replay,
    "news_agent": _news_agent,
    "risk_audit": _risk_audit,
    "stress": _stress,
    "gate_counterfactual": _gates,
    "owner_feedback": _feedback,
    "reaction_study": _reactions,
    "agent_eval": _agent_eval,
    "regime": _regime,
}


def build() -> dict[str, Any]:
    from packages.data.registry.loader import active_weights_version
    from packages.decision import record

    sections: dict[str, Any] = {}
    for name, fn in SECTIONS.items():
        try:
            sections[name] = fn()
        except Exception as exc:   # bir bölüm yoksa rapor yine üretilir, eksik açıkça yazılır
            sections[name] = {"status": "NO_DATA", "error": type(exc).__name__}
    try:
        from packages.learning import hypotheses

        sections["hypotheses"] = hypotheses.generate(sections)
    except Exception as exc:
        sections["hypotheses"] = {"status": "NO_DATA", "error": type(exc).__name__}
    core = record.versions()
    versions = {"code": core.get("commit"), "thresholds": core.get("thresholds"),
                "weights_version": active_weights_version(), "weights_digest": core.get("weights")}
    body = json.dumps({"versions": versions, "sections": sections}, sort_keys=True, default=str)
    return {
        "report_id": hashlib.sha256(body.encode("utf-8")).hexdigest()[:16],
        "generated_at": datetime.now(UTC).isoformat(),
        "versions": versions,
        "sections": sections,
    }


def _flatten(prefix: str, value: Any, out: list[tuple[str, str]]) -> None:
    if isinstance(value, dict):
        for k in sorted(value, key=str):
            _flatten(f"{prefix}.{k}" if prefix else str(k), value[k], out)
    elif isinstance(value, list) and value and all(isinstance(v, (dict, list)) for v in value):
        for i, v in enumerate(value):
            _flatten(f"{prefix}[{i}]", v, out)
    else:
        out.append((prefix, json.dumps(value, ensure_ascii=False, default=str) if isinstance(value, list) else
                    ("" if value is None else str(value))))


def to_csv(report: dict[str, Any], section: str | None = None) -> str:
    """Uzun biçimli CSV: report_id, bölüm, anahtar yolu, değer."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["report_id", "section", "key", "value"])
    for k, v in sorted((report.get("versions") or {}).items()):
        w.writerow([report["report_id"], "versions", k, "" if v is None else v])
    for name, payload in (report.get("sections") or {}).items():
        if section and name != section:
            continue
        rows: list[tuple[str, str]] = []
        _flatten("", payload, rows)
        for key, val in rows:
            w.writerow([report["report_id"], name, key, val])
    return buf.getvalue()


__all__ = ["SECTIONS", "build", "to_csv"]

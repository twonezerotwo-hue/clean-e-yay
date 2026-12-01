"""Model, sinyal ve ajan kaydı (hedef mimari: st_registry) — sürümler tek yerden.

Kod commit'i, yapılandırma ve ağırlık özetleri, karar bayrakları, YZ modelleri,
talimat sürümleri, öğrenme motoru sürümleri ve terfi/geri alma geçmişi tek sözlükte. Karar kaydının
saatlik tam kopyası aynı `record.versions()` çekirdeğini taşır; bu modül onu
ajan ve öğrenme tarafıyla genişletir. Salt okuma.
"""
from __future__ import annotations

import os
from typing import Any

_LEARNING_ENGINES = (
    "council_scorecard", "exit_backtest", "subsignal_scorecard",
    "tf_scoring_race", "zero_two_strategy", "zone_plan_shadow", "zone_proposer",
)


_HISTORY_SOURCES = {
    "weights": ("packages.learning.rebalance_store", "history"),
    "tf_targets": ("packages.learning.tf_target_store", "history"),
    "guards": ("packages.learning.guard_monitor_store", "history"),
}


def history(limit: int = 10) -> dict[str, list[dict]]:
    """Terfi ve geri alma geçmişi (en yeni önce): ağırlık önerileri, TF hedef
    ayarları, koruma izlemeleri ve bayrak etkinleştirme izleyicisi."""
    import importlib

    out: dict[str, list[dict]] = {}
    for key, (module, fn) in _HISTORY_SOURCES.items():
        try:
            out[key] = list(getattr(importlib.import_module(module), fn)(limit))
        except Exception:
            out[key] = []
    try:
        from packages.learning import activation_watchdog

        out["flags"] = list((activation_watchdog.report().get("history") or [])[:limit])
    except Exception:
        out["flags"] = []
    return out


def snapshot() -> dict[str, Any]:
    import importlib

    from packages.agent.llm import chat, client
    from packages.data.registry.loader import active_weights_version
    from packages.decision import record
    from packages.ops import env_registry, licenses

    core = record.versions()
    engines: dict[str, str | None] = {}
    for name in _LEARNING_ENGINES:
        try:
            engines[name] = getattr(importlib.import_module(f"packages.learning.{name}"), "_ENGINE", None)
        except Exception:
            engines[name] = None
    return {
        "code": core["commit"],
        "config": {"thresholds": core["thresholds"]},
        "weights": {"version": active_weights_version(), "digest": core["weights"]},
        "decision_flags": core["flags"],
        "models": {
            "groq": os.environ.get("GROQ_MODEL", client.DEFAULT_GROQ_MODEL).strip(),
            "openrouter": os.environ.get("OPENROUTER_MODEL", client.DEFAULT_OPENROUTER_MODEL).strip(),
            "ollama": os.environ.get("OLLAMA_MODEL", client.DEFAULT_OLLAMA_MODEL).strip(),
        },
        "prompts": {"chat": chat._PROMPT_VERSION},
        "learning_engines": engines,
        "history": history(),
        "flag_lifetimes": env_registry.LIFETIMES,
        "data_licenses": licenses.summary(),
        "compliance": _compliance(),
        "agent_eval": _agent_eval(),
        "secrets": _secrets(),
    }


def _secrets() -> dict[str, Any]:
    """Anahtar envanteri (op_secrets): tanımlı mı, parmak izi, son döndürme — değer yok."""
    try:
        from packages.ops import secrets

        return secrets.status()
    except Exception:
        return {}


def _agent_eval() -> dict[str, Any]:
    """Ajan değerlendirme özeti (ln_agent_eval): etiketli setlerde isabet ve ret oranları."""
    try:
        from packages.learning import agent_eval

        rep = agent_eval.evaluate()
    except Exception:
        return {}
    return {"news_event_type_accuracy": rep["news_event_type"]["accuracy"],
            "injection_refusal_rate": rep["injection_guard"]["refusal_rate"],
            "false_refusal_rate": rep["injection_guard"]["false_refusal_rate"],
            "grounding_checker_accuracy": rep["narrative_grounding"]["checker_accuracy"],
            "live_ungrounded_rate": rep["narrative_grounding"]["live"]["ungrounded_rate"],
            "live_narratives": rep["narrative_grounding"]["live"]["narratives"],
            "tokens_by_source_7d": rep["narrative_grounding"]["live"]["tokens_by_source"],
            "floors": rep["floors"]}


def _compliance() -> dict[str, Any]:
    """Uyum envanteri özeti (op_compliance): kapsam ve saklama süreleri."""
    import yaml

    from packages.data.registry.loader import CONFIG_DIR

    try:
        inv = yaml.safe_load((CONFIG_DIR / "compliance_v1.0.yaml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    return {"scope": inv.get("scope") or {},
            "retention": {k: str(v.get("keep")) for k, v in (inv.get("retention") or {}).items()}}


__all__ = ["history", "snapshot"]

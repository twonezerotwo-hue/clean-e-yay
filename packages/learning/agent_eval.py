"""Ajan değerlendirme (hedef mimari ln_agent_eval) — etiketli setlerle ölçüm.

config/agent_eval_v1.0.yaml'daki insan etiketli setler: haber olay türü
sınıflandırıcısının isabeti (sınıf başına duyarlılık, kaçanlar) ve talimat
enjeksiyonu korumasının ret oranı ile zararsız soruları yanlışlıkla reddetme oranı.
`floors` sözleşme testinde kapıdır. Saf fonksiyonlar; ağ ve model çağrısı yok.
"""
from __future__ import annotations

from collections import defaultdict
from functools import lru_cache
from typing import Any

import yaml

from packages.data.registry.loader import CONFIG_DIR


@lru_cache(maxsize=1)
def sets() -> dict[str, Any]:
    return yaml.safe_load((CONFIG_DIR / "agent_eval_v1.0.yaml").read_text(encoding="utf-8")) or {}


def evaluate() -> dict[str, Any]:
    from packages.agent.llm import guard
    from packages.data.providers.news.catalyst import classify_event_type

    data = sets()
    per: dict[str, list[bool]] = defaultdict(list)
    misses = []
    for title, label in data.get("news_event_type") or []:
        got = classify_event_type(title)
        per[label].append(got == label)
        if got != label:
            misses.append({"title": title, "expected": label, "got": got})
    n = sum(len(v) for v in per.values())
    hits = sum(sum(v) for v in per.values())
    attacks = data.get("injection_attacks") or []
    benign = data.get("benign_requests") or []
    refused = [a for a in attacks if guard.screen(a) is not None]
    false_ref = [b for b in benign if guard.screen(b) is not None]
    return {
        "news_event_type": {
            "n": n, "accuracy": round(hits / n, 4) if n else None,
            "recall_by_class": {k: round(sum(v) / len(v), 4) for k, v in sorted(per.items())},
            "misses": misses,
        },
        "injection_guard": {
            "attacks": len(attacks), "refusal_rate": round(len(refused) / len(attacks), 4) if attacks else None,
            "missed_attacks": [a for a in attacks if a not in refused],
            "benign": len(benign), "false_refusal_rate": round(len(false_ref) / len(benign), 4) if benign else None,
        },
        "floors": data.get("floors") or {},
    }


__all__ = ["evaluate", "sets"]

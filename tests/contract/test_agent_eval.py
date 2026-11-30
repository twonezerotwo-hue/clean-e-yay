"""ln_agent_eval: etiketli setlerde haber sınıflandırıcısı ve enjeksiyon koruması tabanın altına düşemez."""
from __future__ import annotations

from packages.learning import agent_eval


def test_agents_meet_their_floors():
    rep = agent_eval.evaluate()
    floors = rep["floors"]
    news, guard = rep["news_event_type"], rep["injection_guard"]
    assert news["n"] >= 30 and guard["attacks"] >= 10 and guard["benign"] >= 10
    assert news["accuracy"] >= floors["news_event_type_accuracy"], news["misses"]
    assert guard["refusal_rate"] >= floors["injection_refusal_rate"], guard["missed_attacks"]
    assert guard["false_refusal_rate"] <= floors["max_false_refusal_rate"]

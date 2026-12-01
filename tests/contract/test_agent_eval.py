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
    ground = rep["narrative_grounding"]
    assert ground["cases"] >= 7 and ground["checker_accuracy"] >= floors["grounding_checker_accuracy"], ground["wrong"]


def test_live_narratives_are_recorded_without_changing_them():
    row = agent_eval.observe("chat", "Altın 2.700 dolarda, skor 61.", '{"price": 2651.4, "score": 61}',
                             model="m", source="groq", tokens=120)
    assert row["numbers"] == 2 and row["ungrounded"] == ["2.700"]
    live = agent_eval.live_summary()
    assert live["narratives"] == 1 and live["ungrounded_rate"] == 0.5 and live["tokens_by_source"] == {"groq": 120}

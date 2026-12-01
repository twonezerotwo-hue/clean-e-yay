"""kh_newstag ölçümü: haber analisti ajanı vs sınıflandırıcı — eşleşme, isabet, plasebo ve
önceden yazılmış okuma kuralı; ajan fiyat bandını alıntı diye veremez."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from packages.agent import news_analyst
from packages.learning import news_label_race as race

T0 = datetime(2026, 12, 2, 9, tzinfo=UTC)
GOOD = "Oil prices jumped after three tankers sank in the Strait of Hormuz overnight."


class _Bars:
    """Sembol → sabit getiri (her başlangıçta aynı)."""

    def __init__(self, moves: dict[str, float]) -> None:
        self.moves = moves

    def ret(self, symbol, t0, hours):
        return self.moves.get(symbol)


def _agent(url: str, labels: list[dict], title: str = "t") -> dict:
    return {"key": url, "url": url + "?utm_source=rss", "title": title, "labeled_at": T0.timestamp(), "labels": labels}


def _ledger(url: str, symbols: dict, ts: datetime = T0, title: str = "t") -> dict:
    return {"id": url[-6:], "url": url, "title": title, "ts": ts.isoformat(), "sentiment": "bullish", "symbols": symbols}


def test_ticker_quote_is_not_evidence():
    text = "BTC $61,180.20 + 2.81% " + GOOD
    raw = {"labels": [{"symbol": "BTCUSD", "direction": "bullish", "quote": "BTC $61,180.20 + 2.81%"},
                      {"symbol": "BRENT", "direction": "bullish", "quote": GOOD}]}
    ok, dropped = news_analyst.validate(raw, text, {"BTCUSD", "BRENT"})
    assert [x["symbol"] for x in ok] == ["BRENT"] and dropped == 1
    assert news_analyst.quote_words("BTC $61,180.20 + 2.81%") == 1


def test_pairs_match_by_url_and_filter():
    agent = [_agent("https://ex.com/a", [{"symbol": "BRENT", "direction": "bullish", "quote": GOOD},
                                         {"symbol": "WTI", "direction": "neutral", "quote": GOOD},
                                         {"symbol": "XAUUSD", "direction": "bearish", "quote": "Gold $2,000 -1%"}]),
             _agent("https://ex.com/none", [{"symbol": "BRENT", "direction": "bullish", "quote": GOOD}],
                    title="Başka bir haber")]
    ledger = [_ledger("https://EX.com/a/", {"BRENT": -1.0, "WTI": 1.0, "XAUUSD": 1.0})]
    got, stats = race.pairs(agent, ledger)
    assert [(p["symbol"], p["agent"], p["classifier"]) for p in got] == [("BRENT", 1, -1)]
    assert stats == {"agent_articles": 2, "matched_articles": 1, "weak_quotes": 1, "neutral": 1}
    only = race.agent_only(agent, ledger)
    assert [(p["symbol"], p["agent"]) for p in only] == [("BRENT", 1)]


def test_evaluate_hits_placebo_and_ci():
    matched = []
    for d in range(4):
        t0 = T0 + timedelta(days=d)
        matched += [{"symbol": "UP", "t0": t0, "agent": 1, "classifier": -1},
                    {"symbol": "DOWN", "t0": t0, "agent": -1, "classifier": -1}]
    out = race.evaluate(matched, _Bars({"UP": 0.02, "DOWN": -0.01}), 24)
    assert out["resolved"] == 8 and out["agent_hit"] == 1.0 and out["classifier_hit"] == 0.5
    assert out["placebo_hit"] == 0.5 and out["always_down_hit"] == 0.5 and out["agree_share"] == 0.5
    assert out["diff_ci"] == [0.5, 0.5]
    assert race.evaluate(matched, _Bars({}), 24) == {"pairs": 8, "resolved": 0}


def test_verdict_rule_is_preregistered():
    strong = {"resolved": 80, "agent_hit": 0.62, "placebo_hit": 0.5, "always_down_hit": 0.55, "diff_ci": [0.02, 0.15]}
    assert race.verdict(strong, datetime(2026, 12, 10, tzinfo=UTC)) == "COLLECTING"       # okuma tarihinden önce
    assert race.verdict({**strong, "resolved": 59}, datetime(2026, 12, 16, tzinfo=UTC)) == "COLLECTING"
    assert race.verdict(strong, datetime(2026, 12, 16, tzinfo=UTC)) == "AGENT_BETTER"
    assert race.verdict({**strong, "diff_ci": [-0.01, 0.1]}, datetime(2026, 12, 16, tzinfo=UTC)) == "NO_EVIDENCE"
    assert race.verdict({**strong, "always_down_hit": 0.7}, datetime(2026, 12, 16, tzinfo=UTC)) == "NO_EVIDENCE"


def test_run_if_due_writes_report(tmp_path, monkeypatch):
    lab = tmp_path / "labels.jsonl"
    led = tmp_path / "ledger.jsonl"
    lab.write_text(json.dumps(_agent("https://ex.com/a", [{"symbol": "BRENT", "direction": "bullish", "quote": GOOD}]))
                   + "\n", encoding="utf-8")
    led.write_text(json.dumps(_ledger("https://ex.com/a", {"BRENT": 1.0})) + "\n", encoding="utf-8")
    monkeypatch.setenv("NEWS_AGENT_LABELS_PATH", str(lab))
    monkeypatch.setenv("NEWS_EVENT_LEDGER_PATH", str(led))
    monkeypatch.setattr(race, "_Bars", lambda: _Bars({"BRENT": 0.01}))
    rep = race.run_if_due()
    assert rep["status"] == "COLLECTING" and rep["horizons"]["24h"]["agent_hit"] == 1.0
    assert race.run_if_due() == {"status": "SKIP_FRESH"}
    assert race.report()["matched_articles"] == 1

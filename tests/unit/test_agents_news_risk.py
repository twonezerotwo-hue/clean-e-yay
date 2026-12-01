"""ag_news + ag_risk: alıntısı metinde olmayan etiket atılır; risk bulguları deterministik."""
from __future__ import annotations

from types import SimpleNamespace

from packages.agent import news_analyst, risk_auditor

TEXT = ("Oil prices jumped after three tankers sank in the Strait of Hormuz. Analysts expect Brent "
        "to stay elevated while shipping insurance costs climb.")


def test_news_labels_must_quote_the_article():
    raw = {"labels": [
        {"symbol": "BRENT", "direction": "bullish", "strength": 0.8,
         "quote": "Oil prices jumped after three tankers sank in the Strait of Hormuz."},
        {"symbol": "XAUUSD", "direction": "bullish", "strength": 0.5, "quote": "Gold surged to a record high today."},
        {"symbol": "NOPE", "direction": "bullish", "quote": "Oil prices jumped after three tankers sank"},
        {"symbol": "BRENT", "direction": "up", "quote": "Analysts expect Brent to stay elevated"}]}
    ok, dropped = news_analyst.validate(raw, TEXT, {"BRENT", "XAUUSD"})
    assert [x["symbol"] for x in ok] == ["BRENT"] and dropped == 3
    assert news_analyst.validate("bozuk", TEXT, {"BRENT"}) == ([], 0)


def test_news_run_writes_ledger_once(monkeypatch):
    from packages.data.providers.news import article_enrichment

    items = {"a1": {"key": "a1", "status": "OK", "word_count": 120, "excerpt": TEXT, "title": "Tankers sink",
                    "fetched_at": "2026-12-01T10:00:00+00:00"}}
    monkeypatch.setattr(article_enrichment, "_load", lambda: {"items": items})

    class _Client:
        name = "ollama"
        model = "local"

        def complete(self, system, user, max_tokens, temperature=0.2):
            return SimpleNamespace(text='{"labels":[{"symbol":"BRENT","direction":"bullish","strength":0.7,'
                                        '"quote":"Analysts expect Brent to stay elevated"}]}',
                                   model="local", source="ollama", input_tokens=10, output_tokens=5)

    out = news_analyst.run(client=_Client())
    assert out == {"status": "OK", "articles": 1, "labels": 1, "dropped": 0}
    assert news_analyst.run(client=_Client())["articles"] == 0          # aynı makale iki kez etiketlenmez
    rep = news_analyst.report()
    assert rep["labels"] == 1 and rep["grounded_share"] == 1.0


def test_risk_findings_are_deterministic():
    pos = [SimpleNamespace(symbol="BTCUSD", side="long", size_usd=10_000, id="p1"),
           SimpleNamespace(symbol="BTCUSD", side="short", size_usd=5_000, id="p2"),
           SimpleNamespace(symbol="ETHUSD", side="long", size_usd=10_000, id="p3")]
    clusters = [{"symbols": ["BTCUSD", "ETHUSD"], "positions": [{}, {}], "cluster_pct": 0.2, "status": "WARNING"}]
    now = [{"symbol": "XAUUSD", "price": 2200.0, "verified": True}, {"symbol": "WTI", "price": None, "verified": False}]
    prev = [{"symbol": "XAUUSD", "price": 2000.0}]
    got = risk_auditor.findings(pos, 100_000, clusters, now, prev)
    kinds = sorted(f["kind"] for f in got)
    assert kinds == ["concentration", "conflict", "data", "data"]
    assert any("%+10.0" in f["text"] for f in got)
    assert len({f["fp"] for f in got}) == 4


def test_label_needs_text_or_graph_support_and_duration_range():
    text = ("Houthi forces attacked two vessels near the Bab el-Mandeb strait on Monday, raising shipping "
            "insurance costs across the region for the coming weeks.")
    raw = {"labels": [
        {"symbol": "BRENT", "direction": "bullish", "strength": 0.7, "duration_h": 72,
         "quote": "Houthi forces attacked two vessels near the Bab el-Mandeb strait on Monday"},
        {"symbol": "TEM", "direction": "bullish", "strength": 0.6, "duration_h": 5000,
         "quote": "Houthi forces attacked two vessels near the Bab el-Mandeb strait on Monday"}]}
    ok, dropped = news_analyst.validate(raw, text, {"BRENT", "TEM"})
    assert dropped == 1 and len(ok) == 1                       # TEM: metinde ne kendisi ne grafik bağı var
    assert ok[0]["support"].startswith("graph:") and ok[0]["duration_h"] == 72
    assert news_analyst.graph_support("BTCUSD", "Sberbank rolls out crypto wallets") == "direct:crypto"
    assert news_analyst.graph_support("TEM", "Satellite mapping finds gold in Kenya") is None
    raw["labels"][0]["duration_h"] = 9999
    assert news_analyst.validate(raw, text, {"BRENT"})[0][0]["duration_h"] is None

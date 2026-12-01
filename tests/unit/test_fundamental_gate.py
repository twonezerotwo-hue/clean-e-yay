"""kh_fund: taze temel sinyal adayın tersini gösteriyorsa açılış yok (yalnız engeller); dosya
özetindeki her sayı kaynak metinde geçmeli."""
from __future__ import annotations

import json
from types import SimpleNamespace

from packages.agent import filing_analyst
from packages.decision import fundamental_gate as fg


def _write(tmp_path, monkeypatch, by_symbol):
    p = tmp_path / "fund.json"
    p.write_text(json.dumps({"by_symbol": by_symbol}), encoding="utf-8")
    monkeypatch.setenv("FUNDAMENTALS_PATH", str(p))
    fg._CACHE.update(mtime=None, by_symbol={})


def test_conflict_blocks_only_opposite_side(tmp_path, monkeypatch):
    _write(tmp_path, monkeypatch, {"NVDA": {"signal": {"direction": "bullish", "strength": 0.35, "sector_etf": "XLK",
                                                       "sector_strength": 0.09, "parts": [{"source": "earnings"}]}}})
    hit = fg.conflict("NVDA", "short")
    assert hit == {"source_symbol": "NVDA", "direction": "bullish", "strength": 0.35, "parts": ["earnings"],
                   "via": "stock"}
    assert fg.conflict("NVDA", "long") is None           # aynı yön büyütmez, engellemez
    assert fg.conflict("XLK", "short") is None           # sektöre yansıyan güç eşiğin altında


def test_weak_or_missing_signal_ignored(tmp_path, monkeypatch):
    _write(tmp_path, monkeypatch, {"TEM": {"signal": {"direction": "bearish", "strength": 0.2}}, "X": {"signal": None}})
    assert fg.conflict("TEM", "long") is None
    monkeypatch.setenv("FUNDAMENTALS_PATH", str(tmp_path / "yok.json"))
    fg._CACHE.update(mtime=None, by_symbol={})
    assert fg.conflict("TEM", "long") is None


def test_summary_numbers_must_come_from_source():
    src = "Revenue is expected to be $130.0 billion, plus or minus 3%. Tax rates between 16.0% and 18.0%."
    assert filing_analyst.grounded("Gelir 130 milyar dolar, vergi %16-18 aralığında bekleniyor.", src)
    assert not filing_analyst.grounded("Gelir 140 milyar dolar bekleniyor.", src)
    assert filing_analyst.grounded("Şirket bir güncelleme yaptı.", src)


def test_filing_run_writes_only_grounded(tmp_path, monkeypatch):
    ev = tmp_path / "events.jsonl"
    ev.write_text("\n".join(json.dumps(e) for e in [
        {"key": "A|g|1", "symbol": "AAA", "type": "guidance", "filed": "2026-11-01",
         "snippets": ["Revenue is expected to be $130.0 billion for the quarter."]},
        {"key": "B|g|2", "symbol": "BBB", "type": "guidance", "filed": "2026-11-02",
         "snippets": ["Outlook raised for the full year with revenue of $5.2 billion."]},
    ]) + "\n", encoding="utf-8")
    monkeypatch.setenv("FUND_EVENTS_PATH", str(ev))
    answers = {"AAA": '{"summary": "Şirket çeyrek gelirinin 130 milyar dolar olmasını bekliyor."}',
               "BBB": '{"summary": "Şirket yıllık gelir beklentisini 9 milyar dolara yükseltti."}'}

    class _C:
        name = "ollama"

        def complete(self, system, user, max_tokens, temperature=0.2, *, json_mode=False):
            text = answers["AAA" if "AAA" in user else "BBB"]
            return SimpleNamespace(text=text, model="m", source="ollama", input_tokens=1, output_tokens=1)

    assert filing_analyst.run(client=_C(), limit=2) == {"status": "OK", "summaries": 1}
    rows = json.loads(filing_analyst.path().read_text(encoding="utf-8"))
    assert {k: v["status"] for k, v in rows.items()} == {"B|g|2": "ungrounded", "A|g|1": "ok"}
    assert filing_analyst.by_symbol() == {"AAA": [{"type": "guidance", "filed": "2026-11-01",
                                                   "summary": "Şirket çeyrek gelirinin 130 milyar dolar olmasını bekliyor."}]}
    assert filing_analyst.run(client=_C()) == {"status": "OK", "summaries": 0}     # aynı olay iki kez özetlenmez

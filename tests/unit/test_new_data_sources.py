"""src_alt / src_ref / src_fund: yeni veri kaynakları — ağa çıkmadan, sahte yanıtlarla."""
from __future__ import annotations

import json
from datetime import date

from packages.data.providers import alt, fundamentals, reference, sources_common


def _online(monkeypatch, responses: dict[str, object]):
    """Ağ izni + URL parçasına göre sahte JSON."""
    monkeypatch.setattr(sources_common, "network_allowed", lambda: True)
    monkeypatch.setattr("packages.data.providers.alt.network_allowed", lambda: True)
    monkeypatch.setattr("packages.data.providers.reference.network_allowed", lambda: True)
    monkeypatch.setattr("packages.data.providers.fundamentals.network_allowed", lambda: True)

    def fake(url, **_kw):
        for part, value in responses.items():
            if part in url:
                return value
        return None

    for mod in (alt, reference, fundamentals):
        monkeypatch.setattr(mod, "get_json", fake)


def test_futures_last_trade_dates_match_exchange_rules():
    assert reference.wti_last_trade(2025, 2) == date(2025, 1, 21)    # 25 Ocak Cumartesi
    assert reference.wti_last_trade(2026, 1) == date(2025, 12, 19)   # 25 Aralık tatil
    assert reference.brent_last_trade(2026, 2) == date(2025, 12, 31)
    assert reference.copper_last_trade(2025, 12) == date(2025, 12, 29)
    assert date(2026, 12, 28) in reference.uk_holidays(2026)         # Noel Cuma → Boxing Day Pazartesi
    assert date(2026, 7, 3) in reference.us_holidays(2026)           # 4 Temmuz Cumartesi → Cuma
    cal = reference.futures_calendar(date(2026, 12, 15))
    assert cal["WTI"]["front"]["last_trade"] == "2026-12-21" and cal["WTI"]["roll_window"] is True
    assert cal["BRENT"]["front"]["contract_month"] == "2027-02"
    assert cal["XAUUSD"]["front"]["contract_month"] == "2026-12"     # altın: aktif aylar
    assert cal["XAUUSD"]["next"][0]["contract_month"] == "2027-02"
    assert cal["XAGUSD"]["next"][0]["contract_month"] == "2027-03"


def test_sector_mapping_and_search_name():
    assert fundamentals.sector_etf("3674") == "XLK" and fundamentals.sector_etf(2834) == "XLV"
    assert fundamentals.sector_etf(1311) == "XLE" and fundamentals.sector_etf(6770) is None
    assert fundamentals._name_word("Tempus AI, Inc.") == "tempus ai"
    assert fundamentals._name_word("SPACE EXPLORATION TECHNOLOGIES CORP") == "space exploration technologies"


def test_earnings_surprise_signal_is_evidence_only():
    row = {"sector_etf": "XLK", "earnings": {"reported": [
        {"date": "2026-11-17", "eps_surprise_pct": 6.13, "revenue_surprise_pct": 4.09}]}}
    sig = fundamentals.signal(row, date(2026, 11, 20))
    assert sig["direction"] == "bullish" and sig["sector_etf"] == "XLK"
    assert sig["sector_strength"] == round(sig["strength"] * 0.25, 3)
    assert fundamentals.signal(row, date(2026, 12, 20)) is None      # 14 günden eski
    stopped = {"trials": {"recent": [{"nct": "N1", "status": "TERMINATED", "updated": "2026-11-15"}]}}
    assert fundamentals.signal(stopped, date(2026, 11, 20))["direction"] == "bearish"


def test_fund_events_recorded_once():
    rows = {"NVDA": {"filings": [{"form": "8-K", "filed": "2026-11-17", "accession": "A1"}],
                     "earnings": {"reported": [{"date": "2026-11-17", "eps_actual": 2.68}]}}}
    assert fundamentals.record_events(rows) == 2
    assert fundamentals.record_events(rows) == 0                     # nokta-zaman: bir kez
    lines = fundamentals.events_path().read_text(encoding="utf-8").splitlines()
    assert {json.loads(x)["type"] for x in lines} == {"filing", "earnings"}
    assert all(json.loads(x)["first_seen"] for x in lines)


def test_alt_collect_with_stale_fallback(monkeypatch):
    llama = {"peggedAssets": [
        {"symbol": "USDT", "pegType": "peggedUSD", "circulating": {"peggedUSD": 110.0},
         "circulatingPrevDay": {"peggedUSD": 100.0}, "circulatingPrevWeek": {"peggedUSD": 100.0},
         "circulatingPrevMonth": {"peggedUSD": 100.0}},
        {"symbol": "EURC", "pegType": "peggedEUR", "circulating": {"peggedEUR": 5.0}}]}
    _online(monkeypatch, {"stablecoins.llama.fi": llama, "fng": {"data": [{"value": "12", "value_classification": "Extreme Fear"}]}})
    out = alt.collect(force=True)
    st = out["sources"]["stablecoins"]
    assert st["status"] == "OK" and st["data"]["total_usd"] == 110.0 and st["data"]["change_1d_pct"] == 10.0
    assert out["sources"]["fear_greed"]["data"]["value"] == 12
    assert out["sources"]["btc_onchain"]["status"] == "UNAVAILABLE"   # yanıt yok → uydurma yok
    _online(monkeypatch, {})                                           # kaynak düştü
    again = alt.collect(force=True)
    assert again["sources"]["stablecoins"]["status"] == "STALE"
    assert again["sources"]["stablecoins"]["data"]["total_usd"] == 110.0  # son iyi veri korunur


def test_fixture_mode_never_writes(monkeypatch, tmp_path):
    monkeypatch.setenv("TEST_USE_MOCK", "true")
    assert alt.collect(force=True) == {}
    assert reference.collect(force=True) == {}
    assert fundamentals.collect(force=True) == {}
    assert not alt.path().exists() and not fundamentals.path().exists()


def test_guidance_direction_from_press_release_text():
    raised = ("Data & Apps revenue increased 33%. Financial Outlook and Guidance Tempus is increasing its full "
              "year 2026 revenue guidance to $1.60 to $1.605 billion, which represents ~25% annual growth.")
    assert fundamentals.classify_guidance(raised)["direction"] == "raised"
    issued = ("Outlook NVIDIA's outlook for the fourth quarter is as follows: Revenue is expected to be $130.0 "
              "billion, plus or minus 3%. GAAP gross margins are expected to be between 71.0% and 72.0%.")
    assert fundamentals.classify_guidance(issued)["direction"] == "issued"
    lowered = "The company is lowering its full year revenue guidance to $2.0 billion due to weaker demand."
    assert fundamentals.classify_guidance(lowered)["direction"] == "lowered"
    history_only = "Revenue increased 40% year over year. Net income grew to $3 million."
    assert fundamentals.classify_guidance(history_only) is None            # geçmiş dönem, beklenti yok
    legal = "These forward-looking statements about expected revenue could differ materially."
    assert fundamentals.classify_guidance(legal) is None
    row = {"guidance": {"filed": "2026-11-02", "direction": "raised", "accession": "A9"}}
    sig = fundamentals.signal(row, date(2026, 11, 20))
    assert sig["direction"] == "bullish" and sig["parts"][0]["source"] == "guidance"

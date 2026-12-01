"""dp_evidence: kredi/likidite/TGA/COT kaynakları (anahtarsız) ve sürpriz ölçeğinin geçmişten
ölçülmesi (en az 8 sürpriz; öncesinde seri tanımındaki ilk ölçek)."""
from __future__ import annotations

import pytest

from packages.data.providers import alt
from packages.data.providers.macro import surprise_history as sh


def test_credit_liquidity_and_net_liquidity(monkeypatch):
    csv = {"BAMLH0A0HYM2": "observation_date,BAMLH0A0HYM2\n2026-10-30,3.43\n2026-11-30,3.60\n",
           "WALCL": "observation_date,WALCL\n2026-10-28,6745635\n2026-11-25,6732044\n",
           "RRPONTSYD": "observation_date,RRPONTSYD\n2026-11-28,.\n2026-11-30,0.242\n"}
    monkeypatch.setattr(alt, "get_text", lambda url, **k: next((v for s, v in csv.items() if s in url), ""))
    tga = {"data": [{"record_date": "2026-11-27", "account_type": "Treasury General Account (TGA) Closing Balance",
                     "open_today_bal": "965602"},
                    {"record_date": "2026-11-20", "account_type": "Treasury General Account (TGA) Closing Balance",
                     "open_today_bal": "880764"}]}
    monkeypatch.setattr(alt, "get_json", lambda url, **k: tga)
    out = alt.credit_liquidity()
    assert out["series"]["BAMLH0A0HYM2"] == {"label": alt.FRED_SERIES["BAMLH0A0HYM2"], "date": "2026-11-30",
                                             "value": 3.6, "change_4w": pytest.approx(0.17)}
    assert out["tga"] == {"date": "2026-11-27", "tga_musd": 965602.0, "change_1w_musd": 84838.0}
    assert out["net_liquidity_musd"] == pytest.approx(6732044 - 965602 - 242.0)


def test_cot_net_and_change(monkeypatch):
    rows = [{"cftc_contract_market_code": "088691", "report_date_as_yyyy_mm_dd": "2026-11-24T00:00:00",
             "noncomm_positions_long_all": "200000", "noncomm_positions_short_all": "50000", "open_interest_all": "500000"},
            {"cftc_contract_market_code": "088691", "report_date_as_yyyy_mm_dd": "2026-11-17T00:00:00",
             "noncomm_positions_long_all": "190000", "noncomm_positions_short_all": "50000", "open_interest_all": "500000"}]
    monkeypatch.setattr(alt, "get_json", lambda url, **k: rows)
    assert alt.cot() == {"XAUUSD": {"report_date": "2026-11-24", "net": 150000.0, "net_pct_oi": 30.0,
                                    "change_1w": 10000.0}}
    monkeypatch.setattr(alt, "get_json", lambda url, **k: None)
    assert alt.cot() is None


def test_surprise_scale_needs_history():
    for i in range(sh.MIN_N - 1):
        assert sh.record("CPI_MOM", f"r{i}", 0.3 + 0.1 * (i % 2), 0.3)
    assert sh.sigma("CPI_MOM") is None                       # 7 sürpriz: ilk ölçek kalır
    assert not sh.record("CPI_MOM", "r0", 0.9, 0.3)          # aynı açıklama iki kez yazılmaz
    sh.record("CPI_MOM", "r7", 0.4, 0.3)
    assert sh.sigma("CPI_MOM") == pytest.approx(0.0534522, rel=1e-4)
    assert sh.summary()["CPI_MOM"]["n"] == sh.MIN_N

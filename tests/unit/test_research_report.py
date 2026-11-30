"""rs_reports: tek, sürümlü, tekrar üretilebilir araştırma raporu + CSV."""
from __future__ import annotations

import csv
import io

from packages.learning import research_report as rr


def test_report_is_versioned_and_reproducible(monkeypatch):
    monkeypatch.setattr(rr, "SECTIONS", {"a": lambda: {"x": 1, "rows": [{"k": "v"}]},
                                         "broken": lambda: 1 / 0})
    one, two = rr.build(), rr.build()
    assert one["report_id"] == two["report_id"] and len(one["report_id"]) == 16
    assert {"code", "thresholds", "weights_version", "weights_digest"} <= set(one["versions"])
    assert one["sections"]["broken"] == {"status": "NO_DATA", "error": "ZeroDivisionError"}
    monkeypatch.setattr(rr, "SECTIONS", {"a": lambda: {"x": 2}})
    assert rr.build()["report_id"] != one["report_id"]          # içerik değişince kimlik değişir


def test_csv_is_long_format_per_section(monkeypatch):
    monkeypatch.setattr(rr, "SECTIONS", {"a": lambda: {"x": 1, "rows": [{"k": "v"}], "tags": ["p", "q"]},
                                         "b": lambda: {"y": None}})
    rep = rr.build()
    rows = list(csv.reader(io.StringIO(rr.to_csv(rep))))
    assert rows[0] == ["report_id", "section", "key", "value"]
    body = {(r[1], r[2]): r[3] for r in rows[1:]}
    assert body[("a", "x")] == "1" and body[("a", "rows[0].k")] == "v" and body[("a", "tags")] == '["p", "q"]'
    assert body[("b", "y")] == "" and ("versions", "weights_version") in body
    only_b = list(csv.reader(io.StringIO(rr.to_csv(rep, "b"))))
    assert {r[1] for r in only_b[1:]} == {"versions", "b"}


def test_api_serves_json_and_csv(monkeypatch):
    from fastapi.testclient import TestClient

    from apps.api.main import app

    monkeypatch.setattr(rr, "SECTIONS", {"a": lambda: {"x": 1}})
    c = TestClient(app)
    js = c.get("/api/v1/learning/research-report").json()
    assert js["sections"]["a"] == {"x": 1} and js["sections"]["hypotheses"]["authority"] == "none"
    r = c.get("/api/v1/learning/research-report.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert js["report_id"] in r.headers["content-disposition"]

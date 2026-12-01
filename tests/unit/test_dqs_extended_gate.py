"""DQS çok-eksen kapısı.

Sözleşme:
- cfg yok / extended yok → rapor aynen.
- İhlal → OK→DEGRADED + not; SKOR asla değişmez (KILL_SWITCH zinciri kazayla
  tetiklenemez); BLOCKED dokunulmaz; DEGRADED yükseltilmez.
- Eşiği 0 eksen MUAF; değeri None eksen ihlal SAYILMAZ (ölçülemedi ≠ bozuk).
"""
from __future__ import annotations

import dataclasses

from packages.data.quality.dqs import QualityReport, apply_extended_gate

_CFG = {
    "technical_bars_min": 40.0,
    "news_diversity_min": 0.0,
    "rotation_coverage_min": 0.0,
}


def _report(status="OK", extended=None) -> QualityReport:
    return QualityReport(
        score=85.0, freshness=90.0, completeness=100.0, drift=100.0,
        reconciliation=100.0, decision_usage=80.0, status=status,
        extended=extended,
    )


def test_no_cfg_is_byte_identical():
    ext = {"technical_bars": 5.0}
    r = _report(extended=dict(ext))
    before = dataclasses.asdict(r)
    apply_extended_gate(r, None)
    apply_extended_gate(r, {})
    assert dataclasses.asdict(r) == before


def test_no_extended_is_noop():
    r = _report(extended=None)
    apply_extended_gate(r, _CFG)
    assert r.status == "OK" and r.notes == []


def test_breach_degrades_but_score_untouched():
    r = _report(extended={"technical_bars": 12.3})
    apply_extended_gate(r, _CFG)
    assert r.status == "DEGRADED"
    assert r.score == 85.0  # skora DOKUNMAZ
    assert any("dqs_extended_gate" in n and "technical_bars=12.3<40" in n for n in r.notes)


def test_healthy_axes_stay_ok():
    r = _report(extended={"technical_bars": 63.6,
                          "news_diversity": 100.0, "rotation_coverage": 100.0})
    apply_extended_gate(r, _CFG)
    assert r.status == "OK" and r.notes == []


def test_blocked_never_changes_and_none_axis_ignored():
    r = _report(status="BLOCKED", extended={"technical_bars": None,
                                            "news_diversity": 0.0})
    apply_extended_gate(r, {**_CFG, "news_diversity_min": 50.0})
    assert r.status == "BLOCKED"          # en kötü durum korunur
    assert any("news_diversity=0.0<50" in n for n in r.notes)  # görünürlük sürer
    assert not any("technical_bars" in n for n in r.notes)    # None ihlal değil


def test_zero_threshold_axis_exempt():
    # news/rotation eşiği 0 → çökse bile kapı tetiklenmez (yalnız-gözlem).
    r = _report(extended={"news_diversity": 0.0, "rotation_coverage": 0.0,
                          "technical_bars": 60.0})
    apply_extended_gate(r, _CFG)
    assert r.status == "OK" and r.notes == []


def test_v4_artifact_axis_removed():
    """T2 (grup 8): v4 dosyası tazeliği ekseni kalktı (v4 karara girmiyor)."""
    from packages.data.quality import dqs

    assert "artifact_freshness" not in dqs._GATE_AXES
    assert "artifact_freshness" not in dqs.extended_metrics()

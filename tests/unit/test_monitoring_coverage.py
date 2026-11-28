"""I5 — İzleme kapsama guard'ı.

Kabul (roadmap I5):
  1. "izlemesiz canlı-dokunuş yok": AWS-senkron HER davranış flag'i (SYNC_FLAGS)
     monitoring_coverage'da bir izleme sınıfına bağlı — kör nokta oluşamaz.

Ayrıca: OWN_ROLLBACK girişleri import edilebilir/callable; muaf sınıflar monitorsuz.
"""
from __future__ import annotations

import importlib
import re
from pathlib import Path

from packages.learning import monitoring_coverage as mc

ROOT = Path(__file__).resolve().parents[2]
CHECK = ROOT / "scripts" / "flag-sync-check.sh"


def _sync_flags() -> set[str]:
    text = CHECK.read_text(encoding="utf-8")
    m = re.search(r'SYNC_FLAGS="(.*?)"', text, re.DOTALL)
    assert m, "flag-sync-check.sh içinde SYNC_FLAGS bloğu bulunamadı"
    return {tok for tok in m.group(1).split() if tok}


# ---------------------------------- kabul 1: izlemesiz canlı-dokunuş yok --------

def test_coverage_matches_sync_flags_exactly() -> None:
    """SYNC_FLAGS == COVERAGE anahtarları: ne kör nokta (eksik) ne hayalet (stale)."""
    sync = _sync_flags()
    cov = set(mc.COVERAGE)
    missing = sync - cov
    extra = cov - sync
    assert not missing, (
        f"Bu davranış flag'leri AWS'e senkron ama izleme sınıfı YOK (kör nokta): "
        f"{sorted(missing)} — monitoring_coverage.COVERAGE'a sınıflandır."
    )
    assert not extra, (
        f"COVERAGE'da SYNC_FLAGS'te olmayan hayalet flag: {sorted(extra)}"
    )


def test_all_mechanisms_known() -> None:
    for flag, d in mc.COVERAGE.items():
        assert d["mechanism"] in mc.MECHANISMS, f"{flag}: bilinmeyen izleme sınıfı"
        assert d.get("reason"), f"{flag}: gerekçe (reason) zorunlu"


# ---------------------------------- own-rollback + muaf sınıflar ----------------

def test_own_rollback_entrypoints_importable() -> None:
    """OWN_ROLLBACK 'modül:callable' girişi gerçekten import edilir + çağrılabilir."""
    for flag, d in mc.COVERAGE.items():
        if d["mechanism"] != mc.OWN_ROLLBACK:
            continue
        ref = d["monitor"]
        assert ref and ":" in ref, f"{flag}: OWN_ROLLBACK monitor 'modül:callable' olmalı"
        mod_name, fn_name = ref.split(":", 1)
        mod = importlib.import_module(mod_name)
        fn = getattr(mod, fn_name, None)
        assert callable(fn), f"{flag}: {ref} import edilemedi/çağrılabilir değil"


def test_exempt_classes_have_no_monitor() -> None:
    for flag, d in mc.COVERAGE.items():
        if d["mechanism"] in (mc.INPUT_HYGIENE, mc.TUNING_PARAM, mc.SHADOW_EXEMPT):
            assert d["monitor"] is None, f"{flag}: muaf sınıf monitor taşımamalı"

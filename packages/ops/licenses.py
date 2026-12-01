"""Veri lisansı envanteri (hedef mimari op_license) — kaynak başına kullanım hakkı.

config/data_licenses_v1.0.yaml her `fetcher` için kişisel/ticari kullanım,
başka kişilere gösterim ve yeniden dağıtım hakkının özetini tutar. Bugün tek kitle
owner'dır (kişisel kullanım); başka kişilere gösterecek bir ürün yüzü yalnız
`display_allowed(fetcher, "third_party")` doğru olan veriyi gösterebilir.
Türetilmiş (derived) kaynak girdilerinin en kısıtlı hakkını taşır: kendi başına
izin vermez. Salt okuma; karara dokunmaz.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Any

import yaml

from packages.data.registry.loader import CONFIG_DIR, load_source_registry

_FILE = "data_licenses_v1.0.yaml"
_RIGHTS = ("commercial_use", "third_party_display", "redistribution")
VALUES = {"yes", "paid_plan", "agreement", "no", "derived"}


@lru_cache(maxsize=1)
def load() -> dict[str, dict[str, Any]]:
    with open(CONFIG_DIR / _FILE, encoding="utf-8") as fh:
        return dict((yaml.safe_load(fh) or {}).get("licenses") or {})


def missing() -> list[str]:
    """Kaynak kaydında olup lisans envanterinde olmayan fetcher'lar."""
    lic = load()
    fetchers = {str(s.get("fetcher")) for s in load_source_registry().get("sources") or [] if s.get("fetcher")}
    return sorted(f for f in fetchers if f not in lic)


def display_allowed(fetcher: str, audience: str = "owner") -> bool:
    """`owner`: kişisel kullanım; `third_party`: başka kişilere gösterim (yalnız 'yes')."""
    row = load().get(fetcher)
    if not row:
        return False
    if audience == "owner":
        return bool(row.get("personal_use"))
    return row.get("third_party_display") == "yes"


def summary() -> dict[str, dict[str, Any]]:
    return {
        name: {"provider": row.get("provider"), "personal_use": bool(row.get("personal_use")),
               **{k: str(row.get(k)) for k in _RIGHTS}}
        for name, row in sorted(load().items())
    }


__all__ = ["VALUES", "display_allowed", "load", "missing", "summary"]

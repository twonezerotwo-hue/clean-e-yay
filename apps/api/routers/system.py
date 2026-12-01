"""GET /api/v1/system/health — O1 7/24 worker reliability özeti.

api/worker/provider/dqs/snapshot/halt durumu + owner warning'leri. Network-free
(snapshot store + heartbeat + halt + paper audit'ten okur; live provider çağırmaz).
PAPER_SAFE / NO_EXECUTION: yalnızca raporlar — trade açmaz, RiskGate bypass etmez.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from packages.ops import compliance, metrics, mfa, registry
from packages.ops.system_health import build_system_health

router = APIRouter(tags=["system"])


@router.get("/system/health")
def get_system_health() -> dict:
    return build_system_health()


@router.get("/system/metrics")
def get_system_metrics() -> dict:
    """Tick aşama süreleri (son 60 tur: son, p50, p95, en yüksek) ve canlı veri
    akışlarının durumu (src_crypto) — salt okuma."""
    from packages.data.providers.ohlcv import binance_ws, kraken_ws

    return {**metrics.tick_metrics(),
            "streams": {"kraken_ws": kraken_ws.status(), "binance_ws": binance_ws.status()}}


@router.get("/system/observability")
def get_system_observability() -> dict:
    """Gözlemlenebilirlik panosu (op_obs): tick süreleri, sağlayıcı başarı oranı, kota, akışlar,
    öğrenme turu, alarm doğruluğu ve kritik açıklama yakalama — salt okuma."""
    from packages.ops import observability

    return observability.report()


@router.get("/system/registry")
def get_system_registry() -> dict:
    """Model, sinyal ve ajan sürümleri (salt okuma)."""
    return registry.snapshot()


@router.get("/system/compliance")
def get_system_compliance(limit: int = compliance.DEFAULT_LIMIT) -> dict:
    """Denetim ve uyum kaydı: son komutlar + hash zinciri doğrulaması (salt okuma)."""
    return compliance.report(limit)


class MfaCode(BaseModel):
    code: str = Field(max_length=12)


@router.get("/system/mfa")
def get_mfa_status() -> dict:
    """İki adımlı giriş (op_access) durumu: kurulu mu, kurulum bekliyor mu."""
    return mfa.status()


@router.post("/system/mfa/enroll")
def enroll_mfa() -> dict:
    """Yeni doğrulayıcı anahtarı; kurulu MFA varken 409 (önce kodla kapatılmalı)."""
    try:
        return mfa.enroll()
    except PermissionError as exc:
        raise HTTPException(status_code=409, detail="already enrolled") from exc


@router.post("/system/mfa/confirm")
def confirm_mfa(body: MfaCode) -> dict:
    if not mfa.confirm(body.code):
        raise HTTPException(status_code=400, detail="wrong code")
    return mfa.status()


@router.post("/system/mfa/verify")
def verify_mfa(body: MfaCode) -> dict:
    """Uzaktan giriş kodu: ok | wrong | locked | not_enrolled."""
    return {"result": mfa.verify(body.code)}


@router.post("/system/mfa/disable")
def disable_mfa(body: MfaCode) -> dict:
    return {"result": mfa.disable(body.code), **mfa.status()}

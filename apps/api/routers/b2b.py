"""B2B uçları (ui_b2b) + ağ geçidi (sv_gateway) + kullanım ölçümü (sv_billing).

Kiracı uçları (/api/b2b/v1/*): `X-API-Key` başlığı ile kiracı anahtarı; plan kapsamı, dakika
sınırı ve günlük kota; her çağrı ölçülür. Kiracı sahibin defterine, pozisyonlarına ve
komutlarına erişemez. Yönetim uçları (/api/v1/gateway/*): yalnız owner (yazmalar
API_AUTH_TOKEN ile korunur); kiracı oluşturma düz anahtarı YALNIZ bir kez döndürür.
İş mantığı packages/gateway'de; burada yalnız yönlendirme.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel

from packages.gateway import content, metering, tenants

router = APIRouter()


def _tenant(api_key: str | None, scope: str) -> dict[str, Any]:
    tenant = tenants.authenticate(api_key)
    if tenant is None:
        raise HTTPException(status_code=401, detail="invalid api key")
    if scope not in tenants.scopes(tenant):
        raise HTTPException(status_code=403, detail=f"plan does not include {scope}")
    if not tenants.allow_rate(tenant):
        raise HTTPException(status_code=429, detail="rate limit")
    if metering.calls_today(tenant["id"]) >= tenants.daily_quota(tenant):
        raise HTTPException(status_code=429, detail="daily quota")
    return tenant


def _lang(lang: str) -> str:
    return lang if lang in {"tr", "en"} else "tr"


@router.get("/b2b/v1/signals")
def b2b_signals(x_api_key: str | None = Header(default=None), lang: str = Query(default="tr")) -> dict:
    """Sinyaller (lisans kapılı; ham fiyat yok)."""
    t = _tenant(x_api_key, "signals")
    out = content.signals(_lang(lang))
    metering.record(t["id"], "signals", signals=int(out.get("delivered") or 0))
    return out


@router.get("/b2b/v1/evidence")
def b2b_evidence(x_api_key: str | None = Header(default=None), lang: str = Query(default="tr")) -> dict:
    t = _tenant(x_api_key, "evidence")
    metering.record(t["id"], "evidence")
    return content.evidence(_lang(lang))


@router.get("/b2b/v1/scorecard")
def b2b_scorecard(x_api_key: str | None = Header(default=None), lang: str = Query(default="tr")) -> dict:
    t = _tenant(x_api_key, "scorecard")
    metering.record(t["id"], "scorecard")
    return content.scorecard(_lang(lang))


@router.get("/b2b/v1/usage")
def b2b_usage(x_api_key: str | None = Header(default=None)) -> dict:
    """Kiracının kendi bu ayki kullanımı (kota sayılmaz)."""
    tenant = tenants.authenticate(x_api_key)
    if tenant is None:
        raise HTTPException(status_code=401, detail="invalid api key")
    return {"tenant": tenants.public(tenant), "daily_quota": tenants.daily_quota(tenant),
            "calls_today": metering.calls_today(tenant["id"]), **metering.usage(tenant["id"])}


class TenantCreate(BaseModel):
    name: str
    plan: str


@router.get("/v1/gateway/tenants")
def gateway_tenants(month: str | None = None) -> dict:
    """Owner: kiracılar (anahtarsız) ve aylık kullanım (faturalama girdisi)."""
    return {"plans": tenants.plans(), "tenants": tenants.list_public(), "usage": metering.usage(month=month)}


@router.post("/v1/gateway/tenants")
def gateway_create_tenant(body: TenantCreate) -> dict:
    """Owner: kiracı oluştur; düz anahtar yalnız bu yanıtta (saklanmaz)."""
    try:
        row, key = tenants.create(body.name, body.plan)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"tenant": row, "api_key": key}


@router.post("/v1/gateway/tenants/{tenant_id}/revoke")
def gateway_revoke_tenant(tenant_id: str) -> dict:
    row = tenants.revoke(tenant_id)
    if row is None:
        raise HTTPException(status_code=404, detail="tenant not found")
    return {"tenant": row}

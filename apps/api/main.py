"""Clean E-yAy API — sözleşme tarafından yönetilen ince HTTP katmanı.

Tüm karar mantığı packages/ altındaki paketlerdedir. Eklenen her endpoint
önce contracts/openapi.yaml içinde tanımlanmalıdır.
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
from contextlib import asynccontextmanager

from packages.ops.env import load_repo_dotenv

# pytest isolation deliberately wins; production processes share the same
# repository-level provider configuration.
load_repo_dotenv(skip_pytest=True)

# Windows-only: ProactorEventLoop (Python 3.8+ default on win32) crashes the
# whole API process when it sees malformed accept events — observed in
# practice under Cloudflare Tunnel / Worker reverse-proxy traffic with
# "OSError: [WinError 64] Belirtilen ağ adı artık geçersiz" bubbling up
# out of the accept coroutine and never being retrieved.
# SelectorEventLoop on Windows tolerates these silently and is fine for
# uvicorn workloads (no subprocess on the event loop, < 64 sockets).
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

import secrets  # noqa: E402

from fastapi import FastAPI  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402

from apps.api.routers import (  # noqa: E402
    agent_mode,
    ai_report,
    analysis,
    assets,
    b2b,
    briefing,
    chat,
    cockpit,
    commands,
    dashboard_state,
    data,
    decision,
    governor,
    health,
    learning,
    liquidity,
    market_sessions,
    paper_trading,
    rebalance,
    regime_report,
    replay,
    risk,
    stream,
    system,
    technical,
    voice,
)
from packages.ops import compliance  # noqa: E402

_START_TS = time.monotonic()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # apps/api ince HTTP katmanı: arka plan döngüsü YOK (architecture guard).
    # Tick + learning worker'ları ayrı process'lerdir; tek komutla birlikte
    # çalıştırmak için `python -m apps.supervisor` kullan (api + worker'ları
    # tek event-loop'ta yönetir, apps/api'yi kirletmeden).
    app.state.started_at = _START_TS
    yield


_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def create_app() -> FastAPI:
    app = FastAPI(
        title="Clean E-yAy API",
        version="2.0.0",
        lifespan=lifespan,
    )

    # T2 (2026-07 dış denetim P0-4) — uygulama seviyesinde kimlik kontrolü.
    # API_AUTH_TOKEN tanımlıysa TÜM yazma istekleri (POST/PUT/PATCH/DELETE)
    # `Authorization: Bearer <token>` şartına bağlanır; GET/OPTIONS açık kalır
    # (salt-okuma; CORS preflight). Env her istekte okunur (restart gerekmez,
    # test monkeypatch temiz). Env YOKSA davranış bayt-aynı — lokal gelişim
    # etkilenmez. Token değeri git'e YAZILMAZ (AWS: GitHub Secret → .env;
    # Cloudflare Worker: wrangler secret — bkz. infra/worker-proxy).
    @app.middleware("http")
    async def _require_auth_token(request, call_next):
        expected = os.environ.get("API_AUTH_TOKEN", "").strip()
        if expected and request.method in _MUTATING_METHODS:
            got = request.headers.get("authorization", "")
            if not secrets.compare_digest(got, f"Bearer {expected}"):
                return JSONResponse(status_code=401, content={"detail": "unauthorized"})
        return await call_next(request)

    # st_audit — her yazma komutu hash zincirli denetim kaydına (yalnız kayıt).
    @app.middleware("http")
    async def _compliance_log(request, call_next):
        response = await call_next(request)
        if compliance.is_command(request.method, request.url.path):
            # token yoksa yerel geliştirme; varsa eşleşen owner, eşleşmeyen anonim
            guarded = bool(os.environ.get("API_AUTH_TOKEN", "").strip())
            compliance.record(
                actor=("anonymous" if response.status_code == 401 else "owner") if guarded else "local",
                method=request.method,
                path=request.url.path,
                query=request.url.query,
                status=response.status_code,
            )
        return response
    # Local dev: DEV_CORS=true → tüm origin'ler. Aksi halde whitelist:
    # 4000 (web) portu + env'den ek origin (CORS_EXTRA_ORIGINS, virgülle).
    extra = os.environ.get("CORS_EXTRA_ORIGINS", "").strip()
    extra_list = [o.strip() for o in extra.split(",") if o.strip()]
    if os.environ.get("DEV_CORS", "").lower() == "true":
        allow_origins = ["*"]
    else:
        allow_origins = [
            "http://127.0.0.1:4000",
            "http://localhost:4000",
            *extra_list,
        ]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allow_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    prefix = "/api/v1"
    app.include_router(health.router, prefix=prefix)
    app.include_router(regime_report.router, prefix=prefix)
    app.include_router(dashboard_state.router, prefix=prefix)
    app.include_router(ai_report.router, prefix=prefix)
    app.include_router(chat.router, prefix=prefix)
    app.include_router(paper_trading.router, prefix=prefix)
    app.include_router(commands.router, prefix=prefix)
    app.include_router(market_sessions.router, prefix=prefix)
    app.include_router(learning.router, prefix=prefix)
    app.include_router(agent_mode.router, prefix=prefix)
    app.include_router(data.router, prefix=prefix)
    app.include_router(liquidity.router, prefix=prefix)
    app.include_router(analysis.router, prefix=prefix)
    app.include_router(assets.router, prefix=prefix)
    app.include_router(technical.router, prefix=prefix)
    app.include_router(decision.router, prefix=prefix)
    app.include_router(cockpit.router, prefix=prefix)
    app.include_router(rebalance.router, prefix=prefix)
    app.include_router(risk.router, prefix=prefix)
    app.include_router(replay.router, prefix=prefix)
    app.include_router(system.router, prefix=prefix)
    app.include_router(stream.router, prefix=prefix)
    app.include_router(briefing.router, prefix=prefix)
    app.include_router(governor.router, prefix=prefix)
    app.include_router(voice.router, prefix="/api")
    # sv_gateway / ui_b2b: kiracı uçları /api/b2b/v1, owner yönetimi /api/v1/gateway.
    app.include_router(b2b.router, prefix="/api")
    return app


app = create_app()

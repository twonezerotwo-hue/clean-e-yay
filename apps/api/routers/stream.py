"""GET /api/v1/stream — Server-Sent Events.

Tek bir HTTP bağlantısı açık kalır; sunucu agent event'lerini push'lar.
UI tarafı EventSource('/api/v1/stream') ile dinler ve react-query
cache'ini ilgili anahtarlar için invalidate eder.

Format: standart SSE (text/event-stream):
    event: <type>\n
    data: <json payload>\n\n

Heartbeat: her 25 sn'de bir ':keepalive\n\n' satırı — proxy/Worker
bağlantıyı idle sayıp kesmesin. (Cloudflare 100 sn'de idle keser.)

dp_bus: her olay ``id:`` satırı taşır. Yeniden bağlanan istemci ``Last-Event-ID``
başlığıyla (ya da ``?last_event_id=``) kaçırdığı olayları kalıcı günlükten alır;
``?types=a,b`` yalnız istenen türleri gönderir.
"""
from __future__ import annotations

import asyncio
import json
import logging

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from packages.events import bus

_log = logging.getLogger("apps.api.stream")

router = APIRouter(tags=["stream"])

HEARTBEAT_SEC = 25.0


def _frame(evt_type: str, payload: dict, evt_id: int | None) -> str:
    data = json.dumps(payload, default=str, ensure_ascii=False)
    head = f"id: {evt_id}\n" if evt_id is not None else ""
    return f"{head}event: {evt_type}\ndata: {data}\n\n"


def _parse_id(value: str | None) -> int | None:
    try:
        return int(str(value).strip()) if value not in (None, "") else None
    except ValueError:
        return None


async def _event_stream(request: Request):
    q = bus.subscribe()
    _log.info("SSE subscribed (now %d total)", bus.subscriber_count)
    raw_types = request.query_params.get("types") or ""
    types = {t.strip() for t in raw_types.split(",") if t.strip()} or None
    resume = _parse_id(request.headers.get("last-event-id") or request.query_params.get("last_event_id"))
    # İlk satır: client bağlandığını bilsin (browser EventSource onopen tetikler).
    yield "event: hello\ndata: {}\n\n"
    seen = resume or 0
    if resume is not None:
        # Abone olduktan SONRA geri oynat: arada yayımlanan olay kaçmaz, tekrar da etmez.
        from packages.events import log as event_log

        for row in await asyncio.to_thread(event_log.read_since, resume, types):
            seen = max(seen, row["id"])
            yield _frame(row["type"], row.get("payload") or {}, row["id"])
    try:
        # Request-scoped stream (arka plan döngüsü DEĞİL): bağlantı kopunca
        # biter. Bu, HTTP yanıtının kendisi — architecture guard'ın aradığı
        # zamanlanmış/arka-plan döngüsü değil.
        while not await request.is_disconnected():
            try:
                evt = await asyncio.wait_for(q.get(), timeout=HEARTBEAT_SEC)
            except TimeoutError:
                # SSE comment satırı — proxy bağlantıyı canlı sayar, browser yok sayar.
                yield ":keepalive\n\n"
                continue
            if types is not None and evt.type not in types:
                continue
            if evt.id is not None and evt.id <= seen:
                continue  # geri oynatmada zaten gönderildi
            yield _frame(evt.type, evt.payload, evt.id)
    finally:
        bus.unsubscribe(q)
        _log.info("SSE unsubscribed (now %d total)", bus.subscriber_count)


@router.get("/stream")
async def stream(request: Request) -> StreamingResponse:
    return StreamingResponse(
        _event_stream(request),
        media_type="text/event-stream",
        headers={
            # Next.js rewrite + Cloudflare Worker zincirinde buffering kapalı olsun.
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )

"""Supervisor entry point — uvicorn API + tick + learning, tek loop.

    python -m apps.supervisor

Ortam değişkenleri:
    API_HOST              (default 0.0.0.0)
    API_PORT              (default 9000)
    LEARNING_INTERVAL_SEC (default 300)
    RUN_WORKERS           (default true) — false ise sadece API

Mimari not: arka plan döngülerinin sahibi BURASIDIR, apps/api değil. Bu
sayede apps/api ince HTTP katmanı olarak kalır (architecture guard geçer),
ama kullanıcı hâlâ tek komutla 7/24 agent + API alır.

Tek çalışma şekli (owner kararı, 2026-10-02): lokal keeper da AWS de bu
süreci çalıştırır. tick_worker.run_once adı async olsa da içi senkron
(build_snapshot ~20 sn); event loop'ta koşarsa API her tick'te donar. Bu
yüzden tick ve learning ayrı thread'de koşar, loop yalnız HTTP'ye kalır.
Tick ayrıca tick_worker'ın tekil-süreç kilidini alır: başka bir tick süreci
canlıysa ikinci bir defter yazarı başlatılmaz.
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from datetime import UTC, datetime, timedelta

_log = logging.getLogger("apps.supervisor")


def _env_truthy(name: str, default: str = "true") -> bool:
    return os.environ.get(name, default).strip().lower() in {"1", "true", "yes", "on"}


async def _learning_loop(stop: asyncio.Event, interval: int) -> None:
    """learning_worker.run_once'ı periyodik döngüye sar (one-shot → daemon)."""
    from apps.learning_worker.main import run_once as learning_run_once

    _log.info("learning loop started, interval=%ds", interval)
    while not stop.is_set():
        try:
            await asyncio.to_thread(learning_run_once)
        except Exception:
            _log.exception("learning run_once failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except TimeoutError:
            pass
    _log.info("learning loop stopped")


# op_runtime — takılan tick bekçisi. Tick iş parçacığı (ör. yanıt vermeyen bir ağ
# çağrısında) bu süreyi aşarsa süreç çıkar; yerelde keeper, AWS'te systemd
# (restart-always) onu yeniden kaldırır. API sağlıklı göründüğü için başka hiçbir
# şey bu durumu yakalamıyordu. Olağan tick ~35 sn; eşik 15 dk.
TICK_STALL_SEC = 900.0
_TICK_INFLIGHT: dict[str, float | None] = {"since": None}


def _stalled(now: float, since: float | None, limit: float = TICK_STALL_SEC) -> bool:
    return since is not None and now - since > limit


async def _tick_watchdog(stop: asyncio.Event, check_every: float = 60.0,
                         limit: float = TICK_STALL_SEC, exit_fn=os._exit) -> None:
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=check_every)
        except TimeoutError:
            pass
        since = _TICK_INFLIGHT["since"]
        if not stop.is_set() and _stalled(time.monotonic(), since, limit):
            _log.critical("tick %.0f sn'dir bitmedi — süreç yeniden başlatılmak üzere çıkıyor",
                          time.monotonic() - (since or 0.0))
            exit_fn(70)
            return


async def _crypto_stream(stop: asyncio.Event) -> None:
    """src_crypto: Kraken WebSocket mum akışı (REST yalnız boşluk doldurur)."""
    from packages.data.providers.ohlcv import kraken_ws

    try:
        await kraken_ws.run(stop)
    except Exception:
        _log.exception("kraken ws stream stopped")


async def _binance_stream(stop: asyncio.Event) -> None:
    """src_crypto: Binance WebSocket mum akışı (Binance'in birincil olduğu kriptolar)."""
    from packages.data.providers.ohlcv import binance_ws

    try:
        await binance_ws.run(stop)
    except Exception:
        _log.exception("binance ws stream stopped")


def _run_tick_once_blocking() -> None:
    """tick_worker.run_once'ı bu thread'in kendi event loop'unda koş."""
    from apps.tick_worker import main as tick

    asyncio.run(tick.run_once())


def _rest_seconds(interval: float, elapsed: float, min_rest: float) -> float:
    """Tick sonrası bekleme: döngü hedefine kalan süre, ama en az `min_rest`."""
    return max(min_rest, interval - elapsed)


async def _tick_loop(stop: asyncio.Event, interval: int, min_rest: float = 10.0) -> None:
    """Tick döngüsü — iş thread'de, bekleme loop'ta (API hiç bloke olmaz).

    `interval` DÖNGÜ aralığıdır: iş süresi beklemeye EKLENMEZ (hedef = cycle
    başı + interval). Aksi halde ~34 sn iş + 30 sn bekleme ≈ 65 sn'de bir taze
    karar olurdu. Ama tick aralıktan uzun sürerse tick'ler beklemesiz arka arkaya
    koşup iş parçacığını (ve aynı süreçteki API/öğrenmeyi) boğmasın diye her
    tick'ten sonra en az `min_rest` saniye dinlenilir (owner kararı 2026-10-06:
    en az 10 sn → ~34 sn tick ile kararlar ~44 sn'de bir).
    """
    from apps.tick_worker import main as tick
    from packages.ops import tick_trigger

    _log.info("tick loop started, interval=%ds min_rest=%.0fs", interval, min_rest)
    locked = False
    # kh_trigger + dp_snapshot: tur bar kapanışında, makro açıklamada ya da olay günlüğündeki
    # güçlü haber etiketinde erken koşar; döngü aralığı toplu tarama, min_rest korunur.
    watch = tick_trigger.EventWatch()
    reason = "start"
    try:
        while not stop.is_set():
            cycle_start = time.monotonic()
            tick_trigger.record(reason)
            if not locked:
                try:
                    tick._acquire_single_instance()
                    locked = True
                except RuntimeError as exc:
                    # Başka tick yazarı canlı (ör. eski ayrı süreç). Çift yazar
                    # defteri ayrıştırır; o ölene kadar tick atlanır, API sürer.
                    _log.error("tick atlandı — %s", exc)
            if locked:
                _TICK_INFLIGHT["since"] = time.monotonic()
                try:
                    await asyncio.to_thread(_run_tick_once_blocking)
                except Exception:
                    _log.exception("tick run_once failed")
                finally:
                    _TICK_INFLIGHT["since"] = None
            # Döngü aralığı (toplu tarama): döngü başı + interval, ama en az min_rest dinlen
            # (uzun tick'ler arka arkaya koşmasın); olay/bar/açıklama daha erken uyandırabilir.
            remaining = _rest_seconds(interval, time.monotonic() - cycle_start, min_rest)
            now_wall = datetime.now(UTC)
            reason = await tick_trigger.wait_next(
                stop, watch, last_end=now_wall, interval_sec=interval,
                sweep_at=now_wall + timedelta(seconds=remaining), min_gap=min_rest)
    finally:
        if locked:
            tick._release_single_instance()
    _log.info("tick loop stopped")


async def _warm_cockpit(server, wait_tick_sec: float, timeout: float = 120.0) -> None:
    """API dinlemeye başlayınca kokpit özetini bir kez arka planda derletir.

    Yeniden başlatmadan sonra ilk ekran soğuk derlemeyi kendisi başlatmaz;
    süren derlemeyi bekler. Tick çalışıyorsa derleme tick'in ilk piyasa
    görüntüsünü kullanır (aynı veri iki kez çekilmez). Salt okuma.
    """
    deadline = time.monotonic() + timeout
    while not getattr(server, "started", False):
        if time.monotonic() > deadline:
            return
        await asyncio.sleep(0.5)
    try:
        from apps.api.routers import cockpit

        cockpit.warm(wait_tick_sec)
    except Exception:
        _log.exception("cockpit warm-up skipped")


async def _serve() -> None:
    import uvicorn

    from apps.api.main import app

    host = os.environ.get("API_HOST", "0.0.0.0")
    port = int(os.environ.get("API_PORT", "9000"))

    config = uvicorn.Config(app, host=host, port=port, log_level="info", lifespan="on")
    server = uvicorn.Server(config)

    stop = asyncio.Event()
    tasks: list[asyncio.Task] = []

    workers_on = _env_truthy("RUN_WORKERS", "true")
    if workers_on:
        from apps.tick_worker.main import INTERVAL as tick_interval

        interval = int(os.environ.get("LEARNING_INTERVAL_SEC", "300"))
        tasks = [
            asyncio.create_task(_tick_loop(stop, tick_interval), name="tick_worker"),
            asyncio.create_task(_learning_loop(stop, interval), name="learning_loop"),
            asyncio.create_task(_tick_watchdog(stop), name="tick_watchdog"),
            asyncio.create_task(_crypto_stream(stop), name="kraken_ws"),
            asyncio.create_task(_binance_stream(stop), name="binance_ws"),
        ]
        _log.info("agent ON — tick + learning workers running alongside API")
    else:
        _log.info("agent OFF (RUN_WORKERS=false) — API only")
    try:
        # Hızlı açılış: API dinlemeden önce son özet diskten yüklenir; ilk ekran
        # ısıtma derlemesini beklemez (salt görüntü önbelleği).
        from apps.api.routers import cockpit

        cockpit.restore_from_disk()
    except Exception:
        _log.exception("cockpit disk restore skipped")
    tasks.append(asyncio.create_task(
        _warm_cockpit(server, wait_tick_sec=120.0 if workers_on else 0.0), name="cockpit_warm"
    ))

    try:
        # uvicorn.Server.serve() SIGINT/SIGTERM'i kendi yakalar; çıkışta
        # worker'ları durdururuz.
        await server.serve()
    finally:
        # Normal çıkışta döngüler stop'u görür ve thread'deki tick bitirilir.
        # SIGTERM/SIGINT'te uvicorn sinyali serve() sonrası yeniden yükseltir;
        # süreç burada beklemeden biter (eski davranış). Tick kilidi bayat kalır,
        # sonraki açılış ölü pid'i görüp devralır.
        stop.set()
        for t in tasks:
            try:
                await asyncio.wait_for(t, timeout=60.0)
            except (asyncio.CancelledError, TimeoutError, Exception):
                pass


def main() -> None:
    from packages.ops.logsetup import configure_logging

    configure_logging()  # UTF-8 akışlar + standart şema (Türkçe log bozulmasın)
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(_serve())


if __name__ == "__main__":
    main()

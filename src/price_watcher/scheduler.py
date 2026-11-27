from __future__ import annotations

import asyncio
import logging
import random
from datetime import datetime, timedelta

from price_watcher.config import Settings
from price_watcher.engine import PriceWatchEngine
from price_watcher.models import WatchItem, utcnow
from price_watcher.providers.base import build_http_client
from price_watcher.storage import Storage

logger = logging.getLogger(__name__)


class WatchScheduler:
    """Loop assíncrono que verifica cada produto conforme seu intervalo + jitter aleatório."""

    def __init__(
        self,
        settings: Settings,
        storage: Storage,
        engine: PriceWatchEngine,
    ) -> None:
        self.settings = settings
        self.storage = storage
        self.engine = engine
        self._next_run: dict[int, datetime] = {}
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    def _schedule_next(self, watch: WatchItem) -> datetime:
        base_seconds = watch.interval_minutes * 60
        jitter = base_seconds * self.settings.pw_jitter_ratio
        delay = max(30.0, base_seconds + random.uniform(-jitter, jitter))
        target = utcnow() + timedelta(seconds=delay)
        self._next_run[watch.id] = target
        return target

    def is_due(self, watch: WatchItem) -> bool:
        now = utcnow()
        scheduled = self._next_run.get(watch.id)
        if scheduled is not None:
            return now >= scheduled
        if watch.last_checked_at is None:
            return True
        return now >= watch.last_checked_at + timedelta(minutes=watch.interval_minutes)

    def start(self) -> None:
        if not self.settings.pw_scheduler_enabled:
            logger.info("Scheduler desativado via PW_SCHEDULER_ENABLED=false")
            return
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self._run_loop(), name="price-watcher-scheduler")
            logger.info("Scheduler iniciado (jitter=%.0f%%)", self.settings.pw_jitter_ratio * 100)

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _run_loop(self) -> None:
        async with build_http_client(self.settings.pw_http_timeout_seconds) as client:
            while not self._stop_event.is_set():
                try:
                    watches = self.storage.list_watches(only_enabled=True)
                    for watch in watches:
                        if self._stop_event.is_set():
                            break
                        if self.is_due(watch):
                            logger.info("Checando watch #%s (%s)...", watch.id, watch.name)
                            summary = await self.engine.check_watch(watch, client=client)
                            logger.info(
                                "Watch #%s concluído: status=%s ofertas=%s alerta=%s",
                                watch.id,
                                summary.status.value,
                                summary.offers_count,
                                summary.alert_sent,
                            )
                            self._schedule_next(watch)
                except Exception as exc:
                    logger.exception("Erro no ciclo do scheduler: %s", exc)

                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=20.0)
                except asyncio.TimeoutError:
                    continue

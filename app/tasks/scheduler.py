from __future__ import annotations

import asyncio
import logging
from contextlib import suppress

from app.core.config import settings
from app.core.database import SessionLocal
from app.schemas.monitor import ForcedWaybillScanOut
from app.services.monitor_service import MonitorService


logger = logging.getLogger(__name__)


class MonitorScheduler:
    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._stop_event: asyncio.Event | None = None
        self._scan_lock = asyncio.Lock()
        self._forced_task: asyncio.Task | None = None
        self._forced_progress: ForcedWaybillScanOut | None = None

    async def _loop(self) -> None:
        self._stop_event = asyncio.Event()
        while not self._stop_event.is_set():
            try:
                await self.run_due_scan()
            except Exception:
                logger.exception("Automatic waybill scan failed")
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=settings.monitor_scheduler_interval_seconds,
                )
            except TimeoutError:
                continue

    async def run_due_scan(self, limit: int | None = None) -> int | None:
        if self._forced_scan_active() or self._scan_lock.locked():
            return None
        async with self._scan_lock:
            with SessionLocal() as db:
                return await MonitorService(db).run_due_waybills(limit, should_stop=self._forced_scan_active)

    def forced_scan_progress(self) -> ForcedWaybillScanOut | None:
        return self._forced_progress

    def start_forced_scan(self) -> ForcedWaybillScanOut:
        if self._forced_scan_active() and self._forced_progress is not None:
            return self._forced_progress
        progress = ForcedWaybillScanOut()
        self._forced_progress = progress
        self._forced_task = asyncio.create_task(self._run_forced_scan(progress))
        return progress

    def _forced_scan_active(self) -> bool:
        return self._forced_task is not None and not self._forced_task.done()

    async def _run_forced_scan(self, progress: ForcedWaybillScanOut) -> None:
        try:
            async with self._scan_lock:
                progress.status = "running"
                with SessionLocal() as db:
                    await MonitorService(db).force_query_monitored_waybills(progress)
                progress.status = "completed"
        except asyncio.CancelledError:
            progress.status = "failed"
            progress.error = "后端服务停止，本批重查已中断。"
            raise
        except Exception:
            progress.status = "failed"
            progress.error = "批量重查中断，详情见后端日志。"
            logger.exception("Forced waybill scan failed")

    def start(self) -> None:
        if not settings.enable_monitor_scheduler or self._task is not None:
            return
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        tasks = [task for task in (self._task, self._forced_task) if task is not None]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task
        self._task = None
        self._forced_task = None


monitor_scheduler = MonitorScheduler()

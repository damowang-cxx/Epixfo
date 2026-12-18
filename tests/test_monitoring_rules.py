import asyncio
from contextlib import nullcontext
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.models.enums import QueryStatus, WaybillLifecycleStatus
from app.schemas.monitor import ForcedWaybillScanOut
from app.services.monitor_service import MonitorService
from app.tasks import scheduler as scheduler_module
from app.utils.datetime_utils import app_timezone, compute_monitor_window, compute_next_query_at


def test_monitor_window_starts_three_days_before_flight_date() -> None:
    first_monitor_at, next_query_at = compute_monitor_window(date(2026, 5, 12))

    assert first_monitor_at.date() == date(2026, 5, 9)
    assert next_query_at == first_monitor_at


def test_picked_up_stops_future_queries() -> None:
    next_query_at = compute_next_query_at(date(2026, 5, 12), WaybillLifecycleStatus.PICKED_UP)

    assert next_query_at is None


def test_active_monitoring_runs_every_twelve_hours_after_monitor_window_starts() -> None:
    now = datetime(2026, 5, 9, 8, 30, tzinfo=app_timezone())
    next_query_at = compute_next_query_at(date(2026, 5, 12), WaybillLifecycleStatus.MONITORING, now=now)

    assert next_query_at == now + timedelta(hours=12)


def test_scheduler_retries_after_a_scan_error(monkeypatch) -> None:
    async def run():
        resumed = asyncio.Event()
        calls = 0

        class Monitor:
            def __init__(self, db) -> None:
                pass

            async def run_due_waybills(self, limit=None, *, should_stop=None) -> None:
                nonlocal calls
                calls += 1
                if calls == 1:
                    raise RuntimeError("temporary database failure")
                resumed.set()

        monkeypatch.setattr(scheduler_module, "SessionLocal", nullcontext)
        monkeypatch.setattr(scheduler_module, "MonitorService", Monitor)
        monkeypatch.setattr(scheduler_module.settings, "enable_monitor_scheduler", True)
        monkeypatch.setattr(scheduler_module.settings, "monitor_scheduler_interval_seconds", 0.01)

        scheduler = scheduler_module.MonitorScheduler()
        scheduler.start()
        try:
            await asyncio.wait_for(resumed.wait(), timeout=2)
        finally:
            await scheduler.stop()

        assert calls >= 2

    asyncio.run(run())


def test_forced_scan_reports_results_and_checks_each_waybill_again() -> None:
    rows = {
        1: SimpleNamespace(id=1, next_query_at=datetime(2099, 1, 1)),
        2: SimpleNamespace(id=2, next_query_at=None),
        3: SimpleNamespace(id=3, next_query_at=None),
    }
    service = MonitorService.__new__(MonitorService)
    service.db = SimpleNamespace(rollback=lambda: None)
    service.waybills = SimpleNamespace(monitored_waybill_ids=lambda: [1, 2, 3, 4], get_monitored=rows.get)
    service.trigger_query = AsyncMock(
        side_effect=[
            SimpleNamespace(query_status=QueryStatus.SUCCESS),
            SimpleNamespace(query_status=QueryStatus.PARTIAL_SUCCESS),
            RuntimeError("Unexpected query failure"),
        ]
    )
    progress = ForcedWaybillScanOut()

    asyncio.run(service.force_query_monitored_waybills(progress))

    assert [call.args[0].id for call in service.trigger_query.await_args_list] == [1, 2, 3]
    assert all(call.kwargs["force_refresh"] for call in service.trigger_query.await_args_list)
    assert progress.total == 4
    assert (progress.successful, progress.partial, progress.failed, progress.skipped) == (1, 1, 1, 1)


def test_forced_scan_takes_over_from_due_scan_and_coalesces_requests(monkeypatch) -> None:
    async def run():
        due_started = asyncio.Event()
        finish_due = asyncio.Event()

        class Monitor:
            def __init__(self, db) -> None:
                pass

            async def run_due_waybills(self, limit=None, *, should_stop) -> int:
                due_started.set()
                await finish_due.wait()
                assert should_stop()
                return 1

            async def force_query_monitored_waybills(self, progress) -> None:
                assert finish_due.is_set()
                progress.total = 4
                progress.successful = 4

        monkeypatch.setattr(scheduler_module, "SessionLocal", nullcontext)
        monkeypatch.setattr(scheduler_module, "MonitorService", Monitor)
        scheduler = scheduler_module.MonitorScheduler()
        due = asyncio.create_task(scheduler.run_due_scan())
        try:
            await asyncio.wait_for(due_started.wait(), timeout=2)
            progress = scheduler.start_forced_scan()
            assert scheduler.start_forced_scan() is progress
            assert progress.status == "queued"
            assert await scheduler.run_due_scan() is None
            finish_due.set()
            assert await asyncio.wait_for(due, timeout=2) == 1
            await asyncio.wait_for(scheduler._forced_task, timeout=2)
            assert scheduler.forced_scan_progress() is progress
            assert progress.status == "completed"
            assert progress.successful == 4
        finally:
            finish_due.set()
            await scheduler.stop()

    asyncio.run(run())

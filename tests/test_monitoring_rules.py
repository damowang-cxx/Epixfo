import asyncio
from contextlib import nullcontext
from datetime import date, datetime, timedelta

from app.models.enums import WaybillLifecycleStatus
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

            async def run_due_waybills(self) -> None:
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

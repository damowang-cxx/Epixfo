from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from app.core.platform_patch import patch_platform_wmi

patch_platform_wmi()

from sqlalchemy.orm import Session

from app.adapters.carrier_query.base import CarrierQueryResult
from app.adapters.carrier_query.registry import GENERAL_ADAPTER_CODE, registry
from app.models import (
    AirWaybill,
    WaybillAssemblyEvent,
    WaybillOfficialFlightSegment,
    WaybillOfficialInfo,
    WaybillQuerySnapshot,
    WaybillStatusEvent,
)
from app.models.enums import AlertLevel, CarrierAdapterType, QueryStatus
from app.models.system import AutoFlightQuerySettings
from app.parsers.base import ParsedCarrierData
from app.parsers.registry import parser_registry
from app.repositories.carrier_repository import CarrierRepository
from app.repositories.waybill_repository import WaybillRepository
from app.schemas.monitor import ForcedWaybillScanOut
from app.services.alert_service import AlertService
from app.services.auto_flight_query_settings_service import AutoFlightQuerySettingsService
from app.services.lifecycle_service import LIFECYCLE_PRIORITY, LifecycleService
from app.utils.datetime_utils import compute_next_query_at, utc_now
from app.utils.waybill_utils import event_hash, normalize_waybill_no, validate_waybill_no


logger = logging.getLogger(__name__)
LIFECYCLE_EVENT_TYPES = {event_type for event_type, _ in LIFECYCLE_PRIORITY}


class _WaybillNoLongerMonitored(Exception):
    pass


@dataclass
class _QueryAttempt:
    snapshot: WaybillQuerySnapshot
    parsed: ParsedCarrierData | None = None

    @property
    def has_lifecycle_event(self) -> bool:
        return self.parsed is not None and any(
            event.normalized_event_type in LIFECYCLE_EVENT_TYPES for event in self.parsed.status_events
        )


class MonitorService:
    def __init__(self, db: Session):
        self.db = db
        self.waybills = WaybillRepository(db)
        self.carriers = CarrierRepository(db)
        self.alerts = AlertService(db)
        self.lifecycle = LifecycleService(db)
        self.auto_settings = AutoFlightQuerySettingsService(db)

    async def trigger_query(
        self, waybill: AirWaybill, *, monitored_only: bool = False, force_refresh: bool = False
    ) -> WaybillQuerySnapshot:
        auto_settings = self._auto_settings()
        final_attempt = await self._run_query_plan(
            waybill,
            self._query_plan(waybill, auto_settings),
            monitored_only=monitored_only,
            force_refresh=force_refresh,
        )

        if final_attempt.snapshot.query_status == QueryStatus.FAILED:
            self._lock_if_monitored(waybill, monitored_only)
            if final_attempt.snapshot.error_code == "persist_failed":
                self.alerts.create_or_update_active(
                    waybill,
                    "parse_failed",
                    level=AlertLevel.WARNING,
                    title="官网数据解析失败",
                    description=final_attempt.snapshot.error_message,
                )
            self.alerts.handle_query_failure(waybill)
        else:
            self.alerts.handle_query_success(waybill)

        self._schedule_next(waybill)
        self.db.commit()
        self.db.refresh(final_attempt.snapshot)
        return final_attempt.snapshot

    def _auto_settings(self) -> AutoFlightQuerySettings:
        return self.auto_settings.get_model()

    def _primary_adapter_code(self, waybill: AirWaybill) -> str | None:
        if waybill.carrier_code and waybill.carrier_code != "UNKNOWN":
            mapping = self.carriers.get_mapping_by_prefix(waybill.carrier_prefix or "")
            if mapping and self._adapter_type(mapping.adapter_code) != CarrierAdapterType.GENERAL.value:
                return mapping.adapter_code
        return None

    def _query_plan(self, waybill: AirWaybill, auto_settings: AutoFlightQuerySettings) -> list[str]:
        primary_adapter_code = self._primary_adapter_code(waybill)
        if primary_adapter_code is None:
            return self._general_adapter_codes()

        codes = [primary_adapter_code]
        if auto_settings.fallback_enabled:
            codes.extend(code for code in self._general_adapter_codes() if code != primary_adapter_code)
        return codes

    async def _run_query_plan(
        self, waybill: AirWaybill, adapter_codes: list[str], *, monitored_only: bool, force_refresh: bool
    ) -> _QueryAttempt:
        attempts: list[_QueryAttempt] = []
        partial_attempts: list[_QueryAttempt] = []
        for adapter_code in adapter_codes:
            attempt = await self._query_with_adapter(waybill, adapter_code, force_refresh=force_refresh)
            attempts.append(attempt)
            if attempt.parsed is None:
                continue
            if not attempt.has_lifecycle_event:
                if attempt.snapshot.query_status == QueryStatus.SUCCESS:
                    attempt.snapshot.query_status = QueryStatus.PARTIAL_SUCCESS
                    attempt.snapshot.error_code = "no_lifecycle_events"
                    attempt.snapshot.error_message = "查询已返回提单数据，但缺少可更新生命周期的货物状态。"
                partial_attempts.append(attempt)
            elif attempt.snapshot.error_code == "stale_cache":
                partial_attempts.append(attempt)
            elif self._apply_query_attempt(waybill, attempt, monitored_only=monitored_only):
                return attempt

        for attempt in partial_attempts:
            if self._apply_query_attempt(waybill, attempt, monitored_only=monitored_only):
                return attempt
        if attempts:
            return next(
                (attempt for attempt in reversed(attempts) if attempt.snapshot.error_code == "persist_failed"),
                attempts[-1],
            )
        return self._record_adapter_not_found(
            waybill,
            adapter_code=None,
            error_code="general_adapter_pool_empty",
            error_message="No enabled general carrier adapters were available.",
        )

    def _apply_query_attempt(self, waybill: AirWaybill, attempt: _QueryAttempt, *, monitored_only: bool) -> bool:
        if attempt.parsed is None:
            return False
        try:
            with self.db.begin_nested():
                self._lock_if_monitored(waybill, monitored_only)
                self._persist_parsed(waybill, attempt.snapshot.id, attempt.parsed)
                self.db.flush()
                if attempt.has_lifecycle_event:
                    self.lifecycle.update_waybill_lifecycle(waybill)
                self.alerts.check_after_parse(waybill)
        except _WaybillNoLongerMonitored:
            raise
        except Exception as exc:
            attempt.snapshot.query_status = QueryStatus.FAILED
            attempt.snapshot.error_code = "persist_failed"
            attempt.snapshot.error_message = str(exc)
            return False
        return True

    def _lock_if_monitored(self, waybill: AirWaybill, monitored_only: bool) -> None:
        if monitored_only and not self.waybills.lock_monitored(waybill.id, waybill.waybill_no):
            raise _WaybillNoLongerMonitored

    def _general_adapter_codes(self) -> list[str]:
        if hasattr(self.carriers, "list_general_query_adapters"):
            items = self.carriers.list_general_query_adapters(enabled_only=True)
            return [item.adapter_code for item in items if registry.get(item.adapter_code) is not None]
        return [GENERAL_ADAPTER_CODE] if registry.get(GENERAL_ADAPTER_CODE) is not None else []

    def _adapter_type(self, adapter_code: str | None) -> str | None:
        if not adapter_code:
            return None
        if hasattr(self.carriers, "get_query_adapter"):
            item = self.carriers.get_query_adapter(adapter_code)
            if item is not None:
                return item.adapter_type
        if adapter_code == GENERAL_ADAPTER_CODE:
            return CarrierAdapterType.GENERAL.value
        return CarrierAdapterType.DEDICATED.value if registry.get(adapter_code) is not None else None

    async def _query_with_adapter(
        self, waybill: AirWaybill, adapter_code: str, *, force_refresh: bool
    ) -> _QueryAttempt:
        adapter = registry.get(adapter_code)
        if adapter is None:
            return self._record_adapter_not_found(
                waybill,
                adapter_code=adapter_code,
                error_code="adapter_not_found",
                error_message="Carrier adapter was not found.",
            )

        started_at = utc_now()
        try:
            options = {"force_refresh": True} if force_refresh else {}
            result = await adapter.query(waybill.waybill_no, **options)
        except Exception as exc:
            result = CarrierQueryResult(
                status=QueryStatus.FAILED,
                carrier_code=waybill.carrier_code or adapter.carrier_code,
                adapter_code=adapter_code,
                query_method=adapter.query_method,
                error_code="adapter_exception",
                error_message=str(exc),
            )
        adapter_type = self._adapter_type(result.adapter_code)
        if adapter_type == CarrierAdapterType.GENERAL.value and waybill.carrier_code:
            result.carrier_code = waybill.carrier_code

        snapshot = WaybillQuerySnapshot(
            waybill_id=waybill.id,
            carrier_code=result.carrier_code,
            adapter_code=result.adapter_code,
            adapter_type=adapter_type,
            query_method=result.query_method,
            query_status=result.status,
            raw_response=result.raw_response,
            raw_text=result.raw_text,
            error_code=result.error_code,
            error_message=result.error_message,
            started_at=started_at,
            finished_at=utc_now(),
        )
        self.db.add(snapshot)
        self.db.flush()

        parsed = self._parse_result(waybill.waybill_no, snapshot, result)
        return _QueryAttempt(snapshot=snapshot, parsed=parsed)

    def _record_adapter_not_found(
        self,
        waybill: AirWaybill,
        adapter_code: str | None,
        error_code: str,
        error_message: str,
    ) -> _QueryAttempt:
        started_at = utc_now()
        snapshot = WaybillQuerySnapshot(
            waybill_id=waybill.id,
            carrier_code=waybill.carrier_code,
            adapter_code=adapter_code,
            adapter_type=self._adapter_type(adapter_code),
            query_status=QueryStatus.FAILED,
            error_code=error_code,
            error_message=error_message,
            started_at=started_at,
            finished_at=utc_now(),
        )
        self.db.add(snapshot)
        self.db.flush()
        return _QueryAttempt(snapshot=snapshot)

    def _parse_result(
        self, waybill_no: str, snapshot: WaybillQuerySnapshot, result: CarrierQueryResult
    ) -> ParsedCarrierData | None:
        if result.status not in {QueryStatus.SUCCESS, QueryStatus.PARTIAL_SUCCESS}:
            return None
        if not isinstance(result.raw_response, dict):
            snapshot.query_status = QueryStatus.FAILED
            snapshot.error_code = "invalid_raw_response"
            snapshot.error_message = "查询响应缺少可解析的提单数据。"
            return None
        try:
            parser = parser_registry.get(result.adapter_code)
            if parser is None:
                raise ValueError("Parser not found")
            parsed = parser.parse(result.raw_response)
        except Exception as exc:
            snapshot.query_status = QueryStatus.FAILED
            snapshot.error_code = "parse_failed"
            snapshot.error_message = str(exc)
            return None

        if not (parsed.official_info or parsed.flight_segments or parsed.status_events or parsed.assembly_events):
            snapshot.query_status = QueryStatus.FAILED
            snapshot.error_code = "empty_parsed_data"
            snapshot.error_message = "Official response did not contain usable parsed data."
            return None
        official_number = str(parsed.official_info.official_waybill_no or "") if parsed.official_info else ""
        if validate_waybill_no(official_number) and normalize_waybill_no(official_number) != normalize_waybill_no(waybill_no):
            snapshot.query_status = QueryStatus.FAILED
            snapshot.error_code = "awb_mismatch"
            snapshot.error_message = "查询结果的提单号与请求不一致。"
            return None
        return parsed

    def _persist_parsed(self, waybill: AirWaybill, snapshot_id: int, parsed) -> None:
        if parsed.official_info:
            info = parsed.official_info
            self.waybills.replace_official_info(
                waybill.id,
                WaybillOfficialInfo(
                    waybill_id=waybill.id,
                    official_waybill_no=info.official_waybill_no,
                    carrier_text=info.carrier_text,
                    route_text=info.route_text,
                    goods_name=info.goods_name,
                    total_pieces=info.total_pieces,
                    total_weight=info.total_weight,
                    total_volume=info.total_volume,
                    raw_data=info.raw_data,
                    source_snapshot_id=snapshot_id,
                ),
            )
        segments = [
            WaybillOfficialFlightSegment(
                waybill_id=waybill.id,
                booking_no=segment.booking_no,
                route_text=segment.route_text,
                segment_order=index,
                departure_airport=segment.departure_airport,
                arrival_airport=segment.arrival_airport,
                flight_no=segment.flight_no,
                flight_date=segment.flight_date,
                pieces=segment.pieces,
                weight=segment.weight,
                volume=segment.volume,
                booking_type=segment.booking_type,
                departure_planned_time=segment.departure_planned_time,
                departure_actual_time=segment.departure_actual_time,
                arrival_planned_time=segment.arrival_planned_time,
                arrival_actual_time=segment.arrival_actual_time,
                raw_data=segment.raw_data,
                source_snapshot_id=snapshot_id,
            )
            for index, segment in enumerate(parsed.flight_segments, start=1)
        ]
        if segments:
            self.waybills.replace_segments(waybill.id, segments)

        self.waybills.add_status_events(
            [
                WaybillStatusEvent(
                    waybill_id=waybill.id,
                    event_time_local=event.event_time_local,
                    event_time_text=event.event_time_text,
                    event_city=event.event_city,
                    airport_code=event.airport_code,
                    flight_no=event.flight_no,
                    status_text=event.status_text,
                    normalized_event_type=event.normalized_event_type,
                    pieces=event.pieces,
                    weight=event.weight,
                    raw_data=event.raw_data,
                    source_snapshot_id=snapshot_id,
                    event_hash=event_hash(
                        waybill.waybill_no,
                        event.event_time_text,
                        event.event_city,
                        event.flight_no,
                        event.status_text,
                        event.pieces,
                        event.weight,
                    ),
                )
                for event in parsed.status_events
            ]
        )
        self.waybills.add_assembly_events(
            [
                WaybillAssemblyEvent(
                    waybill_id=waybill.id,
                    event_time_local=event.event_time_local,
                    event_time_text=event.event_time_text,
                    event_city=event.event_city,
                    status_text=event.status_text,
                    uld_no=event.uld_no,
                    pieces=event.pieces,
                    weight=event.weight,
                    raw_data=event.raw_data,
                    source_snapshot_id=snapshot_id,
                    event_hash=event_hash(
                        waybill.waybill_no,
                        event.event_time_text,
                        event.event_city,
                        event.status_text,
                        event.pieces,
                        event.weight,
                    ),
                )
                for event in parsed.assembly_events
            ]
        )

    def _schedule_next(self, waybill: AirWaybill) -> None:
        planned_date = waybill.plan.planned_flight_date if waybill.plan else None
        waybill.last_query_at = utc_now()
        waybill.next_query_at = compute_next_query_at(
            planned_date,
            waybill.lifecycle_status,
            now=waybill.last_query_at,
            interval_hours=self._auto_settings().query_interval_hours,
        )

    async def run_due_waybills(
        self, limit: int | None = None, *, should_stop: Callable[[], bool] | None = None
    ) -> int:
        scan_limit = limit if limit is not None else self._auto_settings().scan_limit
        due = self.waybills.due_waybills(utc_now(), scan_limit)
        processed = 0
        for waybill in due:
            if should_stop is not None and should_stop():
                break
            if await self._run_single_scan_query(waybill) not in (None, "skipped"):
                processed += 1
        return processed

    async def force_query_monitored_waybills(self, progress: ForcedWaybillScanOut) -> None:
        waybill_ids = self.waybills.monitored_waybill_ids()
        progress.total = len(waybill_ids)

        for waybill_id in waybill_ids:
            waybill = self.waybills.get_monitored(waybill_id)
            if waybill is None:
                progress.skipped += 1
                continue
            result = await self._run_single_scan_query(waybill, force_refresh=True)
            if result == "skipped":
                progress.skipped += 1
            elif result == QueryStatus.SUCCESS:
                progress.successful += 1
            elif result == QueryStatus.PARTIAL_SUCCESS:
                progress.partial += 1
            else:
                progress.failed += 1

    async def _run_single_scan_query(
        self, waybill: AirWaybill, *, force_refresh: bool = False
    ) -> QueryStatus | Literal["skipped"] | None:
        waybill_id = waybill.id
        try:
            snapshot = await self.trigger_query(waybill, monitored_only=True, force_refresh=force_refresh)
            return snapshot.query_status
        except _WaybillNoLongerMonitored:
            self.db.rollback()
            return "skipped"
        except Exception:
            self.db.rollback()
            logger.exception("Waybill %s query could not be completed", waybill_id)
            return None

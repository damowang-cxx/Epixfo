from fastapi import APIRouter, Depends, HTTPException

from app.core.platform_patch import patch_platform_wmi

patch_platform_wmi()

from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.enums import UserRoleCode
from app.schemas.monitor import AutoFlightQuerySettingsOut, AutoFlightQuerySettingsUpdate, ForcedWaybillScanOut
from app.services.auto_flight_query_settings_service import AutoFlightQuerySettingsService
from app.services.permission_service import PermissionService
from app.tasks.scheduler import monitor_scheduler

router = APIRouter(prefix="/monitor", tags=["monitor"])


@router.get("/settings", response_model=AutoFlightQuerySettingsOut)
def get_monitor_settings(current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    PermissionService.require_any(current_user, {UserRoleCode.ADMIN})
    return AutoFlightQuerySettingsService(db).get()


@router.patch("/settings", response_model=AutoFlightQuerySettingsOut)
def update_monitor_settings(
    payload: AutoFlightQuerySettingsUpdate,
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    PermissionService.require_any(current_user, {UserRoleCode.ADMIN})
    return AutoFlightQuerySettingsService(db).update(payload)


@router.post("/due-waybills/run")
async def run_due_waybills(
    limit: int | None = None,
    current_user=Depends(get_current_user),
):
    PermissionService.require_any(current_user, {UserRoleCode.ADMIN})
    processed = await monitor_scheduler.run_due_scan(limit)
    if processed is None:
        raise HTTPException(status_code=409, detail="已有提单扫描在运行。")
    return {"processed": processed}


@router.get("/forced-scan", response_model=ForcedWaybillScanOut | None)
async def forced_scan_progress(current_user=Depends(get_current_user)):
    PermissionService.require_any(current_user, {UserRoleCode.ADMIN})
    return monitor_scheduler.forced_scan_progress()


@router.post("/forced-scan", response_model=ForcedWaybillScanOut, status_code=202)
async def start_forced_scan(current_user=Depends(get_current_user)):
    PermissionService.require_any(current_user, {UserRoleCode.ADMIN})
    return monitor_scheduler.start_forced_scan()

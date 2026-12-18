from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.services.waybill_airline_file_service import (
    WaybillAirlineFileService,
    extract_air_waybill_candidates,
)


class FakeUploadDb:
    def __init__(self, waybill, existing=None):
        self.waybill = waybill
        self.existing = existing
        self.added = []
        self.committed = []

    def scalar(self, _statement):
        return self.existing

    def add(self, item):
        self.added.append(item)

    def commit(self):
        self.committed.append(self.waybill.customs_data_uploaded_at)

    def refresh(self, _item):
        pass


def test_airline_file_upload_marks_customs_data_uploaded(tmp_path) -> None:
    waybill = SimpleNamespace(id=7, customs_data_uploaded_at=None, customs_data_uploaded_by=None, updated_by=None)
    service = WaybillAirlineFileService.__new__(WaybillAirlineFileService)
    service.db = FakeUploadDb(waybill)
    service.storage_root = tmp_path
    resolved = []
    service.alerts = SimpleNamespace(resolve_active=lambda *args: resolved.append(args))
    user = SimpleNamespace(id=3)

    outcome = service._replace_file(waybill, "bill.pdf", b"%PDF-1.7", "application/pdf", user,
                                    extracted_waybill_no=None, extraction_method="direct")

    assert outcome.file.uploaded_at == waybill.customs_data_uploaded_at
    assert waybill.customs_data_uploaded_by == user.id
    assert waybill.updated_by == user.id
    assert service.db.committed == [outcome.file.uploaded_at]
    assert resolved[0][1] == "customs_data_not_uploaded_after_departure"


def test_airline_file_replacement_preserves_manual_customs_confirmation(tmp_path) -> None:
    manually_confirmed = datetime(2026, 5, 25, tzinfo=timezone.utc)
    waybill = SimpleNamespace(id=7, customs_data_uploaded_at=manually_confirmed,
                              customs_data_uploaded_by=4, updated_by=4)
    existing = SimpleNamespace(stored_file_path=str(tmp_path / "old.pdf"))
    service = WaybillAirlineFileService.__new__(WaybillAirlineFileService)
    service.db = FakeUploadDb(waybill, existing)
    service.storage_root = tmp_path
    service.alerts = SimpleNamespace(resolve_active=lambda *_args: None)

    outcome = service._replace_file(waybill, "replacement.pdf", b"%PDF-1.7", "application/pdf",
                                    SimpleNamespace(id=3), extracted_waybill_no=None, extraction_method="direct")

    assert outcome.replaced_existing is True
    assert waybill.customs_data_uploaded_at == manually_confirmed
    assert waybill.customs_data_uploaded_by == 4


def test_extract_air_waybill_candidates_supports_common_pdf_formats() -> None:
    text = """
    MAWB: 176-60198191
    Air Waybill No. 176 6019 8191
    BL 78484192500
    """

    assert extract_air_waybill_candidates(text) == ["176-60198191", "784-84192500"]


def test_extract_air_waybill_candidates_ignores_duplicates() -> None:
    assert extract_air_waybill_candidates("072-74118542 07274118542") == ["072-74118542"]


def test_airline_file_pdf_validation_rejects_non_pdf_extension() -> None:
    service = WaybillAirlineFileService.__new__(WaybillAirlineFileService)

    with pytest.raises(HTTPException) as exc_info:
        service._validate_pdf("airline-file.txt", b"%PDF-1.7")

    assert exc_info.value.detail == "airline_file_must_be_pdf"


def test_airline_file_pdf_validation_rejects_invalid_pdf_header() -> None:
    service = WaybillAirlineFileService.__new__(WaybillAirlineFileService)

    with pytest.raises(HTTPException) as exc_info:
        service._validate_pdf("airline-file.pdf", b"not a pdf")

    assert exc_info.value.detail == "airline_file_invalid_pdf_header"

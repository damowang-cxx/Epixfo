from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.models import ConsigneeNotifyParty
from app.models.destination_port import DestinationPort
from app.schemas.consignee import ConsigneeContactCreate, ConsigneeContactUpdate, ConsigneeNotifyPartyUpsert
from app.services.consignee_service import ConsigneeService


class FakeDb:
    def __init__(self) -> None:
        self.added = []
        self.committed = False
        self.refreshed = []
        self.executed = []
        self.deleted = []

    def add(self, item):
        self.added.append(item)

    def get(self, model, key):
        return DestinationPort(code=key) if model is DestinationPort and key in {"AMS", "LHR"} else None

    def commit(self):
        self.committed = True

    def refresh(self, item):
        self.refreshed.append(item)

    def execute(self, statement):
        self.executed.append(statement)

    def delete(self, item):
        self.deleted.append(item)


class FakeRepo:
    def __init__(self, contact, notify_party=None) -> None:
        self.contact = contact
        self.notify_party = notify_party

    def get_contact(self, contact_id: int):
        return self.contact if self.contact and self.contact.id == contact_id else None

    def get_notify_party(self, contact_id: int):
        if self.notify_party and self.notify_party.consignee_contact_id == contact_id:
            return self.notify_party
        return None


def _make_service(contact, notify_party=None):
    service = ConsigneeService.__new__(ConsigneeService)
    service.db = FakeDb()
    service.repo = FakeRepo(contact, notify_party)
    return service


def test_consignee_contact_create_requires_name() -> None:
    with pytest.raises(ValidationError):
        ConsigneeContactCreate(consignee_id=1)


def test_consignee_contact_create_accepts_name() -> None:
    payload = ConsigneeContactCreate(consignee_id=1, name="Mission Freight AMS", destination_port=" ams ")

    assert payload.name == "Mission Freight AMS"
    assert payload.destination_port == "AMS"


def test_consignee_contact_requires_configured_destination() -> None:
    with pytest.raises(ValidationError):
        ConsigneeContactCreate(consignee_id=1, name="Contact")
    service = _make_service(None)
    with pytest.raises(Exception) as error:
        service.create_contact(ConsigneeContactCreate(consignee_id=1, name="Contact", destination_port="JFK"))
    assert "尚未配置" in str(error.value)
    assert service.db.added == []


def test_consignee_contact_destination_can_be_updated() -> None:
    contact = SimpleNamespace(id=7, name="Contact", destination_port="AMS")
    service = _make_service(contact)

    result = service.update_contact(7, ConsigneeContactUpdate(destination_port=" lhr "))

    assert result.destination_port == "LHR"
    assert service.db.committed is True


def test_upsert_notify_party_creates_first_record() -> None:
    service = _make_service(SimpleNamespace(id=7))
    payload = ConsigneeNotifyPartyUpsert(name="Notify BV", email="notify@example.com")

    result = service.upsert_notify_party(7, payload)

    assert isinstance(result, ConsigneeNotifyParty)
    assert result.consignee_contact_id == 7
    assert result.name == "Notify BV"
    assert result.email == "notify@example.com"
    assert service.db.committed is True
    assert service.db.added == [result]


def test_upsert_notify_party_defaults_to_consignee_contact_when_blank() -> None:
    contact = SimpleNamespace(
        id=7,
        name="Mission Freight AMS",
        address="Radarweg 1",
        email="ams@example.com",
        phone="+31 20 123456",
        tax_info="NL123",
    )
    service = _make_service(contact)
    payload = ConsigneeNotifyPartyUpsert()

    result = service.upsert_notify_party(7, payload)

    assert isinstance(result, ConsigneeNotifyParty)
    assert result.name == "Mission Freight AMS"
    assert result.address == "Radarweg 1"
    assert result.email == "ams@example.com"
    assert result.phone == "+31 20 123456"
    assert result.tax_info == "NL123"
    assert service.db.committed is True


def test_upsert_notify_party_updates_existing_record() -> None:
    existing = ConsigneeNotifyParty(consignee_contact_id=7, name="Old Notify", email="old@example.com")
    service = _make_service(SimpleNamespace(id=7), existing)
    payload = ConsigneeNotifyPartyUpsert(name="New Notify", phone="+31 20 123456")

    result = service.upsert_notify_party(7, payload)

    assert result is existing
    assert existing.name == "New Notify"
    assert existing.phone == "+31 20 123456"
    assert existing.email is None
    assert service.db.added == []
    assert service.db.committed is True


def test_upsert_notify_party_returns_none_when_contact_missing() -> None:
    service = _make_service(None)
    payload = ConsigneeNotifyPartyUpsert(name="Notify BV")

    result = service.upsert_notify_party(7, payload)

    assert result is None
    assert service.db.committed is False


def test_contact_and_notify_party_preserve_multiple_phones_over_old_limit() -> None:
    phones = "\n".join(f"+31 20 65313{index:02d}" for index in range(6))
    assert len(phones) > 64
    service = _make_service(SimpleNamespace(id=7, name="Contact"))

    contact = service.create_contact(ConsigneeContactCreate(consignee_id=1, name="Contact", destination_port="AMS", phone=phones))
    assert contact.phone == phones
    service.update_contact(7, ConsigneeContactUpdate(phone=phones))
    assert service.repo.contact.phone == phones

    notify = service.upsert_notify_party(7, ConsigneeNotifyPartyUpsert(phone=phones))
    assert notify.phone == phones
    service.repo.notify_party = notify
    remaining = phones.splitlines()[1:]
    service.upsert_notify_party(7, ConsigneeNotifyPartyUpsert(phone="\n".join(remaining)))
    assert notify.phone == "\n".join(remaining)


def test_notify_party_phone_can_be_explicitly_cleared() -> None:
    existing = ConsigneeNotifyParty(consignee_contact_id=7, name="Notify", phone="+31 20 123456")
    service = _make_service(SimpleNamespace(id=7, name="Contact", phone="+31 20 654321"), existing)

    result = service.upsert_notify_party(7, ConsigneeNotifyPartyUpsert(phone=None))

    assert result.phone is None
    assert service.db.committed is True


def test_delete_contact_detaches_references_and_deletes_record() -> None:
    contact = SimpleNamespace(id=7)
    service = _make_service(contact)

    result = service.delete_contact(7)

    assert result is True
    assert len(service.db.executed) == 2
    assert service.db.deleted == [contact]
    assert service.db.committed is True


def test_delete_contact_returns_false_when_missing() -> None:
    service = _make_service(None)

    result = service.delete_contact(7)

    assert result is False
    assert service.db.executed == []
    assert service.db.deleted == []
    assert service.db.committed is False

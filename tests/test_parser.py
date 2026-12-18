import pytest

from app.models.enums import OfficialEventType
from app.parsers.cz_parser import CZParser
from app.parsers.status_normalizer import normalize_status


def test_cz_parser_parses_template_sections() -> None:
    parsed = CZParser().parse(
        {
            "订舱信息": [
                {
                    "订舱号": "63151182",
                    "订舱航程": "CANCZ/PKXCZ/AMS",
                    "出发站": "CAN",
                    "到达站": "PKX",
                    "航班号": "CZ3105",
                    "航班日期": "2026-05-12",
                    "件数": "40",
                    "重量": "1000.00",
                    "体积": "4.00",
                    "订舱性质": "KK",
                }
            ],
            "运单信息": {
                "运单号": "784-83707805",
                "承运人": "CZ/CZ",
                "航程": "广州(CAN)--北京大兴(PKX)--阿姆斯特丹(AMS)",
                "货物品名": "MEN S SHIRTS",
                "总件数": "50",
                "总重量(KG)": "1041",
                "总体积": "4.03",
            },
            "货物状态": [
                {
                    "操作时间": "2026年05月12日 21:30:27",
                    "操作城市": "CAN",
                    "航班号": "CZ3105",
                    "货物状态": "货物已装机。",
                    "件数": "50",
                    "重量": "1041",
                }
            ],
            "货物组装信息": [
                {
                    "操作时间": "2026年05月12日 15:14:03",
                    "操作城市": "广州",
                    "货物状态": "货物组装（PMC46859CZ）。",
                    "件数": "50",
                    "重量": "1041",
                }
            ],
        }
    )

    assert parsed.official_info is not None
    assert parsed.official_info.official_waybill_no == "784-83707805"
    assert parsed.flight_segments[0].flight_no == "CZ3105"
    assert parsed.status_events[0].normalized_event_type == OfficialEventType.CARGO_LOADED
    assert parsed.assembly_events[0].uld_no == "PMC46859CZ"


@pytest.mark.parametrize(
    ("description", "event_type"),
    [
        ("货物已提取。", OfficialEventType.PICKED_UP),
        ("货物已被收货人提取。", OfficialEventType.PICKED_UP),
        ("已通知提取。", OfficialEventType.PICKUP_NOTIFIED),
        ("货物可提取。", OfficialEventType.UNKNOWN),
        ("部分货物已被提取。", OfficialEventType.UNKNOWN),
    ],
)
def test_cz_distinguishes_delivery_from_pickup_notifications(description, event_type) -> None:
    assert normalize_status(description) == event_type


@pytest.mark.parametrize("status", ["done", "in_progress", "pending", "unknown"])
def test_cz_parser_recognizes_only_a_completed_delivery_milestone(status) -> None:
    parsed = CZParser().parse({"csair": {"milestones": {"delivered": {"status": status}}}})

    assert bool(parsed.status_events) == (status == "done")
    if parsed.status_events:
        event = parsed.status_events[0]
        assert event.normalized_event_type == OfficialEventType.PICKED_UP
        assert event.event_time_local is None

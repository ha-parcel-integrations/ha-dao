"""Tests for the mailbox-notice ("Post i din postkasse") parser."""

import logging

from custom_components.dao.account.letters import extract_letters


def test_empty_list_has_no_letters():
    assert extract_letters([]) == []


def test_reads_the_delivery_time_and_keeps_the_whole_record():
    raw = {"id": 7, "shipmentDeliveredAt": "2026-12-02T10:15:00+01:00", "x": 1}

    assert extract_letters([raw]) == [
        {"id": "7", "delivered_at": "2026-12-02T10:15:00+01:00", "raw": raw}
    ]


def test_falls_back_to_the_delivery_time_as_id():
    raw = {"shipmentDeliveredAt": "2026-12-02T10:15:00+01:00"}

    assert extract_letters([raw])[0]["id"] == "2026-12-02T10:15:00+01:00"


def test_skips_a_notice_with_neither_id_nor_time():
    assert extract_letters([{"other": "field"}]) == []


def test_newest_first_and_deduplicated():
    older = {"id": "a", "shipmentDeliveredAt": "2026-11-30T09:00:00+01:00"}
    newer = {"id": "b", "shipmentDeliveredAt": "2026-12-02T09:00:00+01:00"}

    letters = extract_letters([older, newer, dict(older)])

    assert [letter["id"] for letter in letters] == ["b", "a"]


def test_first_notice_warns_once_with_keys_only(caplog):
    raw = {
        "id": "a",
        "shipmentDeliveredAt": "2026-12-02T09:00:00+01:00",
        "address": "Testvej 1",
    }
    with caplog.at_level(logging.WARNING):
        extract_letters([raw])
        extract_letters([raw])

    warnings = [r for r in caplog.records if "mailbox" in r.getMessage()]
    assert len(warnings) == 1
    assert "address" in warnings[0].getMessage()
    assert "Testvej" not in warnings[0].getMessage()

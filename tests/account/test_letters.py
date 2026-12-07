"""Tests for the mailbox-notice ("Post i din postkasse") parser."""

import logging

from custom_components.dao.account.letters import extract_letters

# The confirmed shape from issue #21: one field, an ISO time in UTC.
NOTICE = {"shipmentDeliveredAt": "2026-12-02T02:32:03Z"}


def test_empty_list_has_no_letters():
    assert extract_letters([]) == []


def test_the_delivery_time_is_the_id_and_the_record_is_kept():
    assert extract_letters([NOTICE]) == [
        {
            "id": "2026-12-02T02:32:03Z",
            "delivered_at": "2026-12-02T02:32:03Z",
            "raw": NOTICE,
        }
    ]


def test_skips_a_notice_without_a_delivery_time(caplog):
    with caplog.at_level(logging.DEBUG):
        assert extract_letters([{"other": "field"}, {"shipmentDeliveredAt": ""}]) == []
    assert "['other']" in caplog.text


def test_newest_first_and_deduplicated():
    older = {"shipmentDeliveredAt": "2026-11-30T09:00:00Z"}

    letters = extract_letters([older, NOTICE, dict(older)])

    assert [letter["id"] for letter in letters] == [
        "2026-12-02T02:32:03Z",
        "2026-11-30T09:00:00Z",
    ]


def test_a_known_notice_never_warns(caplog):
    with caplog.at_level(logging.WARNING):
        extract_letters([NOTICE])
    assert caplog.records == []

"""Tests for the DAO coordinator: fetching and events.

The parcel mapping itself is covered by ``test_parcels.py``.
"""

from unittest.mock import AsyncMock

import aiohttp
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.dao.api import DAOApiError, DAOAuthError
from custom_components.dao.const import (
    CONF_ACCOUNT_SUBJECT,
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    CONF_INCLUDE_HISTORY,
    CONF_REFRESH_TOKEN,
    DOMAIN,
    ParcelStatus,
)
from custom_components.dao.coordinator import DAOCoordinator

from .payloads import (
    ACTIVE_CODE,
    PICKUP_POINT_ID,
    SECOND_CODE,
    delivered_sample,
    in_transit_sample,
    outgoing_sample,
    parcel,
    pickup_point_response,
    returning_sample,
    status_event,
)

SUBJECT = "subject-1"


def _client() -> AsyncMock:
    client = AsyncMock()
    # Matches the entry's stored token, so a poll has nothing to persist.
    client.refresh_token = "rt-0"
    return client


def _entry(*, include_history: bool = False) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="DAO",
        unique_id=SUBJECT,
        data={CONF_REFRESH_TOKEN: "rt-0", CONF_ACCOUNT_SUBJECT: SUBJECT},
        # Keep-most-recent-100 so the delivered-retention filter never trims
        # the (old, fixed-date) sample parcels these tests assert on.
        options={
            CONF_DELIVERED_FILTER_TYPE: "parcels",
            CONF_DELIVERED_FILTER_AMOUNT: 100,
            CONF_INCLUDE_HISTORY: include_history,
        },
    )


# ---------------------------------------------------------------------------
# fetching
# ---------------------------------------------------------------------------


async def test_update_splits_active_and_delivered(hass):
    entry = _entry()
    entry.add_to_hass(hass)
    client = _client()
    client.async_get_parcels.return_value = [
        in_transit_sample(),
        delivered_sample(SECOND_CODE),
    ]
    coordinator = DAOCoordinator(hass, client, entry)

    data = await coordinator._async_update_data()

    assert [parcel["barcode"] for parcel in data] == [ACTIVE_CODE]
    assert len(coordinator.delivered) == 1
    assert coordinator.last_success_time is not None


async def test_update_handles_an_empty_account(hass):
    entry = _entry()
    entry.add_to_hass(hass)
    client = _client()
    client.async_get_parcels.return_value = []
    coordinator = DAOCoordinator(hass, client, entry)

    assert await coordinator._async_update_data() == []


async def test_expired_session_triggers_reauth(hass):
    """An expired session must start reauth, not retry forever."""
    entry = _entry()
    entry.add_to_hass(hass)
    client = _client()
    client.async_get_parcels.side_effect = DAOAuthError("HTTP 401")
    coordinator = DAOCoordinator(hass, client, entry)

    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


# ---------------------------------------------------------------------------
# outgoing (bound: "OUT") — issue #7
# ---------------------------------------------------------------------------


async def test_outgoing_parcel_never_appears_in_incoming(hass):
    """A `bound: "OUT"` parcel must not be counted or listed as incoming."""
    entry = _entry()
    entry.add_to_hass(hass)
    client = _client()
    client.async_get_parcels.return_value = [in_transit_sample(), outgoing_sample()]
    coordinator = DAOCoordinator(hass, client, entry)

    data = await coordinator._async_update_data()

    assert [p["barcode"] for p in data] == [ACTIVE_CODE]
    assert [p["barcode"] for p in coordinator.outgoing] == [SECOND_CODE]


async def test_outgoing_delivered_parcel_is_split_out_too(hass):
    entry = _entry()
    entry.add_to_hass(hass)
    client = _client()
    outgoing_delivered = delivered_sample(SECOND_CODE)
    outgoing_delivered["bound"] = "OUT"
    client.async_get_parcels.return_value = [outgoing_delivered]
    coordinator = DAOCoordinator(hass, client, entry)

    data = await coordinator._async_update_data()

    assert data == []
    assert coordinator.outgoing == []
    assert [p["barcode"] for p in coordinator.delivered_outgoing] == [SECOND_CODE]


async def test_outgoing_status_changed_fires_its_own_event(hass):
    entry = _entry()
    entry.add_to_hass(hass)
    client = _client()
    coordinator = DAOCoordinator(hass, client, entry)

    events = []
    hass.bus.async_listen(
        f"{DOMAIN}_outgoing_parcel_status_changed", lambda e: events.append(e)
    )

    client.async_get_parcels.return_value = [outgoing_sample()]
    await coordinator._async_update_data()  # first refresh: suppressed
    returning_outgoing = returning_sample(SECOND_CODE)
    returning_outgoing["bound"] = "OUT"
    client.async_get_parcels.return_value = [returning_outgoing]
    await coordinator._async_update_data()
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data["old_status"] == ParcelStatus.REGISTERED
    assert events[0].data["new_status"] == ParcelStatus.RETURNING


async def test_outgoing_delivered_fires_its_own_event_not_status_changed(hass):
    entry = _entry()
    entry.add_to_hass(hass)
    client = _client()
    coordinator = DAOCoordinator(hass, client, entry)

    delivered = []
    changed = []
    hass.bus.async_listen(
        f"{DOMAIN}_outgoing_parcel_delivered", lambda e: delivered.append(e)
    )
    hass.bus.async_listen(
        f"{DOMAIN}_outgoing_parcel_status_changed", lambda e: changed.append(e)
    )

    client.async_get_parcels.return_value = [outgoing_sample()]
    await coordinator._async_update_data()  # first refresh: suppressed
    outgoing_delivered = delivered_sample(SECOND_CODE)
    outgoing_delivered["bound"] = "OUT"
    client.async_get_parcels.return_value = [outgoing_delivered]
    await coordinator._async_update_data()
    await hass.async_block_till_done()

    assert changed == []
    assert len(delivered) == 1
    assert delivered[0].data["status"] == ParcelStatus.DELIVERED


async def test_outgoing_never_fires_registered_or_delivery_time_changed(hass):
    """Outgoing events are deliberately narrower than incoming's — matching
    the rest of the suite's account-based outgoing model."""
    entry = _entry()
    entry.add_to_hass(hass)
    client = _client()
    coordinator = DAOCoordinator(hass, client, entry)

    fired = []
    for suffix in (
        "outgoing_parcel_registered",
        "outgoing_parcel_delivery_time_changed",
    ):
        hass.bus.async_listen(f"{DOMAIN}_{suffix}", lambda e: fired.append(e))

    client.async_get_parcels.return_value = []
    await coordinator._async_update_data()
    client.async_get_parcels.return_value = [outgoing_sample()]
    await coordinator._async_update_data()
    await hass.async_block_till_done()

    assert fired == []


# ---------------------------------------------------------------------------
# events
# ---------------------------------------------------------------------------


async def test_first_refresh_fires_nothing(hass):
    """Otherwise every restart floods the user with "registered" events."""
    entry = _entry()
    entry.add_to_hass(hass)
    client = _client()
    client.async_get_parcels.return_value = [in_transit_sample()]
    coordinator = DAOCoordinator(hass, client, entry)

    fired = []
    for suffix in (
        "parcel_registered",
        "parcel_status_changed",
        "parcel_delivered",
        "parcel_delivery_time_changed",
    ):
        hass.bus.async_listen(f"{DOMAIN}_{suffix}", lambda e: fired.append(e))

    await coordinator._async_update_data()
    await hass.async_block_till_done()

    assert fired == []


async def test_event_carries_device_id(hass):
    entry = _entry()
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
    )
    client = _client()
    coordinator = DAOCoordinator(hass, client, entry)

    events = []
    hass.bus.async_listen(f"{DOMAIN}_parcel_status_changed", lambda e: events.append(e))

    client.async_get_parcels.return_value = [in_transit_sample()]
    await coordinator._async_update_data()
    client.async_get_parcels.return_value = [returning_sample()]
    await coordinator._async_update_data()
    await hass.async_block_till_done()

    assert events[0].data["device_id"] == device.id


async def test_fires_status_changed_event(hass):
    entry = _entry()
    entry.add_to_hass(hass)
    client = _client()
    coordinator = DAOCoordinator(hass, client, entry)

    events = []
    hass.bus.async_listen(f"{DOMAIN}_parcel_status_changed", lambda e: events.append(e))

    client.async_get_parcels.return_value = [in_transit_sample()]
    await coordinator._async_update_data()  # first refresh: suppressed
    client.async_get_parcels.return_value = [returning_sample()]
    await coordinator._async_update_data()
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data["old_status"] == ParcelStatus.IN_TRANSIT
    assert events[0].data["new_status"] == ParcelStatus.RETURNING


async def test_delivery_fires_delivered_event_and_not_status_changed(hass):
    """The hop to delivered fires exactly one, dedicated event."""
    entry = _entry()
    entry.add_to_hass(hass)
    client = _client()
    coordinator = DAOCoordinator(hass, client, entry)

    delivered = []
    changed = []
    hass.bus.async_listen(f"{DOMAIN}_parcel_delivered", lambda e: delivered.append(e))
    hass.bus.async_listen(
        f"{DOMAIN}_parcel_status_changed", lambda e: changed.append(e)
    )

    client.async_get_parcels.return_value = [in_transit_sample()]
    await coordinator._async_update_data()
    client.async_get_parcels.return_value = [delivered_sample(ACTIVE_CODE)]
    await coordinator._async_update_data()
    await hass.async_block_till_done()

    assert changed == []
    assert len(delivered) == 1
    assert delivered[0].data["status"] == ParcelStatus.DELIVERED


async def test_no_events_for_parcel_first_seen_delivered(hass):
    """A parcel already delivered when it first appears fires nothing."""
    entry = _entry()
    entry.add_to_hass(hass)
    client = _client()
    coordinator = DAOCoordinator(hass, client, entry)

    fired = []
    hass.bus.async_listen(f"{DOMAIN}_parcel_registered", lambda e: fired.append(e))
    hass.bus.async_listen(f"{DOMAIN}_parcel_delivered", lambda e: fired.append(e))

    client.async_get_parcels.return_value = [in_transit_sample()]
    await coordinator._async_update_data()  # first refresh seeds the state
    client.async_get_parcels.return_value = [
        in_transit_sample(),
        delivered_sample(SECOND_CODE),
    ]
    await coordinator._async_update_data()
    await hass.async_block_till_done()

    assert fired == []


async def test_fires_registered_event_for_new_parcel(hass):
    entry = _entry()
    entry.add_to_hass(hass)
    client = _client()
    coordinator = DAOCoordinator(hass, client, entry)

    events = []
    hass.bus.async_listen(f"{DOMAIN}_parcel_registered", lambda e: events.append(e))

    client.async_get_parcels.return_value = [in_transit_sample()]
    await coordinator._async_update_data()  # first refresh: suppressed
    client.async_get_parcels.return_value = [
        in_transit_sample(),
        in_transit_sample(SECOND_CODE),
    ]
    await coordinator._async_update_data()
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data["barcode"] == SECOND_CODE


async def test_delivery_time_changed_never_fires(hass):
    """`planned_from`/`planned_to` stay `None` for DAO (see parcels.py) —
    the change-detection machinery in the coordinator is suite-wide and
    still runs, it just never has anything to report for this carrier."""
    entry = _entry()
    entry.add_to_hass(hass)
    client = _client()
    coordinator = DAOCoordinator(hass, client, entry)

    events = []
    hass.bus.async_listen(
        f"{DOMAIN}_parcel_delivery_time_changed", lambda e: events.append(e)
    )

    client.async_get_parcels.return_value = [in_transit_sample()]
    await coordinator._async_update_data()  # first refresh: suppressed
    client.async_get_parcels.return_value = [delivered_sample()]
    await coordinator._async_update_data()
    await hass.async_block_till_done()

    assert events == []


# ---------------------------------------------------------------------------
# enrichment — detail call (history) + pickup-point lookup
# ---------------------------------------------------------------------------


def _pickup_raw(tracking_id: str = ACTIVE_CODE) -> dict:
    """A pickup-point parcel with only the id — the resolved object is what
    the coordinator is responsible for merging in, not the sample builder."""
    return parcel(
        "STATUS_OK",
        tracking_id=tracking_id,
        status_code=32,
        pickup_point_id=PICKUP_POINT_ID,
    )


async def test_detail_call_populates_history(hass):
    entry = _entry(include_history=True)
    entry.add_to_hass(hass)
    client = _client()
    client.async_get_parcels.return_value = [in_transit_sample()]
    events = [status_event("STATUS_PROCESSING", "2026-04-24T09:00:00Z", 1)]
    client.async_get_parcel_detail.return_value = {"events": events}
    coordinator = DAOCoordinator(hass, client, entry)

    data = await coordinator._async_update_data()

    client.async_get_parcel_detail.assert_awaited_once_with(ACTIVE_CODE)
    assert data[0]["history"] == [
        {
            "timestamp": "2026-04-24T09:00:00Z",
            "status": ParcelStatus.REGISTERED,
            "raw_status": 1,
        }
    ]


async def test_detail_call_skipped_when_history_option_is_off(hass):
    entry = _entry(include_history=False)
    entry.add_to_hass(hass)
    client = _client()
    client.async_get_parcels.return_value = [in_transit_sample()]
    coordinator = DAOCoordinator(hass, client, entry)

    data = await coordinator._async_update_data()

    client.async_get_parcel_detail.assert_not_awaited()
    assert data[0]["history"] is None


async def test_pickup_point_lookup_resolves_the_name(hass):
    entry = _entry()
    entry.add_to_hass(hass)
    client = _client()
    client.async_get_parcels.return_value = [_pickup_raw()]
    client.async_get_pickup_point.return_value = pickup_point_response()
    coordinator = DAOCoordinator(hass, client, entry)

    data = await coordinator._async_update_data()

    client.async_get_pickup_point.assert_awaited_once_with(PICKUP_POINT_ID)
    assert data[0]["pickup_point"] == "Example Point Central Station"


async def test_history_cache_skips_refetch_when_status_code_unchanged(hass):
    """History only grows on a status change — an unchanged raw statusCode
    across polls (a terminal, delivered parcel included) must not refetch."""
    entry = _entry(include_history=True)
    entry.add_to_hass(hass)
    client = _client()
    client.async_get_parcels.return_value = [in_transit_sample()]
    client.async_get_parcel_detail.return_value = {
        "events": [status_event("STATUS_IN_TRANSIT", "2026-04-26T09:00:00Z", 48)]
    }
    coordinator = DAOCoordinator(hass, client, entry)

    await coordinator._async_update_data()
    await coordinator._async_update_data()

    client.async_get_parcel_detail.assert_awaited_once()


async def test_history_cache_refetches_after_status_code_changes(hass):
    entry = _entry(include_history=True)
    entry.add_to_hass(hass)
    client = _client()
    client.async_get_parcel_detail.return_value = {"events": []}
    coordinator = DAOCoordinator(hass, client, entry)

    client.async_get_parcels.return_value = [in_transit_sample()]
    await coordinator._async_update_data()
    client.async_get_parcels.return_value = [delivered_sample()]
    await coordinator._async_update_data()

    assert client.async_get_parcel_detail.await_count == 2


async def test_detail_call_failure_degrades_gracefully(hass):
    """One parcel's detail call failing must not fail the whole poll."""
    entry = _entry(include_history=True)
    entry.add_to_hass(hass)
    client = _client()
    client.async_get_parcels.return_value = [in_transit_sample()]
    client.async_get_parcel_detail.side_effect = DAOApiError(
        "HTTP 503", status_code=503
    )
    coordinator = DAOCoordinator(hass, client, entry)

    data = await coordinator._async_update_data()

    assert data[0]["barcode"] == ACTIVE_CODE
    assert data[0]["history"] == []


async def test_detail_call_network_failure_degrades_gracefully(hass):
    entry = _entry(include_history=True)
    entry.add_to_hass(hass)
    client = _client()
    client.async_get_parcels.return_value = [in_transit_sample()]
    client.async_get_parcel_detail.side_effect = aiohttp.ClientError("boom")
    coordinator = DAOCoordinator(hass, client, entry)

    data = await coordinator._async_update_data()

    assert data[0]["history"] == []


async def test_pickup_point_call_failure_degrades_gracefully(hass):
    """One parcel's pickup-point lookup failing must not fail the whole poll."""
    entry = _entry()
    entry.add_to_hass(hass)
    client = _client()
    client.async_get_parcels.return_value = [_pickup_raw()]
    client.async_get_pickup_point.side_effect = DAOApiError("HTTP 503", status_code=503)
    coordinator = DAOCoordinator(hass, client, entry)

    data = await coordinator._async_update_data()

    assert data[0]["barcode"] == ACTIVE_CODE
    assert data[0]["pickup_point"] is None


async def test_pickup_point_call_network_failure_degrades_gracefully(hass):
    entry = _entry()
    entry.add_to_hass(hass)
    client = _client()
    client.async_get_parcels.return_value = [_pickup_raw()]
    client.async_get_pickup_point.side_effect = aiohttp.ClientError("boom")
    coordinator = DAOCoordinator(hass, client, entry)

    data = await coordinator._async_update_data()

    assert data[0]["pickup_point"] is None


async def test_detail_call_auth_error_propagates_as_reauth(hass):
    """A dead session fails identically for every parcel — surface it as the
    same reauth the main list call would trigger, instead of swallowing it
    as one parcel's missing history."""
    entry = _entry(include_history=True)
    entry.add_to_hass(hass)
    client = _client()
    client.async_get_parcels.return_value = [in_transit_sample()]
    client.async_get_parcel_detail.side_effect = DAOAuthError("session dead")
    coordinator = DAOCoordinator(hass, client, entry)

    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_pickup_point_auth_error_propagates_as_reauth(hass):
    entry = _entry()
    entry.add_to_hass(hass)
    client = _client()
    client.async_get_parcels.return_value = [_pickup_raw()]
    client.async_get_pickup_point.side_effect = DAOAuthError("session dead")
    coordinator = DAOCoordinator(hass, client, entry)

    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_rotated_refresh_token_is_persisted(hass):
    entry = _entry()
    entry.add_to_hass(hass)
    client = _client()

    async def rotate() -> list:
        client.refresh_token = "rt-1"
        return []

    client.async_get_parcels.side_effect = rotate
    coordinator = DAOCoordinator(hass, client, entry)

    await coordinator._async_update_data()

    assert entry.data[CONF_REFRESH_TOKEN] == "rt-1"


async def test_rotated_refresh_token_survives_a_failed_poll(hass):
    """The refresh succeeded even though the request after it did not."""
    entry = _entry()
    entry.add_to_hass(hass)
    client = _client()

    async def rotate_then_fail() -> list:
        client.refresh_token = "rt-1"
        raise DAOApiError("HTTP 500", status_code=500)

    client.async_get_parcels.side_effect = rotate_then_fail
    coordinator = DAOCoordinator(hass, client, entry)

    with pytest.raises(DAOApiError):
        await coordinator._async_update_data()

    assert entry.data[CONF_REFRESH_TOKEN] == "rt-1"


async def test_a_parcel_the_delivered_list_leaves_out_still_fires_delivered(hass):
    """The retention option limits the delivered sensor, never the events."""
    first, second = ACTIVE_CODE, "SECOND000001"
    entry = _entry()
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry,
        options={
            **entry.options,
            CONF_DELIVERED_FILTER_TYPE: "parcels",
            CONF_DELIVERED_FILTER_AMOUNT: 1,
        },
    )
    client = _client()
    coordinator = DAOCoordinator(hass, client, entry)

    delivered = []
    hass.bus.async_listen(f"{DOMAIN}_parcel_delivered", lambda e: delivered.append(e))

    client.async_get_parcels.return_value = [
        in_transit_sample(first),
        in_transit_sample(second),
    ]
    await coordinator._async_update_data()
    client.async_get_parcels.return_value = [
        delivered_sample(first),
        delivered_sample(second),
    ]
    await coordinator._async_update_data()
    await hass.async_block_till_done()

    assert sorted(e.data["barcode"] for e in delivered) == sorted([first, second])
    assert len(coordinator.delivered) == 1


# ---------------------------------------------------------------------------
# mailbox notices
# ---------------------------------------------------------------------------

NOTICE = {"shipmentDeliveredAt": "2026-12-02T02:32:03Z"}
NEWER_NOTICE = {"shipmentDeliveredAt": "2026-12-03T02:10:00Z"}
N1 = NOTICE["shipmentDeliveredAt"]
N2 = NEWER_NOTICE["shipmentDeliveredAt"]


def _letter_client(*responses) -> AsyncMock:
    client = _client()
    client.async_get_parcels.return_value = []
    client.async_get_mail_deliveries.side_effect = list(responses)
    return client


async def test_letters_are_published_newest_first(hass):
    entry = _entry()
    entry.add_to_hass(hass)
    coordinator = DAOCoordinator(hass, _letter_client([NOTICE, NEWER_NOTICE]), entry)

    await coordinator._async_update_data()

    assert [letter["id"] for letter in coordinator.letters] == [N2, N1]
    assert coordinator.letters[0]["raw"] == NEWER_NOTICE


async def test_letter_announced_fires_only_for_new_notices(hass):
    entry = _entry()
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
    )
    client = _letter_client([NOTICE], [NOTICE, NEWER_NOTICE], [NOTICE, NEWER_NOTICE])
    coordinator = DAOCoordinator(hass, client, entry)
    events = []
    hass.bus.async_listen(f"{DOMAIN}_letter_announced", lambda e: events.append(e))

    for _ in range(3):
        await coordinator._async_update_data()
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data["id"] == N2
    assert events[0].data["delivered_at"] == NEWER_NOTICE["shipmentDeliveredAt"]
    assert events[0].data["carrier"] == "DAO"
    assert events[0].data["device_id"] == device.id


async def test_first_letter_after_an_empty_start_is_announced(hass):
    entry = _entry()
    entry.add_to_hass(hass)
    coordinator = DAOCoordinator(hass, _letter_client([], [NOTICE]), entry)
    events = []
    hass.bus.async_listen(f"{DOMAIN}_letter_announced", lambda e: events.append(e))

    await coordinator._async_update_data()
    await coordinator._async_update_data()
    await hass.async_block_till_done()

    assert [e.data["id"] for e in events] == [N1]


@pytest.mark.parametrize(
    "error",
    [
        DAOApiError("forbidden", status_code=403),
        DAOAuthError("rejected"),
        aiohttp.ClientError("down"),
        TimeoutError(),
    ],
)
async def test_letters_failure_keeps_the_list_and_the_parcels(hass, error):
    """Most accounts are not verified for notices; that must never fail a poll."""
    entry = _entry()
    entry.add_to_hass(hass)
    client = _letter_client([NOTICE], error)
    coordinator = DAOCoordinator(hass, client, entry)

    await coordinator._async_update_data()
    client.async_get_parcels.return_value = [in_transit_sample()]
    data = await coordinator._async_update_data()

    assert [p["barcode"] for p in data] == [ACTIVE_CODE]
    assert [letter["id"] for letter in coordinator.letters] == [N1]


async def test_letters_fetch_persists_a_rotated_refresh_token(hass):
    entry = _entry()
    entry.add_to_hass(hass)
    client = _letter_client([])
    coordinator = DAOCoordinator(hass, client, entry)

    async def _rotate():
        client.refresh_token = "rt-2"
        return []

    client.async_get_mail_deliveries.side_effect = _rotate
    await coordinator._async_update_data()

    assert entry.data[CONF_REFRESH_TOKEN] == "rt-2"

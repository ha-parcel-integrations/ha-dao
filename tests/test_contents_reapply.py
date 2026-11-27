"""A contents change reaches the sensors without a request to the carrier."""

from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.util import dt as dt_util

from custom_components.dao.account.coordinator import DAOCoordinator
from custom_components.dao.const import CONF_TRACKING_CODE
from custom_components.dao.tracking.coordinator import DAOTrackingCoordinator

from .account.payloads import in_transit_sample, outgoing_sample
from .test_contents_services import (
    ACCOUNT_ACTIVE_CODE,
    ACCOUNT_DELIVERED_CODE,
    CLIENT,
    HUB_CODE,
    HUB_GET,
    OTHER_HUB_CODE,
    UNTRACKED,
    _contents,
    _setup,
    _setup_account,
    _store,
)
from .tracking.payloads import event, parcel

DELIVERED_HUB_CODE = "TESTHUBCODE003"


def _hub_payload(code):
    if code == DELIVERED_HUB_CODE:
        return parcel(
            code=code,
            events=[
                event(
                    51,
                    "Pakken er udleveret",
                    tidspunkt=dt_util.now().strftime("%Y-%m-%dT%H:%M:%S"),
                )
            ],
        )
    return parcel(code=code)


class _NoRequests:
    """Fails the test when a coordinator asks the carrier or schedules a poll."""

    def __enter__(self):
        self._patches = [
            patch.object(
                cls, "async_request_refresh", AsyncMock(side_effect=AssertionError)
            )
            for cls in (DAOCoordinator, DAOTrackingCoordinator)
        ] + [
            patch(HUB_GET, new=AsyncMock(side_effect=AssertionError)),
            patch(
                f"{CLIENT}.async_get_parcels", new=AsyncMock(side_effect=AssertionError)
            ),
            patch(f"{CLIENT}.async_refresh", new=AsyncMock(side_effect=AssertionError)),
        ]
        for item in self._patches:
            item.start()

    def __exit__(self, *exc):
        for item in self._patches:
            item.stop()


async def _call_quietly(hass, service, data):
    with _NoRequests():
        await hass.services.async_call(DOMAIN_NAME, service, data, blocking=True)
        await hass.async_block_till_done()


DOMAIN_NAME = "dao"


def _listeners(entry):
    coordinator = entry.runtime_data.coordinator
    listener = MagicMock()
    coordinator.async_add_listener(listener)
    return listener


async def test_update_contents_on_a_hub_sends_no_request_and_notifies_once(hass):
    entry = await _setup(hass, [HUB_CODE])
    listener = _listeners(entry)
    data = {CONF_TRACKING_CODE: HUB_CODE, "contents": "Running shoes"}

    await _call_quietly(hass, "update_contents", data)
    assert _contents(entry, HUB_CODE) == "Running shoes"
    assert listener.call_count == 1

    await _call_quietly(hass, "update_contents", data)
    assert listener.call_count == 1

    await _call_quietly(hass, "update_contents", {CONF_TRACKING_CODE: UNTRACKED})
    assert listener.call_count == 1

    await _call_quietly(hass, "update_contents", {CONF_TRACKING_CODE: HUB_CODE})
    assert _contents(entry, HUB_CODE) is None
    assert listener.call_count == 2


async def test_update_contents_on_an_account_sends_no_request_and_notifies_once(hass):
    entry = await _setup_account(hass)
    listener = _listeners(entry)
    data = {CONF_TRACKING_CODE: ACCOUNT_ACTIVE_CODE, "contents": "Running shoes"}

    await _call_quietly(hass, "update_contents", data)
    assert _contents(entry, ACCOUNT_ACTIVE_CODE) == "Running shoes"
    assert listener.call_count == 1

    await _call_quietly(hass, "update_contents", data)
    await _call_quietly(hass, "update_contents", {CONF_TRACKING_CODE: UNTRACKED})
    assert listener.call_count == 1

    await _call_quietly(
        hass, "update_contents", {CONF_TRACKING_CODE: ACCOUNT_ACTIVE_CODE}
    )
    assert _contents(entry, ACCOUNT_ACTIVE_CODE) is None
    assert listener.call_count == 2


async def test_track_parcel_on_a_tracked_code_sends_no_request(hass):
    entry = await _setup(hass, [HUB_CODE])
    listener = _listeners(entry)
    data = {CONF_TRACKING_CODE: HUB_CODE, "contents": "Running shoes"}

    await _call_quietly(hass, "track_parcel", data)
    assert _contents(entry, HUB_CODE) == "Running shoes"
    assert listener.call_count == 1

    await _call_quietly(hass, "track_parcel", data)
    assert listener.call_count == 1

    await _call_quietly(hass, "track_parcel", {**data, "contents": ""})
    assert _contents(entry, HUB_CODE) is None
    assert listener.call_count == 2


async def test_reapply_reaches_delivered_parcels_of_a_hub(hass):
    entry = await _setup(hass, [HUB_CODE, DELIVERED_HUB_CODE])
    coordinator = entry.runtime_data.coordinator
    with patch(HUB_GET, new=AsyncMock(side_effect=_hub_payload)):
        await coordinator.async_refresh()
    assert [p["barcode"] for p in coordinator.delivered] == [DELIVERED_HUB_CODE]

    _store(entry).async_set(DELIVERED_HUB_CODE, "Winter socks")
    with _NoRequests():
        coordinator.async_reapply_contents()

    assert _contents(entry, DELIVERED_HUB_CODE) == "Winter socks"
    assert _contents(entry, HUB_CODE) is None


async def test_reapply_reaches_delivered_and_outgoing_parcels_of_an_account(hass):
    entry = await _setup_account(hass)
    coordinator = entry.runtime_data.coordinator
    with patch(
        f"{CLIENT}.async_get_parcels",
        new=AsyncMock(
            return_value=[
                in_transit_sample(ACCOUNT_ACTIVE_CODE),
                outgoing_sample("TESTOUT001"),
            ]
        ),
    ):
        await coordinator.async_refresh()
    coordinator.delivered_outgoing = [
        {"barcode": "TESTOUT002", "contents": "Carrier text"}
    ]
    coordinator.known_codes = frozenset({"TESTOUT002"})

    for code in (ACCOUNT_ACTIVE_CODE, "TESTOUT001", "TESTOUT002"):
        _store(entry).async_set(code, f"Text {code}")
    for code in (ACCOUNT_DELIVERED_CODE,):
        _store(entry).async_set(code, f"Text {code}")
    coordinator.delivered = [{"barcode": ACCOUNT_DELIVERED_CODE, "contents": None}]

    with _NoRequests():
        coordinator.async_reapply_contents()

    assert coordinator.data[0]["contents"] == f"Text {ACCOUNT_ACTIVE_CODE}"
    assert coordinator.outgoing[0]["contents"] == "Text TESTOUT001"
    assert coordinator.delivered[0]["contents"] == f"Text {ACCOUNT_DELIVERED_CODE}"
    assert coordinator.delivered_outgoing[0]["contents"] == "Text TESTOUT002"


async def test_reapply_drops_a_cleared_text_on_every_list(hass):
    entry = await _setup_account(hass)
    coordinator = entry.runtime_data.coordinator
    coordinator.delivered_outgoing = [{"barcode": "TESTOUT002", "contents": "Old"}]
    coordinator.outgoing = [{"barcode": "TESTOUT001", "contents": "Old"}]

    with _NoRequests():
        coordinator.async_reapply_contents()

    assert coordinator.outgoing[0]["contents"] is None
    assert coordinator.delivered_outgoing[0]["contents"] is None


async def test_a_response_with_another_barcode_keeps_the_text_after_reapply(hass):
    entry = await _setup(hass, [HUB_CODE])
    coordinator = entry.runtime_data.coordinator
    _store(entry).async_set(HUB_CODE, "Running shoes")
    with patch(HUB_GET, new=AsyncMock(return_value=parcel(code=OTHER_HUB_CODE))):
        await coordinator.async_refresh()
    assert coordinator.data[0]["barcode"] == OTHER_HUB_CODE

    with _NoRequests():
        coordinator.async_reapply_contents()

    assert coordinator.data[0]["contents"] == "Running shoes"


async def test_a_barcode_less_parcel_keeps_its_text_after_reapply_and_a_poll(hass):
    entry = await _setup(hass, [HUB_CODE])
    coordinator = entry.runtime_data.coordinator
    body = parcel(code=HUB_CODE)
    del body["barcode"]
    _store(entry).async_set(HUB_CODE, "Running shoes")
    with patch(HUB_GET, new=AsyncMock(return_value=body)):
        await coordinator.async_refresh()
        assert coordinator.data[0]["contents"] == "Running shoes"
        coordinator.async_reapply_contents()
        assert coordinator.data[0]["contents"] == "Running shoes"
        await coordinator.async_refresh()
    assert coordinator.data[0]["contents"] == "Running shoes"


async def test_a_parcel_that_is_not_in_the_code_map_falls_back_to_its_barcode(hass):
    entry = await _setup(hass, [HUB_CODE])
    coordinator = entry.runtime_data.coordinator
    _store(entry).async_set("TESTLATE001", "Running shoes")
    coordinator.data = [*coordinator.data, {"barcode": "TESTLATE001", "contents": None}]

    coordinator.async_reapply_contents()

    assert coordinator.data[-1]["contents"] == "Running shoes"


async def test_two_entries_listing_the_code_are_both_reapplied_without_a_poll(hass):
    home = await _setup_account(hass, "home")
    work = await _setup_account(hass, "work")
    listeners = [_listeners(home), _listeners(work)]

    await _call_quietly(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: ACCOUNT_ACTIVE_CODE, "contents": "Running shoes"},
    )

    assert _contents(home, ACCOUNT_ACTIVE_CODE) == "Running shoes"
    assert _contents(work, ACCOUNT_ACTIVE_CODE) == "Running shoes"
    assert [item.call_count for item in listeners] == [1, 1]


async def test_a_contents_change_fires_no_event_and_no_poll(hass):
    entry = await _setup(hass, [HUB_CODE])
    events = []
    for name in ("status_changed", "registered", "delivered"):
        hass.bus.async_listen(f"dao_parcel_{name}", events.append)

    await _call_quietly(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: HUB_CODE, "contents": "Running shoes"},
    )

    assert events == []
    assert _contents(entry, HUB_CODE) == "Running shoes"

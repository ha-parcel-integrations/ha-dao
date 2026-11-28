"""Tests for the contents action, the track_parcel field and the store lifecycle."""

from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.dao.account.coordinator import DAOCoordinator
from custom_components.dao.const import (
    CONF_ACCOUNT_SUBJECT,
    CONF_BARCODE,
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    CONF_PARCELS,
    CONF_REFRESH_TOKEN,
    CONF_SOURCE,
    CONF_TRACKING_CODE,
    DOMAIN,
    SOURCE_TRACKING,
)
from custom_components.dao.services import async_setup_services
from custom_components.dao.tracking import coordinator as module
from custom_components.dao.tracking.coordinator import DAOTrackingCoordinator

from .account.payloads import (
    SECOND_CODE as ACCOUNT_DELIVERED_CODE,
    TRACKING_ID as ACCOUNT_ACTIVE_CODE,
    delivered_sample,
    in_transit_sample,
    outgoing_sample,
)
from .tracking.payloads import parcel

HUB_CODE = "TESTHUBCODE001"
OTHER_HUB_CODE = "TESTHUBCODE002"
HUB_GET = "custom_components.dao.tracking.api.DAOTrackingApiClient.async_get_parcel"
CLIENT = "custom_components.dao.api.DAOApiClient"
UNTRACKED = "TESTBARCODE999"
STORE_KEY = f"{DOMAIN}.contents.%s"


def _hub_payload(code):
    return parcel(code=code)


def _account_parcels():
    return [
        in_transit_sample(ACCOUNT_ACTIVE_CODE),
        delivered_sample(ACCOUNT_DELIVERED_CODE),
    ]


async def _setup(hass, codes=None):
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="DAO (tracking codes)",
        unique_id=SOURCE_TRACKING,
        data={CONF_SOURCE: SOURCE_TRACKING},
        options={CONF_PARCELS: [{CONF_BARCODE: code} for code in codes or []]},
    )
    entry.add_to_hass(hass)
    with patch(HUB_GET, new=AsyncMock(side_effect=_hub_payload)):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def _setup_account(hass, subject="subject-1") -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=subject,
        unique_id=subject,
        data={CONF_REFRESH_TOKEN: "rt-0", CONF_ACCOUNT_SUBJECT: subject},
        # The sample parcels carry fixed old dates; keep the delivered one listed.
        options={
            CONF_DELIVERED_FILTER_TYPE: "parcels",
            CONF_DELIVERED_FILTER_AMOUNT: 100,
        },
    )
    entry.add_to_hass(hass)
    with (
        patch(f"{CLIENT}.async_refresh", new=AsyncMock(return_value=None)),
        patch(
            f"{CLIENT}.async_get_parcels",
            new=AsyncMock(return_value=_account_parcels()),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


@contextmanager
def _polls():
    with (
        patch(HUB_GET, new=AsyncMock(side_effect=_hub_payload)),
        patch(f"{CLIENT}.async_refresh", new=AsyncMock(return_value=None)),
        patch(
            f"{CLIENT}.async_get_parcels",
            new=AsyncMock(return_value=_account_parcels()),
        ),
    ):
        yield


async def _call(hass, service: str, data: dict) -> None:
    with _polls():
        await hass.services.async_call(DOMAIN, service, data, blocking=True)
        await hass.async_block_till_done()
        # A refresh requested inside the debouncer's cooldown runs after it.
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=30))
        await hass.async_block_till_done()


def _contents(entry, code):
    coordinator = entry.runtime_data.coordinator
    parcels = {p["barcode"]: p for p in coordinator.data + coordinator.delivered}
    return parcels[code]["contents"]


def _store(entry):
    return entry.runtime_data.coordinator.contents_store


async def test_a_parcel_has_no_contents_without_a_stored_value(hass):
    entry = await _setup(hass, [HUB_CODE])
    assert _contents(entry, HUB_CODE) is None


async def test_update_contents_sets_replaces_and_clears(hass):
    entry = await _setup(hass, [HUB_CODE])

    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: HUB_CODE, "contents": " Running  shoes "},
    )
    assert _contents(entry, HUB_CODE) == "Running shoes"

    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: HUB_CODE, "contents": "Winter socks"},
    )
    assert _contents(entry, HUB_CODE) == "Winter socks"

    await _call(
        hass, "update_contents", {CONF_TRACKING_CODE: HUB_CODE, "contents": "  "}
    )
    assert _contents(entry, HUB_CODE) is None


async def test_update_contents_without_text_clears(hass):
    entry = await _setup(hass, [HUB_CODE])
    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: HUB_CODE, "contents": "Running shoes"},
    )

    await _call(hass, "update_contents", {CONF_TRACKING_CODE: HUB_CODE})

    assert _contents(entry, HUB_CODE) is None


async def test_update_contents_normalizes_the_code(hass):
    entry = await _setup(hass, [HUB_CODE])
    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: f" {HUB_CODE.lower()} ", "contents": "Running shoes"},
    )
    assert _store(entry).get(HUB_CODE) == "Running shoes"


async def test_update_contents_works_for_a_code_that_is_not_tracked(hass):
    entry = await _setup(hass, [HUB_CODE])
    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: UNTRACKED, "contents": "Running shoes"},
    )

    assert _store(entry).get(UNTRACKED) == "Running shoes"
    assert entry.options[CONF_PARCELS] == [{CONF_BARCODE: HUB_CODE}]


async def test_update_contents_reapplies_only_when_something_changed(hass):
    await _setup(hass, [HUB_CODE])
    data = {CONF_TRACKING_CODE: HUB_CODE, "contents": "Running shoes"}
    with patch.object(DAOTrackingCoordinator, "async_reapply_contents") as reapply:
        await _call(hass, "update_contents", data)
        assert reapply.call_count == 1
        await _call(hass, "update_contents", data)
        assert reapply.call_count == 1
        await _call(hass, "update_contents", {CONF_TRACKING_CODE: UNTRACKED})
        assert reapply.call_count == 1


async def test_an_unchanged_value_writes_nothing(hass):
    entry = await _setup(hass, [HUB_CODE])
    store = _store(entry)
    with patch.object(store._store, "async_delay_save") as save:
        assert store.async_set(HUB_CODE, "Running shoes") is True
        assert save.call_count == 1
        assert store.async_set(HUB_CODE, " Running shoes ") is False
        assert store.async_set(UNTRACKED, None) is False
        assert save.call_count == 1


async def test_update_contents_rejects_an_empty_code(hass):
    await _setup(hass)
    with pytest.raises(ServiceValidationError):
        await _call(hass, "update_contents", {CONF_TRACKING_CODE: " "})


async def test_update_contents_needs_a_loaded_entry(hass):
    async_setup_services(hass)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "update_contents", {CONF_TRACKING_CODE: HUB_CODE}, blocking=True
        )


async def test_update_contents_ignores_an_entry_that_is_not_loaded(hass):
    entry = await _setup(hass)
    entry.mock_state(hass, ConfigEntryState.SETUP_RETRY)
    with pytest.raises(ServiceValidationError):
        await _call(
            hass,
            "update_contents",
            {CONF_TRACKING_CODE: HUB_CODE, "contents": "Running shoes"},
        )


async def test_track_parcel_stores_contents_for_a_new_code(hass):
    entry = await _setup(hass)
    await _call(
        hass,
        "track_parcel",
        {CONF_TRACKING_CODE: HUB_CODE, "contents": "Running shoes"},
    )

    assert entry.options[CONF_PARCELS] == [{CONF_BARCODE: HUB_CODE}]
    assert _contents(entry, HUB_CODE) == "Running shoes"


async def test_track_parcel_without_contents_is_unchanged(hass):
    entry = await _setup(hass)
    await _call(hass, "track_parcel", {CONF_TRACKING_CODE: HUB_CODE})

    assert _store(entry).get(HUB_CODE) is None
    assert _contents(entry, HUB_CODE) is None


async def test_track_parcel_replaces_and_clears_contents_of_a_tracked_code(hass):
    entry = await _setup(hass, [HUB_CODE])
    track = {CONF_TRACKING_CODE: HUB_CODE}

    await _call(hass, "track_parcel", {**track, "contents": "Running shoes"})
    assert _contents(entry, HUB_CODE) == "Running shoes"

    await _call(hass, "track_parcel", {**track, "contents": "Winter socks"})
    assert _contents(entry, HUB_CODE) == "Winter socks"

    await _call(hass, "track_parcel", {**track, "contents": ""})
    assert _contents(entry, HUB_CODE) is None
    assert entry.options[CONF_PARCELS] == [{CONF_BARCODE: HUB_CODE}]


async def test_track_parcel_reapplies_only_when_the_contents_changed(hass):
    await _setup(hass, [HUB_CODE])
    data = {CONF_TRACKING_CODE: HUB_CODE, "contents": "Running shoes"}
    with patch.object(DAOTrackingCoordinator, "async_reapply_contents") as reapply:
        await _call(hass, "track_parcel", data)
        await _call(hass, "track_parcel", data)
    assert reapply.call_count == 1


async def test_track_parcel_with_contents_needs_a_loaded_entry(hass):
    entry = await _setup(hass)
    entry.mock_state(hass, ConfigEntryState.SETUP_RETRY)
    with pytest.raises(ServiceValidationError):
        await _call(
            hass,
            "track_parcel",
            {CONF_TRACKING_CODE: HUB_CODE, "contents": "Running shoes"},
        )


async def test_untrack_parcel_drops_the_contents(hass):
    entry = await _setup(hass, [HUB_CODE])
    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: HUB_CODE, "contents": "Running shoes"},
    )

    await _call(hass, "untrack_parcel", {CONF_TRACKING_CODE: HUB_CODE})

    assert _store(entry).get(HUB_CODE) is None
    assert entry.options[CONF_PARCELS] == []


async def test_untrack_parcel_skips_an_entry_that_is_not_loaded(hass):
    entry = await _setup(hass, [HUB_CODE])
    entry.mock_state(hass, ConfigEntryState.SETUP_RETRY)

    await _call(hass, "untrack_parcel", {CONF_TRACKING_CODE: HUB_CODE})

    assert entry.options[CONF_PARCELS] == []


async def test_untrack_parcel_while_not_loaded_forgets_the_contents(hass, hass_storage):
    entry = await _setup(hass, [HUB_CODE])
    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: HUB_CODE, "contents": "Running shoes"},
    )
    await _store(entry)._store.async_save(_store(entry)._data_to_save())
    key = STORE_KEY % entry.entry_id
    assert hass_storage[key]["data"]["by_code"] == {HUB_CODE: "Running shoes"}
    entry.mock_state(hass, ConfigEntryState.SETUP_RETRY)

    await _call(hass, "untrack_parcel", {CONF_TRACKING_CODE: HUB_CODE})
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=60))
    await hass.async_block_till_done()

    assert entry.options[CONF_PARCELS] == []
    assert HUB_CODE not in hass_storage[key]["data"]["by_code"]

    entry.mock_state(hass, ConfigEntryState.LOADED)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await _call_track_after_reload(hass, entry)
    assert _contents(entry, HUB_CODE) is None


async def _call_track_after_reload(hass, entry):
    with _polls():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    await _call(hass, "track_parcel", {CONF_TRACKING_CODE: HUB_CODE})


async def test_a_stored_value_survives_a_restart_of_the_entry(hass, hass_storage):
    entry = await _setup(hass, [HUB_CODE])
    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: HUB_CODE, "contents": "Running shoes"},
    )
    await _store(entry)._store.async_save(_store(entry)._data_to_save())

    assert await hass.config_entries.async_unload(entry.entry_id)
    with _polls():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert _contents(entry, HUB_CODE) == "Running shoes"


async def test_an_account_value_survives_a_restart_of_the_entry(hass, hass_storage):
    entry = await _setup_account(hass)
    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: ACCOUNT_ACTIVE_CODE, "contents": "Running shoes"},
    )
    await _store(entry)._store.async_save(_store(entry)._data_to_save())

    assert await hass.config_entries.async_unload(entry.entry_id)
    with _polls():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert _contents(entry, ACCOUNT_ACTIVE_CODE) == "Running shoes"


async def test_an_entry_without_a_store_file_sets_up_and_loads_empty(
    hass, hass_storage
):
    assert not [key for key in hass_storage if key.startswith(f"{DOMAIN}.contents.")]
    entry = await _setup(hass, [HUB_CODE])
    assert entry.state is ConfigEntryState.LOADED
    assert _contents(entry, HUB_CODE) is None


@pytest.mark.parametrize("kind", ["tracking", "account"])
async def test_removing_the_entry_removes_its_store(hass, hass_storage, kind):
    if kind == "tracking":
        entry, code = await _setup(hass, [HUB_CODE]), HUB_CODE
    else:
        entry, code = await _setup_account(hass), ACCOUNT_ACTIVE_CODE
    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: code, "contents": "Running shoes"},
    )
    store = _store(entry)
    await store._store.async_save(store._data_to_save())
    key = STORE_KEY % entry.entry_id
    assert key in hass_storage

    with patch("custom_components.dao.async_revoke", new=AsyncMock(return_value=None)):
        await hass.config_entries.async_remove(entry.entry_id)
        await hass.async_block_till_done()

    assert key not in hass_storage


async def test_a_contents_change_alone_fires_no_event(hass):
    await _setup(hass, [HUB_CODE])
    events = []
    hass.bus.async_listen(f"{DOMAIN}_parcel_status_changed", events.append)
    hass.bus.async_listen(f"{DOMAIN}_parcel_registered", events.append)
    hass.bus.async_listen(f"{DOMAIN}_parcel_delivered", events.append)

    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: HUB_CODE, "contents": "Running shoes"},
    )

    assert events == []


# ---------------------------------------------------------------------------
# overlay on the coordinators
# ---------------------------------------------------------------------------


async def test_user_contents_is_keyed_on_the_requested_code(hass):
    """A payload carrying another number still finds the value stored for the code."""
    entry = await _setup(hass, [HUB_CODE])
    coordinator = entry.runtime_data.coordinator
    coordinator.contents_store.async_set(HUB_CODE, "Running shoes")

    with patch(HUB_GET, new=AsyncMock(return_value=parcel(code=OTHER_HUB_CODE))):
        data = await coordinator._async_update_data()

    assert data[0]["barcode"] == OTHER_HUB_CODE
    assert data[0]["contents"] == "Running shoes"


async def test_user_contents_overlays_the_carrier_value(hass):
    entry = await _setup(hass, [HUB_CODE])
    coordinator = entry.runtime_data.coordinator
    real = module.normalize_tracking_parcel

    def carrier_text(*args, **kwargs):
        result = real(*args, **kwargs)
        result["contents"] = "Carrier text"
        return result

    with (
        patch.object(module, "normalize_tracking_parcel", side_effect=carrier_text),
        patch(HUB_GET, new=AsyncMock(return_value=parcel(code=HUB_CODE))),
    ):
        assert (await coordinator._async_update_data())[0]["contents"] == (
            "Carrier text"
        )
        coordinator.contents_store.async_set(HUB_CODE, "Running shoes")
        assert (await coordinator._async_update_data())[0]["contents"] == (
            "Running shoes"
        )
        coordinator.contents_store.async_set(HUB_CODE, None)
        assert (await coordinator._async_update_data())[0]["contents"] == (
            "Carrier text"
        )


async def test_account_overlay_covers_active_and_delivered(hass):
    account = await _setup_account(hass)
    coordinator = account.runtime_data.coordinator
    assert isinstance(coordinator, DAOCoordinator)
    coordinator.contents_store.async_set(ACCOUNT_ACTIVE_CODE, "Running shoes")
    coordinator.contents_store.async_set(ACCOUNT_DELIVERED_CODE, "Winter socks")

    with _polls():
        active = await coordinator._async_update_data()

    assert active[0]["contents"] == "Running shoes"
    assert coordinator.delivered[0]["contents"] == "Winter socks"


async def test_known_codes_list_every_code_the_entry_holds(hass):
    hub = await _setup(hass, [HUB_CODE])
    account = await _setup_account(hass)

    assert hub.runtime_data.coordinator.known_codes == {HUB_CODE}
    assert account.runtime_data.coordinator.known_codes == {
        ACCOUNT_ACTIVE_CODE,
        ACCOUNT_DELIVERED_CODE,
    }


async def test_account_known_codes_include_outgoing_parcels(hass):
    account = await _setup_account(hass)
    coordinator = account.runtime_data.coordinator
    with patch(
        f"{CLIENT}.async_get_parcels",
        new=AsyncMock(return_value=[in_transit_sample(), outgoing_sample("OUT-1")]),
    ):
        await coordinator._async_update_data()

    assert coordinator.known_codes == {ACCOUNT_ACTIVE_CODE, "OUT-1"}


async def test_account_entries_take_contents_too(hass):
    account = await _setup_account(hass)

    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: ACCOUNT_ACTIVE_CODE, "contents": "Running shoes"},
    )

    assert _contents(account, ACCOUNT_ACTIVE_CODE) == "Running shoes"


# ---------------------------------------------------------------------------
# several entries
# ---------------------------------------------------------------------------


async def test_update_contents_goes_to_the_entry_that_lists_the_code(hass):
    hub = await _setup(hass, [HUB_CODE])
    account = await _setup_account(hass)

    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: HUB_CODE, "contents": "Running shoes"},
    )

    assert _store(hub).get(HUB_CODE) == "Running shoes"
    assert _store(account).get(HUB_CODE) is None


async def test_update_contents_goes_to_every_entry_that_lists_the_code(hass):
    home = await _setup_account(hass, "home")
    work = await _setup_account(hass, "work")

    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: ACCOUNT_ACTIVE_CODE, "contents": "Running shoes"},
    )

    assert _store(home).get(ACCOUNT_ACTIVE_CODE) == "Running shoes"
    assert _store(work).get(ACCOUNT_ACTIVE_CODE) == "Running shoes"


async def test_update_contents_with_several_entries_and_no_match_needs_an_entry(hass):
    hub = await _setup(hass, [HUB_CODE])
    account = await _setup_account(hass)

    with pytest.raises(ServiceValidationError) as error:
        await _call(
            hass,
            "update_contents",
            {CONF_TRACKING_CODE: UNTRACKED, "contents": "Running shoes"},
        )

    assert error.value.translation_key == "update_contents_entry_required"
    assert _store(hub).get(UNTRACKED) is None
    assert _store(account).get(UNTRACKED) is None


async def test_config_entry_id_restricts_and_stores_an_unknown_code(hass):
    hub = await _setup(hass, [HUB_CODE])
    account = await _setup_account(hass)

    await _call(
        hass,
        "update_contents",
        {
            CONF_TRACKING_CODE: UNTRACKED,
            "contents": "Running shoes",
            "config_entry_id": account.entry_id,
        },
    )
    await _call(
        hass,
        "update_contents",
        {
            CONF_TRACKING_CODE: HUB_CODE,
            "contents": "Winter socks",
            "config_entry_id": hub.entry_id,
        },
    )

    assert _store(account).get(UNTRACKED) == "Running shoes"
    assert _store(hub).get(UNTRACKED) is None
    assert _store(hub).get(HUB_CODE) == "Winter socks"
    assert _store(account).get(HUB_CODE) is None


async def test_config_entry_id_must_name_a_loaded_entry(hass):
    await _setup(hass, [HUB_CODE])
    with pytest.raises(ServiceValidationError):
        await _call(
            hass,
            "update_contents",
            {CONF_TRACKING_CODE: HUB_CODE, "config_entry_id": "missing"},
        )


# ---------------------------------------------------------------------------
# service registration
# ---------------------------------------------------------------------------


async def test_an_account_alone_registers_only_update_contents(hass):
    account = await _setup_account(hass)

    assert hass.services.has_service(DOMAIN, "update_contents")
    assert not hass.services.has_service(DOMAIN, "track_parcel")
    assert not hass.services.has_service(DOMAIN, "untrack_parcel")

    assert await hass.config_entries.async_unload(account.entry_id)
    assert not hass.services.has_service(DOMAIN, "update_contents")


async def test_unloading_one_entry_keeps_the_services_the_others_need(hass):
    hub = await _setup(hass, [HUB_CODE])
    account = await _setup_account(hass)
    assert hass.services.has_service(DOMAIN, "track_parcel")

    assert await hass.config_entries.async_unload(hub.entry_id)
    assert hass.services.has_service(DOMAIN, "update_contents")
    assert not hass.services.has_service(DOMAIN, "track_parcel")

    assert await hass.config_entries.async_unload(account.entry_id)
    assert not hass.services.has_service(DOMAIN, "update_contents")


async def test_a_tracking_entry_after_an_account_still_registers_its_services(hass):
    await _setup_account(hass)
    await _setup(hass, [HUB_CODE])

    assert hass.services.has_service(DOMAIN, "track_parcel")
    assert hass.services.has_service(DOMAIN, "untrack_parcel")

"""Tests for DAO sensor property logic."""

from datetime import UTC, datetime
from unittest.mock import MagicMock

from custom_components.dao.const import ParcelStatus
from custom_components.dao.sensor import (
    DAOAwaitingPickupSensor,
    DAODeliveredParcelsSensor,
    DAOEnRouteToPickupPointSensor,
    DAOIncomingParcelsSensor,
    DAOLastUpdateSensor,
    DAOLettersSensor,
    DAONextDeliverySensor,
    DAOOutgoingDeliveredParcelsSensor,
    DAOOutgoingParcelsSensor,
    DAOParcelSensor,
)


def _entry(entry_id: str = "e1") -> MagicMock:
    entry = MagicMock()
    entry.entry_id = entry_id
    return entry


def _coordinator(
    data: list[dict],
    delivered: list[dict] | None = None,
    outgoing: list[dict] | None = None,
    delivered_outgoing: list[dict] | None = None,
) -> MagicMock:
    coordinator = MagicMock()
    coordinator.data = data
    coordinator.delivered = delivered if delivered is not None else []
    coordinator.outgoing = outgoing if outgoing is not None else []
    coordinator.delivered_outgoing = (
        delivered_outgoing if delivered_outgoing is not None else []
    )
    return coordinator


def _parcel(
    barcode: str,
    status: ParcelStatus = ParcelStatus.IN_TRANSIT,
    pickup: bool = False,
    planned_from: str | None = None,
    planned_to: str | None = None,
) -> dict:
    return {
        "carrier": "DAO",
        "barcode": barcode,
        "sender": "Sender",
        "receiver": None,
        "contents": "Running shoes",
        "status": status,
        "pickup": pickup,
        "planned_from": planned_from,
        "planned_to": planned_to,
    }


def test_incoming_counts_and_lists():
    coordinator = _coordinator([_parcel("A"), _parcel("B")])
    sensor = DAOIncomingParcelsSensor(coordinator, _entry(), lambda _: None, set())
    assert sensor.native_value == 2
    assert len(sensor.extra_state_attributes["parcels"]) == 2


def test_parcel_sensor_status_and_attributes():
    parcel = _parcel("A", status=ParcelStatus.OUT_FOR_DELIVERY)
    sensor = DAOParcelSensor(_coordinator([parcel]), _entry(), "A")
    assert sensor.native_value == ParcelStatus.OUT_FOR_DELIVERY
    assert sensor.extra_state_attributes["barcode"] == "A"


def test_parcel_sensor_missing_barcode():
    sensor = DAOParcelSensor(_coordinator([_parcel("A")]), _entry(), "OTHER")
    assert sensor.native_value is None
    assert sensor.extra_state_attributes == {}


def test_next_delivery_picks_earliest():
    coordinator = _coordinator(
        [
            _parcel("A", planned_from="2099-05-02T10:00:00Z"),
            _parcel("B", planned_from="2099-05-01T10:00:00Z"),
        ]
    )
    sensor = DAONextDeliverySensor(coordinator, _entry())
    assert sensor.native_value == datetime(2099, 5, 1, 10, 0, tzinfo=UTC)
    assert sensor.extra_state_attributes["barcode"] == "B"
    assert sensor.extra_state_attributes["contents"] == "Running shoes"


def test_next_delivery_skips_a_window_that_has_ended():
    coordinator = _coordinator(
        [
            _parcel(
                "OLD",
                planned_from="2020-05-01T10:00:00Z",
                planned_to="2020-05-01T23:59:59Z",
            ),
            _parcel("NEW", planned_from="2099-05-01T10:00:00Z"),
        ]
    )
    sensor = DAONextDeliverySensor(coordinator, _entry())
    assert sensor.extra_state_attributes["barcode"] == "NEW"


def test_next_delivery_none_without_moments():
    sensor = DAONextDeliverySensor(_coordinator([_parcel("A")]), _entry())
    assert sensor.native_value is None
    assert sensor.extra_state_attributes == {}


def test_next_delivery_skips_unparseable_moment():
    coordinator = _coordinator(
        [
            _parcel("A", planned_from="not-a-date"),
            _parcel("B", planned_from="2099-05-01T10:00:00Z"),
        ]
    )
    sensor = DAONextDeliverySensor(coordinator, _entry())
    assert sensor.extra_state_attributes["barcode"] == "B"


def test_awaiting_pickup_counts_only_at_pickup_point():
    coordinator = _coordinator(
        [
            _parcel("A", status=ParcelStatus.AT_PICKUP_POINT, pickup=True),
            _parcel("B", status=ParcelStatus.IN_TRANSIT),
        ]
    )
    sensor = DAOAwaitingPickupSensor(coordinator, _entry())
    assert sensor.native_value == 1
    assert sensor.extra_state_attributes["parcels"][0]["barcode"] == "A"


def test_en_route_counts_pickup_bound_parcels_not_yet_there():
    coordinator = _coordinator(
        [
            _parcel("A", status=ParcelStatus.IN_TRANSIT, pickup=True),
            _parcel("B", status=ParcelStatus.AT_PICKUP_POINT, pickup=True),
            _parcel("C", status=ParcelStatus.IN_TRANSIT),
            _parcel("D", status=ParcelStatus.RETURNING, pickup=True),
        ]
    )
    sensor = DAOEnRouteToPickupPointSensor(coordinator, _entry())
    assert sensor.native_value == 1
    assert sensor.extra_state_attributes["parcels"][0]["barcode"] == "A"


def test_delivered_sensor():
    coordinator = _coordinator(
        [], delivered=[_parcel("D", status=ParcelStatus.DELIVERED)]
    )
    sensor = DAODeliveredParcelsSensor(coordinator, _entry())
    assert sensor.native_value == 1
    assert sensor.extra_state_attributes["parcels"][0]["barcode"] == "D"


def test_last_update_sensor():
    coordinator = _coordinator([])
    moment = datetime(2026, 6, 30, 12, 0, tzinfo=UTC)
    coordinator.last_success_time = moment
    sensor = DAOLastUpdateSensor(coordinator, _entry())
    assert sensor.native_value == moment


def test_outgoing_parcels_sensor():
    coordinator = _coordinator([], outgoing=[_parcel("OUT-A")])
    sensor = DAOOutgoingParcelsSensor(coordinator, _entry())
    assert sensor.native_value == 1
    assert sensor.extra_state_attributes["parcels"][0]["barcode"] == "OUT-A"


def test_outgoing_delivered_parcels_sensor():
    coordinator = _coordinator(
        [],
        delivered_outgoing=[_parcel("OUT-D", status=ParcelStatus.DELIVERED)],
    )
    sensor = DAOOutgoingDeliveredParcelsSensor(coordinator, _entry())
    assert sensor.native_value == 1
    assert sensor.extra_state_attributes["parcels"][0]["barcode"] == "OUT-D"


def test_letters_sensor_counts_and_lists():
    coordinator = _coordinator([])
    coordinator.letters = [{"id": "n-2"}, {"id": "n-1"}]
    sensor = DAOLettersSensor(coordinator, _entry())
    assert sensor.unique_id == "e1_letters"
    assert sensor.native_value == 2
    assert sensor.extra_state_attributes == {"letters": coordinator.letters}

"""Sensor platform for the DAO parcel tracker integration."""

from __future__ import annotations

from datetime import datetime
import logging
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import DAOConfigEntry
from .const import DOMAIN, SOURCE_TRACKING, ParcelStatus, entry_source
from .coordinator import DAOAnyCoordinator
from .device import ATTRIBUTION, build_device_info
from .parcels import parse_iso

_LOGGER = logging.getLogger(__name__)

# The DataUpdateCoordinator handles fan-out to all entities; HA's per-entity
# update throttling adds nothing here.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DAOConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up DAO sensor entities from a config entry."""
    # The coordinator is already refreshed by __init__.py before platforms are
    # forwarded, so ConfigEntryNotReady is raised from the entry setup rather
    # than (too late) from this forwarded platform.
    coordinator = entry.runtime_data.coordinator

    current_barcodes: set[str] = {p.get("barcode", "") for p in coordinator.data or []}
    entry_id = entry.entry_id

    # Remove per-parcel sensors from the registry whose barcode is no longer
    # active (e.g. the code was removed, or the parcel was delivered between
    # restarts). Scoped to the sensor domain so it never touches the refresh
    # button or the diagnostic last-update sensor.
    registry = er.async_get(hass)
    # The keyless source is recipient-side only, so it gets no outgoing
    # sensors at all rather than two that would always read 0.
    is_tracking = entry_source(entry) == SOURCE_TRACKING

    non_parcel_unique_ids = {
        f"{entry_id}_incoming_parcels",
        f"{entry_id}_next_delivery",
        f"{entry_id}_en_route_to_pickup_point",
        f"{entry_id}_awaiting_pickup",
        f"{entry_id}_delivered_parcels",
        f"{entry_id}_last_update",
        f"{entry_id}_outgoing_parcels",
        f"{entry_id}_outgoing_delivered_parcels",
        f"{entry_id}_letters",
    }
    for entity_entry in er.async_entries_for_config_entry(registry, entry_id):
        if (
            entity_entry.domain == "sensor"
            and entity_entry.unique_id.startswith(f"{entry_id}_")
            and entity_entry.unique_id not in non_parcel_unique_ids
        ):
            barcode = entity_entry.unique_id[len(f"{entry_id}_") :]
            if barcode not in current_barcodes:
                registry.async_remove(entity_entry.entity_id)

    entities: list[SensorEntity] = [
        DAOIncomingParcelsSensor(
            coordinator, entry, async_add_entities, current_barcodes
        ),
    ]
    entities.extend(
        DAOParcelSensor(coordinator, entry, parcel.get("barcode", ""))
        for parcel in coordinator.data or []
    )
    entities.append(DAONextDeliverySensor(coordinator, entry))
    entities.append(DAOEnRouteToPickupPointSensor(coordinator, entry))
    entities.append(DAOAwaitingPickupSensor(coordinator, entry))
    entities.append(DAODeliveredParcelsSensor(coordinator, entry))
    entities.append(DAOLastUpdateSensor(coordinator, entry))
    if not is_tracking:
        entities.append(DAOOutgoingParcelsSensor(coordinator, entry))
        entities.append(DAOOutgoingDeliveredParcelsSensor(coordinator, entry))
        entities.append(DAOLettersSensor(coordinator, entry))

    async_add_entities(entities)


class DAOIncomingParcelsSensor(CoordinatorEntity[DAOAnyCoordinator], SensorEntity):
    """Summary sensor: count of active (not-yet-delivered) tracked parcels.

    Spawns a per-parcel sensor for each new barcode and removes stale ones
    from the registry (via the registry, not self-removal, to avoid the ghost
    entity race).
    """

    _attr_has_entity_name = True
    _attr_translation_key = "incoming_parcels"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_attribution = ATTRIBUTION
    _unrecorded_attributes = frozenset({"parcels"})

    def __init__(
        self,
        coordinator: DAOAnyCoordinator,
        entry: ConfigEntry,
        async_add_entities: AddEntitiesCallback,
        known_barcodes: set[str] | None = None,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._entry = entry
        self._async_add_entities = async_add_entities
        self._attr_unique_id = f"{entry.entry_id}_incoming_parcels"
        self._attr_device_info = build_device_info(entry)
        self._known_barcodes: set[str] = known_barcodes or set()

    @property
    def native_value(self) -> int:
        """Return the native value of the sensor."""
        return len(self.coordinator.data or [])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the extra state attributes."""
        return {"parcels": self.coordinator.data or []}

    def _handle_coordinator_update(self) -> None:
        current_barcodes: set[str] = {
            p.get("barcode", "") for p in (self.coordinator.data or [])
        }

        new_barcodes = current_barcodes - self._known_barcodes
        if new_barcodes:
            self._async_add_entities(
                DAOParcelSensor(self.coordinator, self._entry, barcode)
                for barcode in new_barcodes
            )

        removed_barcodes = self._known_barcodes - current_barcodes
        if removed_barcodes:
            registry = er.async_get(self.hass)
            for barcode in removed_barcodes:
                entity_id = registry.async_get_entity_id(
                    "sensor", DOMAIN, f"{self._entry.entry_id}_{barcode}"
                )
                if entity_id:
                    registry.async_remove(entity_id)

        self._known_barcodes = current_barcodes
        super()._handle_coordinator_update()


class DAOParcelSensor(CoordinatorEntity[DAOAnyCoordinator], SensorEntity):
    """Per-parcel sensor reporting the status of one tracked DAO parcel."""

    _attr_has_entity_name = True
    _attr_translation_key = "parcel"
    _attr_attribution = ATTRIBUTION
    _unrecorded_attributes = frozenset({"raw", "history"})

    def __init__(
        self, coordinator: DAOAnyCoordinator, entry: ConfigEntry, barcode: str
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._entry = entry
        self._barcode = barcode
        self._attr_unique_id = f"{entry.entry_id}_{barcode}"
        self._attr_translation_placeholders = {"barcode": barcode}
        self._attr_device_info = build_device_info(entry)

    def _get_parcel(self) -> dict[str, Any] | None:
        for parcel in self.coordinator.data or []:
            if parcel.get("barcode") == self._barcode:
                return parcel
        return None

    @property
    def native_value(self) -> str | None:
        """Return the native value of the sensor."""
        parcel = self._get_parcel()
        return parcel.get("status") if parcel else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the extra state attributes."""
        parcel = self._get_parcel()
        return dict(parcel) if parcel else {}


class DAONextDeliverySensor(CoordinatorEntity[DAOAnyCoordinator], SensorEntity):
    """Earliest expected delivery datetime across all active parcels."""

    _attr_has_entity_name = True
    _attr_translation_key = "next_delivery"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_attribution = ATTRIBUTION

    def __init__(self, coordinator: DAOAnyCoordinator, entry: ConfigEntry) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_next_delivery"
        self._attr_device_info = build_device_info(entry)

    def _delivery_moments(self) -> list[tuple[datetime, dict]]:
        result: list[tuple[datetime, dict]] = []
        now = dt_util.utcnow()
        for parcel in self.coordinator.data or []:
            moment = parse_iso(parcel.get("planned_from"))
            if moment is None:
                if parcel.get("planned_from"):
                    _LOGGER.debug(
                        "Could not parse delivery moment: %s", parcel["planned_from"]
                    )
                continue
            if (parse_iso(parcel.get("planned_to")) or moment) < now:
                continue
            result.append((moment, parcel))
        return result

    @property
    def native_value(self) -> datetime | None:
        """Return the native value of the sensor."""
        moments = self._delivery_moments()
        return min(dt for dt, _ in moments) if moments else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the extra state attributes."""
        moments = self._delivery_moments()
        if not moments:
            return {}
        _, earliest = min(moments, key=lambda x: x[0])
        return {
            "barcode": earliest.get("barcode"),
            "sender": earliest.get("sender"),
            "receiver": earliest.get("receiver"),
            "contents": earliest.get("contents"),
        }


class DAOEnRouteToPickupPointSensor(CoordinatorEntity[DAOAnyCoordinator], SensorEntity):
    """Sensor reporting parcels on their way to a daoSHOP but not yet collectable.

    Both sources name the shop before the parcel gets there — the keyless
    route through its own ``pickup`` block, the account route through
    ``delivery.pickupPointId`` (confirmed on a real in-transit parcel, issue
    #17) — so this sensor can never be permanently zero here. Membership is
    the suite's shared rule: ``pickup`` is true and the status is neither
    ``AT_PICKUP_POINT`` nor ``RETURNING``, so it never overlaps
    ``awaiting_pickup``.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "en_route_to_pickup_point"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_attribution = ATTRIBUTION
    _unrecorded_attributes = frozenset({"parcels"})

    def __init__(self, coordinator: DAOAnyCoordinator, entry: ConfigEntry) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_en_route_to_pickup_point"
        self._attr_device_info = build_device_info(entry)

    def _get_en_route_parcels(self) -> list[dict]:
        """Return active parcels headed for a pickup point but not yet there."""
        return [
            p
            for p in (self.coordinator.data or [])
            if p.get("pickup")
            and p.get("status")
            not in (ParcelStatus.AT_PICKUP_POINT, ParcelStatus.RETURNING)
        ]

    @property
    def native_value(self) -> int:
        """Return the number of parcels en route to a pickup point."""
        return len(self._get_en_route_parcels())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return details of each parcel en route to a pickup point."""
        return {"parcels": self._get_en_route_parcels()}


class DAOAwaitingPickupSensor(CoordinatorEntity[DAOAnyCoordinator], SensorEntity):
    """Sensor reporting parcels waiting to be collected at a pickup point.

    DAO's ``STATUS_OK`` reaches this status via an ASSUMED split (see
    ``parcels._warn_assumed_ok_split``) rather than a confirmed raw code, but
    the suite still requires this sensor for any carrier whose mapping can
    reach ``ParcelStatus.AT_PICKUP_POINT`` at all.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "awaiting_pickup"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_attribution = ATTRIBUTION
    _unrecorded_attributes = frozenset({"parcels"})

    def __init__(self, coordinator: DAOAnyCoordinator, entry: ConfigEntry) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_awaiting_pickup"
        self._attr_device_info = build_device_info(entry)

    def _get_pickup_parcels(self) -> list[dict]:
        """Return active parcels waiting for collection at a pickup point."""
        return [
            p
            for p in (self.coordinator.data or [])
            if p.get("status") == ParcelStatus.AT_PICKUP_POINT
        ]

    @property
    def native_value(self) -> int:
        """Return the number of parcels awaiting pickup."""
        return len(self._get_pickup_parcels())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return details of each parcel awaiting pickup."""
        return {"parcels": self._get_pickup_parcels()}


class DAODeliveredParcelsSensor(CoordinatorEntity[DAOAnyCoordinator], SensorEntity):
    """Recently delivered tracked DAO parcels."""

    _attr_has_entity_name = True
    _attr_translation_key = "delivered_parcels"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_attribution = ATTRIBUTION
    _unrecorded_attributes = frozenset({"parcels"})

    def __init__(self, coordinator: DAOAnyCoordinator, entry: ConfigEntry) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_delivered_parcels"
        self._attr_device_info = build_device_info(entry)

    @property
    def native_value(self) -> int:
        """Return the native value of the sensor."""
        return len(self.coordinator.delivered)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the extra state attributes."""
        return {"parcels": self.coordinator.delivered}


class DAOLastUpdateSensor(CoordinatorEntity[DAOAnyCoordinator], SensorEntity):
    """Diagnostic sensor reporting when DAO was last polled successfully."""

    _attr_has_entity_name = True
    _attr_translation_key = "last_update"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_attribution = ATTRIBUTION

    def __init__(self, coordinator: DAOAnyCoordinator, entry: ConfigEntry) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_last_update"
        self._attr_device_info = build_device_info(entry)

    @property
    def native_value(self) -> datetime | None:
        """Return the native value of the sensor."""
        return self.coordinator.last_success_time


class DAOOutgoingParcelsSensor(CoordinatorEntity[DAOAnyCoordinator], SensorEntity):
    """Summary sensor: count of active outgoing (``bound: "OUT"``) parcels."""

    _attr_has_entity_name = True
    _attr_translation_key = "outgoing_parcels"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_attribution = ATTRIBUTION
    _unrecorded_attributes = frozenset({"parcels"})

    def __init__(self, coordinator: DAOAnyCoordinator, entry: ConfigEntry) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_outgoing_parcels"
        self._attr_device_info = build_device_info(entry)

    @property
    def native_value(self) -> int:
        """Return the native value of the sensor."""
        return len(self.coordinator.outgoing)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the extra state attributes."""
        return {"parcels": self.coordinator.outgoing}


class DAOOutgoingDeliveredParcelsSensor(
    CoordinatorEntity[DAOAnyCoordinator], SensorEntity
):
    """Summary sensor: count of delivered outgoing (``bound: "OUT"``) parcels."""

    _attr_has_entity_name = True
    _attr_translation_key = "outgoing_delivered_parcels"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_attribution = ATTRIBUTION
    _unrecorded_attributes = frozenset({"parcels"})

    def __init__(self, coordinator: DAOAnyCoordinator, entry: ConfigEntry) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_outgoing_delivered_parcels"
        self._attr_device_info = build_device_info(entry)

    @property
    def native_value(self) -> int:
        """Return the native value of the sensor."""
        return len(self.coordinator.delivered_outgoing)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the extra state attributes."""
        return {"parcels": self.coordinator.delivered_outgoing}


class DAOLettersSensor(CoordinatorEntity[DAOAnyCoordinator], SensorEntity):
    """Account-only count of DAO's "Post i din postkasse" notices."""

    _attr_has_entity_name = True
    _attr_translation_key = "letters"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_attribution = ATTRIBUTION
    _unrecorded_attributes = frozenset({"letters"})

    def __init__(self, coordinator: DAOAnyCoordinator, entry: ConfigEntry) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_letters"
        self._attr_device_info = build_device_info(entry)

    @property
    def native_value(self) -> int:
        """Return the number of notices DAO currently holds."""
        return len(self.coordinator.letters)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the notices, newest first."""
        return {"letters": self.coordinator.letters}

"""Diagnostics support for the DAO parcel tracker integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import DAOConfigEntry
from .const import entry_source

# Diagnostics are pasted into public issues, so redact anything that
# identifies a person, an address or a specific parcel. Over-redacting is
# cheap; under-redacting leaks a user's home address into a GitHub thread.
TO_REDACT = {
    # canonical fields we publish ourselves
    "barcode",
    "sender",
    "receiver",
    "contents",
    "url",
    # DAO payload fields
    "trackingId",
    "handoverCode",
    "labellessCode",
    "pickupPointId",
    # receiver carries a full postal address alongside its name — the name
    # is already covered by the canonical "receiver" key above, this covers
    # the wire-shape fields underneath it
    "street",
    "houseNumber",
    "zipCode",
    "city",
    "coordinates",
    "latitude",
    "longitude",
    # public tracking-route payload fields. `raw` carries the whole record
    # (the suite's rule — privacy is diagnostics' job, not the normaliser's),
    # and that record names the recipient and their address, so the whole
    # recipient block and every address-shaped key under `pickup` goes. The
    # masked sender goes too: asterisks are not a privacy boundary.
    "recipient",
    "sender_masked",
    # The canonical pickup-point name, and the "name" it is read from inside
    # the raw payload. The canonical ``pickup`` flag deliberately stays
    # readable: it is a boolean, and blanking it would cost the one field
    # that explains why a parcel is at a shop at all — the name is what
    # narrows a diagnostics paste to a neighbourhood, not the flag. "name"
    # is redacted wholesale (it also covers the sender/receiver objects in
    # the account payload), over-redacting on purpose.
    "pickup_point",
    "name",
    "address",
    # The resolved pickup-point object (account route) is camelCase, and
    # `async_redact_data` matches keys **exactly** — a snake_case entry below
    # does not cover its camelCase twin. Reported on issue #17, where a user
    # had to strike `pickupPoint.streetAddress` out by hand before attaching
    # their diagnostics. `id` is the shop's own id: it pinpoints the shop as
    # precisely as `pickupPointId`, which is already redacted, and `distance`
    # /`distanceMinutes` are measured from the user's own address. None of the
    # five is read by this integration, so redacting them costs nothing.
    "streetAddress",
    "id",
    "openingHours",
    "distance",
    "distanceMinutes",
    "postal",
    "postnr",
    "shop_id",
    "dist_barcode",
    "external_tracking",
    "opening_hours",
    # tokens and the account identity used for the unique id
    "access_token",
    "refresh_token",
    "id_token",
    "account_subject",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: DAOConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for the DAO config entry."""
    coordinator = entry.runtime_data.coordinator

    return {
        "source": entry_source(entry),
        "entry_options": async_redact_data(dict(entry.options), TO_REDACT),
        "counts": {
            "incoming_active": len(coordinator.data or []),
            "delivered": len(coordinator.delivered or []),
            "outgoing_active": len(coordinator.outgoing or []),
            "outgoing_delivered": len(coordinator.delivered_outgoing or []),
            "letters": len(coordinator.letters or []),
        },
        "polling": {
            "tier_minutes": coordinator.current_tier_minutes,
            "update_interval_seconds": (
                coordinator.update_interval.total_seconds()
                if coordinator.update_interval
                else None
            ),
            "suspended": coordinator.update_interval is None,
        },
        "incoming": async_redact_data(coordinator.data or [], TO_REDACT),
        "delivered": async_redact_data(coordinator.delivered or [], TO_REDACT),
        "outgoing": async_redact_data(coordinator.outgoing or [], TO_REDACT),
        "outgoing_delivered": async_redact_data(
            coordinator.delivered_outgoing or [], TO_REDACT
        ),
        "letters": async_redact_data(coordinator.letters or [], TO_REDACT),
    }

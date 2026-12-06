"""Mailbox-delivery ("Post i din postkasse") parsing for the account source.

A notice has no barcode, status or history, so it lives apart from
``parcels.py``. No I/O and no Home Assistant objects.
"""

from __future__ import annotations

import logging
from typing import Any

from ..status import NEW_ISSUE_URL

_LOGGER = logging.getLogger(__name__)

_first_sighting_warned = False


def _warn_first_sighting(raw: dict[str, Any]) -> None:
    """Log once, ever, the shape of the first notice seen.

    Only ``shipmentDeliveredAt`` is known; the first real notice settles the
    rest. Keys and the timestamp only, so no address reaches the log.
    """
    global _first_sighting_warned  # noqa: PLW0603 -- one-shot flag must outlive the call; tests reset it
    if _first_sighting_warned:
        return
    _first_sighting_warned = True
    _LOGGER.warning(
        "DAO reported a letter in your mailbox for the first time (keys %s, "
        "shipmentDeliveredAt %r) — please open an issue (%s) and paste this "
        "line so the letter shape can be confirmed.",
        sorted(raw),
        raw.get("shipmentDeliveredAt"),
        NEW_ISSUE_URL,
    )


def _letter_id(raw: dict[str, Any]) -> str | None:
    """Return a stable id: DAO's own when it sends one, else the delivery time."""
    for key in ("id", "messageId", "shipmentMessageId"):
        if raw.get(key) not in (None, ""):
            return str(raw[key])
    delivered_at = raw.get("shipmentDeliveredAt")
    return None if delivered_at in (None, "") else str(delivered_at)


def extract_letters(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Turn DAO's notice list into letters, newest first, deduplicated on id."""
    letters: dict[str, dict[str, Any]] = {}
    for raw in items:
        letter_id = _letter_id(raw)
        if letter_id is None:
            _LOGGER.debug(
                "DAO mailbox notice without an id or delivery time (keys %s)",
                sorted(raw),
            )
            continue
        _warn_first_sighting(raw)
        letters[letter_id] = {
            "id": letter_id,
            "delivered_at": raw.get("shipmentDeliveredAt"),
            "raw": raw,
        }
    return sorted(
        letters.values(),
        key=lambda letter: (str(letter["delivered_at"] or ""), letter["id"]),
        reverse=True,
    )

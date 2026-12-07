"""Mailbox-delivery ("Post i din postkasse") parsing for the account source.

A notice has no barcode, status or history, so it lives apart from
``parcels.py``. No I/O and no Home Assistant objects.
"""

from __future__ import annotations

import logging
from typing import Any

_LOGGER = logging.getLogger(__name__)


def extract_letters(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Turn DAO's notice list into letters, newest first.

    DAO sends no id of its own, so the delivery time is the id.
    """
    letters: dict[str, dict[str, Any]] = {}
    for raw in items:
        delivered_at = raw.get("shipmentDeliveredAt")
        if delivered_at in (None, ""):
            _LOGGER.debug(
                "DAO mailbox notice without a delivery time (keys %s)", sorted(raw)
            )
            continue
        letter_id = str(delivered_at)
        letters[letter_id] = {
            "id": letter_id,
            "delivered_at": delivered_at,
            "raw": raw,
        }
    return sorted(letters.values(), key=lambda letter: letter["id"], reverse=True)

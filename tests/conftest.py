"""pytest configuration for the DAO test suite."""

import sys
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.plugins import hass  # noqa: F401

from custom_components.dao import status
from custom_components.dao.account import client, letters


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Make ``custom_components.dao`` loadable from config-flow / setup tests."""


@pytest.fixture(autouse=True)
def reset_one_shot_warnings():
    """Clear the "already warned this session" set between tests.

    ``status.py``'s flags are module-level (one warning per HA session, not
    per poll), so without this a test's one-shot-warning assertion would
    depend on which test already triggered that status code first.
    """
    status.reset_one_shot_warnings()
    letters._first_sighting_warned = False
    client._mail_shape_warned = False


@pytest.fixture(autouse=True)
def no_mailbox_notices(request):
    """Answer the mailbox-notice call with "none" unless a test says otherwise.

    Most setup tests patch only the parcel list; without this the extra call
    would reach the real network. The client's own tests exercise the method.
    """
    if request.module.__name__.endswith("account.test_api"):
        yield
        return
    with patch(
        "custom_components.dao.account.client.DAOApiClient.async_get_mail_deliveries",
        new=AsyncMock(return_value=[]),
    ):
        yield


if sys.platform == "win32":
    # pytest-homeassistant-custom-component blocks socket *creation*
    # (``disable_socket(allow_unix_socket=True)``) in its per-test setup hook.
    # That is fine on Linux, where asyncio's self-pipe is an AF_UNIX
    # socketpair — but Windows event loops build theirs from AF_INET sockets,
    # so every async test dies with ``SocketBlockedError`` while the event
    # loop fixture is being created. Neutralise the creation block on Windows
    # and keep the network guard as the plugin's connect-time allowlist
    # (``socket_allow_hosts(["127.0.0.1"])``, applied right before the
    # ``disable_socket`` call we swallow here).
    import pytest_socket

    pytest_socket.disable_socket = lambda allow_unix_socket=False: None

    # HA's aiohttp helper hardcodes aiohttp's AsyncResolver, whose aiodns
    # backend refuses the Proactor loop the suite runs on under Windows.
    # Swap in the threaded resolver for the tests — no test resolves DNS.
    from aiohttp.resolver import ThreadedResolver
    import homeassistant.helpers.aiohttp_client as _ha_aiohttp_client

    _ha_aiohttp_client.AsyncResolver = ThreadedResolver

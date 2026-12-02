"""Tests for rejecting event notifications from untrusted sources."""

from http import HTTPStatus
import logging
import socket
from unittest.mock import patch

from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.hikvision_local.notifications import MAX_LOGGED_REJECTED_SOURCES, EventNotificationsView
from tests.conftest import TEST_CONFIG_OUTSIDE_NETWORK
from tests.test_notifications import mock_event_notification

FIELD_DETECTION = "binary_sensor.ds_2cd2386g2_iu00000000aawrj00000000_1_fielddetection"


@pytest.mark.parametrize("init_integration", ["DS-2CD2386G2-IU"], indirect=True)
@pytest.mark.parametrize(
    ("remote", "status", "state"),
    [
        ("192.168.1.50", HTTPStatus.OK, STATE_ON),  # local network
        ("fe80::1", HTTPStatus.OK, STATE_ON),  # link-local IPv6
        ("::ffff:1.0.0.255", HTTPStatus.OK, STATE_ON),  # the configured device, IPv4-mapped
        ("203.0.113.7", HTTPStatus.FORBIDDEN, STATE_OFF),  # the internet
        (None, HTTPStatus.FORBIDDEN, STATE_OFF),
    ],
)
async def test_notification_sources(
    hass: HomeAssistant, init_integration: MockConfigEntry, remote: str | None, status: HTTPStatus, state: str
) -> None:
    """Notifications are accepted from the local network and from configured devices only."""
    response = await EventNotificationsView(hass).post(mock_event_notification("ipc_1_fielddetection", remote=remote))

    assert response.status == status
    assert hass.states.get(FIELD_DETECTION).state == state


@pytest.mark.parametrize("init_integration", ["DS-2CD2386G2-IU"], indirect=True)
async def test_local_address_through_cloud_is_rejected(hass: HomeAssistant, init_integration: MockConfigEntry) -> None:
    """A local address doesn't count for a request that came through Home Assistant Cloud."""
    with patch("custom_components.hikvision_local.notifications.is_cloud_connection", return_value=True):
        response = await EventNotificationsView(hass).post(
            mock_event_notification("ipc_1_fielddetection", remote="192.168.1.50")
        )

    assert response.status == HTTPStatus.FORBIDDEN
    assert hass.states.get(FIELD_DETECTION).state == STATE_OFF


@pytest.mark.parametrize("mock_config_entry", [TEST_CONFIG_OUTSIDE_NETWORK], indirect=True)
@pytest.mark.parametrize("init_integration", ["DS-2CD2386G2-IU"], indirect=True)
@pytest.mark.parametrize(
    ("remote", "status", "state"),
    [("198.51.100.20", HTTPStatus.OK, STATE_ON), ("203.0.113.7", HTTPStatus.FORBIDDEN, STATE_OFF)],
)
async def test_device_outside_network(
    hass: HomeAssistant, init_integration: MockConfigEntry, remote: str, status: HTTPStatus, state: str
) -> None:
    """A device outside the local network is accepted by the address its configured host resolves to."""
    with patch("custom_components.hikvision_local.notifications.socket.gethostbyname", return_value="198.51.100.20"):
        response = await EventNotificationsView(hass).post(
            mock_event_notification("ipc_1_fielddetection", remote=remote)
        )

    assert response.status == status
    assert hass.states.get(FIELD_DETECTION).state == state


@pytest.mark.parametrize("init_integration", ["DS-2CD2386G2-IU"], indirect=True)
async def test_rejected_source_is_logged_once(
    hass: HomeAssistant, init_integration: MockConfigEntry, caplog: pytest.LogCaptureFixture
) -> None:
    """Repeated requests from one rejected source log one warning."""
    view = EventNotificationsView(hass)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="custom_components.hikvision_local.notifications"):
        for remote in ("203.0.113.7", "203.0.113.7", "203.0.113.8"):
            await view.post(mock_event_notification("ipc_1_fielddetection", remote=remote))

    rejected = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Rejected event notification")]
    assert len(rejected) == 2
    assert "203.0.113.7" in rejected[0]
    assert "alert stream" in rejected[0]


@pytest.mark.parametrize("init_integration", ["DS-2CD2386G2-IU"], indirect=True)
async def test_mapped_local_address_is_accepted(hass: HomeAssistant, init_integration: MockConfigEntry) -> None:
    """A local IPv4 address seen as IPv4-mapped IPv6 is on the local network."""
    response = await EventNotificationsView(hass).post(
        mock_event_notification("ipc_1_fielddetection", remote="::ffff:192.168.1.50")
    )

    assert response.status == HTTPStatus.OK


@pytest.mark.parametrize("mock_config_entry", [TEST_CONFIG_OUTSIDE_NETWORK], indirect=True)
@pytest.mark.parametrize("init_integration", ["DS-2CD2386G2-IU"], indirect=True)
async def test_host_lookups_are_cached(hass: HomeAssistant, init_integration: MockConfigEntry) -> None:
    """Requests from untrusted sources don't each look up the configured host, even when it doesn't resolve."""
    view = EventNotificationsView(hass)
    with patch(
        "custom_components.hikvision_local.notifications.socket.gethostbyname", side_effect=socket.gaierror
    ) as lookup:
        for _ in range(3):
            response = await view.post(mock_event_notification("ipc_1_fielddetection", remote="203.0.113.7"))
            assert response.status == HTTPStatus.FORBIDDEN

    assert lookup.call_count == 1


@pytest.mark.parametrize("init_integration", ["DS-2CD2386G2-IU"], indirect=True)
async def test_rejected_sources_logged_are_capped(hass: HomeAssistant, init_integration: MockConfigEntry) -> None:
    """Requests from many addresses don't grow the set of logged sources without limit."""
    view = EventNotificationsView(hass)
    for host in range(MAX_LOGGED_REJECTED_SOURCES + 10):
        await view.post(mock_event_notification("ipc_1_fielddetection", remote=f"203.0.113.{host}"))

    assert len(view.rejected_sources) == MAX_LOGGED_REJECTED_SOURCES

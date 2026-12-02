"""Tests for logging while a device doesn't answer."""

import logging

from homeassistant.core import HomeAssistant
import httpx
import pytest
from pytest_homeassistant.common import MockConfigEntry
import respx

from custom_components.hikvision_local.const import EVENTS_COORDINATOR
from custom_components.hikvision_local.hikvision_device import HikvisionDevice
from custom_components.hikvision_local.isapi import ISAPIClient
from tests.conftest import TEST_HOST
from tests.test_alert_stream import ALERT_STREAM_URL, HEARTBEAT, alert_stream_response

STATUS_URL = f"{TEST_HOST}/ISAPI/System/status"
LOGGER = "custom_components.hikvision_local"


def messages(caplog: pytest.LogCaptureFixture, level: int) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name.startswith(LOGGER) and r.levelno == level]


@respx.mock
async def test_request_logs_unreachable_once(mock_isapi: ISAPIClient, caplog: pytest.LogCaptureFixture) -> None:
    """The first failed connection and the recovery are logged at info level, once each."""
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    respx.get(STATUS_URL).mock(
        side_effect=[
            httpx.ConnectError("All connection attempts failed"),
            httpx.ConnectTimeout("timed out"),
            httpx.Response(200, text="<status/>"),
            httpx.Response(200, text="<status/>"),
        ]
    )
    mock_isapi._session = httpx.AsyncClient()

    for error in (httpx.ConnectError, httpx.ConnectTimeout):
        with pytest.raises(error):
            await mock_isapi.request("GET", "System/status")
    assert mock_isapi.unreachable
    await mock_isapi.request("GET", "System/status")
    await mock_isapi.request("GET", "System/status")

    assert not mock_isapi.unreachable
    assert messages(caplog, logging.INFO) == [
        f"{TEST_HOST} doesn't answer: All connection attempts failed",
        f"{TEST_HOST} answers again",
    ]
    assert not messages(caplog, logging.WARNING)


@respx.mock
async def test_request_bytes_unreachable_is_not_a_warning(
    mock_isapi: ISAPIClient, caplog: pytest.LogCaptureFixture
) -> None:
    """Snapshots requested while the device doesn't answer don't log a warning each."""
    caplog.set_level(logging.INFO, logger=LOGGER)
    url = f"{TEST_HOST}/ISAPI/Streaming/channels/101/picture"
    respx.get(url).mock(side_effect=httpx.ConnectError("All connection attempts failed"))
    mock_isapi._session = httpx.AsyncClient()

    for _ in range(3):
        assert [chunk async for chunk in mock_isapi.request_bytes("GET", url)] == []

    assert messages(caplog, logging.INFO) == [f"{TEST_HOST} doesn't answer: All connection attempts failed"]
    assert not messages(caplog, logging.WARNING)


@respx.mock
async def test_error_response_means_the_device_answers(mock_isapi: ISAPIClient) -> None:
    """A device that answers with an HTTP error is reachable."""
    respx.get(STATUS_URL).respond(status_code=500)
    mock_isapi._session = httpx.AsyncClient()
    mock_isapi.unreachable = True

    with pytest.raises(httpx.HTTPStatusError):
        await mock_isapi.request("GET", "System/status")

    assert not mock_isapi.unreachable


@respx.mock
async def test_read_timeout_doesnt_mark_the_device_unreachable(mock_isapi: ISAPIClient) -> None:
    """A device that accepts the connection but doesn't send a response isn't offline."""
    respx.get(STATUS_URL).mock(side_effect=httpx.ReadTimeout("timed out"))
    mock_isapi._session = httpx.AsyncClient()

    with pytest.raises(httpx.ReadTimeout):
        await mock_isapi.request("GET", "System/status")

    assert not mock_isapi.unreachable


@respx.mock
async def test_alert_stream_tracks_reachability(mock_isapi: ISAPIClient, caplog: pytest.LogCaptureFixture) -> None:
    """The alert stream raises connection errors as before, and counts toward the device's reachability."""
    caplog.set_level(logging.INFO, logger=LOGGER)
    respx.get(ALERT_STREAM_URL).mock(
        side_effect=[httpx.ConnectError("All connection attempts failed"), alert_stream_response(HEARTBEAT)]
    )
    mock_isapi._session = httpx.AsyncClient()

    with pytest.raises(httpx.ConnectError):
        [xml async for xml in mock_isapi.alert_stream()]
    assert mock_isapi.unreachable
    assert len([xml async for xml in mock_isapi.alert_stream()]) == 1

    assert not mock_isapi.unreachable
    assert messages(caplog, logging.INFO) == [
        f"{TEST_HOST} doesn't answer: All connection attempts failed",
        f"{TEST_HOST} answers again",
    ]


@pytest.mark.parametrize("init_integration", ["DS-7608NXI-I2"], indirect=True)
async def test_offline_device_logs_once(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    respx_mock: respx.MockRouter,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An NVR that is offline for several updates logs its outage once, not every failed request."""
    caplog.set_level(logging.INFO, logger=LOGGER)
    coordinator = init_integration.runtime_data.coordinators[EVENTS_COORDINATOR]
    routes = list(respx_mock.routes)
    caplog.clear()

    respx_mock.clear()
    respx_mock.route().mock(side_effect=httpx.ConnectError("All connection attempts failed"))
    await coordinator.async_refresh()
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    respx_mock.clear()
    for route in routes:
        respx_mock.routes.add(route)
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert not messages(caplog, logging.WARNING)
    # The coordinator logs one error when its update fails and one info line when it recovers.
    fetch_errors = [m for m in messages(caplog, logging.ERROR) if m.startswith("Error fetching")]
    assert fetch_errors == [f"Error fetching hikvision_local data: {TEST_HOST} doesn't answer"]
    assert messages(caplog, logging.INFO) == [
        f"{TEST_HOST} doesn't answer: All connection attempts failed",
        f"{TEST_HOST} answers again",
        "Fetching hikvision_local data recovered",
    ]


@pytest.mark.parametrize("init_integration", ["DS-2CD2386G2-IU"], indirect=True)
async def test_only_read_timeouts_are_warnings(
    init_integration: MockConfigEntry, caplog: pytest.LogCaptureFixture
) -> None:
    """A read timeout is still a warning; a connect timeout is logged by the client instead."""
    device: HikvisionDevice = init_integration.runtime_data
    caplog.clear()

    device.handle_exception(httpx.ReadTimeout("timed out"), "holiday mode")
    device.handle_exception(httpx.ConnectTimeout("timed out"), "holiday mode")

    assert messages(caplog, logging.WARNING) == [f"Timeout | {TEST_HOST} | holiday mode | timed out"]

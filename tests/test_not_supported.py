"""Tests for 403 answers: a feature the device doesn't have, or a missing permission."""

import json
import logging
from unittest.mock import patch

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
import httpx
import pytest
from pytest_homeassistant.common import MockConfigEntry
import respx

from custom_components.hikvision_local.const import DOMAIN
from custom_components.hikvision_local.diagnostics import async_get_config_entry_diagnostics
from custom_components.hikvision_local.hikvision_device import HikvisionDevice
from custom_components.hikvision_local.isapi import ISAPIClient, ISAPIForbiddenError, ISAPINotSupportedError
from custom_components.hikvision_local.isapi.isapi import response_status_reason
from tests.conftest import TEST_CONFIG, TEST_HOST, load_fixture, mock_device_endpoints
from tests.test_import_hikvision_next import old_entry

ENDPOINT = "ContentMgmt/InputProxy/channels"
URL = f"{TEST_HOST}/ISAPI/{ENDPOINT}"
LOGGER = "custom_components.hikvision_local"


def response_status(reason: str) -> str:
    return load_fixture("ISAPI/ResponseStatus", reason)


# Device tests log these on every request, unrelated to 403 answers.
AUTH_DETECTION_NOISE = ("Authentication method not detected", "response.headers")


def warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Warnings and errors the integration logged."""
    return [
        r.getMessage()
        for r in caplog.records
        if r.name.startswith(LOGGER)
        and r.levelno >= logging.WARNING
        and not r.getMessage().startswith(AUTH_DETECTION_NOISE)
    ]


def debug_messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name.startswith(LOGGER) and r.levelno == logging.DEBUG]


@respx.mock
@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(403, text=response_status("notSupport")),
        httpx.Response(403, text=response_status("invalidOperation")),
        httpx.Response(403, json={"statusCode": 4, "statusString": "Invalid Operation", "subStatusCode": "notSupport"}),
    ],
    ids=["notSupport", "invalidOperation", "json"],
)
async def test_not_supported_is_not_a_warning(
    mock_isapi: ISAPIClient, caplog: pytest.LogCaptureFixture, response: httpx.Response
) -> None:
    """A 403 for a feature the device doesn't have raises ISAPINotSupportedError and logs no warning."""
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    respx.get(URL).mock(return_value=response)
    mock_isapi._session = httpx.AsyncClient()

    with pytest.raises(ISAPINotSupportedError) as error:
        await mock_isapi.request("GET", ENDPOINT)

    # Callers that handle 403 still catch it.
    assert isinstance(error.value, ISAPIForbiddenError)
    assert not warnings(caplog)
    assert f"Not supported by the device: {URL} ({error.value.reason})" in debug_messages(caplog)


@respx.mock
@pytest.mark.parametrize(
    ("text", "message"),
    [
        (response_status("lowPrivilege"), f"Forbidden request {URL} (lowPrivilege), check user permissions."),
        ("", f"Forbidden request {URL}, check user permissions."),
        ("<html>Forbidden</html>", f"Forbidden request {URL}, check user permissions."),
    ],
    ids=["lowPrivilege", "empty", "html"],
)
async def test_forbidden_is_a_warning(
    mock_isapi: ISAPIClient, caplog: pytest.LogCaptureFixture, text: str, message: str
) -> None:
    """A missing permission, or a 403 that doesn't say why, is still a warning, with the reason if given."""
    respx.get(URL).respond(status_code=403, text=text)
    mock_isapi._session = httpx.AsyncClient()

    with pytest.raises(ISAPIForbiddenError) as error:
        await mock_isapi.request("GET", ENDPOINT)

    assert not isinstance(error.value, ISAPINotSupportedError)
    assert warnings(caplog) == [message]


@pytest.mark.parametrize("init_integration", ["DS-2CD2386G2-IU"], indirect=True)
async def test_expected_feature_not_supported_is_a_warning(
    init_integration: MockConfigEntry, respx_mock: respx.MockRouter, caplog: pytest.LogCaptureFixture
) -> None:
    """A feature the integration found answering "not supported" later, as in polling, is still reported."""
    device: HikvisionDevice = init_integration.runtime_data
    respx_mock.get(URL).respond(status_code=403, text=response_status("notSupport"))
    caplog.clear()

    with pytest.raises(ISAPINotSupportedError) as error:
        await device.request("GET", ENDPOINT)
    device.handle_exception(error.value, "channels")

    assert warnings(caplog) == [f"Not supported | {TEST_HOST} | channels | {error.value}"]


@respx.mock
async def test_not_supported_device_info_in_setup(
    hass: HomeAssistant, mock_isapi: ISAPIClient, caplog: pytest.LogCaptureFixture
) -> None:
    """The setup form doesn't blame permissions for a device that says it doesn't support device info."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    respx.get(f"{TEST_HOST}/ISAPI/System/deviceInfo").respond(status_code=403, text=response_status("notSupport"))

    result = await hass.config_entries.flow.async_configure(result["flow_id"], user_input=TEST_CONFIG)

    assert result.get("errors") == {"base": "unknown"}
    assert warnings(caplog) == [f"Not supported by the device: {TEST_HOST}/ISAPI/System/deviceInfo (notSupport)"]


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (load_fixture("ISAPI/ResponseStatus", "lowPrivilege"), "lowPrivilege"),
        ("\ufeff" + load_fixture("ISAPI/ResponseStatus", "notSupport"), "notSupport"),
        ('\ufeff{"statusCode": 4, "subStatusCode": " notSupport "}', "notSupport"),
        ('{"statusCode": 4, "subStatusCode": "lowPrivilege"}', "lowPrivilege"),
        ("<ResponseStatus><statusCode>4</statusCode></ResponseStatus>", None),
        ('<ResponseStatus><subStatusCode a="1">notSupport</subStatusCode></ResponseStatus>', None),
        ("<ResponseStatus><subStatusCode>", None),
        ("[1, 2]", None),
        ("{not json", None),
        ("Forbidden", None),
        ("", None),
    ],
    ids=[
        "xml",
        "xml-bom",
        "json-bom",
        "json",
        "no-reason",
        "unexpected-shape",
        "truncated",
        "json-list",
        "bad-json",
        "text",
        "empty",
    ],
)
def test_response_status_reason(text: str, reason: str | None) -> None:
    """The reason is read from XML or JSON bodies, and anything unexpected gives None."""
    assert response_status_reason(httpx.Response(403, text=text)) == reason


@pytest.mark.parametrize("init_integration", ["DS-2CD2386G2-IU"], indirect=True)
async def test_diagnostics_record_the_reason(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    respx_mock: respx.MockRouter,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Diagnostics say why an endpoint answered 403, and features the device lacks log no warning."""
    respx_mock.get(URL).respond(status_code=403, text=response_status("notSupport"))
    respx_mock.get(f"{TEST_HOST}/ISAPI/Security/adminAccesses").respond(
        status_code=403, text=response_status("lowPrivilege")
    )
    caplog.clear()

    responses = (await async_get_config_entry_diagnostics(hass, init_integration))["ISAPI"]

    assert responses[ENDPOINT] == {"status_code": 403, "reason": "notSupport"}
    assert responses["Security/adminAccesses"] == {"status_code": 403, "reason": "lowPrivilege"}
    # The recorded responses of other endpoints have no body, so those still warn.
    logged = warnings(caplog)
    assert (
        f"Forbidden request {TEST_HOST}/ISAPI/Security/adminAccesses (lowPrivilege), check user permissions." in logged
    )
    assert not [message for message in logged if f"{URL}," in message or f"{URL} " in message]


@respx.mock
async def test_recorded_reason_is_replayed(mock_isapi: ISAPIClient, tmp_path, monkeypatch) -> None:
    """Device fixtures with a recorded reason answer 403 with it, as the device did."""
    (tmp_path / "tests/fixtures/devices").mkdir(parents=True)
    (tmp_path / "tests/fixtures/devices/Model.json").write_text(
        json.dumps({"data": {"ISAPI": {ENDPOINT: {"status_code": 403, "reason": "notSupport"}}}})
    )
    monkeypatch.chdir(tmp_path)
    mock_device_endpoints("Model")
    mock_isapi._session = httpx.AsyncClient()

    with pytest.raises(ISAPINotSupportedError):
        await mock_isapi.request("GET", ENDPOINT)


@respx.mock
@pytest.mark.parametrize("reason", ["notSupport", "invalidOperation"])
async def test_refused_change_is_a_warning(
    mock_isapi: ISAPIClient, caplog: pytest.LogCaptureFixture, reason: str
) -> None:
    """A change the device refuses is reported, whatever reason it gives."""
    endpoint = "System/IO/outputs/1/trigger"
    respx.put(f"{TEST_HOST}/ISAPI/{endpoint}").respond(status_code=403, text=response_status(reason))
    mock_isapi._session = httpx.AsyncClient()

    with pytest.raises(ISAPIForbiddenError) as error:
        await mock_isapi.request("PUT", endpoint, data="<IOPortData/>")

    assert not isinstance(error.value, ISAPINotSupportedError)
    assert warnings(caplog) == [f"Forbidden request {TEST_HOST}/ISAPI/{endpoint} ({reason}), check user permissions."]


@patch("custom_components.hikvision_local.isapi.ISAPIClient.get_device_info")
async def test_not_supported_device_info_in_import(
    get_device_info_mock, hass: HomeAssistant, mock_isapi: ISAPIClient
) -> None:
    """Setting up from a hikvision_next entry doesn't blame permissions for a not-supported answer either."""
    entry = old_entry(hass)
    request = httpx.Request("GET", f"{TEST_HOST}/ISAPI/System/deviceInfo")
    response = httpx.Response(403, text=response_status("notSupport"), request=request)
    get_device_info_mock.side_effect = ISAPINotSupportedError(
        httpx.HTTPStatusError("403", request=request, response=response)
    )

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "import_hikvision_next"}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"entry_id": entry.entry_id})

    assert result["errors"] == {"base": "unknown"}

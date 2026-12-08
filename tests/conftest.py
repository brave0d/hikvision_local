"""Fixtures for testing."""

import json

from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import slugify
import httpx
import pytest
from pytest_homeassistant.common import MockConfigEntry
import respx
import xmltodict

from custom_components.hikvision_local.const import (
    CONF_ALARM_SERVER_HOST,
    CONF_ALERT_STREAM,
    CONF_EVENT_HOLD,
    CONF_SET_ALARM_SERVER,
    DEFAULT_EVENT_HOLD,
    DOMAIN,
    RTSP_PORT_FORCED,
)
from custom_components.hikvision_local.isapi import ISAPIClient

TEST_HOST_IP = "1.0.0.255"
TEST_HOST = f"http://{TEST_HOST_IP}"
DIGEST_CHALLENGE = 'Digest realm="testrealm", qop="auth", nonce="dcd98b7102dd2f0e8b11d0f600bfb0c093", opaque="799d5"'
TEST_CLIENT = {CONF_HOST: TEST_HOST, CONF_USERNAME: "u1", CONF_PASSWORD: "***"}

TEST_CONFIG = {
    **TEST_CLIENT,
    CONF_VERIFY_SSL: True,
    CONF_SET_ALARM_SERVER: False,
    CONF_ALARM_SERVER_HOST: "",
    CONF_ALERT_STREAM: False,
    CONF_EVENT_HOLD: DEFAULT_EVENT_HOLD,
}
TEST_CONFIG_WITH_ALARM_SERVER = {
    **TEST_CLIENT,
    CONF_VERIFY_SSL: True,
    CONF_SET_ALARM_SERVER: True,
    CONF_ALARM_SERVER_HOST: "http://1.0.0.11:8123",
}
TEST_CONFIG_OUTSIDE_NETWORK = {
    **TEST_CONFIG,
    CONF_HOST: "https://address.domain",
    RTSP_PORT_FORCED: 5151,
}


@pytest.fixture
def respx_mock():
    """Mock httpx requests.

    Replaces the fixture of respx's pytest plugin, which is disabled in pyproject.toml so that Home
    Assistant 2026.11 can alias httpx to httpx2 before respx imports it.
    """
    with respx.mock:
        yield respx.mock


# Home Assistant logs these instead of failing the test, which hid the HA 2026.9 via_device breakage.
FAIL_ON_LOGS = (
    "Error adding entity",
    "Error setting up entity",
    "Entity id already exists",
    "Platform hikvision_local does not generate unique IDs",
    "Detected that custom integration 'hikvision_local'",
    "Detected that integration",
    "Detected code that calls",
)


@pytest.fixture(autouse=True)
def fail_on_home_assistant_reports(caplog):
    """Fail a test when Home Assistant logs an entity error or a deprecation report."""
    yield
    # caplog.records only holds the current phase (teardown here), so read setup and call too.
    records = caplog.get_records("setup") + caplog.get_records("call") + caplog.records
    reports = [r.getMessage() for r in records if r.getMessage().startswith(FAIL_ON_LOGS)]
    assert not reports, "Home Assistant reported:\n" + "\n".join(reports)


def legacy_entity_id(entry: er.RegistryEntry) -> str:
    """Return the entity ID the integration used to force before 2.0, derived from the unique ID."""
    object_id = entry.unique_id.removeprefix(f"{entry.domain}.")
    return f"{entry.domain}.{slugify(object_id.lower())}"


def use_legacy_entity_ids(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    """Rename entities to their pre-2.0 IDs so tests can keep readable, stable IDs.

    Home Assistant generates entity IDs from device and entity names now; test_entity_ids.py
    covers the generated IDs.
    """
    entity_registry = er.async_get(hass)
    for entry in er.async_entries_for_config_entry(entity_registry, config_entry.entry_id):
        legacy = legacy_entity_id(entry)
        if entry.entity_id != legacy:
            entity_registry.async_update_entity(entry.entity_id, new_entity_id=legacy)


@pytest.fixture
def mock_config_entry(request) -> MockConfigEntry:
    """Return the default mocked config entry."""

    config = getattr(request, "param", TEST_CONFIG)
    return MockConfigEntry(domain=DOMAIN, data=config, version=3)


def load_fixture(path, file):
    with open(f"tests/fixtures/{path}/{file}.xml") as f:
        return f.read()


def mock_endpoint(endpoint, file=None, status_code=200):
    """Mock ISAPI endpoint."""

    url = f"{TEST_HOST}/ISAPI/{endpoint}"
    path = f"ISAPI/{endpoint.replace('/', '.')}"
    if not file:
        return respx.get(url).respond(status_code=status_code)
    if endpoint == "System/deviceInfo":
        return respx.get(url).mock(side_effect=challenge_unauthenticated(load_fixture(path, file)))
    return respx.get(url).respond(text=load_fixture(path, file))


def mock_device_endpoints(model, device_url=TEST_HOST):
    """Mock all ISAPI requests used for device initialization."""

    with open(f"tests/fixtures/devices/{model}.json") as f:
        diagnostics = json.load(f)
    for endpoint, data in diagnostics["data"]["ISAPI"].items():
        url = f"{device_url}/ISAPI/{endpoint}"
        if status_code := data.get("status_code"):
            text = ""
            if reason := data.get("reason"):
                # Diagnostics record why a device answered 403, not the whole body.
                text = (
                    "<ResponseStatus><statusCode>4</statusCode><statusString>Invalid Operation</statusString>"
                    f"<subStatusCode>{reason}</subStatusCode></ResponseStatus>"
                )
            respx.get(url).respond(status_code=status_code, text=text)
        elif response := data.get("response"):
            if "format=json" in endpoint:
                respx.get(url).respond(json=response)
            elif endpoint == "System/deviceInfo":
                # The integration detects the authentication method from this endpoint's challenge.
                respx.get(url).mock(side_effect=challenge_unauthenticated(xmltodict.unparse(response)))
            else:
                respx.get(url).respond(text=xmltodict.unparse(response))


def challenge_unauthenticated(text: str, status_code: int = 200):
    """Answer like a device: 401 with a digest challenge without credentials, the response with them."""

    def respond(request: httpx.Request) -> httpx.Response:
        if "authorization" not in request.headers:
            return httpx.Response(401, headers={"WWW-Authenticate": DIGEST_CHALLENGE})
        return httpx.Response(status_code, text=text)

    return respond


@pytest.fixture
def mock_isapi(respx_mock, request):
    """Mock ISAPI instance."""

    device_url = getattr(request, "param", TEST_HOST)
    respx.get(f"{device_url}/ISAPI/System/deviceInfo").respond(
        status_code=401, headers={"WWW-Authenticate": DIGEST_CHALLENGE}
    )
    isapi = ISAPIClient(**TEST_CLIENT)
    return isapi


@pytest.fixture
def mock_isapi_device(respx_mock, request, mock_isapi):
    """Mock all device ISAPI requests."""

    model = request.param
    device_url = TEST_HOST
    if len(request.param) == 2:
        model = request.param[0]
        device_url = request.param[1]
    mock_device_endpoints(model, device_url)
    return mock_isapi


@pytest.fixture
async def init_integration(respx_mock, request, mock_isapi, hass: HomeAssistant, mock_config_entry: MockConfigEntry):
    """
    Mock integration in device context.

    :param request: model or (model, skip_setup)
        model - fixtures/devices subfolder
        skip_setup - default False, if True skips setup of the integration
    """

    model = request.param
    skip_setup = False
    if len(request.param) == 2:
        model = request.param[0]
        skip_setup = request.param[1]

    mock_device_endpoints(model, mock_config_entry.data[CONF_HOST])

    mock_config_entry.add_to_hass(hass)

    if not skip_setup:
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        if not request.node.get_closest_marker("generated_entity_ids"):
            use_legacy_entity_ids(hass, mock_config_entry)
            await hass.async_block_till_done()
        unique_id = None
        if mock_config_entry.state.value == "loaded":
            unique_id = mock_config_entry.runtime_data.device_info.serial_no
        hass.config_entries.async_update_entry(
            mock_config_entry,
            data={**mock_config_entry.data},
            title=model,
            unique_id=unique_id,
        )

    return mock_config_entry


@pytest.fixture
async def init_multi_device_integration(respx_mock, request, mock_isapi, hass: HomeAssistant):

    devices = request.param
    config_entries = []
    for device in devices:
        config_entry = MockConfigEntry(domain=DOMAIN, data=device["config"], version=3)
        model = device["model"]
        mock_device_endpoints(model, device["config"][CONF_HOST])
        config_entry.add_to_hass(hass)

        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        use_legacy_entity_ids(hass, config_entry)
        await hass.async_block_till_done()

        unique_id = None
        if config_entry.state.value == "loaded":
            unique_id = config_entry.runtime_data.device_info.serial_no
        hass.config_entries.async_update_entry(
            config_entry,
            data={**config_entry.data},
            title=model,
            unique_id=unique_id,
        )

        config_entries.append(config_entry)

    return config_entries

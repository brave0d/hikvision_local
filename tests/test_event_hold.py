"""Tests for detection sensors held on by alerts."""

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import InvalidData
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.hikvision_local.const import CONF_EVENT_HOLD, DOMAIN
from custom_components.hikvision_local.notifications import EventNotificationsView
from tests.conftest import TEST_CONFIG, load_fixture
from tests.test_motion_targets import target_entity_ids
from tests.test_notifications import mock_event_notification

ENTITY_ID = "binary_sensor.ds_7608nxi_i0_0p_s0000000000ccrrj00000000wcvu_2_fielddetection"
ALERT = load_fixture("ISAPI/EventNotificationAlert", "nvr_2_fielddetection")
INACTIVE_ALERT = ALERT.replace("<eventState>active</eventState>", "<eventState>inactive</eventState>")


async def send(hass: HomeAssistant, payload: str = ALERT) -> None:
    await EventNotificationsView(hass).post(mock_event_notification(None, payload=payload))
    await hass.async_block_till_done()


async def move(hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def state(hass: HomeAssistant) -> str:
    return hass.states.get(ENTITY_ID).state


@pytest.mark.parametrize("init_integration", ["DS-7608NXI-I2"], indirect=True)
async def test_sensor_turns_off_after_hold(
    hass: HomeAssistant, init_integration: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """A sensor stays on for the hold time after an alert, then turns off."""
    await send(hass)
    await move(hass, freezer, 14)
    assert state(hass) == STATE_ON

    await move(hass, freezer, 2)
    assert state(hass) == STATE_OFF


@pytest.mark.parametrize("init_integration", ["DS-7608NXI-I2"], indirect=True)
async def test_repeated_alerts_keep_sensor_on(
    hass: HomeAssistant, init_integration: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Each alert restarts the hold time, so a continuing detection keeps the sensor on."""
    await send(hass)
    await move(hass, freezer, 10)
    await send(hass)
    await move(hass, freezer, 10)
    assert state(hass) == STATE_ON

    await move(hass, freezer, 6)
    assert state(hass) == STATE_OFF


@pytest.mark.parametrize("init_integration", ["DS-7608NXI-I2"], indirect=True)
async def test_inactive_alert_turns_sensor_off(
    hass: HomeAssistant, init_integration: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """The device reporting the event inactive turns the sensor off at once, and the hold timer ends."""
    await send(hass)
    await send(hass, INACTIVE_ALERT)
    assert state(hass) == STATE_OFF

    await send(hass)
    await move(hass, freezer, 16)
    assert state(hass) == STATE_OFF


@pytest.mark.parametrize("mock_config_entry", [{**TEST_CONFIG, CONF_EVENT_HOLD: 60}], indirect=True)
@pytest.mark.parametrize("init_integration", ["DS-7608NXI-I2"], indirect=True)
async def test_configured_hold_outlasts_polling(
    hass: HomeAssistant, init_integration: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """The sensor isn't polled, so it keeps its state past the polling interval, for the configured hold."""
    await send(hass)
    await move(hass, freezer, 45)
    assert state(hass) == STATE_ON

    await move(hass, freezer, 16)
    assert state(hass) == STATE_OFF


@pytest.mark.parametrize("init_integration", ["DS-7608NXI-I2"], indirect=True)
async def test_unloaded_sensor_stops_receiving_alerts(
    hass: HomeAssistant, init_integration: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Unloading the entry removes the sensors from the device and cancels their hold timers."""
    device = init_integration.runtime_data
    await send(hass)

    sensors = list(device.event_sensors.values())

    assert await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()
    await move(hass, freezer, 16)

    assert device.event_sensors == {}
    assert all(sensor._cancel_hold is None for sensor in sensors)


@pytest.mark.parametrize("init_integration", ["DS-2CD2386G2-IU"], indirect=True)
async def test_person_sensor_turns_off_after_hold(
    hass: HomeAssistant, init_integration: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """The person sensor is held like the motion sensor, and turns off with it."""
    entity_ids = target_entity_ids(hass, init_integration)
    await send(hass, load_fixture("ISAPI/EventNotificationAlert", "vmd_human"))
    assert hass.states.get(entity_ids["human"]).state == STATE_ON

    await move(hass, freezer, 16)
    assert hass.states.get(entity_ids["motion"]).state == STATE_OFF
    assert hass.states.get(entity_ids["human"]).state == STATE_OFF


async def test_hold_out_of_range_is_rejected(hass: HomeAssistant) -> None:
    """The setup form accepts a hold time from 3 to 120 seconds."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})

    with pytest.raises(InvalidData):
        await hass.config_entries.flow.async_configure(result["flow_id"], {**TEST_CONFIG, CONF_EVENT_HOLD: 121})

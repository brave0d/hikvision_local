"""Platform for binary sensor integration."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.binary_sensor import ENTITY_ID_FORMAT, BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import slugify

from . import HikvisionConfigEntry
from .const import CAMERAS_STATUS, EVENTS, EVENTS_COORDINATOR
from .hikvision_device import HikvisionDevice
from .isapi import EventInfo, IPCamera
from .isapi.const import CONNECTION_TYPE_PROXIED, EVENT_IO


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HikvisionConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add binary sensors for hikvision events states."""

    device = entry.runtime_data

    entities = []

    # Video Events
    for camera in device.cameras:
        for event in camera.events_info:
            entities.append(EventBinarySensor(device, camera.id, event))
            # Person and vehicle sensors for motion detection that tells targets apart
            for target in event.targets:
                entities.append(MotionTargetBinarySensor(device, camera.id, event, target))

    # General Events
    for event in device.events_info:
        entities.append(EventBinarySensor(device, 0, event))

    # Connection status of IP cameras connected to NVR
    if device.capabilities.support_channel_status:
        coordinator = device.coordinators.get(EVENTS_COORDINATOR)
        for camera in device.cameras:
            if isinstance(camera, IPCamera) and camera.connection_type == CONNECTION_TYPE_PROXIED:
                entities.append(CameraConnectionBinarySensor(coordinator, camera))

    async_add_entities(entities)


class AlertBinarySensor(BinarySensorEntity):
    """Sensor switched on by the device's alerts.

    It stays on while alerts keep arriving, and turns off when the device reports the event inactive,
    or when no alert arrived for the hold time.
    """

    _attr_has_entity_name = True
    _attr_is_on = False
    _attr_should_poll = False

    def __init__(self, device: HikvisionDevice) -> None:
        """Initialize."""
        self.device = device
        self._cancel_hold: CALLBACK_TYPE | None = None

    async def async_added_to_hass(self) -> None:
        """Receive alerts."""
        await super().async_added_to_hass()
        self.device.event_sensors[self.unique_id] = self

    async def async_will_remove_from_hass(self) -> None:
        """Stop receiving alerts."""
        self._stop_hold()
        if self.device.event_sensors.get(self.unique_id) is self:
            del self.device.event_sensors[self.unique_id]
        await super().async_will_remove_from_hass()

    @callback
    def async_alert(self, active: bool, attributes: dict[str, Any] | None = None) -> None:
        """Turn on for an active alert, or off when the event has ended."""
        self._stop_hold()
        self._attr_is_on = active
        if attributes is not None:
            self._attr_extra_state_attributes = attributes
        if active:
            self._cancel_hold = async_call_later(self.hass, self.device.event_hold, self._hold_expired)
        self.async_write_ha_state()

    @callback
    def _hold_expired(self, _now: datetime) -> None:
        self._cancel_hold = None
        self._attr_is_on = False
        self.async_write_ha_state()

    @callback
    def _stop_hold(self) -> None:
        if self._cancel_hold:
            self._cancel_hold()
            self._cancel_hold = None


class EventBinarySensor(AlertBinarySensor):
    """Event detection sensor."""

    def __init__(self, device: HikvisionDevice, device_id: int, event: EventInfo) -> None:
        """Initialize."""
        super().__init__(device)
        self._attr_unique_id = ENTITY_ID_FORMAT.format(event.unique_id)
        self._attr_translation_key = event.id
        if event.id == EVENT_IO:
            self._attr_translation_placeholders = {"io_port_id": event.io_port_id}
        self._attr_device_class = EVENTS[event.id]["device_class"]
        self._attr_device_info = device.hass_device_info(device_id)
        self._attr_entity_registry_enabled_default = not event.disabled


class CameraConnectionBinarySensor(CoordinatorEntity, BinarySensorEntity):
    """Connection status of an IP camera connected to an NVR."""

    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "connection"

    def __init__(self, coordinator, camera: IPCamera) -> None:
        """Initialize."""
        super().__init__(coordinator)
        device = coordinator.device
        self._attr_unique_id = slugify(f"{device.device_info.serial_no.lower()}_{camera.id}_online")
        self._attr_device_info = device.hass_device_info(camera.id)
        self.camera = camera

    @property
    def _status(self) -> dict[str, Any] | None:
        return (self.coordinator.data or {}).get(CAMERAS_STATUS, {}).get(self.camera.id)

    @property
    def available(self) -> bool:
        """Return True if the NVR reported the camera's status."""
        return super().available and self._status is not None

    @property
    def is_on(self) -> bool | None:
        """Return True if the camera is connected."""
        return status["online"] if (status := self._status) else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the NVR's detection result and the camera's address."""
        return {
            "detect_result": (self._status or {}).get("detect_result"),
            "ip_address": self.camera.ip_addr,
        }


class MotionTargetBinarySensor(AlertBinarySensor):
    """Motion detection of one target (person or vehicle), from the alert's targetType."""

    _attr_device_class = BinarySensorDeviceClass.MOTION

    def __init__(self, device: HikvisionDevice, device_id: int, event: EventInfo, target: str) -> None:
        """Initialize."""
        super().__init__(device)
        self._attr_unique_id = ENTITY_ID_FORMAT.format(f"{event.unique_id}_{target}")
        self._attr_translation_key = f"motion_{target}"
        self._attr_device_info = device.hass_device_info(device_id)
        self._attr_entity_registry_enabled_default = not event.disabled

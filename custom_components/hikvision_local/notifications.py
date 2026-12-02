"""Events listener."""

from __future__ import annotations

import asyncio
from http import HTTPStatus
import ipaddress
import logging
import re
import socket
import time
from urllib.parse import urlparse

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import CONF_HOST, CONTENT_TYPE_TEXT_PLAIN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.entity_registry import async_get
from homeassistant.helpers.network import is_cloud_connection
from homeassistant.util import slugify
from homeassistant.util.network import is_local
import httpx
from requests_toolbelt.multipart import MultipartDecoder

from .const import ALARM_SERVER_PATH, DOMAIN, HIKVISION_EVENT, SIGNAL_ALERT_RECEIVED
from .hikvision_device import HikvisionDevice
from .isapi import AlertInfo, IPCamera, ISAPIClient, ISAPIUnauthorizedError, ISAPIUnsupportedEventError
from .isapi.const import EVENT_IO, EVENT_MOTION, MOTION_TARGETS
from .isapi.isapi import split_targets

_LOGGER = logging.getLogger(__name__)

CONTENT_TYPE = "Content-Type"
CONTENT_TYPE_XML = ("application/xml", "text/xml")
CONTENT_TYPE_IMAGE = "image/jpeg"
MAX_LOGGED_UNSUPPORTED_EVENTS = 50
ALERT_STREAM_RETRY_FIRST = 10
HEARTBEAT_EVENT = "videoloss"
MAX_LOGGED_REJECTED_SOURCES = 100
RESOLVED_HOST_TTL = 300
ALERT_STREAM_RETRY_MAX = 300


def _mimetype(content_type: str | None) -> str:
    """Return the media type of a Content-Type header, without parameters, in lower case."""
    return (content_type or "").split(";")[0].strip().lower()


def _clean_id(value: str | None) -> str:
    """Return a MAC address or serial number in lower case, without separators."""
    return re.sub(r"[^a-z0-9]", "", str(value).lower()) if value else ""


class EventNotificationsView(HomeAssistantView):
    """Event notifications listener."""

    def __init__(self, hass: HomeAssistant):
        """Initialize."""
        self.requires_auth = False
        self.url = ALARM_SERVER_PATH
        self.name = DOMAIN
        self.device: HikvisionDevice
        self.hass = hass
        self.unsupported_events: set[str] = set()
        # Sources already logged as rejected, so repeated requests don't flood the log.
        self.rejected_sources: set[str | None] = set()
        # Addresses of configured hosts, resolved at most once per RESOLVED_HOST_TTL seconds,
        # so requests from untrusted sources don't each start a DNS lookup.
        self.resolved_hosts: dict[str, tuple[float, str | None]] = {}

    async def post(self, request: web.Request):
        """Accept the POST request from NVR or IP Camera."""

        _LOGGER.debug("--- Incoming event notification ---")
        _LOGGER.debug("Source: %s", request.remote)
        if not await self.is_trusted_source(request.remote):
            if request.remote not in self.rejected_sources and len(self.rejected_sources) < MAX_LOGGED_REJECTED_SOURCES:
                self.rejected_sources.add(request.remote)
                _LOGGER.warning(
                    "Rejected event notification from %s, which is neither on the local network nor the address "
                    "of a configured device. For a device outside the local network, turn on reading events "
                    "from the device (alert stream)",
                    request.remote,
                )
            return web.Response(status=HTTPStatus.FORBIDDEN, content_type=CONTENT_TYPE_TEXT_PLAIN)
        try:
            xml = await self.parse_event_request(request)
        except Exception as ex:  # pylint: disable=broad-except
            _LOGGER.warning("Cannot process incoming event %s", ex)
        else:
            if xml:
                await self.handle_alert(xml, remote=request.remote)
            else:
                _LOGGER.debug("Ignoring event notification without content")

        return web.Response(status=HTTPStatus.OK, content_type=CONTENT_TYPE_TEXT_PLAIN)

    async def is_trusted_source(self, remote: str | None) -> bool:
        """Return whether a notification comes from the local network or from a configured device.

        The view can't require authentication, because devices can't send Home Assistant credentials.
        Without this check, anyone who can reach Home Assistant, for example through Home Assistant
        Cloud or a port forward, could send alerts.
        """
        try:
            source = ipaddress.ip_address(remote)
        except TypeError, ValueError:
            return False
        if source.version == 6 and source.ipv4_mapped:
            source = source.ipv4_mapped

        # The same rule as Home Assistant's local-only webhooks.
        if is_local(source) and not is_cloud_connection(self.hass):
            return True

        # A device outside the local network, by the address its configured host resolves to.
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            if entry.disabled_by or not (hostname := urlparse(entry.data.get(CONF_HOST, "")).hostname):
                continue
            if (address := await self.resolve_host(hostname)) and ipaddress.ip_address(address) == source:
                return True
        return False

    async def resolve_host(self, hostname: str) -> str | None:
        """Return the address of a configured host, or None if it doesn't resolve, cached for a while."""
        now = time.monotonic()
        cached = self.resolved_hosts.get(hostname)
        if cached and now - cached[0] < RESOLVED_HOST_TTL:
            return cached[1]
        try:
            address = await self.get_ip(hostname)
            ipaddress.ip_address(address)
        except OSError, ValueError:
            address = None
        self.resolved_hosts[hostname] = (now, address)
        return address

    async def handle_alert(self, xml: str, remote: str | None = None, device: HikvisionDevice | None = None) -> None:
        """Process one alert message: find its device unless given, then update sensors and fire events.

        A device is given for alerts from its alert stream, where the heartbeats (inactive
        videoloss alerts about every 10 seconds) don't count as events for the "Last event" sensor.
        """
        try:
            _LOGGER.debug("alert info: %s", xml)
            # A duration alert can report several ongoing events, one alert each.
            alerts = ISAPIClient.parse_event_notifications(xml)
            self.device = device or await self.get_isapi_device(remote, alerts[0])
            for alert in alerts:
                try:
                    self.update_alert_channel(alert)
                    heartbeat = (
                        device is not None and alert.event_id == HEARTBEAT_EVENT and alert.event_state == "inactive"
                    )
                    if not heartbeat:
                        async_dispatcher_send(
                            self.hass, SIGNAL_ALERT_RECEIVED.format(self.device.entry.entry_id), alert
                        )
                    self.trigger_sensor(alert)
                except Exception as ex:  # pylint: disable=broad-except
                    # One event failing doesn't stop the others in the same alert.
                    _LOGGER.warning("Cannot process incoming %s event %s", alert.event_id, ex)
        except ISAPIUnsupportedEventError as ex:
            if not ex.event_id:
                _LOGGER.warning("Cannot process incoming event without an event type")
            elif ex.event_id not in self.unsupported_events:
                # The endpoint is unauthenticated, so the set of logged types is capped.
                if len(self.unsupported_events) < MAX_LOGGED_UNSUPPORTED_EVENTS:
                    self.unsupported_events.add(ex.event_id)
                _LOGGER.debug("Ignoring %s events, the integration has no entities for them", ex.event_id)
        except Exception as ex:  # pylint: disable=broad-except
            _LOGGER.warning("Cannot process incoming event %s", ex)

    async def get_isapi_device(self, device_ip, alert: AlertInfo) -> HikvisionDevice:
        """Get integration instance for device sending alert."""
        devices: list[HikvisionDevice] = [
            entry.runtime_data
            for entry in self.hass.config_entries.async_entries(DOMAIN)
            if not entry.disabled_by and getattr(entry, "runtime_data", None) is not None
        ]
        if len(devices) == 1:
            return devices[0]

        # Search device by MAC address, ignoring case and separators
        if alert_mac := _clean_id(alert.mac):
            for device in devices:
                if _clean_id(device.device_info.mac_address) == alert_mac:
                    return device

        # Search device by serial number
        if alert_serial := _clean_id(alert.device_serial_no):
            for device in devices:
                if _clean_id(device.device_info.serial_no) == alert_serial:
                    return device

        # Search device by the request's address, or the address in the alert (behind NAT)
        addresses = {device_ip, alert.ip_address} - {None}
        for device in devices:
            if await self.get_ip(urlparse(device.host).hostname) in addresses:
                return device

        instance_identifiers = [f"{device.device_info.mac_address} {device.host}" for device in devices]
        raise ValueError(f"Cannot find ISAPI instance for device {device_ip} in {instance_identifiers}")

    async def get_ip(self, ip_string: str) -> str:
        """Return an IP if either hostname or IP is provided."""

        try:
            ipaddress.ip_address(ip_string)
            return ip_string
        except ValueError:
            # gethostbyname blocks, so it runs in the executor
            resolved_hostname = await self.hass.async_add_executor_job(socket.gethostbyname, ip_string)
            _LOGGER.debug("Resolve host %s resolves to IP %s", ip_string, resolved_hostname)

            return resolved_hostname

    async def parse_event_request(self, request: web.Request) -> str:
        """Extract XML content from multipart request or from simple request."""

        data = await request.read()
        if not data.strip():
            return ""

        content_type_header = (request.headers.get(CONTENT_TYPE) or "").strip()

        _LOGGER.debug("request headers: %s", request.headers)
        xml = None
        mimetype = _mimetype(content_type_header)
        if mimetype in CONTENT_TYPE_XML or (not mimetype and data.lstrip().startswith(b"<")):
            xml = data.decode("utf-8")
        elif mimetype.startswith("multipart/"):
            # "multipart/form-data; boundary=boundary"
            decoder = MultipartDecoder(data, content_type_header)
            for part in decoder.parts:
                headers = {key.decode("ascii").lower(): value.decode("ascii") for key, value in part.headers.items()}
                _LOGGER.debug("part headers: %s", headers)
                part_mimetype = _mimetype(headers.get(CONTENT_TYPE.lower()))
                if part_mimetype in CONTENT_TYPE_XML:
                    xml = part.text
                elif part_mimetype == CONTENT_TYPE_IMAGE:
                    _LOGGER.debug("image found")

        if not xml:
            raise ValueError(f"Unexpected event Content-Type {content_type_header}")
        return xml

    def update_alert_channel(self, alert: AlertInfo) -> AlertInfo:
        """Fix channel id for NVR/DVR alert."""

        if alert.channel_id > 32:
            # channel id above 32 is an IP camera
            # On DVRs that support analog cameras 33 may not be
            # camera 1 but camera 5 for example
            try:
                alert.channel_id = [
                    camera.id
                    for camera in self.device.cameras
                    if isinstance(camera, IPCamera) and camera.input_port == alert.channel_id - 32
                ][0]
            except IndexError:
                alert.channel_id = alert.channel_id - 32
        elif (
            not alert.channel_id
            and alert.event_id != EVENT_IO
            and not self.device.device_info.is_nvr
            and self.device.cameras
            and not any(event.id == alert.event_id for event in self.device.events_info)
        ):
            # Some cameras send video event alerts without a channel ID.
            alert.channel_id = self.device.cameras[0].id

    def trigger_sensor(self, alert: AlertInfo) -> None:
        """Determine entity and set binary sensor state."""

        _LOGGER.debug("Alert: %s", alert)

        if alert.channel_id and alert.event_id != EVENT_IO and not self.device.get_camera_by_id(alert.channel_id):
            # For example a video loss alert from an analog input that is disabled on the DVR.
            _LOGGER.debug("Ignoring %s alert for channel %s without a camera", alert.event_id, alert.channel_id)
            return

        serial_no = self.device.device_info.serial_no.lower()

        device_id_param = f"_{alert.channel_id}" if alert.channel_id != 0 and alert.event_id != EVENT_IO else ""
        io_port_id_param = f"_{alert.io_port_id}" if alert.io_port_id != 0 else ""
        unique_id = f"binary_sensor.{slugify(serial_no)}{device_id_param}{io_port_id_param}_{alert.event_id}"

        _LOGGER.debug("UNIQUE_ID: %s", unique_id)

        entity_registry = async_get(self.hass)
        if entity_registry.async_get_entity_id(Platform.BINARY_SENSOR, DOMAIN, unique_id):
            # The person and vehicle sensors can be enabled without the motion sensor.
            self.trigger_target_sensors(unique_id, alert)
            # A disabled sensor isn't added to Home Assistant, so it isn't listed.
            if sensor := self.device.event_sensors.get(unique_id):
                if alert.event_state == "inactive":
                    # The event has ended, or the device sends a heartbeat (videoloss).
                    sensor.async_alert(False, {})
                    return
                sensor.async_alert(True, {"target_type": alert.target_type} if alert.target_type else {})
                self.fire_hass_event(alert)
            return
        # For example an event the integration didn't find on this channel at setup.
        _LOGGER.debug(
            "No entity for %s alert on channel %s (unique ID %s)", alert.event_id, alert.channel_id, unique_id
        )

    def trigger_target_sensors(self, unique_id: str, alert: AlertInfo) -> None:
        """Set the person and vehicle sensors of a motion alert."""
        if alert.event_id != EVENT_MOTION:
            return
        targets = split_targets(alert.target_type)
        for target in MOTION_TARGETS:
            if not (sensor := self.device.event_sensors.get(f"{unique_id}_{target}")):
                continue
            if alert.event_state == "inactive":
                sensor.async_alert(False)
            elif target in targets:
                sensor.async_alert(True)

    def fire_hass_event(self, alert: AlertInfo):
        """Fire HASS event."""
        camera_name = ""
        if camera := self.device.get_camera_by_id(alert.channel_id):
            camera_name = camera.name

        message = {
            "channel_id": alert.channel_id,
            "io_port_id": alert.io_port_id,
            "camera_name": camera_name,
            "event_id": alert.event_id,
        }
        if alert.detection_target:
            message["detection_target"] = alert.detection_target
            message["region_id"] = alert.region_id
        if len(alert.regions) > 1:
            message["regions"] = [
                {"region_id": region_id, "detection_target": target} for region_id, target in alert.regions
            ]
        if alert.target_type:
            message["target_type"] = alert.target_type

        self.hass.bus.fire(
            HIKVISION_EVENT,
            message,
        )


async def read_alert_stream(hass: HomeAssistant, device: HikvisionDevice) -> None:
    """Keep the device's alert stream open and process its alerts, reconnecting when it ends.

    For devices that can't send notifications to Home Assistant, for example old firmware that
    leaves out the Host header, which Home Assistant's web server rejects.
    """
    handler = EventNotificationsView(hass)
    delay = ALERT_STREAM_RETRY_FIRST
    unavailable = False
    while True:
        received = False
        try:
            async for xml in device.alert_stream():
                if unavailable:
                    _LOGGER.info("Alert stream of %s is available again", device.host)
                    unavailable = False
                received = True
                # Alerts arriving means the credentials work.
                device.unauthorized_since = None
                delay = ALERT_STREAM_RETRY_FIRST
                await handler.handle_alert(xml, device=device)
            error = "closed by the device"
        except ISAPIUnauthorizedError as ex:
            # Reauthentication starts when the device has answered 401 for a while.
            device.handle_exception(ex, "alert stream")
            if any(device.entry.async_get_active_flows(hass, {SOURCE_REAUTH})):
                # Stop instead of locking the device user; a successful reauth reloads the entry.
                return
            error = "unauthorized"
        except httpx.HTTPError as ex:
            error = f"{type(ex).__name__} {ex}".strip()
        if received or unavailable:
            # A stream that delivered alerts reconnects quietly; an outage is logged once.
            _LOGGER.debug("Alert stream of %s ended (%s), retrying in %s s", device.host, error, delay)
        else:
            _LOGGER.warning("Alert stream of %s is unavailable (%s), retrying", device.host, error)
            unavailable = True
        await asyncio.sleep(delay)
        delay = min(delay * 2, ALERT_STREAM_RETRY_MAX)

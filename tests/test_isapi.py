"""Tests for specific ISAPI responses."""

from contextlib import suppress
import json
from unittest.mock import AsyncMock

import httpx
import pytest
import respx
import xmltodict

from custom_components.hikvision_local.const import ALARM_SERVER_PATH
from custom_components.hikvision_local.isapi import EventInfo, ISAPIClient, ISAPIUnsupportedEventError, StorageInfo
from custom_components.hikvision_local.isapi.isapi import _same_address, clean_int, normalize_event_id
from tests.conftest import load_fixture, mock_endpoint


@respx.mock
async def test_storage(mock_isapi):
    isapi = mock_isapi

    mock_endpoint("ContentMgmt/Storage", "hdd1")
    storage_list = await isapi.get_storage_devices()
    assert len(storage_list) == 1
    assert storage_list[0] == StorageInfo(
        id=1,
        name="hdd1",
        type="SATA",
        status="ok",
        capacity=1907729,
        freespace=0,
        property="RW",
        ip="",
    )

    mock_endpoint("ContentMgmt/Storage", "hdd1_nas1")
    storage_list = await isapi.get_storage_devices()
    assert len(storage_list) == 2
    assert storage_list[0].type == "SATA"
    assert storage_list[1].type == "NFS"
    assert storage_list[1].ip != ""

    mock_endpoint("ContentMgmt/Storage", status_code=500)
    with suppress(Exception):
        storage_list = await isapi.get_storage_devices()
        assert len(storage_list) == 0


@respx.mock
async def test_notification_hosts(mock_isapi):
    isapi = mock_isapi

    mock_endpoint("Event/notification/httpHosts", "nvr_single_item")
    host_nvr = await isapi.get_alarm_server()

    mock_endpoint("Event/notification/httpHosts", "ipc_list")
    host_ipc = await isapi.get_alarm_server()

    assert host_nvr == host_ipc


@respx.mock
async def test_update_notification_hosts(mock_isapi):
    isapi = mock_isapi

    def update_side_effect(request, route):
        payload = load_fixture("ISAPI/Event.notification.httpHosts", "set_alarm_server_payload")
        if request.content.decode("utf-8") != payload:
            raise AssertionError("Request content does not match expected payload")
        return httpx.Response(200)

    mock_endpoint("Event/notification/httpHosts", "nvr_single_item")
    url = f"{isapi.host}/ISAPI/Event/notification/httpHosts"
    endpoint = respx.put(url).mock(side_effect=update_side_effect)
    await isapi.set_alarm_server("http://1.0.0.11:8123", ALARM_SERVER_PATH)

    assert endpoint.called


@respx.mock
async def test_update_notification_hosts_from_ipaddress_to_hostname(mock_isapi):
    isapi = mock_isapi

    def update_side_effect(request, route):
        payload = load_fixture("ISAPI/Event.notification.httpHosts", "set_alarm_server_outside_network_payload")
        if request.content.decode("utf-8") != payload:
            raise AssertionError("Request content does not match expected payload")
        return httpx.Response(200)

    mock_endpoint("Event/notification/httpHosts", "nvr_single_item")
    url = f"{isapi.host}/ISAPI/Event/notification/httpHosts"
    endpoint = respx.put(url).mock(side_effect=update_side_effect)
    await isapi.set_alarm_server("https://ha.hostname.domain", ALARM_SERVER_PATH)

    assert endpoint.called


@respx.mock
@pytest.mark.parametrize(
    ("current", "url"),
    [
        ("set_alarm_server_payload", "http://1.0.0.11:8123"),
        ("set_alarm_server_outside_network_payload", "https://ha.hostname.domain"),
    ],
)
async def test_notification_host_already_set_is_not_rewritten(mock_isapi, current, url):
    """A notifications host that already matches, by IP address or hostname and default port, isn't written again."""
    mock_endpoint("Event/notification/httpHosts", current)
    endpoint = respx.put(f"{mock_isapi.host}/ISAPI/Event/notification/httpHosts").respond()

    await mock_isapi.set_alarm_server(url, ALARM_SERVER_PATH)

    assert not endpoint.called


@pytest.mark.parametrize(
    ("value", "expected"), [("1", 1), (3, 3), ("I-1", 1), ("D12", 12), (None, 0), ("", 0), ("abc", 0)]
)
def test_clean_int_reads_alphanumeric_channel_ids(value, expected):
    """Hybrid DVRs report channel IDs like "I-1"; the digits are the channel number."""
    assert clean_int(value) == expected


def test_parse_event_notification_with_alphanumeric_channel_id():
    """Event alerts from hybrid DVRs carry channel IDs like "I-2"."""
    xml = """<EventNotificationAlert version="2.0" xmlns="http://www.isapi.org/ver20/XMLSchema">
    <ipAddress>1.0.0.10</ipAddress>
    <channelID>I-2</channelID>
    <eventType>VMD</eventType>
    <eventState>active</eventState>
    </EventNotificationAlert>"""

    alert = ISAPIClient.parse_event_notification(xml)

    assert alert.channel_id == 2
    assert alert.event_id == "motiondetection"


@pytest.mark.parametrize(
    ("event_type", "expected"),
    [
        ("VMD", "motiondetection"),
        ("VMDHumanVehicle", "motiondetection"),
        ("vmd-1", "motiondetection"),
        ("fielddetection", "fielddetection"),
        ("LineDetection-12", "linedetection"),
        ("IO", "io"),
        ("unknownevent-3", "unknownevent"),
    ],
)
def test_normalize_event_id(event_type, expected):
    """Event types map to event IDs without a channel suffix."""
    assert normalize_event_id(event_type) == expected


def test_parse_event_notification_with_suffixed_event_type():
    """An alert without a channel ID takes the channel from an event type like linedetection-2."""
    xml = """<EventNotificationAlert version="2.0" xmlns="http://www.hikvision.com/ver20/XMLSchema">
    <ipAddress>1.0.0.10</ipAddress>
    <eventType>linedetection-2</eventType>
    <eventState>active</eventState>
    </EventNotificationAlert>"""

    alert = ISAPIClient.parse_event_notification(xml)

    assert alert.event_id == "linedetection"
    assert alert.channel_id == 2


async def test_events_from_suffixed_triggers(mock_isapi):
    """A trigger without a channel ID takes the channel from its suffixed event type or ID."""
    responses = {
        "Event/triggers": {
            "EventNotification": {
                "EventTriggerList": {
                    "EventTrigger": [
                        {"id": "fielddetection-1", "eventType": "fielddetection-1"},
                        {"id": "VMD-2", "eventType": "VMD"},
                    ]
                }
            }
        },
    }
    mock_isapi.request = AsyncMock(side_effect=lambda _, endpoint: responses.get(endpoint, {}))

    events = await mock_isapi.get_supported_events({})

    assert [(event.id, event.channel_id) for event in events] == [("fielddetection", 1), ("motiondetection", 2)]


async def test_analog_inputs_count_only_physical_inputs(mock_isapi):
    """Only video inputs with an input port are counted as analog inputs."""
    mock_isapi.request = AsyncMock(
        return_value={
            "VideoInputChannelList": {
                "VideoInputChannel": [
                    {"id": "1", "inputPort": "1"},
                    {"id": "2", "inputPort": "2"},
                    {"id": "33"},
                ]
            }
        }
    )
    assert await mock_isapi.get_analog_inputs_count() == 2

    mock_isapi.request = AsyncMock(side_effect=httpx.ConnectError("unreachable"))
    assert await mock_isapi.get_analog_inputs_count() == 0


async def test_single_channel_event_fallback(mock_isapi):
    """Test event discovery when a single-channel camera omits Event/triggers."""
    responses = {
        "Event/triggers": {},
        "Event/channels/capabilities": {
            "ChannelEventCapList": {
                "ChannelEventCap": {
                    "eventType": {"@opt": "fielddetection"},
                    "channelID": "1",
                }
            }
        },
        "Event/triggers/fielddetection-1": {
            "EventTrigger": {
                "eventType": "fielddetection",
                "videoInputChannelID": "1",
                "EventTriggerNotificationList": {
                    "EventTriggerNotification": {
                        "notificationMethod": "center",
                    }
                },
            }
        },
    }
    mock_isapi.request = AsyncMock(side_effect=lambda _, endpoint: responses[endpoint])

    events = await mock_isapi.get_supported_events({})

    assert mock_isapi.capabilities.is_multi_channel is False
    assert [(event.id, event.channel_id, event.notifications) for event in events] == [
        ("fielddetection", 1, ["center"])
    ]
    assert [awaited.args[1] for awaited in mock_isapi.request.await_args_list] == [
        "Event/triggers",
        "Event/channels/capabilities",
        "Event/triggers/fielddetection-1",
    ]


async def test_event_fallback_with_scene_change(mock_isapi):
    """Event/triggers failing on a camera with scene change detection still loads its other events.

    Seen on DS-2CD2347G3-LIS2UY/SL and DS-2CD1047G3H-LIU firmware 5.x, which answer Event/triggers
    with 500 deviceError but single triggers normally.
    """
    responses = {
        "Event/triggers": {},
        "Event/triggers/scenechangedetection-1": {
            "EventTrigger": {"eventType": "scenechangedetection", "videoInputChannelID": "1"}
        },
        "Event/channels/capabilities": {
            "ChannelEventCapList": {
                "ChannelEventCap": {"eventType": {"@opt": "fielddetection,scenechangedetection"}, "channelID": "1"}
            }
        },
        "Event/triggers/fielddetection-1": {
            "EventTrigger": {"eventType": "fielddetection", "videoInputChannelID": "1"}
        },
    }
    mock_isapi.request = AsyncMock(side_effect=lambda _, endpoint: responses.get(endpoint, {}))

    events = await mock_isapi.get_supported_events({"SmartCap": {"isSupportSceneChangeDetection": "true"}})

    assert sorted((event.id, event.channel_id) for event in events) == [
        ("fielddetection", 1),
        ("scenechangedetection", 1),
    ]


async def test_event_fallback_uses_device_trigger_names(mock_isapi):
    """For an event type we know by another name, the fallback asks for the device's trigger first, then ours."""
    responses = {
        "Event/triggers": {},
        "Event/channels/capabilities": {
            "ChannelEventCapList": {
                "ChannelEventCap": {"eventType": {"@opt": "VMD,shelterAlarm,tamperDetection"}, "channelID": "1"}
            }
        },
        "Event/triggers/VMD-1": {"EventTrigger": {"eventType": "VMD", "videoInputChannelID": "1"}},
        "Event/triggers/tamperdetection-1": {
            "EventTrigger": {"eventType": "tamperdetection", "videoInputChannelID": "1"}
        },
    }
    mock_isapi.request = AsyncMock(side_effect=lambda _, endpoint: responses.get(endpoint, {}))

    events = await mock_isapi.get_supported_events({})

    assert [(event.id, event.channel_id) for event in events] == [("motiondetection", 1), ("tamperdetection", 1)]
    assert [awaited.args[1] for awaited in mock_isapi.request.await_args_list] == [
        "Event/triggers",
        "Event/channels/capabilities",
        "Event/triggers/VMD-1",
        "Event/triggers/shelterAlarm-1",
        "Event/triggers/tamperdetection-1",
    ]


async def test_event_fallback_ignores_capabilities_without_event_type(mock_isapi):
    """A capability entry without eventType doesn't stop event discovery."""
    responses = {
        "Event/triggers": {},
        "Event/channels/capabilities": {"ChannelEventCapList": {"ChannelEventCap": [{"channelID": "1"}]}},
    }
    mock_isapi.request = AsyncMock(side_effect=lambda _, endpoint: responses.get(endpoint, {}))

    assert await mock_isapi.get_supported_events({}) == []


async def test_camera_streams_skip_incomplete_details(mock_isapi):
    """A stream without channelName is skipped; the other streams still load."""
    responses = {
        "Streaming/channels/101": {"StreamingChannel": {"id": "101", "channelName": "Main", "enabled": "true"}},
        "Streaming/channels/102": {"StreamingChannel": {"id": "102", "enabled": "true"}},
    }
    mock_isapi.request = AsyncMock(side_effect=lambda _, endpoint: responses.get(endpoint, {}))

    streams = await mock_isapi.get_camera_streams(1)

    assert [stream.id for stream in streams] == [101]


async def test_camera_streams_defaults_for_hidden_streams(mock_isapi):
    """Hidden stream details give default main and sub streams only when asked for."""
    mock_isapi.request = AsyncMock(return_value={})

    assert await mock_isapi.get_camera_streams(3) == []
    streams = await mock_isapi.get_camera_streams(3, default_streams=True)
    assert [(stream.id, stream.type_id) for stream in streams] == [(301, 1), (302, 2)]


async def test_camera_streams_no_defaults_when_some_details_exist(mock_isapi):
    """A channel with real details for one stream gets no made-up streams."""
    responses = {
        "Streaming/channels/301": {"StreamingChannel": {"id": "301", "channelName": "Main", "enabled": "true"}}
    }
    mock_isapi.request = AsyncMock(side_effect=lambda _, endpoint: responses.get(endpoint, {}))

    streams = await mock_isapi.get_camera_streams(3, default_streams=True)

    assert [stream.id for stream in streams] == [301]


@respx.mock
async def test_set_supplement_light_keeps_other_settings(mock_isapi):
    """Changing the light sends the current document back with only mode and brightness changed."""
    url = f"{mock_isapi.host}/ISAPI/Image/channels/1/supplementLight"
    respx.get(url).respond(
        text="""<SupplementLight version="2.0" xmlns="http://www.hikvision.com/ver20/XMLSchema">
        <supplementLightMode>colorVuWhiteLight</supplementLightMode>
        <whiteLightBrightness>25</whiteLightBrightness>
        <irLightBrightness>80</irLightBrightness>
        <mixedLightBrightnessRegulatMode>auto</mixedLightBrightnessRegulatMode>
        <EventIntelligenceModeCfg><brightnessRegulatMode>auto</brightnessRegulatMode></EventIntelligenceModeCfg>
        </SupplementLight>"""
    )
    put = respx.put(url).respond(200)

    await mock_isapi.set_supplement_light_state(1, "close", 25)

    sent = xmltodict.parse(put.calls.last.request.content)["SupplementLight"]
    assert sent["supplementLightMode"] == "close"
    assert sent["irLightBrightness"] == "80"
    assert sent["EventIntelligenceModeCfg"] == {"brightnessRegulatMode": "auto"}
    assert sent["@xmlns"] == "http://www.hikvision.com/ver20/XMLSchema"


@respx.mock
async def test_audio_alarm_without_alert_audio_list(mock_isapi):
    """Use audioID on firmware that has no separate alertAudio sound list."""
    isapi = mock_isapi
    url = "http://1.0.0.255/ISAPI/Event/triggers/notifications/AudioAlarm"
    respx.get(f"{url}/capabilities?format=json").respond(
        json={
            "AudioAlarmCap": {
                "audioTypeListCap": [
                    {"audioID": 1, "audioDescription": "Siren"},
                    {"audioID": 2, "audioDescription": "Warning,this is restricted area"},
                ],
                "audioVolume": {"@min": 1, "@max": 10, "@def": 5},
            }
        }
    )
    respx.get(f"{url}?format=json").respond(json={"AudioAlarm": {"audioID": 1, "audioVolume": 5, "alarmTimes": 3}})
    put = respx.put(f"{url}?format=json").respond(json={"statusCode": 1})

    audio_alarm = await isapi.get_audio_alarm()
    assert [sound.name for sound in audio_alarm.capabilities.sounds] == ["Siren", "Warning,this is restricted area"]
    assert audio_alarm.capabilities.volume_max == 10
    assert audio_alarm.capabilities.alarm_times_max == 50
    assert not audio_alarm.capabilities.support_test
    assert audio_alarm.state.sound_id == 1

    state = await isapi.set_audio_alarm_state(sound_id=2)
    assert state.sound_id == 2
    payload = json.loads(put.calls.last.request.content)["AudioAlarm"]
    assert payload == {"audioID": 2, "audioVolume": 5, "alarmTimes": 3}


@respx.mock
async def test_set_audio_alarm_refuses_to_write_unread_settings(mock_isapi):
    """Unreadable settings are never written back as an empty document."""
    url = f"{mock_isapi.host}/ISAPI/Event/triggers/notifications/AudioAlarm?format=json"
    respx.get(url).respond(json={})
    put = respx.put(url).respond(200)

    with pytest.raises(ValueError):
        await mock_isapi.set_audio_alarm_state(volume=50)
    assert not put.called


async def test_events_notify_center_reads_missing_triggers_one_by_one(mock_isapi):
    """Triggers missing from Event/triggers are read on their own."""
    responses = {
        "Event/triggers": {
            "EventTriggerList": {
                "EventTrigger": {
                    "id": "VMD-1",
                    "EventTriggerNotificationList": {"EventTriggerNotification": {"notificationMethod": "record"}},
                }
            }
        },
        "Event/triggers/fielddetection-1": {
            "EventTrigger": {
                "id": "fielddetection-1",
                "EventTriggerNotificationList": {
                    "EventTriggerNotification": [{"notificationMethod": "center"}, {"notificationMethod": "FTP"}]
                },
            }
        },
    }
    mock_isapi.request = AsyncMock(side_effect=lambda _, endpoint: responses.get(endpoint, {}))

    result = await mock_isapi.get_events_notify_center(["VMD-1", "fielddetection-1", "linedetection-1"])

    assert result == {"VMD-1": False, "fielddetection-1": True}


async def test_events_notify_center_skips_unreadable_triggers(mock_isapi):
    """A trigger that can't be read doesn't drop the state of the others."""
    request = httpx.Request("GET", "http://1.0.0.255/ISAPI/Event/triggers/scenechangedetection-1")
    not_found = httpx.HTTPStatusError("404", request=request, response=httpx.Response(404, request=request))

    async def respond(_, endpoint):
        if endpoint == "Event/triggers/scenechangedetection-1":
            raise not_found
        return {
            "EventTriggerList": {
                "EventTrigger": {
                    "id": "VMD-1",
                    "EventTriggerNotificationList": {"EventTriggerNotification": {"notificationMethod": "center"}},
                }
            }
        }

    mock_isapi.request = AsyncMock(side_effect=respond)

    assert await mock_isapi.get_events_notify_center(["VMD-1", "scenechangedetection-1"]) == {"VMD-1": True}


@respx.mock
async def test_event_switch_mutex_maps_vmd_human_vehicle(mock_isapi: ISAPIClient) -> None:
    """A mutex answer naming VMDHumanVehicle is reported as motion detection."""
    respx.post(f"{mock_isapi.host}/ISAPI/System/mutexFunction?format=json").respond(
        text=json.dumps({"MutexFunctionList": [{"mutexFunction": "VMDHumanVehicle", "channelID": [1]}]})
    )
    mock_isapi._session = httpx.AsyncClient()

    issues = await mock_isapi.get_event_switch_mutex(EventInfo(id="fielddetection", channel_id=1, io_port_id=0), 1)

    assert [issue.event_id for issue in issues] == ["motiondetection"]


def test_parse_event_notification_with_several_durations():
    """A duration alert listing several events gives one alert per event."""
    xml = """<EventNotificationAlert version="2.0" xmlns="http://www.isapi.org/ver20/XMLSchema">
    <ipAddress>1.0.0.10</ipAddress>
    <channelID>1</channelID>
    <eventType>duration</eventType>
    <eventState>active</eventState>
    <DurationList>
    <Duration><relationEvent>linedetection</relationEvent><occurrences>1</occurrences></Duration>
    <Duration><relationEvent>fielddetection</relationEvent><occurrences>1</occurrences></Duration>
    </DurationList>
    </EventNotificationAlert>"""

    alerts = ISAPIClient.parse_event_notifications(xml)

    assert [alert.event_id for alert in alerts] == ["linedetection", "fielddetection"]
    assert {alert.channel_id for alert in alerts} == {1}


async def test_notification_host_port_change_is_written(mock_isapi):
    """A notifications host that differs only in the port is written."""
    mock_endpoint("Event/notification/httpHosts", "set_alarm_server_payload")
    endpoint = respx.put(f"{mock_isapi.host}/ISAPI/Event/notification/httpHosts").respond()

    await mock_isapi.set_alarm_server("http://1.0.0.11:8124", ALARM_SERVER_PATH)

    assert endpoint.called


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        ("HA.Example.org", "ha.example.org", True),
        ("2001:db8::1", "2001:0db8:0000:0000:0000:0000:0000:0001", True),
        ("1.0.0.11", "1.0.0.12", False),
        (None, "1.0.0.11", False),
    ],
)
def test_same_address(a, b, same):
    """Addresses compare by value, hostnames without case."""
    assert _same_address(a, b) is same


def test_parse_duration_alert_without_supported_events():
    """A duration alert listing only unsupported events raises the unsupported event error."""
    xml = """<EventNotificationAlert version="2.0" xmlns="http://www.isapi.org/ver20/XMLSchema">
    <channelID>1</channelID>
    <eventType>duration</eventType>
    <DurationList><Duration><relationEvent>unknownevent</relationEvent></Duration></DurationList>
    </EventNotificationAlert>"""

    with pytest.raises(ISAPIUnsupportedEventError) as err:
        ISAPIClient.parse_event_notifications(xml)
    assert err.value.event_id == "unknownevent"


def test_parse_duration_alert_deduplicates_events():
    """Names for one event in a duration list give one alert."""
    xml = """<EventNotificationAlert version="2.0" xmlns="http://www.isapi.org/ver20/XMLSchema">
    <channelID>1</channelID>
    <eventType>duration</eventType>
    <DurationList>
    <Duration><relationEvent>VMD</relationEvent></Duration>
    <Duration><relationEvent>motiondetection</relationEvent></Duration>
    <Duration><relationEvent>linedetection</relationEvent></Duration>
    </DurationList>
    </EventNotificationAlert>"""

    assert [alert.event_id for alert in ISAPIClient.parse_event_notifications(xml)] == [
        "motiondetection",
        "linedetection",
    ]

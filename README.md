# Hikvision Local

<!-- ha-marketplace:exclude-start -->
![GitHub release (latest by date)](https://img.shields.io/github/v/release/brave0d/hikvision_local?style=flat-square) [![hacs_badge](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://github.com/hacs/integration)
<!-- ha-marketplace:exclude-end -->

The Home Assistant integration for Hikvision NVRs and IP cameras. Receives and switches detection of alarm events. Provides video streams.

Hikvision Local continues [hikvision_next](https://github.com/maciej-or/hikvision_next) by Maciej ([@maciej-or](https://github.com/maciej-or)).

## Moving from hikvision_next

Hikvision Local uses its own domain, `hikvision_local`, so it can be installed next to hikvision_next. Things to update when you switch:

- Add your devices under Hikvision Local. While hikvision_next is still installed, `+ Add Integration` offers to import its devices with their address, credentials and notifications host settings. Entity IDs are new.
- Then remove each device from hikvision_next; a repair issue reminds you. hikvision_next resets the device's notifications host when it is removed, so reload Hikvision Local afterwards, or set the notifications host again.
- The Home Assistant event is now `hikvision_local_event` (was `hikvision_next_event`). Update automations that trigger on it.
- Event notifications now go to `/api/hikvision_local` (was `/api/hikvision`). If you set the device's notification host by hand, change its URL. With `Set Notifications Host` checked, the integration updates it for you.
- Actions are now `hikvision_local.reboot`, `hikvision_local.isapi_request` and `hikvision_local.update_snapshot`.

## Features

- Camera entities for main and sub streams
- Real-time Acusense events notifications through binary sensors and HA events (hikvision_local_event)
- Person and Vehicle motion sensors for AcuSense cameras whose motion detection tells humans and vehicles apart
- Switches for Acusense events detection
- "Notify HA" switches that add or remove an event's Notify Surveillance Center action, which sends its alerts to Home Assistant
- Switches for NVR Outputs and PIR sensor
- Holiday mode switch (allows to switch continuous recording with appropriate NVR setup)
- Image entities for the latest snapshots
- Audio alarm settings for cameras with a speaker: alarm sound, volume and how many times it plays, plus a button that plays the alarm once to test it
- Recordings browser: play recordings from the camera's SD card or the NVR's disks in the Home Assistant media browser, with alarm events marked, and each camera's live view next to them
- Two-way audio for cameras with a speaker: talk through the camera from its live view. Turn on the "Two-way audio" preview under Settings > System > Labs. It needs WebRTC (Home Assistant's built-in go2rtc), and the browser allows the microphone only when Home Assistant is opened over HTTPS. Cameras connected to an NVR don't get it: NVRs offer talk only through ISAPI, not on the RTSP stream that Home Assistant uses (checked on a DS-7604NXI).
- PTZ actions: `ptz_move`, `ptz_stop`, and an ONVIF-style `ptz` action for cards such as Advanced Camera Card
- Supplement light (ColorVu white light, IR) as light entities, also for cameras connected to an NVR. Turning the light off sets the camera's supplement light mode to off (`close`) until it's turned on again, so the camera has no light at night meanwhile.
- Connection status of each IP camera connected to an NVR, as a diagnostic binary sensor
- Tracking HDD and NAS status
- Tracking Notifications Host settings for diagnostic purposes
- Remote reboot device
- Basic and digest authentication support

### Supported events

- Motion
- Video Tampering
- Video Loss
- Scene Change
- Intrusion (Field Detection)
- Line Crossing
- Region Entrance
- Region Exiting
- NVR Input Triggers
- PIR
- Person and Vehicle, from AcuSense motion detection

**NOTE**
Events must have the "Notify Surveillance Center" linkage action for Home Assistant to be notified. Otherwise their binary sensors and switches are added as disabled entities. The event's "Notify HA" switch adds that action from Home Assistant and enables them.

### Entities

What a device gets depends on its model, firmware and settings.

| Entity | Where | Notes |
|--------|-------|-------|
| Camera | each camera or NVR channel | Main and sub streams; the sub stream is disabled by default. |
| Image | each camera | Latest snapshot, updated by the snapshot blueprint. |
| Event binary sensors | each camera, and the NVR for its inputs | On while the device reports the event: until it reports the event inactive, or for 15 seconds after its last alert (set "Keep detection sensors on for" when reconfiguring, 3 to 120 seconds). Disabled when the event doesn't notify Home Assistant. |
| Person, Vehicle | AcuSense cameras | Motion of that target. |
| Connection | each IP camera on an NVR | Diagnostic. |
| Detection switches | each camera, and the NVR for its inputs | Turn an event's detection on or off on the device. |
| "Notify HA" switches | each event | Add or remove the event's Notify Surveillance Center action. |
| Alarm output, Holiday mode | NVR | |
| Light | cameras with a supplement light | ColorVu white light or IR, with brightness. |
| Audio alarm | cameras with a speaker | Sound and volume, how many times it plays, and a test button. |
| Storage, Notifications host, Last event | each device | Diagnostic sensors. Last event is disabled by default. |

### Blueprints

#### Take Multiple Snapshots On Detection Event

Creates automation that allows to take snapshots from selected cameras when an event sensor is triggered.

[<img src="https://my.home-assistant.io/badges/blueprint_import.svg">](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https://github.com/brave0d/hikvision_local/blob/main/blueprints/take_pictures_on_motion_detection.yaml)

#### Display Sensor State On Hikvision Video

Creates an automation that allows to display text overlay on a selected video stream with the state of a selected sensor. Refreshes every 15 minutes.

[<img src="https://my.home-assistant.io/badges/blueprint_import.svg">](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https://github.com/brave0d/hikvision_local/blob/main/blueprints/display_sensor_state_on_hikvision_video.yaml)

### Actions

| Action | Target | What it does |
|--------|--------|--------------|
| `hikvision_local.ptz_move` | camera entity | Moves a PTZ camera: `direction` (up, down, left, right, the diagonals, zoom_in, zoom_out) at half speed, or `pan`, `tilt` and `zoom` speeds from -100 to 100. `duration` in milliseconds, 1000 by default; 0 keeps moving until `ptz_stop`. Needs the "Remote: PTZ Control" permission. |
| `hikvision_local.ptz_stop` | camera entity | Stops a PTZ camera. |
| `hikvision_local.ptz` | camera entity | ONVIF-style PTZ with the fields Advanced Camera Card sends: `pan` (LEFT, RIGHT), `tilt` (UP, DOWN), `zoom` (ZOOM_IN, ZOOM_OUT), `speed` 0 to 1, `continuous_duration` in seconds, `move_mode` (ContinuousMove, GotoPreset, Stop) and `preset`. |
| `hikvision_local.update_snapshot` | image entity | Shows a snapshot file (`filename`) in an image entity. Used by the snapshot blueprint. |
| `hikvision_local.reboot` | `config_entry_id` | Reboots the device. Needs the "Remote: Shutdown/Reboot" permission. Also works while the device's setup keeps failing, using its saved address and credentials. |
| `hikvision_local.isapi_request` | `config_entry_id` | Sends a custom ISAPI request (`method`, `path`, `payload`) and returns the response. POST and PUT change the device's settings, so use them with care. |

Example: pan a PTZ camera left for two seconds.

```yaml
action: hikvision_local.ptz_move
target:
  entity_id: camera.garden_main
data:
  direction: left
  duration: 2000
```

## Preview

### IP Camera device view
![IP Camera](/assets/ipcam.jpg "IP Camera device view")

### NVR device view
![NVR](/assets/nvr.jpg "NVR device view")

The scope supported features depends on device model, setup and firmware version.

## Installation

Hikvision Local needs Home Assistant 2026.11 or later.

<!-- ha-marketplace:exclude-start -->
[<img src="https://my.home-assistant.io/badges/hacs_repository.svg">](https://my.home-assistant.io/redirect/hacs_repository/?owner=brave0d&repository=hikvision_local&category=integration)

Press the button above. The Marketplace, under `Settings / Marketplace`, offers to add the repository as a custom repository, then to download `Hikvision Local`. It needs a GitHub connection.

If you installed Hikvision Local with HACS, upgrading Home Assistant to 2026.11 moves it to the Marketplace with your other downloads; it keeps receiving updates.
<!-- ha-marketplace:exclude-end -->

### Set up

1. Integrations with a setup dialog load without a restart. On the `Settings / Devices & Services` page press `+ Add Integration`.
2. Search for `Hikvision Local` and add your Hikvision device using the setup dialog. Repeat both steps for more devices.

Updates appear under `Settings / Updates`.

<!-- ha-marketplace:exclude-start -->
### Manual

1. copy `custom_components/hikvision_local` folder into `config/custom_components`
2. restart Home Assistant
3. on `Settings / Devices & Services` page press `+ Add Integration`
4. search for `Hikvision Local` and add your Hikvision device using config dialog, repeat the last 2 steps for more devices
<!-- ha-marketplace:exclude-end -->

### Removal

1. On the `Settings / Devices & Services` page, open `Hikvision Local`, open the three-dot menu of the device and choose `Delete`. If the integration set the device's Notifications Host, it is reset to `http://0.0.0.0:80/`; otherwise reset it in the device's web interface so the device stops sending events.
2. To remove the integration completely, remove `Hikvision Local` in the Marketplace (or delete `config/custom_components/hikvision_local`) and restart Home Assistant.

## Hikvision device setup checklist

- Network settings
  - enabled ISAPI access
- User Management - create user with permissions:
  - Remote: Parameters Settings
  - Remote: Log Search / Interrogate Working Status
  - Remote: Live View
  - Remote: Two-way Audio (for talking through the camera)
  - Remote: Notify Surveillance Center / Trigger Alarm Output
- Events
  - Notify Surveillance Center (can also be set from Home Assistant with the event's "Notify HA" switch)
  - Regions if needed
  - Arming Schedule
- Storage Schedule Settings - set continuous recording in Holiday mode for desired cameras
- Notifications Host - IP address of Home Assistant instance for event notifications, with the URL `/api/hikvision_local`. Can be set manually or by this integration if checked `Set Notifications Host` checkbox in the configuration dialog. It will be reverted to `http://0.0.0.0:80/` on integration unload.

If events don't arrive:
- Home Assistant shows a repair issue when the device's Notifications Host is unset (`0.0.0.0`) or uses another path, such as `/api/hikvision` from hikvision_next.
- The device's "Last event" diagnostic sensor shows when it last sent an alert, and which one. It is disabled by default: enable it in the device's entity list. If it never changes, the device doesn't reach Home Assistant. Check the address, the port and any firewall between them. The sensor changes with every alert, which can be several times a second, and each change adds an entry to the activity log, so disable it again once events arrive. Devices added with version 2.3.0 or earlier keep it enabled until you disable it.
- If the device can't reach Home Assistant, or Home Assistant rejects its notifications (for example "Missing 'Host' header in request" in the log, from old firmware), turn on "Read events from the device (alert stream)" when reconfiguring the integration. The integration then keeps a connection open to the device and reads its events from `/ISAPI/Event/notification/alertStream`. The notifications host isn't used, so the integration doesn't set it; clear it in the device's web interface if it points at Home Assistant, or events arrive twice.

## Reporting issues

There are a lot of Hikvision devices with different firmwares in the world. In most cases logs are crucial to solve your problem, so please attach them to the report.
Keep in mind that logs include MAC addresses, serial numbers and local IP addresses of your devices. Consider using [pastebin.com](https://pastebin.com) or similar services for sharing logs.

You can also download a `diagnostic output` to provide essential information about your device. It is available on device info page. This redacts all sensitive data and can be provided in the github issue.

Setup log level to `debug` in configuration.yaml

```yaml
logger:
  logs:
    custom_components.hikvision_local: debug
```

Restart Home Assistant

Download logs from `Settings / System / Logs`

## Tested models

Models reported to work. Recorded data from many of them is used in the tests.

### NVR

- Annke N46PCK
- DS-7108NI-Q1/8P
- DS-7604NXI-K1/4P
- DS-7608NI-I2
- DS-7608NI-I2/8P
- DS-7608NXI-I2/8P/S
- DS-7608NXI-K1/8P
- DS-7616NI-E2/16P
- DS-7616NI-I2/16P
- DS-7616NI-K2
- DS-7616NI-Q2
- DS-7616NI-Q2/16P
- DS-7616NXI-I2/16P/S
- DS-7716NI-I4/16P
- DS-7732NI-M4
- ERI-K104-P4

### DVR

- DS-7108HQHI-K1
- HiWatch DVR-108P-G/N
- iDS-7204HUHI-M1/E
- iDS-7204HUHI-M1/FA/A
- iDS-7204HUHI-M1/P
- iDS-7208HQHI-M1(A)/S(C)
- iDS-7208HUHI-M1/S/A

### IP Camera

- Annke C800 (I91BM)
- DS-2CD2047G2-LU/SL
- DS-2CD2047G2H-LIU
- DS-2CD2087G2-LU
- DS-2CD2146G2-ISU
- DS-2CD2155FWD-I
- DS-2CD2346G2-ISU/SL
- DS-2CD2346G2-IU
- DS-2CD2386G2-IU
- DS-2CD2387G2-LSU/SL
- DS-2CD2387G2-LU
- DS-2CD2387G2H-LISU/SL
- DS-2CD2425FWD-IW
- DS-2CD2443G0-IW
- DS-2CD2532F-IWS
- DS-2CD2546G2-IS
- DS-2CD2747G2-LZS
- DS-2CD2785G1-IZS
- DS-2CD2H46G2-IZS (C)
- DS-2CD2T46G2-ISU/SL
- DS-2CD2T86G2-ISU/SL
- DS-2CD2T87G2-L
- DS-2CD2T87G2P-LSU/SL
- DS-2DE4425IW-DE (PTZ)
- DS-2SE4C425MWG-E/26
- DS-2TD1228-2-QA (thermal)

## Credits

Hikvision Local is built on [hikvision_next](https://github.com/maciej-or/hikvision_next) by Maciej ([@maciej-or](https://github.com/maciej-or)) and its contributors. It also includes work from these forks and pull requests, each credited in its commit:

- [@daveinc](https://github.com/daveinc): PTZ control, event states
- [@zyloid](https://github.com/zyloid) (Steve Horne): PTZ control
- [@Wujad3](https://github.com/Wujad3): recordings browser, xmltodict update
- [@lebretr](https://github.com/lebretr): entity IDs generated by Home Assistant
- [@rueczek](https://github.com/rueczek): "Notify HA" switches, camera connection status
- [@depklyon](https://github.com/depklyon): event discovery and matching
- [@danieletorelli](https://github.com/danieletorelli) (Daniele Torelli): alert target types
- [@Herbertmt978](https://github.com/Herbertmt978): event discovery on single-channel cameras
- [@omenSi](https://github.com/omenSi): keeping motion areas
- [@qlikwer](https://github.com/qlikwer): DVR analog inputs
- [@giunatale](https://github.com/giunatale): stills from the stream
- [@tominogino](https://github.com/tominogino): hybrid DVR channel IDs
- [@Ambivert28](https://github.com/Ambivert28): ONVIF channel streams
- [@mrpharderwijk](https://github.com/mrpharderwijk): alarm server sensor fix

## Support

[![Sponsor](https://img.shields.io/badge/Sponsor-brave0d-ea4aaa?logo=githubsponsors&style=flat-square)](https://github.com/sponsors/brave0d)

If Hikvision Local is useful to you, you can [sponsor its development](https://github.com/sponsors/brave0d). To thank the original author of hikvision_next, you can [support Maciej on Ko-fi](https://ko-fi.com/maciejor).

### Sponsors

Thank you to everyone who sponsors this project.

"""Comprehensive unit tests for all hass-control4 audit fixes and enhancements."""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from xml.parsers.expat import ExpatError

import pytest
from pyControl4.error_handling import BadToken, NotFound
from pyControl4.websocket import C4Websocket

from homeassistant.components.alarm_control_panel.const import (
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
)
from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.climate.const import (
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.components.cover import CoverEntityFeature
from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_XY_COLOR,
    ColorMode,
)
from homeassistant.components.media_player import MediaPlayerDeviceClass
from homeassistant.components.media_player.const import (
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_SCAN_INTERVAL, CONF_USERNAME, UnitOfTemperature
from homeassistant.core import HomeAssistant

from custom_components.control4 import (
    C4WebsocketConnectionTracker,
    _safe_disconnect_websocket,
    async_unload_entry,
)
from custom_components.control4.alarm_control_panel import (
    Control4AlarmControlPanel,
    _auto_seed_alarm_modes,
)
from custom_components.control4.alarm_zone import (
    Control4AlarmZone,
    Control4AlarmZoneCoordinator,
    zone_rows,
)
from custom_components.control4.binary_sensor import (
    Control4BinarySensor,
    Control4WebsocketConnectivitySensor,
)
from custom_components.control4.button import (
    Control4PDUCycleButton,
    Control4SR260LocateButton,
    Control4SR260StopBeepButton,
)
from custom_components.control4.climate import Control4Climate
from custom_components.control4.config_flow import ConfigFlow, OptionsFlowHandler
from custom_components.control4.const import (
    CONF_ALARM_ARM_STATES,
    CONF_ALARM_AWAY_MODE,
    CONF_ALARM_CUSTOM_BYPASS_MODE,
    CONF_ALARM_HOME_MODE,
    CONF_ALARM_NIGHT_MODE,
    CONF_ALARM_VACATION_MODE,
    CONF_CANCEL_TOKEN_REFRESH_CALLBACK,
    CONF_CONNECTION_TRACKER,
    CONF_CONTROLLER_UNIQUE_ID,
    CONF_DIRECTOR,
    CONF_DIRECTOR_ALL_ITEMS,
    CONF_DIRECTOR_ALL_ITEMS_BY_ID,
    CONF_DIRECTOR_MODEL,
    CONF_DIRECTOR_SW_VERSION,
    CONF_THERMOSTAT_ROOM_MAP,
    CONF_TOKEN_EXPIRY,
    CONF_UI_CONFIGURATION,
    CONF_WEBSOCKET,
    CONF_WS_CONNECTED,
    DEFAULT_ALARM_AWAY_MODE,
    DEFAULT_ALARM_CUSTOM_BYPASS_MODE,
    DEFAULT_ALARM_HOME_MODE,
    DEFAULT_ALARM_NIGHT_MODE,
    DEFAULT_ALARM_VACATION_MODE,
    DOMAIN,
)
from custom_components.control4.cover import Control4Cover
from custom_components.control4.diagnostics import async_get_config_entry_diagnostics
from custom_components.control4.director_utils import (
    async_build_thermostat_room_map,
    async_fetch_ui_configuration,
    call_director_with_retry,
)
from custom_components.control4.fan import Control4Fan
from custom_components.control4.light import Control4Light
from custom_components.control4.lock import Control4Lock
from custom_components.control4.media_player import (
    CONTROL4_CURRENT_AUDIO_DEVICE,
    CONTROL4_CURRENT_AUDIO_PATH,
    CONTROL4_MEDIA_INFO,
    CONTROL4_MUTED_STATE,
    CONTROL4_POWER_STATE,
    CONTROL4_QUEUE_STATUS_V2,
    CONTROL4_VOLUME_STATE,
    Control4AudioOutput,
    Control4Room,
    _RoomSource,
    _SourceType,
    _discover_controller_audio_outputs,
)
from custom_components.control4.scene import Control4LightingScene, async_setup_entry as scene_setup
from custom_components.control4.sensor import Control4AttrSensor, Control4TokenExpirySensor, SENSORS
from custom_components.control4.switch import (
    Control4PDUOutletSwitch,
    Control4Switch,
    _extract_pdu_outlets,
)


def _make_entry_and_data():
    hass = HomeAssistant()
    entry = ConfigEntry(
        entry_id="entry_ea5",
        title="control4_ea5_000FFF000001",
        data={
            CONF_HOST: "192.0.2.10",
            CONF_USERNAME: "user@example.com",
            CONF_PASSWORD: "secret-password",
            CONF_CONTROLLER_UNIQUE_ID: "control4_ea5_000FFF000001",
        },
        options={},
    )
    director = MagicMock()
    director.base_url = "https://192.0.2.10"
    director.send_post_request = AsyncMock(return_value="{}")
    director.send_get_request = AsyncMock(return_value="[]")
    ws = C4Websocket("192.0.2.10")
    entry_data = {
        CONF_CONTROLLER_UNIQUE_ID: "control4_ea5_000FFF000001",
        CONF_DIRECTOR: director,
        CONF_DIRECTOR_MODEL: "EA5",
        CONF_DIRECTOR_SW_VERSION: "2.10.6.558226-res",
        CONF_WEBSOCKET: ws,
        CONF_WS_CONNECTED: True,
        CONF_TOKEN_EXPIRY: datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc),
        CONF_DIRECTOR_ALL_ITEMS: [],
        CONF_DIRECTOR_ALL_ITEMS_BY_ID: {},
        CONF_ALARM_ARM_STATES: {DEFAULT_ALARM_AWAY_MODE},
        CONF_ALARM_AWAY_MODE: DEFAULT_ALARM_AWAY_MODE,
        CONF_ALARM_HOME_MODE: DEFAULT_ALARM_HOME_MODE,
        CONF_ALARM_NIGHT_MODE: DEFAULT_ALARM_NIGHT_MODE,
        CONF_ALARM_CUSTOM_BYPASS_MODE: DEFAULT_ALARM_CUSTOM_BYPASS_MODE,
        CONF_ALARM_VACATION_MODE: DEFAULT_ALARM_VACATION_MODE,
        CONF_SCAN_INTERVAL: 5,
    }
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = entry_data
    return hass, entry, entry_data, director, ws


# --- 1. OS 2.x Room Media Fallback & Thermostat Room Map ---


@pytest.mark.asyncio
async def test_os2_ui_configuration_fallback_filters_invalid_sources():
    director = MagicMock()
    director.get_ui_configuration = AsyncMock(side_effect=ExpatError("not well-formed"))
    # Simulate PyPI pyControl4==2.0.2 (no get_room_media attribute)
    del director.get_room_media

    async def fake_get(uri: str) -> str:
        if uri == "/api/v1/locations/rooms/27/media":
            return json.dumps(
                {
                    "watch_devices": {
                        "visible": [
                            {},
                            {"id": 390, "name": "Nvidia Shield", "type": "CABLE"},
                            {"id": 414, "name": "Playstation", "type": "DVD"},
                        ]
                    },
                    "listen_devices": {
                        "visible": [
                            {"id": -997, "name": "[Now Playing]", "type": "SPECIAL_AUDIO"},
                            {"id": -998, "name": "[Zones]", "type": "SPECIAL_AUDIO"},
                            {"id": 15, "name": "TuneIn", "type": "DIGITAL_AUDIO_SERVER"},
                        ]
                    },
                }
            )
        if uri == "/api/v1/locations/rooms/43/media":
            return json.dumps({"watch_devices": {"visible": []}, "listen_devices": {"visible": []}})
        return "{}"

    director.send_get_request = AsyncMock(side_effect=fake_get)
    all_items = [
        {"id": 27, "name": "Media Room", "typeName": "room"},
        {"id": 43, "name": "Master Bedroom", "typeName": "room"},
    ]
    ui_cfg = await async_fetch_ui_configuration(director, all_items, "2.10.6.558226-res")
    # OS 2.10.6 skips ui_configuration directly and queries room media
    director.get_ui_configuration.assert_not_awaited()
    exps = ui_cfg["experiences"]
    assert len(exps) == 2
    by_type = {e["type"]: e["sources"]["source"] for e in exps}
    assert [s["id"] for s in by_type["watch"]] == [390, 414]
    assert [s["id"] for s in by_type["listen"]] == [15]


@pytest.mark.asyncio
async def test_os3_ui_configuration_404_still_falls_back():
    director = MagicMock()
    director.get_ui_configuration = AsyncMock(side_effect=NotFound("404"))
    director.get_room_media = AsyncMock(
        return_value={"watch_devices": {"visible": []}, "listen_devices": {"visible": [{"id": 15, "name": "TuneIn"}]}}
    )
    ui_cfg = await async_fetch_ui_configuration(
        director, [{"id": 30, "name": "Kitchen", "typeName": "room"}], "3.4.0"
    )
    assert len(ui_cfg["experiences"]) == 1
    assert ui_cfg["experiences"][0]["room_id"] == 30


@pytest.mark.asyncio
async def test_build_thermostat_room_map_prefers_visible_rooms():
    director = MagicMock()
    director.get_all_item_variable_value = AsyncMock(
        return_value=[
            {"id": 10, "varName": "TEMPERATURE_ID", "value": 94},
            {"id": 43, "varName": "TEMPERATURE_ID", "value": 94},
            {"id": 27, "varName": "TEMPERATURE_ID", "value": 205},
        ]
    )
    all_items = [
        {"id": 10, "name": "Hub", "typeName": "room", "roomHidden": True},
        {"id": 43, "name": "Master Bedroom", "typeName": "room", "roomHidden": False},
        {"id": 27, "name": "Media Room", "typeName": "room", "roomHidden": False},
    ]
    rmap = await async_build_thermostat_room_map(director, all_items)
    assert rmap == {94: "Master Bedroom", 205: "Media Room"}


@pytest.mark.asyncio
async def test_call_director_with_retry_refreshes_once_on_bad_token():
    hass, entry, entry_data, director, _ = _make_entry_and_data()
    new_director = MagicMock()
    calls = 0

    async def op(d):
        nonlocal calls
        calls += 1
        if d is director:
            raise BadToken("Expired token")
        return "ok"

    async def fake_refresh(_h, _e):
        entry_data[CONF_DIRECTOR] = new_director

    with patch("custom_components.control4.refresh_tokens", new=AsyncMock(side_effect=fake_refresh)) as mock_ref:
        res = await call_director_with_retry(hass, entry, op)

    assert res == "ok"
    assert calls == 2
    mock_ref.assert_awaited_once()


# --- 2. Media Player fixes (EA-5 OS 2.10.6 live payloads) ---


@pytest.mark.asyncio
async def test_media_player_handles_negative_volume_empty_mediainfo_and_tunein():
    hass, entry, entry_data, _, _ = _make_entry_and_data()
    coord = MagicMock()
    coord.last_update_success = True
    img_b64 = base64.b64encode(b"http://cdn.tunein.com/classic.jpg").decode("ascii")
    coord.data = {
        27: {
            CONTROL4_POWER_STATE: 1,
            CONTROL4_VOLUME_STATE: -1,
            CONTROL4_MUTED_STATE: 1,
            "HAS_DISCRETE_VOLUME": 1,
            "HAS_DISCRETE_MUTE": 1,
            "CURRENT_SELECTED_DEVICE": 390,
            "CURRENT_VIDEO_DEVICE": 390,
            CONTROL4_MEDIA_INFO: {"mediainfo": ""},
        },
        30: {
            CONTROL4_POWER_STATE: 1,
            CONTROL4_VOLUME_STATE: 28,
            CONTROL4_MUTED_STATE: 0,
            "HAS_DISCRETE_VOLUME": 1,
            "HAS_DISCRETE_MUTE": 1,
            "CURRENT_SELECTED_DEVICE": 100002,
            "CURRENT_AUDIO_DEVICE": 100002,
            CONTROL4_MEDIA_INFO: {
                "mediainfo": {
                    "medSrcDev": 15,
                    "title": "Mendelssohn Symphony No.4",
                    "artist": "Classic FM 100.9",
                    "album": "content",
                    "img": img_b64,
                }
            },
        },
    }

    shield = _RoomSource({_SourceType.VIDEO}, 390, "Nvidia Shield")
    tunein = _RoomSource({_SourceType.AUDIO}, 15, "TuneIn")

    media_room = Control4Room(hass, entry, entry_data, coord, "Media Room", 27, {}, {390: shield}, False, {})
    media_room.entity_id = "media_player.media_room"
    assert media_room.device_class == MediaPlayerDeviceClass.TV
    assert media_room.volume_level is None  # -1 clamped to None, not -0.01!
    assert media_room.is_volume_muted is True
    assert media_room.source == "Nvidia Shield"
    assert media_room.state == MediaPlayerState.ON
    assert MediaPlayerEntityFeature.TURN_ON in media_room.supported_features

    kitchen = Control4Room(hass, entry, entry_data, coord, "Kitchen", 30, {}, {15: tunein}, False, {})
    kitchen.entity_id = "media_player.kitchen"
    assert kitchen.device_class == MediaPlayerDeviceClass.SPEAKER
    assert kitchen.volume_level == pytest.approx(0.28)
    assert kitchen.is_volume_muted is False
    assert kitchen.source == "TuneIn"
    assert kitchen.state == MediaPlayerState.PLAYING
    assert kitchen.media_artist == "Classic FM 100.9"
    assert kitchen.media_title == "Mendelssohn Symphony No.4"
    assert kitchen.media_image_url == "http://cdn.tunein.com/classic.jpg"

    # TURN_ON falls back to first playable concrete source cleanly (sync + BadToken retry)
    coord.async_request_refresh = AsyncMock()
    director = entry_data[CONF_DIRECTOR]
    await kitchen.async_turn_on()
    director.send_post_request.assert_awaited_with(
        "/api/v1/items/30/commands",
        "SELECT_AUDIO_DEVICE",
        {"deviceid": 15},
        is_async=False,
    )

    # QUEUE_STATUS_V2 Pause transitions state to PAUSED so play/pause resumes with PLAY
    coord.data[100002] = {
        CONTROL4_QUEUE_STATUS_V2: {
            "queues": {
                "queue": [
                    {
                        "id": 10012,
                        "owner": 30,
                        "state": "Pause",
                        "rooms": {"id": 30},
                    }
                ]
            }
        }
    }
    assert kitchen.state == MediaPlayerState.PAUSED
    director.send_post_request.reset_mock()
    await kitchen.async_media_play_pause()
    director.send_post_request.assert_awaited_with(
        "/api/v1/items/30/commands", "PLAY", {}, is_async=False
    )

    # Volume, mute, and room off execute synchronously with BadToken retry
    director.send_post_request.reset_mock()
    await kitchen.async_set_volume_level(0.35)
    await kitchen.async_mute_volume(True)
    await kitchen.async_turn_off()
    assert director.send_post_request.await_args_list == [
        (("/api/v1/items/30/commands", "SET_VOLUME_LEVEL", {"LEVEL": 35}), {"is_async": False}),
        (("/api/v1/items/30/commands", "MUTE_ON", {}), {"is_async": False}),
        (("/api/v1/items/30/commands", "ROOM_OFF", {}), {"is_async": False}),
    ]

    # TURN_ON skips virtual Digital Media (100002) when another concrete source exists
    dm = _RoomSource({_SourceType.AUDIO}, 100002, "Digital Media")
    dining = Control4Room(hass, entry, entry_data, coord, "Dining", 29, {}, {100002: dm, 15: tunein}, False, {})
    director.send_post_request.reset_mock()
    await dining.async_turn_on()
    director.send_post_request.assert_awaited_with(
        "/api/v1/items/29/commands",
        "SELECT_AUDIO_DEVICE",
        {"deviceid": 15},
        is_async=False,
    )


# --- 3. Binary Sensor reconnect & Alarm Zone single-callback coordinator ---


@pytest.mark.asyncio
async def test_binary_sensor_reconnect_refresh_updates_contact_state():
    hass, entry, entry_data, _, _ = _make_entry_and_data()
    sensor = Control4BinarySensor(
        entry_data,
        entry,
        "Door Contact Sensor",
        350,
        "Door Contact Sensor",
        "Control4",
        "contactsingle_doorcontactsensor_c4",
        31,
        "Front Door",
        {"ContactState": 1, "StateVerified": 1},
        BinarySensorDeviceClass.DOOR,
        None,
        "contactsingle_doorcontactsensor_c4",
        f"{entry.entry_id}_350_contactsingle_doorcontactsensor_c4_Door Contact Sensor",
    )
    sensor.hass = hass
    assert sensor.is_on is False  # 1 = closed

    # Simulate disconnect then reconnect refresh dict (what connect_callback sends!)
    await sensor._update_callback(350, False)
    assert sensor.available is False

    await sensor._update_callback(
        350, {"evtName": "OnDataToUI", "iddevice": 350, "data": {"ContactState": 0}}
    )
    assert sensor.available is True
    assert sensor.is_on is True  # 0 = open!

    # DeviceInfo is now cleanly attached (not None)
    assert sensor.device_info["identifiers"] == {(DOMAIN, "sensor_350")}


@pytest.mark.asyncio
async def test_alarm_zone_single_panel_callback_and_no_error_on_disconnect():
    hass, entry, entry_data, director, ws = _make_entry_and_data()
    director.get_item_setup = AsyncMock(
        return_value={
            "panel_setup": {
                "all_zones": {
                    "zone_info": [
                        {"id": 1, "name": "Front Door", "type": 1, "open": False},
                        {"id": 5, "name": "Hall PIR", "type": 5, "open": False},
                        {"id": 9, "name": "Glass Shock", "type": 6, "open": False},
                    ]
                }
            }
        }
    )
    panel = {"id": 304, "parentId": 303, "proxy": "securitypanel", "type": 7}
    coord = Control4AlarmZoneCoordinator(hass, entry, entry_data, panel)
    await coord.async_refresh()
    coord.async_subscribe_websocket()

    # Exactly ONE callback on panel 304 and ONE on parent 303 regardless of zone count!
    assert len(ws.item_callbacks[304]) == 1
    assert len(ws.item_callbacks[303]) == 1

    z1 = Control4AlarmZone(coord, entry_data, panel, 1, coord.data[1])
    z5 = Control4AlarmZone(coord, entry_data, panel, 5, coord.data[5])
    z9 = Control4AlarmZone(coord, entry_data, panel, 9, coord.data[9])
    assert z1.device_class == BinarySensorDeviceClass.DOOR
    assert z5.device_class == BinarySensorDeviceClass.MOTION
    assert z9.device_class == BinarySensorDeviceClass.VIBRATION
    assert z1.unique_id == "control4_ea5_000FFF000001_panel_304_zone_1"
    assert z5.is_on is False

    # Live zone_state event updates zone 5 immediately
    await coord._handle_ws_message(
        304, {"evtName": "OnDataToUI", "data": {"zone_state": {"id": 5, "is_open": True}}}
    )
    assert z5.is_on is True

    # Disconnect sets unavailable without breaking coordinator.last_update_success
    await coord._handle_ws_message(304, False)
    assert z5.available is False

    # Unsubscribe cleanly removes callbacks
    coord.async_unsubscribe_websocket()
    assert 304 not in ws.item_callbacks


# --- 4. Alarm Control Panel: TRIGGERED priority & auto-seeded Texecom arm modes ---


def test_alarm_control_panel_triggered_priority_and_auto_seed():
    hass, entry, entry_data, _, _ = _make_entry_and_data()
    _auto_seed_alarm_modes(
        entry, entry_data, ["Full Arm", "Part Arm 1", "Part Arm 2", "Part Arm 3"]
    )
    assert entry_data[CONF_ALARM_AWAY_MODE] == "Full Arm"
    assert entry_data[CONF_ALARM_HOME_MODE] == "Part Arm 1"
    assert entry_data[CONF_ALARM_NIGHT_MODE] == "Part Arm 2"
    assert entry_data[CONF_ALARM_VACATION_MODE] == "Part Arm 3"

    panel = Control4AlarmControlPanel(
        entry_data,
        entry,
        "Main",
        305,
        "Texecom (Network)",
        "Texecom",
        "Premier Elite",
        303,
        "Hub",
        {
            "PARTITION_STATE": "ARMED",
            "ARMED_TYPE": "Full Arm",
            "ALARM_STATE": 1,
            "ALARM_TYPE": "Burglary",
        },
        True,
        [],
    )
    assert AlarmControlPanelEntityFeature.ARM_AWAY in panel.supported_features
    assert AlarmControlPanelEntityFeature.ARM_HOME in panel.supported_features
    assert AlarmControlPanelEntityFeature.ARM_NIGHT in panel.supported_features
    assert AlarmControlPanelEntityFeature.ARM_VACATION in panel.supported_features
    # CRITICAL: TRIGGERED takes priority over ARMED!
    assert panel.alarm_state == AlarmControlPanelState.TRIGGERED

    # Clearing alarm restores ARMED_AWAY
    panel._extra_state_attributes["ALARM_STATE"] = 0
    panel._extra_state_attributes["ALARM_TYPE"] = ""
    assert panel.alarm_state == AlarmControlPanelState.ARMED_AWAY


# --- 5. Climate: Heatmiser Neo fixes ---


def test_climate_heatmiser_neo_capabilities_and_idle():
    hass, entry, entry_data, _, _ = _make_entry_and_data()
    climate = Control4Climate(
        entry_data,
        entry,
        "Bedrooms",
        94,
        "Neo Thermostat",
        "Heatmiser",
        "Neo Thermostat",
        93,
        "Master Bedroom",
        {
            "SCALE": "CELSIUS",
            "TEMPERATURE_C": 20.5,
            "HEAT_SETPOINT_C": 21.0,
            "HVAC_MODE": "Heat",
            "HVAC_STATE": "Off",
            "HVAC_MODES_LIST": "Off,Heat",
            "FAN_MODES_LIST": "",
            "HOLD_MODES_LIST": "Off,Until Next,Hold Until",
            "HOLD_MODE": "Off",
            "HUMIDITY": 0,
        },
        {
            "has_humidity": False,
            "setpoint_heat_min_c": 10,
            "setpoint_heat_max_c": 35,
            "setpoint_heat_resolution_c": 0.5,
            "current_temperature_resolution_c": 0.1,
        },
    )
    assert climate.native_temperature_unit == UnitOfTemperature.CELSIUS
    assert climate.native_current_temperature == 20.5
    assert climate.native_target_temperature == 21.0
    assert climate.native_min_temp == 10.0
    assert climate.native_max_temp == 35.0
    assert climate.current_humidity is None
    assert climate.fan_modes is None
    assert climate.fan_mode is None
    assert climate.hvac_action == HVACAction.IDLE  # Not OFF when HVAC_MODE is Heat!
    assert ClimateEntityFeature.FAN_MODE not in climate.supported_features
    assert ClimateEntityFeature.TARGET_TEMPERATURE_RANGE not in climate.supported_features
    assert ClimateEntityFeature.TARGET_TEMPERATURE in climate.supported_features
    assert ClimateEntityFeature.PRESET_MODE in climate.supported_features
    assert ClimateEntityFeature.TURN_ON in climate.supported_features
    assert ClimateEntityFeature.TURN_OFF in climate.supported_features


# --- 6. Light: XY + Brightness together & safe numeric coercion ---


@pytest.mark.asyncio
async def test_light_applies_color_and_brightness_together():
    hass, entry, entry_data, _, _ = _make_entry_and_data()
    light = Control4Light(
        entry_data,
        entry,
        "Shelf Lights",
        433,
        "Hue Lamp",
        "Philips",
        "Extended Color Light",
        432,
        "Media Room",
        {"LIGHT_LEVEL": "0", "LIGHT_STATE": "0"},
    )
    light._supports_color = True
    assert light.is_on is False  # String "0" does not TypeError or evaluate True!

    mock_c4 = MagicMock()
    mock_c4.set_color_xy = AsyncMock()
    mock_c4.ramp_to_level = AsyncMock()
    with patch.object(light, "create_api_object", return_value=mock_c4):
        await light.async_turn_on(
            **{ATTR_XY_COLOR: (0.31, 0.33), ATTR_BRIGHTNESS: 128}
        )
    mock_c4.set_color_xy.assert_awaited_once_with(0.31, 0.33, rate=None)
    mock_c4.ramp_to_level.assert_awaited_once_with(50, 0)
    assert light._attr_color_mode == ColorMode.XY


# --- 7. Cover, Fan, Switch, PDU, Lock, Scene, Button, Sensor, Diagnostics ---


def test_cover_position_and_stateless_fallback():
    hass, entry, entry_data, _, _ = _make_entry_and_data()
    stateful = Control4Cover(
        entry_data, entry, "Living Shade", 500, "Shade", "Lutron", "Sivoia", 499, "Living", {"Level": 45, "Fully Closed": 0}
    )
    assert stateful.assumed_state is False
    assert CoverEntityFeature.SET_POSITION in stateful.supported_features
    assert stateful.current_cover_position == 45
    assert stateful.is_closed is False

    stateless = Control4Cover(
        entry_data, entry, "Dumb Blind", 501, "Blind", "Generic", "Relay", 498, "Study", {}
    )
    assert stateless.assumed_state is True
    assert CoverEntityFeature.SET_POSITION not in stateless.supported_features
    assert stateless.current_cover_position is None


@pytest.mark.asyncio
async def test_switch_turn_on_does_not_open_on_error_and_pdu_switches():
    hass, entry, entry_data, director, _ = _make_entry_and_data()
    sw = Control4Switch(
        entry_data, entry, "Gate Relay", 600, "Gate", "Control4", "Relay", 599, "Drive", {"RelayState": 0}, "relaysingle_relay_c4"
    )
    mock_relay = MagicMock()
    mock_relay.close = AsyncMock(side_effect=RuntimeError("timeout"))
    mock_relay.open = AsyncMock()
    with patch.object(sw, "create_api_object", return_value=mock_relay), pytest.raises(RuntimeError):
        await sw.async_turn_on()
    mock_relay.open.assert_not_awaited()

    # Aten PE6108 PDU extraction & command
    outlets = _extract_pdu_outlets(
        [
            {
                "command": "Outlet Power Control",
                "params": [{"name": "Outlet", "items": ["Outlet 1", "Outlet 2"]}],
            }
        ]
    )
    assert outlets == ["Outlet 1", "Outlet 2"]
    pdu_item = {"id": 61, "name": "Aten PE6108", "roomName": "Hub", "proxy": "switchedpdu_ip_aten_pe6108"}
    outlet_sw = Control4PDUOutletSwitch(entry, entry_data, pdu_item, "Outlet 1")
    outlet_sw.hass = hass
    assert outlet_sw.entity_registry_enabled_default is False
    await outlet_sw.async_turn_on()
    director.send_post_request.assert_awaited_once_with(
        "/api/v1/items/61/commands",
        "Outlet Power Control",
        {"Outlet": "Outlet 1", "Control": "On"},
        is_async=True,
    )


@pytest.mark.asyncio
async def test_scene_button_sensor_and_diagnostics():
    hass, entry, entry_data, director, _ = _make_entry_and_data()
    entry_data[CONF_DIRECTOR_ALL_ITEMS] = [
        {"id": 3, "name": "Advanced Lighting", "type": 9, "typeName": "agent"},
        {"id": 86, "name": "Media Room", "type": 7, "proxy": "keypad_hwqs_lutron", "roomName": "Media Room"},
        {"id": 330, "name": "SR260", "type": 7, "proxy": "control4_sr260", "roomName": "Media Room"},
    ]
    director.send_get_request = AsyncMock(
        return_value=json.dumps([{"scene_id": 0, "name": "Movie", "ramp_capable": True}])
    )
    added = []
    await scene_setup(hass, entry, added.extend)
    assert len(added) == 1
    scene_entity: Control4LightingScene = added[0]
    scene_entity.hass = hass
    await scene_entity.async_activate()
    director.send_post_request.assert_awaited_with(
        "/api/v1/items/3/commands", "ACTIVATE_SCENE", {"SCENE_ID": 0}, is_async=True
    )

    # SR-260 buttons & battery sensor
    sr_item = {"id": 330, "name": "System Remote Control SR260", "roomName": "Media Room"}
    locate = Control4SR260LocateButton(entry, entry_data, sr_item)
    locate.hass = hass
    await locate.async_press()
    director.send_post_request.assert_awaited_with(
        "/api/v1/items/330/commands", "BEEP:TIME", {"TIME": 5}, is_async=True
    )
    stop_btn = Control4SR260StopBeepButton(entry, entry_data, sr_item)
    stop_btn.hass = hass
    await stop_btn.async_press()
    director.send_post_request.assert_awaited_with(
        "/api/v1/items/330/commands", "BEEP:STOP", {}, is_async=True
    )

    cycle_btn = Control4PDUCycleButton(entry, entry_data, {"id": 61, "name": "Aten PE6108"}, "Outlet 1")
    cycle_btn.hass = hass
    assert cycle_btn.entity_registry_enabled_default is False
    await cycle_btn.async_press()
    director.send_post_request.assert_awaited_with(
        "/api/v1/items/61/commands",
        "Outlet Power Control",
        {"Outlet": "Outlet 1", "Control": "Cycle (off for 10 seconds)"},
        is_async=True,
    )

    bat_map = next(s for s in SENSORS if s.key == "BATTERY_LEVEL")
    bat_sensor = Control4AttrSensor(
        entry_data, entry, "Battery", 330, "SR260", "Control4", "SR-260", 330, "Media Room", {"BATTERY_LEVEL": 18}, bat_map
    )
    assert bat_sensor.native_value == 18.0

    # Diagnostic sensors & redacted diagnostics payload
    ws_sensor = Control4WebsocketConnectivitySensor(entry, entry_data)
    assert ws_sensor.is_on is True
    tok_sensor = Control4TokenExpirySensor(entry, entry_data)
    assert tok_sensor.native_value == entry_data[CONF_TOKEN_EXPIRY]

    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["entry"]["data"][CONF_PASSWORD] == "**REDACTED**"
    assert diag["entry"]["data"][CONF_USERNAME] == "**REDACTED**"
    assert diag["entry"]["data"][CONF_HOST] == "**REDACTED**"
    assert diag["controller"]["ws_connected"] is True
    assert len(diag["inventory"]["keypads"]) == 1


# --- 8. Planned disconnect suppression, clean unload, and ConfigFlow ---


@pytest.mark.asyncio
async def test_planned_disconnect_suppressed_and_clean_unload():
    hass, entry, entry_data, _, ws = _make_entry_and_data()
    tracker = C4WebsocketConnectionTracker(hass, entry)
    entry_data[CONF_CONNECTION_TRACKER] = tracker
    cancel_refresh = MagicMock()
    entry_data[CONF_CANCEL_TOKEN_REFRESH_CALLBACK] = cancel_refresh

    cb = AsyncMock()
    ws.add_item_callback(350, cb)

    # Planned disconnect during 24h rotation must NOT mark entities unavailable!
    tracker.begin_intentional_disconnect()
    await tracker.disconnect_callback()
    cb.assert_not_awaited()
    assert entry_data[CONF_WS_CONNECTED] is True
    tracker.end_intentional_disconnect()

    # Unplanned disconnect DOES mark entities unavailable and schedules heal
    await tracker.disconnect_callback()
    cb.assert_awaited_once_with(350, False)
    assert entry_data[CONF_WS_CONNECTED] is False

    # Unload cancels heal timer, cancels token refresh, and disconnects cleanly
    fake_sio = MagicMock()
    fake_sio.reconnection = True
    fake_sio.disconnect = AsyncMock()

    async def _sleep():
        await asyncio.sleep(60)

    rtask = asyncio.create_task(_sleep())
    fake_sio._reconnect_task = rtask
    ws._sio = fake_sio

    ok = await async_unload_entry(hass, entry)
    assert ok is True
    cancel_refresh.assert_called_once()
    assert fake_sio.reconnection is False
    assert rtask.cancelled()
    assert entry.entry_id not in hass.data[DOMAIN]


@pytest.mark.asyncio
async def test_config_flow_ssdp_and_unloaded_options_flow():
    hass, entry, _, _, _ = _make_entry_and_data()
    flow = ConfigFlow()
    flow.hass = hass
    discovery = SimpleNamespace(
        ssdp_location="https://192.0.2.10:443/description.xml",
        ssdp_st="c4:director",
        ssdp_usn="control4_ea5_000FFF000001::c4:director",
        upnp={"friendlyName": "control4_ea5_000FFF000001"},
    )
    res = await flow.async_step_ssdp(discovery)
    assert res["type"] == "form"
    assert res["step_id"] == "user"
    assert flow._discovered_host == "192.0.2.10"

    # OptionsFlow when entry is unloaded does not crash with KeyError!
    hass.data[DOMAIN].pop(entry.entry_id)
    opt = OptionsFlowHandler(entry)
    opt.hass = hass
    opt_res = await opt.async_step_init()
    assert opt_res["type"] == "form"
    assert opt_res["step_id"] == "init"


@pytest.mark.asyncio
async def test_controller_audio_outputs_track_physical_matrix_streams():
    hass, entry, entry_data, director, _ = _make_entry_and_data()
    entry_data[CONF_DIRECTOR_ALL_ITEMS] = [
        {"id": 12, "name": "EA-5", "type": 7, "proxy": "controller", "roomName": "Hub"},
        {"id": 15, "name": "TuneIn", "type": 7, "proxy": "media_service"},
    ]
    director.get_item_bindings = AsyncMock(
        return_value=[
            {
                "id": 12,
                "bindingId": 4000,
                "bindingName": "AUDIO OUT 1",
                "bindingType": "Audio",
                "bindingClass": "STEREO",
                "inputoutput": "Output",
                "hidden": 0,
                "connections": [
                    {"id": 25, "name": "Triad  Audio Matrix Switch", "bindingName": "Audio Input 1"}
                ],
            },
            {
                "id": 12,
                "bindingId": 4001,
                "bindingName": "AUDIO OUT 2",
                "bindingType": "Audio",
                "bindingClass": "STEREO",
                "inputoutput": "Output",
                "hidden": 0,
                "connections": [
                    {"id": 25, "name": "Triad  Audio Matrix Switch", "bindingName": "Audio Input 2"}
                ],
            },
            {
                "id": 12,
                "bindingId": 4002,
                "bindingName": "DIGITAL AUDIO OUT 1",
                "bindingType": "Audio",
                "bindingClass": "DIGITAL_COAX",
                "inputoutput": "Output",
                "hidden": 0,
                "connections": [],
            },
            {
                "id": 12,
                "bindingId": 4070,
                "bindingName": "HDMI (Audio/Video)",
                "bindingType": "Audio",
                "bindingClass": "HDMI",
                "inputoutput": "Output",
                "hidden": 0,
                "connections": [{"id": 319, "name": "Arcam AVR550", "bindingName": "STB"}],
            },
            {
                "id": 12,
                "bindingId": 4100,
                "bindingName": "Digital Audio",
                "bindingType": "Audio",
                "bindingClass": "DIGITAL_AUDIO_SERVER",
                "inputoutput": "Output",
                "hidden": 0,
                "connections": [{"id": 100002, "name": "Digital Media", "bindingName": "Digital Audio"}],
            },
        ]
    )

    coord = MagicMock()
    coord.last_update_success = True
    coord.async_request_refresh = AsyncMock()
    coord.data = {
        30: {
            CONTROL4_POWER_STATE: 1,
            CONTROL4_CURRENT_AUDIO_PATH: (
                "<devices>"
                "<device><id>100002</id><provider_binding_id>4000</provider_binding_id><consumer_binding_id>0</consumer_binding_id></device>"
                "<device><id>12</id><provider_binding_id>4001</provider_binding_id><consumer_binding_id>3004</consumer_binding_id></device>"
                "<device><id>25</id><provider_binding_id>7002</provider_binding_id><consumer_binding_id>3001</consumer_binding_id></device>"
                "</devices>"
            ),
            CONTROL4_MEDIA_INFO: {
                "mediainfo": {
                    "medSrcDev": 15,
                    "title": "Beethoven Piano Concerto No.3",
                    "artist": "Classic FM 100.9",
                }
            },
        }
    }

    items_by_id = {i["id"]: i for i in entry_data[CONF_DIRECTOR_ALL_ITEMS]}
    outputs = await _discover_controller_audio_outputs(
        hass, entry, entry_data, coord, {30: "Kitchen"}, items_by_id, {}
    )
    assert len(outputs) == 2
    out1, out2 = outputs
    assert isinstance(out1, Control4AudioOutput)
    assert out1.device_class is None  # Line-level player, NOT speaker
    assert out1._attr_device_info == {"identifiers": {(DOMAIN, "control4_ea5_000FFF000001")}}
    assert out1.name == "Audio Out 1"
    assert out2.name == "Audio Out 2"
    assert MediaPlayerEntityFeature.VOLUME_SET not in out1.supported_features

    # Audio Out 1 is idle/off (nothing routed through binding 4000)
    assert out1.state == MediaPlayerState.OFF
    assert out1.extra_state_attributes["connected_to_input"] == "Audio Input 1"
    assert out1.extra_state_attributes["routed_rooms"] == []

    # Audio Out 2 is actively playing Classic FM into Kitchen via Triad Input 2!
    assert out2.state == MediaPlayerState.PLAYING
    assert out2.app_name == "TuneIn"
    assert out2.media_title == "Beethoven Piano Concerto No.3"
    assert out2.media_artist == "Classic FM 100.9"
    assert out2.extra_state_attributes["connected_to_input"] == "Audio Input 2"
    assert out2.extra_state_attributes["routed_rooms"] == ["Kitchen"]

    # Pause command routes cleanly to Kitchen (room 30) synchronously
    await out2.async_media_pause()
    director.send_post_request.assert_awaited_with(
        "/api/v1/items/30/commands", "PAUSE", {}, is_async=False
    )

    # QUEUE_STATUS_V2 Pause reports PAUSED so play/pause sends PLAY
    coord.data[30][CONTROL4_CURRENT_AUDIO_DEVICE] = 100002
    coord.data[100002] = {
        CONTROL4_QUEUE_STATUS_V2: {
            "queues": {"queue": {"id": 10012, "owner": 30, "state": "Pause", "rooms": {"id": 30}}}
        }
    }
    assert out2.state == MediaPlayerState.PAUSED
    director.send_post_request.reset_mock()
    await out2.async_media_play_pause()
    director.send_post_request.assert_awaited_with(
        "/api/v1/items/30/commands", "PLAY", {}, is_async=False
    )

    # Stop and Turn Off send STOP and ROOM_OFF so live streams (e.g. TuneIn) stop and release the output
    assert MediaPlayerEntityFeature.TURN_OFF in out2.supported_features
    director.send_post_request.reset_mock()
    await out2.async_turn_off()
    assert director.send_post_request.await_args_list == [
        (("/api/v1/items/30/commands", "STOP", {}), {"is_async": False}),
        (("/api/v1/items/30/commands", "ROOM_OFF", {}), {"is_async": False}),
    ]

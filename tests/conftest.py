"""Lightweight Home Assistant module stubs so hass-control4 unit tests run standalone."""

from __future__ import annotations

from dataclasses import dataclass, field
import enum
import pathlib
import sys
import types
from typing import Any
from unittest.mock import AsyncMock, MagicMock

# Ensure local pyControl4 and hass-control4 are importable
_ROOT = pathlib.Path(__file__).resolve().parents[1]
_PYCONTROL4 = _ROOT.parent / "pyControl4"
for p in (str(_ROOT), str(_PYCONTROL4)):
    if p not in sys.path:
        sys.path.insert(0, p)


def _install_ha_stubs() -> None:
    if "homeassistant" in sys.modules:
        return

    def _mod(name: str) -> types.ModuleType:
        m = types.ModuleType(name)
        sys.modules[name] = m
        return m

    ha = _mod("homeassistant")
    const = _mod("homeassistant.const")
    const.CONF_HOST = "host"
    const.CONF_PASSWORD = "password"
    const.CONF_USERNAME = "username"
    const.CONF_TOKEN = "token"
    const.CONF_SCAN_INTERVAL = "scan_interval"
    const.EVENT_HOMEASSISTANT_STOP = "homeassistant_stop"
    const.ATTR_TEMPERATURE = "temperature"
    const.PRECISION_WHOLE = 1.0
    const.PERCENTAGE = "%"

    class Platform(enum.StrEnum):
        ALARM_CONTROL_PANEL = "alarm_control_panel"
        BINARY_SENSOR = "binary_sensor"
        BUTTON = "button"
        CLIMATE = "climate"
        COVER = "cover"
        FAN = "fan"
        LIGHT = "light"
        LOCK = "lock"
        MEDIA_PLAYER = "media_player"
        SCENE = "scene"
        SENSOR = "sensor"
        SWITCH = "switch"

    class UnitOfTemperature(enum.StrEnum):
        CELSIUS = "°C"
        FAHRENHEIT = "°F"

    class EntityCategory(enum.StrEnum):
        CONFIG = "config"
        DIAGNOSTIC = "diagnostic"

    const.Platform = Platform
    const.UnitOfTemperature = UnitOfTemperature
    const.EntityCategory = EntityCategory

    core = _mod("homeassistant.core")
    core.callback = lambda fn: fn

    class HomeAssistant:
        def __init__(self) -> None:
            self.data: dict[str, Any] = {}
            self.bus = MagicMock()
            self.bus.async_listen = MagicMock(return_value=lambda: None)
            self.bus.async_fire = MagicMock()
            self.services = MagicMock()
            self._registered_services: dict[tuple[str, str], Any] = {}
            self.services.has_service = lambda d, s: (d, s) in self._registered_services
            self.services.async_register = lambda d, s, h, schema=None: self._registered_services.__setitem__((d, s), h)
            self.services.async_remove = lambda d, s: self._registered_services.pop((d, s), None)
            self.config_entries = MagicMock()
            self.config_entries.async_forward_entry_setups = AsyncMock(return_value=True)
            self.config_entries.async_unload_platforms = AsyncMock(return_value=True)
            self.config_entries.async_reload = AsyncMock(return_value=True)
            self.config_entries.async_entries = MagicMock(return_value=[])

        async def async_add_executor_job(self, func, *args):
            return func(*args)

    class ServiceCall:
        def __init__(self, domain: str, service: str, data: dict[str, Any] | None = None):
            self.domain = domain
            self.service = service
            self.data = data or {}

    core.HomeAssistant = HomeAssistant
    core.ServiceCall = ServiceCall

    exc_mod = _mod("homeassistant.exceptions")

    class HomeAssistantError(Exception):
        pass

    class ConfigEntryAuthFailed(HomeAssistantError):
        pass

    class ConfigEntryNotReady(HomeAssistantError):
        pass

    exc_mod.HomeAssistantError = HomeAssistantError
    exc_mod.ConfigEntryAuthFailed = ConfigEntryAuthFailed
    exc_mod.ConfigEntryNotReady = ConfigEntryNotReady
    ha.exceptions = exc_mod

    ce = _mod("homeassistant.config_entries")

    @dataclass
    class ConfigEntry:
        entry_id: str = "test_entry_1"
        title: str = "control4_ea5_000FFF000001"
        version: int = 1
        data: dict[str, Any] = field(default_factory=dict)
        options: dict[str, Any] = field(default_factory=dict)
        unique_id: str | None = "00:0f:ff:92:21:95"
        _unload_callbacks: list[Any] = field(default_factory=list)

        def add_update_listener(self, listener):
            return lambda: None

        def async_on_unload(self, cb):
            self._unload_callbacks.append(cb)
            return cb

    class ConfigFlow:
        def __init_subclass__(cls, domain: str | None = None, **kwargs: Any) -> None:
            cls.domain = domain

        def __init__(self) -> None:
            self.hass: Any = None
            self.context: dict[str, Any] = {}
            self._unique_id: str | None = None

        async def async_set_unique_id(self, uid: str) -> Any:
            self._unique_id = uid
            return None

        def _abort_if_unique_id_configured(self, updates=None) -> None:
            return None

        def _abort_if_unique_id_mismatch(self) -> None:
            return None

        def async_show_form(self, **kwargs: Any) -> dict[str, Any]:
            return {"type": "form", **kwargs}

        def async_create_entry(self, **kwargs: Any) -> dict[str, Any]:
            return {"type": "create_entry", **kwargs}

        def async_abort(self, **kwargs: Any) -> dict[str, Any]:
            return {"type": "abort", **kwargs}

        def async_update_reload_and_abort(self, entry: Any, data_updates=None) -> dict[str, Any]:
            return {"type": "abort", "reason": "reconfigure_successful", "data_updates": data_updates}

    class OptionsFlow:
        def async_show_form(self, **kwargs: Any) -> dict[str, Any]:
            return {"type": "form", **kwargs}

        def async_create_entry(self, **kwargs: Any) -> dict[str, Any]:
            return {"type": "create_entry", **kwargs}

    ce.ConfigEntry = ConfigEntry
    ce.ConfigFlow = ConfigFlow
    ce.OptionsFlow = OptionsFlow
    ha.config_entries = ce

    helpers = _mod("homeassistant.helpers")
    aiohttp_client = _mod("homeassistant.helpers.aiohttp_client")
    aiohttp_client.async_get_clientsession = MagicMock(return_value=MagicMock())
    helpers.aiohttp_client = aiohttp_client

    cv = _mod("homeassistant.helpers.config_validation")
    cv.string = str
    cv.positive_int = int
    helpers.config_validation = cv

    dr = _mod("homeassistant.helpers.device_registry")
    dr.CONNECTION_NETWORK_MAC = "mac"

    class DeviceInfo(dict):
        pass

    dr.DeviceInfo = DeviceInfo
    dr.format_mac = lambda m: ":".join(m.lower()[i : i + 2] for i in range(0, 12, 2))
    _fake_dr = MagicMock()
    _fake_dr.async_get_or_create = MagicMock(return_value=MagicMock(id="dev_ctrl_1"))
    dr.async_get = MagicMock(return_value=_fake_dr)
    dr.async_get_device_id_by_identifier = MagicMock(return_value="dev_ctrl_1")
    helpers.device_registry = dr

    dispatcher = _mod("homeassistant.helpers.dispatcher")
    _signals: dict[str, list[Any]] = {}

    def _connect(hass, signal, target):
        _signals.setdefault(signal, []).append(target)
        return lambda: _signals.get(signal, []).remove(target) if target in _signals.get(signal, []) else None

    def _send(hass, signal, *args):
        for cb in list(_signals.get(signal, [])):
            cb(*args)

    dispatcher.async_dispatcher_connect = _connect
    dispatcher.async_dispatcher_send = _send
    helpers.dispatcher = dispatcher

    event_mod = _mod("homeassistant.helpers.event")
    event_mod.async_call_later = MagicMock(return_value=MagicMock())
    helpers.event = event_mod

    ep = _mod("homeassistant.helpers.entity_platform")
    ep.AddEntitiesCallback = Any
    ep.current_platform = MagicMock()
    ep.current_platform.get = MagicMock(return_value=None)
    helpers.entity_platform = ep

    entity_mod = _mod("homeassistant.helpers.entity")

    class Entity:
        _attr_available: bool = True
        _attr_name: str | None = None
        _attr_unique_id: str | None = None
        _attr_should_poll: bool = True
        _attr_entity_registry_enabled_default: bool = True
        _attr_assumed_state: bool = False
        _attr_device_class: Any = None
        _attr_supported_features: Any = 0
        entity_id: str | None = None
        hass: Any = None

        def __init__(self) -> None:
            self._remove_callbacks: list[Any] = []

        @property
        def name(self) -> str | None:
            return self._attr_name

        @property
        def unique_id(self) -> str | None:
            return self._attr_unique_id

        @property
        def available(self) -> bool:
            return self._attr_available

        @property
        def assumed_state(self) -> bool:
            return self._attr_assumed_state

        @property
        def device_class(self) -> Any:
            return self._attr_device_class

        @property
        def supported_features(self) -> Any:
            return self._attr_supported_features

        @property
        def entity_registry_enabled_default(self) -> bool:
            return self._attr_entity_registry_enabled_default

        def async_on_remove(self, func) -> None:
            self._remove_callbacks.append(func)

        def async_write_ha_state(self) -> None:
            pass

        async def async_added_to_hass(self) -> None:
            pass

        async def async_will_remove_from_hass(self) -> None:
            for cb in self._remove_callbacks:
                cb()

    entity_mod.Entity = Entity
    helpers.entity = entity_mod

    restore = _mod("homeassistant.helpers.restore_state")

    class ExtraStoredData:
        def as_dict(self) -> dict[str, Any]:
            return {}

    class RestoreEntity(Entity):
        async def async_get_last_extra_data(self) -> ExtraStoredData | None:
            return None

    restore.ExtraStoredData = ExtraStoredData
    restore.RestoreEntity = RestoreEntity
    helpers.restore_state = restore

    uc = _mod("homeassistant.helpers.update_coordinator")

    class UpdateFailed(Exception):
        pass

    class DataUpdateCoordinator:
        def __class_getitem__(cls, _item):
            return cls

        def __init__(
            self,
            hass,
            logger,
            *,
            name: str,
            config_entry=None,
            update_method=None,
            update_interval=None,
        ) -> None:
            self.hass = hass
            self.logger = logger
            self.name = name
            self.config_entry = config_entry
            self.update_method = update_method
            self.update_interval = update_interval
            self.data: Any = None
            self.last_update_success: bool = True
            self._listeners: list[Any] = []

        async def async_refresh(self) -> None:
            if self.update_method is None:
                return
            try:
                self.data = await self.update_method()
                self.last_update_success = True
            except UpdateFailed:
                self.last_update_success = False
            self.async_update_listeners()

        async def async_request_refresh(self) -> None:
            await self.async_refresh()

        def async_set_updated_data(self, data: Any) -> None:
            self.data = data
            self.last_update_success = True
            self.async_update_listeners()

        def async_update_listeners(self) -> None:
            for cb in list(self._listeners):
                cb()

    class CoordinatorEntity(Entity):
        def __class_getitem__(cls, _item):
            return cls

        def __init__(self, coordinator: DataUpdateCoordinator) -> None:
            super().__init__()
            self.coordinator = coordinator

        @property
        def available(self) -> bool:
            return self.coordinator.last_update_success

    uc.UpdateFailed = UpdateFailed
    uc.DataUpdateCoordinator = DataUpdateCoordinator
    uc.CoordinatorEntity = CoordinatorEntity
    helpers.update_coordinator = uc

    # Util modules
    _mod("homeassistant.util")
    color = _mod("homeassistant.util.color")
    color.value_to_brightness = lambda scale, val: int(round((float(val) / scale[1]) * 255))
    color.brightness_to_value = lambda scale, br: (float(br) / 255.0) * scale[1]

    pct = _mod("homeassistant.util.percentage")
    pct.ranged_value_to_percentage = lambda rng, val: int(round((float(val) / rng[1]) * 100))
    pct.percentage_to_ranged_value = lambda rng, p: (float(p) / 100.0) * rng[1]

    # Component platforms
    _mod("homeassistant.components")

    diag = _mod("homeassistant.components.diagnostics")
    diag.async_redact_data = lambda data, to_redact: {
        k: "**REDACTED**" if k in to_redact else v for k, v in data.items()
    }

    mp = _mod("homeassistant.components.media_player")
    mp_const = _mod("homeassistant.components.media_player.const")

    class MediaPlayerDeviceClass(enum.StrEnum):
        TV = "tv"
        SPEAKER = "speaker"

    class MediaPlayerEntityFeature(enum.IntFlag):
        PAUSE = 1
        SEEK = 2
        VOLUME_SET = 4
        VOLUME_MUTE = 8
        TURN_ON = 128
        TURN_OFF = 256
        VOLUME_STEP = 1024
        SELECT_SOURCE = 2048
        STOP = 4096
        PLAY = 16384
        GROUPING = 524288

    class MediaPlayerState(enum.StrEnum):
        OFF = "off"
        ON = "on"
        IDLE = "idle"
        PLAYING = "playing"
        PAUSED = "paused"

    class MediaType(enum.StrEnum):
        MUSIC = "music"
        VIDEO = "video"

    class MediaPlayerEntity(Entity):
        pass

    mp.MediaPlayerDeviceClass = MediaPlayerDeviceClass
    mp.MediaPlayerEntity = MediaPlayerEntity
    mp_const.MediaPlayerEntityFeature = MediaPlayerEntityFeature
    mp_const.MediaPlayerState = MediaPlayerState
    mp_const.MediaType = MediaType

    bs = _mod("homeassistant.components.binary_sensor")

    class BinarySensorDeviceClass(enum.StrEnum):
        CONNECTIVITY = "connectivity"
        DOOR = "door"
        GARAGE_DOOR = "garage_door"
        MOTION = "motion"
        OPENING = "opening"
        SAFETY = "safety"
        SMOKE = "smoke"
        VIBRATION = "vibration"
        WINDOW = "window"

    class BinarySensorEntity(Entity):
        pass

    bs.BinarySensorDeviceClass = BinarySensorDeviceClass
    bs.BinarySensorEntity = BinarySensorEntity

    acp = _mod("homeassistant.components.alarm_control_panel")
    acp_const = _mod("homeassistant.components.alarm_control_panel.const")

    class AlarmControlPanelEntityFeature(enum.IntFlag):
        ARM_HOME = 1
        ARM_AWAY = 2
        ARM_NIGHT = 4
        TRIGGER = 8
        ARM_CUSTOM_BYPASS = 16
        ARM_VACATION = 32

    class AlarmControlPanelState(enum.StrEnum):
        DISARMED = "disarmed"
        ARMED_HOME = "armed_home"
        ARMED_AWAY = "armed_away"
        ARMED_NIGHT = "armed_night"
        ARMED_VACATION = "armed_vacation"
        ARMED_CUSTOM_BYPASS = "armed_custom_bypass"
        PENDING = "pending"
        ARMING = "arming"
        TRIGGERED = "triggered"

    class CodeFormat(enum.StrEnum):
        NUMBER = "number"
        TEXT = "text"

    class AlarmControlPanelEntity(Entity):
        pass

    acp.AlarmControlPanelEntity = AlarmControlPanelEntity
    acp_const.AlarmControlPanelEntityFeature = AlarmControlPanelEntityFeature
    acp_const.AlarmControlPanelState = AlarmControlPanelState
    acp_const.CodeFormat = CodeFormat

    clim = _mod("homeassistant.components.climate")
    clim_const = _mod("homeassistant.components.climate.const")

    class ClimateEntityFeature(enum.IntFlag):
        TARGET_TEMPERATURE = 1
        TARGET_TEMPERATURE_RANGE = 2
        FAN_MODE = 8
        PRESET_MODE = 16
        TURN_OFF = 128
        TURN_ON = 256

    class HVACAction(enum.StrEnum):
        OFF = "off"
        HEATING = "heating"
        COOLING = "cooling"
        IDLE = "idle"
        FAN = "fan"

    class HVACMode(enum.StrEnum):
        OFF = "off"
        HEAT = "heat"
        COOL = "cool"
        HEAT_COOL = "heat_cool"

    class ClimateEntity(Entity):
        @property
        def native_min_temp(self) -> float:
            return 7.0

        @property
        def native_max_temp(self) -> float:
            return 35.0

    clim.ClimateEntity = ClimateEntity
    clim_const.ClimateEntityFeature = ClimateEntityFeature
    clim_const.HVACAction = HVACAction
    clim_const.HVACMode = HVACMode
    clim_const.ATTR_TARGET_TEMP_HIGH = "target_temp_high"
    clim_const.ATTR_TARGET_TEMP_LOW = "target_temp_low"
    clim_const.FAN_AUTO = "auto"
    clim_const.FAN_ON = "on"
    clim_const.FAN_DIFFUSE = "diffuse"

    lt = _mod("homeassistant.components.light")

    class ColorMode(enum.StrEnum):
        UNKNOWN = "unknown"
        ONOFF = "onoff"
        BRIGHTNESS = "brightness"
        COLOR_TEMP = "color_temp"
        XY = "xy"

    class LightEntityFeature(enum.IntFlag):
        EFFECT = 4
        TRANSITION = 32

    class LightEntity(Entity):
        pass

    lt.ATTR_BRIGHTNESS = "brightness"
    lt.ATTR_TRANSITION = "transition"
    lt.ATTR_XY_COLOR = "xy_color"
    lt.ATTR_COLOR_TEMP_KELVIN = "color_temp_kelvin"
    lt.ATTR_EFFECT = "effect"
    lt.ColorMode = ColorMode
    lt.LightEntityFeature = LightEntityFeature
    lt.LightEntity = LightEntity

    cov = _mod("homeassistant.components.cover")

    class CoverEntityFeature(enum.IntFlag):
        OPEN = 1
        CLOSE = 2
        SET_POSITION = 4
        STOP = 8

    class CoverEntity(Entity):
        pass

    cov.ATTR_POSITION = "position"
    cov.CoverEntityFeature = CoverEntityFeature
    cov.CoverEntity = CoverEntity

    fan = _mod("homeassistant.components.fan")

    class FanEntityFeature(enum.IntFlag):
        SET_SPEED = 1
        PRESET_MODE = 8
        TURN_OFF = 16
        TURN_ON = 32

    class FanEntity(Entity):
        pass

    fan.FanEntityFeature = FanEntityFeature
    fan.FanEntity = FanEntity

    lk = _mod("homeassistant.components.lock")

    class LockEntity(Entity):
        pass

    lk.LockEntity = LockEntity

    sw = _mod("homeassistant.components.switch")

    class SwitchDeviceClass(enum.StrEnum):
        OUTLET = "outlet"
        SWITCH = "switch"

    class SwitchEntity(Entity):
        pass

    sw.SwitchDeviceClass = SwitchDeviceClass
    sw.SwitchEntity = SwitchEntity

    sn = _mod("homeassistant.components.sensor")

    class SensorDeviceClass(enum.StrEnum):
        POWER = "power"
        ENERGY = "energy"
        BATTERY = "battery"
        TIMESTAMP = "timestamp"

    class SensorStateClass(enum.StrEnum):
        MEASUREMENT = "measurement"
        TOTAL = "total"
        TOTAL_INCREASING = "total_increasing"

    class SensorEntity(Entity):
        pass

    sn.SensorDeviceClass = SensorDeviceClass
    sn.SensorStateClass = SensorStateClass
    sn.SensorEntity = SensorEntity

    sc = _mod("homeassistant.components.scene")

    class Scene(Entity):
        pass

    sc.Scene = Scene

    btn = _mod("homeassistant.components.button")

    class ButtonDeviceClass(enum.StrEnum):
        IDENTIFY = "identify"
        RESTART = "restart"

    class ButtonEntity(Entity):
        pass

    btn.ButtonDeviceClass = ButtonDeviceClass
    btn.ButtonEntity = ButtonEntity


_install_ha_stubs()

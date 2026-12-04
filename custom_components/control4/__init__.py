"""The Control4 integration."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import random
from typing import Any

from aiohttp import client_exceptions
from pyControl4.account import C4Account
from pyControl4.director import C4Director
from pyControl4.error_handling import BadCredentials, InvalidCategory
from pyControl4.websocket import C4Websocket
import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    CONF_TOKEN,
    CONF_USERNAME,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import (
    aiohttp_client,
    config_validation as cv,
    device_registry as dr,
)
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
)

from .const import (
    CONF_ACCOUNT,
    CONF_ALARM_ARM_STATES,
    CONF_ALARM_AWAY_MODE,
    CONF_ALARM_CUSTOM_BYPASS_MODE,
    CONF_ALARM_HOME_MODE,
    CONF_ALARM_NIGHT_MODE,
    CONF_ALARM_VACATION_MODE,
    CONF_CANCEL_TOKEN_REFRESH_CALLBACK,
    CONF_CONFIG_LISTENER,
    CONF_CONNECTION_TRACKER,
    CONF_CONTROLLER_UNIQUE_ID,
    CONF_DIRECTOR,
    CONF_DIRECTOR_ALL_ITEMS,
    CONF_DIRECTOR_ALL_ITEMS_BY_ID,
    CONF_DIRECTOR_MODEL,
    CONF_DIRECTOR_SW_VERSION,
    CONF_REFRESH_LOCK,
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
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    RETRY_BACKOFF_MAX_SEC,
    SCHEDULE_REFRESH_ADVANCE_SEC,
    SERVICE_PRESS_KEYPAD_BUTTON,
    SERVICE_SEND_COMMAND,
    SERVICE_SET_KEYPAD_LED,
    SIGNAL_CONNECTION_STATE,
)
from .director_utils import (
    async_build_thermostat_room_map,
    async_fetch_ui_configuration,
    async_send_item_command,
    director_get_entry_variables,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    Platform.LIGHT,
    Platform.ALARM_CONTROL_PANEL,
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.LOCK,
    Platform.MEDIA_PLAYER,
    Platform.SCENE,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.FAN,
    Platform.CLIMATE,
    Platform.COVER,
]

_KEYPAD_LED_STATES = ("Off", "On", "Normal Flash", "Rapid Flash")


def resolve_via_device_kwargs(
    hass: HomeAssistant | None,
    controller_unique_id: str,
    entry_id: str | None = None,
) -> dict[str, Any]:
    """Build DeviceInfo via_device/via_device_id kwargs without HA 2026+ deprecations."""
    if hass is not None and hasattr(dr, "async_get_device_id_by_identifier"):
        try:
            via_id = dr.async_get_device_id_by_identifier(
                hass,
                (DOMAIN, controller_unique_id),
                config_entry_id=entry_id,
            )
            if via_id is not None:
                return {"via_device_id": via_id}
        except TypeError:
            # Older HA signature fallback
            pass
    return {"via_device": (DOMAIN, controller_unique_id)}


async def _safe_disconnect_websocket(websocket: C4Websocket) -> None:
    """Disconnect C4Websocket cleanly, cancelling any socketio reconnect loop.

    Works on both PyPI ``pyControl4==2.0.2`` and newer ``pyControl4`` releases
    so Home Assistant shutdown/reload never logs ``Task was destroyed but it is pending``.
    """
    sio = getattr(websocket, "_sio", None)
    if sio is not None:
        try:
            sio.reconnection = False
        except Exception:  # noqa: BLE001
            pass
        reconnect_task = getattr(sio, "_reconnect_task", None)
        if reconnect_task is not None and not reconnect_task.done():
            reconnect_task.cancel()
            try:
                await reconnect_task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                pass
    try:
        await websocket.sio_disconnect()
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Error during Control4 WebSocket disconnect: %s", err)


def _get_target_entry(hass: HomeAssistant, entry_id: str | None) -> ConfigEntry:
    """Resolve the Control4 ConfigEntry for a domain service call."""
    entries = hass.config_entries.async_entries(DOMAIN)
    loaded = [e for e in entries if e.entry_id in hass.data.get(DOMAIN, {})]
    if entry_id:
        for entry in loaded:
            if entry.entry_id == entry_id:
                return entry
        raise HomeAssistantError(f"Control4 config entry '{entry_id}' is not loaded")
    if not loaded:
        raise HomeAssistantError("No loaded Control4 config entry found")
    return loaded[0]


def _async_register_services(hass: HomeAssistant) -> None:
    """Register Control4 domain-level services once."""
    if hass.services.has_service(DOMAIN, SERVICE_SEND_COMMAND):
        return

    async def handle_press_keypad_button(call: ServiceCall) -> None:
        entry = _get_target_entry(hass, call.data.get("config_entry_id"))
        item_id = int(call.data["item_id"])
        button_number = int(call.data["button_number"])
        action = call.data.get("action", "press")
        if action in ("press", "tap"):
            await async_send_item_command(
                hass, entry, item_id, "Press", {"Button Number": button_number}
            )
        if action == "tap":
            await asyncio.sleep(0.15)
        if action in ("release", "tap"):
            await async_send_item_command(
                hass, entry, item_id, "Release", {"Button Number": button_number}
            )

    async def handle_set_keypad_led(call: ServiceCall) -> None:
        entry = _get_target_entry(hass, call.data.get("config_entry_id"))
        item_id = int(call.data["item_id"])
        led_number = int(call.data["led_number"])
        state = str(call.data["state"])
        await async_send_item_command(
            hass,
            entry,
            item_id,
            "Set LED State",
            {"LED Number": led_number, "State": state},
        )

    async def handle_send_command(call: ServiceCall) -> None:
        entry = _get_target_entry(hass, call.data.get("config_entry_id"))
        item_id = int(call.data["item_id"])
        command = str(call.data["command"])
        params = dict(call.data.get("params") or {})
        await async_send_item_command(hass, entry, item_id, command, params)

    hass.services.async_register(
        DOMAIN,
        SERVICE_PRESS_KEYPAD_BUTTON,
        handle_press_keypad_button,
        schema=vol.Schema(
            {
                vol.Required("item_id"): cv.positive_int,
                vol.Required("button_number"): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=38)
                ),
                vol.Optional("action", default="press"): vol.In(
                    ("press", "release", "tap")
                ),
                vol.Optional("config_entry_id"): cv.string,
            }
        ),
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_KEYPAD_LED,
        handle_set_keypad_led,
        schema=vol.Schema(
            {
                vol.Required("item_id"): cv.positive_int,
                vol.Required("led_number"): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=38)
                ),
                vol.Required("state"): vol.In(_KEYPAD_LED_STATES),
                vol.Optional("config_entry_id"): cv.string,
            }
        ),
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_SEND_COMMAND,
        handle_send_command,
        schema=vol.Schema(
            {
                vol.Required("item_id"): cv.positive_int,
                vol.Required("command"): cv.string,
                vol.Optional("params", default={}): dict,
                vol.Optional("config_entry_id"): cv.string,
            }
        ),
    )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Control4 from a config entry."""
    hass.data.setdefault(DOMAIN, {})
    entry_data = hass.data[DOMAIN].setdefault(entry.entry_id, {})
    entry_data.setdefault(CONF_REFRESH_LOCK, asyncio.Lock())
    entry_data.setdefault(CONF_WS_CONNECTED, False)
    config = entry.data

    await refresh_tokens(hass, entry)
    entry_data[CONF_CONTROLLER_UNIQUE_ID] = config[CONF_CONTROLLER_UNIQUE_ID]

    # Add Control4 controller to device registry
    try:
        controller_href = (await entry_data[CONF_ACCOUNT].get_account_controllers())[
            "href"
        ]
    except (client_exceptions.ClientError, TimeoutError) as exception:
        raise ConfigEntryNotReady(exception) from exception

    try:
        entry_data[CONF_DIRECTOR_SW_VERSION] = await entry_data[
            CONF_ACCOUNT
        ].get_controller_os_version(controller_href)
    except (client_exceptions.ClientError, TimeoutError) as exception:
        raise ConfigEntryNotReady(exception) from exception

    _, model, mac_address = entry_data[CONF_CONTROLLER_UNIQUE_ID].split("_", 3)
    entry_data[CONF_DIRECTOR_MODEL] = model.upper()

    device_registry = dr.async_get(hass)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry_data[CONF_CONTROLLER_UNIQUE_ID])},
        connections={(dr.CONNECTION_NETWORK_MAC, mac_address)},
        manufacturer="Control4",
        name=entry_data[CONF_CONTROLLER_UNIQUE_ID],
        model=entry_data[CONF_DIRECTOR_MODEL],
        sw_version=entry_data[CONF_DIRECTOR_SW_VERSION],
    )

    # Store all items found on controller for platforms to use
    try:
        director_all_items = await entry_data[CONF_DIRECTOR].get_all_item_info()
    except (client_exceptions.ClientError, TimeoutError) as exception:
        raise ConfigEntryNotReady(exception) from exception
    entry_data[CONF_DIRECTOR_ALL_ITEMS] = director_all_items
    entry_data[CONF_DIRECTOR_ALL_ITEMS_BY_ID] = {
        item["id"]: item for item in director_all_items if "id" in item
    }

    # Register keypad devices so users can inspect keypad item IDs and areas in HA
    for item in director_all_items:
        if item.get("type") == 7 and str(item.get("proxy", "")).startswith("keypad_"):
            device_registry.async_get_or_create(
                config_entry_id=entry.entry_id,
                identifiers={(DOMAIN, str(item["id"]))},
                manufacturer=item.get("manufacturer") or "Control4",
                model=item.get("model") or item.get("proxy"),
                name=f"{item.get('name', 'Keypad')} Keypad",
                suggested_area=item.get("roomName"),
                **resolve_via_device_kwargs(
                    hass, entry_data[CONF_CONTROLLER_UNIQUE_ID], entry.entry_id
                ),
            )

    # Fetch UI configuration (OS 3+ native, OS 2.x automatic fallback via room media)
    entry_data[CONF_UI_CONFIGURATION] = await async_fetch_ui_configuration(
        entry_data[CONF_DIRECTOR],
        director_all_items,
        entry_data[CONF_DIRECTOR_SW_VERSION],
    )

    # Resolve real room areas for thermostats bound to rooms via TEMPERATURE_ID
    entry_data[CONF_THERMOSTAT_ROOM_MAP] = await async_build_thermostat_room_map(
        entry_data[CONF_DIRECTOR],
        director_all_items,
    )

    # Load options from config entry
    entry_data[CONF_SCAN_INTERVAL] = entry.options.get(
        CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
    )
    entry_data[CONF_ALARM_AWAY_MODE] = entry.options.get(
        CONF_ALARM_AWAY_MODE, DEFAULT_ALARM_AWAY_MODE
    )
    entry_data[CONF_ALARM_HOME_MODE] = entry.options.get(
        CONF_ALARM_HOME_MODE, DEFAULT_ALARM_HOME_MODE
    )
    entry_data[CONF_ALARM_NIGHT_MODE] = entry.options.get(
        CONF_ALARM_NIGHT_MODE, DEFAULT_ALARM_NIGHT_MODE
    )
    entry_data[CONF_ALARM_CUSTOM_BYPASS_MODE] = entry.options.get(
        CONF_ALARM_CUSTOM_BYPASS_MODE, DEFAULT_ALARM_CUSTOM_BYPASS_MODE
    )
    entry_data[CONF_ALARM_VACATION_MODE] = entry.options.get(
        CONF_ALARM_VACATION_MODE, DEFAULT_ALARM_VACATION_MODE
    )

    entry_data[CONF_ALARM_ARM_STATES] = {
        DEFAULT_ALARM_AWAY_MODE,
        DEFAULT_ALARM_HOME_MODE,
        DEFAULT_ALARM_NIGHT_MODE,
        DEFAULT_ALARM_CUSTOM_BYPASS_MODE,
        DEFAULT_ALARM_VACATION_MODE,
    }

    entry_data[CONF_CONFIG_LISTENER] = entry.add_update_listener(update_listener)

    async def _async_handle_hass_stop(_event: Any) -> None:
        """Cleanly close WebSocket & timers on HA shutdown before aiohttp closes."""
        tracker = entry_data.get(CONF_CONNECTION_TRACKER)
        if tracker is not None:
            tracker.begin_intentional_disconnect()
            tracker.cancel_heal()
        cancel_refresh = entry_data.get(CONF_CANCEL_TOKEN_REFRESH_CALLBACK)
        if cancel_refresh is not None:
            cancel_refresh()
            entry_data[CONF_CANCEL_TOKEN_REFRESH_CALLBACK] = None
        websocket = entry_data.get(CONF_WEBSOCKET)
        if websocket is not None:
            await _safe_disconnect_websocket(websocket)

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_handle_hass_stop)
    )

    _async_register_services(hass)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry cleanly without leaking timers or websocket tasks."""
    entry_data = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if entry_data:
        tracker: C4WebsocketConnectionTracker | None = entry_data.get(
            CONF_CONNECTION_TRACKER
        )
        if tracker is not None:
            tracker.begin_intentional_disconnect()
            tracker.cancel_heal()

        cancel_refresh = entry_data.get(CONF_CANCEL_TOKEN_REFRESH_CALLBACK)
        if cancel_refresh is not None:
            _LOGGER.debug("Cancelling scheduled token refresh for config entry unload")
            cancel_refresh()
            entry_data[CONF_CANCEL_TOKEN_REFRESH_CALLBACK] = None

    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    if entry_data:
        websocket = entry_data.get(CONF_WEBSOCKET)
        if websocket is not None:
            _LOGGER.debug("Disconnecting C4Websocket for config entry unload")
            await _safe_disconnect_websocket(websocket)

        if unload_ok:
            hass.data[DOMAIN].pop(entry.entry_id, None)
            _LOGGER.debug("Unloaded entry for %s", entry.entry_id)

    # Remove domain services when the last entry unloads
    if unload_ok and not hass.data.get(DOMAIN):
        for service in (
            SERVICE_PRESS_KEYPAD_BUTTON,
            SERVICE_SET_KEYPAD_LED,
            SERVICE_SEND_COMMAND,
        ):
            if hass.services.has_service(DOMAIN, service):
                hass.services.async_remove(DOMAIN, service)

    return unload_ok


async def update_listener(hass: HomeAssistant, config_entry: ConfigEntry) -> None:
    """Update when config_entry options update."""
    _LOGGER.debug("Config entry was updated, rerunning setup")
    await hass.config_entries.async_reload(config_entry.entry_id)


async def get_items_of_category(
    hass: HomeAssistant, entry: ConfigEntry, category: str
) -> list[dict[str, Any]]:
    """Return a list of all Control4 items with the specified category."""
    _LOGGER.debug("Getting items of category: %s", category)
    director = hass.data[DOMAIN][entry.entry_id][CONF_DIRECTOR]
    try:
        return await director.get_all_items_by_category(category)
    except InvalidCategory:
        _LOGGER.debug(
            "Category %s does not exist on this Control4 system; skipping platform",
            category,
        )
        return []


async def refresh_tokens(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Store updated authentication and director tokens in hass.data, and schedule next token refresh."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    lock: asyncio.Lock = entry_data.setdefault(CONF_REFRESH_LOCK, asyncio.Lock())

    async with lock:
        config = entry.data
        verify_ssl_session = aiohttp_client.async_get_clientsession(hass)

        account = C4Account(
            config[CONF_USERNAME], config[CONF_PASSWORD], verify_ssl_session
        )
        try:
            await account.get_account_bearer_token()
        except (client_exceptions.ClientError, TimeoutError) as exception:
            raise ConfigEntryNotReady(exception) from exception
        except BadCredentials as exception:
            raise ConfigEntryAuthFailed(exception) from exception

        controller_unique_id = config[CONF_CONTROLLER_UNIQUE_ID]
        try:
            director_token_dict = await account.get_director_bearer_token(
                controller_unique_id
            )
        except (client_exceptions.ClientError, TimeoutError) as exception:
            raise ConfigEntryNotReady(exception) from exception
        no_verify_ssl_session = aiohttp_client.async_get_clientsession(
            hass, verify_ssl=False
        )

        director = C4Director(
            config[CONF_HOST], director_token_dict[CONF_TOKEN], no_verify_ssl_session
        )

        _LOGGER.debug("Saving new account and director tokens in hass data")
        entry_data[CONF_ACCOUNT] = account
        entry_data[CONF_DIRECTOR] = director
        valid_seconds = int(director_token_dict.get("validSeconds", 86400))
        entry_data[CONF_TOKEN_EXPIRY] = datetime.now(timezone.utc) + timedelta(
            seconds=valid_seconds
        )

        tracker: C4WebsocketConnectionTracker | None = entry_data.get(
            CONF_CONNECTION_TRACKER
        )
        if not (
            CONF_WEBSOCKET in entry_data
            and isinstance(entry_data[CONF_WEBSOCKET], C4Websocket)
        ):
            _LOGGER.debug("First time setup, creating new C4Websocket object")
            tracker = C4WebsocketConnectionTracker(hass, entry)
            websocket = C4Websocket(
                config[CONF_HOST],
                no_verify_ssl_session,
                tracker.connect_callback,
                tracker.disconnect_callback,
            )
            entry_data[CONF_WEBSOCKET] = websocket
            entry_data[CONF_CONNECTION_TRACKER] = tracker

            # Silence noisy third-party transport loggers
            logging.getLogger("socketio.client").setLevel(logging.WARNING)
            logging.getLogger("engineio.client").setLevel(logging.WARNING)
            logging.getLogger("charset_normalizer").setLevel(logging.ERROR)

        _LOGGER.debug("Starting new WebSocket connection")
        if tracker is not None:
            tracker.begin_intentional_disconnect()
        try:
            await entry_data[CONF_WEBSOCKET].sio_connect(director.director_bearer_token)
            entry_data[CONF_WS_CONNECTED] = True
            async_dispatcher_send(
                hass, SIGNAL_CONNECTION_STATE.format(entry_id=entry.entry_id)
            )
        except Exception as exception:
            entry_data[CONF_WS_CONNECTED] = False
            async_dispatcher_send(
                hass, SIGNAL_CONNECTION_STATE.format(entry_id=entry.entry_id)
            )
            raise ConfigEntryNotReady(exception) from exception
        finally:
            if tracker is not None:
                tracker.end_intentional_disconnect()

        # Cancel any previous refresh timer before scheduling the next one
        old_cancel = entry_data.get(CONF_CANCEL_TOKEN_REFRESH_CALLBACK)
        if old_cancel is not None:
            old_cancel()

        # Schedule refresh 5mins before expiry, but no sooner than 5mins from now
        delay = max(
            valid_seconds - SCHEDULE_REFRESH_ADVANCE_SEC,
            SCHEDULE_REFRESH_ADVANCE_SEC,
        )
        _LOGGER.debug("Registering next token refresh in %s seconds", delay)
        obj = RefreshTokensObject(hass, entry)
        entry_data[CONF_CANCEL_TOKEN_REFRESH_CALLBACK] = async_call_later(
            hass=hass,
            delay=delay,
            action=obj.refresh_tokens,
        )


class C4WebsocketConnectionTracker:
    """Tracks Control4 WebSocket connection state and heals dropped sessions.

    Handles pyControl4 2.x list-of-callbacks per item_id, suppresses spurious
    unavailable flaps during planned 24h token rotation or config-entry unload,
    and rebuilds the connection with a fresh Director token if a drop persists
    past RECONNECT_GRACE_SEC.
    """

    RECONNECT_GRACE_SEC = 30

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the state of the connection tracker object."""
        self.hass = hass
        self.entry = entry

        self._was_disconnected = False
        self._intentional_disconnect = False
        self._cancel_heal = None

    def begin_intentional_disconnect(self) -> None:
        """Suppress disconnect handling during planned token rotation or unload."""
        self._intentional_disconnect = True

    def end_intentional_disconnect(self) -> None:
        """Re-enable disconnect handling after planned reconnection completes."""
        self._intentional_disconnect = False

    def cancel_heal(self) -> None:
        """Cancel any pending reconnect-heal timer."""
        if self._cancel_heal is not None:
            self._cancel_heal()
            self._cancel_heal = None

    def _callbacks(self) -> list[tuple[int, Any]]:
        """Every (item id, callback) pair registered on the websocket."""
        entry_data = self.hass.data.get(DOMAIN, {}).get(self.entry.entry_id)
        if not entry_data or CONF_WEBSOCKET not in entry_data:
            return []
        pairs: list[tuple[int, Any]] = []
        for item_id, callbacks in list(
            entry_data[CONF_WEBSOCKET].item_callbacks.items()
        ):
            if callable(callbacks):
                callbacks = [callbacks]
            for callback in list(callbacks):
                pairs.append((item_id, callback))
        return pairs

    async def connect_callback(self) -> None:
        """Refresh entity states when the WebSocket is reconnected after a drop."""
        self.cancel_heal()
        entry_data = self.hass.data.get(DOMAIN, {}).get(self.entry.entry_id)
        if entry_data is not None:
            entry_data[CONF_WS_CONNECTED] = True
            async_dispatcher_send(
                self.hass,
                SIGNAL_CONNECTION_STATE.format(entry_id=self.entry.entry_id),
            )
        if not self._was_disconnected:
            return

        _LOGGER.warning("Websocket connection to Control4 reestablished")
        self._was_disconnected = False

        by_item: dict[int, list[Any]] = {}
        for item_id, callback in self._callbacks():
            by_item.setdefault(item_id, []).append(callback)
        for item_id, callbacks in by_item.items():
            try:
                item_attributes = await director_get_entry_variables(
                    self.hass, self.entry, item_id
                )
            except Exception:  # noqa: BLE001
                _LOGGER.warning(
                    "Could not refresh Control4 item %s after reconnecting",
                    item_id,
                    exc_info=True,
                )
                continue
            message = {
                "evtName": "OnDataToUI",
                "iddevice": item_id,
                "data": item_attributes,
            }
            for callback in callbacks:
                try:
                    await callback(item_id, message)
                except Exception:  # noqa: BLE001
                    _LOGGER.warning(
                        "Control4 item %s refresh callback failed",
                        item_id,
                        exc_info=True,
                    )

    async def disconnect_callback(self) -> None:
        """Detect an unexpected WebSocket connection loss."""
        if self._intentional_disconnect:
            _LOGGER.debug("Ignoring planned Control4 WebSocket disconnect")
            return

        _LOGGER.warning(
            "Websocket connection to Control4 lost, attempting reconnection"
        )
        self._was_disconnected = True
        entry_data = self.hass.data.get(DOMAIN, {}).get(self.entry.entry_id)
        if entry_data is not None:
            entry_data[CONF_WS_CONNECTED] = False
            async_dispatcher_send(
                self.hass,
                SIGNAL_CONNECTION_STATE.format(entry_id=self.entry.entry_id),
            )

        for item_id, callback in self._callbacks():
            try:
                await callback(item_id, False)
            except Exception:  # noqa: BLE001
                _LOGGER.warning(
                    "Control4 item %s unavailable callback failed",
                    item_id,
                    exc_info=True,
                )

        if self._cancel_heal is None:
            self._cancel_heal = async_call_later(
                hass=self.hass, delay=self.RECONNECT_GRACE_SEC, action=self._heal
            )

    async def _heal(self, _now: Any = None) -> None:
        """Still down after the grace period: reconnect with a fresh Director token."""
        self._cancel_heal = None
        if not self._was_disconnected or self._intentional_disconnect:
            return
        entry_data = self.hass.data.get(DOMAIN, {}).get(self.entry.entry_id)
        if not entry_data:
            return
        _LOGGER.warning(
            "Control4 websocket still down after %s s; reconnecting with a fresh token",
            self.RECONNECT_GRACE_SEC,
        )
        cancel = entry_data.get(CONF_CANCEL_TOKEN_REFRESH_CALLBACK)
        if cancel is not None:
            cancel()
        await RefreshTokensObject(self.hass, self.entry)._refresh_token_with_retry()


class RefreshTokensObject:
    """Object that provides a callable to refresh tokens with backoff."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize a RefreshTokensObject."""
        self.hass = hass
        self.entry = entry
        self.retries = 0

    async def refresh_tokens(self, _now: Any) -> None:
        """Trigger token refresh from async_call_later."""
        await self._refresh_token_with_retry()

    async def _refresh_token_with_retry(self) -> None:
        if self.entry.entry_id not in self.hass.data.get(DOMAIN, {}):
            return
        try:
            await refresh_tokens(self.hass, self.entry)
            self.retries = 0
        except ConfigEntryNotReady:
            self._schedule_refresh_retry()

    def _schedule_refresh_retry(self) -> None:
        entry_data = self.hass.data.get(DOMAIN, {}).get(self.entry.entry_id)
        if not entry_data:
            return
        self.retries += 1
        delay = random.uniform(0, min(2**self.retries, RETRY_BACKOFF_MAX_SEC))
        _LOGGER.warning("Token refresh failed, trying again in %.1f seconds", delay)
        entry_data[CONF_CANCEL_TOKEN_REFRESH_CALLBACK] = async_call_later(
            hass=self.hass,
            delay=delay,
            action=self.refresh_tokens,
        )


class Control4Entity(Entity):
    """Base entity for Control4 WebSocket-pushed devices."""

    def __init__(
        self,
        entry_data: dict,
        entry: ConfigEntry,
        name: str,
        idx: int,
        device_name: str | None,
        device_manufacturer: str | None,
        device_model: str | None,
        device_id: int,
        device_area: str | None,
        device_attributes: dict,
    ) -> None:
        """Initialize a Control4 entity."""
        super().__init__()
        self.entry = entry
        self.entry_data = entry_data
        self._attr_name = name
        self._attr_unique_id = str(idx)
        self._idx = idx
        self._controller_unique_id = entry_data[CONF_CONTROLLER_UNIQUE_ID]
        self._device_name = device_name
        self._device_manufacturer = device_manufacturer
        self._device_model = device_model
        self._device_id = device_id
        self._device_area = device_area
        self._extra_state_attributes = dict(device_attributes)
        self._extra_state_attributes["item id"] = idx
        self._extra_state_attributes["parent item id"] = device_id
        self._attr_should_poll = False

    async def async_added_to_hass(self) -> None:
        """Register WebSocket callbacks to receive entity state updates from Control4."""
        await super().async_added_to_hass()
        websocket = self.entry_data[CONF_WEBSOCKET]
        websocket.add_item_callback(self._idx, self._update_callback)
        _LOGGER.debug("Registering item id %s for callback", self._idx)
        if self._device_id != self._idx:
            websocket.add_item_callback(self._device_id, self._update_callback)
            _LOGGER.debug(
                "Registering parent device %s of item id %s for callback",
                self._device_id,
                self._idx,
            )

    async def async_will_remove_from_hass(self) -> None:
        """Unregister Control4 WebSocket callbacks for this entity."""
        try:
            websocket = self.entry_data[CONF_WEBSOCKET]
            _LOGGER.debug("Deregistering callback for item id %s", self._idx)
            websocket.remove_item_callback(self._idx, self._update_callback)
            if self._device_id != self._idx:
                websocket.remove_item_callback(self._device_id, self._update_callback)
        except KeyError:
            return

    async def _update_callback(self, device: int, message: Any) -> None:
        """Update state attributes in hass after receiving a WebSocket update."""
        _LOGGER.debug(message)
        if message is False:
            self._attr_available = False
        elif isinstance(message, dict) and message.get("evtName") == "OnDataToUI":
            self._attr_available = True
            data = message.get("data")
            await self._data_to_extra_state_attributes(data)
        _LOGGER.debug("Message for device %s", device)
        self.async_write_ha_state()

    async def _data_to_extra_state_attributes(self, data: Any) -> None:
        """Load data from WebSocket update into extra_state_attributes."""
        if isinstance(data, dict):
            for key, value in data.items():
                if isinstance(value, dict):
                    for k, val in value.items():
                        self._extra_state_attributes[k] = val
                else:
                    self._extra_state_attributes[key.upper()] = value

    @property
    def device_info(self) -> DeviceInfo:
        """Return info of parent Control4 device of entity."""
        return DeviceInfo(
            identifiers={(DOMAIN, str(self._device_id))},
            manufacturer=self._device_manufacturer,
            model=self._device_model,
            name=self._device_name,
            suggested_area=self._device_area,
            **resolve_via_device_kwargs(
                self.hass, self._controller_unique_id, self.entry.entry_id
            ),
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:  # type: ignore[override]
        """Return extra state attributes."""
        return self._extra_state_attributes


class Control4CoordinatorEntity(CoordinatorEntity[Any]):
    """Base entity for Control4 coordinator-polled devices (rooms)."""

    def __init__(
        self,
        entry_data: dict,
        coordinator: DataUpdateCoordinator[Any],
        name: str | None,
        idx: int,
        device_name: str | None,
        device_manufacturer: str | None,
        device_model: str | None,
        device_id: int,
        device_area: str | None,
        device_attributes: dict,
        entry_id: str | None = None,
    ) -> None:
        """Initialize a Control4 coordinator entity."""
        super().__init__(coordinator)
        self.entry_data = entry_data
        self._entry_id = entry_id
        self._attr_name = name
        self._attr_unique_id = str(idx)
        self._idx = idx
        self._controller_unique_id = entry_data[CONF_CONTROLLER_UNIQUE_ID]
        self._device_name = device_name
        self._device_manufacturer = device_manufacturer
        self._device_model = device_model
        self._device_id = device_id
        self._device_area = device_area
        self._extra_state_attributes = dict(device_attributes)
        self._extra_state_attributes["item id"] = idx
        self._extra_state_attributes["parent item id"] = device_id

    @property
    def device_info(self) -> DeviceInfo:
        """Return info of parent Control4 device of entity."""
        entry_id = self._entry_id
        if entry_id is None and getattr(self.coordinator, "config_entry", None):
            entry_id = self.coordinator.config_entry.entry_id
        return DeviceInfo(
            identifiers={(DOMAIN, str(self._device_id))},
            manufacturer=self._device_manufacturer,
            model=self._device_model,
            name=self._device_name,
            suggested_area=self._device_area,
            **resolve_via_device_kwargs(
                self.hass, self._controller_unique_id, entry_id
            ),
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:  # type: ignore[override]
        """Return extra state attributes safely even when coordinator data is partial."""
        data = (self.coordinator.data or {}).get(self._idx)
        if isinstance(data, dict):
            self._extra_state_attributes.update(data)
        return self._extra_state_attributes

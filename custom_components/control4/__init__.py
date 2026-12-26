"""The Control4 integration."""

from __future__ import annotations

import asyncio
import logging
from functools import cached_property
from typing import Any
import random

from aiohttp import client_exceptions
from pyControl4.account import C4Account
from pyControl4.director import C4Director
from pyControl4.error_handling import BadCredentials, C4Exception, InvalidCategory
from pyControl4.websocket import C4Websocket

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_HOST,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_USERNAME,
    Platform,
    CONF_SCAN_INTERVAL,
)
from homeassistant.core import HomeAssistant
from homeassistant.core import ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady, ServiceValidationError
from homeassistant.helpers import aiohttp_client, config_validation as cv, device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator
import voluptuous as vol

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
    CONF_CONTROLLER_UNIQUE_ID,
    CONF_DIRECTOR,
    CONF_DIRECTOR_ALL_ITEMS,
    CONF_DIRECTOR_ALL_VARIABLES,
    CONF_DIRECTOR_MODEL,
    CONF_DIRECTOR_SW_VERSION,
    CONF_WEBSOCKET,
    CONF_UI_CONFIGURATION,
    DEFAULT_ALARM_AWAY_MODE,
    DEFAULT_ALARM_CUSTOM_BYPASS_MODE,
    DEFAULT_ALARM_HOME_MODE,
    DEFAULT_ALARM_NIGHT_MODE,
    DEFAULT_ALARM_VACATION_MODE,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    REFRESH_ATTEMPTS,
    REFRESH_RETRY_SEC,
    RETRY_BACKOFF_MAX_SEC,
    SERVICE_FIELD_COMMAND,
    SERVICE_FIELD_ITEM_ID,
    SERVICE_FIELD_PARAMS,
    SERVICE_SEND_COMMAND,
    SCHEDULE_REFRESH_ADVANCE_SEC,
)
from .director_utils import director_get_all_variables

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    Platform.LIGHT,
    Platform.ALARM_CONTROL_PANEL,
    Platform.BINARY_SENSOR,
    Platform.LOCK,
    Platform.MEDIA_PLAYER,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.FAN,
    Platform.CLIMATE,
    Platform.COVER,
]

SERVICE_SEND_COMMAND_SCHEMA = vol.Schema(
    {
        vol.Required(SERVICE_FIELD_COMMAND): vol.All(
            cv.string, lambda value: value.strip(), vol.Length(min=1)
        ),
        vol.Optional(SERVICE_FIELD_PARAMS, default={}): dict,
        vol.Optional(ATTR_ENTITY_ID): vol.All(
            vol.Any(cv.entity_id, [cv.entity_id]),
            lambda value: [value] if isinstance(value, str) else value,
        ),
        vol.Optional(SERVICE_FIELD_ITEM_ID): vol.All(
            vol.Any(vol.Coerce(int), [vol.Coerce(int)]),
            lambda value: [value] if isinstance(value, int) else value,
        ),
    },
    extra=vol.ALLOW_EXTRA,
)

async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Control4 from a config entry."""
    hass.data.setdefault(DOMAIN, {})
    entry_data = hass.data[DOMAIN].setdefault(entry.entry_id, {})
    config = entry.data

    await refresh_tokens(hass, entry)
    # Copy controller unique id from config to entry_data for use by entities
    entry_data[CONF_CONTROLLER_UNIQUE_ID] = config[CONF_CONTROLLER_UNIQUE_ID]
    entry_data["config_entry_id"] = entry.entry_id

    # Add Control4 controller to device registry
    try:
        controller_href = (await entry_data[CONF_ACCOUNT].get_account_controllers())[
            "href"
        ]
    except (client_exceptions.ClientError, asyncio.TimeoutError) as exception:
        raise ConfigEntryNotReady(exception) from exception

    try:
        entry_data[CONF_DIRECTOR_SW_VERSION] = await entry_data[
            CONF_ACCOUNT
        ].get_controller_os_version(controller_href)
    except (client_exceptions.ClientError, asyncio.TimeoutError) as exception:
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
    except (client_exceptions.ClientError, asyncio.TimeoutError) as exception:
        raise ConfigEntryNotReady(exception) from exception
    entry_data[CONF_DIRECTOR_ALL_ITEMS] = director_all_items

    # Get the variables of all items at once for platforms to use
    try:
        all_variables = await director_get_all_variables(hass, entry)
    except (
        client_exceptions.ClientError,
        asyncio.TimeoutError,
        C4Exception,
        ValueError,
    ) as exception:
        # Only show the type, since the message can contain the whole response
        raise ConfigEntryNotReady(
            f"Could not get variables from the Director ({type(exception).__name__})"
        ) from exception

    # The UI configuration is only available on OS 3 and later
    entry_data[CONF_UI_CONFIGURATION] = None
    if int(entry_data[CONF_DIRECTOR_SW_VERSION].split(".")[0]) >= 3:
        entry_data[CONF_UI_CONFIGURATION] = await entry_data[
            CONF_DIRECTOR
        ].get_ui_configuration()

    # Load options from config entry
    entry_data[CONF_SCAN_INTERVAL] = entry.options.get(
        CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
    )

    # Load options from config entry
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

    if not hass.services.has_service(DOMAIN, SERVICE_SEND_COMMAND):
        async def async_send_command_service(
            call: ServiceCall,
        ) -> ServiceResponse:
            return await _async_handle_send_command(hass, call)

        hass.services.async_register(
            DOMAIN,
            SERVICE_SEND_COMMAND,
            async_send_command_service,
            schema=SERVICE_SEND_COMMAND_SCHEMA,
            supports_response=SupportsResponse.OPTIONAL,
        )

    entry_data[CONF_DIRECTOR_ALL_VARIABLES] = all_variables
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    finally:
        # They are out of date from here on, since entities get updates by websocket
        del entry_data[CONF_DIRECTOR_ALL_VARIABLES]

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    entry_data = hass.data[DOMAIN][entry.entry_id]
    _LOGGER.debug("Disconnecting C4Websocket for config entry unload")
    await entry_data[CONF_WEBSOCKET].sio_disconnect()
    _LOGGER.debug("Cancelling scheduled token refresh for config entry unload")
    entry_data[CONF_CANCEL_TOKEN_REFRESH_CALLBACK]()

    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id)
        if (
            not hass.data[DOMAIN]
            and hass.services.has_service(DOMAIN, SERVICE_SEND_COMMAND)
        ):
            hass.services.async_remove(DOMAIN, SERVICE_SEND_COMMAND)
        _LOGGER.debug("Unloaded entry for %s", entry.entry_id)

    return unload_ok


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: ConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Allow deleting a device only if it is no longer in Control4."""
    if entry.state is not ConfigEntryState.LOADED:
        return False
    items = hass.data[DOMAIN][entry.entry_id][CONF_DIRECTOR_ALL_ITEMS]
    item_ids = {str(item["id"]) for item in items}
    # The controller's identifier is not a number, so it can never be deleted
    return all(
        domain == DOMAIN and identifier.isdecimal() and identifier not in item_ids
        for domain, identifier in device_entry.identifiers
    )


def _get_director(hass: HomeAssistant, config_entry_id: str | None = None) -> C4Director:
    """Get a Control4 director, auto-resolving when only one exists."""
    domain_data = hass.data.get(DOMAIN, {})
    if config_entry_id:
        entry_data = domain_data.get(config_entry_id, {})
    elif len(domain_data) == 1:
        entry_data = next(iter(domain_data.values()))
    else:
        raise ServiceValidationError(
            "No Control4 entries loaded" if not domain_data
            else "Multiple Control4 entries; use entity_id targeting"
        )
    director = entry_data.get(CONF_DIRECTOR)
    if director is None:
        raise ServiceValidationError("Control4 director is unavailable")
    return director


def _resolve_entity_target(hass: HomeAssistant, entity_id: str) -> tuple[C4Director, int]:
    """Resolve entity_id to (director, item_id)."""
    entity_entry = er.async_get(hass).async_get(entity_id)
    if entity_entry is None or not entity_entry.config_entry_id:
        raise ServiceValidationError(f"{entity_id}: not a Control4 entity")

    state = hass.states.get(entity_id)
    if state is None:
        raise ServiceValidationError(f"{entity_id}: state unavailable")

    try:
        item_id = int(state.attributes["item id"])
    except (KeyError, TypeError, ValueError):
        raise ServiceValidationError(f"{entity_id}: missing or invalid item id") from None

    return _get_director(hass, entity_entry.config_entry_id), item_id


async def _async_handle_send_command(
    hass: HomeAssistant, call: ServiceCall
) -> ServiceResponse:
    command = call.data[SERVICE_FIELD_COMMAND]

    params = call.data.get(SERVICE_FIELD_PARAMS, {})
    entity_ids = call.data.get(ATTR_ENTITY_ID, [])
    item_ids = call.data.get(SERVICE_FIELD_ITEM_ID, [])

    if entity_ids:
        targets = [_resolve_entity_target(hass, eid) for eid in entity_ids]
    elif item_ids:
        director = _get_director(hass)
        targets = [(director, iid) for iid in item_ids]
    else:
        raise ServiceValidationError("One of entity_id or item_id must be provided")

    for director, item_id in targets:
        await director.send_command(item_id, command, params)

    if call.return_response:
        return {"sent_count": len(targets)}
    return None


async def update_listener(hass, config_entry):
    """Update when config_entry options update."""
    _LOGGER.debug("Config entry was updated, rerunning setup")
    await hass.config_entries.async_reload(config_entry.entry_id)


async def get_items_of_category(hass: HomeAssistant, entry: ConfigEntry, category: str):
    """Return a list of all Control4 items with the specified category."""
    _LOGGER.debug("Getting items of category: %s", category)
    director = hass.data[DOMAIN][entry.entry_id][CONF_DIRECTOR]
    try:
        return_list = await director.get_all_items_by_category(category)
        return return_list
    except InvalidCategory as e:
        _LOGGER.warning(
            "Category %s does not exist on this Control4 system, \
                        entities from this domain will not be setup.",
            category,
            exc_info=True,
        )
        return []


async def refresh_tokens(hass: HomeAssistant, entry: ConfigEntry):
    """Store updated authentication and director tokens in hass.data, and schedule next token refresh."""
    config = entry.data
    verify_ssl_session = aiohttp_client.async_get_clientsession(hass)

    account = C4Account(
        config[CONF_USERNAME], config[CONF_PASSWORD], verify_ssl_session
    )
    try:
        await account.get_account_bearer_token()
    except (client_exceptions.ClientError, asyncio.TimeoutError) as exception:
        raise ConfigEntryNotReady(exception) from exception
    except BadCredentials as exception:
        raise ConfigEntryAuthFailed(exception) from exception

    controller_unique_id = config[CONF_CONTROLLER_UNIQUE_ID]
    try:
        director_token_dict = await account.get_director_bearer_token(controller_unique_id)
    except (client_exceptions.ClientError, asyncio.TimeoutError) as exception:
        raise ConfigEntryNotReady(exception) from exception
    no_verify_ssl_session = aiohttp_client.async_get_clientsession(
        hass, verify_ssl=False
    )

    director = C4Director(
        config[CONF_HOST], director_token_dict[CONF_TOKEN], no_verify_ssl_session
    )

    _LOGGER.debug("Saving new account and director tokens in hass data")
    entry_data = hass.data[DOMAIN][entry.entry_id]
    entry_data[CONF_ACCOUNT] = account
    entry_data[CONF_DIRECTOR] = director

    if not (
        CONF_WEBSOCKET in entry_data
        and isinstance(entry_data[CONF_WEBSOCKET], C4Websocket)
    ):
        _LOGGER.debug("First time setup, creating new C4Websocket object")
        connection_tracker = C4WebsocketConnectionTracker(hass, entry)
        websocket = C4Websocket(
            config[CONF_HOST],
            no_verify_ssl_session,
            connection_tracker.connect_callback,
            connection_tracker.disconnect_callback,
        )
        entry_data[CONF_WEBSOCKET] = websocket

        # Silence C4Websocket related loggers, that would otherwise spam INFO logs with debugging messages
        logging.getLogger("socketio.client").setLevel(logging.WARNING)
        logging.getLogger("engineio.client").setLevel(logging.WARNING)
        logging.getLogger("charset_normalizer").setLevel(logging.ERROR)

    _LOGGER.debug("Starting new WebSocket connection")
    try:
        await entry_data[CONF_WEBSOCKET].sio_connect(director.director_bearer_token)
    except Exception as exception:
        raise ConfigEntryNotReady(exception) from exception

    # Schedule refresh 5mins before expiry, but no sooner than 5mins from now
    delay = max(
        director_token_dict["validSeconds"] - SCHEDULE_REFRESH_ADVANCE_SEC,
        SCHEDULE_REFRESH_ADVANCE_SEC,
    )

    _LOGGER.debug(
        "Registering next token refresh in %s seconds",
        delay,
    )
    obj = RefreshTokensObject(hass, entry)
    entry_data[CONF_CANCEL_TOKEN_REFRESH_CALLBACK] = async_call_later(
        hass=hass,
        delay=delay,
        action=obj.refresh_tokens,
    )


class C4WebsocketConnectionTracker:
    """Object that provides callables to manually refresh entity states if the Control4 Websocket is disconnected/reconnected.

    pyControl4 does the reconnecting. It keeps a list of callbacks per item id
    (`C4Websocket.item_callbacks`), so each one is called on its own, and one failing never
    stops the rest.
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the state of the connection tracker object."""
        self.hass = hass
        self.entry = entry

        self._was_disconnected = False

    def _callbacks(self):
        """Every (item id, callback) pair registered on the websocket, list or single."""
        entry_data = self.hass.data.get(DOMAIN, {}).get(self.entry.entry_id)
        if not entry_data or CONF_WEBSOCKET not in entry_data:
            return []
        pairs = []
        for item_id, callbacks in list(entry_data[CONF_WEBSOCKET].item_callbacks.items()):
            if callable(callbacks):
                callbacks = [callbacks]
            for callback in list(callbacks):
                pairs.append((item_id, callback))
        return pairs

    async def connect_callback(self) -> None:
        """Manually refresh entity states when the Websocket is reconnected.

        This is after a connection drop, or after connecting again with a new token. Updates
        are missed in both cases.
        """
        if self._was_disconnected:
            _LOGGER.warning("Websocket connection to Control4 reestablished")
            self._was_disconnected = False
        elif not self._callbacks():
            # First connection, before any entities are added
            return

        # Refresh state of entities so they are not unavailable anymore
        for attempt in range(1, REFRESH_ATTEMPTS + 1):
            try:
                variables = await director_get_all_variables(self.hass, self.entry)
                break
            except Exception as exc:  # noqa: BLE001
                # Only log the type, since the message can contain the whole response
                _LOGGER.warning(
                    "Could not refresh Control4 entities after reconnecting (%s), attempt %s of %s",
                    type(exc).__name__,
                    attempt,
                    REFRESH_ATTEMPTS,
                )
            await asyncio.sleep(REFRESH_RETRY_SEC)
            # Lost again, so the next reconnect will refresh them
            if self._was_disconnected:
                return
        else:
            return
        if self._was_disconnected:
            return

        for item_id, callback in self._callbacks():
            message = {
                "evtName": "OnDataToUI",
                "iddevice": item_id,
                "data": variables.get(item_id, {}),
            }
            try:
                await callback(item_id, message)
            except Exception:  # noqa: BLE001
                _LOGGER.warning("Control4 item %s refresh callback failed", item_id, exc_info=True)

    async def disconnect_callback(self) -> None:
        """Detect a Websocket connection loss."""
        _LOGGER.warning(
            "Websocket connection to Control4 lost, attempting reconnection"
        )
        self._was_disconnected = True

        # Set all entities to unavailable, each on its own
        for item_id, callback in self._callbacks():
            try:
                await callback(item_id, False)
            except Exception:  # noqa: BLE001
                _LOGGER.warning("Control4 item %s unavailable callback failed", item_id, exc_info=True)


class RefreshTokensObject:
    """Object that provides a callable to refresh tokens."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize a RefreshTokensObject by storing the HomeAssistant and ConfigEntry objects required to run refresh_tokens()."""
        self.hass = hass
        self.entry = entry
        self.retries = 0

    async def refresh_tokens(self, datetime):
        """Call the refresh_tokens function to store updated authentication and director tokens in hass.data."""
        # unused datetime parameter is required, since Home Assistant will pass a datetime.datetime object as parameter when calling this function via async_call_later()
        return await self._refresh_token_with_retry()

    async def _refresh_token_with_retry(self):
        try:
            await refresh_tokens(self.hass, self.entry)
        except ConfigEntryNotReady:
            self._schedule_refresh_retry()

    def _schedule_refresh_retry(self):
        self.retries += 1
        # exponential backoff with jitter
        delay = random.uniform(0, min(2**self.retries, RETRY_BACKOFF_MAX_SEC))
        _LOGGER.warning("Token refresh failed, trying again in %s seconds", delay)
        entry_data = self.hass.data[DOMAIN][self.entry.entry_id]
        entry_data[CONF_CANCEL_TOKEN_REFRESH_CALLBACK] = async_call_later(
            hass=self.hass,
            delay=delay,
            action=self.refresh_tokens,
        )


class Control4Entity(Entity):
    """Base entity for Control4."""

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
        self._extra_state_attributes = device_attributes
        self._extra_state_attributes["item id"] = idx
        self._extra_state_attributes["parent item id"] = device_id
        # Disable polling
        self._attr_should_poll = False

    async def async_added_to_hass(self):
        """Add entity to hass. Register Websockets callbacks to receive entity state updates from Control4."""
        await super().async_added_to_hass()
        await self.hass.async_add_executor_job(
            self.entry_data[CONF_WEBSOCKET].add_item_callback,
            self._idx,
            self._update_callback,
        )
        _LOGGER.debug("Registering item id %s for callback", self._idx)
        await self.hass.async_add_executor_job(
            self.entry_data[CONF_WEBSOCKET].add_item_callback,
            self._device_id,
            self._update_callback,
        )
        _LOGGER.debug(
            "Registering parent device %s of item id %s for callback",
            self._device_id,
            self._idx,
        )

    async def async_will_remove_from_hass(self) -> None:
        """Entity being removed from hass. Unregister Control4 Websockets callbacks for this entity."""
        try:
            _LOGGER.debug("Deregistering callback for item id %s", self._idx)
            # Pass specific callback for selective removal
            self.entry_data[CONF_WEBSOCKET].remove_item_callback(self._idx, self._update_callback)
            _LOGGER.debug(
                "Deregistering callback for parent device %s of item id %s",
                self._device_id,
                self._idx,
            )
            self.entry_data[CONF_WEBSOCKET].remove_item_callback(self._device_id, self._update_callback)
        except KeyError:
            return

    async def _update_callback(self, device, message):
        """Update state attributes in hass after receiving a Websocket update for our item id/parent device id."""
        _LOGGER.debug(message)

        # Message will be False when a Websocket disconnect is detected
        if message is False:
            self._attr_available = False
        elif message["evtName"] == "OnDataToUI":
            self._attr_available = True
            data = message["data"]
            await self._data_to_extra_state_attributes(data)
        _LOGGER.debug("Message for device %s", device)
        self.async_write_ha_state()

    async def _data_to_extra_state_attributes(self, data) -> None:
        """Load data from Websocket update into extra_state_attributes."""
        if isinstance(data, dict):
            for key, value in data.items():
                if isinstance(value, dict):
                    for k, val in value.items():
                        self._extra_state_attributes[k] = val
                else:
                    self._extra_state_attributes[key.upper()] = value

    @cached_property
    def device_info(self) -> DeviceInfo:
        """Return info of parent Control4 device of entity."""
        controller = dr.async_get(self.hass).async_get_device_by_identifier(
            (DOMAIN, self._controller_unique_id),
            self.entry_data["config_entry_id"],
        )
        return DeviceInfo(
            identifiers={(DOMAIN, str(self._device_id))},
            manufacturer=self._device_manufacturer,
            model=self._device_model,
            name=self._device_name,
            via_device_id=controller.id if controller else None,
            suggested_area=self._device_area,
        )

    @property
    def extra_state_attributes(self) -> dict:  # type: ignore[override]
        """Return Extra state attributes."""
        return self._extra_state_attributes


class Control4CoordinatorEntity(CoordinatorEntity[Any]):
    """Base entity for Control4."""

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
        device_area: str,
        device_attributes: dict,
    ) -> None:
        """Initialize a Control4 entity."""
        super().__init__(coordinator)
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
        self._extra_state_attributes = device_attributes
        self._extra_state_attributes["item id"] = idx
        self._extra_state_attributes["parent item id"] = device_id

    @cached_property
    def device_info(self) -> DeviceInfo:
        """Return info of parent Control4 device of entity."""
        controller = dr.async_get(self.hass).async_get_device_by_identifier(
            (DOMAIN, self._controller_unique_id),
            self.entry_data["config_entry_id"],
        )
        return DeviceInfo(
            identifiers={(DOMAIN, str(self._device_id))},
            manufacturer=self._device_manufacturer,
            model=self._device_model,
            name=self._device_name,
            via_device_id=controller.id if controller else None,
            suggested_area=self._device_area,
        )

    @property
    def extra_state_attributes(self) -> dict:  # type: ignore[override]
        """Return Extra state attributes."""
        self._extra_state_attributes.update(self.coordinator.data[self._idx])
        return self._extra_state_attributes

"""Config flow for Control4 integration."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any
from urllib.parse import urlparse

from aiohttp.client_exceptions import ClientError
from pyControl4.account import C4Account
from pyControl4.director import C4Director
from pyControl4.error_handling import NotFound, Unauthorized
import voluptuous as vol

from homeassistant import config_entries, exceptions
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    CONF_USERNAME,
)
from homeassistant.core import callback
from homeassistant.helpers import aiohttp_client, config_validation as cv
from homeassistant.helpers.device_registry import format_mac

from .const import (
    CONF_ALARM_ARM_STATES,
    CONF_ALARM_AWAY_MODE,
    CONF_ALARM_CUSTOM_BYPASS_MODE,
    CONF_ALARM_HOME_MODE,
    CONF_ALARM_NIGHT_MODE,
    CONF_ALARM_VACATION_MODE,
    CONF_CONTROLLER_UNIQUE_ID,
    DEFAULT_ALARM_AWAY_MODE,
    DEFAULT_ALARM_CUSTOM_BYPASS_MODE,
    DEFAULT_ALARM_HOME_MODE,
    DEFAULT_ALARM_NIGHT_MODE,
    DEFAULT_ALARM_VACATION_MODE,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MIN_SCAN_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)

DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): str,
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
    }
)


def _schema_with_defaults(
    host: str = "", username: str = ""
) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_HOST, default=host): str,
            vol.Required(CONF_USERNAME, default=username): str,
            vol.Required(CONF_PASSWORD): str,
        }
    )


class Control4Validator:
    """Validates that config details can authenticate and communicate with Control4."""

    def __init__(self, host: str, username: str, password: str, hass: Any) -> None:
        """Initialize."""
        self.host = host
        self.username = username
        self.password = password
        self.controller_unique_id: str | None = None
        self.director_bearer_token: str | None = None
        self.hass = hass

    async def authenticate(self) -> bool:
        """Test if we can authenticate with the Control4 account API."""
        try:
            account_session = aiohttp_client.async_get_clientsession(self.hass)
            account = C4Account(self.username, self.password, account_session)
            await account.get_account_bearer_token()
            account_controllers = await account.get_account_controllers()
            self.controller_unique_id = account_controllers["controllerCommonName"]
            self.director_bearer_token = (
                await account.get_director_bearer_token(self.controller_unique_id)
            )["token"]
            return True
        except (Unauthorized, NotFound):
            return False

    async def connect_to_director(self) -> bool:
        """Test if we can connect to the local Control4 Director."""
        if self.director_bearer_token is None:
            _LOGGER.error("Director bearer token is not set")
            return False
        try:
            director_session = aiohttp_client.async_get_clientsession(
                self.hass, verify_ssl=False
            )
            director = C4Director(
                self.host, self.director_bearer_token, director_session
            )
            await director.get_all_item_info()
            return True
        except (Unauthorized, ClientError, TimeoutError):
            _LOGGER.error("Failed to connect to the Control4 controller")
            return False


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Control4."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the config flow."""
        super().__init__()
        self._discovered_host: str | None = None
        self._discovered_title: str | None = None

    async def _validate_input(
        self, user_input: dict[str, Any]
    ) -> tuple[dict[str, str], str | None]:
        errors: dict[str, str] = {}
        hub = Control4Validator(
            user_input[CONF_HOST],
            user_input[CONF_USERNAME],
            user_input[CONF_PASSWORD],
            self.hass,
        )
        try:
            if not await hub.authenticate():
                raise InvalidAuth
            if not await hub.connect_to_director():
                raise CannotConnect
        except InvalidAuth:
            errors["base"] = "invalid_auth"
        except CannotConnect:
            errors["base"] = "cannot_connect"
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Unexpected exception")
            errors["base"] = "unknown"

        return errors, hub.controller_unique_id

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> Any:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors, controller_unique_id = await self._validate_input(user_input)
            if not errors:
                assert controller_unique_id is not None
                mac = (controller_unique_id.split("_", 3))[2]
                formatted_mac = format_mac(mac)
                data = {
                    CONF_HOST: user_input[CONF_HOST],
                    CONF_USERNAME: user_input[CONF_USERNAME],
                    CONF_PASSWORD: user_input[CONF_PASSWORD],
                    CONF_CONTROLLER_UNIQUE_ID: controller_unique_id,
                }
                await self.async_set_unique_id(formatted_mac)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=controller_unique_id,
                    data=data,
                )

        return self.async_show_form(
            step_id="user",
            data_schema=_schema_with_defaults(host=self._discovered_host or ""),
            errors=errors,
        )

    async def async_step_ssdp(self, discovery_info: Any) -> Any:
        """Handle SSDP discovery of a Control4 Director."""
        host = urlparse(getattr(discovery_info, "ssdp_location", "") or "").hostname
        if not host:
            return self.async_abort(reason="cannot_connect")

        usn = getattr(discovery_info, "ssdp_usn", "") or ""
        # Try to extract controller common name / MAC from USN or UPnP metadata
        upnp = getattr(discovery_info, "upnp", None) or {}
        controller_name = upnp.get("friendlyName") or usn.split("::")[0]
        mac: str | None = None
        parts = controller_name.split("_")
        if len(parts) >= 3 and len(parts[2]) == 12:
            mac = format_mac(parts[2])

        if mac:
            await self.async_set_unique_id(mac)
            self._abort_if_unique_id_configured(updates={CONF_HOST: host})

        self._discovered_host = host
        self._discovered_title = controller_name or host
        self.context["title_placeholders"] = {
            "host": host,
            "name": self._discovered_title,
        }
        return await self.async_step_user()

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> Any:
        """Handle reconfiguration of host/credentials for an existing entry."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors, controller_unique_id = await self._validate_input(user_input)
            if not errors:
                assert controller_unique_id is not None
                mac = (controller_unique_id.split("_", 3))[2]
                formatted_mac = format_mac(mac)
                await self.async_set_unique_id(formatted_mac)
                self._abort_if_unique_id_mismatch()
                data = {
                    CONF_HOST: user_input[CONF_HOST],
                    CONF_USERNAME: user_input[CONF_USERNAME],
                    CONF_PASSWORD: user_input[CONF_PASSWORD],
                    CONF_CONTROLLER_UNIQUE_ID: controller_unique_id,
                }
                return self.async_update_reload_and_abort(entry, data_updates=data)

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_schema_with_defaults(
                host=entry.data.get(CONF_HOST, ""),
                username=entry.data.get(CONF_USERNAME, ""),
            ),
            errors=errors,
        )

    async def async_step_user_reauth(
        self, user_input: dict[str, Any] | None = None
    ) -> Any:
        """Handle a reauthentication request."""
        errors: dict[str, str] = {}
        reauth_entry = (
            self._get_reauth_entry()
            if hasattr(self, "_get_reauth_entry")
            else None
        )
        if user_input is not None:
            errors, controller_unique_id = await self._validate_input(user_input)
            if not errors:
                assert controller_unique_id is not None
                mac = (controller_unique_id.split("_", 3))[2]
                formatted_mac = format_mac(mac)
                data = {
                    CONF_HOST: user_input[CONF_HOST],
                    CONF_USERNAME: user_input[CONF_USERNAME],
                    CONF_PASSWORD: user_input[CONF_PASSWORD],
                    CONF_CONTROLLER_UNIQUE_ID: controller_unique_id,
                }
                _LOGGER.debug("Reauthentication occurring")
                if reauth_entry is not None and hasattr(
                    self, "async_update_reload_and_abort"
                ):
                    await self.async_set_unique_id(formatted_mac)
                    self._abort_if_unique_id_mismatch()
                    return self.async_update_reload_and_abort(
                        reauth_entry, data_updates=data
                    )
                existing_entry = await self.async_set_unique_id(formatted_mac)
                if existing_entry is None:
                    errors["base"] = "reauth_failed"
                else:
                    self.hass.config_entries.async_update_entry(
                        existing_entry, data=data
                    )
                    await self.hass.config_entries.async_reload(
                        existing_entry.entry_id
                    )
                    return self.async_abort(reason="reauth_successful")

        default_host = reauth_entry.data.get(CONF_HOST, "") if reauth_entry else ""
        default_user = reauth_entry.data.get(CONF_USERNAME, "") if reauth_entry else ""
        return self.async_show_form(
            step_id="user_reauth",
            data_schema=_schema_with_defaults(host=default_host, username=default_user),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any] | None = None
    ) -> Any:
        """Perform reauth upon an API authentication error."""
        return await self.async_step_user_reauth()

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> OptionsFlowHandler:
        """Get the options flow for this handler."""
        return OptionsFlowHandler(config_entry)


class OptionsFlowHandler(config_entries.OptionsFlow):
    """Handle an options flow for Control4."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        """Initialize options flow."""
        self._config_entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> Any:
        """Handle options flow."""
        if user_input is not None:
            _LOGGER.debug(user_input)
            return self.async_create_entry(title="", data=user_input)

        entry_data = self.hass.data.get(DOMAIN, {}).get(self._config_entry.entry_id)
        if not entry_data:
            # Entry is not currently loaded; still allow editing scan_interval safely
            data_schema = vol.Schema(
                {
                    vol.Optional(
                        CONF_SCAN_INTERVAL,
                        default=self._config_entry.options.get(
                            CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
                        ),
                    ): vol.All(cv.positive_int, vol.Clamp(min=MIN_SCAN_INTERVAL)),
                },
                required=False,
            )
            return self.async_show_form(step_id="init", data_schema=data_schema)

        arm_state_choices = set(entry_data.get(CONF_ALARM_ARM_STATES, [])) or {
            DEFAULT_ALARM_AWAY_MODE
        }
        has_security = any(
            x.strip() and x.strip() != DEFAULT_ALARM_AWAY_MODE
            for x in arm_state_choices
        )

        if has_security:
            sorted_choices = sorted(arm_state_choices)
            data_schema = vol.Schema(
                {
                    vol.Optional(
                        CONF_SCAN_INTERVAL,
                        default=self._config_entry.options.get(
                            CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
                        ),
                    ): vol.All(cv.positive_int, vol.Clamp(min=MIN_SCAN_INTERVAL)),
                    vol.Optional(
                        CONF_ALARM_AWAY_MODE,
                        default=self._config_entry.options.get(
                            CONF_ALARM_AWAY_MODE,
                            entry_data.get(
                                CONF_ALARM_AWAY_MODE, DEFAULT_ALARM_AWAY_MODE
                            ),
                        ),
                    ): vol.In(sorted_choices),
                    vol.Optional(
                        CONF_ALARM_HOME_MODE,
                        default=self._config_entry.options.get(
                            CONF_ALARM_HOME_MODE,
                            entry_data.get(
                                CONF_ALARM_HOME_MODE, DEFAULT_ALARM_HOME_MODE
                            ),
                        ),
                    ): vol.In(sorted_choices),
                    vol.Optional(
                        CONF_ALARM_NIGHT_MODE,
                        default=self._config_entry.options.get(
                            CONF_ALARM_NIGHT_MODE,
                            entry_data.get(
                                CONF_ALARM_NIGHT_MODE, DEFAULT_ALARM_NIGHT_MODE
                            ),
                        ),
                    ): vol.In(sorted_choices),
                    vol.Optional(
                        CONF_ALARM_CUSTOM_BYPASS_MODE,
                        default=self._config_entry.options.get(
                            CONF_ALARM_CUSTOM_BYPASS_MODE,
                            entry_data.get(
                                CONF_ALARM_CUSTOM_BYPASS_MODE,
                                DEFAULT_ALARM_CUSTOM_BYPASS_MODE,
                            ),
                        ),
                    ): vol.In(sorted_choices),
                    vol.Optional(
                        CONF_ALARM_VACATION_MODE,
                        default=self._config_entry.options.get(
                            CONF_ALARM_VACATION_MODE,
                            entry_data.get(
                                CONF_ALARM_VACATION_MODE, DEFAULT_ALARM_VACATION_MODE
                            ),
                        ),
                    ): vol.In(sorted_choices),
                },
                required=False,
            )
        else:
            data_schema = vol.Schema(
                {
                    vol.Optional(
                        CONF_SCAN_INTERVAL,
                        default=self._config_entry.options.get(
                            CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
                        ),
                    ): vol.All(cv.positive_int, vol.Clamp(min=MIN_SCAN_INTERVAL)),
                },
                required=False,
            )
        return self.async_show_form(step_id="init", data_schema=data_schema)


class CannotConnect(exceptions.HomeAssistantError):
    """Error to indicate we cannot connect."""


class InvalidAuth(exceptions.HomeAssistantError):
    """Error to indicate there is invalid auth."""

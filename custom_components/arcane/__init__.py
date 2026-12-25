"""The Arcane integration."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, CONF_URL, CONF_VERIFY_SSL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import ArcaneClient
from .const import DOMAIN
from .coordinator import ArcaneCoordinator
from .entity import container_identifier, environment_identifier, project_identifier

_LOGGER = logging.getLogger(__name__)

type ArcaneConfigEntry = ConfigEntry[ArcaneCoordinator]

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.UPDATE,
]


async def async_setup_entry(hass: HomeAssistant, entry: ArcaneConfigEntry) -> bool:
    """Set up Arcane from a config entry."""
    verify_ssl = entry.data.get(CONF_VERIFY_SSL, True)
    # Plain http has no certificate to verify, so the option means nothing there.
    if not verify_ssl and entry.data[CONF_URL].startswith("https://"):
        _LOGGER.warning(
            "Certificate verification is disabled for %s. The API key is sent "
            "over a connection that is not authenticated",
            entry.data[CONF_URL],
        )

    try:
        client = ArcaneClient(
            async_get_clientsession(hass, verify_ssl=verify_ssl),
            entry.data[CONF_URL],
            entry.data[CONF_API_KEY],
        )
    except ValueError as err:
        raise ConfigEntryError(str(err)) from err

    coordinator = ArcaneCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ArcaneConfigEntry) -> bool:
    """Unload a config entry."""
    # The repair about missing permissions belongs to this entry. It is raised
    # again on the first refresh after a reload, and an entry on its way out
    # should not leave one behind.
    entry.runtime_data.async_clear_permission_issue()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_options_updated(hass: HomeAssistant, entry: ArcaneConfigEntry) -> None:
    """Reload the entry so changed options take effect."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    entry: ArcaneConfigEntry,
    device_entry: dr.DeviceEntry,
) -> bool:
    """Allow removing devices for resources Arcane no longer reports."""
    entry_id = entry.entry_id
    known: set[str] = set()
    for environment_id, environment in entry.runtime_data.data.environments.items():
        known.add(environment_identifier(entry_id, environment_id))
        known.update(
            container_identifier(entry_id, environment_id, name)
            for name in environment.containers
        )
        known.update(
            project_identifier(entry_id, environment_id, project_id)
            for project_id in environment.projects
        )

    return not any(
        identifier in known
        for domain, identifier in device_entry.identifiers
        if domain == DOMAIN
    )

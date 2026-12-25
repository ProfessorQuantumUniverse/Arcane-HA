"""Device identifiers, and the devices of what is gone from Arcane."""

from __future__ import annotations

import logging
from time import monotonic
from typing import Final

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr

from .const import DOMAIN
from .models import ArcaneData, ArcaneEnvironment

_LOGGER = logging.getLogger(__name__)

# How long something has to be gone before its device is removed. Recreating a
# container or redeploying a project makes it disappear for a moment as well.
STALE_AFTER: Final = 3600


def environment_identifier(entry_id: str, environment_id: str) -> str:
    """Return the device identifier of an environment."""
    return f"{entry_id}_{environment_id}"


def project_identifier(entry_id: str, environment_id: str, project_id: str) -> str:
    """Return the device identifier of a compose project."""
    return f"{environment_identifier(entry_id, environment_id)}_project_{project_id}"


def container_identifier(entry_id: str, environment_id: str, name: str) -> str:
    """Return the device identifier of a container."""
    return f"{environment_identifier(entry_id, environment_id)}_container_{name}"


def known_identifiers(entry_id: str, data: ArcaneData) -> set[str]:
    """Return the identifier of every device Arcane currently reports."""
    known: set[str] = set()
    for environment_id, environment in data.environments.items():
        known.add(environment_identifier(entry_id, environment_id))
        known.update(
            container_identifier(entry_id, environment_id, name)
            for name in environment.containers
        )
        known.update(
            project_identifier(entry_id, environment_id, project_id)
            for project_id in environment.projects
        )
    return known


def _identifier(device: dr.DeviceEntry | None) -> str:
    """Return the identifier this integration gave a device."""
    if device is None:
        return ""
    return next((value for domain, value in device.identifiers if domain == DOMAIN), "")


class StaleDevices:
    """Remove the devices of containers and projects that are gone for good.

    A device only counts as gone while Arcane answers for its environment and
    leaves it out. An environment that is offline, a refused call or a part
    that is not polled says nothing about what exists. Stopping a project
    removes its containers, so those are kept until it runs again.
    """

    def __init__(self, hass: HomeAssistant, entry_id: str, interval: float) -> None:
        """Initialize the tracking for one config entry."""
        self._hass = hass
        self._entry_id = entry_id
        # At least two answers in a row have to leave a device out.
        self._grace = max(STALE_AFTER, 2 * interval)
        self._missing_since: dict[str, float] = {}
        # The project each container was last seen in, by device identifier.
        self._project_of: dict[str, str] = {}

    @callback
    def async_update(self, data: ArcaneData) -> None:
        """Remove what has been missing for long enough."""
        registry = dr.async_get(self._hass)
        now = monotonic()
        self._remember_projects(data)
        known = known_identifiers(self._entry_id, data)
        missing: dict[str, float] = {}
        for device in dr.async_entries_for_config_entry(registry, self._entry_id):
            identifier = _identifier(device)
            if identifier in known or not self._is_gone(registry, device, data):
                continue
            since = self._missing_since.get(device.id, now)
            if now - since < self._grace:
                missing[device.id] = since
                continue
            _LOGGER.info(
                "Removing %s, which Arcane no longer reports",
                device.name_by_user or device.name,
            )
            self._project_of.pop(identifier, None)
            registry.async_remove_device(device.id)
        self._missing_since = missing

    def _remember_projects(self, data: ArcaneData) -> None:
        """Note the project of every container, for when the container is gone."""
        for environment_id, environment in data.environments.items():
            for name, container in environment.containers.items():
                identifier = container_identifier(self._entry_id, environment_id, name)
                project_id = environment.project_id_for(container.project)
                if project_id is not None:
                    self._project_of[identifier] = project_id
                elif "projects" in environment.loaded:
                    self._project_of.pop(identifier, None)

    def _is_gone(
        self, registry: dr.DeviceRegistry, device: dr.DeviceEntry, data: ArcaneData
    ) -> bool:
        """Return whether Arcane answered and left out an unknown device."""
        identifier = _identifier(device)
        for environment_id, environment in data.environments.items():
            base = environment_identifier(self._entry_id, environment_id)
            if identifier.startswith(f"{base}_project_"):
                return "projects" in environment.loaded
            if identifier.startswith(f"{base}_container_"):
                if "containers" not in environment.loaded:
                    return False
                project_id = self._project_of.get(identifier)
                if project_id is None and device.via_device_id:
                    # Not seen since the start, but its device may be nested.
                    parent = _identifier(registry.async_get(device.via_device_id))
                    prefix = f"{base}_project_"
                    if parent.startswith(prefix):
                        project_id = parent.removeprefix(prefix)
                return not self._waits_for_project(environment, project_id)
        return False

    @staticmethod
    def _waits_for_project(
        environment: ArcaneEnvironment, project_id: str | None
    ) -> bool:
        """Return whether a container may come back with its project."""
        if project_id is None:
            return False
        if "projects" not in environment.loaded:
            return True
        project = environment.projects.get(project_id)
        return project is not None and not project.is_running

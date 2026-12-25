"""Data update coordinator for the Arcane integration."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from time import monotonic
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    ArcaneAuthenticationError,
    ArcaneClient,
    ArcaneConnectionError,
    ArcaneError,
    ArcanePermissionError,
)
from .const import (
    CONF_CONTAINER_STATS,
    CONF_ENVIRONMENTS,
    CONF_EVENTS,
    CONF_HOST_STATS,
    CONF_INCLUDE_HIDDEN,
    CONF_INCLUDE_INTERNAL,
    CONF_MONITOR_CONTAINERS,
    CONF_MONITOR_PROJECTS,
    CONF_MONITOR_RESOURCES,
    CONF_REMOVE_STALE,
    CONF_UPDATE_ENTITIES,
    DEFAULT_OPTIONS,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    EVENT_CONTAINER_HEALTH,
    EVENT_CONTAINER_STATE,
    EVENT_PROJECT_STATE,
    EXIT_CODE_SIGKILL,
    LOCAL_ENVIRONMENT_ID,
    STATE_RUNNING,
)
from .devices import StaleDevices
from .models import (
    ArcaneAgent,
    ArcaneContainer,
    ArcaneData,
    ArcaneEnvironment,
    ArcaneHostStats,
    ArcaneProject,
    ArcaneVersion,
)
from .permissions import (
    PERM_CONTAINERS_READ,
    POLL_PERMISSIONS,
    RequiredPermissions,
    format_permissions,
    required_permissions,
)

if TYPE_CHECKING:
    from . import ArcaneConfigEntry

_LOGGER = logging.getLogger(__name__)

# These change rarely, and Docker has to walk its whole storage for some of
# them, so an answer is used for a while instead of being asked for every time.
SLOW_CALLS = frozenset({"images", "volumes", "networks", "docker", "version"})
SLOW_INTERVAL = 300

# How long to go without the measurements of an environment that failed them.
STATS_RETRY_AFTER = 300

type Call = Callable[[], Awaitable[Any]]


@dataclass(slots=True)
class _Answer:
    """The last answer to one call."""

    value: Any
    at: float
    #: Whether it already stood in for a failed call.
    reused: bool = False


@dataclass(frozen=True, slots=True)
class _StatsPause:
    """Why and until when an environment is not asked for measurements."""

    until: float
    denied: bool


class ArcaneCoordinator(DataUpdateCoordinator[ArcaneData]):
    """Poll one Arcane instance and the environments it exposes."""

    config_entry: ArcaneConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        client: ArcaneClient,
    ) -> None:
        """Initialize the coordinator."""
        interval = config_entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=interval),
            # The snapshots compare by value, so the entities are only written
            # when something changed.
            always_update=False,
        )
        self.client = client
        # Permissions Arcane refused, so the missing ones can be named instead
        # of only leaving a sensor empty. The polled ones are rebuilt on every
        # refresh; a refused button press is remembered until the entry is
        # reloaded, because nothing polls it again.
        self._denied_polling: set[str] = set()
        self._denied_actions: set[str] = set()
        # The last answers of every environment, by the name of the call.
        self._answers: dict[str, dict[str, _Answer]] = {}
        self._stats_paused: dict[str, _StatsPause] = {}
        self._stale_devices = StaleDevices(hass, config_entry.entry_id, interval)

    def option(self, key: str) -> Any:
        """Return an option of the config entry, or its default."""
        return self.config_entry.options.get(key, DEFAULT_OPTIONS[key])

    @property
    def required_permissions(self) -> RequiredPermissions:
        """Return the permissions the options in use need."""
        return required_permissions(self.config_entry.options, self.client.generation)

    @property
    def missing_permissions(self) -> list[str]:
        """Return the permissions Arcane has refused, in the order listed."""
        denied = self._denied_polling | self._denied_actions
        listed = [
            permission
            for permission in self.required_permissions.all
            if permission in denied
        ]
        # A refused call whose permission the options do not ask for should
        # still be reported rather than swallowed.
        return listed + sorted(denied.difference(listed))

    def async_note_denied(self, permission: str) -> None:
        """Remember that Arcane refused an action for lack of a permission."""
        if permission not in self._denied_actions:
            self._denied_actions.add(permission)
            self._async_update_permission_issue()

    @property
    def _permission_issue_id(self) -> str:
        """Return the ID of the repair that lists the missing permissions."""
        return f"missing_permissions_{self.config_entry.entry_id}"

    def async_clear_permission_issue(self) -> None:
        """Drop the repair, for an entry that is being unloaded."""
        ir.async_delete_issue(self.hass, DOMAIN, self._permission_issue_id)

    def _async_update_permission_issue(self) -> None:
        """Raise or drop the repair that lists the missing permissions."""
        issue_id = self._permission_issue_id
        if not (missing := self.missing_permissions):
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="missing_permissions",
            translation_placeholders={
                "name": self.config_entry.title,
                "permissions": format_permissions(missing),
            },
        )

    async def async_refresh_after_action(self) -> None:
        """Refresh everything, as an action may have changed any of it."""
        for answers in self._answers.values():
            for name in SLOW_CALLS & answers.keys():
                answers[name].at = float("-inf")
        await self.async_request_refresh()

    async def _async_update_data(self) -> ArcaneData:
        """Fetch a snapshot of the Arcane instance."""
        self._denied_polling = set()
        try:
            version_info = await self.client.async_get_version()
            environments = await self.client.async_get_environments()
        except ArcaneAuthenticationError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except ArcaneError as err:
            raise UpdateFailed(str(err)) from err

        selected: list[str] = self.option(CONF_ENVIRONMENTS)
        wanted = [
            environment
            for environment in environments
            if environment.get("id") is not None
            and environment.get("enabled", True)
            and (not selected or str(environment["id"]) in selected)
        ]

        results = await asyncio.gather(
            *(self._async_update_environment(item, version_info) for item in wanted)
        )

        data = ArcaneData(
            version=version_info.get("currentVersion"),
            environments={item.id: item for item in results},
        )
        self._answers = {
            key: answers
            for key, answers in self._answers.items()
            if key in data.environments
        }
        if self.option(CONF_EVENTS):
            self._fire_events(data)
        if self.option(CONF_REMOVE_STALE):
            self._stale_devices.async_update(data)
        self._async_update_permission_issue()
        return data

    def _environment_calls(self, environment_id: str) -> dict[str, Call]:
        """Return the requests to make for one environment, by result name.

        Only what the options ask for is requested, so switching a part off
        stops its traffic instead of only hiding its entities.
        """
        client = self.client
        calls: dict[str, Call] = {}
        if self.option(CONF_MONITOR_CONTAINERS):
            calls["containers"] = partial(self._async_get_containers, environment_id)
        if self.option(CONF_MONITOR_PROJECTS):
            calls["projects"] = partial(client.async_get_projects, environment_id)
        if self.option(CONF_MONITOR_RESOURCES):
            calls["images"] = partial(client.async_get_image_counts, environment_id)
            calls["volumes"] = partial(client.async_get_volume_counts, environment_id)
            calls["networks"] = partial(client.async_get_network_counts, environment_id)
            calls["docker"] = partial(client.async_get_docker_info, environment_id)
        if self.option(CONF_HOST_STATS):
            calls["host"] = partial(client.async_get_host_stats, environment_id)
        if self.option(CONF_UPDATE_ENTITIES) and environment_id != LOCAL_ENVIRONMENT_ID:
            # The local environment is the instance that was already asked for
            # its version, so only remote ones cost a request here.
            calls["version"] = partial(
                client.async_get_environment_version, environment_id
            )
        return calls

    async def _async_get_containers(self, environment_id: str) -> list[dict[str, Any]]:
        """Return the containers, with their CPU and memory when asked for.

        Arcane refuses the whole list when the key may not read the
        measurements, and fails it when it could not take them. Neither should
        cost the containers themselves, so the plain list is fetched instead.
        """
        include = {
            "include_internal": self.option(CONF_INCLUDE_INTERNAL),
            "include_hidden": self.option(CONF_INCLUDE_HIDDEN),
        }
        plain = partial(self.client.async_get_containers, environment_id, **include)
        if not self.option(CONF_CONTAINER_STATS):
            return await plain()

        pause = self._stats_paused.get(environment_id)
        if pause is None or monotonic() >= pause.until:
            self._stats_paused.pop(environment_id, None)
            try:
                return await plain(include_stats=True)
            except ArcaneAuthenticationError:
                raise
            except ArcaneError as err:
                _LOGGER.debug(
                    "No container statistics for environment %s: %s",
                    environment_id,
                    err,
                )
                pause = _StatsPause(
                    until=monotonic() + STATS_RETRY_AFTER,
                    denied=isinstance(err, ArcanePermissionError),
                )
        containers = await plain()
        # Only now is it clear that listing works, so that the measurements are
        # what failed. They are left alone for a while instead of costing every
        # refresh a second request.
        self._stats_paused[environment_id] = pause
        if pause.denied:
            self._denied_polling.add(PERM_CONTAINERS_READ)
        return containers

    def _note_denied_polling(self, results: dict[str, Any]) -> None:
        """Remember the permissions this refresh was refused."""
        self._denied_polling.update(
            POLL_PERMISSIONS[name]
            for name, result in results.items()
            if isinstance(result, ArcanePermissionError) and name in POLL_PERMISSIONS
        )

    @staticmethod
    def _reraise_fatal(results: dict[str, Any]) -> None:
        """Let an expired key and anything unexpected fail the whole refresh."""
        for result in results.values():
            if isinstance(result, ArcaneAuthenticationError):
                raise ConfigEntryAuthFailed(str(result))
            if isinstance(result, BaseException) and not isinstance(
                result, ArcaneError
            ):
                raise result

    async def _async_fetch(self, environment_id: str) -> tuple[dict[str, Any], bool]:
        """Return the result of every call, and whether the environment answered.

        What rarely changes is only asked for now and then. A call that fails
        once is answered with what it returned last, so that a single hiccup
        does not make every entity unavailable for one update.
        """
        calls = self._environment_calls(environment_id)
        if not calls:
            return {}, True
        answers = self._answers.setdefault(environment_id, {})
        now = monotonic()
        recent = {
            name
            for name in SLOW_CALLS & calls.keys() & answers.keys()
            if now - answers[name].at < SLOW_INTERVAL
        }
        if len(recent) == len(calls):
            # Something has to be asked to tell whether the environment is up.
            recent = set()

        due = [name for name in calls if name not in recent]
        results: dict[str, Any] = dict(
            zip(
                due,
                await asyncio.gather(
                    *(calls[name]() for name in due), return_exceptions=True
                ),
                strict=True,
            )
        )
        self._reraise_fatal(results)
        self._note_denied_polling(results)
        # Arcane answered at least once, so the environment itself is up even
        # if some of the calls were refused.
        reachable = any(
            not isinstance(result, ArcaneError) for result in results.values()
        )

        for name, result in results.items():
            if not isinstance(result, ArcaneError):
                answers[name] = _Answer(result, now)
        for name in recent:
            if reachable:
                results[name] = answers[name].value
                answers[name].reused = False
            else:
                results[name] = ArcaneConnectionError("The environment did not answer")
        for name, result in results.items():
            if isinstance(result, ArcaneError):
                results[name] = self._stand_in(answers, name, result)
        return results, reachable

    @staticmethod
    def _stand_in(answers: dict[str, _Answer], name: str, error: ArcaneError) -> Any:
        """Return the last answer in place of an error, but only once in a row."""
        last = answers.get(name)
        if last is None or last.reused or isinstance(error, ArcanePermissionError):
            answers.pop(name, None)
            return error
        _LOGGER.debug("Keeping the last %s for one update: %s", name, error)
        last.reused = True
        return last.value

    async def _async_update_environment(
        self, payload: dict[str, Any], version_info: dict[str, Any]
    ) -> ArcaneEnvironment:
        """Fetch the resources of a single environment.

        Every resource is fetched on its own: a remote environment can be
        unreachable, and an API key may be allowed to list containers but not
        volumes. Neither should fail the refresh of the whole instance, so a
        failure only leaves the affected part of the environment empty.
        """
        environment_id = str(payload["id"])
        environment = ArcaneEnvironment(
            id=environment_id,
            name=str(payload.get("name") or f"Environment {environment_id}"),
            status=str(payload.get("status") or "unknown"),
            enabled=bool(payload.get("enabled", True)),
            agent=(
                ArcaneAgent.from_api(payload)
                if environment_id != LOCAL_ENVIRONMENT_ID
                else None
            ),
        )

        results, environment.reachable = await self._async_fetch(environment_id)
        environment.loaded = {
            name
            for name, result in results.items()
            if not isinstance(result, ArcaneError)
        }
        self._apply_results(environment, results, version_info)
        return environment

    def _apply_results(
        self,
        environment: ArcaneEnvironment,
        results: dict[str, Any],
        version_info: dict[str, Any],
    ) -> None:
        """Fill an environment with whatever the requests brought back."""
        environment_id = environment.id

        def value(name: str, default: Any) -> Any:
            return self._value(results.get(name), environment_id, default)

        environment.containers = {
            container.name: container
            for container in (
                ArcaneContainer.from_api(item) for item in value("containers", [])
            )
            if container.name
        }
        environment.projects = {
            project.id: project
            for project in (
                ArcaneProject.from_api(item) for item in value("projects", [])
            )
            if project.id
        }
        environment.image_counts = value("images", {})
        environment.volume_counts = value("volumes", {})
        environment.network_counts = value("networks", {})
        environment.docker_version = value("docker", {}).get("ServerVersion")
        if host := value("host", {}):
            environment.host_stats = ArcaneHostStats.from_api(host)
        if self.option(CONF_UPDATE_ENTITIES):
            version = (
                version_info
                if environment_id == LOCAL_ENVIRONMENT_ID
                else value("version", {})
            )
            if version:
                environment.arcane_version = ArcaneVersion.from_api(version)

    def _fire_events(self, data: ArcaneData) -> None:
        """Announce what changed since the previous refresh on the event bus.

        Nothing is fired for the first refresh or for a resource that has just
        appeared: neither is a change a user could act on.
        """
        if (previous := self.data) is None:
            return

        for environment_id, environment in data.environments.items():
            if (was := previous.environments.get(environment_id)) is None:
                continue
            shared = {
                "environment_id": environment_id,
                "environment": environment.name,
            }

            for name, container in environment.containers.items():
                if (before := was.containers.get(name)) is None:
                    continue
                if before.state != container.state:
                    crashed = (
                        before.state == STATE_RUNNING
                        and not container.is_running
                        and bool(container.exit_code)
                    )
                    self.hass.bus.async_fire(
                        EVENT_CONTAINER_STATE,
                        {
                            **shared,
                            "container": name,
                            "state": container.state,
                            "previous_state": before.state,
                            "exit_code": container.exit_code,
                            "crashed": crashed,
                            "oom_killed": crashed
                            and container.exit_code == EXIT_CODE_SIGKILL,
                        },
                    )
                if before.health != container.health and container.health is not None:
                    self.hass.bus.async_fire(
                        EVENT_CONTAINER_HEALTH,
                        {
                            **shared,
                            "container": name,
                            "health": container.health,
                            "previous_health": before.health,
                        },
                    )

            for project_id, project in environment.projects.items():
                before_project = was.projects.get(project_id)
                if before_project is None or before_project.status == project.status:
                    continue
                self.hass.bus.async_fire(
                    EVENT_PROJECT_STATE,
                    {
                        **shared,
                        "project": project.name,
                        "project_id": project_id,
                        "status": project.status,
                        "previous_status": before_project.status,
                    },
                )

    @staticmethod
    def _value(result: Any, environment_id: str, default: Any) -> Any:
        """Return a gathered result, or the default if the call failed."""
        if result is None:
            return default
        if isinstance(result, ArcaneError):
            _LOGGER.debug("Skipping part of environment %s: %s", environment_id, result)
            return default
        return result

"""Tests for the Arcane entity platforms."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from homeassistant.components.update import UpdateEntityFeature
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_SCAN_INTERVAL,
    STATE_OFF,
    STATE_ON,
    STATE_UNKNOWN,
)
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.arcane import async_remove_config_entry_device
from custom_components.arcane.api import (
    ApiGeneration,
    ArcaneAuthenticationError,
    ArcaneConnectionError,
    ArcanePermissionError,
    ArcaneResponseError,
)
from custom_components.arcane.const import (
    CONF_ALLOW_CONTROL,
    CONF_CONTAINER_STATS,
    CONF_ENTITY_PREFIX,
    CONF_ENVIRONMENTS,
    CONF_EVENTS,
    CONF_HOST_STATS,
    CONF_MONITOR_PROJECTS,
    CONF_MONITOR_RESOURCES,
    CONF_NEST_CONTAINERS,
    CONF_PRUNE_BUTTON,
    CONF_REDEPLOY_BUTTONS,
    CONF_UPDATE_ENTITIES,
    EVENT_CONTAINER_HEALTH,
    EVENT_CONTAINER_STATE,
    EVENT_PROJECT_STATE,
)
from tests.conftest import CONTAINERS_PAYLOAD, PROJECTS_PAYLOAD


async def _setup(
    hass: HomeAssistant, entry: MockConfigEntry, options: dict | None = None
) -> None:
    """Set up the integration and wait for the platforms."""
    entry.add_to_hass(hass)
    if options:
        hass.config_entries.async_update_entry(entry, options=options)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_setup_and_states(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Environments, containers and projects turn into entities."""
    await _setup(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED

    assert hass.states.get("sensor.local_containers_running").state == "2"
    assert hass.states.get("sensor.local_containers_stopped").state == "1"
    assert hass.states.get("sensor.local_containers").state == "3"
    assert hass.states.get("sensor.local_container_updates_available").state == "1"
    assert hass.states.get("sensor.local_projects_running").state == "1"
    assert hass.states.get("sensor.local_images").state == "12"
    assert hass.states.get("sensor.local_unused_volumes").state == "1"
    assert hass.states.get("sensor.local_networks").state == "4"
    assert hass.states.get("binary_sensor.local_online").state == STATE_ON

    assert hass.states.get("sensor.container_homeassistant_state").state == "running"
    assert (
        hass.states.get("binary_sensor.container_homeassistant_running").state
        == STATE_ON
    )
    assert (
        hass.states.get("binary_sensor.container_homeassistant_update_available").state
        == STATE_ON
    )
    assert hass.states.get("switch.container_homeassistant").state == STATE_ON
    assert hass.states.get("switch.container_whoami").state == STATE_OFF

    assert hass.states.get("sensor.project_smarthome_status").state == "running"
    assert hass.states.get("sensor.project_smarthome_services_running").state == "2"
    assert hass.states.get("switch.project_smarthome").state == STATE_ON


async def test_docker_version_sensor_is_disabled_by_default(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """The Docker version is diagnostic and stays off unless enabled."""
    await _setup(hass, mock_config_entry)

    assert hass.states.get("sensor.local_docker_version") is None


@pytest.mark.parametrize(
    ("service", "action"),
    [("turn_on", "start"), ("turn_off", "stop")],
)
async def test_container_switch(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    service: str,
    action: str,
) -> None:
    """The container switch maps onto the Arcane container actions."""
    await _setup(hass, mock_config_entry)

    await hass.services.async_call(
        "switch",
        service,
        {ATTR_ENTITY_ID: "switch.container_homeassistant"},
        blocking=True,
    )

    mock_client.async_container_action.assert_awaited_once_with("0", "c1ffee", action)


async def test_project_switch_and_button(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Project switches deploy and stop, the button restarts."""
    await _setup(hass, mock_config_entry)

    await hass.services.async_call(
        "switch",
        "turn_off",
        {ATTR_ENTITY_ID: "switch.project_smarthome"},
        blocking=True,
    )
    mock_client.async_project_action.assert_awaited_once_with("0", "smarthome", "down")

    mock_client.async_project_action.reset_mock()
    await hass.services.async_call(
        "button",
        "press",
        {ATTR_ENTITY_ID: "button.project_smarthome_restart"},
        blocking=True,
    )
    mock_client.async_project_action.assert_awaited_once_with(
        "0", "smarthome", "restart"
    )


async def test_new_container_is_added_on_refresh(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Containers created after setup show up on the next refresh."""
    await _setup(hass, mock_config_entry)
    assert hass.states.get("switch.container_newcomer") is None

    mock_client.async_get_containers.return_value = [
        *mock_client.async_get_containers.return_value,
        {
            "id": "beef",
            "names": ["/newcomer"],
            "image": "alpine:latest",
            "created": 1735689600,
            "state": "running",
            "status": "Up 1 second",
            "labels": {},
        },
    ]
    await mock_config_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert hass.states.get("switch.container_newcomer").state == STATE_ON


async def test_unreachable_environment_stays_available(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """A failing environment is reported as offline, not as a failed refresh."""
    error = ArcaneConnectionError("down")
    for call in (
        mock_client.async_get_containers,
        mock_client.async_get_projects,
        mock_client.async_get_image_counts,
        mock_client.async_get_volume_counts,
        mock_client.async_get_network_counts,
        mock_client.async_get_docker_info,
    ):
        call.side_effect = error

    await _setup(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("binary_sensor.local_online").state == STATE_OFF
    # Nothing is known about the containers, which is not the same as none.
    assert hass.states.get("sensor.local_containers").state == "unknown"


async def test_missing_permission_only_drops_that_resource(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """A key without volumes:list keeps every other entity working."""
    mock_client.async_get_volume_counts.side_effect = ArcanePermissionError("nope")

    await _setup(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("binary_sensor.local_online").state == STATE_ON
    assert hass.states.get("sensor.local_containers").state == "3"
    assert hass.states.get("sensor.local_volumes").state == "unknown"


async def test_auth_error_triggers_reauth(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """An expired API key starts a re-authentication flow."""
    mock_client.async_get_version.side_effect = ArcaneAuthenticationError("expired")
    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert any(
        flow["context"]["source"] == "reauth"
        for flow in hass.config_entries.flow.async_progress()
    )


async def test_unload(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """The entry unloads cleanly."""
    await _setup(hass, mock_config_entry)

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


async def test_update_entity(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """The update entity reports the newer image and lets Arcane apply it."""
    await _setup(hass, mock_config_entry)

    state = hass.states.get("update.container_homeassistant_image_update")
    assert state.state == STATE_ON
    assert state.attributes["installed_version"] == "2025.1.0"
    assert state.attributes["latest_version"] == "2025.2.0"

    await hass.services.async_call(
        "update",
        "install",
        {ATTR_ENTITY_ID: "update.container_homeassistant_image_update"},
        blocking=True,
    )
    # Arcane's updater, not a redeploy: only that one moves a pinned tag on.
    mock_client.async_update_container.assert_awaited_once_with("0", "c1ffee")
    mock_client.async_container_action.assert_not_awaited()


@pytest.mark.parametrize(
    ("generation", "permission"),
    [
        (ApiGeneration.V2, "image-updates:check"),
        (ApiGeneration.V3, "image-updates:apply"),
    ],
)
async def test_refused_update_install_names_the_permission(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    generation: ApiGeneration,
    permission: str,
) -> None:
    """Arcane 2 and 3 gate applying an update on different permissions."""
    mock_client.generation = generation
    mock_client.async_update_container.side_effect = ArcanePermissionError("nope")
    await _setup(hass, mock_config_entry)

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            "update",
            "install",
            {ATTR_ENTITY_ID: "update.container_homeassistant_image_update"},
            blocking=True,
        )

    assert err.value.translation_key == "container_update_forbidden"
    assert err.value.translation_placeholders["permission"] == permission
    assert permission in mock_config_entry.runtime_data.missing_permissions


async def test_failed_update_install_is_reported(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """An update Arcane could not apply surfaces its reason."""
    mock_client.async_update_container.side_effect = ArcaneResponseError(
        "manifest unknown"
    )
    await _setup(hass, mock_config_entry)

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            "update",
            "install",
            {ATTR_ENTITY_ID: "update.container_homeassistant_image_update"},
            blocking=True,
        )

    assert err.value.translation_key == "container_update_failed"
    assert err.value.translation_placeholders["error"] == "manifest unknown"


async def test_read_only_mode(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """With control switched off only the reporting entities are created."""
    await _setup(hass, mock_config_entry, {CONF_ALLOW_CONTROL: False})

    assert hass.states.get("switch.container_homeassistant") is None
    assert hass.states.get("button.container_homeassistant_restart") is None
    assert (
        hass.states.get("binary_sensor.container_homeassistant_running").state
        == STATE_ON
    )

    update = hass.states.get("update.container_homeassistant_image_update")
    # Release notes only read, so they stay; installing is what goes away.
    assert update.attributes["supported_features"] == UpdateEntityFeature.RELEASE_NOTES


async def test_disabled_resource_polling(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Switching parts off stops both the polling and the entities."""
    await _setup(
        hass,
        mock_config_entry,
        {
            CONF_MONITOR_PROJECTS: False,
            CONF_MONITOR_RESOURCES: False,
            CONF_UPDATE_ENTITIES: False,
        },
    )

    mock_client.async_get_projects.assert_not_called()
    mock_client.async_get_image_counts.assert_not_called()
    assert hass.states.get("switch.project_smarthome") is None
    assert hass.states.get("sensor.local_images") is None
    assert hass.states.get("update.container_homeassistant_image_update") is None
    assert hass.states.get("switch.container_homeassistant").state == STATE_ON


async def test_environment_filter(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Only the selected environments are polled."""
    mock_client.async_get_environments.return_value = [
        {"id": "0", "name": "Local", "status": "online", "enabled": True},
        {"id": "7", "name": "Remote", "status": "online", "enabled": True},
    ]
    await _setup(hass, mock_config_entry, {CONF_ENVIRONMENTS: ["7"]})

    assert hass.states.get("binary_sensor.local_online") is None
    assert hass.states.get("binary_sensor.remote_online").state == STATE_ON


async def test_custom_scan_interval(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """The configured interval reaches the coordinator."""
    await _setup(hass, mock_config_entry, {CONF_SCAN_INTERVAL: 300})

    assert mock_config_entry.runtime_data.update_interval == timedelta(seconds=300)


async def test_health_sensor_only_where_docker_reports_health(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Only a container with a health check gains a Healthy sensor."""
    await _setup(hass, mock_config_entry)

    assert hass.states.get("binary_sensor.container_uptime_kuma_healthy").state == (
        STATE_ON
    )
    assert hass.states.get("binary_sensor.container_whoami_healthy") is None
    assert hass.states.get("sensor.local_unhealthy_containers").state == "0"


async def test_device_hierarchy(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A container of a Compose project hangs below that project."""
    await _setup(hass, mock_config_entry)
    # Linking by identifier is deprecated since Home Assistant 2026.8.
    assert "via_device" not in caplog.text

    registry = dr.async_get(hass)
    devices = {
        device.name: device
        for device in dr.async_entries_for_config_entry(
            registry, mock_config_entry.entry_id
        )
    }

    assert devices["Container homeassistant"].via_device_id == (
        devices["Project smarthome"].id
    )
    assert devices["Project smarthome"].via_device_id == devices["Local"].id
    # A container outside any project stays directly below the environment.
    assert devices["Container whoami"].via_device_id == devices["Local"].id


async def test_prefix_and_nesting_can_be_switched_off(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Without the prefix the devices carry their bare names again."""
    await _setup(
        hass,
        mock_config_entry,
        {CONF_ENTITY_PREFIX: False, CONF_NEST_CONTAINERS: False},
    )

    registry = dr.async_get(hass)
    devices = {
        device.name: device
        for device in dr.async_entries_for_config_entry(
            registry, mock_config_entry.entry_id
        )
    }

    assert "homeassistant" in devices
    assert "Container homeassistant" not in devices
    assert devices["homeassistant"].via_device_id == devices["Local"].id


async def test_host_stats(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Host statistics are polled only when asked for."""
    await _setup(hass, mock_config_entry)
    mock_client.async_get_host_stats.assert_not_called()
    assert hass.states.get("sensor.local_host_cpu") is None

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    hass.config_entries.async_update_entry(
        mock_config_entry, options={CONF_HOST_STATS: True}
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.local_host_cpu").state == "12.5"
    assert hass.states.get("sensor.local_host_memory").state == "25.0"
    assert hass.states.get("sensor.local_host_disk").state == "20.0"


def _measured_containers() -> list[dict]:
    """Return the containers the way Arcane lists them with measurements."""
    sample = {
        "cpuPercent": 12.5,
        "memoryUsageBytes": 256_000_000,
        "memoryLimitBytes": 1_024_000_000,
    }
    return [
        {**item, "resourceSample": sample if item["state"] == "running" else None}
        for item in CONTAINERS_PAYLOAD
    ]


async def test_container_stats(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """CPU and memory of the containers are polled only when asked for."""
    await _setup(hass, mock_config_entry)
    assert "include_stats" not in mock_client.async_get_containers.call_args.kwargs
    assert hass.states.get("sensor.container_homeassistant_cpu") is None

    mock_client.async_get_containers.return_value = _measured_containers()
    hass.config_entries.async_update_entry(
        mock_config_entry, options={CONF_CONTAINER_STATS: True}
    )
    await hass.async_block_till_done()

    assert mock_client.async_get_containers.call_args.kwargs["include_stats"] is True
    assert hass.states.get("sensor.container_homeassistant_cpu").state == "12.5"
    assert hass.states.get("sensor.container_homeassistant_memory").state == "25.0"
    used = hass.states.get("sensor.container_homeassistant_memory_used")
    assert float(used.state) == 256
    assert used.attributes["unit_of_measurement"] == "MB"
    # Arcane does not measure a stopped container.
    assert hass.states.get("sensor.container_whoami_cpu").state == "unknown"
    assert hass.states.get("sensor.container_whoami_memory").state == "unknown"


@pytest.mark.parametrize(
    ("error", "missing"),
    [
        (ArcanePermissionError("nope"), ["containers:read"]),
        (ArcaneResponseError("timed out"), []),
    ],
)
async def test_containers_survive_without_stats(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    error: Exception,
    missing: list[str],
) -> None:
    """Failing measurements must not take the containers along."""

    async def containers(*_: object, include_stats: bool = False, **__: object) -> list:
        if include_stats:
            raise error
        return CONTAINERS_PAYLOAD

    mock_client.async_get_containers.side_effect = containers
    await _setup(hass, mock_config_entry, {CONF_CONTAINER_STATS: True})

    assert hass.states.get("switch.container_homeassistant").state == "on"
    assert hass.states.get("sensor.container_homeassistant_cpu").state == "unknown"
    assert mock_config_entry.runtime_data.missing_permissions == missing


async def test_refused_container_list_names_the_list_permission(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """A key that may not list containers at all is not told to add more."""
    mock_client.async_get_containers.side_effect = ArcanePermissionError("nope")
    await _setup(hass, mock_config_entry, {CONF_CONTAINER_STATS: True})

    assert mock_config_entry.runtime_data.missing_permissions == ["containers:list"]


async def test_redeploy_and_prune_buttons(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Both extra buttons are opt in and call the right endpoint."""
    await _setup(hass, mock_config_entry)
    assert hass.states.get("button.container_homeassistant_redeploy") is None
    assert hass.states.get("button.local_prune_unused") is None

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={CONF_REDEPLOY_BUTTONS: True, CONF_PRUNE_BUTTON: "unused"},
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        "button",
        "press",
        {ATTR_ENTITY_ID: "button.container_homeassistant_redeploy"},
        blocking=True,
    )
    mock_client.async_container_action.assert_awaited_once_with(
        "0", "c1ffee", "redeploy"
    )

    await hass.services.async_call(
        "button",
        "press",
        {ATTR_ENTITY_ID: "button.project_smarthome_redeploy"},
        blocking=True,
    )
    mock_client.async_project_action.assert_awaited_once_with(
        "0", "smarthome", "redeploy"
    )

    await hass.services.async_call(
        "button",
        "press",
        {ATTR_ENTITY_ID: "button.local_prune_unused"},
        blocking=True,
    )
    mock_client.async_prune.assert_awaited_once_with("0", unused_images=True)


async def test_events(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """State, crash and health changes reach the event bus."""
    await _setup(hass, mock_config_entry)

    events: list[Event] = []
    for name in (
        EVENT_CONTAINER_STATE,
        EVENT_CONTAINER_HEALTH,
        EVENT_PROJECT_STATE,
    ):
        hass.bus.async_listen(name, events.append)

    crashed = [dict(item) for item in CONTAINERS_PAYLOAD]
    crashed[0]["state"] = "exited"
    crashed[0]["status"] = "Exited (137) 1 second ago"
    crashed[1]["status"] = "Up 26 hours (unhealthy)"
    mock_client.async_get_containers.return_value = crashed
    stopped = [{**PROJECTS_PAYLOAD[0], "status": "stopped"}]
    mock_client.async_get_projects.return_value = stopped

    await mock_config_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    by_type = {event.event_type: event.data for event in events}
    assert by_type[EVENT_CONTAINER_STATE]["container"] == "homeassistant"
    assert by_type[EVENT_CONTAINER_STATE]["crashed"] is True
    assert by_type[EVENT_CONTAINER_STATE]["oom_killed"] is True
    assert by_type[EVENT_CONTAINER_STATE]["exit_code"] == 137
    assert by_type[EVENT_CONTAINER_HEALTH]["health"] == "unhealthy"
    assert by_type[EVENT_PROJECT_STATE]["status"] == "stopped"


async def test_events_can_be_switched_off(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """No events are fired when the option is off."""
    await _setup(hass, mock_config_entry, {CONF_EVENTS: False})

    events: list[Event] = []
    hass.bus.async_listen(EVENT_CONTAINER_STATE, events.append)

    stopped = [dict(item) for item in CONTAINERS_PAYLOAD]
    stopped[0]["state"] = "exited"
    mock_client.async_get_containers.return_value = stopped
    await mock_config_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert not events


async def test_arcane_update_entity(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Arcane itself reports its own update, ready for the updates panel."""
    await _setup(hass, mock_config_entry)

    state = hass.states.get("update.local_arcane")
    assert state.state == STATE_ON
    assert state.attributes["installed_version"] == "1.4.0"
    assert state.attributes["latest_version"] == "1.5.0"
    assert state.attributes["title"] == "Arcane"
    assert state.attributes["release_url"].endswith("/1.5.0")
    assert "Faster project list." in state.attributes["release_summary"]
    # The updates panel only lists entities that can actually be installed.
    assert state.attributes["supported_features"] & UpdateEntityFeature.INSTALL

    assert state.attributes["supported_features"] & UpdateEntityFeature.RELEASE_NOTES

    notes = await hass.services.async_call(
        "update",
        "install",
        {ATTR_ENTITY_ID: "update.local_arcane"},
        blocking=True,
    )
    assert notes is None
    mock_client.async_upgrade.assert_awaited_once_with("0")


async def test_arcane_update_falls_back_to_the_digest(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """A digest tracking instance still reads as having an update."""
    mock_client.async_get_version.return_value = {
        "currentVersion": "1.4.0",
        "updateAvailable": True,
        "newestDigest": "sha256:9f8e7d6c5b4a3210fedcba9876543210",
    }
    await _setup(hass, mock_config_entry)

    state = hass.states.get("update.local_arcane")
    assert state.state == STATE_ON
    assert state.attributes["latest_version"] == "9f8e7d6c5b4a"
    # Nothing to show, so the release notes button is not offered either.
    assert not state.attributes["supported_features"] & (
        UpdateEntityFeature.RELEASE_NOTES
    )


async def test_arcane_update_of_a_new_build_of_the_same_version(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """A new build of the running version still reads as an update."""
    mock_client.async_get_version.return_value = {
        "currentVersion": "1.5.0",
        "newestVersion": "1.5.0",
        "updateAvailable": True,
        "newestDigest": "sha256:9f8e7d6c5b4a3210fedcba9876543210",
    }
    await _setup(hass, mock_config_entry)

    state = hass.states.get("update.local_arcane")
    assert state.state == STATE_ON
    assert state.attributes["installed_version"] == "1.5.0"
    assert state.attributes["latest_version"] == "9f8e7d6c5b4a"


async def test_arcane_update_without_an_update(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """An up to date instance stays off and out of the updates panel."""
    mock_client.async_get_version.return_value = {
        "currentVersion": "1.5.0",
        "newestVersion": "1.5.0",
        "updateAvailable": False,
    }
    await _setup(hass, mock_config_entry)

    assert hass.states.get("update.local_arcane").state == STATE_OFF


async def test_container_update_carries_the_image_as_title(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """The updates panel shows which image an update is about."""
    await _setup(hass, mock_config_entry)

    state = hass.states.get("update.container_homeassistant_image_update")
    assert state.attributes["title"] == "ghcr.io/home-assistant/home-assistant"


async def test_container_update_of_a_moving_tag_is_listed(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """A new image under the same tag shows up in the updates panel."""
    mock_client.async_get_containers.return_value = [
        {
            **CONTAINERS_PAYLOAD[0],
            "image": "ghcr.io/homarr-labs/homarr:latest",
            "updateInfo": {
                "hasUpdate": True,
                "updateType": "digest",
                "currentVersion": "latest",
                "latestVersion": "latest",
                # Digests made of digits only would compare as numbers, and
                # this one would read as older than the installed image.
                "currentDigest": "sha256:900000000000",
                "latestDigest": "sha256:100000000000",
            },
        }
    ]
    await _setup(hass, mock_config_entry)

    state = hass.states.get("update.container_homeassistant_image_update")
    assert state.state == STATE_ON
    assert state.attributes["installed_version"] == "900000000000"
    assert state.attributes["latest_version"] == "100000000000"
    assert state.attributes["title"] == "ghcr.io/homarr-labs/homarr"
    assert state.attributes["supported_features"] & UpdateEntityFeature.INSTALL


async def test_only_remote_environments_cost_a_version_request(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """The local environment reuses the version already fetched."""
    await _setup(hass, mock_config_entry)
    mock_client.async_get_environment_version.assert_not_called()

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    mock_client.async_get_environments.return_value = [
        {"id": "0", "name": "Local", "status": "online", "enabled": True},
        {"id": "7", "name": "Remote", "status": "online", "enabled": True},
    ]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_client.async_get_environment_version.assert_awaited_once_with("7")
    assert hass.states.get("update.remote_arcane").state == STATE_OFF
    assert hass.states.get("update.local_arcane").state == STATE_ON


AGENT_PAYLOAD = {
    "id": "7",
    "name": "Remote",
    "status": "online",
    "enabled": True,
    "lastSeen": "2026-12-25T10:01:27.319788818Z",
    "connected": True,
    "connectedAt": "2026-12-25T09:00:00Z",
    "agentTransport": "grpc",
    "agentRoundTripMs": 1.947,
    "agentHost": {"agentVersion": "3.5.0"},
}
OFFLINE_AGENT_PAYLOAD = {
    "id": "7",
    "name": "Remote",
    "status": "offline",
    "enabled": True,
    "lastSeen": "2026-12-25T10:01:27.319788818Z",
    "lastAgentTransport": "grpc",
    "connected": False,
}


def _agent_device(hass: HomeAssistant, entry: MockConfigEntry) -> dr.DeviceEntry:
    """Return the device of the remote agent."""
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return next(
        device
        for device in devices
        if ("arcane", f"{entry.entry_id}_7") in device.identifiers
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_agent_sensors(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """A remote agent reports its connection, the local environment has none."""
    mock_client.async_get_environments.return_value = [
        {"id": "0", "name": "Local", "status": "online", "enabled": True},
        AGENT_PAYLOAD,
    ]
    await _setup(hass, mock_config_entry)

    assert hass.states.get("sensor.remote_last_seen").state == (
        "2026-12-25T10:01:27+00:00"
    )
    assert hass.states.get("sensor.remote_connected_since").state == (
        "2026-12-25T09:00:00+00:00"
    )
    assert hass.states.get("sensor.remote_latency").state == "1.9"
    assert hass.states.get("sensor.remote_connection_type").state == "grpc"
    assert hass.states.get("sensor.local_last_seen") is None
    assert hass.states.get("sensor.local_latency") is None

    device = _agent_device(hass, mock_config_entry)
    assert (device.model, device.sw_version) == ("Agent", "v3.5.0")


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_agent_that_disconnects_and_comes_back_upgraded(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Offline keeps the last seen time and version, and an upgrade shows."""
    mock_client.async_get_environments.return_value = [AGENT_PAYLOAD]
    await _setup(hass, mock_config_entry, {CONF_UPDATE_ENTITIES: False})
    coordinator = mock_config_entry.runtime_data

    mock_client.async_get_environments.return_value = [OFFLINE_AGENT_PAYLOAD]
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert hass.states.get("binary_sensor.remote_online").state == STATE_OFF
    assert hass.states.get("sensor.remote_last_seen").state == (
        "2026-12-25T10:01:27+00:00"
    )
    assert hass.states.get("sensor.remote_latency").state == STATE_UNKNOWN
    assert hass.states.get("sensor.remote_connected_since").state == STATE_UNKNOWN
    assert _agent_device(hass, mock_config_entry).sw_version == "v3.5.0"

    mock_client.async_get_environments.return_value = [
        {**AGENT_PAYLOAD, "agentHost": {"agentVersion": "3.6.0"}}
    ]
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert hass.states.get("sensor.remote_latency").state == "1.9"
    assert _agent_device(hass, mock_config_entry).sw_version == "v3.6.0"


async def test_edge_agent_on_arcane_2(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Arcane 2 reports the connection under other names."""
    mock_client.async_get_environments.return_value = [
        {
            "id": "7",
            "name": "Remote",
            "status": "online",
            "enabled": True,
            "isEdge": True,
            "connected": True,
            "edgeTransport": "websocket",
            "edgeRoundTripMs": 12.34,
        }
    ]
    await _setup(hass, mock_config_entry)

    assert hass.states.get("sensor.remote_latency").state == "12.3"
    assert hass.states.get("sensor.remote_connection_type").state == "websocket"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_direct_agent_on_arcane_2_gets_no_connection_sensors(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Sensors Arcane has nothing to report for are left out."""
    mock_client.async_get_environments.return_value = [
        {
            "id": "7",
            "name": "Remote",
            "status": "online",
            "enabled": True,
            "lastSeen": "2026-12-25T10:01:27Z",
        }
    ]
    await _setup(hass, mock_config_entry)

    assert hass.states.get("sensor.remote_last_seen") is not None
    assert hass.states.get("sensor.remote_latency") is None
    assert hass.states.get("sensor.remote_connection_type") is None
    # Arcane 2 only tells the version of an agent when it is asked for it.
    assert _agent_device(hass, mock_config_entry).sw_version == "1.3.0"


async def test_update_entities_can_be_switched_off(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Switching update entities off removes the Arcane one as well."""
    await _setup(hass, mock_config_entry, {CONF_UPDATE_ENTITIES: False})

    assert hass.states.get("update.local_arcane") is None
    assert hass.states.get("update.container_homeassistant_image_update") is None


async def test_read_only_mode_keeps_updates_visible_but_not_installable(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Without control the update still reports, it just cannot be installed."""
    await _setup(hass, mock_config_entry, {CONF_ALLOW_CONTROL: False})

    state = hass.states.get("update.local_arcane")
    assert state.state == STATE_ON
    assert not state.attributes["supported_features"] & UpdateEntityFeature.INSTALL


CONTAINER_UPDATE = "update.container_homeassistant_image_update"


async def _release_notes(hass: HomeAssistant, hass_ws_client) -> dict:
    """Ask for the release notes the way the update dialog does."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "update/release_notes", "entity_id": CONTAINER_UPDATE}
    )
    return await client.receive_json()


async def test_container_update_release_notes(
    hass: HomeAssistant,
    hass_ws_client,
    mock_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Arcane 3 release notes show in the update dialog, fetched once."""
    await _setup(hass, mock_config_entry)

    state = hass.states.get(CONTAINER_UPDATE)
    assert state.attributes["supported_features"] & UpdateEntityFeature.RELEASE_NOTES
    # Before the dialog asks, the link comes from the image labels.
    assert (
        state.attributes["release_url"]
        == "https://github.com/home-assistant/core/releases"
    )

    for _ in range(2):
        reply = await _release_notes(hass, hass_ws_client)
        assert reply["success"]
        assert reply["result"] == "## What's new\n\nFaster frontend."

    mock_client.async_get_release_notes.assert_awaited_once_with(
        "0",
        "ghcr.io/home-assistant/home-assistant:stable",
        version="2025.2.0",
        digest="sha256:feed",
    )
    state = hass.states.get(CONTAINER_UPDATE)
    assert (
        state.attributes["release_url"]
        == "https://github.com/home-assistant/core/releases/tag/2025.2.0"
    )


GITHUB_RELEASES = "https://api.github.com/repos/home-assistant/core/releases"


def _github_release(tag: str, body: str, *, prerelease: bool = False) -> dict:
    """Return a release the way the GitHub API lists it."""
    return {
        "tag_name": tag,
        "name": tag,
        "body": body,
        "html_url": f"https://github.com/home-assistant/core/releases/tag/{tag}",
        "draft": False,
        "prerelease": prerelease,
    }


async def test_container_update_without_release_notes(
    hass: HomeAssistant,
    hass_ws_client,
    aioclient_mock: AiohttpClientMocker,
    mock_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """When neither Arcane nor GitHub has notes, the dialog stops offering them."""
    mock_client.async_get_release_notes.return_value = {
        "status": "notFound",
        "releaseUrl": "https://github.com/home-assistant/core/releases",
    }
    aioclient_mock.get(GITHUB_RELEASES, json=[])
    await _setup(hass, mock_config_entry)

    reply = await _release_notes(hass, hass_ws_client)
    assert reply["result"] is None

    state = hass.states.get(CONTAINER_UPDATE)
    assert not state.attributes["supported_features"] & (
        UpdateEntityFeature.RELEASE_NOTES
    )
    assert (
        state.attributes["release_url"]
        == "https://github.com/home-assistant/core/releases"
    )


async def test_github_fills_in_when_arcane_has_no_notes(
    hass: HomeAssistant,
    hass_ws_client,
    aioclient_mock: AiohttpClientMocker,
    mock_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The releases since the installed version are read from GitHub."""
    mock_client.async_get_release_notes.return_value = {"status": "notFound"}
    aioclient_mock.get(
        GITHUB_RELEASES,
        json=[
            _github_release("2025.3.0b0", "Beta.", prerelease=True),
            _github_release("2025.2.0", "Faster frontend."),
            _github_release("2025.1.1", "Fixes."),
            _github_release("2025.1.0", "Installed."),
        ],
    )
    await _setup(hass, mock_config_entry)

    for _ in range(2):
        reply = await _release_notes(hass, hass_ws_client)
        assert reply["result"] == (
            "## 2025.2.0\n\nFaster frontend.\n\n## 2025.1.1\n\nFixes."
        )

    assert aioclient_mock.call_count == 1
    state = hass.states.get(CONTAINER_UPDATE)
    assert state.attributes["supported_features"] & UpdateEntityFeature.RELEASE_NOTES
    assert (
        state.attributes["release_url"]
        == "https://github.com/home-assistant/core/releases/tag/2025.2.0"
    )


async def test_github_failure_is_asked_again(
    hass: HomeAssistant,
    hass_ws_client,
    aioclient_mock: AiohttpClientMocker,
    mock_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """GitHub's rate limit does not leave the update without notes for good."""
    mock_client.async_get_release_notes.return_value = {"status": "unavailable"}
    aioclient_mock.get(GITHUB_RELEASES, status=403)
    await _setup(hass, mock_config_entry)

    for _ in range(2):
        reply = await _release_notes(hass, hass_ws_client)
        assert reply["result"] is None

    assert aioclient_mock.call_count == 2
    state = hass.states.get(CONTAINER_UPDATE)
    assert state.attributes["supported_features"] & UpdateEntityFeature.RELEASE_NOTES


async def test_release_notes_need_their_permission(
    hass: HomeAssistant,
    hass_ws_client,
    aioclient_mock: AiohttpClientMocker,
    mock_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A key that may not read release notes reports it and asks GitHub."""
    mock_client.async_get_release_notes.side_effect = ArcanePermissionError("nope")
    aioclient_mock.get(
        GITHUB_RELEASES, json=[_github_release("2025.2.0", "Faster frontend.")]
    )
    await _setup(hass, mock_config_entry)

    reply = await _release_notes(hass, hass_ws_client)
    assert reply["result"] == "## 2025.2.0\n\nFaster frontend."

    coordinator = mock_config_entry.runtime_data
    assert "image-updates:read" in coordinator.missing_permissions


async def test_arcane_2_reads_release_notes_from_github(
    hass: HomeAssistant,
    hass_ws_client,
    aioclient_mock: AiohttpClientMocker,
    mock_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Arcane 2 has no release notes, so the image's repository is read."""
    mock_client.generation = ApiGeneration.V2
    aioclient_mock.get(
        GITHUB_RELEASES, json=[_github_release("2025.2.0", "Faster frontend.")]
    )
    await _setup(hass, mock_config_entry)

    state = hass.states.get(CONTAINER_UPDATE)
    assert state.attributes["supported_features"] & UpdateEntityFeature.RELEASE_NOTES
    assert (
        state.attributes["release_url"]
        == "https://github.com/home-assistant/core/releases"
    )

    reply = await _release_notes(hass, hass_ws_client)
    assert reply["result"] == "## 2025.2.0\n\nFaster frontend."
    mock_client.async_get_release_notes.assert_not_awaited()


@pytest.mark.parametrize(
    ("data", "warns"),
    [
        ({"url": "https://arcane.example.com", "verify_ssl": False}, True),
        ({"url": "https://arcane.example.com", "verify_ssl": True}, False),
        ({"url": "http://192.168.1.10:3552", "verify_ssl": False}, False),
    ],
)
@pytest.mark.usefixtures("mock_client")
async def test_unverified_certificate_is_warned_about(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    data: dict,
    warns: bool,
) -> None:
    """The warning is about certificates, which plain http does not have."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, **data}
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert ("Certificate verification is disabled" in caplog.text) is warns


async def test_only_devices_of_missing_resources_can_be_removed(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """A device can be deleted once Arcane no longer reports what it stands for."""
    await _setup(hass, mock_config_entry)
    prefix = f"{mock_config_entry.entry_id}_0"
    registry = dr.async_get(hass)

    async def removable(identifier: str) -> bool:
        device = next(
            entry
            for entry in dr.async_entries_for_config_entry(
                registry, mock_config_entry.entry_id
            )
            if ("arcane", identifier) in entry.identifiers
        )
        return await async_remove_config_entry_device(hass, mock_config_entry, device)

    container, project = f"{prefix}_container_whoami", f"{prefix}_project_smarthome"
    for identifier in (prefix, container, project):
        assert not await removable(identifier)

    mock_client.async_get_containers.return_value = []
    mock_client.async_get_projects.return_value = []
    await mock_config_entry.runtime_data.async_refresh()

    assert await removable(container)
    assert await removable(project)
    assert not await removable(prefix)

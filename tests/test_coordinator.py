"""Tests for how often Arcane is asked, and what happens when it does not answer."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.arcane.api import (
    ArcaneConnectionError,
    ArcanePermissionError,
    ArcaneResponseError,
)
from custom_components.arcane.const import (
    CONF_CONTAINER_STATS,
    CONF_NEST_CONTAINERS,
    CONF_REMOVE_STALE,
)
from custom_components.arcane.coordinator import SLOW_INTERVAL, STATS_RETRY_AFTER
from custom_components.arcane.devices import STALE_AFTER
from tests.conftest import CONTAINERS_PAYLOAD, PROJECTS_PAYLOAD

SWITCH = "switch.container_whoami"


@pytest.fixture
def setup(hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry):
    """Return a function that sets the integration up with options."""

    async def _setup(**options: object) -> MockConfigEntry:
        mock_config_entry.add_to_hass(hass)
        hass.config_entries.async_update_entry(mock_config_entry, options=options)
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        return mock_config_entry

    return _setup


async def _refresh(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    seconds: float = 30,
) -> None:
    """Refresh as if some time had passed."""
    freezer.tick(timedelta(seconds=seconds))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


def _devices(hass: HomeAssistant, entry: MockConfigEntry) -> set[str]:
    """Return the names of the devices of the entry."""
    registry = dr.async_get(hass)
    return {
        device.name
        for device in dr.async_entries_for_config_entry(registry, entry.entry_id)
    }


async def test_slow_calls_are_made_now_and_then(
    hass: HomeAssistant, mock_client: AsyncMock, setup, freezer
) -> None:
    """Counts are asked for every few minutes, containers on every refresh."""
    entry = await setup()
    await _refresh(hass, entry, freezer)

    assert mock_client.async_get_containers.await_count == 2
    assert mock_client.async_get_volume_counts.await_count == 1
    assert mock_client.async_get_docker_info.await_count == 1
    assert hass.states.get("sensor.local_volumes").state == "7"

    await _refresh(hass, entry, freezer, SLOW_INTERVAL)
    assert mock_client.async_get_volume_counts.await_count == 2

    # An action may have changed anything, so all of it is asked for again.
    await entry.runtime_data.async_refresh_after_action()
    await hass.async_block_till_done()
    assert mock_client.async_get_volume_counts.await_count == 3


async def test_unchanged_snapshot_writes_nothing(
    hass: HomeAssistant, setup, freezer
) -> None:
    """Entities are left alone while nothing changes."""
    entry = await setup()
    with patch.object(entry.runtime_data, "async_update_listeners") as update:
        await _refresh(hass, entry, freezer)
        update.assert_not_called()


async def test_one_failure_keeps_the_last_answer(
    hass: HomeAssistant, mock_client: AsyncMock, setup, freezer
) -> None:
    """One lost call goes unnoticed, a second in a row does not."""
    entry = await setup()
    mock_client.async_get_containers.side_effect = ArcaneConnectionError("timeout")

    await _refresh(hass, entry, freezer)
    assert hass.states.get("switch.container_homeassistant").state == STATE_ON
    assert hass.states.get("sensor.local_containers").state == "3"

    await _refresh(hass, entry, freezer)
    assert hass.states.get("switch.container_homeassistant").state == STATE_UNAVAILABLE
    assert hass.states.get("sensor.local_containers").state == STATE_UNKNOWN

    mock_client.async_get_containers.side_effect = None
    await _refresh(hass, entry, freezer)
    assert hass.states.get("switch.container_homeassistant").state == STATE_ON


async def test_kept_answers_do_not_hide_an_offline_environment(
    hass: HomeAssistant, mock_client: AsyncMock, setup, freezer
) -> None:
    """The environment goes offline although its counts are still remembered."""
    entry = await setup()
    mock_client.async_get_containers.side_effect = ArcaneConnectionError("down")
    mock_client.async_get_projects.side_effect = ArcaneConnectionError("down")

    await _refresh(hass, entry, freezer)
    assert hass.states.get("binary_sensor.local_online").state == STATE_OFF
    assert hass.states.get("sensor.local_volumes").state == "7"

    mock_client.async_get_volume_counts.side_effect = ArcaneConnectionError("down")
    await _refresh(hass, entry, freezer)
    assert hass.states.get("sensor.local_volumes").state == STATE_UNKNOWN


@pytest.mark.parametrize(
    "error",
    [
        ArcanePermissionError("nope"),
        ArcaneResponseError("failed"),
        ArcaneConnectionError("timeout"),
    ],
)
async def test_failed_measurements_are_left_alone_for_a_while(
    hass: HomeAssistant, mock_client: AsyncMock, setup, freezer, error: Exception
) -> None:
    """A second request on every refresh would be a waste."""
    measured = []

    async def containers(*_: object, include_stats: bool = False, **__: object) -> list:
        if include_stats:
            measured.append(True)
            raise error
        return CONTAINERS_PAYLOAD

    mock_client.async_get_containers.side_effect = containers
    entry = await setup(**{CONF_CONTAINER_STATS: True})
    await _refresh(hass, entry, freezer)

    assert len(measured) == 1
    assert hass.states.get("switch.container_homeassistant").state == STATE_ON
    denied = isinstance(error, ArcanePermissionError)
    assert ("containers:read" in entry.runtime_data.missing_permissions) is denied

    await _refresh(hass, entry, freezer, STATS_RETRY_AFTER)
    assert len(measured) == 2


async def test_stale_devices_are_kept_by_default(
    hass: HomeAssistant, mock_client: AsyncMock, setup, freezer
) -> None:
    """Nothing is deleted unless it was asked for."""
    entry = await setup()
    mock_client.async_get_containers.return_value = []
    for _ in range(3):
        await _refresh(hass, entry, freezer, STALE_AFTER)

    assert "Container whoami" in _devices(hass, entry)


async def test_stale_devices_are_removed(
    hass: HomeAssistant, mock_client: AsyncMock, setup, freezer
) -> None:
    """A container and a project that are gone lose their devices, after a while."""
    entry = await setup(**{CONF_REMOVE_STALE: True})
    mock_client.async_get_containers.return_value = CONTAINERS_PAYLOAD[1:2]
    mock_client.async_get_projects.return_value = []

    await _refresh(hass, entry, freezer)
    await _refresh(hass, entry, freezer, STALE_AFTER - 60)
    assert "Container whoami" in _devices(hass, entry)
    assert hass.states.get(SWITCH).state == STATE_UNAVAILABLE

    await _refresh(hass, entry, freezer, 60)
    assert _devices(hass, entry) == {"Local", "Container uptime-kuma"}
    assert hass.states.get(SWITCH) is None

    # Should it ever come back, so do its entities.
    mock_client.async_get_containers.return_value = CONTAINERS_PAYLOAD
    mock_client.async_get_projects.return_value = PROJECTS_PAYLOAD
    await _refresh(hass, entry, freezer)
    assert hass.states.get(SWITCH).state == STATE_OFF
    assert hass.states.get("sensor.container_whoami_state").state == "exited"
    assert hass.states.get("switch.project_smarthome").state == STATE_ON


async def test_returning_container_is_not_added_twice(
    hass: HomeAssistant, mock_client: AsyncMock, setup, freezer, caplog
) -> None:
    """A container that was only gone for a moment keeps its entities."""
    entry = await setup(**{CONF_REMOVE_STALE: True})
    for containers in ([], CONTAINERS_PAYLOAD):
        mock_client.async_get_containers.return_value = containers
        await _refresh(hass, entry, freezer)

    assert hass.states.get(SWITCH).state == STATE_OFF
    assert "does not generate unique IDs" not in caplog.text


@pytest.mark.parametrize(
    "error", [ArcaneConnectionError("down"), ArcanePermissionError("nope")]
)
async def test_failing_calls_never_remove_devices(
    hass: HomeAssistant, mock_client: AsyncMock, setup, freezer, error: Exception
) -> None:
    """An outage says nothing about what still exists."""
    entry = await setup(**{CONF_REMOVE_STALE: True})
    before = _devices(hass, entry)
    mock_client.async_get_containers.side_effect = error
    mock_client.async_get_projects.side_effect = error
    for _ in range(4):
        await _refresh(hass, entry, freezer, STALE_AFTER)

    assert _devices(hass, entry) == before


@pytest.mark.parametrize("nested", [True, False])
async def test_containers_of_a_stopped_project_are_kept(
    hass: HomeAssistant, mock_client: AsyncMock, setup, freezer, nested: bool
) -> None:
    """Stopping a project removes its containers, but only for the time being."""
    entry = await setup(**{CONF_REMOVE_STALE: True, CONF_NEST_CONTAINERS: nested})
    mock_client.async_get_containers.return_value = []
    mock_client.async_get_projects.return_value = [
        {**PROJECTS_PAYLOAD[0], "status": "stopped", "runningCount": 0}
    ]
    for _ in range(3):
        await _refresh(hass, entry, freezer, STALE_AFTER)
    assert _devices(hass, entry) == {
        "Local",
        "Project smarthome",
        "Container homeassistant",
    }

    # Running again without it, the container is no longer part of the project.
    mock_client.async_get_projects.return_value = PROJECTS_PAYLOAD
    for _ in range(3):
        await _refresh(hass, entry, freezer, STALE_AFTER)
    assert _devices(hass, entry) == {"Local", "Project smarthome"}

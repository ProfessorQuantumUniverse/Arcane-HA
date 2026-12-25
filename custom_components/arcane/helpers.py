"""Shared platform setup helpers."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from homeassistant.helpers import entity_platform
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .entity import async_register_parent_devices

if TYPE_CHECKING:
    from .coordinator import ArcaneCoordinator

type EnvironmentFactory = Callable[[str], list[Entity]]
type ContainerFactory = Callable[[str, str], list[Entity]]
type ProjectFactory = Callable[[str, str], list[Entity]]


def async_setup_entities(
    coordinator: ArcaneCoordinator,
    async_add_entities: AddConfigEntryEntitiesCallback,
    *,
    environments: EnvironmentFactory | None = None,
    containers: ContainerFactory | None = None,
    projects: ProjectFactory | None = None,
) -> None:
    """Add entities now and whenever Arcane reports new resources.

    Containers and projects come and go while Home Assistant runs, so the
    platforms keep listening instead of only reading the first snapshot.
    """
    platform = entity_platform.async_get_current_platform()
    known: set[tuple[str, ...]] = set()
    # What was seen before but is missing from the current snapshot.
    absent: set[tuple[str, ...]] = set()

    def _without_existing(entities: list[Entity]) -> list[Entity]:
        """Leave out entities that are still there from before.

        A device can be deleted while its container is gone. If that comes
        back, its entities have to be added again, but only then.
        """
        registry = er.async_get(coordinator.hass)
        return [
            entity
            for entity in entities
            if registry.async_get_entity_id(platform.domain, DOMAIN, entity.unique_id)
            is None
        ]

    def _async_add_new() -> None:
        new_entities: list[Entity] = []
        current: set[tuple[str, ...]] = set()

        def _add(key: tuple[str, ...], factory: Callable[..., list[Entity]]) -> None:
            entities = factory(*key[1:])
            new_entities.extend(
                _without_existing(entities) if key in absent else entities
            )

        for environment_id, environment in coordinator.data.environments.items():
            environment_key = ("environment", environment_id)
            project_keys = [
                ("project", environment_id, project_id)
                for project_id in environment.projects
            ]
            container_keys = [
                ("container", environment_id, name) for name in environment.containers
            ]
            current.update((environment_key, *project_keys, *container_keys))

            # The devices containers and projects hang below have to exist
            # before those, also on a platform that has no entity for them.
            new_projects = [key for key in project_keys if key not in known]
            if new_projects or environment_key not in known:
                async_register_parent_devices(
                    coordinator, environment_id, [key[2] for key in new_projects]
                )

            for keys, factory in (
                ([environment_key], environments),
                (project_keys, projects),
                (container_keys, containers),
            ):
                if factory is not None:
                    for key in keys:
                        if key not in known:
                            _add(key, factory)

        absent.update(known - current)
        absent.difference_update(current)
        known.clear()
        known.update(current)
        if new_entities:
            async_add_entities(new_entities)

    _async_add_new()
    coordinator.config_entry.async_on_unload(
        coordinator.async_add_listener(_async_add_new)
    )

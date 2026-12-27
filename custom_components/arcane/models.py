"""Data models describing an Arcane instance snapshot."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from .const import (
    ENVIRONMENT_STATUS_ONLINE,
    HEALTH_HEALTHY,
    HEALTH_STARTING,
    HEALTH_UNHEALTHY,
    PROJECT_STATE_PARTIALLY_RUNNING,
    PROJECT_STATE_RUNNING,
    STATE_RUNNING,
)

# Docker puts the health of a container and the exit code of a stopped one into
# the status line, and the container list carries nothing else about either.
_HEALTH_PATTERN = re.compile(r"\((healthy|unhealthy|health: starting)\)")
_EXIT_CODE_PATTERN = re.compile(r"^Exited \((\d+)\)")

# Stands in for the newest version of an image Arcane found an update for
# without naming a version or a digest.
NEWER_IMAGE = "newer image"

# OCI image labels that may name where an image is built from. Docker copies
# image labels onto the container, so they show up in the container list.
_SOURCE_LABELS = (
    "org.opencontainers.image.source",
    "org.opencontainers.image.url",
    "org.opencontainers.image.documentation",
)
_VERSION_LABEL = "org.opencontainers.image.version"
_GITHUB_HOSTS = ("github.com", "www.github.com")
_GITHUB_OWNER = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_GITHUB_REPO = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


def github_repository(source: str | None) -> str | None:
    """Return ``owner/repo`` of a GitHub repository URL, if it is one.

    The labels are set by whoever built the image, so only a plain GitHub
    repository address is accepted, never an arbitrary URL.
    """
    if not source:
        return None
    raw = source.strip().removeprefix("git+")
    if raw.startswith("git://"):
        raw = "https://" + raw.removeprefix("git://")
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or (
        (parts.hostname or "").lower() not in _GITHUB_HOSTS
    ):
        return None
    match [segment for segment in parts.path.split("/") if segment]:
        case [owner, repo, *_]:
            repo = repo.removesuffix(".git")
        case _:
            return None
    if not _GITHUB_OWNER.match(owner) or not _GITHUB_REPO.match(repo):
        return None
    return f"{owner}/{repo}"


def _source_repository(labels: dict[str, Any]) -> str | None:
    """Return the first GitHub repository the image labels point at."""
    for label in _SOURCE_LABELS:
        value = labels.get(label)
        if isinstance(value, str) and (repository := github_repository(value)):
            return repository
    return None


def _container_name(payload: dict[str, Any]) -> str:
    """Return the primary container name without the Docker slash prefix."""
    names = payload.get("names") or []
    for name in names:
        if isinstance(name, str) and name.strip("/"):
            return name.strip("/")
    return str(payload.get("id", ""))[:12]


def _short_digest(value: Any) -> str | None:
    """Return a readable short form of an image digest."""
    if not isinstance(value, str) or not value.strip():
        return None
    digest = value.strip().rpartition("@")[2]
    return digest.removeprefix("sha256:")[:12] or None


def _health(status: str) -> str | None:
    """Return the health Docker reports in a status line, if it reports one."""
    if (match := _HEALTH_PATTERN.search(status)) is None:
        return None
    found = match.group(1)
    if found == "health: starting":
        return HEALTH_STARTING
    return HEALTH_UNHEALTHY if found == HEALTH_UNHEALTHY else HEALTH_HEALTHY


def _exit_code(status: str) -> int | None:
    """Return the exit code of a stopped container, if the status carries one."""
    if (match := _EXIT_CODE_PATTERN.match(status.strip())) is None:
        return None
    return int(match.group(1))


def _version(value: Any) -> str | None:
    """Return a non-empty version string, or None."""
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _timestamp(value: Any) -> datetime | None:
    """Return a timestamp Arcane wrote as ISO 8601, or None."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _number(value: Any) -> Any:
    """Return a number, or None for anything else."""
    return value if isinstance(value, (int, float)) else None


def _split_image(image: str) -> tuple[str, str | None]:
    """Split an image reference into its name and tag.

    A pinned digest is dropped, and a colon in front of a slash belongs to a
    registry port rather than to a tag.
    """
    reference = image.partition("@")[0]
    name, separator, tag = reference.rpartition(":")
    if not separator or "/" in tag:
        return reference, None
    return name, tag or None


def image_name(image: str) -> str | None:
    """Return an image reference without its tag and digest."""
    return _split_image(image)[0] or None


def _image_tag(image: str) -> str | None:
    """Return the tag of an image reference."""
    return _split_image(image)[1]


def _image_versions(
    update_info: dict[str, Any], image: str
) -> tuple[str | None, str | None]:
    """Return the installed and the newest version of a container image.

    Arcane decides whether there is an update, and the update entity has to
    agree with it. A moving tag such as ``latest`` is updated by publishing a
    new digest under the same tag, so Arcane reports the tag as both versions.
    Home Assistant only lists an update whose two versions differ, so the
    digests stand in for the versions then.
    """
    installed = _version(update_info.get("currentVersion")) or _image_tag(image)
    latest = _version(update_info.get("latestVersion"))
    if not update_info.get("hasUpdate"):
        # A newer version Arcane does not offer, for example because the update
        # policy of the container ignores it, is no update either.
        return installed, installed
    if latest is not None and latest != installed:
        return installed, latest

    current_digest = _short_digest(update_info.get("currentDigest"))
    latest_digest = _short_digest(update_info.get("latestDigest"))
    if latest_digest is not None and latest_digest != current_digest:
        return current_digest or installed, latest_digest
    # Arcane named neither a version nor a digest, but still found an update.
    return installed, f"{installed} ({NEWER_IMAGE})" if installed else NEWER_IMAGE


def _created_at(value: Any) -> datetime | None:
    """Return the creation timestamp of a container as an aware datetime."""
    if isinstance(value, (int, float)) and value > 0:
        return datetime.fromtimestamp(value, tz=UTC)
    return None


@dataclass(slots=True)
class ArcaneContainer:
    """A single Docker container as reported by Arcane."""

    id: str
    name: str
    state: str
    status: str
    image: str
    created: datetime | None
    update_available: bool
    installed_version: str | None
    latest_version: str | None
    health: str | None
    exit_code: int | None
    project: str | None
    service: str | None
    # What Arcane reports as the target of an update, untouched, as the release
    # notes are looked up for exactly that version or digest.
    update_version: str | None = None
    update_digest: str | None = None
    # The GitHub repository the image is built from, as ``owner/repo``, and
    # the version the image labels name, both from the OCI labels Docker
    # copies onto the container.
    source_repository: str | None = None
    image_version: str | None = None
    # What the container used when Arcane last measured it. Only running
    # containers are measured, and only when the statistics are asked for.
    cpu_percent: float | None = None
    memory_used: int | None = None
    memory_limit: int | None = None

    @property
    def memory_percent(self) -> float | None:
        """Return the share of its memory limit the container uses."""
        if self.memory_used is None or not self.memory_limit:
            return None
        return round(self.memory_used / self.memory_limit * 100, 1)

    @property
    def release_link(self) -> str | None:
        """Return the GitHub releases page of the image, if it names one."""
        if self.source_repository is None:
            return None
        return f"https://github.com/{self.source_repository}/releases"

    @property
    def tag(self) -> str | None:
        """Return the tag the container runs."""
        return _image_tag(self.image)

    @property
    def is_running(self) -> bool:
        """Return whether the container is currently running."""
        return self.state == STATE_RUNNING

    @property
    def is_healthy(self) -> bool | None:
        """Return the health of the container, or None if it reports none."""
        if self.health is None:
            return None
        return self.health == HEALTH_HEALTHY

    @classmethod
    def from_api(cls, payload: dict[str, Any]) -> ArcaneContainer:
        """Build a container from an Arcane container summary."""
        labels = payload.get("labels") or {}
        update_info = payload.get("updateInfo") or {}
        sample = payload.get("resourceSample") or {}
        image = str(payload.get("image") or "")
        status = str(payload.get("status") or "")
        installed, latest = _image_versions(update_info, image)
        return cls(
            id=str(payload.get("id", "")),
            name=_container_name(payload),
            state=str(payload.get("state") or "unknown"),
            status=status,
            image=image,
            created=_created_at(payload.get("created")),
            update_available=bool(update_info.get("hasUpdate")),
            installed_version=installed,
            latest_version=latest,
            health=_health(status),
            exit_code=_exit_code(status),
            project=labels.get("com.docker.compose.project"),
            service=labels.get("com.docker.compose.service"),
            # A version names the release only for a tag update; for a digest
            # update the newest version is the tag the container already runs.
            update_version=(
                _version(update_info.get("latestVersion"))
                if update_info.get("updateType") == "tag"
                else None
            ),
            update_digest=_version(update_info.get("latestDigest")),
            source_repository=_source_repository(labels),
            image_version=_version(labels.get(_VERSION_LABEL)),
            cpu_percent=_number(sample.get("cpuPercent")),
            memory_used=_number(sample.get("memoryUsageBytes")),
            memory_limit=_number(sample.get("memoryLimitBytes")),
        )


@dataclass(slots=True)
class ArcaneProject:
    """A compose project (stack) as reported by Arcane."""

    id: str
    name: str
    status: str
    running_count: int
    service_count: int
    update_available: bool

    @property
    def is_running(self) -> bool:
        """Return whether at least one service of the project runs."""
        return self.status in (PROJECT_STATE_RUNNING, PROJECT_STATE_PARTIALLY_RUNNING)

    @classmethod
    def from_api(cls, payload: dict[str, Any]) -> ArcaneProject:
        """Build a project from an Arcane project details payload."""
        update_info = payload.get("updateInfo") or {}
        return cls(
            id=str(payload.get("id", "")),
            name=str(payload.get("name") or payload.get("id") or ""),
            status=str(payload.get("status") or "unknown"),
            running_count=int(payload.get("runningCount") or 0),
            service_count=int(payload.get("serviceCount") or 0),
            update_available=bool(update_info.get("hasUpdate")),
        )


@dataclass(slots=True)
class ArcaneVersion:
    """Version and update state of an Arcane instance."""

    installed: str | None
    latest: str | None
    update_available: bool
    release_url: str | None
    release_notes: str | None
    released_at: str | None

    @classmethod
    def from_api(cls, payload: dict[str, Any]) -> ArcaneVersion:
        """Build the version state from an Arcane version payload."""
        installed = _version(payload.get("currentVersion"))
        latest = _version(payload.get("newestVersion"))
        update_available = bool(payload.get("updateAvailable"))
        if not update_available:
            # Arcane decides whether it offers an update, so a newer release
            # it does not offer is not shown as one either.
            latest = installed
        elif latest is None or latest == installed:
            # An instance that tracks a digest rather than a release reports an
            # update without naming a newer version, or names the one it runs
            # when a new build of it is out. The digest is what changed, so it
            # stands in as the newer version; Home Assistant needs the two to
            # differ for the entity to read as "update available".
            latest = _short_digest(payload.get("newestDigest")) or latest
        return cls(
            installed=installed,
            # Home Assistant compares the two, so an unknown newest version has
            # to read as "same as installed" rather than as an update.
            latest=latest or installed,
            update_available=update_available,
            release_url=_version(payload.get("releaseUrl")),
            release_notes=_version(payload.get("releaseNotes")),
            released_at=_version(payload.get("releasedAt")),
        )


@dataclass(slots=True)
class ArcaneHostStats:
    """Host resource usage of the machine an environment runs on."""

    cpu_percent: float | None
    cpu_count: int | None
    memory_used: int | None
    memory_total: int | None
    disk_used: int | None
    disk_total: int | None
    hostname: str | None

    @staticmethod
    def _percent(used: int | None, total: int | None) -> float | None:
        """Return used as a percentage of total."""
        if not used or not total:
            return None
        return round(used / total * 100, 1)

    @property
    def memory_percent(self) -> float | None:
        """Return the share of host memory in use."""
        return self._percent(self.memory_used, self.memory_total)

    @property
    def disk_percent(self) -> float | None:
        """Return the share of host disk space in use."""
        return self._percent(self.disk_used, self.disk_total)

    @classmethod
    def from_api(cls, payload: dict[str, Any]) -> ArcaneHostStats:
        """Build host statistics from one WebSocket sample."""

        def number(key: str) -> Any:
            return _number(payload.get(key))

        cpu = number("cpuUsage")
        return cls(
            cpu_percent=round(float(cpu), 1) if cpu is not None else None,
            cpu_count=payload.get("cpuCount") or None,
            memory_used=number("memoryUsage"),
            memory_total=number("memoryTotal"),
            disk_used=number("diskUsage"),
            disk_total=number("diskTotal"),
            hostname=payload.get("hostname") or None,
        )


@dataclass(slots=True)
class ArcaneAgent:
    """The Arcane agent a remote environment runs on."""

    last_seen: datetime | None
    #: Whether Arcane says anything about the connection. Arcane 2 only does for
    #: edge agents, as it connects to every other agent itself.
    reports_connection: bool
    # Everything below is only known while the agent is connected.
    connected_since: datetime | None
    transport: str | None
    round_trip_ms: float | None
    version: str | None

    @classmethod
    def from_api(cls, payload: dict[str, Any]) -> ArcaneAgent:
        """Build an agent from the environment Arcane lists it as.

        Arcane 2 names the same fields after its edge agents.
        """
        host = payload.get("agentHost") or {}
        round_trip = _number(
            payload.get("agentRoundTripMs", payload.get("edgeRoundTripMs"))
        )
        return cls(
            last_seen=_timestamp(payload.get("lastSeen")),
            reports_connection=payload.get("connected") is not None,
            connected_since=_timestamp(payload.get("connectedAt")),
            transport=_version(
                payload.get("agentTransport", payload.get("edgeTransport"))
            ),
            round_trip_ms=round(round_trip, 1) if round_trip is not None else None,
            version=_version(host.get("agentVersion")),
        )


@dataclass(slots=True)
class ArcaneEnvironment:
    """Everything the integration knows about one Arcane environment."""

    id: str
    name: str
    status: str
    enabled: bool
    reachable: bool = False
    # The parts Arcane answered for. Without it an empty list of containers
    # could just as well mean that the call failed.
    loaded: set[str] = field(default_factory=set)
    docker_version: str | None = None
    containers: dict[str, ArcaneContainer] = field(default_factory=dict)
    projects: dict[str, ArcaneProject] = field(default_factory=dict)
    image_counts: dict[str, Any] = field(default_factory=dict)
    volume_counts: dict[str, Any] = field(default_factory=dict)
    network_counts: dict[str, Any] = field(default_factory=dict)
    host_stats: ArcaneHostStats | None = None
    arcane_version: ArcaneVersion | None = None
    # None for the environment Arcane itself runs in.
    agent: ArcaneAgent | None = None

    @property
    def agent_version(self) -> str | None:
        """Return the version the agent runs, if there is an agent."""
        if self.agent is None:
            return None
        if (version := self.agent.version) is not None:
            # Arcane writes releases as "v3.5.0" everywhere but here.
            return f"v{version}" if version[0].isdigit() else version
        return self.arcane_version.installed if self.arcane_version else None

    @property
    def is_online(self) -> bool:
        """Return whether Arcane considers the environment online."""
        return self.reachable and self.status == ENVIRONMENT_STATUS_ONLINE

    @property
    def containers_running(self) -> int:
        """Return the number of running containers."""
        return sum(1 for item in self.containers.values() if item.is_running)

    @property
    def containers_stopped(self) -> int:
        """Return the number of containers that are not running."""
        return len(self.containers) - self.containers_running

    @property
    def containers_total(self) -> int:
        """Return the total number of containers."""
        return len(self.containers)

    @property
    def containers_with_update(self) -> int:
        """Return the number of containers running an outdated image."""
        return sum(1 for item in self.containers.values() if item.update_available)

    @property
    def projects_running(self) -> int:
        """Return the number of projects with at least one running service."""
        return sum(1 for item in self.projects.values() if item.is_running)

    @property
    def projects_total(self) -> int:
        """Return the total number of projects."""
        return len(self.projects)

    @property
    def containers_unhealthy(self) -> int:
        """Return the number of containers reporting an unhealthy check."""
        return sum(1 for item in self.containers.values() if item.is_healthy is False)

    def project_id_for(self, name: str | None) -> str | None:
        """Return the ID of the project with this compose name, if tracked."""
        if not name:
            return None
        for project in self.projects.values():
            if project.name == name:
                return project.id
        return None


@dataclass(slots=True)
class ArcaneData:
    """The full snapshot handed to the entities on every refresh."""

    version: str | None
    environments: dict[str, ArcaneEnvironment] = field(default_factory=dict)

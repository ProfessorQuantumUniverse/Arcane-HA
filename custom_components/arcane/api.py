"""Minimal async client for the Arcane REST API."""

from __future__ import annotations

import asyncio
import ssl
from collections.abc import Iterator
from contextlib import contextmanager
from enum import StrEnum
from http import HTTPStatus
from typing import Any, Final
from urllib.parse import quote, urlsplit

from aiohttp import (
    ClientConnectorCertificateError,
    ClientError,
    ClientResponse,
    ClientSession,
    ClientTimeout,
    ClientWebSocketResponse,
    WSMsgType,
    WSServerHandshakeError,
)
from homeassistant.util.json import json_loads
from yarl import URL

from .const import DEFAULT_TIMEOUT

API_PATH: Final = "/api"
HEADER_API_KEY: Final = "X-Api-Key"

ALLOWED_SCHEMES: Final = ("http", "https")


class ApiGeneration(StrEnum):
    """The layout of the Arcane REST API an instance speaks.

    Arcane 3.0 moved every per-environment route from ``/environments/{id}``
    to ``/agents/{id}`` and turned most action path segments into an
    ``action`` query parameter. The payloads themselves did not change, so
    only the request paths depend on the generation.
    """

    V2 = "2"
    V3 = "3"


# The version endpoint of each generation. Both answer with the same payload.
_VERSION_PATHS: Final[dict[ApiGeneration, tuple[str, ...]]] = {
    ApiGeneration.V3: ("app", "version"),
    ApiGeneration.V2: ("app-version",),
}

# The path segment every per-environment route starts with.
_ENVIRONMENTS_SEGMENT: Final[dict[ApiGeneration, str]] = {
    ApiGeneration.V3: "agents",
    ApiGeneration.V2: "environments",
}

# Only these actions may be built into a request.
CONTAINER_ACTIONS: Final = ("start", "stop", "restart", "redeploy")
PROJECT_ACTIONS: Final = ("up", "down", "restart", "redeploy")

# Arcane answers these project operations with a newline delimited log stream
# instead of a JSON envelope.
STREAMING_PROJECT_ACTIONS: Final = ("up", "redeploy")

# Redeploying a container has a route of its own in both generations. The
# other container actions are a query parameter of the container in 3.0.
_CONTAINER_ROUTE_ACTIONS: Final = ("redeploy",)

# Arcane paginates every list endpoint; ``-1`` asks for the full set.
_ALL_ITEMS: Final = "-1"

# Sorting the container list by this is what makes Arcane measure CPU and memory.
_STATS_SORT = "cpuUsage"

# Container actions block until Docker is done, and deploying a project can
# additionally pull images, so both get more headroom than a plain read.
ACTION_TIMEOUT: Final = 300
DEPLOY_TIMEOUT: Final = 900

# Refuse to buffer a reply larger than this. Every endpoint used here returns a
# small JSON document, so anything bigger means the URL does not point at an
# Arcane API and should not be allowed to exhaust memory.
MAX_RESPONSE_BYTES: Final = 32 * 1024 * 1024

# A host statistics sample is a few hundred bytes.
MAX_WS_MESSAGE_BYTES: Final = 256 * 1024
HOST_STATS_TIMEOUT: Final = 20
# Asked for but never used: the socket is closed after the first sample.
HOST_STATS_INTERVAL: Final = 60

# Only the first part of an error body is quoted back, with control characters
# removed so a hostile reply cannot forge log lines.
_ERROR_BODY_CHARS: Final = 200
_ERROR_BODY_BYTES: Final = 4096
_READ_CHUNK_BYTES: Final = 64 * 1024
_MAX_STREAM_LINE_BYTES: Final = 1024 * 1024


class ArcaneError(Exception):
    """Base error for all Arcane API failures."""


class ArcaneConnectionError(ArcaneError):
    """Raised when the Arcane instance cannot be reached."""


class ArcaneCertificateError(ArcaneConnectionError):
    """Raised when the certificate of the instance is not trusted."""


class ArcaneAuthenticationError(ArcaneError):
    """Raised when Arcane does not accept the API key at all."""


class ArcanePermissionError(ArcaneError):
    """Raised when the API key is valid but lacks a permission.

    This is kept apart from an authentication failure: asking the user for a
    new key does not help, they have to widen the permissions of the one they
    have.
    """


class ArcaneResponseError(ArcaneError):
    """Raised when Arcane answers with an unexpected payload or status."""


class ArcaneNotFoundError(ArcaneResponseError):
    """Raised when Arcane answers with HTTP 404.

    Telling this apart is what lets the client find out which API generation
    an instance speaks: the version endpoint of the other one does not exist.
    """


def validate_url(url: str) -> str:
    """Return a normalized instance URL, or raise ``ValueError``.

    Only plain http and https addresses are accepted. Userinfo in the URL is
    rejected: it would end up in log messages, and Arcane authenticates with
    the API key header, never with basic auth.
    """
    parts = urlsplit(url.strip())
    if parts.scheme not in ALLOWED_SCHEMES:
        raise ValueError("Only http:// and https:// addresses are supported")
    if not parts.hostname:
        raise ValueError("The address is missing a host name")
    if parts.username or parts.password:
        raise ValueError("Credentials in the address are not supported")
    if parts.query or parts.fragment:
        raise ValueError("The address must not contain a query or fragment")
    return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}"


def _stream_frame(line: bytes) -> dict[str, Any] | None:
    """Return one decoded frame of a log stream, or None if it is not one."""
    if not line.strip():
        return None
    try:
        frame = json_loads(line)
    except ValueError:
        return None
    return frame if isinstance(frame, dict) else None


def _stream_failure(line: bytes) -> str | None:
    """Return the error a stream frame reports, if it reports one."""
    frame = _stream_frame(line)
    if frame is None or (failure := frame.get("error")) is None:
        return None
    return _sanitize(str(failure))


def _stream_done(line: bytes) -> bool:
    """Return whether this frame is the one that closes a successful stream."""
    frame = _stream_frame(line)
    return frame is not None and frame.get("done") is True


def _update_failure(result: dict[str, Any]) -> str | None:
    """Return why a container update failed, if Arcane reports that it did.

    Arcane answers a finished update with HTTP 200 even when it could not
    apply it, and carries the outcome in the counters and the per resource
    items of the result instead.
    """
    items = result.get("items")
    errors = [
        _sanitize(str(item["error"]))
        for item in (items if isinstance(items, list) else ())
        if isinstance(item, dict) and item.get("error")
    ]
    failed = result.get("failed")
    if errors:
        return errors[0]
    if isinstance(failed, int) and failed > 0:
        return "Arcane could not apply the update"
    return None


def _sanitize(text: str) -> str:
    """Return text that is safe to put into an error message or log line."""
    return "".join(
        char if char.isprintable() else " " for char in text[:_ERROR_BODY_CHARS]
    ).strip()


@contextmanager
def _transport_errors(url: URL) -> Iterator[None]:
    """Turn a timeout or a failed connection into an ``ArcaneConnectionError``.

    It has to wrap reading the reply as well as sending the request: the
    timeout covers both, and Arcane may stop answering halfway through.
    """
    try:
        yield
    except TimeoutError as err:
        raise ArcaneConnectionError(f"Timeout while calling {url}") from err
    except ClientConnectorCertificateError as err:
        raise ArcaneCertificateError(
            f"The certificate of {url} is not trusted: {err}"
        ) from err
    except ClientError as err:
        raise ArcaneConnectionError(f"Error while calling {url}: {err}") from err


def _reject_redirected_socket(socket: ClientWebSocketResponse, url: URL) -> None:
    """Refuse a WebSocket that was reached through a redirect.

    aiohttp offers no way to turn redirects off for the WebSocket handshake, so
    the hop is detected afterwards: a redirect would already have replayed the
    API key header against the host it pointed at, which is exactly what the
    REST side refuses. The private attribute is read defensively; the test
    suite covers this path so a rename in aiohttp fails loudly there.
    """
    response = getattr(socket, "_response", None)
    if response is not None and getattr(response, "history", ()):
        raise ArcaneResponseError(
            f"{url} redirected to another address. Configure the address "
            f"Arcane is actually served on."
        )


class ArcaneClient:
    """Thin wrapper around the endpoints the integration needs."""

    def __init__(  # noqa: PLR0913
        self,
        session: ClientSession,
        url: str,
        api_key: str,
        *,
        timeout: int = DEFAULT_TIMEOUT,
        ssl_context: ssl.SSLContext | None = None,
        generation: ApiGeneration | None = None,
    ) -> None:
        """Initialize the client for a single Arcane instance.

        The API generation is found out on the first call when it is not
        given, and again on every version request, so an instance that is
        upgraded while Home Assistant runs keeps working.

        Without a TLS context of its own the client goes by what the session
        verifies.
        """
        api_key = api_key.strip()
        if not api_key:
            raise ValueError("The API key must not be empty")
        if any(char in api_key for char in "\r\n\x00"):
            raise ValueError("The API key contains invalid characters")

        self._session = session
        base = validate_url(url)
        scheme, _, rest = base.partition("://")
        netloc, slash, path = rest.partition("/")
        self._base_url = (
            f"{scheme}://{netloc}{slash}{quote(path, safe='/%')}{API_PATH}/"
        )
        self._api_key = api_key
        self._timeout = ClientTimeout(total=timeout)
        self._ssl: ssl.SSLContext | bool = ssl_context or True
        self._generation = generation

    @property
    def generation(self) -> ApiGeneration | None:
        """Return the API generation of the instance, once it is known."""
        return self._generation

    def _url(self, *segments: str) -> URL:
        """Build an API URL from fully escaped path segments.

        Container names, project IDs and environment IDs come from the Arcane
        API, so they are escaped rather than trusted: no segment can add a path
        of its own or walk out of ``/api/``. The URL is marked as encoded so
        the escaping is not undone before the request goes out.
        """
        path = "/".join(quote(str(segment), safe="") for segment in segments)
        return URL(self._base_url + path, encoded=True)

    async def _environments_url(self, *segments: str) -> URL:
        """Build the URL of a route under the environment list.

        Its path differs between the API generations, so the generation is
        found out first if no request has told it yet.
        """
        if self._generation is None:
            await self.async_get_version()
        generation = self._generation or ApiGeneration.V3
        return self._url(_ENVIRONMENTS_SEGMENT[generation], *segments)

    async def _environment_url(self, environment_id: str, *segments: str) -> URL:
        """Build the URL of a route that belongs to one environment."""
        return await self._environments_url(environment_id, *segments)

    async def _request(
        self,
        method: str,
        url: URL,
        *,
        params: dict[str, Any] | None = None,
        json: Any | None = None,
        timeout: int | None = None,
    ) -> Any:
        """Perform a request and return the decoded JSON body."""
        with _transport_errors(url):
            async with self._session.request(
                method,
                url,
                params=params,
                json=json,
                headers={HEADER_API_KEY: self._api_key},
                ssl=self._ssl,
                timeout=ClientTimeout(total=timeout) if timeout else self._timeout,
                # Redirects are not followed: aiohttp would replay the API key
                # header against whatever host the redirect points at.
                allow_redirects=False,
            ) as response:
                return await self._decode(response, url)

    @staticmethod
    async def _decode(response: ClientResponse, url: URL) -> Any:
        """Turn a response into JSON, mapping HTTP errors onto exceptions."""
        if response.status == HTTPStatus.UNAUTHORIZED:
            raise ArcaneAuthenticationError(f"Arcane rejected the API key for {url}")
        if response.status == HTTPStatus.FORBIDDEN:
            raise ArcanePermissionError(f"The API key is not allowed to call {url}")
        if HTTPStatus.MULTIPLE_CHOICES <= response.status < HTTPStatus.BAD_REQUEST:
            raise ArcaneResponseError(
                f"{url} redirected to another address. Configure the address "
                f"Arcane is actually served on."
            )
        if response.status >= HTTPStatus.BAD_REQUEST:
            # Only the first chunk is read: the body of an error reply is quoted
            # back to the user and is not trusted to be small.
            body = _sanitize(
                (await response.content.read(_ERROR_BODY_BYTES)).decode(
                    "utf-8", "replace"
                )
            )
            error = (
                ArcaneNotFoundError
                if response.status == HTTPStatus.NOT_FOUND
                else ArcaneResponseError
            )
            raise error(f"Arcane returned HTTP {response.status} for {url}: {body}")

        if (length := response.content_length) is not None and (
            length > MAX_RESPONSE_BYTES
        ):
            raise ArcaneResponseError(f"Reply from {url} is too large ({length} bytes)")
        chunks: list[bytes] = []
        size = 0
        async for chunk in response.content.iter_chunked(_READ_CHUNK_BYTES):
            size += len(chunk)
            if size > MAX_RESPONSE_BYTES:
                raise ArcaneResponseError(f"Reply from {url} is too large")
            chunks.append(chunk)
        raw = b"".join(chunks)

        if not raw.strip():
            # Some action endpoints answer without a body.
            return None
        try:
            return json_loads(raw)
        except ValueError as err:
            raise ArcaneResponseError(f"Invalid JSON from {url}") from err

    async def _stream(
        self, url: URL, *, timeout: int, params: dict[str, Any] | None = None
    ) -> None:
        """Run an operation that answers with a newline delimited log stream.

        The stream ends with ``{"done": true}`` on success or carries an
        ``{"error": ...}`` line on failure. Log lines in between are dropped:
        Home Assistant only needs to know whether the operation worked.
        """
        with _transport_errors(url):
            async with self._session.request(
                "POST",
                url,
                params=params,
                headers={HEADER_API_KEY: self._api_key},
                ssl=self._ssl,
                timeout=ClientTimeout(total=timeout),
                allow_redirects=False,
            ) as response:
                await self._read_stream(response, url)

    async def _read_stream(self, response: ClientResponse, url: URL) -> None:
        """Follow a log stream to its end, and raise if it reports a failure."""
        if response.status >= HTTPStatus.MULTIPLE_CHOICES:
            await self._decode(response, url)
            return

        done = False
        size = 0
        buffer = b""
        async for chunk in response.content.iter_chunked(_READ_CHUNK_BYTES):
            size += len(chunk)
            if size > MAX_RESPONSE_BYTES:
                raise ArcaneResponseError(f"Reply from {url} is too large")
            buffer += chunk
            lines = buffer.split(b"\n")
            # Lines are split here rather than read with readline so a
            # reply without newlines cannot grow the buffer unbounded.
            buffer = lines.pop()
            if len(buffer) > _MAX_STREAM_LINE_BYTES:
                raise ArcaneResponseError(f"Reply from {url} is malformed")
            for line in lines:
                if (failure := _stream_failure(line)) is not None:
                    raise ArcaneResponseError(failure)
                done = done or _stream_done(line)
        if (failure := _stream_failure(buffer)) is not None:
            raise ArcaneResponseError(failure)
        done = done or _stream_done(buffer)

        if not done:
            raise ArcaneResponseError(f"{url} ended without reporting that it finished")

    async def _get_data(self, url: URL, params: dict[str, Any] | None = None) -> Any:
        """Return the ``data`` member of an Arcane API envelope."""
        payload = await self._request("GET", url, params=params)
        if not isinstance(payload, dict) or "data" not in payload:
            raise ArcaneResponseError(f"Unexpected payload from {url}")
        return payload["data"]

    async def _get_list(self, url: URL, params: dict[str, Any]) -> list[dict[str, Any]]:
        """Return a list from an Arcane API envelope.

        Only null stands for an empty list. Taking anything else for one would
        read as if everything in it were gone.
        """
        data = await self._get_data(url, params)
        if data is None:
            return []
        if not isinstance(data, list):
            raise ArcaneResponseError(f"Unexpected payload from {url}")
        return [item for item in data if isinstance(item, dict)]

    async def async_get_version(self) -> dict[str, Any]:
        """Return version information about the Arcane instance.

        This is also how the API generation is found out: the version endpoint
        of the generation the instance does not speak answers with 404. The
        generation already known is asked first, so a steady instance costs a
        single request, and one upgraded in the meantime is noticed here.
        """
        known = self._generation or ApiGeneration.V3
        order = [known, *(item for item in ApiGeneration if item is not known)]
        for generation in order[:-1]:
            try:
                return self._accept_version(
                    generation,
                    await self._request("GET", self._url(*_VERSION_PATHS[generation])),
                )
            except ArcaneNotFoundError:
                continue
        generation = order[-1]
        return self._accept_version(
            generation,
            await self._request("GET", self._url(*_VERSION_PATHS[generation])),
        )

    def _accept_version(
        self, generation: ApiGeneration, payload: Any
    ) -> dict[str, Any]:
        """Remember the generation whose version endpoint answered."""
        if not isinstance(payload, dict):
            raise ArcaneResponseError("Unexpected payload for the version endpoint")
        self._generation = generation
        return payload

    async def async_get_environment_version(
        self, environment_id: str
    ) -> dict[str, Any]:
        """Return the Arcane version and update state of one environment."""
        data = await self._get_data(
            await self._environment_url(environment_id, "version")
        )
        return data if isinstance(data, dict) else {}

    async def async_upgrade(self, environment_id: str) -> None:
        """Upgrade the Arcane instance of an environment.

        Arcane pulls its own newer image and restarts itself, so the call is
        accepted and then carried out in the background.
        """
        await self._request(
            "POST",
            await self._environment_url(environment_id, "system", "upgrade"),
            timeout=ACTION_TIMEOUT,
        )

    async def async_get_environments(self) -> list[dict[str, Any]]:
        """Return every environment the API key may see."""
        return await self._get_list(
            await self._environments_url(), {"limit": _ALL_ITEMS}
        )

    async def async_get_containers(
        self,
        environment_id: str,
        *,
        include_internal: bool = False,
        include_hidden: bool = False,
        include_stats: bool = False,
    ) -> list[dict[str, Any]]:
        """Return all containers of an environment.

        Arcane only measures the containers when the list is sorted by what
        they use, and then adds a ``resourceSample`` to every running one. The
        order itself does not matter here.
        """
        params = {
            "limit": _ALL_ITEMS,
            "includeInternal": str(include_internal).lower(),
            "includeHidden": str(include_hidden).lower(),
        }
        if include_stats:
            params["sort"] = _STATS_SORT
        return await self._get_list(
            await self._environment_url(environment_id, "containers"), params
        )

    async def async_get_projects(self, environment_id: str) -> list[dict[str, Any]]:
        """Return all compose projects of an environment."""
        return await self._get_list(
            await self._environment_url(environment_id, "projects"),
            {"limit": _ALL_ITEMS},
        )

    async def async_get_image_counts(self, environment_id: str) -> dict[str, Any]:
        """Return image usage counts of an environment."""
        data = await self._get_data(
            await self._environment_url(environment_id, "images", "counts")
        )
        return data if isinstance(data, dict) else {}

    async def async_get_volume_counts(self, environment_id: str) -> dict[str, Any]:
        """Return volume usage counts of an environment."""
        data = await self._get_data(
            await self._environment_url(environment_id, "volumes", "counts")
        )
        return data if isinstance(data, dict) else {}

    async def async_get_network_counts(self, environment_id: str) -> dict[str, Any]:
        """Return network usage counts of an environment."""
        data = await self._get_data(
            await self._environment_url(environment_id, "networks", "counts")
        )
        return data if isinstance(data, dict) else {}

    async def async_get_docker_info(self, environment_id: str) -> dict[str, Any]:
        """Return Docker daemon information of an environment."""
        payload = await self._request(
            "GET",
            await self._environment_url(environment_id, "system", "docker", "info"),
        )
        return payload if isinstance(payload, dict) else {}

    async def async_container_action(
        self, environment_id: str, container_id: str, action: str
    ) -> None:
        """Run start, stop, restart or redeploy on a container."""
        if action not in CONTAINER_ACTIONS:
            raise ValueError(f"Unsupported container action: {action}")
        url = await self._environment_url(environment_id, "containers", container_id)
        params: dict[str, Any] | None = None
        if self._generation is ApiGeneration.V2 or action in _CONTAINER_ROUTE_ACTIONS:
            url = self._append(url, action)
        else:
            params = {"action": action}
        await self._request(
            "POST",
            url,
            params=params,
            timeout=DEPLOY_TIMEOUT if action == "redeploy" else ACTION_TIMEOUT,
        )

    async def async_update_container(
        self, environment_id: str, container_id: str
    ) -> dict[str, Any]:
        """Apply Arcane's update strategy to one container.

        Unlike a redeploy, which pulls the reference the container was created
        from again, this lets Arcane decide what the update is: a new digest of
        a moving tag, or a newer tag that it writes into the compose file of a
        container whose update policy follows versions. The call waits until
        Arcane is done and reports a failed update as an error.
        """
        result = await self._request(
            "POST",
            await self._environment_url(
                environment_id, "containers", container_id, "update"
            ),
            timeout=DEPLOY_TIMEOUT,
        )
        data = result.get("data") if isinstance(result, dict) else None
        if not isinstance(data, dict):
            return {}
        if (failure := _update_failure(data)) is not None:
            raise ArcaneResponseError(failure)
        return data

    async def async_get_release_notes(
        self,
        environment_id: str,
        image: str,
        *,
        version: str | None = None,
        digest: str | None = None,
    ) -> dict[str, Any]:
        """Return the release notes Arcane found for an image update.

        Arcane 3 reads the source repository from the image labels, looks up
        the GitHub release of the target version and caches it. Arcane 2 has
        no such endpoint, so nothing is asked for there.
        """
        if self._generation is None:
            await self.async_get_version()
        if self._generation is not ApiGeneration.V3:
            return {}
        params = {"imageRef": image}
        if version:
            params["version"] = version
        if digest:
            params["digest"] = digest
        data = await self._get_data(
            await self._environment_url(
                environment_id, "images", "updates", "releasenotes"
            ),
            params,
        )
        return data if isinstance(data, dict) else {}

    async def async_project_action(
        self, environment_id: str, project_id: str, action: str
    ) -> None:
        """Bring a compose project up or down, restart or redeploy it."""
        if action not in PROJECT_ACTIONS:
            raise ValueError(f"Unsupported project action: {action}")
        url = await self._environment_url(environment_id, "projects", project_id)
        params: dict[str, Any] | None = None
        if self._generation is ApiGeneration.V2:
            url = self._append(url, action)
        else:
            if action in STREAMING_PROJECT_ACTIONS:
                url = self._append(url, "deploy")
            params = {"action": action}
        if action in STREAMING_PROJECT_ACTIONS:
            await self._stream(url, timeout=DEPLOY_TIMEOUT, params=params)
            return
        await self._request("POST", url, params=params, timeout=ACTION_TIMEOUT)

    @staticmethod
    def _append(url: URL, segment: str) -> URL:
        """Add one fixed path segment to an already escaped URL."""
        return URL(f"{url}/{quote(segment, safe='')}", encoded=True)

    async def async_prune(
        self, environment_id: str, *, unused_images: bool
    ) -> dict[str, Any]:
        """Remove unused images, networks and build cache.

        Containers and volumes are never included: pruning those destroys data
        that cannot be pulled again.
        """
        payload = {
            "images": {"mode": "all" if unused_images else "dangling"},
            "networks": {"mode": "unused"},
            "buildCache": {"mode": "unused"},
        }
        result = await self._request(
            "POST",
            await self._environment_url(environment_id, "system", "prune"),
            json=payload,
            timeout=DEPLOY_TIMEOUT,
        )
        if isinstance(result, dict) and isinstance(result.get("data"), dict):
            return result["data"]
        return {}

    async def async_get_host_stats(
        self, environment_id: str, *, timeout: int = HOST_STATS_TIMEOUT
    ) -> dict[str, Any]:
        """Return one host statistics sample.

        Arcane only offers host CPU, memory and disk usage over a WebSocket. It
        sends the current sample immediately after the handshake, so a single
        sample is taken and the socket is closed again rather than held open.
        """
        url = (
            await self._environment_url(environment_id, "ws", "system", "stats")
        ).with_query({"interval": str(HOST_STATS_INTERVAL)})
        try:
            async with (
                asyncio.timeout(timeout),
                # The handshake and the single receive are bounded by the
                # timeout around this block, which keeps the call free of
                # aiohttp's shifting per-socket timeout parameters.
                self._session.ws_connect(
                    url,
                    headers={HEADER_API_KEY: self._api_key},
                    ssl=self._ssl,
                    max_msg_size=MAX_WS_MESSAGE_BYTES,
                    autoclose=True,
                ) as socket,
            ):
                _reject_redirected_socket(socket, url)
                message = await socket.receive()
                if message.type is not WSMsgType.TEXT:
                    raise ArcaneResponseError(
                        f"Host statistics stream at {url} sent no sample"
                    )
                sample = json_loads(message.data)
        except TimeoutError as err:
            raise ArcaneConnectionError(f"Timeout while calling {url}") from err
        except WSServerHandshakeError as err:
            if err.status == HTTPStatus.UNAUTHORIZED:
                raise ArcaneAuthenticationError(
                    f"Arcane rejected the API key for {url}"
                ) from err
            if err.status == HTTPStatus.FORBIDDEN:
                raise ArcanePermissionError(
                    f"The API key is not allowed to call {url}"
                ) from err
            raise ArcaneConnectionError(f"Error while calling {url}: {err}") from err
        except ClientError as err:
            raise ArcaneConnectionError(f"Error while calling {url}: {err}") from err
        except ValueError as err:
            raise ArcaneResponseError(f"Invalid JSON from {url}") from err

        return sample if isinstance(sample, dict) else {}

"""Creation of the API client, including the certificates it trusts."""

from __future__ import annotations

import re
import ssl
from collections.abc import Mapping
from typing import Any, Final

from homeassistant.const import CONF_API_KEY, CONF_URL, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import ArcaneClient
from .const import CONF_CA_CERTIFICATE

_CERTIFICATE: Final = re.compile(
    r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", re.DOTALL
)


def extract_certificates(text: str) -> str:
    """Return only the PEM certificates of a pasted text.

    Anything around them is dropped, so a private key that was pasted along
    with its certificate is never stored. Raises ``ValueError`` when the text
    holds no certificate.
    """
    if not (found := _CERTIFICATE.findall(text)):
        raise ValueError("No PEM certificate found")
    return "\n".join(found) + "\n"


def create_ssl_context(certificates: str) -> ssl.SSLContext:
    """Return a TLS context that trusts these certificates and nothing else.

    Loading certificates blocks, so this has to run in the executor. Raises
    ``ValueError`` for certificates that cannot be read.
    """
    try:
        context = ssl.create_default_context(cadata=certificates)
    except ssl.SSLError as err:
        raise ValueError(f"The CA certificate cannot be read: {err}") from err
    # Python 3.13 made these two the default. Home made CAs often leave out
    # extensions the strict mode insists on, while a self-signed certificate
    # that is trusted directly needs partial chains.
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    return context


async def async_create_client(
    hass: HomeAssistant, data: Mapping[str, Any]
) -> ArcaneClient:
    """Return a client for the connection settings of a config entry.

    Raises ``ValueError`` for settings no client can be made from.
    """
    context: ssl.SSLContext | None = None
    if certificates := data.get(CONF_CA_CERTIFICATE):
        context = await hass.async_add_executor_job(create_ssl_context, certificates)
    return ArcaneClient(
        async_get_clientsession(hass, verify_ssl=data.get(CONF_VERIFY_SSL, True)),
        data[CONF_URL],
        data[CONF_API_KEY],
        ssl_context=context,
    )

"""Tests for the certificates the client trusts, against a real TLS server."""

from __future__ import annotations

import asyncio
import ssl
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address
from pathlib import Path

import pytest
from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from homeassistant.core import HomeAssistant

from custom_components.arcane.api import ArcaneCertificateError, ArcaneConnectionError
from custom_components.arcane.client import async_create_client, extract_certificates


def _expect_refused_handshakes() -> None:
    """Keep a client hanging up on the test server from failing the test."""
    loop = asyncio.get_running_loop()
    previous = loop.get_exception_handler()

    def handle(loop: asyncio.AbstractEventLoop, context: dict) -> None:
        if isinstance(context.get("exception"), ConnectionResetError | ssl.SSLError):
            return
        if previous is not None:
            previous(loop, context)
        else:
            loop.default_exception_handler(context)

    loop.set_exception_handler(handle)


type ServeTls = Callable[..., Awaitable[tuple[str, str, str]]]


def _issue(
    name: str, issuer: tuple[x509.Certificate, ec.EllipticCurvePrivateKey] | None = None
) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    """Issue a CA, or a certificate for a host when there is an issuer.

    Only the bare minimum of extensions is set, the way home made CAs do it.
    """
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer[0].subject if issuer else subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
    )
    if issuer is None:
        extension = x509.BasicConstraints(ca=True, path_length=None)
    else:
        extension = x509.SubjectAlternativeName([x509.IPAddress(ip_address(name))])
    builder = builder.add_extension(extension, critical=False)
    return builder.sign(issuer[1] if issuer else key, hashes.SHA256()), key


def _pem(certificate: x509.Certificate) -> str:
    """Return a certificate as PEM."""
    return certificate.public_bytes(serialization.Encoding.PEM).decode()


def _key_pem(key: ec.EllipticCurvePrivateKey) -> str:
    """Return a private key as PEM."""
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


@pytest.fixture
def tls_arcane(aiohttp_server, socket_enabled, tmp_path: Path) -> ServeTls:
    """Return a function serving a certificate issued by an own CA for an address."""

    async def version(request: web.Request) -> web.Response:
        return web.json_response({"currentVersion": "v3.0.0"})

    async def serve(issued_for: str = "127.0.0.1") -> tuple[str, str, str]:
        _expect_refused_handshakes()
        ca = _issue("Home CA")
        certificate, key = _issue(issued_for, ca)
        chain = tmp_path / "server.pem"
        chain.write_text(_pem(certificate) + _key_pem(key))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(chain)
        app = web.Application()
        app.router.add_get("/api/app/version", version)
        server = await aiohttp_server(app, ssl=context)
        return f"https://127.0.0.1:{server.port}", _pem(ca[0]), _pem(certificate)

    return serve


async def _version(hass: HomeAssistant, url: str, ca: str | None) -> dict:
    """Ask for the version with the given CA certificate."""
    data = {"url": url, "api_key": "secret", "verify_ssl": True}
    if ca is not None:
        data["ca_certificate"] = ca
    client = await async_create_client(hass, data)
    return await client.async_get_version()


async def test_own_ca_is_trusted(hass: HomeAssistant, tls_arcane) -> None:
    """The CA that issued the certificate, or the certificate itself, will do."""
    url, ca, certificate = await tls_arcane()

    assert await _version(hass, url, ca) == {"currentVersion": "v3.0.0"}
    assert await _version(hass, url, certificate) == {"currentVersion": "v3.0.0"}


async def test_unknown_ca_is_refused(hass: HomeAssistant, tls_arcane) -> None:
    """Without the right CA nothing is sent, and the reason is told apart."""
    url, _ca, _certificate = await tls_arcane()

    with pytest.raises(ArcaneCertificateError):
        await _version(hass, url, None)
    with pytest.raises(ArcaneCertificateError):
        await _version(hass, url, _pem(_issue("Some other CA")[0]))


async def test_host_name_is_still_checked(hass: HomeAssistant, tls_arcane) -> None:
    """A trusted CA does not make a certificate valid for any other host."""
    url, ca, _certificate = await tls_arcane("192.0.2.1")

    with pytest.raises(ArcaneConnectionError):
        await _version(hass, url, ca)


def test_private_key_is_never_kept() -> None:
    """Only the certificates of a pasted bundle are kept."""
    certificate, key = _issue("Home CA")

    kept = extract_certificates(f"notes\n{_key_pem(key)}\n{_pem(certificate)}")

    assert kept == _pem(certificate)
    with pytest.raises(ValueError, match="No PEM certificate"):
        extract_certificates(_key_pem(key))

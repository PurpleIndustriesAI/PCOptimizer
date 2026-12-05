"""Explicitly consented, bounded provider and endpoint research.

No request occurs at import time or during ordinary telemetry sampling. Only user
supplied HTTPS endpoints are contacted. Coordinates and precise locations are not
returned or persisted by this module.
"""
from __future__ import annotations

import html
import http.client
import ipaddress
import json
import re
import socket
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request

MAX_RESPONSE_BYTES = 1024 * 1024
MAX_EXCERPT_CHARS = 6000


@contextmanager
def _open_public_https(request, timeout):
    """Connect to a validated numeric address, retaining TLS hostname checks.

    Using a pinned address prevents a second DNS lookup from changing a public
    destination into a local one. HTTP redirects and environment proxies are
    deliberately not used for these narrowly consented requests.
    """
    url = request.full_url
    parsed = urlsplit(url)
    port = parsed.port or 443
    addresses = {item[4][0] for item in socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)}
    if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
        raise ValueError("Local, private, and special use research destinations are blocked.")
    address = sorted(addresses)[0]
    connection = http.client.HTTPSConnection(parsed.hostname, port, timeout=timeout)
    connection._create_connection = lambda ignored, timeout, source_address=None: socket.create_connection(
        (address, port), timeout, source_address)
    try:
        path = urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
        connection.request("GET", path, headers=dict(request.header_items()))
        response = connection.getresponse()
        if 300 <= response.status < 400:
            raise ValueError("Redirects are blocked before contact. Enter the final public HTTPS URL.")
        if response.status != 200:
            raise ValueError(f"Research service returned HTTP {response.status}.")
        response.geturl = lambda: url
        yield response
    finally:
        connection.close()


def _public_https_url(value: str, allow_template: bool = False) -> str:
    """Validate a public HTTPS URL without credentials or local destinations."""
    value = str(value or "").strip()
    if len(value) > 2048:
        raise ValueError("URL is too long.")
    parsed = urlsplit(value)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ValueError("Only HTTPS URLs with a host are accepted.")
    if parsed.username or parsed.password or parsed.fragment:
        raise ValueError("Credentials and fragments are not accepted in research URLs.")
    host = parsed.hostname
    if parsed.port not in (None, 443):
        raise ValueError("Research URLs must use the standard HTTPS port.")
    if any(ord(char) < 32 for char in value):
        raise ValueError("Control characters are not accepted in research URLs.")
    if allow_template:
        if value.count("{ip}") != 1:
            raise ValueError("An endpoint research URL must contain exactly one {ip} placeholder.")
        return urlunsplit(parsed)
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)}
    except socket.gaierror as exc:
        raise ValueError("Research host could not be resolved.") from exc
    if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
        raise ValueError("Local, private, and special use research destinations are blocked.")
    return urlunsplit(parsed)


def _read_text(url: str, timeout: float, opener) -> str:
    request = Request(url, headers={"User-Agent": "PCOptimizer/1.6 NetworkResearch", "Accept": "text/html, application/json, text/plain"})
    with opener(request, timeout=timeout) as response:
        final_url = _public_https_url(response.geturl())
        if final_url != url:
            raise ValueError("Redirects are not followed automatically. Enter the final public HTTPS URL.")
        content_type = str(response.headers.get("Content-Type", "")).lower()
        if not any(kind in content_type for kind in ("text/", "json", "xml", "html")):
            raise ValueError("The research response is not readable text.")
        payload = response.read(MAX_RESPONSE_BYTES + 1)
        if len(payload) > MAX_RESPONSE_BYTES:
            raise ValueError("The research response exceeds the one megabyte limit.")
        charset = response.headers.get_content_charset() or "utf-8"
        try:
            return payload.decode(charset, errors="replace")
        except LookupError as exc:
            raise ValueError("The response declared an unsupported text encoding.") from exc


def _public_excerpt(text: str) -> str:
    """Remove markup and precise coordinates before showing untrusted content."""
    if text.lstrip().startswith(("{", "[")):
        try:
            def redact(value):
                if isinstance(value, dict):
                    return {key: ("[precise location omitted]" if key.lower() in
                            {"lat", "lon", "lng", "latitude", "longitude", "coordinates", "loc"}
                            else redact(item)) for key, item in value.items()}
                if isinstance(value, list):
                    return [redact(item) for item in value]
                return value
            text = json.dumps(redact(json.loads(text)), ensure_ascii=False, indent=2)
        except (ValueError, TypeError):
            pass
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"(?<![\w.])[+-]?\d{1,3}\.\d{4,}\s*,\s*[+-]?\d{1,3}\.\d{4,}(?![\w.])", "[precise coordinates omitted]", text)
    return re.sub(r"\s+", " ", text).strip()[:MAX_EXCERPT_CHARS]


def research_provider(provider: str, broad_region: str, notice_url: str, *, consent: bool,
                      timeout: float = 8.0, opener=None) -> dict[str, Any]:
    """Read one user supplied provider notice after explicit consent."""
    if consent is not True:
        return {"status": "consent_required", "detail": "Enable external research before requesting provider information."}
    provider = str(provider or "").strip()[:120]
    broad_region = str(broad_region or "").strip()[:120]
    if not provider or not broad_region:
        return {"status": "invalid", "detail": "Enter a provider name and broad region, not a precise address."}
    try:
        url = _public_https_url(notice_url)
        excerpt = _public_excerpt(_read_text(url, min(10.0, max(1.0, timeout)), opener or _open_public_https))
        return {
            "status": "retrieved", "provider": provider, "broad_region": broad_region,
            "source_url": url, "excerpt": excerpt,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "limits": "Provider supplied text is not independently verified. A notice in the same region does not establish a route problem or a better provider. No precise location was requested.",
        }
    except (ValueError, OSError, http.client.HTTPException) as exc:
        return {"status": "unavailable", "detail": str(exc)[:400], "source_url": None}


def research_endpoint(address: str, query_url_template: str, *, consent: bool,
                      timeout: float = 8.0, opener=None) -> dict[str, Any]:
    """Query only a user configured public HTTPS endpoint information service."""
    if consent is not True:
        return {"status": "consent_required", "detail": "Enable external research before sharing a candidate IP."}
    try:
        ip = ipaddress.ip_address(address)
        if not ip.is_global:
            raise ValueError("Only public candidate addresses can be researched.")
        template = _public_https_url(query_url_template, allow_template=True)
        url = template.replace("{ip}", str(ip))
        url = _public_https_url(url)
        excerpt = _public_excerpt(_read_text(url, min(10.0, max(1.0, timeout)), opener or _open_public_https))
        return {
            "status": "retrieved", "candidate_address": str(ip), "source_url": url,
            "excerpt": excerpt,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "limits": "Third party endpoint information may be inaccurate. It does not confirm game server identity, route quality, provider performance, or physical location.",
        }
    except (ValueError, OSError, http.client.HTTPException) as exc:
        return {"status": "unavailable", "detail": str(exc)[:400], "source_url": None}

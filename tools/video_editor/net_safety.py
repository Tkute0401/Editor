"""Unified SSRF validation and redirect-safe HTTP fetching."""

from __future__ import annotations

import ipaddress
import socket
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


def _check_ip_public(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address, host: str) -> None:
    """Reject any non-public, loopback, link-local, reserved, multicast, or IPv4-mapped private IP."""
    candidates = [ip_obj]
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        candidates.append(ip_obj.ipv4_mapped)
    for ip in candidates:
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
            or not ip.is_global
        ):
            raise ValueError(f"Non-public IP blocked ({ip}) for host '{host}'.")


def validate_public_url(
    url: str,
    *,
    allow_http: bool = False,
    allowed_domains: set[str] | frozenset[str] | None = None,
) -> str:
    """
    Validate that `url` uses a permitted scheme, optional domain allowlist, and resolves
    strictly to public global IP addresses (blocks private, loopback, link-local, reserved,
    multicast, IPv6, IPv4-mapped IPv6, and DNS resolution failures).
    """
    cleaned = (url or "").strip()
    if not cleaned or cleaned.startswith("-"):
        raise ValueError("URL cannot be empty or start with '-'.")
    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    allowed_schemes = {"http", "https"} if allow_http else {"https"}
    if scheme not in allowed_schemes or not parsed.netloc:
        raise ValueError(f"Unsupported URL scheme or host: {url}")

    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        raise ValueError("URL missing hostname.")
    if host in {"localhost", "127.0.0.1", "0.0.0.0", "::1"} or host.endswith(".local"):
        raise ValueError(f"Private/local host blocked: {host}")

    if allowed_domains is not None:
        if host not in allowed_domains and not host.endswith(".archive.org"):
            raise ValueError(
                f"Domain '{host}' is not in the allowlist ({', '.join(sorted(allowed_domains))})."
            )

    # Check literal IP first if host is an IP address
    try:
        lit_ip = ipaddress.ip_address(host)
        _check_ip_public(lit_ip, host)
        return cleaned
    except ValueError as exc:
        if "Non-public IP blocked" in str(exc):
            raise

    # Resolve DNS; resolution failure is a rejection (no fail-open)
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise ValueError(f"DNS resolution failed for '{host}': {exc}") from exc

    if not infos:
        raise ValueError(f"DNS resolution returned no addresses for '{host}'.")

    for res in infos:
        ip_str = str(res[4][0]).split("%", 1)[0]
        ip = ipaddress.ip_address(ip_str)
        _check_ip_public(ip, host)

    return cleaned


def safe_http_get(
    url: str,
    *,
    timeout: float = 20.0,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    verify: Any = True,
    max_redirects: int = 5,
    allow_http: bool = True,
    allowed_domains: set[str] | frozenset[str] | None = None,
) -> httpx.Response:
    """
    Perform an HTTP GET that validates the initial URL and manually follows up to `max_redirects`
    hops, re-validating every redirect target against SSRF before connecting.
    """
    cur_url = validate_public_url(url, allow_http=allow_http, allowed_domains=allowed_domains)
    cur_params = params
    with httpx.Client(timeout=timeout, verify=verify, headers=headers, follow_redirects=False) as client:
        for _hop in range(max_redirects + 1):
            resp = client.get(cur_url, params=cur_params)
            cur_params = None  # Query params apply only to the initial request
            if resp.status_code in _REDIRECT_STATUSES:
                loc = resp.headers.get("location") or resp.headers.get("Location")
                if not loc:
                    return resp
                next_url = urljoin(cur_url, loc.strip())
                cur_url = validate_public_url(next_url, allow_http=allow_http, allowed_domains=allowed_domains)
                continue
            return resp
    raise ValueError(f"Exceeded max_redirects ({max_redirects}) fetching '{url}'.")

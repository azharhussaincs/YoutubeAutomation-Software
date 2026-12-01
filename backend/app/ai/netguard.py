"""Classify endpoints as private (local network) or external. Used to enforce offline mode."""

from __future__ import annotations

import ipaddress
import socket
from functools import lru_cache
from urllib.parse import urlparse


def _private_ip(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.is_loopback or a.is_private or a.is_link_local


@lru_cache(maxsize=256)
def is_private_host(host: str) -> bool:
    host = host.strip("[]").lower()
    if host in ("localhost",) or host.endswith((".localhost", ".local", ".lan", ".internal", ".home.arpa")):
        return True
    if _private_ip(host):
        return True
    if "." not in host:  # single-label names (docker services, LAN hosts)
        return True
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False  # unresolvable public-looking name: treat as external (safe default)
    return bool(infos) and all(_private_ip(i[4][0]) for i in infos)


def is_private_endpoint(url: str | None) -> bool:
    """True when the endpoint stays on this machine / private network. No URL = in-process."""
    if not url:
        return True
    host = urlparse(url).hostname
    return bool(host) and is_private_host(host)

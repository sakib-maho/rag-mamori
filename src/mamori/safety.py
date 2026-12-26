"""Refuse to run against anything that was not created for this run."""

from __future__ import annotations

from ipaddress import ip_address
from urllib.parse import urlsplit

from mamori.adapters import Environment, Target


def is_isolated(target: Target, env: Environment) -> bool:
    """True if the target uses this run's collection name and is in-process, local or loopback."""
    if not target.collection.startswith(env.collection):
        return False
    if target.endpoint is not None and not _is_loopback(target.endpoint):
        return False
    return target.path is None or target.path.resolve().is_relative_to(env.directory.resolve())


def _is_loopback(endpoint: str) -> bool:
    try:
        parts = urlsplit(endpoint)
        host = parts.hostname
        if host is None or parts.username is not None:
            return False
        return host == "localhost" or ip_address(host).is_loopback
    except ValueError:
        return False

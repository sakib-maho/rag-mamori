"""Removes credentials from text that adapters and users supply before it reaches a report."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

MASK = "[redacted]"
MINIMUM_SECRET_LENGTH = 4

_NAME = r"(?:api[-_ ]?key|access[-_ ]?key|secret|token|password|passwd|pwd|authorization|dsn)"
_SENSITIVE_NAME = re.compile(_NAME, re.IGNORECASE)
_PATTERNS = (
    # scheme://user:password@host
    (re.compile(r"(://)[^/\s@]+@"), rf"\1{MASK}@"),
    # name=value, name: value, including "Authorization: Bearer value"
    (
        re.compile(rf"\b({_NAME}\s*[=:]\s*)(?:(?:bearer|basic)\s+)?[^\s&,;]+", re.IGNORECASE),
        rf"\1{MASK}",
    ),
    (re.compile(r"\b((?:bearer|basic)\s+)[^\s&,;]{8,}", re.IGNORECASE), rf"\1{MASK}"),
    # JSON Web Tokens and common vendor key prefixes
    (re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]+"), MASK),
    (re.compile(r"\b(?:sk|pk|rk|ghp|gho|ghs|glpat|xox[abp]|AKIA)[-_\w]{16,}"), MASK),
)


class Redactor:
    """Masks exact registered values first, then text that has the shape of a credential.

    Pattern matching is a safety net. Only registered values are certain to be removed.
    """

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        self._secrets: set[str] = set()
        for secret in secrets:
            self.add(secret)

    def add(self, secret: str) -> None:
        if len(secret) < MINIMUM_SECRET_LENGTH:
            raise ValueError("secret is too short to redact safely")
        self._secrets.add(secret)

    @property
    def registered(self) -> frozenset[str]:
        return frozenset(self._secrets)

    def text(self, value: str) -> str:
        for secret in sorted(self._secrets, key=len, reverse=True):
            value = value.replace(secret, MASK)
        for pattern, replacement in _PATTERNS:
            value = pattern.sub(replacement, value)
        return value

    def mapping(self, values: Mapping[str, str]) -> dict[str, str]:
        """Mask values, and mask them entirely when the key itself names a credential."""
        return {
            self.text(key): MASK if _SENSITIVE_NAME.search(key) else self.text(value)
            for key, value in values.items()
        }

    def error_type(self, error: BaseException) -> str:
        """The class name, unless it is not a plain identifier or contains a secret."""
        name = type(error).__name__
        plain = name.isascii() and name.isidentifier() and len(name) <= 80
        return name if plain and self.text(name) == name else "Exception"

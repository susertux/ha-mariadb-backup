"""Zentrale Redaktion von Secrets an Logging- und Statusgrenzen."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any


def redact_text(
    value: object,
    secrets: Iterable[str | None],
    *,
    limit: int | None = 4000,
) -> str:
    """Ersetzt Secrets zuerst in absteigender Länge, damit Überlappungen nicht leaken."""

    text = str(value)
    unique = {secret for secret in secrets if secret}
    for secret in sorted(unique, key=lambda item: (-len(item), item)):
        text = text.replace(secret, "***")
    return text if limit is None else text[:limit]


def redact_value(value: Any, secrets: Iterable[str | None]) -> Any:
    """Redigiert Strings rekursiv in Status-Payloads, ohne deren Struktur zu ändern."""

    if isinstance(value, str):
        return redact_text(value, secrets, limit=None)
    if isinstance(value, list):
        return [redact_value(item, secrets) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_value(item, secrets) for item in value)
    if isinstance(value, dict):
        return {key: redact_value(item, secrets) for key, item in value.items()}
    return value

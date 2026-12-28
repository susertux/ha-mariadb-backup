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


def redact_value(
    value: dict[str, Any], secrets: Iterable[str | None]
) -> dict[str, Any]:
    """Redigiert freie Textfelder, ohne technische Statuswerte zu verändern."""

    payload = dict(value)
    for field in ("error", "warnings"):
        item = payload.get(field)
        if isinstance(item, str):
            payload[field] = redact_text(item, secrets, limit=None)
        elif isinstance(item, list):
            payload[field] = [
                redact_text(entry, secrets, limit=None)
                if isinstance(entry, str)
                else entry
                for entry in item
            ]
    return payload

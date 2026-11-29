"""Stable, typed application errors.

Messages are constructed by NemuGraph code and must never embed user-controlled
values such as credentials, file contents, URLs, or raw exception text.
"""

from __future__ import annotations


class NemuError(Exception):
    """Base class for all NemuGraph errors with a stable machine-readable code."""

    code: str = "nemu_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class ConfigError(NemuError):
    """Configuration is missing, unreadable, or invalid."""

    code = "invalid_config"


class InvalidDataError(NemuError):
    """Stored or supplied data does not match the supported schema."""

    code = "invalid_data"


class NotFoundError(NemuError):
    """A requested local entity does not exist."""

    code = "not_found"


class RevisionConflictError(NemuError):
    """A revision publication lost a compare-and-swap race or conflicted."""

    code = "revision_conflict"


class StorageError(NemuError):
    """Local storage could not complete an operation."""

    code = "storage_error"


class ProviderUnavailableError(NemuError):
    """An external provider could not be reached or was temporarily unavailable."""

    code = "provider_unavailable"


class ProviderResponseError(NemuError):
    """An external provider returned a non-success or malformed response."""

    code = "provider_response"

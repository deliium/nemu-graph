"""Shared offline test setup.

The fixture removes inherited AI/agent environment variables before every test so
that settings are always explicit. Subprocess tests use ``clean_environment`` to
build the same isolated environment while keeping the keys required by the active
virtual environment.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

_CLEARED_PREFIXES = ("NEMU_", "LANGSMITH_", "LANGCHAIN_")


def clean_environment() -> dict[str, str]:
    """Return the process environment without inherited Nemu/agent overrides."""

    return {
        key: value for key, value in os.environ.items() if not key.startswith(_CLEARED_PREFIXES)
    }


@pytest.fixture(autouse=True)
def _isolate_environment(
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> Iterator[None]:
    authorized_live = (
        request.node.get_closest_marker("deepseek_live") is not None
        and os.environ.get("NEMU_DEEPSEEK_LIVE") == "1"
        and os.environ.get("NEMU_LLM_PROVIDER") == "deepseek"
        and os.environ.get("NEMU_DEEPSEEK_SMOKE_AUTHORIZED") == "1"
    )

    for key in list(os.environ):
        if key.startswith(_CLEARED_PREFIXES):
            if authorized_live and key.startswith("NEMU_"):
                continue

            monkeypatch.delenv(key, raising=False)

    yield

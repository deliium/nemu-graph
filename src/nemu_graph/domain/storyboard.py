"""Creative domain schemas (IO-free)."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, field_validator, model_validator


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Panel(_StrictModel):
    """One manga panel with its description and dialogue lines."""

    id: UUID
    description: str
    dialogue: list[str]

    @field_validator("description")
    @classmethod
    def _description_is_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("description: blank")
        return value


class Page(_StrictModel):
    """One storyboard page in creative reading order."""

    id: UUID
    panels: list[Panel]


class Storyboard(_StrictModel):
    """Versioned creative structure owned by ``storyboard.json``."""

    schema_version: Literal[1]
    title: str
    pages: list[Page]

    @field_validator("schema_version", mode="before")
    @classmethod
    def _version_is_exact_integer(cls, value: object) -> object:
        if type(value) is not int or value != 1:
            raise ValueError("schema_version: unsupported")
        return value

    @field_validator("title")
    @classmethod
    def _title_is_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("title: blank")
        return value

    @model_validator(mode="after")
    def _ids_are_unique(self) -> Storyboard:
        page_ids: set[UUID] = set()
        panel_ids: set[UUID] = set()
        for page in self.pages:
            if page.id in page_ids:
                raise ValueError("pages: duplicate_id")
            page_ids.add(page.id)
            for panel in page.panels:
                if panel.id in panel_ids:
                    raise ValueError("panels: duplicate_id")
                panel_ids.add(panel.id)
        return self

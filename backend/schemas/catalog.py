from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


ProductKind = Literal["simple", "variable", "fixed_bundle", "variable_bundle"]


class CatalogDraftFields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    title: str = Field(default="", max_length=255)
    description: str | None = Field(default=None, max_length=32_000)
    brand: str | None = Field(default=None, max_length=255)
    manufacturer: str | None = Field(default=None, max_length=255)


class CatalogDraftCreate(CatalogDraftFields):
    kind: ProductKind


class CatalogDraftPatch(CatalogDraftFields):
    expected_version: Annotated[int, Field(ge=1, le=2_147_483_647)]


class CatalogDraftResult(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    kind: ProductKind
    status: Literal["draft"]
    version: int
    title: str
    description: str | None
    brand: str | None
    manufacturer: str | None

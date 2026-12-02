"""Pydantic v2 DTOs for the IAM bounded context."""

from __future__ import annotations

from datetime import datetime  # noqa: TC003
from typing import Literal
from uuid import UUID  # noqa: TC003

from pydantic import BaseModel, ConfigDict, Field


class TenantCreate(BaseModel):
    slug: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=255)
    timezone: str = Field(default="Europe/Moscow", min_length=1, max_length=64)
    base_currency: str = Field(default="RUB", min_length=3, max_length=3)
    costing_method: Literal["FIFO", "AVCO"] = "FIFO"
    stock_policy: Literal["STRICT_BLOCK", "PERMISSIVE"] = "PERMISSIVE"
    trash_enabled: bool = True


class TenantRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    slug: str
    name: str
    timezone: str
    base_currency: str
    costing_method: Literal["FIFO", "AVCO"]
    stock_policy: Literal["STRICT_BLOCK", "PERMISSIVE"]
    trash_enabled: bool
    closed_periods: dict[str, str]
    created_at: datetime


class DepartmentCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    external_code: str | None = Field(default=None, max_length=255)
    archived: bool = False


class DepartmentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    name: str
    external_code: str | None
    archived: bool

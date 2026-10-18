from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class TaskStatus(StrEnum):
    CREATED = "created"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    CONFIRMED = "confirmed"
    FAILED = "failed"


class TaskMode(StrEnum):
    DEMO = "demo"
    UPLOAD = "upload"


class Product(BaseModel):
    id: str
    task_id: str
    sku: str
    name: str
    category: str
    material: str
    size: str
    color: str
    image_filename: str
    image_url: str | None
    missing_fields: list[str] = Field(default_factory=list)
    updated_at: str


class ProductUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku: str | None = Field(default=None, max_length=120)
    name: str | None = Field(default=None, max_length=200)
    category: str | None = Field(default=None, max_length=120)
    material: str | None = Field(default=None, max_length=200)
    size: str | None = Field(default=None, max_length=120)
    color: str | None = Field(default=None, max_length=120)


class TaskFile(BaseModel):
    id: str
    kind: str
    original_name: str
    url: str | None


class TaskSummary(BaseModel):
    id: str
    title: str
    mode: TaskMode
    status: TaskStatus
    created_at: str
    updated_at: str
    product_count: int
    missing_count: int


class TaskDetail(TaskSummary):
    products: list[Product] = Field(default_factory=list)
    files: list[TaskFile] = Field(default_factory=list)


class AgentRun(BaseModel):
    run_id: str
    task_id: str
    capability_id: str
    status: str
    started_at: str
    finished_at: str | None
    result: dict[str, Any] | None
    error: str | None

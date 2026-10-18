from __future__ import annotations

from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, Field


class AgentRunStatus(StrEnum):
    SUCCEEDED = "succeeded"
    NEEDS_CONFIRMATION = "needs_confirmation"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"


class InputRef(BaseModel):
    file_id: str
    kind: str
    name: str
    url: str | None = None


class ArtifactRef(BaseModel):
    kind: str
    name: str
    url: str | None = None


class PendingItem(BaseModel):
    product_id: str
    sku: str
    missing_fields: list[str] = Field(default_factory=list)


class AgentRequest(BaseModel):
    task_id: str
    capability_id: str
    input_refs: list[InputRef] = Field(default_factory=list)
    payload: dict[str, Any] = Field(default_factory=dict)


class AgentResult(BaseModel):
    status: AgentRunStatus
    output: dict[str, Any] = Field(default_factory=dict)
    pending_items: list[PendingItem] = Field(default_factory=list)
    artifact_refs: list[ArtifactRef] = Field(default_factory=list)


class AgentCapability(BaseModel):
    id: str
    name: str
    description: str
    implemented: bool


@runtime_checkable
class AgentExecutor(Protocol):
    async def execute(self, request: AgentRequest) -> AgentResult:
        """Execute one bounded agent capability."""

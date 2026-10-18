from __future__ import annotations

import asyncio

import pytest

from app.agents.contracts import AgentRequest
from app.agents.registry import CapabilityUnavailableError, build_default_registry


def request_for(capability_id: str) -> AgentRequest:
    return AgentRequest(
        task_id="task-1",
        capability_id=capability_id,
        input_refs=[],
        payload={"products": []},
    )


def test_registry_exposes_three_capabilities() -> None:
    registry = build_default_registry()
    capabilities = registry.list_capabilities()

    assert [item.id for item in capabilities] == [
        "product_profile",
        "quotation",
        "catalog_package",
    ]
    assert [item.implemented for item in capabilities] == [True, False, False]


def test_registry_rejects_unimplemented_capability() -> None:
    registry = build_default_registry()

    with pytest.raises(CapabilityUnavailableError, match="目录备样"):
        asyncio.run(registry.dispatch(request_for("catalog_package")))

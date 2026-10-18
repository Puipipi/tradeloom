from __future__ import annotations

from dataclasses import dataclass

from .contracts import AgentCapability, AgentExecutor, AgentRequest, AgentResult
from .local import LocalProductProfileExecutor


class CapabilityUnavailableError(Exception):
    def __init__(self, capability: AgentCapability) -> None:
        super().__init__(
            f"能力「{capability.name}」尚未接入，当前只保留接口与能力描述。"
        )
        self.capability = capability


class UnknownCapabilityError(Exception):
    def __init__(self, capability_id: str) -> None:
        super().__init__(f"未知 Agent 能力：{capability_id}")
        self.capability_id = capability_id


@dataclass
class _Registration:
    capability: AgentCapability
    executor: AgentExecutor | None


class AgentRegistry:
    def __init__(self) -> None:
        self._registrations: dict[str, _Registration] = {}

    def register(
        self,
        capability: AgentCapability,
        executor: AgentExecutor | None = None,
    ) -> None:
        self._registrations[capability.id] = _Registration(
            capability=capability,
            executor=executor,
        )

    def list_capabilities(self) -> list[AgentCapability]:
        return [item.capability for item in self._registrations.values()]

    async def dispatch(self, request: AgentRequest) -> AgentResult:
        registration = self._registrations.get(request.capability_id)
        if registration is None:
            raise UnknownCapabilityError(request.capability_id)
        if registration.executor is None:
            raise CapabilityUnavailableError(registration.capability)
        return await registration.executor.execute(request)


def build_default_registry() -> AgentRegistry:
    registry = AgentRegistry()
    registry.register(
        AgentCapability(
            id="product_profile",
            name="产品资料整理",
            description="归一产品资料，按文件名与货号精确匹配图片，并列出待确认项。",
            implemented=True,
        ),
        LocalProductProfileExecutor(),
    )
    registry.register(
        AgentCapability(
            id="quotation",
            name="询报价",
            description="未来接入报价依据与区间整理；当前没有真实数据和执行器。",
            implemented=False,
        )
    )
    registry.register(
        AgentCapability(
            id="catalog_package",
            name="目录备样",
            description="未来接入目录与备样文件生成；当前没有印刷执行器。",
            implemented=False,
        )
    )
    return registry

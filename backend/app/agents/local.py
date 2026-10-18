from __future__ import annotations

from .contracts import (
    AgentRequest,
    AgentResult,
    AgentRunStatus,
    PendingItem,
)


class LocalProductProfileExecutor:
    """Deterministic local demo executor. It does not infer missing values."""

    async def execute(self, request: AgentRequest) -> AgentResult:
        products = request.payload.get("products", [])
        pending: list[PendingItem] = []
        for product in products:
            missing = [str(item) for item in product.get("missing_fields", [])]
            if missing:
                pending.append(
                    PendingItem(
                        product_id=str(product.get("id", "")),
                        sku=str(product.get("sku", "")),
                        missing_fields=missing,
                    )
                )

        status = (
            AgentRunStatus.NEEDS_CONFIRMATION
            if pending
            else AgentRunStatus.SUCCEEDED
        )
        return AgentResult(
            status=status,
            output={
                "product_count": len(products),
                "pending_count": len(pending),
                "execution_mode": "local_demo",
            },
            pending_items=pending,
        )

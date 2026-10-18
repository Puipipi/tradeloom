from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from .agents.contracts import InputRef
from .agents.registry import (
    CapabilityUnavailableError,
    UnknownCapabilityError,
    build_default_registry,
)
from .domain import AgentRun, Product, ProductUpdate, TaskDetail, TaskSummary
from .workbench import (
    UploadValidationError,
    WorkbenchConflictError,
    WorkbenchNotFoundError,
    WorkbenchService,
)


def _default_data_dir() -> Path:
    configured = os.environ.get("TRADELOOM_DATA_DIR")
    if configured:
        return Path(configured).resolve()
    return Path(__file__).resolve().parents[2] / "data" / "runtime"


def create_app(data_dir: Path | None = None) -> FastAPI:
    resolved_data_dir = (data_dir or _default_data_dir()).resolve()
    service = WorkbenchService(resolved_data_dir)
    registry = build_default_registry()
    uploads_dir = resolved_data_dir / "uploads"

    app = FastAPI(
        title="TradeLoom Workbench API",
        version="0.1.0",
        description="罗纹丝带与装饰蝴蝶结产品资料整理工作台（本地演示）。",
    )
    app.state.service = service
    app.state.registry = registry
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.mount("/uploads", StaticFiles(directory=uploads_dir), name="uploads")

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {
            "status": "ok",
            "execution_mode": "local_demo",
            "agentarts": "not_configured",
        }

    @app.get("/api/agents")
    def list_agents() -> list[dict[str, object]]:
        return [item.model_dump() for item in registry.list_capabilities()]

    @app.get("/api/tasks", response_model=list[TaskSummary])
    def list_tasks() -> list[TaskSummary]:
        return service.list_tasks()

    @app.post("/api/tasks/demo", response_model=TaskDetail)
    def create_demo_task() -> TaskDetail:
        return service.create_demo_task()

    @app.post("/api/tasks", response_model=TaskDetail)
    async def create_task(
        title: str = Form(...),
        products_csv: UploadFile = File(...),
        images: list[UploadFile] | None = File(default=None),
    ) -> TaskDetail:
        csv_bytes = await products_csv.read()
        try:
            rows = service.parse_csv(csv_bytes)
            image_inputs: list[tuple[str, bytes]] = []
            for image in images or []:
                image_inputs.append(
                    (image.filename or "image", await image.read())
                )
            return service.create_task_from_csv(
                title=title,
                csv_name=products_csv.filename or "products.csv",
                csv_bytes=csv_bytes,
                rows=rows,
                images=image_inputs,
            )
        except UploadValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/tasks/{task_id}", response_model=TaskDetail)
    def get_task(task_id: str) -> TaskDetail:
        try:
            return service.get_task(task_id)
        except WorkbenchNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.patch("/api/products/{product_id}", response_model=Product)
    def update_product(product_id: str, update: ProductUpdate) -> Product:
        try:
            return service.update_product(product_id, update)
        except WorkbenchNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/tasks/{task_id}/confirm", response_model=TaskDetail)
    def confirm_task(task_id: str) -> TaskDetail:
        try:
            return service.confirm_task(task_id)
        except WorkbenchNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except WorkbenchConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/tasks/{task_id}/export.csv")
    def export_csv(task_id: str) -> Response:
        try:
            body = service.export_csv(task_id)
        except WorkbenchNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except WorkbenchConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return Response(
            content=body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="products.csv"'
            },
        )

    @app.get("/api/tasks/{task_id}/runs", response_model=list[AgentRun])
    def list_agent_runs(task_id: str) -> list[AgentRun]:
        try:
            return service.list_agent_runs(task_id)
        except WorkbenchNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/tasks/{task_id}/agents/{capability_id}")
    async def dispatch_agent(task_id: str, capability_id: str) -> dict[str, object]:
        try:
            task = service.get_task(task_id)
        except WorkbenchNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        payload = {
            "demo_mode": task.mode.value == "demo",
            "products": [product.model_dump(mode="json") for product in task.products],
        }
        request = registry_dispatch_request(task, capability_id, payload)
        run_id = service.start_agent_run(task_id, capability_id)
        try:
            result = await registry.dispatch(request)
        except UnknownCapabilityError as exc:
            service.finish_agent_run(
                run_id,
                status="failed",
                error=str(exc),
            )
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except CapabilityUnavailableError as exc:
            service.finish_agent_run(
                run_id,
                status="unavailable",
                error=str(exc),
            )
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except Exception as exc:
            service.finish_agent_run(
                run_id,
                status="failed",
                error=str(exc),
            )
            raise
        service.finish_agent_run(
            run_id,
            status=result.status.value,
            result=result.model_dump(mode="json"),
        )
        return result.model_dump(mode="json")

    return app


def registry_dispatch_request(
    task: TaskDetail,
    capability_id: str,
    payload: dict[str, object],
):
    from .agents.contracts import AgentRequest

    return AgentRequest(
        task_id=task.id,
        capability_id=capability_id,
        input_refs=[
            InputRef(
                file_id=item.id,
                kind=item.kind,
                name=item.original_name,
                url=item.url,
            )
            for item in task.files
        ],
        payload=payload,
    )

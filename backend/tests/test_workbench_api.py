from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app


def test_export_requires_confirmation(client: TestClient) -> None:
    task = client.post("/api/tasks/demo").json()

    response = client.get(f"/api/tasks/{task['id']}/export.csv")

    assert response.status_code == 409
    assert "确认" in response.json()["detail"]


def test_missing_field_blocks_confirmation(client: TestClient) -> None:
    task = client.post("/api/tasks/demo").json()

    response = client.post(f"/api/tasks/{task['id']}/confirm")

    assert response.status_code == 409
    assert "材质" in response.json()["detail"]


def test_edit_confirm_export_csv(client: TestClient) -> None:
    task = client.post("/api/tasks/demo").json()
    product = next(item for item in task["products"] if item["missing_fields"])

    edit = client.patch(
        f"/api/products/{product['id']}",
        json={"material": "缎面织物"},
    )
    assert edit.status_code == 200
    assert edit.json()["missing_fields"] == []

    confirm = client.post(f"/api/tasks/{task['id']}/confirm")
    assert confirm.status_code == 200
    assert confirm.json()["status"] == "confirmed"

    response = client.get(f"/api/tasks/{task['id']}/export.csv")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert response.text.splitlines()[0] == (
        "sku,name,category,material,size,color,image_filename"
    )
    assert (
        "DEMO-002,装饰蝴蝶结 香槟金,蝴蝶结,缎面织物,8cm,香槟金,DEMO-002.svg"
        in response.text
    )


def test_task_survives_new_app_instance(tmp_path: Path) -> None:
    first = TestClient(create_app(tmp_path))
    task_id = first.post("/api/tasks/demo").json()["id"]

    second = TestClient(create_app(tmp_path))
    response = second.get(f"/api/tasks/{task_id}")

    assert response.status_code == 200
    assert response.json()["id"] == task_id
    assert len(response.json()["products"]) == 2


def test_unimplemented_agent_is_explicit(client: TestClient) -> None:
    task = client.post("/api/tasks/demo").json()

    response = client.post(f"/api/tasks/{task['id']}/agents/quotation")

    assert response.status_code == 409
    assert "尚未接入" in response.json()["detail"]


def test_csv_upload_matches_image_only_by_exact_sku_filename(
    client: TestClient,
) -> None:
    csv_body = (
        "sku,name,category,material,size,color,image_filename\n"
        "UP-001,罗纹丝带样品,丝带,涤纶,25mm,酒红,UP-001.png\n"
    )
    response = client.post(
        "/api/tasks",
        data={"title": "上传测试"},
        files=[
            ("products_csv", ("products.csv", csv_body, "text/csv")),
            ("images", ("UP-001-extra.png", b"not-an-image", "image/png")),
        ],
    )

    assert response.status_code == 200
    task = response.json()
    assert task["products"][0]["image_url"] is None
    assert task["products"][0]["image_filename"] == ""
    assert "图片" in task["products"][0]["missing_fields"]


def test_sku_change_rematches_image_and_blocks_stale_confirmation(
    client: TestClient,
) -> None:
    task = client.post("/api/tasks/demo").json()
    product = next(item for item in task["products"] if item["sku"] == "DEMO-001")

    changed = client.patch(
        f"/api/products/{product['id']}",
        json={"sku": "UNMATCHED-001"},
    )

    assert changed.status_code == 200
    assert changed.json()["image_url"] is None
    assert changed.json()["image_filename"] == ""
    assert "图片" in changed.json()["missing_fields"]
    blocked = client.post(f"/api/tasks/{task['id']}/confirm")
    assert blocked.status_code == 409
    assert "图片" in blocked.json()["detail"]

    restored = client.patch(
        f"/api/products/{product['id']}",
        json={"sku": "DEMO-001"},
    )
    assert restored.status_code == 200
    assert restored.json()["image_url"] is not None
    assert restored.json()["image_filename"] == "DEMO-001.svg"


def test_image_filename_is_derived_and_not_writable(client: TestClient) -> None:
    task = client.post("/api/tasks/demo").json()
    product = next(item for item in task["products"] if item["sku"] == "DEMO-001")

    rejected = client.patch(
        f"/api/products/{product['id']}",
        json={"image_filename": "another-file.svg"},
    )

    assert rejected.status_code == 422
    refreshed = client.get(f"/api/tasks/{task['id']}").json()
    refreshed_product = next(
        item for item in refreshed["products"] if item["id"] == product["id"]
    )
    assert refreshed_product["image_filename"] == "DEMO-001.svg"


def test_product_run_persists_across_app_instances(tmp_path: Path) -> None:
    first = TestClient(create_app(tmp_path))
    task_id = first.post("/api/tasks/demo").json()["id"]
    dispatched = first.post(
        f"/api/tasks/{task_id}/agents/product_profile"
    )
    assert dispatched.status_code == 200
    first_runs = first.get(f"/api/tasks/{task_id}/runs")
    assert first_runs.status_code == 200
    run = first_runs.json()[0]
    assert run["task_id"] == task_id
    assert run["capability_id"] == "product_profile"
    assert run["status"] == "needs_confirmation"
    assert run["result"]["output"]["pending_count"] == 1

    second = TestClient(create_app(tmp_path))
    persisted = second.get(f"/api/tasks/{task_id}/runs")
    assert persisted.status_code == 200
    assert persisted.json() == first_runs.json()
    assert persisted.json()[0]["run_id"] == run["run_id"]


def test_unavailable_agent_run_is_not_recorded_as_success(
    client: TestClient,
) -> None:
    task_id = client.post("/api/tasks/demo").json()["id"]

    response = client.post(f"/api/tasks/{task_id}/agents/quotation")

    assert response.status_code == 409
    run = client.get(f"/api/tasks/{task_id}/runs").json()[0]
    assert run["task_id"] == task_id
    assert run["capability_id"] == "quotation"
    assert run["status"] == "unavailable"
    assert "尚未接入" in run["error"]

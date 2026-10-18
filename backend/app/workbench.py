from __future__ import annotations

import csv
import io
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterable
from uuid import uuid4

from .database import Database
from .domain import (
    AgentRun,
    Product,
    ProductUpdate,
    TaskDetail,
    TaskFile,
    TaskMode,
    TaskStatus,
    TaskSummary,
)


CSV_FIELDS = (
    "sku",
    "name",
    "category",
    "material",
    "size",
    "color",
    "image_filename",
)
FIELD_LABELS = {
    "sku": "货号",
    "name": "名称",
    "category": "品类",
    "material": "材质",
    "size": "尺寸",
    "color": "颜色",
}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024


class WorkbenchNotFoundError(Exception):
    pass


class WorkbenchConflictError(Exception):
    pass


class UploadValidationError(Exception):
    pass


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _json_list(value: str) -> list[str]:
    parsed = json.loads(value)
    return [str(item) for item in parsed]


class WorkbenchService:
    def __init__(
        self,
        data_dir: Path,
        sample_dir: Path | None = None,
    ) -> None:
        self.data_dir = data_dir
        self.uploads_dir = data_dir / "uploads"
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.database = Database(data_dir / "workbench.db")
        self.database.initialize()
        repo_root = Path(__file__).resolve().parents[2]
        self.sample_dir = sample_dir or repo_root / "data" / "samples"

    def list_tasks(self) -> list[TaskSummary]:
        with self.database.read() as connection:
            rows = connection.execute(
                """
                SELECT t.*,
                       COUNT(p.id) AS product_count,
                       COALESCE(SUM(
                           CASE WHEN p.missing_fields != '[]' THEN 1 ELSE 0 END
                       ), 0) AS missing_count
                FROM tasks t
                LEFT JOIN products p ON p.task_id = t.id
                GROUP BY t.id
                ORDER BY t.created_at DESC
                """
            ).fetchall()
        return [self._summary_from_row(row) for row in rows]

    def get_task(self, task_id: str) -> TaskDetail:
        with self.database.read() as connection:
            task_row = connection.execute(
                "SELECT * FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
            if task_row is None:
                raise WorkbenchNotFoundError("任务不存在")
            product_rows = connection.execute(
                "SELECT * FROM products WHERE task_id = ? ORDER BY position",
                (task_id,),
            ).fetchall()
            file_rows = connection.execute(
                "SELECT * FROM files WHERE task_id = ? ORDER BY created_at",
                (task_id,),
            ).fetchall()
        products = [self._product_from_row(row) for row in product_rows]
        files = [self._file_from_row(row) for row in file_rows]
        missing_count = sum(bool(product.missing_fields) for product in products)
        return TaskDetail(
            id=task_row["id"],
            title=task_row["title"],
            mode=TaskMode(task_row["mode"]),
            status=TaskStatus(task_row["status"]),
            created_at=task_row["created_at"],
            updated_at=task_row["updated_at"],
            product_count=len(products),
            missing_count=missing_count,
            products=products,
            files=files,
        )

    def create_demo_task(self) -> TaskDetail:
        csv_path = self.sample_dir / "products.csv"
        images_dir = self.sample_dir / "images"
        if not csv_path.is_file():
            raise RuntimeError(f"缺少演示商品表：{csv_path}")
        csv_bytes = csv_path.read_bytes()
        rows = self._parse_csv(csv_bytes)
        image_inputs: list[tuple[str, bytes]] = []
        for row in rows:
            image_name = row["image_filename"].strip()
            if not image_name:
                continue
            image_path = images_dir / image_name
            if image_path.is_file():
                image_inputs.append((image_name, image_path.read_bytes()))
        return self.create_task_from_csv(
            title="演示任务｜丝带与蝴蝶结资料整理",
            csv_name=csv_path.name,
            csv_bytes=csv_bytes,
            rows=rows,
            images=image_inputs,
            mode=TaskMode.DEMO,
        )

    def create_task_from_csv(
        self,
        *,
        title: str,
        csv_name: str,
        csv_bytes: bytes,
        rows: list[dict[str, str]],
        images: Iterable[tuple[str, bytes]],
        mode: TaskMode = TaskMode.UPLOAD,
    ) -> TaskDetail:
        clean_title = title.strip()
        if not clean_title:
            raise UploadValidationError("任务标题不能为空")
        if not rows:
            raise UploadValidationError("CSV 至少需要一行产品")

        task_id = uuid4().hex
        created_at = _now()
        source_file = self._store_file(task_id, "source_csv", csv_name, csv_bytes, ".csv")
        stored_images: dict[str, tuple[str, str, str]] = {}
        file_records: list[tuple[str, str, str, str, str]] = [source_file]

        for original_name, content in images:
            clean_name = Path(original_name).name
            suffix = Path(clean_name).suffix.lower()
            if suffix not in IMAGE_EXTENSIONS:
                raise UploadValidationError(f"不支持的图片格式：{clean_name}")
            if len(content) > MAX_IMAGE_BYTES:
                raise UploadValidationError(f"图片超过 5MB：{clean_name}")
            record = self._store_file(
                task_id, "image", clean_name, content, suffix
            )
            file_records.append(record)
            stored_images[Path(clean_name).stem] = record

        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO tasks(id, title, mode, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    clean_title,
                    mode.value,
                    TaskStatus.AWAITING_CONFIRMATION.value,
                    created_at,
                    created_at,
                ),
            )
            for record in file_records:
                connection.execute(
                    """
                    INSERT INTO files(
                        id, task_id, kind, original_name, stored_name, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record[0],
                        task_id,
                        record[1],
                        record[2],
                        record[3],
                        record[4],
                    ),
                )
            for position, row in enumerate(rows):
                sku = row["sku"]
                matched = stored_images.get(sku)
                stored_name = matched[3] if matched else None
                image_filename = matched[2] if matched else ""
                missing = self._missing_fields(row, stored_name is not None)
                connection.execute(
                    """
                    INSERT INTO products(
                        id, task_id, position, sku, name, category, material,
                        size, color, image_filename, image_stored_name,
                        missing_fields, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        uuid4().hex,
                        task_id,
                        position,
                        sku,
                        row["name"],
                        row["category"],
                        row["material"],
                        row["size"],
                        row["color"],
                        image_filename,
                        stored_name,
                        json.dumps(missing, ensure_ascii=False),
                        created_at,
                        created_at,
                    ),
                )
        return self.get_task(task_id)

    def update_product(self, product_id: str, update: ProductUpdate) -> Product:
        changes = update.model_dump(exclude_none=True)
        if not changes:
            return self.get_product(product_id)
        normalized = {
            key: (value.strip() if isinstance(value, str) else value)
            for key, value in changes.items()
        }
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM products WHERE id = ?", (product_id,)
            ).fetchone()
            if row is None:
                raise WorkbenchNotFoundError("产品不存在")
            data = dict(row)
            data.update(normalized)
            if "sku" in normalized:
                matched_image = self._find_task_image(
                    connection, data["task_id"], data["sku"]
                )
                if matched_image is None:
                    data["image_stored_name"] = None
                    data["image_filename"] = ""
                else:
                    data["image_stored_name"] = matched_image["stored_name"]
                    data["image_filename"] = matched_image["original_name"]
            missing = self._missing_fields(data, bool(data["image_stored_name"]))
            updated_at = _now()
            connection.execute(
                """
                UPDATE products
                SET sku = ?, name = ?, category = ?, material = ?, size = ?,
                    color = ?, image_filename = ?, image_stored_name = ?,
                    missing_fields = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    data["sku"],
                    data["name"],
                    data["category"],
                    data["material"],
                    data["size"],
                    data["color"],
                    data["image_filename"],
                    data["image_stored_name"],
                    json.dumps(missing, ensure_ascii=False),
                    updated_at,
                    product_id,
                ),
            )
            connection.execute(
                """
                UPDATE tasks
                SET status = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    TaskStatus.AWAITING_CONFIRMATION.value,
                    updated_at,
                    data["task_id"],
                ),
            )
        return self.get_product(product_id)

    def get_product(self, product_id: str) -> Product:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT * FROM products WHERE id = ?", (product_id,)
            ).fetchone()
        if row is None:
            raise WorkbenchNotFoundError("产品不存在")
        return self._product_from_row(row)

    def confirm_task(self, task_id: str) -> TaskDetail:
        task = self.get_task(task_id)
        if task.status == TaskStatus.CONFIRMED:
            return task
        pending = [
            f"{product.name}：{'、'.join(product.missing_fields)}"
            for product in task.products
            if product.missing_fields
        ]
        if pending:
            raise WorkbenchConflictError("存在待确认项：" + "；".join(pending))
        if not task.products:
            raise WorkbenchConflictError("任务中没有产品，不能确认")
        with self.database.transaction() as connection:
            connection.execute(
                """
                UPDATE tasks SET status = ?, updated_at = ? WHERE id = ?
                """,
                (TaskStatus.CONFIRMED.value, _now(), task_id),
            )
        return self.get_task(task_id)

    def export_csv(self, task_id: str) -> str:
        task = self.get_task(task_id)
        if task.status != TaskStatus.CONFIRMED:
            raise WorkbenchConflictError("请先确认全部产品资料，再导出 CSV")
        buffer = io.StringIO(newline="")
        writer = csv.DictWriter(buffer, fieldnames=CSV_FIELDS, lineterminator="\n")
        writer.writeheader()
        for product in task.products:
            writer.writerow(
                {
                    "sku": product.sku,
                    "name": product.name,
                    "category": product.category,
                    "material": product.material,
                    "size": product.size,
                    "color": product.color,
                    "image_filename": product.image_filename,
                }
            )
        return buffer.getvalue()

    def start_agent_run(self, task_id: str, capability_id: str) -> str:
        self.get_task(task_id)
        run_id = uuid4().hex
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO agent_runs(
                    run_id, task_id, capability_id, status,
                    started_at, finished_at, result, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    task_id,
                    capability_id,
                    "running",
                    _now(),
                    None,
                    None,
                    None,
                ),
            )
        return run_id

    def finish_agent_run(
        self,
        run_id: str,
        *,
        status: str,
        result: dict[str, object] | None = None,
        error: str | None = None,
    ) -> None:
        with self.database.transaction() as connection:
            connection.execute(
                """
                UPDATE agent_runs
                SET status = ?, finished_at = ?, result = ?, error = ?
                WHERE run_id = ?
                """,
                (
                    status,
                    _now(),
                    json.dumps(result, ensure_ascii=False) if result else None,
                    error,
                    run_id,
                ),
            )

    def list_agent_runs(self, task_id: str) -> list[AgentRun]:
        self.get_task(task_id)
        with self.database.read() as connection:
            rows = connection.execute(
                """
                SELECT *
                FROM agent_runs
                WHERE task_id = ?
                ORDER BY started_at DESC
                """,
                (task_id,),
            ).fetchall()
        return [
            AgentRun(
                run_id=row["run_id"],
                task_id=row["task_id"],
                capability_id=row["capability_id"],
                status=row["status"],
                started_at=row["started_at"],
                finished_at=row["finished_at"],
                result=json.loads(row["result"]) if row["result"] else None,
                error=row["error"],
            )
            for row in rows
        ]

    def _parse_csv(self, csv_bytes: bytes) -> list[dict[str, str]]:
        try:
            text = csv_bytes.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise UploadValidationError("CSV 必须使用 UTF-8 编码") from exc
        reader = csv.DictReader(io.StringIO(text))
        if reader.fieldnames is None:
            raise UploadValidationError("CSV 缺少表头")
        missing_headers = [
            field for field in CSV_FIELDS if field not in reader.fieldnames
        ]
        if missing_headers:
            raise UploadValidationError(
                "CSV 缺少表头：" + "、".join(missing_headers)
            )
        rows = [
            {field: (row.get(field) or "").strip() for field in CSV_FIELDS}
            for row in reader
        ]
        if not rows:
            raise UploadValidationError("CSV 至少需要一行产品")
        return rows

    def parse_csv(self, csv_bytes: bytes) -> list[dict[str, str]]:
        return self._parse_csv(csv_bytes)

    def _store_file(
        self,
        task_id: str,
        kind: str,
        original_name: str,
        content: bytes,
        suffix: str,
    ) -> tuple[str, str, str, str, str]:
        file_id = uuid4().hex
        stored_name = f"{task_id}-{file_id}{suffix}"
        (self.uploads_dir / stored_name).write_bytes(content)
        return (
            file_id,
            kind,
            Path(original_name).name,
            stored_name,
            _now(),
        )

    def _find_task_image(
        self,
        connection: sqlite3.Connection,
        task_id: str,
        sku: str,
    ) -> sqlite3.Row | None:
        rows = connection.execute(
            """
            SELECT original_name, stored_name
            FROM files
            WHERE task_id = ? AND kind = 'image'
            ORDER BY created_at
            """,
            (task_id,),
        ).fetchall()
        for row in rows:
            if Path(row["original_name"]).stem == sku:
                return row
        return None

    def _missing_fields(
        self, product: dict[str, object], has_image: bool
    ) -> list[str]:
        missing = [
            label
            for field, label in FIELD_LABELS.items()
            if not str(product.get(field, "")).strip()
        ]
        if not has_image:
            missing.append("图片")
        return missing

    def _summary_from_row(self, row: object) -> TaskSummary:
        return TaskSummary(
            id=row["id"],
            title=row["title"],
            mode=TaskMode(row["mode"]),
            status=TaskStatus(row["status"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            product_count=int(row["product_count"]),
            missing_count=int(row["missing_count"]),
        )

    def _product_from_row(self, row: object) -> Product:
        return Product(
            id=row["id"],
            task_id=row["task_id"],
            sku=row["sku"],
            name=row["name"],
            category=row["category"],
            material=row["material"],
            size=row["size"],
            color=row["color"],
            image_filename=row["image_filename"],
            image_url=(
                f"/uploads/{row['image_stored_name']}"
                if row["image_stored_name"]
                else None
            ),
            missing_fields=_json_list(row["missing_fields"]),
            updated_at=row["updated_at"],
        )

    def _file_from_row(self, row: object) -> TaskFile:
        return TaskFile(
            id=row["id"],
            kind=row["kind"],
            original_name=row["original_name"],
            url=(
                f"/uploads/{row['stored_name']}"
                if row["kind"] == "image"
                else None
            ),
        )

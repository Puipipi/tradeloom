"""Validate uploads for the fixed Enterprise product import pane."""
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4

from django.core import signing

from workbench.delivery.storage import DeliveryStorageError, image_mime_type
from workbench.models import Product
from workbench.services import CSV_FIELDS, FIELD_LABELS, MAX_IMAGE_BYTES, UploadValidationError

CSV_MAX_BYTES = 1024 * 1024
CSV_MAX_ROWS = 1000
MAX_IMAGES = 100
MAX_UPLOAD_BYTES = 32 * 1024 * 1024
TITLE_MAX_LENGTH = 120
_TOKEN_SALT = "tradeloom.enterprise.product-import"
_TOKEN_AGE = 4 * 60 * 60
_FIELD_LENGTHS = {field: Product._meta.get_field(field).max_length for field in CSV_FIELDS}


def new_import_token(user):
    return signing.dumps([user.pk, uuid4().hex], salt=_TOKEN_SALT)


def validate_import(request, service):
    form = request.POST
    tokens = form.getlist("import_token")
    titles = form.getlist("title")
    if len(titles) != 1 or len(tokens) != 1 or not set(form) <= {
        "csrfmiddlewaretoken", "import_token", "title",
    }:
        raise UploadValidationError("导入表单不完整，请重新选择文件。")
    try:
        user_id, nonce = signing.loads(tokens[0], salt=_TOKEN_SALT, max_age=_TOKEN_AGE)
        if user_id != request.user.pk:
            raise signing.BadSignature
    except signing.BadSignature as exc:
        raise UploadValidationError("导入表单已失效，请重新选择文件。") from exc
    title = titles[0].strip()
    if not title or len(title) > TITLE_MAX_LENGTH or any(ord(char) < 32 for char in title):
        raise UploadValidationError("请输入 1 至 120 字的批次标题。")

    csv_files = request.FILES.getlist("products_csv")
    uploads = request.FILES.getlist("images")
    if len(csv_files) != 1 or not set(request.FILES) <= {"products_csv", "images"}:
        raise UploadValidationError("请上传一个商品表 CSV。")
    csv_file = csv_files[0]
    if Path(csv_file.name).suffix.lower() != ".csv" or not 0 < csv_file.size <= CSV_MAX_BYTES:
        raise UploadValidationError("商品表必须是非空 CSV，且不超过 1 MB。")
    if len(uploads) > MAX_IMAGES or csv_file.size + sum(image.size for image in uploads) > MAX_UPLOAD_BYTES:
        raise UploadValidationError("最多上传 100 张图片，文件合计不超过 32 MB。")

    csv_bytes = csv_file.read()
    source_lines = []
    rows = service.parse_csv(csv_bytes, strict=True, max_rows=CSV_MAX_ROWS, source_lines=source_lines)
    skus = set()
    for index, row in zip(source_lines, rows, strict=True):
        if not any(row[field] for field in FIELD_LABELS):
            raise UploadValidationError(f"CSV 第 {index} 行没有商品资料。")
        for field, maximum in _FIELD_LENGTHS.items():
            if len(row[field]) > maximum:
                raise UploadValidationError(f"CSV 第 {index} 行的{FIELD_LABELS.get(field, '图片文件名')}过长。")
        sku = row["sku"]
        if sku:
            if sku in skus:
                raise UploadValidationError(f"CSV 第 {index} 行的 SKU 与前面的商品重复。")
            skus.add(sku)

    images = []
    stems = set()
    for image in uploads:
        stem = Path(image.name).stem
        if stem in stems or stem not in skus:
            raise UploadValidationError("图片文件名须与 CSV 中一个不重复的 SKU 完全一致。")
        if not 0 < image.size <= MAX_IMAGE_BYTES:
            raise UploadValidationError("每张图片须为非空文件，且不超过 5 MB。")
        content = image.read()
        try:
            image_mime_type(image.name, content)
        except DeliveryStorageError as exc:
            raise UploadValidationError("图片格式无效或文件已损坏。请检查后重新上传。") from exc
        images.append((image.name, content))
        stems.add(stem)

    # A repeated submission of this form and payload resolves to the same batch.
    receipt = [request.user.pk, nonce, title, csv_file.name, sha256(csv_bytes).hexdigest(),
               sorted((name, sha256(content).hexdigest()) for name, content in images)]
    task_id = sha256(json.dumps(receipt, separators=(",", ":")).encode()).hexdigest()[:32]
    return {"task_id": task_id, "title": title, "csv_name": csv_file.name,
            "csv_bytes": csv_bytes, "rows": rows, "images": images}

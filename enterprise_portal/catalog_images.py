"""Owner SKU photo processing. No catalog writes and no retained download handles."""
import base64
import re
import unicodedata
from contextlib import ExitStack
from io import BytesIO
from zipfile import ZipFile

from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods
from PIL import Image, ImageDraw, ImageEnhance, ImageFont, ImageOps

from . import catalog_book

MB = 1024 * 1024
FORMATS = {"jpg": "JPEG", "png": "PNG", "tiff": "TIFF"}
MAX_EXPORT = 64 * MB
PURPOSES = {"quote": "仅供询价", "sample": "仅供打样", "exclusive": "客户专供 · 禁售"}


class Options(forms.Form):
    action = forms.ChoiceField(choices=[("preview", ""), ("export", "")])
    format = forms.ChoiceField(choices=[(name, name) for name in FORMATS])
    edge = forms.TypedChoiceField(coerce=int, choices=[(v, v) for v in (0, 1200, 2000, 3000)])
    sharpness = forms.IntegerField(min_value=0, max_value=300)
    brightness = forms.IntegerField(min_value=50, max_value=150)
    color = forms.IntegerField(min_value=0, max_value=200)
    sheet = forms.BooleanField(required=False)
    title = forms.CharField(max_length=40, required=False)
    columns = forms.TypedChoiceField(coerce=int, choices=[(n, n) for n in (2, 3, 4)])
    purpose = forms.ChoiceField(required=False, choices=list(PURPOSES.items()))
    recipient = forms.RegexField(required=False, max_length=24,
        regex=r"^[a-zA-Z0-9\u4e00-\u9fff][a-zA-Z0-9\u4e00-\u9fff .()（）_-]*\Z")

    def clean(self):
        values = super().clean()
        if bool(values.get("recipient")) != bool(values.get("purpose")):
            raise ValidationError("请同时选择水印用途并填写收件单位简称或编号。")
        return values


class InvalidPhoto(Exception):
    pass


class LimitedBuffer(BytesIO):
    def __init__(self, limit):
        super().__init__()
        self.limit = limit

    def write(self, data):
        if self.tell() + len(data) > self.limit:
            raise InvalidPhoto("压缩包超过 64 MB，请缩小长边或分批导出。")
        return super().write(data)


def _printable(text):
    return "".join(c for c in unicodedata.normalize("NFC", text) if not unicodedata.category(c).startswith("C"))


def clean(text):
    return re.sub(r'[\\/:*?"<>|]', "_", _printable(text)).strip(" .")[:72]


def _sheet_label(text):
    # Fractions, inch marks and unit separators are meaningful in a printed specification.
    return _printable(text).strip()[:72]


def enhance(source, options):
    image = ImageOps.exif_transpose(source)
    image = image.convert("RGBA" if image.has_transparency_data else "RGB")
    edge = options["edge"]
    if edge:
        image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
    for key, effect in (("brightness", ImageEnhance.Brightness), ("color", ImageEnhance.Color),
                        ("sharpness", ImageEnhance.Sharpness)):
        if options[key] != 100:
            image = effect(image).enhance(options[key] / 100)
    if options["format"] == "jpg":
        image = white_background(image)
    image.info.clear()
    return image


def white_background(image):
    if image.mode != "RGBA":
        return image
    white = Image.new("RGB", image.size, "white")
    white.paste(image, mask=image.getchannel("A"))
    return white


def thumb(image, bound):
    preview = image.copy()
    preview.thumbnail(bound, Image.Resampling.LANCZOS)
    return white_background(preview)


def data_url(image):
    buffer = BytesIO()
    image.save(buffer, "JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def font(size):
    for name in ("msyh.ttc", "simhei.ttf", "simsun.ttc", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def caption(draw, x, y, text, face, width):
    while text and draw.textlength(text, font=face) > width:
        text = text.rstrip("…")[:-1] + "…"
    draw.text((x, y), text, font=face, fill="#213447")


def supplier_copy(image, recipient, purpose):
    """Flatten each recipient mark into the copy before producing any thumbnail."""
    if image.width < 320 or image.height < 240:
        raise InvalidPhoto("添加水印需至少 320 × 240 像素，请换用清晰原图。")
    image = white_background(image)
    draw = ImageDraw.Draw(image, "RGBA")
    label = PURPOSES[purpose]
    size = max(14, min(image.width // 15, image.height // 16))
    while size >= 12:
        face = font(size)
        if max(draw.textlength(s, font=face) for s in (recipient, label)) <= image.width * .92:
            break
        size -= 1
    else:
        raise InvalidPhoto("水印过长，请缩短单位简称或使用编号。")
    if not isinstance(face, ImageFont.FreeTypeFont) or face.getname()[0] not in (
            "Microsoft YaHei", "SimHei", "SimSun", "微软雅黑", "黑体", "宋体"):
        raise InvalidPhoto("未找到可用的中文字体，无法安全添加水印。")
    for y in (image.height // 6, image.height // 2, image.height * 5 // 6):
        for text, offset in ((recipient, -.65), (label, .65)):
            draw.text((image.width // 2, round(y + offset * size)), text, font=face, anchor="mm",
                      fill=(255,255,255,165), stroke_width=max(1,size//22), stroke_fill=(14,30,52,132))
    return image


def contact_sheet(tiles, options):
    columns = options["columns"]
    width = 480 * columns
    canvas = Image.new("RGB", (width, 100 + 380 * ((len(tiles) + columns - 1) // columns)), "white")
    draw = ImageDraw.Draw(canvas)
    title = options.get("recipient") or _sheet_label(options["title"]) or "产品图册"
    caption(draw, 24, 20, title, font(34), width - 48)
    face = font(22)
    for i, (tile, label) in enumerate(tiles):
        x, y = i % columns * 480, 90 + i // columns * 380
        draw.rectangle((x + 12, y, x + 468, y + 365), outline="#dbe2e8", width=2)
        canvas.paste(tile, (x + (480 - tile.width) // 2, y + (300 - tile.height) // 2))
        caption(draw, x + 24, y + 312, label, face, 432)
    return canvas


def process(uploads, options, captions, book=None):
    preview = options["action"] == "preview"
    rows, tiles = [], []
    archive = LimitedBuffer(MAX_EXPORT)
    pixels = 0
    book_bytes = 0
    with ZipFile(archive, "w") as package:
        for index, upload in enumerate(uploads, 1):
            row = {"name": upload.name}
            rows.append(row)
            try:
                if not 0 < upload.size <= 8 * MB:
                    raise InvalidPhoto("文件为空或超过 8 MB，请先调整文件大小。")
                with ExitStack() as opened:
                    source = opened.enter_context(Image.open(upload, formats=tuple(FORMATS.values())))
                    count = source.width * source.height
                    if count > 16_000_000 or max(source.size) > 10000:
                        raise InvalidPhoto("单图超过 1600 万像素或长边超过 10000 像素。")
                    if getattr(source, "is_animated", False):
                        raise InvalidPhoto("多页或动画图片请先拆成单张。")
                    pixels += count
                    if pixels > 64_000_000:
                        raise InvalidPhoto("本批总像素超过 6400 万，请分批处理。")
                    if source.format == "PNG":
                        # Decoding alone can ignore a damaged IDAT checksum. Verify consumes the stream.
                        source.verify()
                        source = opened.enter_context(Image.open(upload, formats=("PNG",)))
                    image = enhance(source, options)
                stem = clean(upload.name.rsplit(".", 1)[0]) or "产品"
                if options.get("purpose"):
                    image = supplier_copy(image, options["recipient"], options["purpose"])
                    stem = "sample"
                name = f"{index:03}-{stem}.{options['format']}"
                row.update(output=name, width=image.width, height=image.height)
                if book:
                    card = book["products"][index - 1]
                    row["summary"] = card["summary"]
                    if preview:
                        row["src"] = data_url(thumb(image, (432, 280)))
                    else:
                        card["src"] = data_url(image)
                        book_bytes += len(card["src"])
                        if book_bytes > MAX_EXPORT - MB:
                            raise InvalidPhoto("画册过大，请减少照片数量。")
                elif preview or options["sheet"]:
                    tile = thumb(image, (432, 280))
                    label = _sheet_label(captions[index - 1]) if index <= len(captions) else ""
                    if options.get("purpose"):
                        label = PURPOSES[options["purpose"]]
                    tiles.append((tile, f"{index:03}   {label or stem}"))
                    if preview:
                        row["src"] = data_url(tile)
                if not preview and not book:
                    buffer = LimitedBuffer(MAX_EXPORT - archive.tell() - 16384)
                    image.save(buffer, FORMATS[options["format"]],
                               **({"compression": "tiff_lzw"} if options["format"] == "tiff" else {"quality": 92}))
                    package.writestr(name, buffer.getvalue())
                del image
            except InvalidPhoto as exc:
                row["error"] = f"第 {index} 张：{exc}"
            except (Image.DecompressionBombError, ValueError, SyntaxError, OSError, OverflowError, TypeError,
                    IndexError, KeyError, RuntimeError):
                row["error"] = f"第 {index} 张：无法读取或转换，请检查文件是否完整且为 JPEG、PNG 或单页 TIFF。"
        result = {"rows": rows, "ok": not any("error" in row for row in rows)}
        if book and result["ok"] and not preview:
            package.writestr("catalog.html", catalog_book.page(book))
        elif not book and options["sheet"] and result["ok"]:
            sheet = contact_sheet(tiles, options)
            if preview:
                result["sheet"] = data_url(thumb(sheet, (880, 1160)))
            else:
                buffer = BytesIO()
                sheet.save(buffer, "JPEG", quality=93)
                package.writestr("catalog.jpg", buffer.getvalue())
    return result, archive.getvalue()


@never_cache
@require_http_methods(["GET", "POST"])
@csrf_protect
def catalog_images(request):
    from .email_login import is_verified_enterprise_session
    from .policy import capability_policy

    if not is_verified_enterprise_session(request) or not capability_policy(request.user)["batch_detail"]:
        raise PermissionDenied
    if "inbound" in request.GET:
        from .inbound import workspace
        return workspace(request)
    template = "enterprise_portal/catalog_images.html"
    if request.method == "GET":
        return render(request, template)
    if request.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site"):
        raise PermissionDenied

    if "promotion_idea" in request.POST.getlist("action"):
        from .catalog_promotion import promotion
        return promotion(request)

    def reject(message):
        if request.POST.get("action") == "preview":
            return JsonResponse({"error": message}, status=400)
        return render(request, template, {"error": message}, status=400)

    if request.POST.get("action") == "find_skus":
        try:
            return JsonResponse(catalog_book.find_skus(request.user, request.POST))
        except ValidationError as exc:
            return JsonResponse({"error": exc.messages[0]}, status=400)
    if any(len(request.POST.getlist(field)) > 1 for field in ("recipient", "purpose")):
        return reject("每批只能指定一个收件单位和一种水印用途，请核对后重新预览。")
    form = Options(request.POST)
    uploads = request.FILES.getlist("images")
    if not form.is_valid():
        if "recipient" in form.errors:
            return reject("收件单位请使用 24 字内的中文、英文字母或数字，允许空格、句点、括号、横线和下划线。")
        if form.non_field_errors():
            return reject(form.non_field_errors()[0])
        return reject("请检查图片参数后重试。")
    if not 1 <= len(uploads) <= 24 or sum(item.size for item in uploads) > 24 * MB:
        return reject("请选择 1 至 24 张照片，本批总大小不能超过 24 MB。")
    book = None
    try:
        if request.POST.get("book"):
            book = catalog_book.cards(request.POST, len(uploads))
            form.cleaned_data.update(format="jpg", edge=2000, sheet=False)
        result, data = process(uploads, form.cleaned_data, request.POST.getlist("caption"), book)
    except ValidationError as exc:
        return reject(exc.messages[0])
    except InvalidPhoto as exc:
        return reject(str(exc))
    if form.cleaned_data["action"] == "preview":
        return JsonResponse(result)
    if not result["ok"]:
        return reject("；".join(row["name"] + "：" + row["error"] for row in result["rows"] if "error" in row))
    response = HttpResponse(data, content_type="application/zip")
    name = "customer-catalog" if book else "tradeloom-catalog-images"
    if form.cleaned_data["purpose"]:
        name += "-marked"
    response["Content-Disposition"] = f'attachment; filename="{name}.zip"'
    return response

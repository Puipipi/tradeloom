"""Small, on-demand views of pictures in one verified private workbook."""

import base64
import re
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from django.core.paginator import Paginator
from django.db.models.functions import Substr
from PIL import Image, ImageOps

from workbench.intake.limits import MAX_IMAGE_REFERENCES
from workbench.intake.ooxml_richdata import DOC_REL_NS, REL_NS, ImageReference, _mime_from_archive

_WPS_FORMULA = re.compile(r'\s*=?\s*(?:_xlfn\.)?DISPIMG\s*\(\s*"(ID_[a-z0-9_-]{1,120})"\s*,\s*[01]\s*\)\s*',
                          re.IGNORECASE | re.ASCII)


def _wps_part(archive, path):
    if archive.getinfo(path).file_size > 2 * 1024 * 1024:
        raise ValueError("图片索引过大")
    raw = archive.read(path)
    if b"<!DOCTYPE" in raw.upper() or b"\0" in raw:
        raise ValueError("图片索引无效")
    return ET.fromstring(raw)


def _wps_targets(archive):
    # DISPIMG uses a workbook-wide ID, not a position within the media folder.
    try:
        registry = _wps_part(archive, "xl/cellimages.xml")
        links = _wps_part(archive, "xl/_rels/cellimages.xml.rels")
    except (KeyError, ValueError, LookupError, ET.ParseError, BadZipFile, OSError):
        return {}
    paths = {}
    for rel in links.findall(f"{{{REL_NS}}}Relationship"):
        key = rel.get("Id", "")
        target = rel.get("Target", "")
        if (not key or key in paths or rel.get("TargetMode", "Internal") != "Internal"
                or rel.get("Type") != DOC_REL_NS + "/image"
                or not re.fullmatch(r"(?:/xl/)?media/[^/\\:]+", target)):
            paths[key] = ""
        else:
            paths[key] = target[1:] if target.startswith("/") else "xl/" + target
    targets = {}
    for item in registry.findall("{*}cellImage"):
        names = item.findall(".//{*}cNvPr")
        blips = item.findall(".//{*}blip")
        for node in names:
            key = node.get("name", "")
            if key in targets or len(names) != 1 or len(blips) != 1:
                targets[key] = ""
            else:
                targets[key] = paths.get(blips[0].get(f"{{{DOC_REL_NS}}}embed"), "")
    return targets


def _wps_cells(sheet, *, region=None):
    if "cell_images_alternate_format_preserved" not in sheet.snapshot.warnings:
        return []
    candidates = (sheet.cells.filter(formula__iregex=r"^\s*=?\s*(_xlfn\.)?DISPIMG\s*\(")
                  .annotate(short_formula=Substr("formula", 1, 257)).values_list("coordinate", "short_formula"))
    if region is not None:
        # An export covers at most 20 × 12 addresses. Limit the selected
        # window in reading order, not the sheet's lexical A1, A10, A2 order.
        candidates = sorted(candidates.filter(coordinate__in=region), key=lambda pair: _position(pair[0]))
    result = []
    for coordinate, formula in candidates[:MAX_IMAGE_REFERENCES + 1]:
        match = _WPS_FORMULA.fullmatch(formula) if len(formula) <= 256 else None
        result.append((coordinate, match.group(1) if match else ""))
    return result


def _thumbnail(archive, ref):
    if ref.warning_code or not re.fullmatch(r"xl/media/[^/\\:]+", ref.target_part):
        return ""
    try:
        member = archive.getinfo(ref.target_part)
        if not 0 < member.file_size <= 8 * 1024 * 1024:
            return ""
        with Image.open(BytesIO(archive.read(member)), formats=("PNG", "JPEG", "BMP", "GIF")) as image:
            if image.width * image.height > 16_000_000 or Image.MIME.get(image.format) != ref.mime_type:
                return ""
            image.thumbnail((160, 150))
            rgba = ImageOps.exif_transpose(image).convert("RGBA")
            rgb = Image.new("RGB", rgba.size, "white")
            rgb.paste(rgba, mask=rgba.getchannel("A"))
            buffer = BytesIO()
            rgb.save(buffer, "JPEG", quality=85)
            return base64.b64encode(buffer.getvalue()).decode("ascii")
    except (BadZipFile, KeyError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return ""


def _position(coordinate):
    if re.fullmatch(r"[A-Z]{1,3}[1-9]\d{0,6}", coordinate):
        from openpyxl.utils.cell import coordinate_to_tuple

        row, column = coordinate_to_tuple(coordinate)
        if 1 <= row <= 1_048_576 and 1 <= column <= 16_384:
            return row, column
    return (0, 0)


def sheet_pictures(stream, sheet, number, *, region=None):
    refs = sheet.image_references.filter(snapshot_id=sheet.snapshot_id, kind__in=("drawing", "rich_data"))
    wps = _wps_cells(sheet, region=region)
    if not number and region is None:
        return {"has_pictures": bool(wps) or refs.exists()}
    pictures = []
    for ref in refs.order_by("pk"):
        row, col = _position(ref.coordinate)
        pictures.append({"ref": ref, "row": row, "col": col, "coordinate": ref.coordinate if row else "",
                         "kind": "浮动图" if ref.kind == "drawing" else "单元格图片"})
    truncated = len(wps) > MAX_IMAGE_REFERENCES
    for coordinate, key in wps[:MAX_IMAGE_REFERENCES]:
        row, col = _position(coordinate)
        pictures.append({"wps": key, "row": row, "col": col, "coordinate": coordinate if row else "",
                         "kind": "WPS 单元格图片"})
    pictures.sort(key=lambda item: (not item["row"], item["row"], item["col"]))
    if region is not None:
        selected = [item for item in pictures if item["coordinate"] in region]
    else:
        page = Paginator(pictures, 8).get_page(number)
        selected = page.object_list
    if selected:
        with ZipFile(stream) as archive:
            targets = _wps_targets(archive) if any("wps" in item for item in selected) else {}
            for index, item in enumerate(selected):
                if index >= 16:
                    item["jpeg"] = ""
                    item["omitted"] = True
                    continue
                if "wps" in item:
                    target = targets.get(item.pop("wps"), "")
                    ref = ImageReference("wps", sheet.source_part, "xl/cellimages.xml", target_part=target,
                                         mime_type=_mime_from_archive(archive, target) if target else "")
                else:
                    ref = item.pop("ref")
                item["jpeg"] = _thumbnail(archive, ref)
    if region is not None:
        return {"pictures": selected, "wps_truncated": truncated}
    return {"has_pictures": bool(pictures), "picture_page": page, "wps_truncated": truncated}

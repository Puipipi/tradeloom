"""EAN-13 artwork for an existing, confirmed code. Never assigns identifiers."""
from io import BytesIO
from zipfile import ZipFile, ZIP_DEFLATED

from django.core.exceptions import ValidationError
from django.http import HttpResponse

from .trade_packing import barcode_error


# L digits as alternating white/black run lengths. R reverses the colours,
# G also mirrors the R symbol. The first number selects the left-hand parity.
RUNS = ("3211", "2221", "2122", "1411", "1132", "1231", "1114", "1312", "1213", "3112")
PARITY = ("LLLLLL", "LLGLGG", "LLGGLG", "LLGGGL", "LGLLGG",
          "LGGLLG", "LGGGLL", "LGLGLG", "LGLGGL", "LGGLGL")


def symbol(code):
    if not code or barcode_error(code):
        raise ValidationError("仅能生成校验通过的 13 位商品条码。")

    def digit(value, mode):
        widths = RUNS[int(value)]
        if mode == "G":
            widths = widths[::-1]
        colours = "1010" if mode == "R" else "0101"
        return "".join(c * int(w) for c, w in zip(colours, widths))

    left = "".join(digit(n, mode) for n, mode in zip(code[1:7], PARITY[int(code[0])]))
    right = "".join(digit(n, "R") for n in code[7:])
    return "101" + left + "01010" + right + "101"


def label_png(code):
    from PIL import Image, ImageDraw, ImageFont

    # Ten pixels per module. 11 and 7 modules of white space on either side.
    bits = symbol(code)
    image = Image.new("L", (1130, 810), 255)
    draw = ImageDraw.Draw(image)
    for i, bit in enumerate(bits):
        if bit == "1":
            x = (i + 11) * 10
            draw.rectangle((x, 0, x + 9, 741 if i in (0, 2, 46, 48, 92, 94) else 691), fill=0)
    font = ImageFont.load_default(size=84)
    centers = [55] + [175+70*i for i in range(6)] + [645+70*i for i in range(6)]
    for x, n in zip(centers, code):
        draw.text((x, 753), n, fill=0, font=font, anchor="mm")
    output = BytesIO()
    image.save(output, format="PNG", dpi=(770, 770))
    return output.getvalue()


def barcode_zip(order, lines):
    output = BytesIO()
    notes = ["EAN-13 核对稿 · 仅包含已登记且校验通过的条码。",
             "unit 为单件，carton 为外箱。原图宽约 37.29 毫米，保留两侧白边。印刷前请用实际设备试扫。"]
    seen = set()
    written = 0
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for row in lines:
            if row["item"] in seen:
                continue  # Full and partial cartons have the same registered codes.
            seen.add(row["item"])
            notes.append("\n款号 " + " ".join(row["item"].split()))
            for key, tag, label in (("unit_code", "unit", "单件"), ("carton_code", "carton", "外箱")):
                code = row.get(key)
                if not code or barcode_error(code):
                    notes.append(f"{label}未生成，未填或不是有效的 13 位码。")
                    continue
                filename = f"{len(seen):03d}-{tag}-{code}.png"
                archive.writestr(filename, label_png(code))
                notes.append(f"{label} · {filename}")
                written += 1
        if not written:
            raise ValidationError("没有可生成的 13 位商品条码，请先核对款式记录。")
        archive.writestr("条码清单.txt", "\n".join(notes).encode("utf-8-sig"))
    response = HttpResponse(output.getvalue(), content_type="application/zip")
    response["Content-Disposition"] = f'attachment; filename="ean13-{order.pk}-r{order.revision}.zip"'
    response["Cache-Control"] = "private, no-store"
    return response

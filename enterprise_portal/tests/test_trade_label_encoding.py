"""Check rendered EAN-13 modules, independently of the artwork generator."""
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase
from PIL import Image

from enterprise_portal.trade_labels import barcode_zip, label_png, symbol


# GS1 EAN-13 symbol characters as 7-bit values. Parity masks follow ZXing's
# EAN13Reader. Neither lookup is derived from the renderer's run lengths.
ODD = (13, 25, 19, 61, 35, 49, 47, 59, 55, 11)
EVEN = (39, 51, 27, 33, 29, 57, 5, 17, 9, 23)
LEAD = (0, 11, 13, 14, 19, 25, 28, 21, 22, 26)


def decode_row(bits):
    parity, digits = 0, []
    for start in range(3, 45, 7):
        value = int(bits[start:start + 7], 2)
        parity = 2 * parity + (value in EVEN)
        digits.append(str((EVEN if value in EVEN else ODD).index(value)))
    for start in range(50, 92, 7):
        value = int(bits[start:start + 7], 2)
        digits.append(str(ODD.index(127 - value)))
    return str(LEAD.index(parity)) + "".join(digits)


class TradeLabelEncodingTests(SimpleTestCase):
    def assert_artwork(self, data, expected):
        with Image.open(BytesIO(data)) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.size, (1130, 810))
            self.assertAlmostEqual(image.width * 25.4 / image.info["dpi"][0], 37.29, delta=0.03)
            row = image.crop((0, 350, image.width, 351)).tobytes()
            self.assertEqual(row[:110], b"\xff" * 110)
            self.assertEqual(row[-70:], b"\xff" * 70)
            modules = {b"\x00" * 10: "1", b"\xff" * 10: "0"}
            bits = "".join(modules[row[i:i + 10]] for i in range(110, 1060, 10))
            self.assertEqual((bits[:3], bits[45:50], bits[92:]), ("101", "01010", "101"))
            self.assertEqual(decode_row(bits), expected)
            self.assertEqual(symbol(expected), bits)

    def test_all_leading_digit_patterns_and_zero_prefixes(self):
        for first in "0123456789":
            # Synthetic check vectors only. Sum from the left, excluding the check digit.
            body = first + "01234567890"
            total = sum(map(int, body[::2])) + 3 * sum(map(int, body[1::2]))
            code = body + str((-total) % 10)
            with self.subTest(code=code):
                self.assert_artwork(label_png(code), code)
        for code in ("4006381333931", "5901234123457", "0001234567895"):
            with self.subTest(code=code):
                self.assert_artwork(label_png(code), code)

    def test_reject_bad_digits_lengths_and_non_ascii_numerals(self):
        code = "4006381333931"
        invalid = ["", None, code[:-1], code + "0", " " + code, code + "\n", "4O" + code[2:],
                   "４" + code[1:], "٤" + code[1:], code[:-1] + "¹", code[:-1] + "１"]
        invalid.extend(code[:i] + str((int(n) + 1) % 10) + code[i + 1:] for i, n in enumerate(code))
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValidationError):
                label_png(value)

    def test_bundle_retains_leading_zeros_and_skips_invalid_labels(self):
        order = SimpleNamespace(pk=1, revision=2)
        row = {"item": "sample", "unit_code": "0001234567895", "carton_code": "４006381333931"}
        with ZipFile(BytesIO(barcode_zip(order, [row, row]).content)) as archive:
            name = "001-unit-0001234567895.png"
            self.assertEqual(archive.namelist(), [name, "条码清单.txt"])
            self.assert_artwork(archive.read(name), row["unit_code"])
            self.assertIn("外箱未生成", archive.read("条码清单.txt").decode("utf-8-sig"))
        with self.assertRaises(ValidationError):
            barcode_zip(order, [dict(row, unit_code="4006381333932")])

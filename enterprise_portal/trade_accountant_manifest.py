"""Integrity inventory for one generated local export. No upload or public verification service."""
import json
from collections import Counter
from hashlib import sha256
from io import BytesIO
from zipfile import BadZipFile, ZipFile

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile

from .deadlines import OriginalFileField


class InvalidPackage(Exception):
    pass


def _digest(raw):
    return {"bytes": len(raw), "sha256": sha256(raw).hexdigest()}


class HandoffManifest:
    def __init__(self, month, rates):
        self.month = month
        self.rates = rates
        self.book = f"tradeloom-{month}.xlsx"
        self.sheets = {}
        self.sources = {}
        self.files = {}
        self.missing_fields = self.review_rows = self.excluded = 0
        self.pending_rates = None

    def source(self, step_id, sheet, row):
        self.sources[step_id] = {"sheet": sheet, "row": row}

    def omitted(self, step_id, reason):
        self.sources[step_id]["reason"] = reason

    def included(self, step_id, name, edition, raw):
        try:
            OriginalFileField().clean(ContentFile(bytes(raw), name=name))
        except ValidationError as exc:
            raise InvalidPackage from exc
        self.sources[step_id].update(file=name, edition=edition)
        self.files[name] = _digest(raw)

    def finish(self, archive, notes, workbook):
        count = len(self.files)
        missing = len(self.sources) - count
        notes[0] = f"{self.month} 月度代账包 · 本地导出，未发送"
        notes[3:4] = [
            "先核对资料缺项和各行原件。原件可能含个人信息，分享前请逐份检查。",
            "包含人员、班次、工价和工资分项。核算额未计入实付。" if self.rates else
            "未附报工人、工价和工资分项。需要时请勾选工钱核对后重新下载。",
            "各表记录数（不含表头）：" + "，".join(f"{k} {v}" for k, v in self.sheets.items()),
            f"资料缺项 {self.missing_fields} 条，人工核对 {self.review_rows} 条，未计入汇总的流水 {self.excluded} 笔。",
            f"工价待核对 {self.pending_rates} 份。" if self.rates else "本次未核对工价。",
            "未注明归属月份的资料不纳入本包。原件数量不代表业务齐全或报税完成。",
            "manifest.json 列出文件长度、SHA-256 和原始表行号，供本地复核。",
        ]
        self.files[self.book] = _digest(workbook)
        self.files["index.txt"] = _digest("\n".join(notes).encode("utf-8-sig"))
        self.payload = {
            "version": 1, "month": self.month, "include_rates": self.rates,
            "workbook": self.book, "rows": self.sheets, "files": self.files,
            "originals": list(self.sources.values()), "attached": count, "omitted": missing,
            "missing_fields": self.missing_fields, "manual_checks": self.review_rows,
            "excluded_payments": self.excluded, "pending_rates": self.pending_rates,
        }
        archive.writestr("manifest.json", json.dumps(self.payload, ensure_ascii=False, indent=2).encode())

    def validate(self, stream):
        """Compare the closed ZIP to the independent in-memory inventory before streaming."""
        from openpyxl import load_workbook

        try:
            with ZipFile(stream) as archive:
                if Counter(archive.namelist()) != Counter([*self.files, "manifest.json"]):
                    raise InvalidPackage
                if json.loads(archive.read("manifest.json")) != self.payload:
                    raise InvalidPackage
                for name, expected in self.files.items():
                    if _digest(archive.read(name)) != expected:
                        raise InvalidPackage
                book = load_workbook(BytesIO(archive.read(self.book)), read_only=True, data_only=False)
                try:
                    if {s.title: s.max_row - 1 for s in book} != self.sheets:
                        raise InvalidPackage
                    for sheet in book:
                        if any(c.data_type == "f" for row in sheet for c in row):
                            raise InvalidPackage
                finally:
                    book.close()
                expected = {(sheet, row) for sheet in ("收支流水", "出运凭证索引")
                            for row in range(2, self.sheets[sheet]+2)}
                actual = {(r["sheet"], r["row"]) for r in self.sources.values()}
                names = [r["file"] for r in self.sources.values() if "file" in r]
                if (actual != expected or len(actual) != len(self.sources)
                        or any(("file" in r) == ("reason" in r) for r in self.sources.values())
                        or Counter(names) != Counter(k for k in self.files if k.startswith("originals/"))):
                    raise InvalidPackage
        except (BadZipFile, KeyError, ValueError, OSError) as exc:
            raise InvalidPackage from exc

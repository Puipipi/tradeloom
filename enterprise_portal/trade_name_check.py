"""One-off exact name lookup only. Do not store, fetch or approve transactions."""
import csv
import io
import re
from unicodedata import normalize

from django import forms
from django.utils import timezone

from .trade_forms import date, text


def key(value):
    return "".join(c for c in normalize("NFKC", value).casefold() if c.isalnum())


def records(upload, filename, columns):
    if upload.name.casefold() != filename.casefold() or upload.size > 24 * 1024 * 1024:
        raise forms.ValidationError(f"请选择未改名的 {filename}，单份不能超过 24 MB。")
    count = 0
    try:
        raw = upload.read().decode("utf-8-sig")
        if "\0" in raw:
            raise forms.ValidationError(f"{filename} 包含无效字符。")
        for row in csv.reader(io.StringIO(raw, newline=""), strict=True, skipinitialspace=True):
            if not row:
                continue
            count += 1
            if (count > 150000 or len(row) != columns or not re.fullmatch(r"[0-9]{1,12}", row[0].strip())):
                raise forms.ValidationError(f"{filename} 第 {count} 条格式不符或文件过大，本次不出结果。")
            yield [value.strip() for value in row]
    except (UnicodeError, csv.Error) as exc:
        raise forms.ValidationError(f"{filename} 无法按 UTF-8 逗号分隔文件读取。") from exc
    if not count:
        raise forms.ValidationError(f"{filename} 为空。")


class NameCheck(forms.Form):
    buyer_name = text("买方法定名称")
    paying_bank = text("付款行全称")
    receiving_bank = text("收款行全称")
    published = date("本次主表与别名表的共同版本日期")
    main = forms.FileField(label="主表 SDN.CSV")
    aliases = forms.FileField(label="别名表 ALT.CSV")

    def clean(self):
        d = super().clean()
        if self.errors:
            return d
        if d["published"] > timezone.localdate():
            raise forms.ValidationError("名单日期不能晚于今天。")
        fields = ("buyer_name", "paying_bank", "receiving_bank")
        targets = [(key(d[field]), self.fields[field].label) for field in fields]
        if not all(name for name, _ in targets):
            raise forms.ValidationError("请填写可识别的完整名称。")
        hits, primary, aliases = [], {}, set()

        def match(uid, name, source):
            normalized = key(name)
            if not normalized or name == "-0-" or len(name) > 350:
                raise forms.ValidationError("名单缺少有效名称，无法完成比对。")
            for target, field in targets:
                if target == normalized:
                    if len(hits) == 100:
                        raise forms.ValidationError("候选超过 100 条，请在原名单核对完整名称。")
                    hits.append(dict(field=field, uid=uid, main=primary[uid], name=name, source=source))

        for uid, name, *_ in records(d["main"], "SDN.CSV", 12):
            if uid in primary:
                raise forms.ValidationError("主表编号重复，请更换完整文件。")
            primary[uid] = name
            match(uid, name, "主名称")
        for uid, number, _, name, _ in records(d["aliases"], "ALT.CSV", 5):
            if uid not in primary or not re.fullmatch(r"[0-9]{1,12}", number) or number in aliases:
                raise forms.ValidationError("别名编号异常或找不到对应主表记录，请检查两份文件是否同版。")
            aliases.add(number)
            match(uid, name, "别名")
        self.result = dict(hits=hits, primary=len(primary), aliases=len(aliases), published=d["published"],
                           inputs=[(self.fields[k].label, d[k]) for k in fields])
        return d

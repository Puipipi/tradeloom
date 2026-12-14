"""Review one row at a time. Workbooks and embedded images are never retained."""
from zipfile import ZipFile
from io import BytesIO
from django.core.exceptions import ValidationError
from .trade_logic import require
from .trade_forms import SECTIONS


def workbook_rows(upload, *, strict=False):
    require(upload and upload.name.lower().endswith(".xlsx") and upload.size <= 6*1024**2,
            "请选择不超过 6 MB 的 xlsx 表格。")
    try:
        from openpyxl import load_workbook
        stream=BytesIO(upload.read())
        with ZipFile(stream) as package:
            entries=package.infolist()
            require(len(entries)<400 and sum(i.file_size for i in entries)<36*1024**2, "请拆分较大的表格。")
            for entry in entries:
                require(not entry.filename.lower().endswith(("vbaproject.bin",".xlsm")), "请提交无宏表格。")
                if entry.filename.lower().endswith((".xml",".rels")):
                    xml=package.read(entry).replace(b"\0",b"").upper()
                    require(b"<!DOCTYPE" not in xml and b"<!ENTITY" not in xml,"请另存为普通工作表。")
        book=load_workbook(stream,read_only=True,keep_links=False,data_only=True)
        try:
            sheet = book.worksheets[0]
            if strict:
                require(sheet.max_row and sheet.max_row <= 512 and sheet.max_column and sheet.max_column <= 35,
                        "请将要核对的列和明细复制到一张新表内，最多 35 列、512 行。")
                rows = list(sheet.iter_rows(max_row=sheet.max_row, max_col=sheet.max_column, values_only=True))
            else:
                rows = list(sheet.iter_rows(max_row=512, max_col=35, values_only=True))
        finally:
            book.close()
        return rows
    except ValidationError:
        raise
    except Exception:
        raise ValidationError("无法读取，请使用普通未加密的工作簿，确认已重新计算并保存。") from None


def preview(upload, tab):
    return extract(workbook_rows(upload), tab)


def extract(rows,tab):
    def val(n,c):
        if n>len(rows):
            return ""
        x=rows[n-1][c-1]
        return "" if x is None else str(x).strip()[:180]
    result=[]
    def add(n,fields,context):
        values={k:v for k,v in fields.items() if v and k in SECTIONS[tab][1]}
        if values:
            result.append({"number":n,"values":values,"context":context,
                           "display":[(SECTIONS[tab][1][k].label,v) for k,v in values.items()]})
    if tab in ("design","pack") and val(12,2)=="产品编号" and val(12,13)=="装箱率":
        for n in range(13,513):
            if not val(n,12).isdigit() or not val(n,13).isdigit():
                continue
            add(n,dict(item=val(n,2) or val(n,4),name=val(n,5),customer_part=val(n,4),request=val(n,3),
                color=val(n,8),code=val(n,10),carton_code=val(n,11),qty=val(n,12),per_box=val(n,13),
                first=val(n,6),length=val(n,15) if tab=="pack" else "",width=val(n,16) if tab=="pack" else "",
                height=val(n,17),net=val(n,20),gross=val(n,22)), "生产指令 · 请核对条码前导零和箱号")
    elif tab=="material" and val(12,2)=="参考图片" and val(12,1)=="序号":
        for n in range(13,24):
            if val(n,4) and val(n,5):
                add(n,dict(name=val(n,3),unit="码",unit_price=val(n,5)), "合同采购量 "+val(n,4)+" 码 · "+val(n,7))
    elif tab=="labor" and val(1,2)=="工时分析":
        for n in (5,14,23):
            add(n,dict(process=val(n-1,2),seconds=val(n,4),pieces="1" if val(n,4) else ""),
                "计时表 · 请核对是否已折为每件秒数，再填写当前工价和有效时间")
    elif tab in ("design","cost") and val(3,4)=="产品描述" and val(3,14)=="装箱率":
        for n in range(4,513):
            # A missing carton quantity should not hide a described product.
            if val(n,2) and (val(n,14) or val(n,4) or val(n,5)):
                if tab=="cost" and not (val(n,6) or val(n,28)):
                    continue
                add(n,dict(item=val(n,2),name=val(n,4),width=val(n,5),length=val(n,9),per_box=val(n,14),
                    old=val(n,6),usage=val(n,28)), ("展会报价 · " + ("缺装箱率，请手填。 " if not val(n,14) else "")
                    + "核实原币种和用量单位，不沿用推算的工厂价格"))
    require(result,"未找到可带入的行，请检查左起第一张表的表头和数值，或直接手填。")
    return result

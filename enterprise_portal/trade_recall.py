"""Private search across existing order designs and quote versions. No external index."""
import re
import unicodedata
from decimal import Decimal

from django import forms
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef, Q
from django.http import JsonResponse
from django.urls import reverse
from urllib.parse import urlencode
from zipfile import BadZipFile

from workbench.intake.storage import open_source
from workbench.models import SourceCellSnapshot

from .models import BusinessQuoteRevision, TradeStep
from .policy import capability_policy
from .workbook_pictures import _position, sheet_pictures
from .workbooks import own_imports


DESIGN_KEYS = ("item","customer_part","name","spec","color","width","length","paper","print_note",
               "sample","code","carton_code","motif","fabric","finishes","theme")
WIDTH = re.compile(r"(\d{1,5}(?:\.\d{1,3})?)mm$",re.I)


def previous_packing(user, order):
    """Bounded, owner-only suggestions. The order's customer is a label, not a verified identity."""
    if user.pk != order.owner_id or not order.customer.strip():
        return []
    from .trade_artwork import packing_candidates
    designs = TradeStep.objects.filter(kind="design", order__owner=user,
        order__customer=order.customer, order__market=order.market).exclude(order=order)
    rows = (packing_candidates(designs, user, order).order_by("-pk")
            .values_list("order__number", "details__item", "details__paper",
                         "details__print_note", "details__per_box")[:90])
    seen, choices = set(), []
    for number, item, paper, printing, units in rows:
        if not isinstance(item, str) or not item.strip() or len(item) > 120 or (number, item) in seen:
            continue
        # A blank correction must not bring back an older instruction.
        seen.add((number, item))
        paper, printing = (v if isinstance(v, str) and len(v) <= 180 else "" for v in (paper, printing))
        if not re.fullmatch(r"[1-9][0-9]{0,7}", str(units)):
            units = ""
        if paper.strip() or printing.strip() or units:
            choices.append({"number": number, "item": item, "paper": paper,
                            "printing": printing, "units": str(units)})
        if len(choices) == 30:
            break
    return choices


class HistorySearch(forms.Form):
    words = forms.CharField(label="客户、款号、条码或规格", max_length=140, widget=forms.TextInput(attrs={
        "placeholder":"例如：去年给样例客户 63 mm 仿麻带报过什么价？","autocomplete":"off"}))

    def clean_words(self):
        text = unicodedata.normalize("NFKC",self.cleaned_data["words"]).strip(" ?。")
        match = re.match(r"^(去年|今年|20[0-9]{2}年)\s*(?:给|为)?",text)
        self.period = match[1] if match else ""
        if match:
            text = text[match.end():]
        text = re.sub(r"(?:报过什么价|报过多少钱|报了多少钱|的报价是多少|的卷标和箱规是多少|的箱规是多少)$","",text)
        text = re.sub(r"(?<=\d)\s*(?:mm|毫米)", "mm",text,flags=re.I)
        if re.fullmatch(r"[\d\s]+",text) and len("".join(text.split()))==13:
            text = "".join(text.split())
        self.terms = list(dict.fromkeys(text.split()))
        if not self.terms or len(self.terms)>6:
            raise forms.ValidationError("请输入一到六个关键词，用空格隔开。")
        return self.cleaned_data["words"]


def matching(term, fields):
    width = WIDTH.fullmatch(term)
    condition = Q()
    if width:
        # Generate the expression only from the captured numeric width, never a raw query.
        value = format(Decimal(width[1]).normalize(),"f")
        suffix = "0*" if "." in value else r"(?:\.0+)?"
        pattern = r"(^|[^0-9.])"+re.escape(value)+suffix+r"\s*(mm|毫米)"
        for key in fields:
            condition |= Q(**{key+"__iregex":pattern})
    else:
        for key in fields:
            condition |= Q(**{key+"__icontains":term})
    return condition


class CellLookup(forms.Form):
    cell_value = forms.CharField(label="单元格完整内容", max_length=120, strip=False,
                                 widget=forms.TextInput(attrs={"placeholder": "例如 0603 或完整条码"}))
    cell_book = forms.CharField(label="工作簿名含有（可留空）", max_length=100, required=False)
    cell_page = forms.IntegerField(min_value=1, max_value=999999, required=False)
    cell_cursor = forms.CharField(max_length=512, required=False)

    def clean_cell_value(self):
        value = self.cleaned_data["cell_value"]
        if not value.strip():
            raise forms.ValidationError("请填写完整的色号、条码或文字。")
        return value


def _cell_window(cells, book, cursor, salt):
    # The sheet index and cell address are unique together within a snapshot.
    backwards = bool(cursor and cursor[-1])
    if cursor:
        sheet, cell, _ = cursor
        same = Q(sheet__sheet_index=sheet)
        if backwards:
            cells = cells.filter(Q(sheet__sheet_index__lt=sheet) | (same & Q(coordinate__lt=cell))).reverse()
        else:
            cells = cells.filter(Q(sheet__sheet_index__gt=sheet) | (same & Q(coordinate__gt=cell)))
    rows = list(cells.values_list("sheet__sheet_index", "sheet__title", "coordinate")[:6])
    window = rows[:5]
    if backwards:
        window.reverse()

    def token(row, previous):
        return str(book.pk) + "." + signing.dumps([row[0], row[2], previous], salt=salt)

    more = len(rows) > 5
    has_previous, has_next = (more, True) if backwards else (bool(cursor), more)
    if window and has_previous:
        book.previous_cursor = token(window[0], True)
    if window and has_next:
        book.next_cursor = token(window[-1], False)
    return window


def _exact_cells(snapshot, value):
    match = Q(normalized_value=value)
    # Numeric Excel codes have no leading zeroes. Keep zero-padded text distinct.
    if re.fullmatch(r"0|[1-9][0-9]{0,14}", value):
        match |= Q(normalized_value=int(value))
    return (SourceCellSnapshot.objects.filter(match, sheet__snapshot=snapshot,
            formula_status="not_formula", error_code="").exclude(source_type__in=("b", "e"))
            .order_by("sheet__sheet_index", "coordinate"))


def _cell_links(book, rows):
    route = reverse("enterprise-workbench-source-detail", args=[book.pk])
    for index, title, coordinate in rows:
        row, col = _position(coordinate)
        if row:
            params = urlencode(dict(sheet=index, row_start=row, col_start=col))
            yield dict(title=title, coordinate=coordinate, url=f"{route}?{params}")


def _lookup_cells(request, form):
    books = own_imports(request).select_related("source").order_by("-created_at", "-pk")
    name = form.cleaned_data["cell_book"]
    if name:
        books = books.filter(display_name__icontains=name)
    batch = Paginator(books, 3).get_page(form.cleaned_data["cell_page"] or 1)
    value = form.cleaned_data["cell_value"]
    # The receipt can only select a book already in this owner's current batch.
    token = form.cleaned_data["cell_cursor"]
    target, _, position = token.partition(".")
    if token and not any(str(book.pk) == target for book in batch):
        form.add_error("cell_cursor", "工作簿列表已变更，请重新查找。")
        return None
    for book in batch:
        book.hits = []
        snapshot = book.source.snapshots.filter(status="ready").first()
        if snapshot is None:
            book.unavailable = True
            continue
        # Bind the cursor to the same search and evidence without embedding the private query or snapshot ID.
        salt = f"workbook-cells:{(request.user.pk, value, name, batch.number, str(book.pk), snapshot.pk)!r}"
        cursor = None
        if target == str(book.pk):
            try:
                cursor = signing.loads(position, salt=salt, max_age=1800)
            except signing.BadSignature:
                form.add_error("cell_cursor", "查找条件或原表已变更，或结果已过期，请重新查找。")
                return None
        try:
            with open_source(book.source_id):
                rows = _cell_window(_exact_cells(snapshot, value), book, cursor, salt)
                book.hits = list(_cell_links(book, rows))
        except (ValidationError, OSError):
            book.hits = []
            book.previous_cursor = book.next_cursor = None
            book.unavailable = True
    return batch


def swatch_page(request):
    """One verified page of the user's existing previews. The sample stays on the device."""
    data = request.POST
    name = data.get("book_name", "").strip()
    code = data.get("swatch_code", "")
    if (request.FILES or data.get("swatches") != "1" or len(name) > 100 or "\0" in name
            or (code and not CellLookup({"cell_value": code}).is_valid())
            or set(data) - {"swatches", "swatch_code", "book_name", "cursor", "csrfmiddlewaretoken"}
            or any(len(data.getlist(key)) != 1 for key in data)):
        raise PermissionDenied
    query = own_imports(request).order_by("pk")
    if name:
        query = query.filter(display_name__icontains=name)
    salt = f"workbook-swatch:{request.user.pk}:{name}"
    if code:
        salt = f"workbook-swatch-code:{(request.user.pk, name, code)!r}"
    sheet_no, page_no = 1, 1
    version = None
    if cursor := data.get("cursor"):
        try:
            position = signing.loads(cursor, salt=salt, max_age=1800)
            if code:
                book_id, sheet_no, page_no, version = position
            else:
                book_id, sheet_no, page_no = position
        except (signing.BadSignature, ValueError):
            raise PermissionDenied
        query = query.filter(pk__gte=book_id)
    records = list(query.select_related("source")[:2])
    if code and cursor and (not records or str(records[0].pk) != book_id):
        raise PermissionDenied
    if not records:
        return JsonResponse({"pictures": [], "next": "", "name": ""})
    book = records[0]
    if cursor and str(book.pk) != book_id:
        sheet_no, page_no = 1, 1

    snapshot = book.source.snapshots.filter(status="ready").first()

    def token(record, sheet=1, page=1):
        position = [str(record.pk), sheet, page]
        if code:
            # A continuation within this book must still refer to the scanned snapshot.
            position.append(signing.Signer(salt=salt).signature(snapshot.pk) if record is book else None)
        return signing.dumps(position, salt=salt)

    out = {"name": book.display_name, "pictures": [], "unavailable": False,
           "next": token(records[1]) if len(records) > 1 else ""}
    if version and (not snapshot or version != signing.Signer(salt=salt).signature(snapshot.pk)):
        raise PermissionDenied
    if snapshot is None:
        out["unavailable"] = True
        return JsonResponse(out)
    sheets = list(snapshot.sheets.filter(sheet_index__gte=sheet_no).order_by("sheet_index"))
    try:
        with open_source(book.source_id) as stream:
            if code and not version:
                # Once per accessible workbook, independently of picture placement.
                rows = list(_exact_cells(snapshot, code).values_list(
                    "sheet__sheet_index", "sheet__title", "coordinate")[:7])
                out["cells"] = list(_cell_links(book, rows[:6]))
                out["more_cells"] = len(rows) > 6
            for i, sheet in enumerate(sheets):
                sheet.snapshot = snapshot
                previews = sheet_pictures(stream, sheet, page_no if sheet.sheet_index == sheet_no else 1)
                page = previews["picture_page"]
                if not page.object_list:
                    continue
                out["sheet"] = sheet.title
                out["unavailable"] = previews["wps_truncated"]
                url = reverse("enterprise-workbench-source-detail", args=[book.pk])
                for picture in page.object_list:
                    if not (picture["jpeg"] and picture["coordinate"]):
                        out["unavailable"] = True
                        continue
                    params = urlencode(dict(sheet=sheet.sheet_index, row_start=picture["row"],
                                            col_start=picture["col"], pictures=page.number))
                    out["pictures"].append(dict(jpeg=picture["jpeg"], coordinate=picture["coordinate"],
                                                url=f"{url}?{params}"))
                if page.has_next():
                    out["next"] = token(book, sheet.sheet_index, page.next_page_number())
                elif i + 1 < len(sheets):
                    out["next"] = token(book, sheets[i+1].sheet_index)
                break
    except (ValidationError, OSError, BadZipFile):
        if version:
            raise PermissionDenied
        if code:
            out.pop("cells", None)
            out.pop("more_cells", None)
            out["pictures"] = []
        out["unavailable"] = True
    return JsonResponse(out)


def recall(request,today):
    cells = "cell_value" in request.POST
    allowed = set(CellLookup.base_fields) if cells else {"words", "page"}
    if request.FILES or set(request.POST) - allowed - {"csrfmiddlewaretoken"} or any(
            len(request.POST.getlist(key))!=1 for key in request.POST):
        raise PermissionDenied
    form = HistorySearch(request.POST if request.method == "POST" and not cells else None)
    cell_form = CellLookup(request.POST if cells else None)
    context = {"recall_form": form, "cell_form": cell_form}
    if cells:
        if cell_form.is_valid():
            context["cell_batch"] = _lookup_cells(request, cell_form)
        return context
    if not form.is_valid():
        return context
    year = (today.year - int(form.period=="去年") if form.period in ("今年","去年")
            else int(form.period[:4]) if form.period else None)
    styles = TradeStep.objects.filter(order__owner=request.user,kind="design")
    quotes = BusinessQuoteRevision.objects.filter(owner=request.user,draft__owner=request.user)
    if not capability_policy(request.user)["quotation_data"]:
        quotes = quotes.none()
    if year:
        styles = styles.filter(created__year=year)
        quotes = quotes.filter(snapshot__quote_date__startswith=f"{year}-")
    fields = ["order__customer","order__number", *("details__"+key for key in DESIGN_KEYS)]
    for term in form.terms:
        predicate = matching(term,fields)
        if match := WIDTH.fullmatch(term):
            width = format(Decimal(match[1]).normalize(),"f")
            suffix = "0*" if "." in width else r"(?:\.0+)?"
            predicate |= Q(details__width_mm__regex="^"+re.escape(width)+suffix+"$")
        styles = styles.filter(predicate)
        quotes = quotes.filter(matching(term,("snapshot__customer_label","snapshot__item_label")))
    newer = TradeStep.objects.filter(order_id=OuterRef("order_id"),kind="design",
                                     details__item=OuterRef("details__item"),pk__gt=OuterRef("pk"))
    styles = styles.annotate(superseded=Exists(newer)).select_related("order").order_by("-created","-pk")
    quotes = quotes.select_related("draft").order_by("-created_at","-pk")
    per_page = 10
    total_styles,total_quotes = styles.count(),quotes.count()
    pages = Paginator(range(max(total_styles,total_quotes)),per_page).get_page(request.POST.get("page"))
    start = (pages.number-1)*per_page
    return dict(context, recall_year=year, recall_terms=form.terms, recall_pages=pages,
                recall_styles=styles[start:start+per_page],recall_quotes=quotes[start:start+per_page],
                design_total=total_styles, quote_total=total_quotes)

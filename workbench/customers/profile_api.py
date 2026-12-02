from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.shortcuts import redirect
from workbench.business_urls import public_url
from workbench.models import Customer
from django.views.decorators.http import require_GET, require_POST

from workbench.intake.api import _json_object
from . import profile as domain
from .service import CustomerError


def _result(fn, *args):
    try:
        result = fn(*args)
    except CustomerError as exc:
        return JsonResponse({"error_code": exc.code}, status=exc.status)
    except ValidationError as exc:
        return JsonResponse({"error": "；".join(exc.messages)}, status=422)
    return JsonResponse(result, safe=isinstance(result, dict))


def _body(request):
    try:
        return _json_object(request)
    except ValueError:
        raise CustomerError("invalid_json", 400) from None


@require_POST
def create_company(request):
    name = request.POST.get("display_name", "").strip()
    if not name or len(name) > 200:
        return JsonResponse({"error": "请输入不超过 200 字的公司名称。"}, status=422)
    company = Customer.objects.create(display_name=name)
    return redirect(public_url(f"/customers/{company.pk}"))


@require_GET
def overview(request, customer_id):
    return _result(domain.profile, customer_id)


@require_POST
def contact(request, customer_id):
    def create():
        body = _body(request)
        return domain.add_contact(customer_id, body.get("name"), body.get("reference", ""))
    return _result(create)


@require_POST
def upload(request, customer_id):
    if len(request.FILES.getlist("file")) != 1:
        return JsonResponse({"error": "请选择一个 UTF-8 文本文件。"}, status=400)
    return _result(domain.import_chat, customer_id, request.FILES["file"])


@require_GET
def passage(request, customer_id, source_id):
    try:
        start, end = int(request.GET["start"]), int(request.GET["end"])
    except (KeyError, ValueError):
        return JsonResponse({"error": "请输入有效行号。"}, status=400)
    return _result(domain.excerpt, customer_id, source_id, start, end)


@require_POST
def observation_review(request, customer_id, observation_id):
    return _result(lambda: domain.review(customer_id, observation_id, _body(request)))


@require_POST
def task_update(request, customer_id, task_id):
    return _result(lambda: domain.update_task(customer_id, task_id, _body(request)))


@require_POST
def erp_order(request, customer_id, order_id):
    return _result(domain.bind_erp_order, customer_id, order_id)


@require_GET
def evidence_marks(request, customer_id, source_id):
    try:
        offset = int(request.GET.get("offset", "0"))
        limit = int(request.GET.get("limit", "20"))
    except ValueError:
        return JsonResponse({"error_code":"invalid_marks_page"}, status=422)
    return _result(domain.analysis_marks, customer_id, source_id, offset, limit)


@require_POST
def propose_evidence_mark(request, customer_id, source_id, mark_id):
    return _result(domain.propose_mark, customer_id, source_id, mark_id)


@require_POST
def inquiry_assess(request, customer_id, source_id):
    from .inquiries import assess_for_staff
    return _result(lambda: assess_for_staff(customer_id, source_id, _body(request)))


@require_POST
def inquiry_followup(request, customer_id, source_id, assessment_id):
    from .inquiries import followup
    return _result(followup, customer_id, source_id, assessment_id)

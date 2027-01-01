"""Workflow toolbox review and single-use execution, using the current enterprise account."""
from uuid import UUID, uuid4

from django.core import signing
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from .customer_operations import _fresh_post_caps
from .email_login import is_verified_enterprise_session
from .models import WorkflowToolRun
from .workflow_tool_plan import LABELS, PLANNERS, PlanError, compile_plan
from .workflow_tool_steps import bind, execute_step


SALT = "enterprise.workflow-tool-plan.v1"
TTL = 900
STATES = {"complete": "已运行", "review": "有待核对项", "failed": "执行中止", "running": "尚未收到完整结果"}
CONSENTS = {"tariff": "official", "crawl": "public", "mail": "buyer", "images": "photos", "voice": "audio"}


def _access(request):
    if (request.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site")
            or not is_verified_enterprise_session(request) or not request.session.session_key):
        raise PermissionDenied
    caps = _fresh_post_caps(request, "order_followup")
    if not all(caps[name] for name in ("owner_tools", "customer_insights", "batch_detail")):
        raise PermissionDenied


def _page(request, *, status=200, run=None, **context):
    _access(request)
    recent = WorkflowToolRun.objects.filter(owner=request.user).defer("results").order_by("-created", "-pk")[:15]
    for item in recent:
        item.label = " → ".join(LABELS[key] for key in item.tools)
        item.state = STATES[item.status]
    if run:
        run.label = PLANNERS[run.planner]
        run.state = STATES[run.status]
    return render(request, "enterprise_portal/workflow_tools.html",
                  dict(recent=recent, run=run, **context), status=status)


def _salt(request):
    return salted_hmac(SALT, f"{request.user.pk}:{request.session.session_key}").hexdigest()


def _review(request):
    post = request.POST
    if (request.FILES or set(post) - {"csrfmiddlewaretoken", "instruction", "action", "model"}
            or post.get("model", "on") != "on"):
        raise PlanError("请只提交指令，核对方案后再选择文件。")
    planner, steps = compile_plan(post.get("instruction", ""), use_model="model" in post)
    _access(request)
    _, sources = bind(request.user, steps)
    plan = {"id": str(uuid4()), "planner": planner, "steps": steps, "sources": sources}
    token = signing.dumps(plan, salt=_salt(request), compress=True)
    rows = [{"label": LABELS[key], "source": source} for key, source in sources.items()]
    return _page(request, rows=rows, tools=sources, ticket=token, planner=PLANNERS[planner])


def _check_inputs(request, names):
    post, files = request.POST, request.FILES
    checks = {CONSENTS[name] for name in names if name in CONSENTS}
    if (post.get("confirm") != "run" or any(post.get(key) != "on" for key in checks)
            or set(post) - checks - {"csrfmiddlewaretoken", "action", "ticket", "confirm"}):
        raise PlanError("请逐项核实授权并明确确认本次运行。")
    required = names & {"voice", "images", "mail"}
    if set(files) != required or any(len(files.getlist(k)) != 1 for k in required - {"images"}):
        raise PlanError("文件与方案不符。请为每个已选来源单独提供文件。")
    if "images" in required:
        photos = files.getlist("images")
        if not 1 <= len(photos) <= 8 or any(f.size > 8 * 1024 * 1024 for f in photos):
            raise PlanError("每批可选 1 至 8 张图片，每张不超过 8 MiB。")


def _current(request, steps, sources):
    _access(request)
    try:
        objects, latest = bind(request.user, steps)
    except PlanError:
        return None
    return objects if latest == sources else None


def _execute(request):
    ticket = request.POST.get("ticket", "")
    try:
        plan = signing.loads(ticket, salt=_salt(request), max_age=TTL)
    except signing.BadSignature:
        return _page(request, status=409, error="方案已失效，请重新核对。")
    steps, sources = plan["steps"], plan["sources"]
    _check_inputs(request, set(sources))
    objects = _current(request, steps, sources)
    if objects is None:
        return _page(request, status=409, error="来源已变动或不可用，请重新核对。")
    # Reserve the unique execution ID before a file worker or any external tool can run.
    run, created = WorkflowToolRun.objects.get_or_create(
        id=plan["id"], owner=request.user, defaults={"planner": plan["planner"], "tools": list(sources)})
    if not created:
        return _page(request, run=run, status=409, error="该方案已提交，未重复执行。")
    previews = {}
    run.status = "complete"
    for step in plan["steps"]:
        name = step["tool"]
        item = {"label": LABELS[name], "source": sources[name]}
        if run.status == "failed":
            item.update(skipped=True, summary="前一步未完成，未调用。")
        else:
            try:
                _access(request)
                if name in CONSENTS and _current(request, steps, sources) is None:
                    raise PlanError("来源已更新，本步未执行。")
                data = execute_step(request.user, step, objects, request.FILES, previews, lambda: _access(request))
                if name == "crawl":
                    # An approved batch owns this change. Do not silently rebind any other source.
                    steps = [s for s in steps if s["tool"] not in ("search", "crawl")]
                    sources = {k: v for k, v in sources.items() if k not in ("search", "crawl")}
                if _current(request, steps, sources) is None:
                    previews.clear()
                    raise PlanError("执行期间来源已变动，已丢弃本步结果，请回原页核对。")
                item.update(data)
                if item.get("warning"):
                    run.status = "review"
            except PermissionDenied:
                run.status = "failed"
                run.results.append(dict(item, error=True, summary="权限已变化，已停止后续步骤。"))
                run.save(update_fields=["results", "status"])
                raise
            except (PlanError, OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
                previews.pop(name, None)
                run.status = "failed"
                item.update(error=True, summary=str(exc) if isinstance(exc, PlanError) else "工具返回异常，请核对来源后重试。")
        run.results.append(item)
    run.save(update_fields=["results", "status"])
    return _page(request, run=run, previews=previews)


@never_cache
@require_http_methods(["GET", "POST"])
@csrf_protect
def toolbox(request):
    _access(request)
    if request.method == "GET":
        run = None
        if request.GET:
            if set(request.GET) != {"run"} or len(request.GET.getlist("run")) != 1:
                raise Http404
            try:
                key = UUID(request.GET["run"])
            except ValueError:
                raise Http404 from None
            run = get_object_or_404(WorkflowToolRun, pk=key, owner=request.user)
        return _page(request, run=run)
    try:
        if request.GET or any(len(values) != 1 for _, values in request.POST.lists()):
            raise PlanError("不能混用链接参数或重复表单字段。")
        if request.POST.get("action") == "review":
            return _review(request)
        if request.POST.get("action") == "execute":
            return _execute(request)
        raise PlanError("请先核对工具方案。")
    except PlanError as exc:
        return _page(request, error=str(exc), status=400)

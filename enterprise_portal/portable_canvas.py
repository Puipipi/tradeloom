"""Import a structural copy of a desktop v1 workflow into the enterprise portal."""

import json
import math
import re
from uuid import UUID

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import F, Q
from django.http import Http404, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from .email_login import is_verified_enterprise_session
from .models import PortableCanvas
from .policy import can_view_business_workflows

MAX_FILE_SIZE = 2 * 1024 * 1024
KINDS = {"input": "输入", "agent": "助手", "review": "人工确认", "external": "外部步骤", "output": "输出"}
IDENTIFIER = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}")
# ECMAScript String.trim whitespace, also used by the desktop schema.
DESKTOP_WHITESPACE = "\t\n\v\f\r \xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
LABEL_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
POSITION_LIMIT = 100_000
DRAFT_KINDS = {kind: KINDS[kind] for kind in ("input", "review", "output")}
MAX_NODES = 40
MAX_EDGES = 80
MAX_DESCRIPTION = 500
TABS_PER_GROUP = 30


def display_label(value, limit):
    # Desktop validates the original UTF-16 length, then trims the stored label.
    # The portal uses single-line input fields, so reject embedded controls.
    if not isinstance(value, str) or len(value.encode("utf-16-le")) // 2 > limit:
        raise ValueError
    trimmed = value.strip(DESKTOP_WHITESPACE)
    if not trimmed or LABEL_CONTROLS.search(trimmed):
        raise ValueError
    return trimmed


def node_description(value):
    if not isinstance(value, str) or len(value.encode("utf-16-le")) // 2 > MAX_DESCRIPTION:
        raise ValueError
    value = value.replace("\r\n", "\n").replace("\r", "\n").strip(DESKTOP_WHITESPACE)
    if LABEL_CONTROLS.search(value.replace("\n", "")):
        raise ValueError
    return value


def project(document, *, keep_descriptions=False):
    if not isinstance(document, dict) or type(document.get("version")) is not int or document["version"] != 1:
        raise ValueError
    if not isinstance(document.get("id"), str) or not IDENTIFIER.fullmatch(document["id"]):
        raise ValueError
    source_nodes, source_edges = document.get("nodes"), document.get("edges")
    if not isinstance(source_nodes, list) or not 1 <= len(source_nodes) <= MAX_NODES:
        raise ValueError
    if not isinstance(source_edges, list) or len(source_edges) > MAX_EDGES:
        raise ValueError
    nodes, ids = [], {}
    for source in source_nodes:
        if not isinstance(source, dict) or not isinstance(source.get("id"), str) or not IDENTIFIER.fullmatch(source["id"]):
            raise ValueError
        identifier, kind = source["id"], source.get("kind")
        if identifier in ids or not isinstance(kind, str) or kind not in KINDS:
            raise ValueError
        ids[identifier] = len(nodes)
        position = source.get("position")
        node = {"kind": kind, "title": display_label(source.get("title"), 80)}
        if keep_descriptions and (description := node_description(source.get("description", ""))):
            node["description"] = description
        if position is not None:
            if not isinstance(position, dict):
                raise ValueError
            for axis in ("x", "y"):
                coordinate = position.get(axis)
                if type(coordinate) not in (int, float) or not -POSITION_LIMIT <= coordinate <= POSITION_LIMIT:
                    raise ValueError
                node[axis] = math.floor(coordinate + 0.5)
        nodes.append(node)

    edges, inbound = set(), [set() for _ in nodes]
    for edge in source_edges:
        if not isinstance(edge, dict):
            raise ValueError
        sender, receiver = edge.get("from"), edge.get("to")
        if not isinstance(sender, str) or not isinstance(receiver, str) or sender not in ids or receiver not in ids:
            raise ValueError
        start, end = ids[sender], ids[receiver]
        if start == end or (start, end) in edges:
            raise ValueError
        edges.add((start, end))
        inbound[end].add(start)

    depth, rows = {}, {}
    while len(depth) < len(nodes):
        ready = [index for index, dependencies in enumerate(inbound)
                 if index not in depth and dependencies.issubset(depth)]
        if not ready:
            raise ValueError
        for index in ready:
            column = max((depth[parent] + 1 for parent in inbound[index]), default=0)
            depth[index] = column
            node = nodes[index]
            if "x" not in node:
                row = rows.get(column, 0)
                node.update(x=40 + column * 240, y=40 + row * 130)
                rows[column] = row + 1
    return display_label(document.get("title"), 100), {"nodes": nodes, "edges": sorted(edges)}


def portal_guard(user):
    if not can_view_business_workflows(user):
        raise PermissionDenied


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def canvas_list(request):
    portal_guard(request.user)
    error = None
    if request.method == "POST":
        upload = request.FILES.get("definition")
        if upload is None or upload.size > MAX_FILE_SIZE:
            error = "请选择不超过 2 MB 的桌面工作流 JSON 文件。"
        else:
            try:
                title, graph = project(json.loads(upload.read().decode("utf-8-sig")))
            except (ValueError, RecursionError):
                error = "无法导入。请检查桌面工作流格式、节点连线和标题。标题须为非空单行文本。"
            else:
                canvas = PortableCanvas.objects.create(owner=request.user, title=title, graph=graph)
                return redirect("enterprise-portable-canvas-detail", canvas_id=canvas.pk)
    objects = PortableCanvas.objects.filter(owner=request.user).only("title").order_by("-updated_at", "id")
    page = Paginator(objects, 30).get_page(request.GET.get("page"))
    return render(request, "enterprise_portal/portable_canvas.html", {"page": page, "error": error},
                  status=400 if error else 200)



def structural_document(identifier, title, nodes, edges, *, keep_descriptions=False):
    """Build the v1 structural fields. Export requires every kind to be portable."""
    return {
        "version": 1, "id": identifier, "title": title, "source": "manual", "confirmed": False,
        "nodes": [
            {"id": f"node-{index}", "kind": node["kind"], "title": node["title"],
             "position": {"x": node["x"], "y": node["y"]},
             **({"description": node["description"]} if keep_descriptions and "description" in node else {})}
            for index, node in enumerate(nodes)
        ],
        "edges": [{"from": f"node-{start}", "to": f"node-{end}"} for start, end in edges],
    }


def review_template():
    nodes = [
        {"kind": "input", "title": "待交付内容", "x": 40, "y": 60},
        {"kind": "review", "title": "人工核对", "x": 302, "y": 60,
         "description": "检查交付内容，确认无误后再继续。"},
        {"kind": "output", "title": "交付结果", "x": 564, "y": 60},
    ]
    document = structural_document("manual-review-delivery", "人工核对交付", nodes, [(0, 1), (1, 2)],
                                   keep_descriptions=True)
    return project(document, keep_descriptions=True)


def node_index(value, length):
    if not re.fullmatch(r"[0-9]{1,2}", value):
        raise ValueError
    result = int(value)
    if result >= length:
        raise ValueError
    return result


def coordinate(value):
    if not re.fullmatch(r"-?[0-9]{1,6}", value):
        raise ValueError
    result = int(value)
    if abs(result) > POSITION_LIMIT:
        raise ValueError
    return result


def next_node_y(nodes):
    # Keep the editor's 130px row spacing. Each 190x96 box in
    # dsh-workflow-geometry.js can obstruct at most two candidate rows.
    last = nodes[-1]
    for row in range(1, 2 * len(nodes) + 1):
        for y in (last["y"] + row * 130, last["y"] - row * 130):
            if abs(y) <= POSITION_LIMIT and all(
                abs(node["x"] - last["x"]) >= 190 or abs(node["y"] - y) >= 96 for node in nodes
            ):
                return y
    raise ValueError


def edit_graph(canvas, form):
    title = display_label(form.get("title"), 100)
    nodes = [
        {**node, "title": display_label(form.get(f"node_{index}"), 80),
         "description": form.get(f"description_{index}", node.get("description", "")),
         **{axis: coordinate(form.get(f"{axis}_{index}", str(node[axis]))) for axis in ("x", "y")}}
        for index, node in enumerate(canvas.graph["nodes"])
    ]
    edges = [tuple(edge) for edge in canvas.graph["edges"]]
    deleted_parts = None
    action, *args = form.get("operation", "save").split(":")
    if action == "add-node" and not args:
        kind = form.get("new_kind")
        if kind not in DRAFT_KINDS or len(nodes) >= MAX_NODES:
            raise ValueError
        last = nodes[-1]
        y = next_node_y(nodes)
        nodes.append({"kind": kind, "title": display_label(form.get("new_title"), 80), "x": last["x"], "y": y})
    elif action == "remove-node" and len(args) == 1 and len(nodes) > 1:
        index = node_index(args[0], len(nodes))
        # The portal submits any edits to the node's title and position with the deletion.
        removed = nodes.pop(index)
        snapshot = canvas.graph["nodes"][index].copy()
        snapshot.update(title=removed["title"], x=removed["x"], y=removed["y"])
        deleted_parts = {"index": index, "node": snapshot, "edges": canvas.graph["edges"]}
        edges = [(start - (start > index), end - (end > index))
                 for start, end in edges if index not in (start, end)]
    elif action == "add-edge" and not args:
        edges.append((node_index(form.get("edge_from", ""), len(nodes)),
                      node_index(form.get("edge_to", ""), len(nodes))))
    elif action == "remove-edge" and len(args) == 2:
        edges.remove(tuple(node_index(value, len(nodes)) for value in args))
        deleted_parts = {"edges": canvas.graph["edges"]}
    elif action == "undo-delete" and not args and canvas.deleted_parts:
        prior = canvas.deleted_parts
        if "node" in prior:
            nodes.insert(prior["index"], prior["node"])
        edges = prior["edges"]
    elif action == "arrange" and not args:
        document = structural_document("portable", title, nodes, edges, keep_descriptions=True)
        for node in document["nodes"]:
            del node["position"]
        title, graph = project(document, keep_descriptions=True)
        return title, graph, None
    elif action != "save" or args:
        raise ValueError
    title, graph = project(structural_document("portable", title, nodes, edges, keep_descriptions=True),
                           keep_descriptions=True)
    return title, graph, deleted_parts


def save_graph(objects, canvas, title, graph, deleted_parts=None):
    return objects.filter(pk=canvas.pk, revision=canvas.revision).update(
        title=title, graph=graph, deleted_parts=deleted_parts,
        revision=F("revision") + 1, updated_at=timezone.now()
    )


def edit_workbench_graph(request, objects, canvas, operation):
    stale = "工作流已在其他页面更新。请刷新画布后重新编辑。"
    if request.POST.get("revision") != str(canvas.revision):
        return JsonResponse({"error": stale}, status=409)
    if operation == "rename-canvas":
        try:
            title = display_label(request.POST.get("title"), 100)
        except ValueError:
            return JsonResponse({"error": "请输入有效的工作流名称。"}, status=400)
        if not save_graph(objects, canvas, title, canvas.graph):
            return JsonResponse({"error": stale}, status=409)
        return JsonResponse({"revision": canvas.revision + 1, "title": title})
    try:
        form = {"title": canvas.title}
        form.update({f"node_{i}": node["title"] for i, node in enumerate(canvas.graph["nodes"])})
        change = request.POST.get("change")
        nodes = canvas.graph["nodes"]
        if operation == "edit-node":
            index = node_index(request.POST.get("index", ""), len(nodes))
            if change == "rename":
                form[f"node_{index}"] = request.POST.get("node_title")
                if "description" in request.POST:
                    form[f"description_{index}"] = request.POST["description"]
            elif change == "move":
                for axis in ("x", "y"):
                    form[f"{axis}_{index}"] = request.POST.get(axis, "")
            else:
                raise ValueError
        elif change == "add-node":
            kind = request.POST.get("kind")
            if kind not in DRAFT_KINDS:
                raise ValueError
            form.update(operation=change, new_kind=kind, new_title=DRAFT_KINDS[kind])
        elif change == "remove-node":
            index = node_index(request.POST.get("index", ""), len(nodes))
            form["operation"] = f"remove-node:{index}"
        elif change in {"add-edge", "remove-edge"}:
            start = node_index(request.POST.get("edge_from", ""), len(nodes))
            end = node_index(request.POST.get("edge_to", ""), len(nodes))
            if change == "add-edge":
                if nodes[start]["kind"] == "output" or nodes[end]["kind"] == "input":
                    raise ValueError
                form.update(operation=change, edge_from=str(start), edge_to=str(end))
            else:
                form["operation"] = f"remove-edge:{start}:{end}"
        elif change in {"arrange", "undo-delete"}:
            form["operation"] = change
        else:
            raise ValueError
        title, graph, deleted_parts = edit_graph(canvas, form)
    except ValueError:
        return JsonResponse({"error": "未保存。请检查节点或连线。连线不可重复或成环，画布至少保留一个节点。"}, status=400)
    if not save_graph(objects, canvas, title, graph, deleted_parts):
        return JsonResponse({"error": stale}, status=409)
    data = {"node": graph["nodes"][index]} if operation == "edit-node" else {"graph": graph}
    return JsonResponse({"revision": canvas.revision + 1, **data})


@login_required
@require_GET
@never_cache
def canvas_export(request, canvas_id):
    portal_guard(request.user)
    canvas = get_object_or_404(PortableCanvas, owner=request.user, pk=canvas_id)
    if any(node["kind"] not in DRAFT_KINDS for node in canvas.graph["nodes"]):
        raise Http404
    identifier = f"mobile-{canvas.pk.hex}"
    response = JsonResponse(structural_document(identifier, canvas.title, canvas.graph["nodes"], canvas.graph["edges"]))
    response["Content-Disposition"] = f'attachment; filename="{identifier}.json"'
    return response


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def canvas_detail(request, canvas_id):
    portal_guard(request.user)
    objects = PortableCanvas.objects.filter(owner=request.user)
    canvas = get_object_or_404(objects, pk=canvas_id)
    error, status = None, 200
    if request.method == "POST":
        if request.POST.get("revision") != str(canvas.revision):
            return render_canvas(request, canvas, "工作流已在其他页面更新。请在当前版本上重新编辑。", 409)
        try:
            title, graph, deleted_parts = edit_graph(canvas, request.POST)
        except ValueError:
            return render_canvas(request, canvas,
                                 "未保存。请检查名称、坐标和连线。至少保留一个节点，连线不可重复或成环。", 400)
        if save_graph(objects, canvas, title, graph, deleted_parts):
            return redirect("enterprise-portable-canvas-detail", canvas_id=canvas.pk)
        canvas.refresh_from_db()
        error, status = "工作流已在其他页面更新。请在当前版本上重新编辑。", 409
    return render_canvas(request, canvas, error, status)


def render_canvas(request, canvas, error, status):
    # Slot numbers belong to a single revision. Only a validation rejection can
    # put submitted fields back into the editable graph without remapping nodes.
    retry = request.POST if status == 400 else {}
    nodes = [{**node, "number": index + 1, "type_label": KINDS[node["kind"]], "parents": [],
              "title": retry.get(f"node_{index}", node["title"]),
              "x": retry.get(f"x_{index}", node["x"]), "y": retry.get(f"y_{index}", node["y"])}
             for index, node in enumerate(canvas.graph["nodes"])]
    previous = None
    if status == 409:
        posted = request.POST
        version = posted.get("revision", "")
        previous = {
            "revision": version if re.fullmatch(r"[0-9]{1,20}", version) else None,
            "title": posted.get("title", ""), "new_title": posted.get("new_title", ""),
            "new_kind": DRAFT_KINDS.get(posted.get("new_kind"), ""),
            "rows": [{"number": i + 1, "title": posted[f"node_{i}"],
                      "x": posted.get(f"x_{i}", ""), "y": posted.get(f"y_{i}", "")}
                     for i in range(MAX_NODES) if f"node_{i}" in posted],
        }
    for start, end in canvas.graph["edges"]:
        nodes[end]["parents"].append(start + 1)
    edges = [{"start": start, "end": end, "start_number": start + 1, "end_number": end + 1}
             for start, end in canvas.graph["edges"]]
    return render(request, "enterprise_portal/portable_canvas.html", {
        "canvas": canvas, "nodes": nodes, "error": error, "edges": edges, "previous": previous,
        "edit_title": retry.get("title", canvas.title), "new_title": retry.get("new_title", ""),
        "new_kind": retry.get("new_kind"), "edge_from": retry.get("edge_from", "0"),
        "edge_to": retry.get("edge_to", "1"),
        "draft_kinds": DRAFT_KINDS, "can_add_node": len(nodes) < MAX_NODES,
        "can_add_edge": len(nodes) > 1 and len(edges) < MAX_EDGES,
        "can_export": all(node["kind"] in DRAFT_KINDS for node in nodes),
    }, status=status)


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def workbench_canvas(request):
    portal_guard(request.user)
    if not is_verified_enterprise_session(request):
        raise PermissionDenied
    objects = PortableCanvas.objects.filter(owner=request.user)
    pane_url = reverse("enterprise-workbench-workflow-canvas")
    if request.method == "POST" and any("template" in fields for fields in (request.POST, request.GET, request.FILES)):
        if (
            request.POST.getlist("operation") != ["create"]
            or request.POST.getlist("template") != ["review"]
            or set(request.POST) - {"operation", "template", "csrfmiddlewaretoken"}
            or len(request.POST.getlist("csrfmiddlewaretoken")) > 1
            or request.GET or request.FILES
        ):
            return HttpResponseBadRequest("请选择有效的工作流模板，单独新建草稿。")
        initial_title, initial_graph = review_template()
    else:
        initial_title, initial_graph = project(structural_document(
            "new-draft", "未命名工作流", [{"kind": "input", "title": KINDS["input"], "x": 40, "y": 60}], []
        ))
    operation = request.POST.get("operation") if request.method == "POST" else None
    if operation == "create":
        canvas = PortableCanvas(owner=request.user, title=initial_title, graph=initial_graph)
        if "kind" in request.POST:
            kind = request.POST["kind"]
            if kind not in DRAFT_KINDS:
                return HttpResponseBadRequest("请选择有效的工作流节点。")
            canvas.title, canvas.graph, _ = edit_graph(canvas, {
                "title": initial_title, "node_0": initial_graph["nodes"][0]["title"],
                "operation": "add-node", "new_kind": kind, "new_title": DRAFT_KINDS[kind],
            })
        canvas.save(force_insert=True)
        return redirect(f"{pane_url}?canvas={canvas.pk}")
    selection = request.GET.get("canvas")
    if request.method == "GET" and "ticket" in request.GET:
        if request.GET.get("ticket") == "draft" and set(request.GET) == {"ticket"}:
            return workflow_ticket(initial_title, initial_graph)
        if request.GET.get("ticket") != "1" or set(request.GET) != {"ticket", "canvas", "revision"}:
            raise Http404
        try:
            canvas_id = UUID(selection)
        except ValueError:
            raise Http404 from None
        canvas = get_object_or_404(objects, pk=canvas_id)
        if request.GET["revision"] != str(canvas.revision):
            return JsonResponse({"error": "stale"}, status=409)
        return workflow_ticket(canvas.title, canvas.graph)
    edit_operations = {"edit-node", "edit-graph", "rename-canvas"}
    if request.method == "POST" and (operation not in edit_operations or selection is None):
        raise Http404
    if selection is None:
        canvas = objects.order_by("-updated_at", "id").first()
    else:
        try:
            canvas_id = UUID(selection)
        except ValueError:
            raise Http404 from None
        canvas = get_object_or_404(objects, pk=canvas_id)
    if operation in edit_operations:
        return edit_workbench_graph(request, objects, canvas, operation)
    if "node" in request.GET:
        if selection is None or set(request.GET) != {"canvas", "node", "revision"}:
            raise Http404
        revision = request.GET["revision"]
        try:
            index = node_index(request.GET["node"], MAX_NODES)
        except ValueError:
            raise Http404 from None
        stale = revision != str(canvas.revision)
        if not stale and index >= len(canvas.graph["nodes"]):
            raise Http404
        return render(request, "enterprise_portal/workbench_workflow_node_editor.html", {
            "index": index, "revision": revision,
            "node_title": "" if stale else canvas.graph["nodes"][index]["title"],
            "node_description": "" if stale else canvas.graph["nodes"][index].get("description", ""),
            "stale": stale, "can_remove": not stale and len(canvas.graph["nodes"]) > 1,
        })
    # The desktop accepts only ?canvas=<uuid>. Use the adjacent saved canvas
    # as the link instead of adding page parameters to its trusted addresses.
    titles = objects.only("title").order_by("-updated_at", "id")
    # An empty latest lookup already establishes that this owner has no tabs.
    tabs = list(titles[:TABS_PER_GROUP + 1]) if canvas is not None else []
    newer = None
    if canvas and not any(tab.pk == canvas.pk for tab in tabs[:TABS_PER_GROUP]):
        ahead = objects.filter(Q(updated_at__gt=canvas.updated_at) |
                               Q(updated_at=canvas.updated_at, pk__lt=canvas.pk)).count()
        offset = (ahead // TABS_PER_GROUP) * TABS_PER_GROUP
        tabs = list(titles[max(0, offset - 1):offset + TABS_PER_GROUP + 1])
        if offset and tabs:
            newer = tabs.pop(0)
    older = tabs.pop() if len(tabs) > TABS_PER_GROUP else None
    if canvas and not any(tab.pk == canvas.pk for tab in tabs):
        # A concurrent edit may have moved a tab across the page boundary.
        tabs.append(canvas)
    return render(request, "enterprise_portal/workbench_workflow_canvas.html", {
        "newer": newer, "older": older,
        "canvas": canvas, "tabs": tabs, "graph": canvas.graph if canvas else initial_graph, "max_nodes": MAX_NODES,
    })


def workflow_ticket(title, graph):
    return JsonResponse({
        "title": title,
        "nodes": [
            {"kind": node["kind"], "title": node["title"], "description": node.get("description", "")}
            for node in graph["nodes"]
        ],
        "edges": graph["edges"],
    })

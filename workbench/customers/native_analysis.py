import os
import re

from django.core import signing
from django.http import JsonResponse
from django.views.decorators.http import require_POST

from workbench.api import _native_bridge_authorized, _parse_standard_json
from . import profile
from .service import CustomerError

SALT = "tradeloom.customer.conversation.assignment.v1"
SESSION = re.compile(r"tl-customer-[0-9a-f]{32}")
ID = re.compile(r"[0-9a-f]{32}")


@require_POST
def native_analysis(request, action):
    if not _native_bridge_authorized(request):
        return JsonResponse({"code": "native_bridge_forbidden"}, status=403)
    data, error = _parse_standard_json(request)
    if error is not None:
        return error
    fields = {
        "bind": {"session_id", "customer_id", "source_id"},
        "marks": {"session_id", "grant", "offset"},
        "excerpt": {"session_id", "grant", "start", "end"},
        "propose": {"session_id", "grant", "observation"},
    }
    session = data.get("session_id")
    if (set(data) != fields.get(action) or not isinstance(session, str)
            or not SESSION.fullmatch(session)):
        return JsonResponse({"code": "invalid_request"}, status=422)
    try:
        if action == "bind":
            customer, source = data["customer_id"], data["source_id"]
            if not all(isinstance(k, str) and ID.fullmatch(k) for k in (customer, source)):
                raise CustomerError("invalid_reference")
            context = profile.analysis_context(customer, source)
            grant = signing.dumps([session, customer, source], key=os.environ["TRADELOOM_NATIVE_BRIDGE_KEY"], salt=SALT)
            return JsonResponse({"grant": grant, "context": context})
        token = data["grant"]
        if not isinstance(token, str) or len(token) > 1024:
            raise signing.BadSignature()
        bound_session, customer, source = signing.loads(token, key=os.environ["TRADELOOM_NATIVE_BRIDGE_KEY"], salt=SALT, max_age=3600, fallback_keys=[])
        if bound_session != session:
            raise signing.BadSignature()
        if action == "marks":
            if type(data["offset"]) is not int or data["offset"] < 0:
                raise CustomerError("invalid_mark_offset")
            return JsonResponse(profile.analysis_marks(customer, source, offset=data["offset"], limit=20))
        if action == "excerpt":
            return JsonResponse({"lines": profile.excerpt(customer, source, data["start"], data["end"])})
        observation = data["observation"]
        if not isinstance(observation, dict) or not set(observation) <= {
            "kind", "aspect", "statement", "sentiment", "recommendation",
            "uncertainty", "due_on", "outstanding", "citations", "mark_ids"
        }:
            raise CustomerError("invalid_proposal")
        citations = observation.get("citations")
        if (not isinstance(citations, list) or not citations or
                any(not isinstance(c, dict) or c.get("source_id", source) != source for c in citations)):
            raise CustomerError("source_scope_mismatch", 403)
        row = profile.propose(customer, source, observation)
        return JsonResponse({"id": row["id"], "status": row["status"]})
    except signing.BadSignature:
        return JsonResponse({"code": "invalid_assignment"}, status=403)
    except CustomerError as exc:
        return JsonResponse({"code": exc.code}, status=exc.status)

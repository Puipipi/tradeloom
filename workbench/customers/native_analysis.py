import os
import re

from django.core import signing
from django.http import JsonResponse
from django.views.decorators.http import require_POST

from workbench.api import _native_bridge_authorized, _parse_standard_json
from . import inquiries, profile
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
        "bind_inquiry": {"session_id", "customer_id", "source_id", "selection"},
        "inquiry": {"session_id", "grant"},
        "bind": {"session_id", "customer_id", "source_id"},
        "history": {"session_id", "grant", "contact_id"},
        "marks": {"session_id", "grant", "offset"},
        "excerpt": {"session_id", "grant", "start", "end"},
        "propose": {"session_id", "grant", "observation"},
    }
    session = data.get("session_id")
    if (set(data) != fields.get(action) or not isinstance(session, str)
            or not SESSION.fullmatch(session)):
        return JsonResponse({"code": "invalid_request"}, status=422)
    try:
        inquiry = action in {"bind_inquiry", "inquiry"}
        # Scope-specific signatures keep ordinary archive tools from accepting
        # narrow inquiry grants even if an internal caller sends one directly.
        salt = SALT + ".inquiry" if inquiry else SALT
        key = os.environ["TRADELOOM_NATIVE_BRIDGE_KEY"]
        if action in {"bind", "bind_inquiry"}:
            customer, source = data["customer_id"], data["source_id"]
            if not all(isinstance(k, str) and ID.fullmatch(k) for k in (customer, source)):
                raise CustomerError("invalid_reference")
            binding = [session, customer, source]
            if inquiry:
                selection = inquiries.validate_selection(customer, source, data["selection"])
                binding.append(selection)
                context = {"source_id": source, "selection": selection}
            else:
                context = profile.analysis_context(customer, source)
            grant = signing.dumps(binding, key=key, salt=salt, compress=True)
            return JsonResponse({"grant": grant, "context": context})
        token = data["grant"]
        if not isinstance(token, str) or len(token) > 16384:
            raise signing.BadSignature()
        binding = signing.loads(token, key=key, salt=salt, max_age=3600, fallback_keys=[])
        bound_session, customer, source = binding[:3]
        if bound_session != session:
            raise signing.BadSignature()
        if inquiry:
            selection = binding[3]
            return JsonResponse({"assessment": inquiries.assess(customer, source, selection),
                                 "lines": inquiries.selected_lines(customer, source, selection)})
        if action == "history":
            contact = data["contact_id"]
            if not isinstance(contact, str) or not ID.fullmatch(contact):
                raise CustomerError("invalid_contact")
            history = profile.reviewed_sequences(customer, source)
            fields = ("sequence_key", "contact_id", "steps", "order_count", "contrary_count")
            return JsonResponse({"sequences": [
                {key: row[key] for key in fields}
                for row in history["sequences"] if row["contact_id"] == contact
            ]})
        if action == "marks":
            if type(data["offset"]) is not int or data["offset"] < 0:
                raise CustomerError("invalid_mark_offset")
            return JsonResponse(profile.analysis_marks(customer, source, offset=data["offset"], limit=20))
        if action == "excerpt":
            return JsonResponse({"lines": profile.excerpt(customer, source, data["start"], data["end"])})
        observation = data["observation"]
        if not isinstance(observation, dict) or not set(observation) <= {
            "kind", "aspect", "statement", "sentiment", "recommendation", "dimension", "basis",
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

"""Opt-in selection among local phrases. No model-generated wording reaches the draft."""
import json
import os
import ssl
from http.client import HTTPException
from urllib import request as http

from django.views.decorators.debug import sensitive_variables

from .operations_ai import ENDPOINT, MODEL, NoRedirect


PURPOSES = (("details", "了解规格需求"), ("sample", "询问样品意向"), ("timing", "确认合适时间"))
TONES = (("brief", "简明"), ("warm", "温和"))
_SYSTEM = (
    'Choose a polite multilingual sales follow-up from approved options. Return JSON only, '
    'exactly two keys as in {"opening":"direct","ask":"specs"}. '
    'Opening direct leads with the topic, warm greets the reader first. '
    'For purpose details choose specs or colours, sample choose samples or swatches, '
    'timing choose timing or pause. Pick the most suitable opening and question for '
    'the requested tone, language and topic. No other content.'
)
_ASKS = {"details": ("specs", "colours"), "sample": ("samples", "swatches"), "timing": ("timing", "pause")}
_LIMIT = 32768


def _key():
    return os.environ.get("TRADELOOM_FOLLOWUP_DEEPSEEK_KEY", "").strip()


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Repeated field")
    return obj


def _selection(raw, purpose):
    choices = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)["choices"]
    if not isinstance(choices, list) or len(choices) != 1 or choices[0].get("finish_reason") != "stop":
        raise ValueError("Incomplete response")
    message = choices[0]["message"]
    text = message["content"]
    if (message.get("role") != "assistant" or message.get("tool_calls") or message.get("refusal")
            or message.get("function_call") or not isinstance(text, str) or len(text) > 256):
        raise ValueError("Unexpected message")
    choice = json.loads(text, object_pairs_hook=_unique)
    if (not isinstance(choice, dict) or set(choice) != {"opening", "ask"}
            or choice["opening"] not in ("direct", "warm") or choice["ask"] not in _ASKS[purpose]):
        raise ValueError("Invalid choice")
    return choice


@sensitive_variables()
def choose(*, topic, locale, purpose, tone):
    if (topic not in ("new", "update") or locale not in ("zh", "en", "es", "fr")
            or purpose not in _ASKS or tone not in dict(TONES)):
        raise ValueError("Invalid options")
    key = _key()
    if not key:
        return None
    facts = json.dumps(dict(topic=topic, locale=locale, purpose=purpose, tone=tone))
    payload = json.dumps({
        "model": MODEL, "messages": [{"role": "system", "content": _SYSTEM}, {"role": "user", "content": facts}],
        "response_format": {"type": "json_object"}, "thinking": {"type": "disabled"},
        "max_tokens": 96, "stream": False,
    }).encode("utf-8")
    try:
        target = http.Request(ENDPOINT, data=payload, headers={
            "Authorization": "Bearer " + key, "Content-Type": "application/json",
        })
        opener = http.build_opener(NoRedirect(), http.HTTPSHandler(context=ssl.create_default_context()))
        with opener.open(target, timeout=8) as response:
            raw = response.read(_LIMIT + 1)
            if response.status != 200 or len(raw) > _LIMIT:
                return None
        return _selection(raw, purpose)
    except (OSError, HTTPException, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return None

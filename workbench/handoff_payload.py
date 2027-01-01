"""Decode a handoff without letting later fields replace a key, actor or result."""
import json


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("交接请求包含重复字段")
    return fields


def _invalid_constant(value):
    raise ValueError("交接请求包含无效数值")


def decode_handoff(raw: bytes):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields, parse_constant=_invalid_constant)
    except RecursionError as exc:
        raise ValueError("交接请求嵌套过深") from exc

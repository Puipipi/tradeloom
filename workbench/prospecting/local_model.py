"""Optional on-device Ollama pass; fixed numeric loopback, no redirects, no cloud-tagged models."""

import json
import os
import re
from http.client import HTTPConnection, HTTPException


def _current_indices(evidence):
    # Preserve reference numbers when a past email is no longer current.
    return [i for i in reversed(range(len(evidence))) if not evidence[i].get("unconfirmed_on")]


def configuration_issue(model):
    if not model:
        return "未配置本机模型，使用本地批量规则"
    if not re.fullmatch(r"[A-Za-z0-9_.:/-]{1,100}", model) or "cloud" in model.lower() or "/" in model:
        return "仅接受已安装的本机模型"
    return ""


def _with_verified_model(operation, unavailable):
    model = os.environ.get("TRADELOOM_PROSPECT_LOCAL_MODEL", "").strip()
    issue = configuration_issue(model)
    if issue:
        return unavailable(issue)
    con = HTTPConnection("127.0.0.1", 11434, timeout=12)
    try:
        # Require stored local model metadata. Ollama also lists remote/cloud references;
        # those must not trigger a generation request.
        con.request("GET", "/api/tags")
        r = con.getresponse()
        if r.status != 200:
            return unavailable("本机模型服务未就绪")
        inventory = json.loads(r.read(256000))["models"]
        local = next(
            (m for m in inventory if m.get("name") == model or m.get("name") == model + ":latest"), None
        )
        if (
            not local
            or not local.get("size")
            or local.get("remote_model")
            or local.get("remote_host")
            or local.get("details", {}).get("format") != "gguf"
        ):
            return unavailable("指定模型没有本机 GGUF 权重")
        con.request(
            "POST", "/api/show", json.dumps({"model": model}).encode(), {"Content-Type": "application/json"}
        )
        metadata_response = con.getresponse()
        if metadata_response.status != 200:
            return unavailable("无法核实本机模型权重")
        metadata = json.loads(metadata_response.read(1_000_000))
        model_file = metadata.get("modelfile", "")
        if (
            metadata.get("remote_model")
            or metadata.get("remote_host")
            or metadata.get("details", {}).get("format") != "gguf"
            or not re.search(r"(?im)^FROM\s+[^\r\n]*[\\/]blobs[\\/]sha256[-:][a-f0-9]{64}\s*$", model_file)
        ):
            return unavailable("模型未指向已安装的本机 GGUF 文件")
        return operation(con, model)
    except (OSError, HTTPException, ValueError, TypeError, AttributeError, KeyError, RecursionError):
        return unavailable("本机模型不可用或输出无效，保留本地规则结果")
    finally:
        con.close()


def _generate(con, model, prompt):
    body = json.dumps(
        {
            "model": model,
            "prompt": prompt,
            "format": "json",
            "stream": False,
            "options": {"temperature": 0, "num_predict": 512},
        }
    ).encode()
    con.request("POST", "/api/generate", body, {"Content-Type": "application/json"})
    r = con.getresponse()
    if r.status != 200:
        return None
    return json.loads(r.read(160000))


def suggest_plan(prompt):
    """Return only a finished local response. The caller must validate and review its contents."""
    def suggest(con, model):
        result = _generate(con, model, prompt)
        if result and result.get("done") is True and result.get("done_reason", "stop") == "stop":
            return result["response"]
        return None

    return _with_verified_model(suggest, lambda reason: None)


def assess(companies, frontier):
    def rank(con, model):
        payload = []
        for c in companies:
            # Keep the latest example for every fact type, then fill remaining slots with
            # recent evidence. IDs stay tied to the displayed company evidence.
            indices = _current_indices(c.evidence)
            if not indices:
                continue
            chosen = {}
            for i in indices:
                chosen.setdefault(c.evidence[i]["kind"], i)
            ids = list(dict.fromkeys([*chosen.values(), *indices]))[:14]
            payload.append(
                {
                    "id": c.pk,
                    "rule": c.assessment["status"],
                    "evidence": [
                        {"id": i, "kind": c.evidence[i]["kind"], "text": c.evidence[i]["quote"]} for i in ids
                    ],
                }
            )
        if not payload:
            return {}, None, "本批没有新增证据，未调用本机模型"
        prompt = (
            "Review these companies as a batch using only provided public evidence. Return JSON "
            "{decisions:[{id,priority,refs}],next:index-or-null}. priority=high/normal/low, refs are this company's evidence IDs. "
            "Choose only among listed next actions. Do not invent contacts, links or facts.\n"
            + json.dumps(
                {
                    "companies": payload,
                    "next_actions": [dict(index=i, reason=t["reason"]) for i, t in enumerate(frontier[:8])],
                },
                ensure_ascii=False,
            )
        )
        result = _generate(con, model, prompt)
        if result is None:
            return {}, None, "本机模型请求失败，保留本地规则结果"
        answer = json.loads(result["response"])
        valid = {c["id"]: {f["id"] for f in c["evidence"]} for c in payload}
        decisions = {}
        for item in answer["decisions"]:
            cid, rank, refs = item["id"], item["priority"], item["refs"]
            if (
                type(cid) is not int
                or cid not in valid
                or cid in decisions
                or rank not in ("high", "normal", "low")
                or not isinstance(refs, list)
                or not refs
                or any(type(v) is not int or v not in valid[cid] for v in refs)
            ):
                raise ValueError
            decisions[cid] = {"priority": {"high": "高", "normal": "中", "low": "低"}[rank], "refs": refs}
        if set(decisions) != set(valid):
            raise ValueError
        nxt = answer.get("next")
        return (
            decisions,
            nxt if type(nxt) is int and 0 <= nxt < min(8, len(frontier)) else None,
            "本机模型已完成批量排序",
        )

    return _with_verified_model(rank, lambda reason: ({}, None, reason))

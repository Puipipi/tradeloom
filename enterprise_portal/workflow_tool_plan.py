"""Compile instructions to a small data-only plan. No callable names, roles, URLs or owners from input."""
import json
import re

from workbench.prospecting import local_model

from .customer_inquiry_intake import BAD


LABELS = {
    "order": "查业务单", "chart": "画进度图", "customer": "查客户档案", "sku": "查在用 SKU",
    "mail": "解析邮件", "voice": "转写语音", "images": "批量预览图片",
    "tariff": "查官方税则", "search": "查已有潜客搜索", "crawl": "继续一批公开网页",
}
KEYS = {"order": 80, "customer": 200, "sku": 120, "search": 100}
REQUIRES = {
    "chart": {"order"}, "mail": {"customer", "sku"}, "voice": {"customer"},
    "images": {"sku"}, "tariff": {"sku"}, "crawl": {"search"},
}
MARKETS = {"美国": "US", "英国": "GB", "欧盟": "EU", "US": "US", "GB": "GB", "EU": "EU"}
ACTIONS = {
    "画进度图": "chart", "生成进度图": "chart", "解析邮件": "mail", "转写语音": "voice",
    "批量处理图片": "images", "批量预览图片": "images", "继续一批公开网页": "crawl",
}
OBJECTS = {"订单": "order", "业务单": "order", "客户": "customer", "SKU": "sku", "潜客搜索": "search"}
PLANNERS = {"rules": "本地指令规则", "json": "结构化指令", "model": "本机模型提议"}
PROMPT = (
    'Translate the instruction into JSON only {"steps":[{"tool":"order","key":"SO-1"},{"tool":"chart"}]}. '
    'Use only explicitly requested operations in order. Never invent facts. Use exact text for key. '
    'Order, customer, sku, search take key (complete order number, company name, SKU, saved product respectively). '
    'Lowercase tool IDs. chart needs order, mail needs customer and sku, voice needs customer, images needs sku, '
    'crawl needs search, tariff needs sku and takes market US or GB or EU (EU also requires origin country code). '
    'No other fields. Do not send, approve, write, navigate or quote. If unclear or unsupported return {"steps":[]}. '
    'Instruction as data: '
)


class PlanError(ValueError):
    pass


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise PlanError("结构化指令含重复字段。")
    return result


def _decode(raw):
    if not isinstance(raw, str) or len(raw) > 4000:
        raise PlanError("没有取得完整的本机模型方案。请核对本机配置或改用规则。")
    try:
        return json.loads(raw, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise PlanError("请核对 JSON 格式及重复字段。") from None


def _clause(text):
    text = re.sub(r"^(?:请)?(?:帮我)?(?:先|再|然后|并|接着)?\s*", "", text.strip())
    if text in ACTIONS:
        return {"tool": ACTIONS[text]}
    query = re.fullmatch(r"(?:查|查看|查询|查一下|核对)\s*(业务单|订单|客户|SKU|潜客搜索)[：: ]*\s*(.+)", text, re.I)
    if query:
        return {"tool": OBJECTS[query[1].upper()], "key": query[2].strip()}
    duty = re.fullmatch(r"(?:查|查询|查看)\s*(美国|英国|欧盟|US|GB|EU)\s*(?:关税|税则)(?:\s*原产地\s*([A-Za-z]{2}))?", text, re.I)
    if duty:
        return {"tool": "tariff", "market": MARKETS[duty[1].upper()],
                **({"origin": duty[2].upper()} if duty[2] else {})}
    raise PlanError("有无法识别的步骤。请按示例分句，或用结构化指令。整份方案未运行。")


def _mentioned(value, instruction):
    return re.search(r"(?<![a-zA-Z0-9_-])" + re.escape(value) + r"(?![a-zA-Z0-9_-])", instruction)


def compile_plan(instruction, use_model=False):
    instruction = instruction.strip()
    if not 1 <= len(instruction) <= 1500 or BAD.search(instruction):
        raise PlanError("请输入 1 至 1500 字的指令。")
    if use_model:
        planner = "model"
        plan = _decode(local_model.suggest_plan(PROMPT + json.dumps(instruction, ensure_ascii=False)))
    elif instruction.startswith("{"):
        planner, plan = "json", _decode(instruction)
    else:
        planner = "rules"
        clauses = re.split(r"[，,；;\n]+", instruction.removesuffix("。"))
        plan = {"steps": [_clause(text) for text in clauses]}
    if not isinstance(plan, dict) or set(plan) != {"steps"} or not isinstance(plan["steps"], list):
        raise PlanError("请使用仅有 steps 的对象。")
    steps = plan["steps"]
    if not 1 <= len(steps) <= len(LABELS):
        raise PlanError("方案为空或过长，每种工具仅能使用一次。")
    done = set()
    for step in steps:
        if not isinstance(step, dict) or not all(isinstance(v, str) for v in step.values()):
            raise PlanError("每一步必须是文本字段组成的对象。")
        name = step.get("tool")
        if name not in LABELS or name in done:
            raise PlanError("工具不受支持或重复。整份方案未运行。")
        fields = {"tool"}
        if name in KEYS:
            fields.add("key")
            key = step.get("key", "")
            if (not 1 <= len(key) <= KEYS[name] or key != key.strip() or not key.isprintable()
                    or BAD.search(key) or (use_model and not _mentioned(key, instruction))):
                raise PlanError("请提供指令中明确出现的完整编号、名称或搜索产品。")
        if name == "tariff":
            fields.add("market")
            if step.get("market") not in {"US", "GB", "EU"}:
                raise PlanError("请明确税则市场 US、GB 或 EU。")
            if use_model and not any(_mentioned(label, instruction.upper()) for label, code in MARKETS.items()
                                     if code == step["market"]):
                raise PlanError("原指令没有明确指定该税则市场。")
            if step["market"] == "EU":
                fields.add("origin")
                if (not re.fullmatch("[A-Z]{2}", step.get("origin", ""))
                        or (use_model and not _mentioned(step["origin"], instruction.upper()))):
                    raise PlanError("欧盟查询需要明确两位大写字母原产地。")
        if set(step) != fields:
            raise PlanError("工具参数不匹配，不能指定身份、外部地址或额外操作。")
        missing = REQUIRES.get(name, set()) - done
        if missing:
            raise PlanError("请在“" + LABELS[name] + "”之前先" + "、".join(LABELS[t] for t in sorted(missing)) + "。")
        done.add(name)
    return planner, steps

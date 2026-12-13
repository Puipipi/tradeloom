"""Request-scoped, conservative assessment of one explicitly pasted owner inquiry excerpt."""
from decimal import Decimal
import re


MAX_EXCERPT_CHARS = 12000
MAX_EXCERPT_LINES = 200
MAX_SPEAKER_LENGTH = 60
MAX_TOPIC_LENGTH = 120

_LINE = re.compile(r"^\s*(?P<speaker>[^:：\r\n]{1,60})\s*[:：]\s*(?P<body>.*\S)\s*$")
_AMOUNT = re.compile(r"(?<![\d.,])([0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?|[0-9]+(?:\.[0-9]+)?)\s*(米|码|件|个|卷|条|m)(?![A-Za-z])", re.I)
_MOQ = re.compile(r"最低起订(?:量)?|最[低小]订购量|最低采购量|起订量|起订|MOQ", re.I)
_QUESTION = re.compile(r"[?？]|能否|是否|可否|能不能|多少|什么|几(?:米|天|号)|对吗|吗")
_TENTATIVE = re.compile(r"大约|可能|预计|大概|左右|如果|假如|考虑|假设|听说|据说|好像|不确定|待确认|以上|以下|至|[~～]|未确认|还没定|暂未|未必|待定|我猜|估计|建议|要不|也许|应该|不需要|不用|无需|不是")
_PRICE = re.compile(r"多少钱|单价|价格|报价|怎么卖|几块|每米")
_USE = re.compile(r"用于|用在|用来|应用在|礼盒包装|包装用|制服|礼服")
_PROBLEM = re.compile(r"色差|褪色|掉色|开裂|起毛|断裂|发硬|缩水|不耐洗|不牢|掉线|脱胶|漏色|变形|易断")
_SPEC = re.compile(r"色号|颜色|宽度|宽\s*\d|材质|面料|规格|克重|厚度|PANTONE", re.I)
_WINDOW = re.compile(r"\d{1,2}月\d{1,2}[日号]|周[一二三四五六日天]|星期[一二三四五六日天]|明天|后天|\d+天[内后]|本周|下周|月底|月初|周末|\d{4}-\d{2}-\d{2}")
_DEFER = re.compile(r"(?:再|方便|可以|届时|请|待|希望|到时|才)?\s*(?:联系|回访|跟进|找我|沟通|再谈)")
_STOCK_REJECT = re.compile(r"现货.{0,12}(?:不接受|不能用|不适用|不考虑|不行|不要|不合适|用不了)|(?:不接受|不要|不能用|不考虑|排除).{0,8}现货|只(?:接受|能用|要).{0,8}定制")
_STOCK_ACCEPT = re.compile(r"现货.{0,8}(?:也可以|也行|接受|能用|可以用)|(?:接受|改成|可以用)现货")
_PIVOT = re.compile(r"另一(?:款|单|种|个项目)|换个(?:项目|话题)|改说|另一个(?:产品|订单|款)")
_ITEM = re.compile(r"(?:红|蓝|黄|白|黑|绿|紫|粉|橙)(?:色)?(?:丝带|彩带|缎带|织带|布料|面料)|[A-Z]款", re.I)
_REFERENCE = re.compile(r"(?<![A-Za-z0-9_-])(?:SKU|SO)[-_][A-Z0-9]+(?:[-_][A-Z0-9]+)*(?![A-Za-z0-9_-])", re.I)
_BUYER_COMPLETED = re.compile(r"(?:已经|已|刚)(?:发送|发给|发了|寄出|提交|提供|确认|转给|交给)|(?:色号|规格|样品|样布)(?:已经|已|刚)(?:给|发|寄|确认)")
_BUYER_COMMITMENT = re.compile(r"评审|会提交|会提供|我(?:们)?会.{0,12}(?:发|寄|给|确认)|我(?:们)?(?:明天|下周|周[一二三四五六日])|(?:确认|同意)打样|先打样")
_SELLER_TERM = re.compile(r"我们可以|支持|可提供|无法提供|做不了|不能做|不支持|不能提供|可做")
_SELLER_COMPLETED = re.compile(r"已(?:经)?(?:给您|给你|把|将)?(?:发|寄|提交|确认)|(?:样品|样布|报价)(?:已寄|已发|已提交)")
_SELLER_SUGGESTION = re.compile(r"建议|要不|可以先|是否先|可以.{0,8}打样|给您寄|给你寄|先寄|先给")
_BUYER_LABELS = frozenset({"买家", "买方", "客户", "采购方", "buyer"})
_SELLER_LABELS = frozenset({"卖家", "卖方", "销售", "seller"})
_UNCONFIRMED_DEFER = re.compile(r"不要|别|不再|如果|假如|若|要是")
_STATUS_LABELS = {"unknown": "待确认", "partial": "部分已知", "documented": "有依据",
                  "conflict": "条件不符", "proposed": "仅卖方提议", "committed": "买方已约定",
                  "completed": "买方已行动"}


class InquiryAnalysisError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _selection_text(value, limit):
    return isinstance(value, str) and bool(value.strip()) and len(value.strip()) <= limit and not any(
        ord(char) < 32 for char in value if char not in "\t\r\n"
    )


def _cite(line, quote):
    return {"line": line, "quote": quote}


def analyze_owner_inquiry_excerpt(excerpt, buyer_label, seller_label, topic):
    """Return a non-persistent preview for one exact buyer/seller/topic selection."""
    if (not isinstance(excerpt, str) or not excerpt.strip() or len(excerpt) > MAX_EXCERPT_CHARS
            or any(ord(char) < 32 and char not in "\t\r\n" for char in excerpt)):
        raise InquiryAnalysisError("invalid_inquiry_excerpt")
    lines = excerpt.splitlines()
    if not lines or len(lines) > MAX_EXCERPT_LINES:
        raise InquiryAnalysisError("invalid_inquiry_excerpt")
    if (not _selection_text(buyer_label, MAX_SPEAKER_LENGTH)
            or not _selection_text(seller_label, MAX_SPEAKER_LENGTH)
            or buyer_label.strip().casefold() == seller_label.strip().casefold()
            or buyer_label.strip().casefold() in _SELLER_LABELS
            or seller_label.strip().casefold() in _BUYER_LABELS
            or not _selection_text(topic, MAX_TOPIC_LENGTH)):
        raise InquiryAnalysisError("invalid_inquiry_selection")

    buyer = buyer_label.strip()
    seller = seller_label.strip()
    topic_folded = topic.strip().casefold()
    buyer_lines, seller_lines = [], []
    active = False
    for number, raw in enumerate(lines, 1):
        match = _LINE.fullmatch(raw)
        if not match:
            active = False
            continue
        speaker = match.group("speaker").strip()
        body = match.group("body").strip()
        role = "buyer" if speaker.casefold() == buyer.casefold() else "seller" if speaker.casefold() == seller.casefold() else ""
        if not role:
            active = False
            continue
        body_folded = body.casefold()
        reference_values = _REFERENCE.findall(body)
        references = {item.casefold() for item in reference_values}
        named_items = {item.casefold() for item in _ITEM.findall(body)}
        topic_reference = _REFERENCE.fullmatch(topic.strip())
        topic_here = (topic_folded in references) if topic_reference else topic_folded in body_folded
        ambiguous_references = len(references) > 1
        if _PIVOT.search(body) and not topic_here:
            active = False
        elif ambiguous_references:
            active = False
        elif topic_here:
            active = True
        elif references or named_items:
            active = False
        if active:
            selected = {"line": number, "role": role, "speaker": speaker,
                        "body": body}
            (buyer_lines if role == "buyer" else seller_lines).append(selected)

    if not buyer_lines or not seller_lines:
        raise InquiryAnalysisError("inquiry_buyer_seller_topic_required")

    project, fit, progress = [], [], []
    buyer_quantities, seller_minima = [], []
    stock_rejected = False
    buyer_custom = False
    contact_citations = []

    def add(target, kind, label, line):
        target.append({"kind": kind, "label": label,
                       "citation": _cite(line["line"], line["body"])})

    for line in buyer_lines:
        text = line["body"]
        question = bool(_QUESTION.search(text))
        tentative = bool(_TENTATIVE.search(text))
        if _PRICE.search(text):
            add(project, "price_question", "询价", line)
        if _USE.search(text):
            add(project, "use", "项目用途", line)
        if _PROBLEM.search(text) and not re.search(r"没有色差|不掉色|不褪色", text):
            add(project, "problem", "待解决的问题", line)
        if _SPEC.search(text):
            add(project, "spec", "规格要求", line)
        if "定制" in text and not (question or tentative) and not re.search(r"不(?:要|做|需)定制", text):
            buyer_custom = True
            add(project, "custom", "定制要求", line)
        amount_matches = list(_AMOUNT.finditer(text))
        amount = amount_matches[0] if len(amount_matches) == 1 else None
        if amount and not (question or tentative or _MOQ.search(text)
                           or re.search(r"不(?:是|要|需|接受|采购|订|做)|上次|上批|每米|单价", text)):
            unit = "米" if amount[2].casefold() == "m" else amount[2]
            buyer_quantities.append((Decimal(amount[1].replace(",", "")), unit, line))
            add(project, "quantity", "买方数量", line)
        if _WINDOW.search(text) and re.search(r"样|评审|确认|前到|前交|前给|需要|审核|开会", text):
            add(project, "deadline", "时间要求", line)
        if _STOCK_REJECT.search(text) and not _STOCK_ACCEPT.search(text) and not (question or tentative):
            stock_rejected = True
            add(project, "alternative_excluded", "现货替代受限", line)
        if _BUYER_COMPLETED.search(text) and not tentative and not question:
            add(progress, "buyer_completed", "买方已完成的步骤", line)
        elif _BUYER_COMMITMENT.search(text) and not tentative and not question:
            add(progress, "buyer_commitment", "买方约定的步骤", line)
        if (_DEFER.search(text) and _WINDOW.search(text)
                and not _UNCONFIRMED_DEFER.search(text)):
            add(progress, "contact_window", "买方给出的联系时间", line)
            contact_citations.append(line)

    for line in seller_lines:
        text = line["body"]
        line_question = bool(_QUESTION.search(text))
        line_tentative = bool(_TENTATIVE.search(text))
        moq_terms = list(_MOQ.finditer(text))
        moq_amounts = []
        moq_clause = ""
        if len(moq_terms) == 1:
            term = moq_terms[0]
            separators = "，,。；;!?！？"
            left = max([text.rfind(char, 0, term.start()) for char in separators] + [-1]) + 1
            right_candidates = [text.find(char, term.end()) for char in separators if text.find(char, term.end()) >= 0]
            right = min(right_candidates) if right_candidates else len(text)
            moq_clause = text[left:right]
            clause_amounts = [match for match in _AMOUNT.finditer(text) if left <= match.start() < right]
            if len(clause_amounts) == 1:
                moq_amounts = clause_amounts
        amount = moq_amounts[0] if len(moq_amounts) == 1 else None
        moq_question = bool(_QUESTION.search(moq_clause))
        moq_tentative = bool(_TENTATIVE.search(moq_clause))
        if len(moq_terms) == 1 and amount and not (moq_question or moq_tentative) and not re.search(
                r"现货.{0,9}起订|样品.{0,9}起订|试单.{0,9}起订|不(?:需|用|是).{0,12}起订", moq_clause):
            unit = "米" if amount[2].casefold() == "m" else amount[2]
            seller_minima.append((Decimal(amount[1].replace(",", "")), unit, line))
            add(fit, "seller_moq", "卖方说明的起订量", line)
        if _SELLER_TERM.search(text) and not (line_question or line_tentative):
            add(fit, "seller_term", "卖方说明的条件", line)
        if _SELLER_COMPLETED.search(text) and not (line_question or line_tentative):
            add(progress, "seller_completed", "卖方已完成的步骤", line)
        elif _SELLER_SUGGESTION.search(text):
            add(progress, "seller_suggestion", "卖方提出的步骤", line)

    distinct_buyer_quantities = {(amount, unit) for amount, unit, _ in buyer_quantities}
    distinct_seller_minima = {(amount, unit) for amount, unit, _ in seller_minima}
    incompatible = (len(distinct_buyer_quantities) == 1 and len(distinct_seller_minima) == 1
                    and buyer_quantities[0][1] == seller_minima[0][1]
                    and buyer_quantities[0][0] < seller_minima[0][0])
    completed = [item for item in progress if item["kind"] == "buyer_completed"]
    committed = [item for item in progress if item["kind"] == "buyer_commitment"]
    seller_proposed = [item for item in progress if item["kind"] == "seller_suggestion"]
    buyer_deadline = [item for item in project if item["kind"] == "deadline"]
    buyer_use = [item for item in project if item["kind"] == "use"]
    buyer_problem = [item for item in project if item["kind"] == "problem"]
    buyer_price = [item for item in project if item["kind"] == "price_question"]
    buyer_sample_question = [item for item in project
                             if "样" in item["citation"]["quote"] and _QUESTION.search(item["citation"]["quote"])]
    stop_quote = incompatible and buyer_custom and stock_rejected
    ready = (buyer_use and buyer_problem and (committed or buyer_deadline)
             or completed and (buyer_deadline or buyer_sample_question))

    if stop_quote:
        buyer_custom_citations = [item["citation"] for item in project if item["kind"] == "custom"]
        stock_reject_citations = [item["citation"] for item in project if item["kind"] == "alternative_excluded"]
        action = {"kind": "stop_quote", "label": "停止本次定制报价", "reason": "买方数量低于卖方明确的起订量，且买方已排除现货替代。",
                  "next_step": "请人工复核数量与替代条件，再决定是否停止本次报价。",
                  "citations": [_cite(buyer_quantities[0][2]["line"], buyer_quantities[0][2]["body"]),
                                _cite(seller_minima[0][2]["line"], seller_minima[0][2]["body"]),
                                *buyer_custom_citations, *stock_reject_citations]}
    elif contact_citations:
        action = {"kind": "defer", "label": "按买方窗口安排后续联系", "reason": "买方明确提出后续联系时间。",
                  "next_step": "请人工确认该联系窗口后再安排提醒。",
                  "citations": [_cite(contact_citations[-1]["line"], contact_citations[-1]["body"])]}
    elif ready and not incompatible:
        buyer_specs = [item for item in project if item["kind"] == "spec"]
        citations = [item["citation"] for item in
                     buyer_use + buyer_problem + buyer_deadline + buyer_sample_question + buyer_specs + committed + completed]
        action = {"kind": "quote_sample", "label": "准备本次报价或打样方案", "reason": "买方需求与时间安排已有具体依据。",
                  "next_step": "请人工核对本次用途、规格和买方安排，再准备报价或打样方案。",
                  "citations": citations}
    else:
        question = ("请补充本次预计采购数量。" if not buyer_quantities else
                    "请补充本次项目用途。" if not buyer_use else
                    "请补充希望收到报价或样品的时间。")
        if buyer_price:
            question = "请回复已核实的单价；价格尚未核实时先说明正在核价。"
        if incompatible:
            question = "请确认是否考虑现货替代方案。"
        action_citation = (buyer_price[0]["citation"] if buyer_price else
                           _cite(buyer_lines[0]["line"], buyer_lines[0]["body"]))
        action = {"kind": "clarify", "label": "先澄清本次询问", "reason": "现有摘录不足以支持确定的报价或打样安排。",
                  "next_step": question, "citations": [action_citation]}

    project_unknowns = [label for present, label in (
        (buyer_use, "买方用途"), (buyer_problem, "待解决的问题"),
        (buyer_quantities, "买方采购数量"), ([item for item in project if item["kind"] == "spec"], "具体规格"),
        (buyer_deadline, "时间安排"),
    ) if not present]
    fit_unknowns = []
    if not seller_minima:
        fit_unknowns.append("卖方适用于本次需求的起订量")
    if not any(item["kind"] == "seller_term" for item in fit):
        fit_unknowns.append("卖方规格适配与打样交付能力")
    if incompatible:
        fit_status = "conflict"
    elif fit and not fit_unknowns:
        fit_status = "documented"
    elif fit:
        fit_status = "partial"
    else:
        fit_status = "unknown"
    buyer_progress = completed or committed or contact_citations
    progress_status = ("completed" if completed else "committed" if committed or contact_citations
                       else "proposed" if seller_proposed
                       else "partial" if any(item["kind"] == "seller_completed" for item in progress)
                       else "unknown")
    return {
        "topic": topic.strip(),
        "axes": {
            "project": {"status": "partial" if project_unknowns else "documented", "findings": project,
                        "status_label": _STATUS_LABELS["partial" if project_unknowns else "documented"],
                        "unknowns": project_unknowns},
            "fit": {"status": fit_status, "status_label": _STATUS_LABELS[fit_status],
                    "findings": fit, "unknowns": fit_unknowns},
            "progress": {"status": progress_status, "status_label": _STATUS_LABELS[progress_status],
                         "findings": progress,
                         "unknowns": [] if buyer_progress else ["买方下一步安排"]},
        },
        "action": action,
        "review_note": "这是对本次手动贴入摘录的辅助预览；引文按摘录行号标注。请独立核对原文，不会保存摘录或创建报价、提醒。",
    }

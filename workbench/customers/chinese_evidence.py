"""Literal Chinese conversation cues. Every candidate keeps its literal clause and attribution."""
from collections import deque
import hashlib
import re


VERSION = 2
LABELS = {
    "information_format": "所需资料格式", "option_rejection": "明确排除的选项", "trade_off": "本次可接受的让步", "red_line": "明确提出的限制",
    "negotiation": "议价或报价方式", "shortlist": "请卖方筛选或比较",
    "purchase_evidence": "购买前要求的证明", "decision_authority": "转述意见或决策权限",
    "question": "待答问题", "repeated_question": "再次提出的问题", "options": "前文提供的备选方案",
    "selection": "对方案的选择", "product_feedback": "产品反馈", "service_feedback": "服务或交付反馈",
}
STAFF = {"销售", "销售员", "卖家", "卖方", "客服", "业务员", "我方", "sales", "seller", "staff"}
BUYERS = {"客户", "采购", "采购员", "买家", "买方", "顾客", "customer", "buyer"}
PREFIX = re.compile(r"^\s*(?:\[?\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?\]?\s*)?(?P<speaker>[^：:\n]{1,60})[：:]\s*")
DELIMITER = re.compile(r"[，,。；;！!？?\n]|(?<!不)但(?:是)?|不过|然而")


def _clauses(line, offset):
    for gap in DELIMITER.finditer(line, offset):
        if gap.start() > offset:
            yield offset, line[offset:gap.start()]
        offset = gap.end()
    if offset < len(line):
        yield offset, line[offset:]

FUTURE = re.compile(r"下(?:一)?次|以后|今后|往后|未来|后续(?:订单|采购)|之后每|每次|一直|一律")
CURRENT = re.compile(r"这(?:一)?单|这次|本(?:次|单)|本批|这批|此次|仅(?:限)?本|这回")
CONCESSION = re.compile(r"(?:可(?:晚|延|推迟|放宽)|可以|能接受|可接受|也行|没关系|无所谓|能等|能让|可商量|不介意|最多能|允许)")
LIMIT = re.compile(r"别(?:给我|给我们)?|不能|不接受|不允许|绝不|底线|必须|不可|不能超过|不要|不许|一定要")
NEGOTIATION = re.compile(r"含(?:税|运)|到岸价|到门价|落地价|到手价|包邮价|阶梯(?:价|报价)|打包价|总价|实价|底价|一口价|折扣|还价|砍价|议价|报(?:个|一口|最终|净|实|含|总)|便宜(?:点|些|一点)|价格.{0,8}(?:能谈|空间|让)|分项报|拆开报")
SHORTLIST = re.compile(r"(?:帮(?:我|我们)?|你(?:们)?(?:按|来|帮)?|请|麻烦).{0,60}(?:挑|筛|选出|推荐|对比|比较)|(?:挑|筛|选出|推荐|对比|比较).{0,16}[一二两三四五六七八九十\d]+(?:款|种|个)")
QUANTITY = re.compile(r"([零一二两三四五六七八九十百\d]+)\s*(款|种|个|件|套)")
CRITERIA = re.compile(r"(?:按(?:照)?|根据|依(?:照)?|从)\s*(.{1,35}?)(?:来|去|给我|帮我|挑|选|筛|推荐|比较|对比)")
DOCUMENT = re.compile(r"检测报告|测试报告|质检报告|认证(?:书|报告)?|色卡|色牢度(?:报告|检测|数据)?|样品|样布|实拍(?:图|照)?|水洗(?:报告|测试|数据)|成分(?:表|报告)|测试数据|证书|证明|小样|样卡")
PROOF_GATE = re.compile(r"先(?:给|发|看|出|要|提供|验|寄|确认|拿|收到|等)|之前|再下单|才能|才会|才下单|才决定|才确认|拿到|看到|看过|确认后|验证|提供|发(?:个|份|我|给)|给我看")
AUTHORITY = re.compile(r"(?P<person>(?:我们的?|我方|他们的?|对方的?)?(?:终端客户|最终客户|老板|经理|领导|设计师|负责人|采购总监|客户方|客户))\s*(?:那边)?\s*(?P<verb>说|要求|决定|定夺|定|拍板|审批|确认|做主|同意|签字|点头)")
DECISION = re.compile(r"(?:我(?:只|仅)(?:管|负责)|我(?:们)?(?:还没决定|做不了主|不能拍板)|不是我(?:定|决定))")
TOPICS = {
 "交期":r"交期|货期|交货|到货|到港|几号到|什么时候到|发货|几天能到", "报价":r"报价|价格|到门价|到岸价|多少钱|单价|含税|含运|落地价",
 "材质":r"面料|材质|成分", "证据":r"报告|认证|证书|证明", "样品":r"样品|打样|样布|样卡", "起订量":r"起订量|起订|MOQ",
}
ASK = re.compile(r"吗|么|多少|几[号天款时]|哪(?:天|个|种|款|里|时)|何时|什么时候|能否|是否|有没有|能不能|还没(?:说|回复|答)|再问|问下")
ANSWER = re.compile(r"\d|[一二三四五六七八九十两]+[天月日号周元]|可以|有的|已经|已发|附上|没有|是的")
DEFER = re.compile(r"晚点|稍后|再问|再查|查一下|问一下|待定|不清楚|不确定|还没|确认后|回头")
OPTIONS = re.compile(r"(?<![A-Za-z0-9])([A-F])(?=[款型方案、,，。；;！!？?.．:：)）\s或和/／快慢贵便可耐]|$)", re.I)
SELECT = re.compile(r"(?:就(?:按|选|要|用|定)|选定|选择|先按|按(?:方案)?|选(?:方案)?)\s*(?:方案\s*)?([A-F])(?=[^A-Za-z0-9]|$)|^\s*([A-F])\s*(?:吧|款吧|打样)", re.I)
PRODUCT = re.compile(r"品质|质量|产品|面料|手感|色差|做工|掉色|缩水|耐洗|布料|货不错")
SERVICE = re.compile(r"售后|服务|交付|交期|物流|响应|回复|沟通|送货|到货|交货|发货|延误|迟到|晚到")
POS = re.compile(r"不错|优秀|很好|挺好|满意|及时|准时|很快|到位|很棒|好评|喜欢|没问题|很耐洗|很舒服")
NEG = re.compile(r"不(?:太)?好|不满意|差评|太慢|很慢|慢了|晚了|太晚|延误|迟到|晚到|有色差|掉色|缩水|不行|糟|太差|拖了|拖延")
ORDER_TOKEN = re.compile(r"(?<![A-Za-z0-9_-])(?:SO[-_][A-Za-z0-9_-]+)(?![A-Za-z0-9_-])", re.I)


def _scope(clause, fallback):
    if FUTURE.search(clause):
        return "future"
    if CURRENT.search(clause):
        return "order_only"
    return fallback


def _key(source, line, start, end, category, version=None):
    generation = VERSION if version is None else version
    return hashlib.sha256(f"{generation}/{source}/{line}/{start}/{end}/{category}".encode()).hexdigest()[:24]


def _order_mentions(text, order_refs):
    explicit = {m.group().upper() for m in ORDER_TOKEN.finditer(text)}
    for key in order_refs:
        if not key.startswith(("SO-", "SO_")) and key in text.upper():
            if re.search(r"(?<![A-Za-z0-9_-])"+re.escape(key)+r"(?![A-Za-z0-9_-])", text, re.I):
                explicit.add(key)
    return explicit


def _quantity(text):
    match = QUANTITY.search(text)
    return match[0] if match else ""


def _legacy(source, lines, contacts, orders):
    """Yield chronological marks; lookback is limited to a speaker's recent turns."""
    questions = {}
    offers = deque(maxlen=12)
    last_opinion = {}
    limits = {}
    previous_turn = None
    for number, line in enumerate(lines, 1):
        if number % 60 == 0:
            questions = {k:v for k,v in questions.items() if number-v["line"] <= 60}
        prefix = PREFIX.match(line)
        speaker = prefix["speaker"].strip() if prefix else ""
        known = contacts.get(speaker.casefold(), [])
        role = ("staff" if speaker.casefold() in STAFF or re.match(r"^(?:销售|客服|业务员)(?:小|[-_·(（])",speaker) else
                "buyer" if known or speaker.casefold() in BUYERS else "other")
        contact = known[0] if len(known) == 1 and role == "buyer" else ""
        body = line[prefix.end() if prefix else 0:]
        line_orders = _order_mentions(body, orders)
        fallback = "order_only" if line_orders else "utterance"
        all_codes = list(dict.fromkeys(m[1].upper() for m in OPTIONS.finditer(body)))
        combined_offer = None
        if role == "staff" and len(all_codes) >= 2 and len(body.strip()) <= 256:
            base = len(line)-len(body)+len(body)-len(body.lstrip())
            end_of_menu = base+len(body.strip().rstrip("。；;！!？?"))
            combined_offer = {"source_id":source,"line":number,"start":base,"end":end_of_menu,
                              "quote":line[base:end_of_menu],"speaker":speaker}
            menu_ref = next(iter(line_orders)) if len(line_orders)==1 else ""
            offers.append((number,set(all_codes),combined_offer,menu_ref,previous_turn))

        reported_subject = ""
        prior_end = 0
        for position, raw in _clauses(line, prefix.end() if prefix else 0):
            # Match in short bounded windows. Adjacent windows overlap for cues
            # crossing a boundary, while the source offsets retain the exact passage.
            ranges = range(0, len(raw), 224) if len(raw) > 256 else (0,)
            for step in ranges:
                segment = raw[step:step+256]
                text = segment.strip()
                if not text:
                    continue
                start = position+step+len(segment)-len(segment.lstrip())
                end = start+len(text)
                evidence = {"source_id":source, "line":number, "start":start, "end":end, "quote":text, "speaker":speaker}
                local_orders = _order_mentions(text, orders)
                refs = local_orders or line_orders
                if FUTURE.search(text) and not local_orders:
                    refs = set()
                ref = next(iter(refs)) if len(refs) == 1 else ""
                linked_orders = orders.get(ref, [])
                order = linked_orders[0] if len(linked_orders) == 1 else ""
                scope = _scope(text, fallback)
                if FUTURE.fullmatch(text) or CURRENT.fullmatch(text):
                    fallback = scope
                group = f"{source}:{number}"
                def mark(category, details=None, related=(), uncertainty="", maker=""):
                    problems = [uncertainty] if uncertainty else []
                    if not speaker or role == "other" or (role == "buyer" and not contact):
                        problems.append("发言人或联系人归属待核对")
                    if len(refs) > 1 or ref and not order:
                        problems.append("订单归属待核对")
                    return {"id":_key(source,number,start,end,category), "category":category, "meaning":LABELS[category],
                            "scope":scope, "speaker":speaker, "role":role, "contact_id":contact,
                            "order_id":order, "order_reference":ref, "decision_maker":maker, "group_id":group,
                            "related":list(related), "evidence":evidence, "details":details or {},
                            "uncertainty":"；".join(problems)}
                if re.search(r"[。！？!?；;]",line[prior_end:start]):
                    reported_subject = ""
                prior_end = end
                question = bool(ASK.search(text)) or line[end:end+1] in {"?","？"}
                authority = AUTHORITY.search(text)
                maker = re.sub(r"^(?:我们的?|我方|他们的?|对方的?)","",authority["person"]) if authority else ""
                if authority:
                    reported_subject = maker if authority["verb"] in ("说","要求") else ""
                elif reported_subject and not re.match(r"(?:我|我们)(?!的)",text):
                    maker = reported_subject
                else:
                    reported_subject = ""
                attributed = bool(reported_subject)
                if role != "staff" and (authority or DECISION.search(text)):
                    yield mark("decision_authority", {"reported":attributed, "authority_status":"not_decided" if re.search(r"还没决定|不能拍板|做不了主",text) else "stated"}, maker=maker)
                prohibited = LIMIT.search(text)
                boundary = None
                if not question and role != "staff":
                    if prohibited:
                        boundary = "red_line"
                    elif CONCESSION.search(text) and not re.search(r"不(?:可|能)|未必|不一定",text):
                        boundary = "trade_off"
                if boundary:
                    topic = next((key for key, pattern in (
                        ("材质", r"面料|材质|布料|材料"), ("交期", r"晚|提早|迟|交期|交货|到货|发货"),
                        ("颜色", r"颜色|红色|蓝色|色差"), ("价格",r"价|便宜|折扣")) if re.search(pattern,text)), "")
                    limit_key = (speaker,maker,topic,ref,scope)
                    prior = limits.get(limit_key) if topic else None
                    competing = prior and prior[0] != boundary
                    yield mark(boundary, {"reported":attributed}, [prior[1]] if competing else (),
                               "同一事项的条件不同，需要核对适用范围" if competing else "", maker)
                    if topic:
                        limits[limit_key] = (boundary,evidence)
                if role != "staff" and re.search(r"(?:长表|一页|表格|对比图|图片另附|只发图片|清单|对比表|明细表|参数表|简表|长文|附件|Excel|PDF)", text, re.I) and re.search(r"发|要|给|按|用|另附|别|不要|只看",text):
                    yield mark("information_format", {"format":text}, maker=maker)
                if role != "staff" and NEGOTIATION.search(text):
                    yield mark("negotiation", {"reported":attributed}, maker=maker)
                if role != "staff" and SHORTLIST.search(text):
                    criterion = CRITERIA.search(text)
                    yield mark("shortlist", {"criteria":criterion[1] if criterion else "", "quantity":_quantity(text)}, maker=maker)
                if (role != "staff" and DOCUMENT.search(text) and PROOF_GATE.search(text) and
                        not re.search(r"不(?:需要|必|用|要求)|无需|免(?:于)?提供|不用先",text)):
                    yield mark("purchase_evidence", {"required":DOCUMENT.search(text)[0]}, maker=maker)
                topics = [key for key, pattern in TOPICS.items() if re.search(pattern,text,re.I)]
                if role == "staff" and not topics and re.search(r"(?:[￥¥$]\s*\d|\d+(?:\.\d+)?\s*(?:元|美金|美元|人民币))",text):
                    topics = ["报价"]
                if topics and role == "staff" and ANSWER.search(text) and not (ASK.search(text) or DEFER.search(text)):
                    for key in topics:
                        compatible = [q for q in questions if q[1]==key and (not ref or not q[2] or q[2]==ref)
                                      and number-questions[q]["line"]<=60]
                        if len(compatible)==1:
                            questions.pop(compatible[0])
                        else:
                            named = [q for q in compatible if q[0] and q[0] in text]
                            if len(named)==1:
                                questions.pop(named[0])
                if topics and role != "staff" and (ASK.search(text) or line[end:end+1] in {"?","？"}):
                    for key in topics:
                        question_key = (speaker,key,ref)
                        last = questions.get(question_key)
                        again = last and last["line"] != number and number-last["line"] <= 60
                        if again:
                            yield mark("repeated_question", {"topic":key}, [last], "相同主题再次出现，答复情况仍需核对")
                        elif key == topics[0]:
                            yield mark("question", {"topic":key})
                        questions[question_key] = evidence
                        if again:
                            break
                codes = list(dict.fromkeys(m[1].upper() for m in OPTIONS.finditer(text)))
                if combined_offer:
                    item = mark("options", {"choices":all_codes})
                    item["evidence"] = combined_offer
                    item["id"] = _key(source,number,combined_offer["start"],combined_offer["end"],"options")
                    yield item
                    combined_offer = None
                elif role == "staff" and len(codes)>=2 and not any(o[0] == number for o in offers):
                    offers.append((number,set(codes),evidence,ref,previous_turn))
                    yield mark("options", {"choices":codes})
                declined = re.search(r"(?:不选|不要|排除|放弃)\s*([A-F])|([A-F])\s*(?:不行|不合适|不要)",text,re.I)
                if declined and role != "staff":
                    yield mark("option_rejection", {"choice":(declined[1] or declined[2]).upper()})
                hypothetical = re.search(r"(?:如果|假如|假设|要是|能否|能不能|是否|要不要|不妨|考虑)|[吗呢]$", text)
                selection = SELECT.search(text)
                if selection and role != "staff" and not declined and not hypothetical and line[end:end+1] not in {"?","？"}:
                    code = (selection[1] or selection[2]).upper()
                    matches = [item for item in offers if number-item[0]<=10 and code in item[1] and
                               not (ref and item[3] and item[3] != ref) and
                               (not item[4] or not speaker or item[4]==speaker)]
                    if len(matches)==1 and not ref and matches[0][3]:
                        ref = matches[0][3]
                        linked_orders = orders.get(ref, [])
                        order = linked_orders[0] if len(linked_orders)==1 else ""
                        scope = _scope(text,"order_only")
                    yield mark("selection", {"choice":code,"action":"打样" if "打样" in text else "选择",
                                             "resolved":len(matches)==1}, [matches[0][2]] if len(matches)==1 else (),
                               "" if len(matches)==1 else "选项来源不明确，需核对前文")
                for category, pattern in (("product_feedback",PRODUCT),("service_feedback",SERVICE)):
                    if role == "staff" or not pattern.search(text) or question:
                        continue
                    neg = bool(NEG.search(text))
                    pos = bool(POS.search(NEG.sub(" ",text)))
                    if pos or neg:
                        sentiment = "mixed" if pos and neg else "positive" if pos else "negative"
                        opinion_key = (speaker,ref,category)
                        prior = last_opinion.get(opinion_key)
                        different = prior and prior[0] != sentiment
                        yield mark(category, {"sentiment":sentiment}, [prior[1]] if different else (),
                                   "同一方面评价不同，需核对场景" if different else "")
                        last_opinion[opinion_key] = (sentiment,evidence)
        if role != "staff" and speaker:
            previous_turn = speaker


def extract(source, lines, contacts, orders):
    from . import profile_dimensions
    from itertools import groupby
    grouped = iter(groupby(_legacy(source, lines, contacts, orders), key=lambda m: m["evidence"]["line"]))
    group = next(grouped, None)
    for number, line in enumerate(lines, 1):
        choices = {}
        if group and group[0] == number:
            for mark in group[1]:
                e = mark["evidence"]
                if not mark["details"].get("reported") and any(m.start() < e["end"] and e["start"] < m.end() for m in profile_dimensions.QUOTES.finditer(line)):
                    continue
                if mark["category"] == "selection":
                    choices[number] = mark
                yield mark
            group = next(grouped, None)
        yield from profile_dimensions.marks(source, lines, contacts, orders, choices, number)

"""Assess one explicitly bounded inquiry, using only its participants and evidence."""
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal
import re

from django.db import transaction

from workbench.models import Customer, CustomerAction, CustomerContact, CustomerInquiryAssessment, Product
from .chinese_evidence import BUYERS, PREFIX, STAFF
from .profile import _task, excerpt
from .service import CustomerError, _hash, customer_family_ids, resolve_customer


REF = re.compile(r"(?<![A-Za-z0-9_-])(?:SKU|SO|[A-Z]{1,5})[-_][A-Z0-9]+(?:[-_][A-Z0-9]+)*(?![A-Za-z0-9_-])",re.I)
ITEM = re.compile(r"(?:红|蓝|黄|白|黑|绿|紫|粉|橙)(?:色)?(?:丝带|彩带|缎带|织带|布料|面料)|[A-Z]款")
PIVOT = re.compile(r"另一(?:款|单|种|个项目)|换个(?:项目|话题)|改说|另一个(?:产品|订单|款)")
DATE = re.compile(r"^\s*\[?(\d{4})[-/](\d{1,2})[-/](\d{1,2})")
NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
AMOUNT = re.compile(r"(?<![\d.,])("+NUMBER+r")\s*(米|码|件|个|卷|m(?![A-Za-z]))",re.I)
QUALIFIER = re.compile(r"大约|可能|预计|大概|左右|如果|假如|考虑|假设|听说|据说|好像|不确定|待确认|以上|以下|至|[~～]|\d[\d,.]*\s*[-–—]\s*\d")
QUESTION = re.compile(r"[?？]|能否|是否|可否|能不能|多少|什么|几(?:米|天|号)|对吗|吗")
REPORTED = re.compile(r"(?:别家|其他供应商|上一家|另一家|别的工厂|他们|听说|据说|客户说|买家说|对方说|老板说|你们说|您说|贵司说|按你们|按贵司)")
MOQ = re.compile(r"最低起订(?:量)?|最[低小]订购量|最低采购量|起订量|起订|MOQ",re.I)
MONEY = re.compile(r"多少钱|单价|价格|报价|怎么卖|几块|每米")
USE = re.compile(r"用(?:于|来|在|作|做)|应用在|拿来|做(?:礼盒|包装|吊牌|制服|礼服)|礼盒包装|包装用")
PROBLEM = re.compile(r"色差|褪色|掉色|开裂|起毛|断裂|发硬|缩水|不耐洗|不牢|掉线|脱胶|漏色|变形|不够牢|易断")
SPEC = re.compile(r"色号|颜色|宽度|宽\s*\d|材质|面料|规格|克重|厚度|PANTONE",re.I)
COLOR_VALUE = re.compile(r"PANTONE\s*[A-Z0-9][A-Z0-9-]*(?:\s+[CU]\b)?|色号\s*(?:是|为|[：:])?\s*[A-Z0-9][A-Z0-9-]*",re.I)
TIMING = re.compile(r"\d{1,2}月\d{1,2}[日号]|周[一二三四五六日天]|星期[一二三四五六日天]|明天|后天|\d+天[内后]|本周|下周|月底|月初|周末|\d{4}-\d{2}-\d{2}")
DEFER = re.compile(r"(?:再|方便|可以|届时|请|待|希望|到时|才)?\s*(?:联系|回访|跟进|找我|沟通|再谈)")
WINDOW = re.compile(r"(?:(?P<year>\d{4})年|(?P<relative>明年|今年))?\s*(?P<month>1[0-2]|[1-9]|十二|十一|十|[一二三四五六七八九])\s*月(?:\s*(?P<day>[0-3]?\d)[日号]|(?P<part>初|中旬|上旬|下旬|底))?")
STOCK_REJECT = re.compile(r"现货.{0,12}(?:不接受|不能用|不适用|不考虑|不行|不要|不合适|用不了)|(?:不接受|不要|不能用|不考虑|排除).{0,8}现货|只(?:接受|能用|要).{0,8}定制")
LABELS = {
    "price_question":"询价", "use":"项目用途", "problem":"待解决的问题", "quantity":"买方数量", "spec":"规格要求",
    "deadline":"时间要求", "custom":"定制要求", "shortlist":"下一季候选", "moq":"卖方说明的起订量",
    "catalog":"本地商品记录", "seller_term":"卖方说明的条件", "alternative_excluded":"现货替代受限",
    "seller_completed":"卖方已完成的步骤", "sample_question":"打样时间询问", "seller_suggestion":"卖方提出的步骤", "buyer_commitment":"买方约定的步骤", "buyer_completed":"买方已完成的步骤",
    "contact_window":"买方给出的联系时间", "inquiry":"买方本次询问"}
STATUS = {"unknown":"待确认","partial":"部分已知","documented":"有依据","conflict":"条件不符",
          "proposed":"仅卖方提议","committed":"买方已约定","completed":"买方已行动"}


def _selection(selection):
    if not isinstance(selection,dict) or set(selection)-{"start","end","buyer","staff","topic"}:
        raise CustomerError("invalid_inquiry_selection")
    start,end,buyer,staff = (selection.get(k) for k in ("start","end","buyer","staff"))
    topic = selection.get("topic","")
    if (type(start) is not int or type(end) is not int or not 1<=start<=end or end-start>=200 or
            not isinstance(staff,list) or len(staff)>8 or not isinstance(topic,str) or len(topic)>120 or
            any(not isinstance(v,str) or not v.strip() or len(v)>60 for v in [buyer,*staff])):
        raise CustomerError("invalid_inquiry_selection")
    buyer = buyer.strip()
    staff = sorted({s.strip() for s in staff})
    if buyer in staff or buyer.casefold() in STAFF or any(s.casefold() in BUYERS for s in staff):
        raise CustomerError("invalid_inquiry_participants")
    return {"start":start,"end":end,"buyer":buyer,"staff":staff,"topic":topic.strip()}


def _source_scope(customer_id,source_id,selection):
    sel = _selection(selection)
    rows = excerpt(customer_id,source_id,sel["start"],sel["end"])
    if CustomerContact.objects.filter(customer_id__in=customer_family_ids(customer_id),name__in=sel["staff"]).exists():
        raise CustomerError("invalid_inquiry_participants")
    topic = sel["topic"].casefold()
    active = not topic
    selected, refs_used = [], set()
    for row in rows:
        raw = row["text"]
        prefix = PREFIX.match(raw)
        if not prefix:
            active = False
            continue
        speaker = prefix["speaker"].strip()
        if speaker != sel["buyer"] and speaker not in sel["staff"]:
            active = False
            continue
        body = raw[prefix.end():]
        refs = {m[0].casefold() for m in REF.finditer(body)}
        named = {m[0].casefold() for m in ITEM.finditer(body)}
        if topic:
            if refs and REF.fullmatch(topic):
                active = topic in refs and len(refs)==1
            elif named and (ITEM.fullmatch(topic) or PIVOT.search(body)) and topic not in named:
                active = False
            elif PIVOT.search(body) and topic not in body.casefold():
                active = False
            elif topic in body.casefold():
                active = True
            elif refs:
                active = False
        elif speaker == sel["buyer"]:
            active = True
        elif PIVOT.search(body):
            active = False
        if not active:
            continue
        refs_used.update(refs)
        if not topic or ITEM.fullmatch(topic):
            refs_used.update(named)
        stamp = DATE.match(raw)
        try:
            event_date = date(*map(int,stamp.groups())).isoformat() if stamp else ""
        except ValueError:
            event_date = ""
        selected.append({**row,"speaker":speaker,"role":"buyer" if speaker==sel["buyer"] else "staff",
                         "date":event_date,"body":body,"body_start":prefix.end()})
    if not any(r["role"]=="buyer" for r in selected):
        raise CustomerError("inquiry_buyer_evidence_required")
    ids = [v for v in refs_used if REF.fullmatch(v)]
    unambiguous = (sum(v.startswith("so-") for v in ids)<=1 and sum(not v.startswith("so-") for v in ids)<=1
                   and len(refs_used-set(ids))<=1)
    if not unambiguous:
        raise CustomerError("inquiry_topic_selection_required")
    return sel,selected


def validate_selection(customer_id,source_id,selection):
    return _source_scope(customer_id,source_id,selection)[0]


def selected_lines(customer_id,source_id,selection):
    return [{k:r[k] for k in ("line","text","speaker","role","date")} for r in
            _source_scope(customer_id,source_id,selection)[1]]


def _axis(status,summary,findings,unknowns):
    return {"status":status,"status_label":STATUS[status],"summary":summary,"findings":findings,"unknowns":unknowns}


def _window(text,anchor):
    match = WINDOW.search(text)
    if not match:
        relative = re.search(r"明天|后天|下周[一二三四五六日天]|\d{1,2}天后",text)
        if not relative:
            return None
        literal = relative[0]
        if not anchor:
            return literal,""
        if literal.startswith("下周"):
            weekday = "一二三四五六日".find(literal[-1].replace("天","日"))
            delta = 7-anchor.weekday()+weekday
        elif literal in ("明天","后天"):
            delta = 1 if literal=="明天" else 2
        else:
            delta = int(literal[:-2])
        try:
            return literal,(anchor+timedelta(days=delta)).isoformat()
        except OverflowError:
            return literal,""
    month = match["month"]
    month = int(month) if month.isdigit() else "一 二 三 四 五 六 七 八 九 十 十一 十二".split().index(month)+1
    year = int(match["year"]) if match["year"] else None
    if not year and anchor:
        year = anchor.year + (1 if match["relative"]=="明年" or not match["relative"] and month<anchor.month else 0)
    if not year:
        return match[0].strip(),""
    last_day = monthrange(year,month)[1]
    first,last = {"初":(1,10),"上旬":(1,10),"中旬":(11,20),"下旬":(21,last_day),"底":(last_day-4,last_day)}.get(match["part"],(1,last_day))
    if match["day"]:
        first=last=int(match["day"])
    try:
        begin,end = date(year,month,first),date(year,month,last)
    except ValueError:
        return match[0].strip(),""
    return (begin.isoformat() if begin==end else f"{begin.isoformat()} 至 {end.isoformat()}"),begin.isoformat()


def _catalog(topic,chat_citation,specs):
    if not topic:
        return []
    products = list(Product.objects.filter(sku__iexact=topic)[:2])
    if len(products)!=1:
        return []
    product = products[0]
    revision = product.revisions.order_by("-version").first()
    snapshot = revision.snapshot if revision else {}
    facts=[]
    for key,label in (("material","材质"),("size","尺寸"),("color","颜色")):
        value = getattr(product,key)
        if not value or key in product.missing_fields:
            continue
        ref = {"sku":product.sku,"product_id":product.pk,"field":key,"value":value,
               "revision_id":revision.pk if revision and snapshot.get(key)==value else ""}
        comparisons = []
        for item in specs:
            text = item["value"]
            if str(value).casefold() in text.casefold() and not re.search(r"不要|不接受|不能用|不喜欢|不用",text):
                comparisons.append(("matched",item))
            elif not QUESTION.search(text) and re.search({"color":r"颜色|指定.{0,4}色|需要.{0,4}色|要.{0,3}色|色号",
                    "material":r"材质|面料|材料", "size":r"宽度|厚度|规格|尺寸"}[key],text):
                comparisons.append(("different",item))
        state = "different" if any(c[0]=="different" for c in comparisons) else "matched" if comparisons else "documented"
        verdict = {"matched":"与买方明示要求相符","different":"与买方表述不同，需核对定制可行性","documented":"尚无买方对应要求可核对"}[state]
        facts.append({"kind":"catalog","label":LABELS["catalog"],"value":f"{label}：{value}；{verdict}", "comparison":state,
                      "catalog_ref":ref,"citations":[chat_citation]+[c[1]["citations"][0] for c in comparisons[:1]]})
    return facts


def _analyze(source,sel,rows):
    project,fit,progress = [],[],[]
    amounts,minima = [],[]
    confirmed_exceptions = set()
    anchor = None
    window = None
    first_buyer = None
    stock_rejected = False
    def found(target,kind,value,cite):
        target.append({"kind":kind,"label":LABELS[kind],"value":value,"citations":[cite]})
    for row in rows:
        if row["date"]:
            anchor = date.fromisoformat(row["date"])
        for match in re.finditer(r"[^，。；！!？?\n]{1,400}(?:[？?])?",row["body"]):
            phrase = match[0].strip()
            if not phrase:
                continue
            # Return compact original quotations even when a free-form turn is long.
            # Very long prose remains available in the scoped excerpt for human review.
            start = row["body_start"]+match.start()+len(match[0])-len(match[0].lstrip())
            cite = {"source_id":source,"line":row["line"],"start":start,"end":start+len(phrase),
                    "speaker":row["speaker"],"quote":phrase}
            if row["role"]=="buyer" and first_buyer is None:
                first_buyer=cite
            question = bool(QUESTION.search(phrase))
            tentative = bool(QUALIFIER.search(phrase) or REPORTED.search(phrase) or
                             re.search(r'未确认|还没定|暂未|不一定|未必|待定|前提|我猜|估计|建议|要不|也许|应该|大概|可能|不需要|不用|无需|不是',phrase))
            amount = AMOUNT.search(phrase)
            if row["role"]=="staff":
                if not question and not tentative and amount and re.search(r"可以(?:定制|做)|能做|可以破例|可以特批|同意特批",phrase):
                    confirmed_exceptions.add((Decimal(amount[1].replace(",","")),amount[2].lower().replace("m","米")))
                if not (question or tentative or re.search(r"具体(?:还)?待|未核实|未确认|尚未确定|需再核对",row["body"])) and MOQ.search(phrase) and amount and "不设" not in phrase and "不起订" not in phrase:
                    if not re.search(r"现货.{0,9}起订|样品.{0,9}起订|试单.{0,9}起订|不(?:需|用|是).{0,12}起订",phrase):
                        minima.append((Decimal(amount[1].replace(",","")),amount[2].lower().replace("m","米"),cite))
                    found(fit,"moq",phrase,cite)
                elif not (question or tentative) and re.search(r"我们可以|支持|可提供|无法提供|做不了|不能做",phrase):
                    found(fit,"seller_term",phrase,cite)
                if not (tentative or question) and re.search(r"已(?:经)?(?:给您|给你|把|将)?(?:发|寄|提交|确认)|(?:样品|样布|报价)(?:已寄|已发|已提交)",phrase) and not re.search(r"没|未|尚",phrase):
                    found(progress,"seller_completed",phrase,cite)
                elif re.search(r"建议|要不|可以先|是否先|可以.{0,8}打样|给您寄|给你寄|先寄|先给",phrase):
                    found(progress,"seller_suggestion",phrase,cite)
                continue
            conditional = tentative or bool(re.search(r"暂不|暂时不|还没|尚未|没有|没发|未发|能否|是否|不评审|不打样|不确认|已取消|取消了",phrase))
            if MONEY.search(phrase):
                found(project,"price_question",phrase,cite)
            if USE.search(phrase):
                found(project,"use",phrase,cite)
            if PROBLEM.search(phrase) and not re.search(r"没有色差|不掉色|不褪色",phrase):
                found(project,"problem",phrase,cite)
            amount_excluded = (question or tentative or MOQ.search(phrase) or
                               re.search(r"不(?:是|要|需|接受|采购|订|做)|宽度|长度|每卷|每件|单价|米宽|米长|上次|上批",phrase))
            if amount and not amount_excluded:
                amounts.append((Decimal(amount[1].replace(",","")),amount[2].lower().replace("m","米"),cite))
                found(project,"quantity",phrase,cite)
            if ("打样" in phrase or "样品" in phrase) and re.search(r"多久|几天|什么时候|何时|周期|时间",phrase):
                found(project,"sample_question",phrase,cite)
            if SPEC.search(phrase) or re.search(r"(?:要|用|指定).{0,4}(?:红色|蓝色|黄色|白色|黑色|绿色)",phrase):
                found(project,"spec",phrase,cite)
            if "定制" in phrase and not (question or conditional) and not re.search(r"不(?:要|做|需)定制",phrase):
                found(project,"custom",phrase,cite)
            if TIMING.search(phrase) and re.search(r"样|评审|确认|前到|前交|前给|需要|审核|开会",phrase):
                found(project,"deadline",phrase,cite)
            if re.search(r"现货.{0,8}(?:也可以|也行|接受|能用|可以用)|(?:接受|改成|可以用)现货",phrase) and not STOCK_REJECT.search(phrase) and not question:
                stock_rejected = False
            if STOCK_REJECT.search(phrase) and not (question or conditional):
                stock_rejected = True
                found(fit,"alternative_excluded",phrase,cite)
            if re.search(r"下一?季|下个季度|候选(?:清单|名单)|备选(?:清单|名单)",phrase):
                found(project,"shortlist",phrase,cite)
            if not (question or conditional):
                if (COLOR_VALUE.search(phrase) and not re.search(r"明天|以后|晚点|再给|准备发|计划发|稍后|考虑|暂定|未定|待定",phrase)) or re.search(r"(?:已经|已|刚)(?:发送|发给|发了|寄出|提交|提供|确认|转给|交给)",phrase):
                    found(progress,"buyer_completed",phrase,cite)
                elif re.search(r"评审|会提交|会提供|我(?:们)?会.{0,9}(?:发|寄|给)|我(?:们)?(?:明天|下周|周[一二三四五六日])|(?:确认|同意)打样|先打样",phrase):
                    found(progress,"buyer_commitment",phrase,cite)
                if DEFER.search(phrase) and not re.search(r"不要联系|别联系|不再联系",phrase):
                    proposed_window = _window(phrase,anchor)
                    if proposed_window:
                        window=proposed_window
                        found(progress,"contact_window",phrase,cite)
    if not first_buyer:
        raise CustomerError("inquiry_buyer_evidence_required")
    def items(group,*kinds):
        return [f for f in group if f["kind"] in kinds]
    sku = sel["topic"]
    if not sku:
        codes = {m[0].upper() for row in rows for m in REF.finditer(row["body"]) if not m[0].upper().startswith("SO-")}
        sku = next(iter(codes)) if len(codes)==1 else ""
    sku_cite = None
    for row in rows:
        offset = row["body"].casefold().find(sku.casefold()) if sku else -1
        if offset>=0:
            start = row["body_start"]+offset
            sku_cite = {"source_id":source,"line":row["line"],"start":start,"end":start+len(sku),
                        "speaker":row["speaker"],"quote":row["text"][start:start+len(sku)]}
            break
    if sku_cite:
        fit.extend(_catalog(sku,sku_cite,items(project,"spec")))
    distinct_quantities = {(q,u) for q,u,_ in amounts}
    distinct_minima = {(q,u) for q,u,_ in minima}
    incompatible = (len(distinct_quantities)==len(distinct_minima)==1 and amounts[0][1]==minima[0][1]
                    and amounts[0][0]<minima[0][0] and (amounts[0][0],amounts[0][1]) not in confirmed_exceptions)
    stop = incompatible and items(project,"custom") and stock_rejected
    completed,committed = items(progress,"buyer_completed"),items(progress,"buyer_commitment")
    ready = (items(project,"use") and items(project,"problem") and (committed or items(project,"deadline"))
             or completed and items(project,"deadline","sample_question"))
    if stop:
        kind,label,reason,question = "stop_quote","停止本次定制报价","买方数量低于卖方明确的起订量，且已排除现货替代。","记录本次报价不适用的数量与替代方案依据。"
        evidence=[amounts[0][2],minima[0][2],items(fit,"alternative_excluded")[-1]["citations"][0],items(project,"custom")[0]["citations"][0]]
    elif window:
        kind,label,reason = "defer","按约定窗口安排内部联系提醒","买方给出了后续联系窗口。"
        question="在约定窗口复核本次需求。" if window[1] else "确认买方所说联系窗口的具体年份或日期。"
        evidence=[items(progress,"contact_window")[-1]["citations"][0]]
    elif ready and not incompatible:
        kind,label,reason,question = "quote_sample","准备针对性报价或打样","买方说明了项目与时间安排，已有可用于准备下一步的具体信息。","准备与本次用途、规格和买方时间相符的一份报价或打样方案。"
        evidence=[f["citations"][0] for f in items(project,"use","problem","deadline","sample_question")+completed+committed]
    else:
        kind,label,reason = "clarify","回应询问并补充一项信息","可先回应买方当前问题，再补足准备报价所需的信息。"
        quantity_question = "您这次预计需要多少米？" if any("米" in r["body"] for r in rows if r["role"]=="buyer") else "您这次预计需要多少数量？"
        question=(quantity_question if not amounts else
                  "这批材料主要用在哪里？" if not items(project,"use") else "您希望何时收到报价或样品？")
        if items(project,"price_question"):
            label = "回复每米单价并核实需求"
            reason = "买方正在询价。回复已核实的每米单价；缺少价格时，先说明正在核价。"
        if incompatible:
            question="您是否可以考虑现货替代方案？"
        questions = items(project,"price_question")
        evidence = [questions[0]["citations"][0] if questions else first_buyer]
    unique = { (c["line"],c["start"],c["end"]):c for c in evidence }
    project_unknown=[label for key,label in (("use","实际用途"),("quantity","采购数量"),("spec","所需规格"),("deadline","时间要求")) if not items(project,key)]
    fit_unknown = [] if minima else ["卖方适用于此款的起订量"]
    if not items(fit,"seller_term"): fit_unknown.append("打样及交付能力")
    pstatus = "completed" if completed else "committed" if committed or window else "proposed" if items(progress,"seller_suggestion") else "partial" if items(progress,"seller_completed") else "unknown"
    axes={"project":_axis("partial" if project_unknown else "documented","已记录买方明示的需求；缺项待补。",project,project_unknown),
          "fit":_axis("conflict" if incompatible else "documented" if fit and not fit_unknown else "partial" if fit else "unknown",
                      "核对本询盘中已说明的条件。",fit,fit_unknown),
          "progress":_axis(pstatus,STATUS[pstatus],progress,[] if completed or committed or window else ["买方下一步安排"])}
    return {"selection":sel,"axes":axes,"unknowns":[u for axis in axes.values() for u in axis["unknowns"]],
            "action":{"kind":kind,"label":label,"reason":reason,"question":question,"citations":list(unique.values()),
                      "due_on":window[1] if kind=="defer" else "", "window":window[0] if kind=="defer" else "",
                      "followup_allowed":kind!="stop_quote"}}


def assess(customer_id,source_id,selection):
    customer = resolve_customer(customer_id)
    sel,rows = _source_scope(customer.pk,source_id,selection)
    result = _analyze(source_id,sel,rows)
    key = _hash([source_id,sel["start"],sel["buyer"],sel["staff"],sel["topic"].casefold()])
    fingerprint = _hash([customer.pk,key,result])
    row,_ = CustomerInquiryAssessment.objects.get_or_create(fingerprint=fingerprint,
                    defaults={"customer":customer,"source_id":source_id,"inquiry_key":key,"data":result})
    return {**row.data,"id":row.pk,"source_id":source_id}


@transaction.atomic
def assess_for_staff(customer_id,source_id,selection):
    result = assess(customer_id,source_id,selection)
    if result["action"]["kind"]=="stop_quote":
        current = CustomerInquiryAssessment.objects.get(pk=result["id"])
        Customer.objects.select_for_update().get(pk=resolve_customer(customer_id).pk)
        tasks = CustomerAction.objects.select_for_update().filter(
            inquiry_key=_hash([current.customer_id,current.inquiry_key]),status__in=["suggested","accepted"])
        for task in tasks:
            if task.inquiry.data["selection"]["end"]<=result["selection"]["end"]:
                task.status = "dismissed"
                task.outcome = "本次报价条件不符，原提醒已关闭。"
                task.inquiry = current
                task.save(update_fields=["status","outcome","inquiry","updated_at"])
    return result


@transaction.atomic
def followup(customer_id,source_id,assessment_id):
    customer = resolve_customer(customer_id)
    Customer.objects.select_for_update().get(pk=customer.pk)
    family = customer_family_ids(customer)
    row = CustomerInquiryAssessment.objects.filter(pk=assessment_id,customer_id__in=family,source_id=source_id).first()
    if not row:
        raise CustomerError("inquiry_not_found",404)
    action = row.data["action"]
    newer_stops = CustomerInquiryAssessment.objects.filter(customer_id__in=family,inquiry_key=row.inquiry_key,
        data__action__kind="stop_quote",data__selection__end__gte=row.data["selection"]["end"])
    if not action["followup_allowed"] or newer_stops.exists():
        raise CustomerError("inquiry_followup_not_applicable",409)
    task,created = CustomerAction.objects.select_for_update().get_or_create(inquiry_key=_hash([row.customer_id,row.inquiry_key]),defaults={
        "customer_id":row.customer_id,"inquiry":row,"action_type":"follow_up","suggestion":action["question"],
        "due_on":date.fromisoformat(action["due_on"]) if action["due_on"] else None})
    if not created and task.inquiry_id!=row.pk and task.status in ("suggested","accepted") and task.inquiry.data["selection"]["end"]<=row.data["selection"]["end"]:
        task.inquiry=row
        task.suggestion=action["question"]
        task.due_on=date.fromisoformat(action["due_on"]) if action["due_on"] else None
        task.save(update_fields=["inquiry","suggestion","due_on","updated_at"])
    return _task(task)

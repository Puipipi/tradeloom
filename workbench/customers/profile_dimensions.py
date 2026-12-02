"""Source-grounded commercial signals; the literal span remains available for staff review."""
import re
from collections import defaultdict
from hashlib import sha256

DIMENSIONS = dict(price="价格与议价", information="资料与决策分工", tradeoff="条件与选择", decision_evidence="决策依据与归属", experience="订单体验")
BASES = dict(customer_stated="客户明确表达", observed_choice="实际选择", assistant_inferred="助手推断")
# mode identifies the intended reading. Do not turn the opposite or a quotation into a positive match.
RULES = [
    ("price","single_quote","一次报底价",r"一次报到底|一口价|一口报|到手价|落地价|到岸价|到门价|最终.{0,3}总价","按要求给出一次性报价，列清费用范围。"),
    ("price","compare_prices","对比报价",r"另(?:外)?[一二两三四五\d]+家.{0,5}价|比价|对比.{0,4}报价|比较.{0,4}价格","给出同口径报价，方便对比。"),
    ("price","value_premium","为特定价值加价",r"(?:为了?|只要|如果).{1,32}(?:愿意|可以|能接受).{0,6}(?:多付|加价|多花|贵)|(?:愿意|可以)(?:为了?).{1,24}(?:多付|加价|多花)","分别列出对应价值和加价。"),
    ("information","shortlist","委托初筛",r"(?:你|请|帮我|麻烦).{0,28}(?:筛|挑|选出).{0,5}[一二两三四五\d]+款","按客户指定条件筛选并说明理由。"),
    ("information","comparison","索取方案比较",r"(?:请|给我|发我|做个|要|你).{0,20}(?:对比|比较)|(?:对比|比较).{0,10}[两三四五\d]+款","按同一组指标并列展示方案。"),
    ("information","raw_data","索取检测数据",r"(?:检测|测试|原始)数据.{0,10}(?:给我|发我)|(?:发|给|要|看).{0,12}(?:检测|测试|原始)数据","提供原始数据并注明测试条件。"),
    ("information","self_decides","保留最终决定权",r"我(?:们)?自己(?:来)?(?:定|选|决定)|最后我(?:来)?(?:定|选)","给出备选和依据，由对方确认。"),
    ("information","delegate_decision","委托最终决定",r"你(?:来|帮我)(?:做)?最终决定|最后你(?:来)?定|你(?:来)?拍板|最终由你定","确认授权范围后记录最终选择。"),
    ("decision_evidence","personal_acceptance","联系人个人认可",r"我(?:个人|自己|看着|觉得).{0,5}(?:没问题|可以接受|能接受)","确认其他审批人所需的材料。"),
    ("decision_evidence","proof","审批所需材料",r"(?:质检|品控|采购部|公司|老板|我本人|我).{0,6}(?:要|需|得|看|收到).{0,10}(?:报告|凭证|证书|检测数据).{0,10}(?:才|方能|才能)","把所需材料交给实际审核方。"),
    ("experience","product_acceptance","产品验收反馈",r"(?:布|产品|面料|质量|品质)(?:本身)?(?:没问题|合格|不错|很好)","记录产品验收情况。"),
    ("experience","notice","交期变更通知",r"(?:交期|交货时间).{0,18}(?:没人|没有人|没).{0,8}(?:告诉|通知|说)","交期可能变化时提前通知。"),
    ("experience","position","买方内部处境",r"我在.{1,12}面前.{0,6}(?:被动|难堪)|(?:我|让我).{0,8}(?:没法|很难)向.{1,10}交代","提供可转发的进度说明，便于对内同步。"),
    ("experience","relationship","合作关系反馈",r"(?:合作|对你们|你们).{0,8}(?:不信任|失去信任|很信任|很放心|不放心)","根据对方表达的信任或顾虑确认合作安排。"),
    ("experience","terms","交易条款反馈",r"(?:账期|付款条件|付款条款|付款方式).{0,8}(?:不满意|不能接受|没问题|满意|能接受)","复核客户提及的交易条款。"),
    ("experience","overall_rating","明确总体评价",r"(?:整体|总体|总评|综合评价).{0,10}(?:不满意|满意|[一二三四五六七八九十\d]+(?:分|星))","保留客户给出的整体评价及原始口径。"),
]
STEPS = {signal:label for _,signal,label,*_ in RULES}
STEPS["choice"] = "确认选项"
QUOTES = re.compile(r'[“「『"][^”」』"]*[”」』"]')
REPORT = re.compile(r"(?:他说|她说|销售说|别人说|老板说|对方说|客户说|终端(?:客户)?说|(?:领导|同事|经理|供应商|设计师)(?:说|表示|认为)|对方原话|不是我说)")
NEGATED = re.compile(r"不(?:想|要|需要|用|必|愿意|打算)|无需|并非|不是要|没说过|没要求")
AVAILABILITY = re.compile(r"缺货|没货|无货|断货|售罄|没有库存|只剩|仅剩|库存不足")
RULES = [(*row[:3], re.compile(row[3]), row[4]) for row in RULES]

def marks(source, lines, contacts, orders, menus, n):
    from . import chinese_evidence as ce
    line = lines[n-1]
    prefix = ce.PREFIX.match(line)
    if not prefix:
        return
    speaker = prefix["speaker"].strip()
    known = contacts.get(speaker.casefold(), [])
    if speaker.casefold() in ce.STAFF or not (known or speaker.casefold() in ce.BUYERS):
        return
    body = line[prefix.end():]
    refs = ce._order_mentions(body,orders)
    ref = next(iter(refs)) if len(refs)==1 else ""
    ids = orders.get(ref,[])
    quoted = [(m.start()+prefix.end(),m.end()+prefix.end()) for m in QUOTES.finditer(body)]
    def emit(signal,label,dim,start,end,advice,details,related=(),basis="customer_stated",uncertainty=""):
        evidence = {"source_id":source,"line":n,"start":start,"end":end,"speaker":speaker,"quote":line[start:end]}
        scope = ce._scope(line[start:end],"order_only" if refs or ce.CURRENT.search(body) else "utterance")
        data = dict(dimension=dim,dimension_label=DIMENSIONS[dim],basis=basis,basis_label=BASES[basis],signal=signal,recommendation=advice,**details)
        problems = [x for x in [uncertainty,"联系人待核对" if len(known)!=1 else "",
                    "订单待核对" if refs and len(ids)!=1 else ""] if x]
        return dict(id=ce._key(source,n,start,end,"profile_"+signal), category="profile_"+signal,meaning=label,scope=scope,
                    speaker=speaker,role="buyer",contact_id=known[0] if len(known)==1 else "",
                    order_id=ids[0] if len(ids)==1 else "",order_reference=ref,decision_maker=data.get("owner",""),
                    group_id=f"{source}:{n}",related=list(related),evidence=evidence,details=data,uncertainty="；".join(problems))
    buy_clauses = []
    condition = ""
    reported = False
    previous_end = prefix.end()
    for i,raw in ce._clauses(line,prefix.end()):
        clause = raw.strip()
        start = i+len(raw)-len(raw.lstrip())
        end = start+len(clause)
        if re.search(r"[。！？!?；;]",line[previous_end:start]):
            condition = ""
            reported = False
        previous_end = end
        if re.search(r"如果|假如|要是|假设|视情况",clause):
            condition = clause
        if REPORT.search(clause):
            reported = True
        if reported or not clause or any(a<end and start<b for a,b in quoted) or REPORT.search(clause):
            continue
        buy_clauses.append((start,end,clause))
        for dim,signal,label,regex,advice in RULES:
            matched = regex.search(clause)
            if not matched or NEGATED.search(clause[:matched.end()]) or line[end:end+1] in {"?","？"}:
                continue
            details = {"condition":condition} if condition else {}
            if signal=="value_premium":
                details.update(condition=matched.group(),aspect="加价对应的价值")
            if signal=="proof":
                owner = re.search(r"质检|品控|采购部|公司|老板|我本人|我",matched.group())[0]
                details.update(owner=speaker if owner.startswith("我") else owner,reported=not owner.startswith("我"),
                               required=re.search(r"报告|凭证|证书|检测数据",matched.group())[0],condition=matched.group())
            if dim=="experience":
                polarity = ("negative" if re.search(r"不满意|不能接受|没人|没有人|没提前|被动|难堪|很难|没法|不信任|失去信任|不放心",clause)
                            else "positive" if re.search(r"没问题|合格|不错|很好|放心|满意|能接受|很信任",clause) else "unknown")
                details.update(target=speaker if signal=="position" else label,aspect=label,opinion=clause,polarity=polarity,
                               sentiment=polarity if polarity!="unknown" else "neutral")
            if condition and signal != "value_premium":
                details["hypothetical"] = True
            yield emit(signal,label,dim,start,end,advice,details)
        comparison = re.search(r"(?:方案)?([A-F])(?:款)?(?:相比|比)(?:方案)?([A-F])(?:款)?(?:更|还|要)?(耐洗|便宜|贵|快|慢|耐磨|柔软|环保|耐用)",clause,re.I)
        if comparison and line[end:end+1] not in {"?","？"} and not ce.ASK.search(clause) and not NEGATED.search(clause) and "不比" not in clause:
            a,b,attribute = comparison.groups()
            yield emit("compared_options","方案属性比较","tradeoff",start,end,"保留比较依据，单独确认实际选择。",
                dict(options=[a.upper(),b.upper()],aspect=attribute,direction=f"{a.upper()}相对{b.upper()}：{attribute}",
                     expression=comparison.group(),condition=condition,choice=""))
    if not quoted and not REPORT.search(body) and not NEGATED.search(body) and not re.search(r"[？?]|吗|能否|是否",body):
        premium = re.search(r"(?:如果|只要|为了?)([^，,。；;]{1,26})[，,]\s*(?:我(?:们)?)?(?:愿意|可以|能接受)(?:为此)?(?:多付|多花|加价|贵)[^，,。；;]{0,12}",body)
        if premium:
            yield emit("value_premium","为特定价值加价","price",prefix.end()+premium.start(),prefix.end()+premium.end(),
                "分别列出对应价值和加价。",dict(condition=premium[1],aspect=premium[1],expression=premium.group()))

    for a,b in zip(buy_clauses,buy_clauses[1:]):
        if ce.CONCESSION.search(a[2]) and not NEGATED.search(a[2]) and ce.LIMIT.search(b[2]) and not ce.FUTURE.search(b[2]) and not re.search(r"[。！？!?；;]",line[a[1]:b[0]]):
            yield emit("conditional_tradeoff","本次让步与要求","tradeoff",a[0],b[1],"保留客户的硬性要求，再确认可接受的让步。",
                dict(options=[],aspect=[a[2],b[2]],direction="可让步 / 必须满足",condition=a[2],requirement=b[2],choice=""))
    choice = menus.get(n)
    if choice and any(a<=choice["evidence"]["start"]<b for a,b,_ in buy_clauses):
        link = choice["related"]
        text = link[0]["quote"] if link else ""
        prior = lines[(link[0]["line"]-1 if link else n-1):n]
        confound = next((m.group() for txt in prior if (m:=AVAILABILITY.search(txt))),"")
        row = emit("choice","方案实际选择","tradeoff",choice["evidence"]["start"],choice["evidence"]["end"],
                   "核对可用备选及选择原因后再用于下次推荐。",dict(options=list(dict.fromkeys(m[1].upper() for m in ce.OPTIONS.finditer(text))),
                   aspect="",direction="",condition="",choice=choice["details"]["choice"],confound=confound,
                   strength="weak" if confound or not link else "observed"),link,"observed_choice",
                   "可用性限制，不能据此判断偏好" if confound else choice["uncertainty"])
        row.update(order_id=choice["order_id"],order_reference=choice["order_reference"],scope=choice["scope"])
        yield row

def overview(observations):
    findings = []
    streams = defaultdict(list)
    for row in observations:
        if row["status"] != "verified":
            continue
        dim = row.get("dimension")
        if dim not in DIMENSIONS:
            continue
        basis = row.get("basis","assistant_inferred")
        cited = row["citations"]
        contacts = {c["contact_id"] for c in cited}
        orders = {c["order_id"] for c in cited}
        contact = next(iter(contacts)) if len(contacts)==1 else ""
        order = next(iter(orders)) if len(orders)==1 else ""
        marks = [m for m in row.get("marks",[]) if m["details"].get("dimension")==dim]
        findings.append(dict(observation_id=row["id"],dimension=dim,dimension_label=DIMENSIONS[dim],
                        basis=basis,basis_label=BASES[basis],statement=row["statement"],recommendation=row["recommendation"],
                        contact_id=contact,order_id=order,citations=cited,details=[m["details"] for m in marks]))
        for mark in marks:
            details = mark["details"]
            e = mark["evidence"]
            signal = details["signal"]
            if signal not in STEPS or not contact or not order or mark["role"]!="buyer" or basis=="assistant_inferred" or details.get("reported") or details.get("hypothetical") or details.get("strength")=="weak":
                continue
            # A corrected freeform interpretation can remain on the staff archive,
            # but only a still-endorsed literal signal participates in history.
            if row["statement"].strip() != e["quote"]:
                continue
            for c in cited:
                if c["source_id"]==e["source_id"] and c["start"]<=e["line"]<=c["end"] and c["speaker"]==e["speaker"]:
                    streams[contact,order,e["source_id"]].append(((e["line"],e["start"]),signal,row["id"],c))
                    break
    examples = defaultdict(dict)
    contradictions = defaultdict(dict)
    for (contact,order,source),events in streams.items():
        # One example per direction per independent order. Track first occurrence
        # of each prior step, avoiding quadratic expansion on long transcripts.
        seen = {}
        for pos,signal,obs,citation in sorted(events,key=lambda x:x[0]):
            for previous,(earlier,prior_id,prior_citation) in seen.items():
                if previous != signal and earlier < pos:
                    table = contradictions if citation.get("signal")=="contrary" else examples
                    table[contact,previous,signal].setdefault(order,dict(order_id=order,
                        observation_ids=list(dict.fromkeys([prior_id,obs])), citations=[prior_citation,citation]))
            if citation.get("signal")!="contrary":
                seen.setdefault(signal,(pos,obs,citation))
    sequences = []
    for (contact,a,b),support in sorted(examples.items()):
        if len(support)<2:
            continue
        opposite = {"self_decides":"delegate_decision","delegate_decision":"self_decides"}
        contrary = {**examples.get((contact,b,a),{}),**examples.get((contact,a,opposite.get(b)),{}),
                    **contradictions.get((contact,a,b),{})}
        # An internally mixed order is separately visible; it cannot count on
        # both sides of a simple independent-order summary.
        mixed = {order for order in contrary if order in support}
        support = {order:item for order,item in support.items() if order not in mixed}
        if len(support)<2:
            continue
        sequences.append(dict(sequence_key=sha256(f"{contact}/{a}/{b}".encode()).hexdigest()[:24],
                              contact_id=contact,steps=[STEPS[a],STEPS[b]],order_count=len(support),
                              contrary_count=len(contrary),support=list(support.values()),contrary=list(contrary.values())))
    return dict(findings=findings,sequences=sequences)

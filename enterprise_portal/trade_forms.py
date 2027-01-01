"""Labelled form fields shared by the order file and the limited task view."""
from decimal import Decimal
from datetime import date as calendar_date
from django.core.validators import MinValueValidator, MaxValueValidator
from django import forms
from django.utils import timezone
from .trade_inspection import CHECKS, CHECK_FIELDS
from .trade_process_fees import BASES, PROCESSES, SLOTS
from .trade_attributes import attribute_fields
from .trade_samples import PROOF_FINDINGS
from .supplier_defects import defect_field

CURRENCIES = "CNY USD EUR GBP HKD JPY AUD CAD CHF NZD SGD AED RUB MXN INR".split()


def text(label, *, required=True, long=False, size=180):
    return forms.CharField(label=label, required=required, max_length=1200 if long else size,
                           widget=forms.Textarea(attrs={"rows": 2}) if long else forms.TextInput)


def choices(label, values):
    return forms.ChoiceField(label=label, choices=[(v, v) for v in values.split()])


def number(label, minimum=0, *, max_value=999999999, required=True, initial=None):
    return forms.DecimalField(label=label, min_value=Decimal(str(minimum)), max_value=Decimal(str(max_value)),
                              max_digits=15, decimal_places=6, required=required, initial=initial)


def count(label, minimum=1, *, required=True, initial=None):
    return forms.IntegerField(label=label, min_value=minimum, max_value=99999999, required=required, initial=initial)


def date(label, *, required=True, today=False, show_bounds=False):
    lower, upper = calendar_date(2000, 1, 1), calendar_date(2100, 12, 31)
    attrs = {"type": "date"}
    if show_bounds:
        attrs.update(min=lower.isoformat(), max=upper.isoformat())
    return forms.DateField(validators=[MinValueValidator(lower), MaxValueValidator(upper)], label=label,
                           required=required, initial=timezone.localdate if today else None,
                           widget=forms.DateInput(format="%Y-%m-%d", attrs=attrs))


def moment(label):
    return forms.DateTimeField(label=label, required=False, widget=forms.DateTimeInput(
        format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"}))


def option(label, *, required_when=""):
    field = text(label, required=False)
    field.required_when = required_when
    return field


def pick(label):
    return forms.ChoiceField(label=label)


def percentage(label, required=True):
    return number(label, max_value=100, required=required)


class ContainerCheck(forms.Form):
    capacity = number("每柜可用体积（立方米）", .000001)
    payload = number("每柜可用载重（公斤，扣除垫料等）", .000001)
    inside_length = number("柜内长（厘米）", .01, required=False)
    inside_width = number("柜内宽（厘米）", .01, required=False)
    inside_height = number("柜内高（厘米）", .01, required=False)
    door_width = number("门宽（厘米）", .01, required=False)
    door_height = number("门高（厘米）", .01, required=False)
    freight_total = forms.DecimalField(label="整批待分摊费用（元，所有柜合计）", min_value=0,
                                       max_digits=14, decimal_places=2, required=False)
    share_by = forms.ChoiceField(label="按什么分摊", choices=[("cbm","按体积"), ("sum_gross","按毛重")],
                                 required=False, initial="cbm")

    def clean(self):
        data = super().clean()
        sides = [data.get("inside_" + part) for part in ("length", "width", "height")]
        if any(sides) and not all(sides):
            raise forms.ValidationError("要检查箱规，请一并填写柜内长、宽、高。")
        if bool(data.get("door_width")) != bool(data.get("door_height")):
            raise forms.ValidationError("门宽与门高请一起填写。")
        if all(sides) and data.get("capacity"):
            if data["capacity"] > sides[0] * sides[1] * sides[2] / 1000000:
                raise forms.ValidationError("可用体积超过柜内尺寸，请核对米和厘米。")
        return data


class ExplicitCheck(forms.CheckboxInput):
    """The browser submits a single 'on' for these checkboxes with no value attribute."""
    def value_from_datadict(self, data, files, name):
        values = data.getlist(name) if hasattr(data, "getlist") else [data.get(name)]
        return values == ["on"]


class CartonLimitChange(forms.Form):
    carton_limit = number("每箱毛重上限（kg，含尾箱）", .000001)
    evidence = text("客户要求或修订凭据")
    confirmed = forms.BooleanField(widget=ExplicitCheck, label="已核对限重依据，按新上限复查本单全部箱号")


class NewOrder(forms.Form):
    number = text("内部单号或询盘编号", size=80)
    customer = text("客户简称或代号", size=160)
    market = text("目的市场", size=80, required=False)
    due = date("预计交货日", show_bounds=True)
    currency = choices("收款币种", " ".join(CURRENCIES))
    carton_limit = forms.DecimalField(label="本单每箱毛重上限（kg，含尾箱，留空表示未指定）",
                                      min_value=Decimal("0.000001"), max_value=Decimal("999999999"),
                                      max_digits=15, decimal_places=6, required=False)


def order_currency_issue(currency):
    if currency in CURRENCIES:
        return ""
    return (f"内部单据暂不支持 {currency}，不会自动换汇。若与客户另行约定收款币种，"
            f"请重新核价并保存新版本。支持的币种：{'、'.join(CURRENCIES)}。")


class QuotedOrder(NewOrder):
    customer = forms.CharField(label="报价客户", disabled=True)
    currency = forms.ChoiceField(label="收款币种", choices=[(v, v) for v in CURRENCIES], disabled=True)
    confirm_quote = forms.BooleanField(widget=ExplicitCheck, label="已与客户确认该版本、数量档与成交条件，建立内部单据")

    def currency_issue(self):
        return order_currency_issue(self.initial.get("currency", ""))


# Order of sections is the guided path, not a requirement to complete optional analyses.
SECTIONS = {
    "transit": ("船期与保险", dict(
        expected=date("最新预计到港日"), arrived=date("实际到港日", required=False),
        route=choices("航线进展", "按原计划 绕行 改船 转运 其他变更"),
        tracking_source=text("船期来源、变更原因和处理情况"),
        insurance=choices("货运险进展", "待确认 未办理 对方办理 已取得保单"),
        insurer=option("保险机构"), policy_ref=option("保单号或凭据位置"),
        premium=number("确认保费（元）", required=False))),
    "freight": ("货代比价", dict(
        forwarder=text("货代"), quote_ref=text("报价编号"), quote_until=date("报价有效至"),
        origin_port=text("起点"), destination_port=text("终点"), scope=choices("服务范围", "港到港 门到港 港到门 门到门"),
        box_type=choices("柜型", "20GP 40GP 40HQ"), units=count("柜数", initial=1),
        sea_currency=choices("海运与燃油币种", " ".join(CURRENCIES)),
        sea_rate=number("每单位折人民币", .000001, initial=1),
        sea_cost=number("每柜海运费（所选币种）"), fuel_cost=number("每柜燃油或绕行附加费（所选币种）"),
        truck_cost=number("每柜拖车（元）"), weigh_cost=number("每柜过磅（元）"), loading_cost=number("每柜装柜（元）"),
        customs_cost=number("整票报关（元）"), insurance_cost=number("整票保险（元）"), other_cost=number("整票其他（元）"),
        sail_date=date("预计开船"), eta_date=date("预计到港"), route_note=text("航线、绕行和费用依据"))),
    "customs_info": ("报关资料", dict(
        styles=forms.MultipleChoiceField(label="同一申报信息适用的款式", widget=forms.CheckboxSelectMultiple),
        goods_code=forms.RegexField(label="已核实的商品编号（连续数字）", regex=r"^[0-9]{6,12}$",
                                    error_messages={"invalid":"请填 6 至 12 位连续数字，保留开头的零。"}),
        goods_name=text("申报品名"), specification=text("申报规格型号"),
        origin=text("原产国或地区"), source_place=text("境内货源地"),
        final_market=text("最终目的国或地区"), evidence=text("核对依据（内部留档）"))),
    "invoice_info": ("商业发票", dict(
        invoice_no=text("发票编号"), issued=date("开票日", today=True),
        seller=text("卖方全称与地址", size=300), buyer=text("买方全称与地址", size=300),
        sale_terms=text("对外付款条件"), extra=number("合同另列费用", initial=0),
        deduction=number("合同折扣", initial=0), breakdown=option("另列费用或折扣说明", required_when="费用或折扣大于 0 时必填"),
        sale_source=text("成交价核对依据（内部留档）"))),
    "booking_info": ("订舱资料", dict(
        shipper=text("发货人全称与地址", size=300), consignee=text("收货人全称与地址", size=300),
        notify=option("通知方与联系方式"), load_port=text("装货港"), unload_port=text("卸货港"),
        delivery=option("最终交货地点"), equipment=text("柜型与数量，拼箱请注明"),
        container_ids=option("柜号与封号（取得后补）"), terms=text("成交条件及约定地点"),
        payment_terms=text("运费支付方式与地点"), source=text("核对依据"))),
    "transport": ("交仓与截期", dict(
        voyage=text("船名航次或运输班次"), departure=date("预计开船日"), arrival_port=date("预计到港日"),
        docs_due=moment("截单时间"), gate_due=moment("最晚进仓时间"), weight_due=moment("过磅截止时间"),
        docs_sent=moment("实际交单"), gate_in=moment("实际进仓"), weighed=moment("实际过磅"),
        truck=option("拖车或承运方"), warehouse=option("交付仓库"), gate_ticket=option("进仓凭据"),
        weight_kg=number("磅单重量（kg）", .000001, required=False), weight_ticket=option("磅单号"),
        transport_evidence=text("订舱凭据、改期原因或核对说明"))),
    "parcel": ("寄样与回访", dict(
        swatches=forms.MultipleChoiceField(label="勾选同一包裹内的样品", widget=forms.CheckboxSelectMultiple),
        carrier=text("承运商或交付方式", size=60), tracking=text("运单号或面交编号", size=100),
        sent=date("寄出日期", today=True), postage=number("整包快递费（元）"),
        signed=date("实际签收日", required=False), wait_days=count("签收几天后回访（0 为当天）", 0, initial=3),
        outcome=choices("处理结果", "待回访 已回访 已转单 未转单 已退回"),
        feedback=option("反馈或处理依据"))),
    "proof": ("产前样确认", dict(
        item=pick("款号"), version=text("产前样编号或版次", size=80),
        decision=choices("客户结论", "待客户确认 退回整改 确认封样"),
        evidence=text("寄样单号或客户回复依据"),
        proof_sent=date("实际寄样日期", required=False),
        proof_reply=date("客户回复日期", required=False),
        proof_feedback=text("客户原话或反馈摘要（内部，不带入采购与车间）", required=False, long=True),
        proof_supplier=forms.ChoiceField(label="供样厂（仅凭原件关联，不确认责任）", required=False,
                                         error_messages={"invalid_choice": "供样厂资料已变化，请重新核对。"}),
        proof_supplier_basis=option("供样厂与本款样版对应凭据（内部）", required_when="选择供样厂时必填"),
        defect_codes=defect_field(),
        defect=option("发现的问题", required_when="退回时必填"),
        correction=option("整改与复验结果", required_when="曾退回的款式封样时必填"),
        location=option("封样位置或确认图编号", required_when="封样时必填"),
        checkpoint=option("采购、车间与质检核对点", required_when="退回或封样时必填"),
        proof_findings=forms.MultipleChoiceField(label="常见整改项（可多选，可替代手填核对点）",
            choices=list(PROOF_FINDINGS.items()), required=False, widget=forms.CheckboxSelectMultiple),
        proof_share=forms.BooleanField(label="已逐项核对所选整改文字，允许用于本款采购、车间和质检",
                                       required=False, widget=ExplicitCheck))),
    "sample": ("样品与版费", dict(
        item=pick("款号"), sample_id=text("样品编号或版次", size=80),
        edition=choices("版型", "新制 改版 沿用旧版"), previous=option("旧版编号或原单号"),
        plate=number("制版费（元）", initial=0), film=number("菲林费（元）", initial=0),
        proof_fee=number("打样费（元）", initial=0), payer=choices("费用承担方", "自担 客户"),
        minimum=count("全额可抵的起订量（件）", required=False),
        deducted=number("已抵累计（元）", required=False), evidence=option("抵扣凭据或约定"))),
    "lead": ("客户跟进", dict(
        channel=choices("来源", "老客户 展会 当地搜索 公开目录 社交平台 转介绍 其他"),
        segment=choices("买方类型", "待核实 零售商 批发商 中间商 连锁卖场 电商 品牌方"),
        local_words=option("当地语言搜索词"), source=text("公开来源或联系依据"),
        evidence=option("该公司采购证据及日期"), origin=option("采购地、品类与周期"),
        preference=option("市场偏好与销售季"), risk=option("流失风险或绕开中间商的迹象"),
        stage=choices("进展", "待联系 已联系 等回复 已寄样 洽谈中 已成交 老客维护 暂停 拒绝联系"),
        next_date=date("下次跟进", required=False), action=option("下一步或停止原因"),
        retail=number("参考零售价（收款币种）", required=False),
        low=percentage("采购占零售价下限 %", False), high=percentage("上限 %", False),
        source_price=option("价格依据及采集日期"),
        price_tax=percentage("标价内含销售税率 %", False),
        retail_min=percentage("零售毛利率下限 %", False), retail_max=percentage("零售毛利率上限 %", False),
        channel_fee=percentage("渠道费占未税售价 %", False),
        overseas=number("每件国际运保费", required=False), domestic=number("每件当地运费", required=False),
        import_duty=number("进口关税率 %", max_value=1000, required=False),
        duty_base=forms.ChoiceField(label="假设计税范围", required=False, choices=[
            ("", "请选择"), ("goods", "只按货价"), ("landed", "货价加国际运保费")]))),
    "design": ("款式与包装", dict(
        item=text("款号或 SKU", size=120), name=text("品名"), customer_part=option("客户货号"),
        request=text("客户原话", long=True), spec=text("工厂看得懂的做法与计量单位", long=True),
        color=text("色号或颜色样板"), width=option("带宽和材质"), length=option("单卷长度与单位"),
        qty=count("订单数量（件）"), per_box=count("每箱件数"), code=option("单件条码"),
        carton_code=option("外箱条码"), paper=option("纸质、纸管、圆片及胶袋"), print_note=option("印刷范围与唛头"),
        options=option("选配与特殊要求"), sample=text("确认样编号、图片或原件位置"),
        critical_process=option("接单前必须核实的特殊工艺（普通款留空）"),
        file=option("生产指令单号或附件位置"), feasibility=option("新品设计来源、试做结果与难点"),
        other_barcodes=forms.BooleanField(widget=ExplicitCheck, required=False, label="客户另有非 13 位条码格式，已核对原件"))),
    "trial": ("新品试制",dict(
        item=pick("试做款号"), route=text("工艺路线与后道试做内容"), unit=text("主料单位（本次用量均按此单位）"),
        input_qty=number("主料领用量",.000001), leftover=number("可回用余料",initial=0),
        net=number("合格单件标准净用量",.000001), allowance=percentage("允许比标准多耗 %"),
        tested=count("试做件数"),passed=count("通过后道的合格件数",0),
        downstream=choices("后道加工结果","待核实 通过 需整改"), evidence=text("试做依据、难点或整改意见",long=True))),
    "offer": ("供应商比选", dict(
        item=pick("款号"), vendor=text("供应商简称"), position=choices("合作关系", "固定 备选 新厂"),
        reference=text("询价依据和日期"), unit=text("采购单位"), price=number("单价（元）", .000001),
        tax=choices("报价口径", "含税含运 含税不含运 不含税含运 不含税不含运 待确认"),
        moq=number("最低起订量"), need=number("实际需要量", .000001),
        billing_pack=number("仅供应商确认按整包向上计费时填写每包采购单位数，留空按需求量试算", .000001, required=False),
        extra=number("不足起订量的补价和其他费用（元，不重复计入整包差额）", required=False),
        lead=count("交货天数", 0), quality=choices("品质记录", "未验证 稳定 需复核 退过货"),
        priority=choices("客户优先考虑", "品质 价格 交期 设计"), reliability=option("配合度、产能、交期和历史表现"),
        sample_status=forms.ChoiceField(label="样品结论", required=False,
            choices=[("", "待核实"), ("passed", "合格"), ("failed", "不合格")]),
        delivery_status=forms.ChoiceField(label="交货可行性", required=False,
            choices=[("", "待核实"), ("possible", "可以按期"), ("impossible", "不能按期")]),
        novelty=option("新样、优势和短板"),
        design_stars=forms.IntegerField(label="设计上新（1 至 5 分，请在新样栏说明）", min_value=1, max_value=5, required=False),
        response_stars=forms.IntegerField(label="配合度（1 至 5 分，请在配合度栏说明）", min_value=1, max_value=5, required=False),
        capability=option("特殊工艺的实际承接工厂和试做凭据（请注明确认日期）"),
        yards_per_kg=number("实测每公斤码数", .000001, required=False),
        width_mm=number("实际带宽（毫米）", .000001, required=False),
        gsm=number("面料克重（克/平方米）", .000001, required=False),
        roll_metres=number("每卷米数", .000001, required=False),
        inbound=number("另付到厂运费（整批元）", required=False),
        charge_tax=number("另付税费（整批元）", required=False))),
    "labor": ("工时测算", dict(
        item=pick("款号"), process=text("工序，如卷带、粘纸管、贴标"),
        seconds=number("实测总秒数", .000001), pieces=count("完成件数"), wage=number("每小时工价（元）", .000001),
        factor=number("有效作业时间 %", .01, max_value=100), actual=number("实际计件价（元）", required=False))),
    "cost": ("报价测算", dict(
        item=pick("款号"), offer=pick("供应商报价"), usage=number("每件耗用的采购单位数", .000001),
        loss=percentage("材料损耗加成 %"), tube=number("每件纸管（元）"), disc=number("每件圆片（元）"),
        bag=number("每件胶袋与贴纸（元）"), carton=number("纸箱和封箱费（元/箱）"),
        other=number("搬运等其他人工（元/件）"), rent=number("本款分摊房租水电（元）"),
        freight=number("本款国内运输（元）"), customs=number("本款报关等费用（元）"),
        margin=number("目标毛利率 %", max_value=99.99), exchange=number("每单位收款币种折人民币", .000001),
        old=number("历史成交单价（收款币种）", required=False),
        source=choices("工厂单价依据", "供应商实报 反推估价"), basis=text("税费口径、汇率日期与选厂理由"),
        arrival_costs=forms.ChoiceField(label="供应商另列的税费与到厂运费", required=False, choices=[
            ("", "未另列"), ("include", "带入本次核算"), ("included", "本次其他栏已含，不再加")]),
        target=number("反推目标售价（收款币种/件，留空取历史成交价）", .000001, required=False),
        reverse_unit=option("无实报时的采购单位，如码"),
        reverse_extra=number("无实报时预计整批补价（元，无则填 0）", required=False))),
    "bank_review": ("收款风险复核", dict(
        buyer_name=text("买方法定名称"), buyer_country=text("买方所在国家或地区"),
        paying_bank=option("付款银行全称"), paying_country=option("付款行所在国家或地区"),
        receiving_bank=option("收款银行全称"), receiving_country=option("收款行所在国家或地区"),
        decision=forms.ChoiceField(label="本单处理", choices=[("", "请选择"), ("暂缓放单", "待查，暂缓放单"),
                                                      ("已人工复核", "人工复核完毕，解除本项暂停")]),
        checked_on=date("实际核对日期", required=False), source_version=option("核对的名单、版本日期或记录编号"),
        bank_note=text("待核对的疑点或银行复核依据（勿填账号）", long=True),
        confirmed_review=forms.BooleanField(widget=ExplicitCheck, label="已复核交易主体、所有权关系及银行意见，确认解除本项暂停", required=False))),
    "precheck": ("目的地预检", dict(
        region=forms.ChoiceField(label="核对地区", choices=[("", "请选择")] + [(v, v) for v in
                                                     ("欧盟", "英国大不列颠", "北爱尔兰", "其他")]),
        destination=text("实际进口国家或地区、进口方"),
        wood=choices("木托盘、木箱或垫木", "待确认 有实木 只用加工木材 不使用"),
        composition_note=option("材质与化学品 · 适用要求及检测或供应商依据"),
        packing_note=option("包装责任 · 由谁负责，登记或豁免依据"),
        origin_note=option("原产地与清关单证 · 编码、产地及证明要求"),
        pallet_note=option("木质包装 · 处理标识或无需处理的依据"),
        same_basis=forms.BooleanField(widget=ExplicitCheck, required=False, label="变更目的地、进口方或木包装后，已重新核实沿用的说明"))),
    "contract": ("合同与定金", dict(
        contract=text("合同编号"), amount=number("合同总额", .000001), deposit=number("约定定金"),
        deposit_date=date("定金到期", required=False), balance_date=date("尾款到期"),
        terms=text("议价结论、结算和放单约定", long=True), quote=option("关联报价版本或客户确认依据"))),
    "material": ("备料与采购", dict(
        item=pick("款号"), material=text("物料编号"), name=text("名称、规格及颜色"),
        category=choices("配置", "标准件 选配件 包装材料"), unit=text("采购单位"),
        usage=number("每件用量", .000001), spare=percentage("另备比例 %"),
        spare_pricing=forms.ChoiceField(label="备品计费", required=False, choices=[
            ("", "有备品时请选择"), ("free", "免费，只计入到货量"), ("paid", "按采购单价计费")]),
        vendor=text("供应商"), purchase=text("采购单号"), unit_price=number("采购单价（元）"),
        tax=text("含税、运费与交货地点"), arrival=date("计划到货日"), sequence=count("到料顺序"),
        checks=text("对照样、短码、接头、拷边等验收要求", long=True))),
    "review": ("核对指令", dict(
        decision=choices("核对结果", "退回修改 核对通过"), sample=text("实物样或客户确认凭据"),
        note=text("逐款核对用量、配件、条码和交货条件", long=True),
        buyer_po=option("客户 PO 号"), placed=date("客户下单日", required=False),
        start_box=count("计划首箱编号（由本单逐款顺延）", required=False),
        remarks=text("已核对的包装与印刷要求（每行一条）", long=True, required=False))),
    "reuse": ("跨单转料", dict(
        source_lot=pick("转出单据、物料、余料批号与位置"), material=pick("本单接收物料"),
        amount=number("实转数量（双方物料单位须相同）", .000001), location=text("本单接收位置"),
        evidence=text("复核样板、成色及实物交接依据"),
        checked=forms.BooleanField(widget=ExplicitCheck, label="已核实名称、规格、颜色、单位与实际收货情况，确认转入本单"))),
    "remnant": ("余料盘点", dict(
        material=pick("物料"), tag=text("余料批号或标签号", size=80), bin_name=text("存放位置"),
        day=date("盘点日期", today=True), remaining=number("本批当前余量（按物料原单位）"),
        roll_count=count("相同余长的残卷数", required=False),
        single_length=number("每卷余长（按原单位）", .000001, required=False),
        evidence=text("实点依据、可用情况或更正说明"))),
    "complaint": ("客诉与处理", dict(
        case_no=text("本单客诉编号（每个箱号单独编号）",size=80), box=count("反馈箱号"),
        reported=date("客户反馈日", today=True), affected=count("受影响件数"),
        issue=text("客户反馈和凭据", long=True), contact=text("跟进人"),
        status=choices("处理进度", "待核实 处理中 等客户确认 已结案"), follow_up=date("下次跟进",required=False),
        replacement=count("约定补货件数",0,initial=0), credit=number("约定折让金额（订单币种）",initial=0),
        outcome=option("处理结果、补货单号或客户确认凭据", required_when="结案必填"),
        change=option("重开或更正说明", required_when="结案后修改必填"),
        prior=forms.CharField(required=False,widget=forms.HiddenInput))),
    "lot_link": ("核实用料批次", dict(
        box=count("当前箱号"), through=count("末箱号", required=False),
        receipt=option("收货记录"), cancel=option("撤回原关联"),
        evidence=text("领料及装箱凭据或撤回原因"))),
    "claim": ("供应商整改与追偿", dict(
        receipt=pick("关联收货记录"), issue=text("问题、数量与凭据", long=True),
        remedy=choices("要求", "返工 调换 退货 折价 索赔 其他"),
        contact=text("跟进人"), deadline=date("本次处理期限"),
        status=choices("进展", "待整改 待复验 待追偿 已结案"),
        result_note=option("整改、复验或处理结果", required_when="结案必填"),
        expected=number("要求金额（元）", initial=0), repaid=number("累计实收（元）", initial=0),
        offset=number("累计抵扣（元）", initial=0),
        payment_proof=option("到账或抵扣凭据", required_when="有实收或抵扣时必填"),
        change_note=option("补充说明", required_when="下调金额、结案后修改或差额结案时必填"),
        prior=forms.CharField(required=False, widget=forms.HiddenInput))),
    "stock": ("收货与领料", dict(
        material=pick("物料"), movement=choices("操作", "到货验收 生产领料 余料退库 整批退回"),
        day=date("日期", today=True), amount=number("实点数量", .000001), bad=number("不合格数量", initial=0),
        location=text("存放区或领用工位"), note=text("凭单、质检或差异处理"),
        return_basis=option("退料后低于定额时的实耗差异依据"),
        lot=option("到货批号"), lot_units=count("抽检单位总数（如卷数）", required=False),
        draw_pct=number("约定抽检比例 %", minimum="0.000001", max_value=100, required=False),
        drawn=count("实抽个数", required=False), failed=count("有问题个数", 0, required=False),
        allowed_bad=count("约定允许个数", 0, required=False), inspection_rule=option("检验依据及核对结果"),
        defect_codes=defect_field())),
    "plan": ("工序排期", dict(
        item=pick("款号"), process=text("工序"), station=text("工位或设备组"), operator=text("负责人或班组"),
        start=date("计划开始", today=True), machines=count("并行工位数"), workers=count("安排人数"),
        rate=number("单工位日产量（件）", .000001), sequence=count("工序顺序"),
        note=option("技能要求、补人安排与现场安全提醒"),
        task_sample=option("车间可见的确认样编号或摆放位置"),
        week=forms.ChoiceField(label="每周生产安排", required=False, choices=[
            ("", "每天都排产"), ("周日休", "周日休息"), ("双休", "周六、周日休息")]),
        rest_days=text("停工日期（多个用空格隔开）", required=False, long=True),
        extra_days=text("额外开工日期（多个用空格隔开）", required=False, long=True),
        batch_pieces=count("每工位每次合格件数", required=False),
        daily_cycles=count("每工位白班次数", required=False),
        quota_uplift=number("按白班产能上浮 %（0–10，与每日目标二选一）", max_value=10, required=False),
        day_target=count("本工序每日目标件数", required=False))),
    "report": ("生产日报", dict(
        plan=pick("工序"), day=date("生产日期", today=True), operator=text("记录人或班组"),
        hours=number("投入总人时", .000001), good=count("合格件数", 0), bad=count("不良件数", 0),
        waste=number("报废耗料"), used=number("实际投入用料（同单位）"),
        note=option("窝工、堵点、物料摆放、下一步及改进"),
        usage_reason=option("耗料差异原因"),
        report_kind=forms.ChoiceField(label="本次产量性质", required=False,
            choices=[("", "未区分"), ("首报", "首报 · 本批首次报工"), ("返工", "返工 · 仅处理首报不良件")]),
        first_report=forms.ChoiceField(label="返工对应的首报（仅返工时选择）", required=False,
            error_messages={"invalid_choice": "请核对可用首报及未转合格数。"}),
        usage_material=option("物料编号"), usage_unit=option("库存单位"), usage_lot=option("验收批号"),
        usage_other=text("同批成品的其他物料（每行一种）", long=True, required=False),
        usage_confirm=forms.BooleanField(required=False, label="已核对实物、验收批号和领料记录，上方投入只计本次新增领用，不重复计入转序用料"))),
    "quality": ("出货抽检", dict(
        standard_check=forms.BooleanField(label="标准抽检 · 逐项记录，最重箱 ≤16 kg，本单更严时从严；本款启用后沿用并固定接头上限", required=False),
        joint_limit=count("每件约定最多接头数（无接头填 0）", 0, required=False),
        joint_max=count("实查单件最多接头数", 0, required=False),
        item=pick("款号"), day=date("检查日期", today=True), checked=count("抽检件数"),
        defects=count("不合格件数", 0), decision=choices("结论", "待返工 复检通过 通过"),
        note=text("确认样、色差、接头、短码、标签及处理结果", long=True),
        checked_proof=forms.MultipleChoiceField(label="仅勾选本款实查合格的产前样核对点，放行须逐项通过",
                                                required=False, widget=forms.CheckboxSelectMultiple),
        scan_code=option("实扫单件条码"), scan_carton_code=option("实扫外箱条码"),
        measured_gross=number("最重一箱实测毛重（kg）", .000001, required=False),
        **{key: forms.ChoiceField(label=label, required=False, choices=[
            ("", "请选择"), ("符合", "符合"), ("不符合", "不符合"), ("不适用", "不适用")
        ]) for key, label in CHECKS.items()})),
    "pack": ("装箱清单", dict(
        item=pick("款号"), first=count("首箱编号"), length=number("长 cm", .01), width=number("宽 cm", .01),
        height=number("高 cm", .01), net=number("每满箱净重 kg", .000001), gross=number("每满箱毛重 kg", .000001),
        tail_net=number("尾箱净重 kg", required=False), tail_gross=number("尾箱毛重 kg", required=False),
        volume=number("可用柜容 m³", required=False), marks=text("唛头与连续箱号确认凭据"))),
    "ship": ("订舱与出运", dict(
        stage=choices("进度", "已订舱 已报关 已出运 已交提单副本"), day=date("日期", today=True),
        ref=text("订舱号、报关号或提单号"), note=text("货代、口岸、发票或单据核对依据"))),
    "settle": ("核对采购付款", dict(
        transaction_ref=pick("已登记的实际支出（按订单币种）"), target_bill=pick("关联采购单或撤回"),
        amount_cny=number("凭证折合人民币金额（人民币单留空）", .000001, required=False),
        basis=text("核对凭据、折算依据或撤回原因"))),
    "payable": ("供应商账期", dict(
        purchase_group=pick("供应商与采购单（括号内为物料参考金额）"),
        total_cny=number("双方约定应付总额（元）", .000001), advance=number("定金金额（元，无则填 0）"),
        advance_due=date("定金到期日", required=False),
        credit_days=forms.IntegerField(label="全部验收合格后多少个自然日内付尾款", min_value=0, max_value=3650),
        terms_proof=text("付款约定、凭据或改动原因", long=True))),
    "cash_review": ("放单后复核", dict(
        received_total=number("银行核实的本单累计实收净额（已扣客户退款）"),
        statement=text("复核依据或对账单编号（不要填银行账号）"),
        confirmed=forms.BooleanField(widget=ExplicitCheck, label="已逐笔核对以下到账和退款，确认记录相符"))),
    "payment": ("到账与支出", dict(
        direction=choices("方向", "客户到账 客户退款 实际支出"), day=date("记账日", today=True),
        amount=number("金额（本单币种）", .000001), ref=text("银行流水或凭证编号"), note=text("用途和核对依据"),
        expense_type=forms.ChoiceField(label="费用类别", required=False, choices=[("", "不分类")] +
            [(label, label) for label in "货代 拖车 过磅 报关 装柜劳务 工资 包材 银行费用 税费 其他".split()]),
        container_no=option("柜号或装运批号"), expense_budget=number("本笔原预计金额（本单币种）", required=False),
        expense_lines=text("分项金额和用途（每行一项）", required=False, long=True),
        evidence=option("凭证文件名或存放位置"))),
    "bl_collection": ("登记尾款催收", dict(
        copy_id=forms.IntegerField(label="副本交付记录号", min_value=1, widget=forms.HiddenInput),
        requested_on=date("实际催收日", today=True), request_proof=text("催收方式和凭据编号"),
        requested=forms.BooleanField(widget=ExplicitCheck, label="已向客户交付此提单副本并催收尾款"))),
    "release": ("放单确认", dict(
        channel=choices("方式", "寄正本 电放"), proof=text("业务与财务确认记录"),
        confirm=forms.BooleanField(widget=ExplicitCheck, label="已逐笔核对银行实际到账和退款、提单与收件人，确认登记放单决定"))),
}
DUTIES = {"design": "录入款式", "material": "采购备料", "review": "核对指令", "stock": "仓库收发", "report": "生产日报", "payment": "财务对账"}
DUTIES["reconcile"] = "业务核销（可查看本单流水、应收与供应商应付）"
SECTIONS["assign"] = ("分配工作", dict(member=text("同事的完整内部用户名"),
    duty=forms.ChoiceField(label="仅开放本单工作", choices=list(DUTIES.items())),
    method=choices("操作", "分配 撤回")))


SECTIONS["draft"] = ("生成报价草稿", dict(cost=pick("选用已算好的成本"), valid=date("报价与成本依据有效至"), confirm=forms.BooleanField(widget=ExplicitCheck, label="已核对供应商报价、数量和有效期，只生成内部草稿")))


ATTRIBUTES = attribute_fields()
SECTIONS["design"][1].update(ATTRIBUTES)
FEE_FIELDS = []
for slot in SLOTS:
    fields = {
        f"fee_name_{slot}": forms.ChoiceField(label=f"工艺 {slot}", required=False,
            choices=[("", "未填写")] + [(value,value) for value in PROCESSES]),
        f"fee_basis_{slot}": forms.ChoiceField(label=f"工艺 {slot} 计费方式", required=False,
            choices=[("", "请选择")] + [(value,value) for value in BASES]),
        f"fee_price_{slot}": number(f"工艺 {slot} 加价（元）", .000001, required=False),
    }
    FEE_FIELDS.extend(fields)
    SECTIONS["cost"][1].update(fields)


EXTRAS = {
    "report": ("首报与返工 · 用料归属 · 按物料和验收批号核对（选填）",
               "每批首次报工选首报，返修时选返工并关联原首报。没有新增耗料请填投入、报废均为 0，不重复填原用量。"
               "未区分的记录只计入报工统计。"
               "上方投入与报废对应第一种物料。其他物料每行填：物料编号 | 库存单位 | 验收批号 | 投入 | 报废。"
               "同一物料分批请按实际产量分开报工，勿重复填产量。无法归属时整栏留空，按未分配记录。",
               ("report_kind", "first_report", "usage_material", "usage_unit", "usage_lot", "usage_other", "usage_confirm")),
    "design": ("款式分类 · 材质、工艺、规格和主题",
               "保留上方原文，另填核实过的数字，带宽按毫米。每卷长度可用米或码。不确定的项目留空。",
               tuple(ATTRIBUTES)),
    "quality": ("逐项核对确认样、工艺、条码和箱重",
                "通过或复检通过前，有条码的款式请填写实扫值，有限重的订单请填最重一箱的毛重。标准抽检请填接头两项、逐项结果及箱重，核对箱唛。开始填写逐项检查后，请填完整。发现问题可先记待返工。",
                ("joint_limit", "joint_max", *CHECK_FIELDS)),
    "stock": ("到货批次与抽检 · 按约定比例向上取整",
              "按约定抽卷、件或箱，实点和不合格数量仍用库存单位。超限待复检，暂不入库。复检用原批号，同一物料后续到货继续逐批登记。整批退回时在此只填原批号，上面写原实点量、交接位置和退回凭据。",
              ("lot", "lot_units", "draw_pct", "drawn", "failed", "allowed_bad", "inspection_rule", "defect_codes")),
    "lead": ("按零售价和费用反推采购价",
             "填零售价和依据后，选一种算法。已知采购占比时只填上下限。逐项扣费时留空占比，填完下面各项，没有的费用填 0。售价与运费按同一件、同一币种。毛利与渠道费都按未税售价算，勿重复扣除。仅为询价假设。",
             ("retail", "source_price", "low", "high", "price_tax", "retail_min", "retail_max",
              "channel_fee", "overseas", "domestic", "import_duty", "duty_base")),
    "payment": ("实际支出 · 柜号、拆分和预算对照",
                "只在方向为「实际支出」时填写。每行先写金额，再空一格写用途或人员代号。分项合计必须等于流水金额，不会再次计入支出。未估过价请留空。",
                ("expense_type", "container_no", "expense_budget", "expense_lines", "evidence")),
    "plan": ("车间任务单 · 确认样、每日目标与休息日",
             "确认样位置对本单日报人员可见。每日目标与上浮比例都留空时采用工位总日产量。上浮按工位总日产量计算后舍去小数，今日定额不超日初余量。停工和额外开工按年-月-日填写，可用于检修或调休。白班按单工位日产量计算。可按实测带宽校验，如 63mm 每次 6 卷、25mm 每次 7 卷，次数与件数相乘应等于单工位日产量，按卷排产时一卷计一件。",
             ("batch_pieces", "daily_cycles", "task_sample", "day_target", "quota_uplift", "week", "rest_days", "extra_days")),
    "cost": ("到厂费用与反推采购上限",
             "供应商另列税费与到厂运费时，请核对是否已填在其他费用里。需要反推采购上限时选择「反推估价」，按历史价试算时目标价留空。",
             ("arrival_costs", "target", "reverse_unit", "reverse_extra")),
    "offer": ("换算每码含税到厂价与厂家评分",
              "公斤报价可填实测码数，或同时填带宽和克重。按卷报价填每卷米数。报价未含的税费、运费请分别填整批金额，确实没有填 0，别重复计入补价。测算成本时可选择带入。",
              ("yards_per_kg", "width_mm", "gsm", "roll_metres", "inbound", "charge_tax", "design_stars", "response_stars")),
}


def invoice_form(snapshot, currency, data=None):
    records = snapshot["groups"]["invoice_info"]
    form = step_form("invoice_info", {}, data, initial=records[-1].details if records else {})
    for code, row in snapshot["items"].items():
        d = row.details
        form.fields[f"sale_{row.pk}"] = number(
            f'{code} · {d["name"]} · {d["qty"]} 件 · 成交单价（{currency}/件）', .000001)
    return form


class _ReleaseForm(forms.Form):
    def clean(self):
        data = super().clean()
        if hasattr(self.data, "getlist") and any(len(self.data.getlist(k)) > 1 for k in self.fields):
            raise forms.ValidationError("放单或复核信息重复，请重新核对。")
        return data


class _MaterialStockForm(forms.Form):
    def clean(self):
        data = super().clean()
        if hasattr(self.data, "getlist"):
            repeated = [name for name in self.fields if name != "defect_codes" and len(self.data.getlist(name)) > 1]
            if repeated:
                # Do not carry the last price choice, quantity or lot into a retry.
                self.data = self.data.copy()
                for name in repeated:
                    self.data.pop(name)
                    self.add_error(name, "此项重复提交，请核对原始单据后重新填写。")
        return data


class _ReportForm(forms.Form):
    def clean(self):
        data = super().clean()
        if hasattr(self.data, "getlist") and any(len(self.data.getlist(k)) > 1 for k in self.fields):
            raise forms.ValidationError("用料归属或日报字段重复，请重新核对。")
        if ("usage_rows" in self.data or "usage_checked" in self.data
                or self.data.get("usage_confirm") not in (None, "", "on")):
            raise forms.ValidationError("用料归属请通过本单日报填写。")
        return data


def step_form(kind, selections, data=None, initial=None, *, allow_allocation=False):
    base = _ReportForm if kind == "report" else forms.Form
    if kind in ("bank_review", "release", "cash_review", "bl_collection"):
        base = _ReleaseForm
    elif kind in ("material", "stock"):
        base = _MaterialStockForm
    if kind == "cost":
        from .trade_roll_cost import ROLL_KEYS, RollForm, configure
        if ROLL_KEYS.intersection(data if data is not None else (initial or {})):
            base = RollForm
    form = type("TradeForm", (base,), SECTIONS[kind][1].copy())(data=data, initial=initial)
    if kind == "cost" and base is RollForm:
        configure(form)
    if kind == "payment" and allow_allocation:
        form.fields["receipt_total"] = number("一笔到账分给多单时，填整笔到账金额", .000001, required=False)
    if kind == "lead":
        form.fields["next_date"].required_when = "暂停或拒绝联系时不保存日期，其他进展必填"
        form.fields["action"].required_when = "暂停或拒绝联系时可留空，其他进展必填"
    if kind == "lead" and (selections.get("buyer_record") or (data and data.get("buyer_record"))):
        form.fields["buyer_record"] = forms.ChoiceField(
            label="获客统计用的客户档案（按共享客户身份选择，选填，留空沿用原记录）", required=False,
            error_messages={"invalid_choice": "请在签约前选择有效的客户档案，或留空。"})
    if kind == "complaint":
        form.fields["follow_up"].required_when = "未结案必填，结案不保存"
    if kind in ("proof", "claim", "complaint","trial", "precheck", "bank_review"):
        form.auto_id = "id_" + kind + "_%s"
    if kind == "quality" and not selections.get("checked_proof"):
        form.fields.pop("checked_proof")
    if kind == "cost":
        form.fields["offer"].required = False
        form.fields["offer"].error_messages["invalid_choice"] = "请重新选择本单当前款式的有效供应商报价。"
    if kind == "draft":
        form.fields["cost"].error_messages["invalid_choice"] = "请选择本单的供应商实报。反推估价不能生成正式报价草稿。"
    if kind == "settle" and selections.get("split_bills"):
        form.extra_title = "分到多张采购单"
        form.extra_note = "上方选择分到多张采购单，再按付款凭据填写各单金额。只填同一供应商，合计须等于整笔人民币金额。无关的单留空。"
        form.extra_names = tuple(selections["split_bills"])
        for key, bill in selections["split_bills"].items():
            form.fields[key] = number(f'{bill["label"]}（待付 {bill["open"]} 元）', .000001, required=False)
        form.extra_inputs = [form[key] for key in form.extra_names]
        form.extra_open = form["target_bill"].value() == "split" or any(
            field.value() not in ("", None) for field in form.extra_inputs)
    if kind in EXTRAS:
        form.extra_title, form.extra_note, form.extra_names = EXTRAS[kind]
        if getattr(form, "is_roll", False) and not form.is_roll_reverse:
            form.extra_title = "供应商另列到厂费用"
            form.extra_note = "另列税运费仅计一次。若选已含，请在核算依据里说明计入何处。"
            form.extra_inputs = [form["arrival_costs"]]
        else:
            form.extra_inputs = [form[name] for name in form.extra_names]
        form.extra_open = (kind == "cost" and (form.is_bound or form["source"].value() == "反推估价")) or any(
            f.value() not in (None, "", []) for f in form.extra_inputs) or (kind == "design" and form.is_bound)
    if kind == "cost":
        form.extra_names = (*form.extra_names, *FEE_FIELDS)
        form.fee_rows = [[form[key] for key in FEE_FIELDS[i:i+3]] for i in range(0, len(FEE_FIELDS), 3)]
        form.fee_open = form.is_bound or any(form[k].value() not in (None, "") for k in FEE_FIELDS)
        form.more_fees = any(form[k].value() not in (None, "") for k in FEE_FIELDS[9:])
    for key, values in selections.items():
        if key in form.fields and isinstance(form.fields[key], forms.ChoiceField):
            form.fields[key].choices = values if isinstance(form.fields[key], forms.MultipleChoiceField) else [("", "请选择")] + values
    if kind == "plan" and "machine" in selections:
        # Keep this out of the automatic single-choice defaults and reusable route data.
        form.fields["machine"] = forms.ChoiceField(
            label="指定设备（不改变并行工位数）", required=False,
            choices=[("", "按工位排期，不指定设备")] + selections["machine"],
            error_messages={"invalid_choice": "设备记录已更新或不可用，请重新选择并核对。"})
    if kind == "transit":
        for key in ("insurer", "policy_ref"):
            form.fields[key].required_when = "选择“已取得保单”时必填"
    elif kind == "transport":
        for key in ("truck", "warehouse", "gate_ticket"):
            form.fields[key].required_when = "填写“实际进仓”时必填"
        for key in ("weighed", "weight_kg", "weight_ticket"):
            form.fields[key].required_when = "过磅时间、重量和磅单号填一项就要填齐"
    elif kind == "pack":
        for key in ("tail_net", "tail_gross"):
            form.fields[key].required_when = "最后一箱未装满时必填"
    return form

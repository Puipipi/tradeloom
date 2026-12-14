"""Labelled form fields shared by the order file and the limited task view."""
from decimal import Decimal
from datetime import date as calendar_date
from django.core.validators import MinValueValidator, MaxValueValidator
from django import forms
from django.utils import timezone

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


def date(label, *, required=True, today=False):
    return forms.DateField(validators=[MinValueValidator(calendar_date(2000,1,1)), MaxValueValidator(calendar_date(2100,12,31))], label=label, required=required, initial=timezone.localdate if today else None,
                           widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))


def option(label):
    return text(label, required=False)


def pick(label):
    return forms.ChoiceField(label=label)


def percentage(label, required=True):
    return number(label, max_value=100, required=required)


class NewOrder(forms.Form):
    number = text("内部单号或询盘编号", size=80)
    customer = text("客户简称或代号", size=160)
    market = text("目的市场", size=80, required=False)
    due = date("预计交货日")
    currency = choices("收款币种", " ".join(CURRENCIES))


# Order of sections is the guided path, not a requirement to complete optional analyses.
SECTIONS = {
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
        source_price=option("价格依据及采集日期"))),
    "design": ("款式与包装", dict(
        item=text("款号或 SKU", size=120), name=text("品名"), customer_part=option("客户货号"),
        request=text("客户原话", long=True), spec=text("工厂看得懂的做法与计量单位", long=True),
        color=text("色号或颜色样板"), width=option("带宽和材质"), length=option("单卷长度与单位"),
        qty=count("订单数量（件）"), per_box=count("每箱件数"), code=option("单件条码"),
        carton_code=option("外箱条码"), paper=option("纸质、纸管、圆片及胶袋"), print_note=option("印刷范围与唛头"),
        options=option("选配与特殊要求"), sample=text("确认样编号、图片或原件位置"),
        file=option("生产指令单号或附件位置"), feasibility=option("新品设计来源、试做结果与难点"))),
    "offer": ("供应商比选", dict(
        item=pick("款号"), vendor=text("供应商简称"), position=choices("合作关系", "固定 备选 新厂"),
        reference=text("询价依据和日期"), unit=text("采购单位"), price=number("单价（元）", .000001),
        tax=choices("报价口径", "含税含运 含税不含运 不含税含运 不含税不含运 待确认"),
        moq=number("最低起订量"), need=number("实际需要量", .000001),
        extra=number("不足起订量的补价和其他费用（元）", required=False),
        lead=count("交货天数", 0), quality=choices("品质记录", "未验证 稳定 需复核 退过货"),
        priority=choices("客户优先考虑", "品质 价格 交期 设计"), reliability=option("配合度、产能、交期和历史表现"),
        novelty=option("新样、优势和短板"))),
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
        source=choices("工厂单价依据", "供应商实报 反推估价"), basis=text("税费口径、汇率日期与选厂理由"))),
    "contract": ("合同与定金", dict(
        contract=text("合同编号"), amount=number("合同总额", .000001), deposit=number("约定定金"),
        deposit_date=date("定金到期", required=False), balance_date=date("尾款到期"),
        terms=text("议价结论、结算和放单约定", long=True), quote=option("关联报价版本或客户确认依据"))),
    "material": ("备料与采购", dict(
        item=pick("款号"), material=text("物料编号"), name=text("名称、规格及颜色"),
        category=choices("配置", "标准件 选配件 包装材料"), unit=text("采购单位"),
        usage=number("每件用量", .000001), spare=percentage("另备比例 %"),
        vendor=text("供应商"), purchase=text("采购单号"), unit_price=number("采购单价（元）"),
        tax=text("含税、运费与交货地点"), arrival=date("计划到货日"), sequence=count("到料顺序"),
        checks=text("对照样、短码、接头、拷边等验收要求", long=True))),
    "review": ("核对指令", dict(
        decision=choices("核对结果", "退回修改 核对通过"), sample=text("实物样或客户确认凭据"),
        note=text("逐款核对用量、配件、条码和交货条件", long=True))),
    "stock": ("收货与领料", dict(
        material=pick("物料"), movement=choices("操作", "到货验收 生产领料 余料退库"),
        day=date("日期", today=True), amount=number("实点数量", .000001), bad=number("不合格数量", initial=0),
        location=text("存放区或领用工位"), note=text("凭单、质检或差异处理"))),
    "plan": ("工序排期", dict(
        item=pick("款号"), process=text("工序"), station=text("工位或设备组"), operator=text("负责人或班组"),
        start=date("计划开始", today=True), machines=count("并行工位数"), workers=count("安排人数"),
        rate=number("单工位日产量（件）", .000001), sequence=count("工序顺序"),
        note=option("技能要求、补人安排与现场安全提醒"))),
    "report": ("生产日报", dict(
        plan=pick("工序"), day=date("生产日期", today=True), operator=text("记录人或班组"),
        hours=number("投入总人时", .000001), good=count("合格件数", 0), bad=count("不良件数", 0),
        waste=number("报废耗料"), used=number("实际投入用料（同单位）"),
        note=option("窝工、堵点、物料摆放、下一步及改进"))),
    "quality": ("出货抽检", dict(
        item=pick("款号"), day=date("检查日期", today=True), checked=count("抽检件数"),
        defects=count("不合格件数", 0), decision=choices("结论", "待返工 复检通过 通过"),
        note=text("确认样、色差、接头、短码、标签及处理结果", long=True))),
    "pack": ("装箱清单", dict(
        item=pick("款号"), first=count("首箱编号"), length=number("长 cm", .01), width=number("宽 cm", .01),
        height=number("高 cm", .01), net=number("每满箱净重 kg", .000001), gross=number("每满箱毛重 kg", .000001),
        tail_net=number("尾箱净重 kg", required=False), tail_gross=number("尾箱毛重 kg", required=False),
        volume=number("可用柜容 m³", required=False), marks=text("唛头与连续箱号确认凭据"))),
    "ship": ("订舱与出运", dict(
        stage=choices("进度", "已订舱 已报关 已出运 已交提单副本"), day=date("日期", today=True),
        ref=text("订舱号、报关号或提单号"), note=text("货代、口岸、发票或单据核对依据"))),
    "payment": ("到账与支出", dict(
        direction=choices("方向", "客户到账 客户退款 实际支出"), day=date("记账日", today=True),
        amount=number("金额（本单币种）", .000001), ref=text("银行流水或凭证编号"), note=text("用途和核对依据"))),
    "release": ("放单确认", dict(
        channel=choices("方式", "寄正本 电放"), proof=text("业务与财务确认记录"),
        confirm=forms.BooleanField(label="已核对实收款、提单与收件人，确认登记放单决定"))),
}
DUTIES = {"design": "录入款式", "material": "采购备料", "review": "核对指令", "stock": "仓库收发", "report": "生产日报", "payment": "财务对账"}
SECTIONS["assign"] = ("分配工作", dict(member=text("同事的完整内部用户名"),
    duty=forms.ChoiceField(label="仅开放本单工作", choices=list(DUTIES.items())),
    method=choices("操作", "分配 撤回")))


SECTIONS["draft"] = ("生成报价草稿", dict(cost=pick("选用已算好的成本"), valid=date("报价与成本依据有效至"), confirm=forms.BooleanField(label="已核对供应商报价、数量和有效期，只生成内部草稿")))


def step_form(kind, selections, data=None, initial=None):
    form = type("TradeForm", (forms.Form,), SECTIONS[kind][1].copy())(data=data, initial=initial)
    for key, values in selections.items():
        if key in form.fields and isinstance(form.fields[key], forms.ChoiceField):
            form.fields[key].choices = [("", "请选择")] + values
    return form

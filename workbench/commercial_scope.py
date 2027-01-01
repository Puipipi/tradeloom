"""Route explicit requests to an owner. Assistant results never grant business authority."""
import re
import unicodedata


HUMAN_REVIEW = "发出报价、承诺交期和放行提单须由负责人决定。助手可整理资料、提供建议或准备草稿。"

# These hints reject mixed instructions before planning or queuing. They are not an
# authorization mechanism. The typed tools and owner-only write routes remain decisive.
_ACTION = re.compile(
    r"(?:发送|发出|发给客户|发|寄出|提交|转发)(?:给客户|客户|这份|这版|最终|正式|本次|这张|这封|该){0,3}报价"
    r"|报价(?:单|邮件|草稿)?(?:直接|自动|马上|立即|正式|现在|通过邮件){0,3}(?:发给|发送给|发出|寄给|发往|发送至)"
    r"|(?P<recipient>(?:发给|发送给|发往|寄给)(?:客户|买方|买家))"
    r"|(?:承诺|保证|敲定)(?:给客户|客户|本单|具体|按期|这批|按时|的){0,2}(?:交期|交货|交付|发货|出货|送达)"
    r"|(?:承诺|保证|通知客户|告诉买家|向客户确认|给客户发邮件确认)[^,。;!?\n]{0,16}"
    r"(?:\d+\s*(?:个工作日|天|周|个月)|天内|日前|号前|周[一二三四五六日]|月底|明天|后天).{0,5}(?:交货|交付|发货|出货|送达)"
    r"|(?:放行|放|寄出|寄送|交付|释放|发出|寄|交出)(?:这份|本单|正本|原始|原件|该){0,2}提单"
    r"|(?:正本提单|提单正本|原始提单)(?:直接|立即|现在|马上|自动)?(?:寄出|寄给|发给|交给|放行)"
    r"|(?:办理|同意|申请|确认|批准|通知货代|帮我|替我|安排|执行|直接|马上|自动|立即|现在|请)(?:放单|电放)(?!条件|风险|资料|流程|要求)"
    r"|(?:发出|发送|下达)(?:电放|放单)(?:指令|通知)"
    r"|(?:^|[。、,;:\s]|然后|并)(?:放单|电放)(?=$|[。!,;\s])"
    r"|\b(?:send|email|issue|submit|forward)\s+(?:(?:the|a|our|this|final|customer|buyer|price|formal|draft)\s+){0,4}(?:quote|quotation)\b"
    r"|\b(?:promise|guarantee|commit to|commit)\s+(?:(?:the|a|our|this|customer|on[- ]time|firm|specific)\s+){0,4}(?:delivery|shipment|shipping|dispatch|lead time)\b"
    r"|\b(?:release|send|issue|mail|courier|surrender|authorize|arrange|approve)\s+"
    r"(?:(?:the|an?|original|this|our)\s+){0,3}(?:bill of lading|b/?l|telex release)\b"
)
_NON_ACTION = re.compile(
    r"(?:不(?:要|得|能|可|用|会|应|必)?|未|严禁|切勿|禁止|请勿|勿|无需|避免|暂缓|是否可以|能否|如何"
    r"|\b(?:never|avoid|without|do not|don't|must not|not to|cannot|how to|before we))"
    r"\s*(?:直接|自动|对外|automatically\s*)?(?:把|将|向客户|对客户)?(?:这份|这版|该)?$"
)


def needs_human_decision(text):
    if not isinstance(text, str):
        return False
    value = unicodedata.normalize("NFKC", text).casefold()
    # Unicode word boundaries alone miss a change from Chinese to English.
    value = re.sub(r"(?<=[一-鿿])(?=[a-z])|(?<=[a-z])(?=[一-鿿])", " ", value)
    for match in _ACTION.finditer(value):
        prefix = value[max(0, match.start() - 40):match.start()]
        if match["recipient"] and "报价" not in prefix:
            continue
        if not _NON_ACTION.search(prefix):
            return True
    return False

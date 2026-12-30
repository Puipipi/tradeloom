"""Inspect a saved public page without fetching, storing, or rendering its contents."""
from html.parser import HTMLParser
import re


MAX_BYTES = 1024 * 1024


class PageFacts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.head = self.title = self.page = False
        self.ignored = 0
        self.headings = 0
        self.titles = self.nonempty_titles = self.descriptions = self.canonicals = 0
        self.blocked = False
        self.images = self.missing_alt = self.empty_alt = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("template", "noscript", "svg"):
            self.ignored += 1
        if self.ignored:
            return
        if tag in ("head","html","body"):
            self.page = True
        if tag == "head":
            self.head = True
        if tag == "body":
            self.head = self.title = False
        attr = {k:(v or "").strip().casefold() for k,v in attrs}
        if tag == "title" and self.head:
            self.titles += 1
            self.title = True
        if tag == "meta":
            name, content = attr.get("name"), attr.get("content","")
            if name in ("robots","googlebot") and {"noindex","none"}.intersection(re.split(r"[\s,]+",content)):
                self.blocked = True
            if self.head and name == "description" and content:
                self.descriptions += 1
        if self.head and tag == "link" and "canonical" in attr.get("rel","").split() and attr.get("href"):
            self.canonicals += 1
        if tag == "h1":
            self.headings += 1
        if tag == "img":
            self.images += 1
            self.missing_alt += "alt" not in attr
            self.empty_alt += attr.get("alt") == ""

    def handle_data(self, data):
        if not self.ignored and self.title and data.strip():
            self.nonempty_titles += 1
            self.title = False

    def handle_endtag(self, tag):
        if tag in ("template", "noscript", "svg"):
            self.ignored = max(0,self.ignored-1)
        if not self.ignored and tag in ("head","title"):
            self.title = False
            if tag == "head":
                self.head = False


def inspect_page(upload):
    if not upload or not upload.name.lower().endswith((".html", ".htm")) or upload.size > MAX_BYTES:
        raise ValueError("请选择一份不超过 1 MB 的公开网页文件。")
    facts = PageFacts()
    try:
        source = upload.read(MAX_BYTES+1).decode("utf-8-sig")
        if "\0" in source:
            raise ValueError
        facts.feed(source)
        facts.close()
    except (ValueError, AssertionError):
        raise ValueError("无法读取，请将网页另存为 UTF-8 格式的 HTML。") from None
    if not facts.page:
        raise ValueError("未识别到完整网页，请保存整个页面后再检查。")
    checks = [
        ("允许收录", "发现禁止收录标记。若页面应公开展示，请核对发布设置。" if facts.blocked
         else "未发现禁止收录标记。仍需到搜索平台核实。"),
        ("页面标题", "已填写" if facts.titles == facts.nonempty_titles == 1
         else "请只保留一个标题，写清品名、材质和用途。"),
        ("主标题", "有一个一级标题，请核对是否对应当前实物。" if facts.headings == 1 else
         f"发现 {facts.headings} 个一级标题，请用明确的商品主标题区分相近款式。"),
        ("搜索摘要", "已填写" if facts.descriptions == 1
         else "请用一段简短介绍说明这款产品的特点。"),
        ("首选页面地址", "有多个地址，请核对。" if facts.canonicals > 1 else
         "已填写，请核对指向的页面。" if facts.canonicals else "没有指定。多个网址展示同一款时可指定一个首选地址。"),
        ("图片说明", f"共 {facts.images} 张，缺少说明属性 {facts.missing_alt} 张，说明留空 {facts.empty_alt} 张。"
         "商品图片建议描述颜色和工艺，纯装饰图片可以留空。"),
    ]
    return checks

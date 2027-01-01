"""Preview-only sales notes. No delivery, tracking, model calls or address lookup."""
from django import forms

from .customer_draft_choice import PURPOSES, TONES


# Warm optional preface, product-specific topic and one bounded question.
PHRASES = {
    "zh": {
        "warm": "祝您近来一切顺利。", "new": "想向您介绍一款新品：{item}。",
        "update": "想和您核对一下{item}的资料需求。",
        "specs": "您想先了解哪些规格？", "colours": "有哪些颜色是您想优先了解的？",
        "samples": "您想了解如何看样吗？", "swatches": "您需要色卡信息吗？",
        "timing": "什么时候方便您了解详情？", "pause": "您希望我们暂缓这类更新吗？",
    },
    "en": {
        "warm": "I hope you’re doing well.", "new": "I’d like to introduce a new product: {item}.",
        "update": "I’m checking what information you need about {item}.",
        "specs": "Which specifications would you like to see?", "colours": "Which colours interest you most?",
        "samples": "Would you like information about samples?", "swatches": "Would colour swatch details help?",
        "timing": "When would it be convenient to discuss this?", "pause": "Would you prefer a pause in updates?",
    },
    "es": {
        "warm": "Espero que se encuentre bien.", "new": "Me gustaría presentarle una novedad: {item}.",
        "update": "Quisiera saber qué información necesita sobre {item}.",
        "specs": "¿Qué especificaciones le interesan?", "colours": "¿Qué colores prefiere?",
        "samples": "¿Le interesa recibir información sobre muestras?", "swatches": "¿Le interesa la carta de colores?",
        "timing": "¿Cuándo le vendría bien hablar de ello?", "pause": "¿Prefiere que hagamos una pausa en los envíos?",
    },
    "fr": {
        "warm": "J’espère que vous allez bien.", "new": "Je souhaite vous présenter une nouveauté : {item}.",
        "update": "Je souhaite savoir quelles informations vous seraient utiles sur ce produit : {item}.",
        "specs": "Quelles caractéristiques souhaitez-vous connaître ?", "colours": "Quelles couleurs préférez-vous ?",
        "samples": "Souhaitez-vous des précisions sur les échantillons ?", "swatches": "Un nuancier vous serait-il utile ?",
        "timing": "Quand pourrions-nous en discuter ?", "pause": "Préférez-vous suspendre ces messages pour le moment ?",
    },
}


TEXTS = {
    "zh": ("您好", "新品介绍", "商品资料更新",
           "想向您介绍一款新品：{item}。如有兴趣，您希望先了解哪些规格或颜色？",
           "关于{item}，您还需要更新的规格资料或样品信息吗？",
           "如不希望再收到此类消息，请告知。"),
    "en": ("Hello", "New product", "Product information",
           "I'd like to introduce {item}. Which sizes or colours would you like to see?",
           "Would you like updated specifications or sample information for {item}?",
           "Please let me know if you prefer not to receive further updates."),
    "es": ("Hola", "Nuevo producto", "Información del producto",
           "Me gustaría presentarle un nuevo producto: {item}. ¿Qué medidas o colores le interesan?",
           "¿Le gustaría recibir información actualizada sobre las especificaciones o muestras de {item}?",
           "Si prefiere no recibir más novedades, por favor indíquemelo."),
    "fr": ("Bonjour", "Nouveau produit", "Informations produit",
           "Je souhaite vous présenter ce nouveau produit : {item}. Quelles tailles ou couleurs vous intéressent ?",
           "Souhaitez-vous des précisions sur les caractéristiques ou les échantillons de ce produit : {item} ?",
           "Si vous ne souhaitez plus recevoir de nouvelles, merci de me le signaler."),
}


def preferred_language(profile):
    name = str(profile.details.get("language", "")).strip().casefold().replace("_", "-")
    return {"英语":"en", "英文":"en", "english":"en", "中文":"zh", "汉语":"zh",
            "西班牙语":"es", "español":"es", "法语":"fr", "français":"fr"}.get(name, name.split("-")[0])


class UpdateDraftForm(forms.Form):
    locale = forms.ChoiceField(label="草稿语言",
        choices=[("", "请选择"), ("zh", "中文"), ("en", "英语"), ("es", "西班牙语"), ("fr", "法语")])
    topic = forms.ChoiceField(label="主题", choices=[("new","新品介绍"), ("update","更新资料")])
    sku = forms.CharField(label="本人的在用 SKU 编码（仅核对，不写入草稿）", max_length=120)
    product = forms.RegexField(label="可对外使用的品名（请按所选语言填写）", max_length=160,
        regex=r"^[^\x00-\x1f\x7f\u2028\u2029]+\Z", error_messages={"invalid":"品名请写在一行。"})

    purpose = forms.ChoiceField(label="AI 提问方向（仅用于 AI 辅助）", choices=PURPOSES, required=False)
    tone = forms.ChoiceField(label="AI 语气", choices=TONES, required=False)

    def __init__(self, owner, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.owner = owner

    def clean_sku(self):
        from workbench.models import OwnerSku
        code = self.cleaned_data["sku"]
        if not OwnerSku.objects.filter(owner=self.owner, active=True, sku=code).exists():
            raise forms.ValidationError("请核对本人在用的商品编码及大小写。")
        return code

    def preview(self, selection=None):
        data = self.cleaned_data
        greeting, new, update, intro, follow, stop = TEXTS[data["locale"]]
        title, body = (new, intro) if data["topic"] == "new" else (update, follow)
        if selection:
            phrases = PHRASES[data["locale"]]
            parts = [phrases["warm"]] if selection["opening"] == "warm" else []
            parts.extend([phrases[data["topic"]], phrases[selection["ask"]]])
            body = ("" if data["locale"] == "zh" else " ").join(parts)
        return {"subject":title + " · " + data["product"],
                "body":"\n\n".join([greeting + ("，" if data["locale"]=="zh" else ","),
                                      body.format(item=data["product"]), stop])}

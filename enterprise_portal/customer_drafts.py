"""Preview-only sales notes. No delivery, tracking, model calls or address lookup."""
from django import forms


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

    def __init__(self, owner, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.owner = owner

    def clean_sku(self):
        from workbench.models import OwnerSku
        code = self.cleaned_data["sku"]
        if not OwnerSku.objects.filter(owner=self.owner, active=True, sku=code).exists():
            raise forms.ValidationError("请核对本人在用的商品编码及大小写。")
        return code

    def preview(self):
        data = self.cleaned_data
        greeting, new, update, intro, follow, stop = TEXTS[data["locale"]]
        title, body = (new, intro) if data["topic"] == "new" else (update, follow)
        return {"subject":title + " · " + data["product"],
                "body":"\n\n".join([greeting + ("，" if data["locale"]=="zh" else ","),
                                      body.format(item=data["product"]), stop])}

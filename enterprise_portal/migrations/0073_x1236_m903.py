import uuid

from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("enterprise_portal", "0072_x1236_m901"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name="TurnoverBookmark",
            fields=[
                ("owner", models.OneToOneField(on_delete=models.CASCADE, primary_key=True,
                                                serialize=False, to=settings.AUTH_USER_MODEL)),
                ("currency", models.CharField(max_length=3)),
                ("through", models.DateField()),
                ("month", models.DateField()),
                ("compare", models.DateField()),
                ("version", models.UUIDField(default=uuid.uuid4, editable=False)),
            ],
        ),
    ]

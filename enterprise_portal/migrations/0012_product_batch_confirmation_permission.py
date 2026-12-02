from django.db import migrations


CONFIRM_CODENAME = "confirm_product_batch"
CONFIRM_NAME = "Can confirm enterprise product batches and their revisions"
LEGACY_OWNER_GRANTS = {
    "add_enterpriseentry", "change_enterpriseentry", "delete_enterpriseentry",
    "view_enterpriseentry", "view_all_enterpriseentry", "view_business_data",
}


def extend_standard_owner_group(apps, schema_editor):
    database = schema_editor.connection.alias
    groups = apps.get_model("auth", "Group").objects.using(database)
    owner_group = groups.filter(name="企业老板").first()
    if owner_group is None:
        return
    grants = set(owner_group.permissions.using(database).values_list("content_type__app_label", "codename"))
    if grants != {("enterprise_portal", codename) for codename in LEGACY_OWNER_GRANTS}:
        return
    content_type = apps.get_model("contenttypes", "ContentType").objects.using(database).get(
        app_label="enterprise_portal", model="enterpriseentry",
    )
    permission, _ = apps.get_model("auth", "Permission").objects.using(database).get_or_create(
        content_type=content_type, codename=CONFIRM_CODENAME, defaults={"name": CONFIRM_NAME},
    )
    owner_group.permissions.add(permission)


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal", "0011_email_session_revocation")]

    operations = [
        migrations.AlterModelOptions(
            name="enterpriseentry",
            options={
                "ordering": ["-created_at", "-id"],
                "permissions": [
                    ("view_all_enterpriseentry", "Can view all enterprise entries"),
                    ("view_business_data", "Can view shared business task and product data"),
                    ("use_server_operations", "Can use safe server diagnostics and operations assistant"),
                    (CONFIRM_CODENAME, CONFIRM_NAME),
                ],
            },
        ),
        migrations.RunPython(extend_standard_owner_group, migrations.RunPython.noop),
    ]

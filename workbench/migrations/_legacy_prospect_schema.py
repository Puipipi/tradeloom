from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.recorder import MigrationRecorder


LEGACY_CREATE = ("workbench", "0021_prospect_discovery")
LEGACY_SITE = ("workbench", "0022_prospectsearch_site")


def _legacy_migrations(schema_editor):
    records = MigrationRecorder(schema_editor.connection)
    if not records.has_table():
        return set()
    return {
        ("workbench", name)
        for name in records.migration_qs.filter(
            app="workbench", name__in=(LEGACY_CREATE[1], LEGACY_SITE[1]),
        ).values_list("name", flat=True)
    }


class CreateOrAdoptProspects(migrations.SeparateDatabaseAndState):
    """Move the original PR's ownerless tables to the split schema in place."""

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        applied = _legacy_migrations(schema_editor)
        if LEGACY_CREATE not in applied:
            return super().database_forwards(app_label, schema_editor, from_state, to_state)
        search = to_state.apps.get_model(app_label, "ProspectSearch")
        if not self.allow_migrate_model(schema_editor.connection.alias, search):
            return

        legacy_state = from_state.clone()
        for operation in self.state_operations:
            if not isinstance(operation, migrations.CreateModel):
                continue
            if operation.name == "ProspectSearch":
                fields = [
                    (name, models.CharField(max_length=64, unique=True) if name == "criteria" else field)
                    for name, field in operation.fields if name != "owner_key"
                ]
                if LEGACY_SITE in applied:
                    fields.append(("site", models.JSONField(default=dict)))
                operation = migrations.CreateModel(name=operation.name, fields=fields)
            operation.state_forwards(app_label, legacy_state)

        introspection = schema_editor.connection.introspection
        with schema_editor.connection.cursor() as cursor:
            tables = set(introspection.table_names(cursor))
            for operation in self.state_operations:
                if not isinstance(operation, migrations.CreateModel):
                    continue
                model = legacy_state.apps.get_model(app_label, operation.name)
                table = model._meta.db_table
                if table not in tables:
                    raise RuntimeError(f"Legacy prospect migration recorded but {table} is missing")
                actual = {column.name for column in introspection.get_table_description(cursor, table)}
                expected = {field.column for field in model._meta.local_concrete_fields}
                if actual != expected:
                    raise RuntimeError(f"Legacy prospect migration recorded but {table} has unexpected columns")

        field_changes = [
            migrations.AddField("prospectsearch", "owner_key", search._meta.get_field("owner_key").clone()),
            migrations.AlterField("prospectsearch", "criteria", search._meta.get_field("criteria").clone()),
        ]
        constraints = [op for op in self.state_operations if isinstance(op, migrations.AddConstraint)]
        for operation in [*field_changes, *constraints]:
            next_state = legacy_state.clone()
            operation.state_forwards(app_label, next_state)
            operation.database_forwards(app_label, schema_editor, legacy_state, next_state)
            legacy_state = next_state

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        if LEGACY_CREATE in _legacy_migrations(schema_editor):
            raise IrreversibleError("Restore the pre-upgrade backup to roll back adopted prospect tables")
        return super().database_backwards(app_label, schema_editor, from_state, to_state)


class AddProspectSite(migrations.AddField):
    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        if LEGACY_SITE not in _legacy_migrations(schema_editor):
            return super().database_forwards(app_label, schema_editor, from_state, to_state)

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        if LEGACY_SITE not in _legacy_migrations(schema_editor):
            return super().database_backwards(app_label, schema_editor, from_state, to_state)

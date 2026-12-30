"""Replay historical migrations without reversing the installed migration graph."""
import re
from contextlib import contextmanager
from uuid import uuid4

from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor


@contextmanager
def migration_schema():
    if connection.vendor != "postgresql":
        raise RuntimeError("Historical migration tests require isolated PostgreSQL")
    schema = "migration_" + uuid4().hex
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_database()")
            database, = cursor.fetchone()
            if database != connection.settings_dict["NAME"] or not re.fullmatch(r"tradeloom_test_[a-z0-9_]+", database):
                raise RuntimeError("Expected a dedicated tradeloom_test_* database")
            quoted = connection.ops.quote_name(schema)
            cursor.execute(f"CREATE SCHEMA {quoted}")
            cursor.execute(f"SET LOCAL search_path TO {quoted}")

        def advance(target):
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_schema(), cardinality(current_schemas(false))")
                if cursor.fetchone() != (schema, 1):
                    raise RuntimeError("Unexpected migration schema search path")
                # Flush deferred FK events from fixture inserts before ALTER TABLE.
                cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
            executor = MigrationExecutor(connection)
            plan = executor.migration_plan([target])
            if not plan or any(backwards for _, backwards in plan):
                raise RuntimeError("Expected a nonempty forward-only migration plan")
            return executor.migrate([target], plan=plan).apps

        try:
            yield advance
        finally:
            # Roll back the schema, its migration recorder and all fixture rows.
            transaction.set_rollback(True)

from pathlib import Path

from django.db import migrations


def install(apps, schema_editor):
    source = Path(__file__).resolve().parents[2] / "sql" / "0007_production_permissions.sql"
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT USER FROM DUAL")
        schema = cursor.fetchone()[0]
        if schema not in {"MANACO_OWNER", "MANACO_TEST"}:
            raise RuntimeError("Los permisos se instalan solo desde OWNER o TEST.")
        for statement in source.read_text().replace("MANACO_SCHEMA", schema).split(";"):
            if statement.strip():
                cursor.execute(statement.strip())


class Migration(migrations.Migration):
    dependencies = [("inventory", "0013_product_manufacturable")]
    # No revocar automáticamente permisos que necesita la API de producción.
    operations = [migrations.RunPython(install)]

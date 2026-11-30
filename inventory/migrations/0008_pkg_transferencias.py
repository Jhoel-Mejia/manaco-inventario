from pathlib import Path

from django.db import migrations


def install(apps, schema_editor):
    _compile(schema_editor, "0004_transferencias.sql")


def restore(apps, schema_editor):
    if apps.get_model("inventory", "Transfer").objects.using(schema_editor.connection.alias).exists():
        raise RuntimeError("No se retira el paquete de transferencias con GTI existentes; requiere revisión y respaldo.")
    _compile(schema_editor, "0003_reservas.sql")


def _compile(schema_editor, filename):
    source = Path(__file__).resolve().parents[2] / "sql" / filename
    schema_editor.connection.ensure_connection()
    with schema_editor.connection.connection.cursor() as cursor:
        for statement in source.read_text().split("\n/\n"):
            if statement.strip():
                cursor.execute(statement.strip())
        cursor.execute("SELECT name, line, text FROM user_errors WHERE name = 'PKG_INVENTARIO' ORDER BY sequence")
        errors = cursor.fetchall()
        if errors:
            raise RuntimeError(f"PKG_INVENTARIO no compilado: {errors}")


class Migration(migrations.Migration):
    dependencies = [("inventory", "0007_transferencias")]
    operations = [migrations.RunPython(install, restore)]

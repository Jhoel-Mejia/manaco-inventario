from pathlib import Path

from django.db import migrations


def install_reservation_package(apps, schema_editor):
    source = Path(__file__).resolve().parents[2] / "sql" / "0003_reservas.sql"
    schema_editor.connection.ensure_connection()
    with schema_editor.connection.connection.cursor() as cursor:
        for statement in source.read_text().split("\n/\n"):
            if statement.strip():
                cursor.execute(statement.strip())
        cursor.execute("SELECT name, line, text FROM user_errors WHERE type IN ('PACKAGE','PACKAGE BODY') AND name = 'PKG_INVENTARIO' ORDER BY name, sequence")
        errors = cursor.fetchall()
        if errors:
            raise RuntimeError(f"PKG_INVENTARIO no compilado: {errors}")


def restore_previous_package(apps, schema_editor):
    source = Path(__file__).resolve().parents[2] / "sql" / "0002_packages.sql"
    schema_editor.connection.ensure_connection()
    with schema_editor.connection.connection.cursor() as cursor:
        for statement in source.read_text().split("\n/\n"):
            if statement.strip():
                cursor.execute(statement.strip())


class Migration(migrations.Migration):
    dependencies = [("inventory", "0005_produccion")]
    operations = [migrations.RunPython(install_reservation_package, restore_previous_package)]

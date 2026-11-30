from pathlib import Path
from django.db import migrations


def install_packages(apps, schema_editor):
    source = Path(__file__).resolve().parents[2] / "sql" / "0002_packages.sql"
    schema_editor.connection.ensure_connection()
    # El wrapper SQL de Django quita el punto y coma final; PL/SQL sí lo necesita.
    with schema_editor.connection.connection.cursor() as cursor:
        for statement in source.read_text().split("\n/\n"):
            if statement.strip():
                cursor.execute(statement.strip())
        cursor.execute("SELECT name, line, text FROM user_errors WHERE type IN ('PACKAGE','PACKAGE BODY') ORDER BY name, sequence")
        errors = cursor.fetchall()
        if errors:
            raise RuntimeError(f"Paquetes PL/SQL no compilados: {errors}")


def uninstall_packages(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("DROP PACKAGE PKG_INVENTARIO")
        cursor.execute("DROP PACKAGE PKG_ACCESO")


class Migration(migrations.Migration):
    dependencies = [("inventory", "0001_initial")]
    operations = [migrations.RunPython(install_packages, uninstall_packages)]

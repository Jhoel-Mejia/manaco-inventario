from pathlib import Path

from django.db import migrations


def install(apps, schema_editor):
    source = Path(__file__).resolve().parents[2] / "sql" / "0011_account_management.sql"
    connection = schema_editor.connection
    with connection.cursor() as cursor:
        cursor.execute("SELECT USER FROM DUAL")
        schema = cursor.fetchone()[0]
        if schema not in {"MANACO_OWNER", "MANACO_TEST"}:
            raise RuntimeError("La gestión de cuentas se instala solo desde OWNER o TEST.")
    with connection.connection.cursor() as cursor:
        for statement in source.read_text(encoding="utf-8").split("\n/\n"):
            if statement.strip():
                cursor.execute(statement.strip())
        cursor.execute("SELECT line, text FROM USER_ERRORS WHERE NAME = 'PKG_CUENTAS' ORDER BY SEQUENCE")
        errors = cursor.fetchall()
        if errors:
            raise RuntimeError(f"PKG_CUENTAS no compilado: {errors}")
        cursor.execute("GRANT EXECUTE ON PKG_CUENTAS TO MANACO_APP")
        cursor.execute("GRANT SELECT ON INV_ACCOUNT_ACTIVATION TO MANACO_APP")
        cursor.execute("GRANT SELECT ON INV_ACCOUNT_EVENT TO MANACO_APP")


class Migration(migrations.Migration):
    dependencies = [("inventory", "0020_account_management")]
    operations = [migrations.RunPython(install)]

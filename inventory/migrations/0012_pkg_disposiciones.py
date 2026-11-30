from pathlib import Path

from django.db import migrations


def install(apps, schema_editor):
    source = Path(__file__).resolve().parents[2] / "sql" / "0006_devoluciones_mermas.sql"
    schema_editor.connection.ensure_connection()
    with schema_editor.connection.connection.cursor() as cursor:
        for statement in source.read_text().split("\n/\n"):
            if statement.strip():
                cursor.execute(statement.strip())
        cursor.execute("SELECT name,line,text FROM user_errors WHERE name='PKG_INVENTARIO' ORDER BY sequence")
        errors = cursor.fetchall()
        if errors:
            raise RuntimeError(f"PKG_INVENTARIO no compilado: {errors}")


class Migration(migrations.Migration):
    dependencies = [("inventory", "0011_material_disposition")]
    # Retirar la API exige revisar actas/movimientos y una versión compatible.
    operations = [migrations.RunPython(install)]

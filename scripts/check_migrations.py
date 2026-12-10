"""Comprueba historial y avisos con lecturas Oracle; no aplica migraciones."""
import argparse
from io import StringIO
import json
import os
import sys
from unittest.mock import patch

from local import PRESENTATION, ROOT, STANDARD, environment


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--role", choices=["app", "owner", "test"], default="app")
    parser.add_argument("--presentacion", action="store_true")
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    os.environ.update(environment(args.role, PRESENTATION if args.presentacion else STANDARD))
    import django
    django.setup()
    from django.core.management.commands.runserver import Command
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor
    from django.db.migrations.recorder import MigrationRecorder

    try:
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
        recorder = MigrationRecorder(connection)
        assert recorder.has_table(), "Django no detecta el historial accesible."
        executor = MigrationExecutor(connection)
        pending = executor.migration_plan(executor.loader.graph.leaf_nodes())
        assert not pending, "Hay migraciones realmente pendientes; revisarlas con la cuenta propietaria."
        output = StringIO()
        Command(stdout=output, no_color=True).check_migrations()
        assert "unapplied" not in output.getvalue(), "El arranque sigue dando un aviso falso."

        # Simular solo en memoria una hoja pendiente: el chequeo estándar debe
        # conservar su advertencia, sin borrar registros ni modificar Oracle.
        applied = dict(recorder.applied_migrations())
        missing = executor.loader.graph.leaf_nodes("inventory")[0]
        assert missing in applied
        applied.pop(missing)
        output = StringIO()
        with patch.object(MigrationRecorder, "applied_migrations", return_value=applied):
            Command(stdout=output, no_color=True).check_migrations()
        assert "1 unapplied migration(s)" in output.getvalue(), "Se perdió el aviso de migración pendiente."
        print(json.dumps({"role": args.role, "history_visible": True,
            "recorded": len(applied) + 1, "pending": 0,
            "startup_false_warning": False, "simulated_pending_warned": True}))
    finally:
        connection.close()


if __name__ == "__main__":
    main()

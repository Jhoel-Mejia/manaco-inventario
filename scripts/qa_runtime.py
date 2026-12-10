"""QA con MANACO_APP y CURRENT_SCHEMA=MANACO_TEST; nunca sirve MANACO_OWNER.

Replica en TEST los permisos de objetos que APP tiene en OWNER, sin dar DML
directo de stock. El servidor lleva una marca aleatoria verificada antes de usarlo.
"""
import argparse
from contextlib import contextmanager
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import time
import urllib.request

from local import ROOT, RUNTIME, environment


def _connect(role):
    import oracledb
    env=environment(role)
    return oracledb.connect(user=env["ORACLE_USER"],password=env["ORACLE_PASSWORD"],dsn=env["ORACLE_DSN"])


def mirror_runtime_permissions():
    with _connect("app") as app:
        with app.cursor() as cursor:
            cursor.execute("SELECT table_name,privilege FROM user_tab_privs_recd WHERE owner='MANACO_OWNER'")
            tables=cursor.fetchall()
            cursor.execute("SELECT table_name,column_name,privilege FROM user_col_privs_recd WHERE owner='MANACO_OWNER'")
            columns=cursor.fetchall()
    with _connect("test") as test:
        with test.cursor() as cursor:
            cursor.execute("SELECT object_name FROM user_objects WHERE object_type IN ('TABLE','PACKAGE')")
            existing={row[0] for row in cursor.fetchall()}
            for table,privilege in tables:
                if table not in existing:
                    continue
                assert re.fullmatch(r"[A-Z0-9_]+",table)
                assert privilege in {"SELECT","INSERT","UPDATE","DELETE","EXECUTE"}
                assert table not in {"INV_BALANCE","INV_VALUATION","INV_MOVEMENT","INV_OPERATION"} or privilege=="SELECT"
                cursor.execute(f'GRANT {privilege} ON MANACO_TEST."{table}" TO MANACO_APP')
            for table,column,privilege in columns:
                if table not in existing:
                    continue
                assert all(re.fullmatch(r"[A-Z0-9_]+",name) for name in [table,column])
                assert privilege=="UPDATE"
                assert table not in {"INV_BALANCE","INV_VALUATION","INV_OPERATION"}
                assert table!="INV_MOVEMENT" or column in {"PURCHASE_LINE_ID","RESERVATION_ID"}
                cursor.execute(f'GRANT UPDATE ("{column}") ON MANACO_TEST."{table}" TO MANACO_APP')
    (RUNTIME/"control-qa-grants.json").write_text(json.dumps({"schema":"MANACO_TEST","tables":tables,"columns":columns},indent=2))


class SchemaGuardMiddleware:
    def __init__(self,get_response):
        self.get_response=get_response

    def __call__(self,request):
        from django.db import connection
        with connection.cursor() as cursor:
            cursor.execute("SELECT USER,SYS_CONTEXT('USERENV','CURRENT_SCHEMA') FROM DUAL")
            if cursor.fetchone()!=("MANACO_APP","MANACO_TEST"):
                raise RuntimeError("QA fuera de su esquema; petición detenida.")
            cursor.execute("SELECT COUNT(*) FROM all_objects WHERE owner='MANACO_TEST' AND object_name IN ('PKG_ACCESO','PKG_INVENTARIO','PKG_CUENTAS') AND object_type='PACKAGE' AND status='VALID'")
            if cursor.fetchone()[0]!=3:
                raise RuntimeError("Faltan los paquetes locales de TEST; no se permite resolver un sinónimo operativo.")
            cursor.execute("SELECT COUNT(*) FROM all_tables WHERE owner='MANACO_TEST' AND table_name IN ('INV_ACCOUNT_ACTIVATION','INV_ACCOUNT_EVENT')")
            if cursor.fetchone()[0]!=2:
                raise RuntimeError("Faltan las tablas de cuentas en TEST.")
        response=self.get_response(request)
        response["X-Inventory-QA"]=os.environ["INVENTORY_QA_INSTANCE"]
        return response


@contextmanager
def runtime_qa_server():
    mirror_runtime_permissions()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1",0))
        port=probe.getsockname()[1]
    instance=secrets.token_hex(16)
    with (RUNTIME/"control-qa-server.log").open("w") as log:
        server=subprocess.Popen([sys.executable,str(ROOT/"scripts/qa_runtime.py"),"--port",str(port)],cwd=ROOT,
            env={**environment("app"),"INVENTORY_QA_INSTANCE":instance},stdout=log,stderr=subprocess.STDOUT)
        try:
            for _ in range(50):
                if server.poll() is not None:
                    raise RuntimeError("El servidor QA de ejecución no inició; revisar log privado.")
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/salud/",timeout=1) as response:
                        if response.status==200 and response.headers.get("X-Inventory-QA")==instance:
                            break
                except OSError:
                    pass
                time.sleep(.2)
            else:
                raise RuntimeError("No se pudo verificar la marca y el esquema del servidor QA.")
            yield port
        finally:
            server.terminate()
            server.wait(timeout=15)


def serve(port):
    sys.path.insert(0,str(ROOT))
    from django.db.backends.signals import connection_created
    def set_schema(sender,connection,**kwargs):
        with connection.cursor() as cursor:
            cursor.execute("ALTER SESSION SET CURRENT_SCHEMA=MANACO_TEST")
    connection_created.connect(set_schema,weak=False)
    import django
    django.setup()
    from django.conf import settings
    from django.core.management import call_command
    settings.MIDDLEWARE=["qa_runtime.SchemaGuardMiddleware",*settings.MIDDLEWARE]
    call_command("runserver",f"127.0.0.1:{port}",use_reloader=False)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port",type=int,required=True)
    args=parser.parse_args()
    if os.environ.get("ORACLE_USER")!="MANACO_APP" or not os.environ.get("INVENTORY_QA_INSTANCE"):
        raise SystemExit("El servidor QA solo admite MANACO_APP y una instancia identificada.")
    serve(args.port)

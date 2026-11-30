"""Copia física en frío y recuperación SOLO en un Oracle nuevo y aislado.

Oracle Lite carece de XDB para Data Pump. Solo se copia el volumen tras un
SHUTDOWN IMMEDIATE comprobado. Nunca restaura sobre un destino del operador.
"""
import argparse
from datetime import date, datetime, timezone
from decimal import Decimal
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tarfile
import time

import oracledb

from local import CONTAINER, IMAGE, ROOT, RUNTIME

SOURCE_DSN = "127.0.0.1:15210/FREEPDB1"
SCHEMAS = ("MANACO_OWNER", "MANACO_APP")
PAYLOAD = {"oracle.tar.gz", "project.tar.gz", "local.json"}


class RecoveryError(Exception):
    pass


def private_json(path, value):
    with path.open("x", encoding="utf-8") as stream:
        os.chmod(path, 0o600)
        json.dump(value, stream, indent=2, ensure_ascii=False)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def podman(*args, **kwargs):
    return subprocess.run(["podman", *args], check=True, capture_output=True, **kwargs).stdout


def connect(cfg, dsn, role="system"):
    return oracledb.connect(user=role, password=cfg["admin" if role=="system" else role.removeprefix("MANACO_").lower()],
        dsn=dsn, tcp_connect_timeout=3, retry_count=0)


def scalar(value):
    if isinstance(value, oracledb.LOB):
        value = value.read()
    if isinstance(value, Decimal):
        number = format(value, "f")
        return {"number": (number.rstrip("0").rstrip(".") if "." in number else number) if value else "0"}
    if isinstance(value, (datetime, date)):
        return {"date": value.isoformat()}
    if isinstance(value, bytes):
        return {"bytes": value.hex()}
    return value


def numeric_output(cursor, metadata):
    if metadata.type_code is oracledb.DB_TYPE_NUMBER:
        return cursor.var(oracledb.DB_TYPE_VARCHAR, arraysize=cursor.arraysize, outconverter=Decimal)


def fingerprint(db):
    """Multiconjunto de filas; no guarda ni imprime contraseñas ni datos de filas."""
    result = {}
    with db.cursor() as cur:
        cur.outputtypehandler = numeric_output
        for schema in SCHEMAS:
            cur.execute("SELECT table_name FROM dba_tables WHERE owner=:s ORDER BY table_name", s=schema)
            for (table,) in cur.fetchall():
                cur.execute("SELECT column_name FROM dba_tab_columns WHERE owner=:s AND table_name=:t ORDER BY column_id", s=schema, t=table)
                columns = [row[0] for row in cur.fetchall()]
                # Identificadores proceden del diccionario; entrecomillado Oracle.
                quoted = lambda name: '"' + name.replace('"', '""') + '"'
                query = f'SELECT {",".join(map(quoted, columns))} FROM {quoted(schema)}.{quoted(table)}'
                cur.execute(query)
                hashes = []
                for row in cur:
                    encoded = json.dumps([scalar(v) for v in row], ensure_ascii=False, separators=(",", ":")).encode()
                    hashes.append(hashlib.sha256(encoded).hexdigest())
                result[f"{schema}.{table}"] = {"columns": columns, "rows": len(hashes),
                    "sha256": hashlib.sha256("".join(sorted(hashes)).encode()).hexdigest()}
    return result


def metadata(db):
    queries = {
        "objects": "SELECT owner,object_name,object_type,status FROM dba_objects WHERE owner IN ('MANACO_OWNER','MANACO_APP') AND object_type IN ('PACKAGE','PACKAGE BODY','TRIGGER','VIEW') ORDER BY 1,2,3",
        "synonyms": "SELECT owner,synonym_name,table_owner,table_name,db_link FROM dba_synonyms WHERE owner IN ('MANACO_OWNER','MANACO_APP') ORDER BY 1,2",
        "grants": "SELECT grantee,owner,table_name,privilege,grantable FROM dba_tab_privs WHERE owner IN ('MANACO_OWNER','MANACO_APP') ORDER BY 1,2,3,4",
        "column_grants": "SELECT grantee,owner,table_name,column_name,privilege FROM dba_col_privs WHERE owner IN ('MANACO_OWNER','MANACO_APP') ORDER BY 1,2,3,4,5",
        "constraints": "SELECT owner,table_name,constraint_type,status,validated,COUNT(*) FROM dba_constraints WHERE owner IN ('MANACO_OWNER','MANACO_APP') GROUP BY owner,table_name,constraint_type,status,validated ORDER BY 1,2,3,4,5",
        "system_grants": "SELECT grantee,privilege,admin_option FROM dba_sys_privs WHERE grantee IN ('MANACO_OWNER','MANACO_APP') ORDER BY 1,2",
    }
    with db.cursor() as cur:
        result = {}
        for key, query in queries.items():
            cur.execute(query)
            result[key] = [list(row) for row in cur.fetchall()]
        cur.execute("SELECT owner,name,type,line,text FROM dba_source WHERE owner IN ('MANACO_OWNER','MANACO_APP') ORDER BY owner,name,type,line")
        result["source_sha256"] = hashlib.sha256(json.dumps(cur.fetchall()).encode()).hexdigest()
    return result


def volume_path(volume):
    info = json.loads(podman("volume", "inspect", volume))[0]
    if info["Driver"]!="local":
        raise RecoveryError("Solo se admite el volumen local de Podman.")
    return info["Mountpoint"]


def wait_database(cfg, dsn, seconds=600):
    until = time.monotonic()+seconds
    while True:
        try:
            with connect(cfg, dsn) as db:
                with db.cursor() as cur:
                    cur.execute("SELECT 1 FROM DUAL")
                    cur.fetchone()
            return
        except oracledb.Error:
            if time.monotonic()>until:
                raise RecoveryError("Oracle no acepta la conexión; revisar su contenedor.") from None
            time.sleep(5)


def archive_members(path):
    """Valida antes de extraer; no admite enlaces ni dispositivos."""
    with tarfile.open(path) as archive:
        for member in archive:
            name = Path(member.name)
            if name.is_absolute() or ".." in name.parts or not (member.isfile() or member.isdir()):
                raise RecoveryError("Ruta o enlace no admitido en el archivo de respaldo.")


def archive_project(target):
    excluded = {".git", ".runtime", ".venv", ".playwright-cli", "__pycache__", "test-results", "staticfiles"}
    def include(info):
        path = Path(info.name)
        if any(part in excluded for part in path.parts) or path.name==".env" or path.suffix in {".pyc", ".log"}:
            return None
        if not (info.isfile() or info.isdir()):
            raise RecoveryError("El proyecto contiene un enlace/archivo especial: revisar antes de respaldar.")
        return info
    with target.open("xb") as stream:
        os.chmod(target, 0o600)
        with tarfile.open(fileobj=stream, mode="w:gz") as archive:
            for path in sorted(ROOT.iterdir()):
                if path.name not in excluded:
                    archive.add(path, arcname=path.name, filter=include)


def backup():
    if shutil.disk_usage(RUNTIME).free < 10*1024**3:
        raise RecoveryError("Se requieren 10 GiB libres antes de pausar Oracle para copiar el volumen.")
    cfg_path = RUNTIME / "local.json"
    cfg = json.loads(cfg_path.read_text())  # Nunca generar nuevas credenciales aquí.
    identifier = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)
    folder = RUNTIME / "backups" / identifier
    folder.mkdir(parents=True, mode=0o700)
    folder.parent.chmod(0o700)
    private_json(folder / "local.json", cfg)
    archive_project(folder / "project.tar.gz")
    with connect(cfg, SOURCE_DSN) as db:
        db.autocommit = False
        with db.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
        tables = fingerprint(db)
        objects = metadata(db)
    source = json.loads(podman("inspect", CONTAINER))[0]
    mounts = [m for m in source["Mounts"] if m["Destination"]=="/opt/oracle/oradata"]
    if len(mounts)!=1 or mounts[0].get("Name")!="manaco-oracle-i1-data" or not source["State"]["Running"]:
        raise RecoveryError("No coincide el volumen operativo esperado o el contenedor no está en marcha.")
    mount = volume_path("manaco-oracle-i1-data")
    if mounts[0]["Source"]!=mount:
        raise RecoveryError("Montaje operativo inesperado; copia detenida.")
    stopped = False
    try:
        print("Cerrando Oracle limpiamente para la copia en frío; no utilizar la aplicación…", flush=True)
        stopped = True  # Reiniciar también si SQL*Plus se interrumpe después del cierre.
        output = podman("exec", "-i", CONTAINER, "sqlplus", "-L", "-s", "/", "as", "sysdba",
            input=b"WHENEVER SQLERROR EXIT FAILURE\nSHUTDOWN IMMEDIATE;\nEXIT;\n").decode()
        if "ORACLE instance shut down." not in output:
            raise RecoveryError("No se pudo comprobar el cierre limpio. No copiar la base abierta.")
        podman("stop", "--time=-1", CONTAINER)
        if json.loads(podman("inspect", CONTAINER))[0]["State"]["Running"]:
            raise RecoveryError("El contenedor sigue activo; no se copia el volumen.")
        # Namespace rootless: conserva los UID/GID Oracle sin sudo ni cambiar dueño.
        with (folder / "oracle.tar.gz").open("xb") as stream:
            os.chmod(folder / "oracle.tar.gz", 0o600)
            subprocess.run(["podman", "unshare", "tar", "--numeric-owner", "-C", mount,
                "-czf", "-", "."], stdout=stream, stderr=subprocess.PIPE, check=True)
        if json.loads(podman("inspect", CONTAINER))[0]["State"]["Running"]:
            raise RecoveryError("El contenedor fue iniciado durante la copia; respaldo no válido.")
    finally:
        if stopped:
            if json.loads(podman("inspect", CONTAINER))[0]["State"]["Running"]:
                podman("stop", "--time=-1", CONTAINER)
            podman("start", CONTAINER)
            wait_database(cfg, SOURCE_DSN)
            print("Oracle operativo reiniciado; la aplicación ya puede reconectar.", flush=True)
    archive_members(folder / "oracle.tar.gz")
    private_json(folder / "manifest.json", {"version": 2, "created_at": identifier,
        "method": "clean-shutdown-volume", "source_container": CONTAINER,
        "image": IMAGE, "schemas": list(SCHEMAS), "tables": tables, "metadata": objects,
        "files": {name: digest(folder / name) for name in sorted(PAYLOAD)}})
    print(f"Respaldo completo: {folder.relative_to(ROOT)}", flush=True)
    print("Incluye secretos; no compartir ni incorporar a Git. Verificar y restaurar antes de confiar en él.")


def validate_backup(folder):
    if folder.is_symlink() or not folder.is_dir():
        raise RecoveryError("Indique un directorio de respaldo confiable, sin enlaces.")
    manifest_path = folder / "manifest.json"
    if manifest_path.is_symlink():
        raise RecoveryError("Manifiesto enlazado no admitido.")
    manifest = json.loads(manifest_path.read_text())
    if (manifest.get("version")!=2 or manifest.get("method")!="clean-shutdown-volume" or manifest.get("image")!=IMAGE
            or manifest.get("schemas")!=list(SCHEMAS) or set(manifest.get("files", {}))!=PAYLOAD):
        raise RecoveryError("Formato o imagen de respaldo no admitidos.")
    for name in PAYLOAD:
        path = folder / name
        if path.is_symlink() or not path.is_file() or digest(path)!=manifest["files"][name]:
            raise RecoveryError("Respaldo incompleto o alterado: " + name)
    archive_members(folder / "project.tar.gz")
    archive_members(folder / "oracle.tar.gz")
    return manifest


def target_guard(name, volume, port):
    """Verifica identidad Podman y montaje real antes de comprobar la réplica."""
    if not re.fullmatch(r"manaco-restore-[0-9a-f]{12}", name) or volume!=name+"-data" or port==15210:
        raise RecoveryError("Destino de recuperación no aislado.")
    info = json.loads(podman("inspect", name))[0]
    source = json.loads(podman("inspect", CONTAINER))[0]
    target_mounts = info["Mounts"]
    source_paths = {m["Source"] for m in source["Mounts"]}
    mounts = [m for m in target_mounts if m["Destination"]=="/opt/oracle/oradata"]
    ports = info["NetworkSettings"]["Ports"].get("1521/tcp")
    if (info["Config"]["Labels"].get("manaco.recovery")!="isolated"
            or info["Config"]["Hostname"]!=name or len(mounts)!=1
            or mounts[0].get("Name")!=volume or mounts[0]["Source"] in source_paths
            or ports != [{"HostIp": "127.0.0.1", "HostPort": str(port)}]):
        raise RecoveryError("Montaje, identidad o puerto del destino no aislados.")


def check_project(project, cfg, dsn):
    """Comprueba el código recuperado con su base aislada, incluso con Python -O."""
    smoke = """
import django
django.setup()
from django.core.checks import run_checks
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client
if run_checks():
    raise RuntimeError('Django informa problemas')
executor=MigrationExecutor(connection)
if executor.migration_plan(executor.loader.graph.leaf_nodes()):
    raise RuntimeError('Migraciones pendientes')
client=Client(HTTP_HOST='localhost')
if client.get('/salud/').status_code!=200:
    raise RuntimeError('Salud no disponible')
if client.get('/acceso/').status_code!=200:
    raise RuntimeError('Acceso no disponible')
"""
    subprocess.run([sys.executable, "-c", smoke], cwd=project, capture_output=True, check=True,
        env={**os.environ, "DJANGO_SETTINGS_MODULE":"config.settings", "DJANGO_SECRET_KEY":cfg["secret_key"],
            "DJANGO_ALLOWED_HOSTS":"localhost,127.0.0.1", "DJANGO_DEBUG":"false",
            "ORACLE_DSN":dsn, "ORACLE_USER":"MANACO_APP", "ORACLE_PASSWORD":cfg["app"]})


def restore(folder):
    manifest = validate_backup(folder)
    free_memory = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, value = line.split(":", 1)
        free_memory[key] = int(value.strip().split()[0])
    if shutil.disk_usage(RUNTIME).free < 12*1024**3 or free_memory["MemAvailable"]+free_memory["SwapFree"] < 3500*1024:
        raise RecoveryError("Se requieren 12 GiB libres y 3,5 GiB de memoria disponible+swap para la réplica.")
    cfg = json.loads((folder / "local.json").read_text())
    name = "manaco-restore-" + secrets.token_hex(6)
    volume = name+"-data"
    secret = name+"-pwd"
    work = RUNTIME / "restores" / name
    work.mkdir(parents=True, mode=0o700)
    work.parent.chmod(0o700)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    state = {"container": name, "volume": volume, "port": port, "backup": str(folder.resolve()),
        "verified": False, "dsn": f"127.0.0.1:{port}/FREEPDB1"}
    private_json(work / "target.json", state)
    podman("volume", "create", "--label", "manaco.recovery=isolated", volume)
    mount = volume_path(volume)
    if mount==volume_path("manaco-oracle-i1-data"):
        raise RecoveryError("El volumen de restauración coincide con el operativo.")
    if any(Path(mount).iterdir()):
        raise RecoveryError("El volumen nuevo no está vacío; no se extrae sobre datos previos.")
    subprocess.run(["podman", "unshare", "tar", "--numeric-owner", "--same-owner", "-xzf",
        str(folder / "oracle.tar.gz"), "-C", mount], capture_output=True, check=True)
    podman("secret", "create", secret, "-", input=cfg["admin"].encode())
    started = False
    try:
        podman("run", "-d", "--pull=never", "--name", name, "--hostname", name,
            "--label", "manaco.recovery=isolated", "--cpus=2", "--memory=2300m", "--shm-size=1g",
            "-p", f"127.0.0.1:{port}:1521", "--secret", secret+",target=oracle_pwd,uid=54321",
            "-v", volume+":/opt/oracle/oradata", IMAGE)
        started = True
        print(f"Preparando Oracle aislado {name}; la base vigente sigue en marcha…", flush=True)
        wait_database(cfg, state["dsn"])
        with connect(cfg, state["dsn"]) as db:
            target_guard(name, volume, port)
            with db.cursor() as cur:
                cur.execute("SELECT SYS_CONTEXT('USERENV','SERVER_HOST'),SYS_CONTEXT('USERENV','CON_NAME') FROM DUAL")
                if cur.fetchone()!=(name, "FREEPDB1"):
                    raise RecoveryError("Oracle no coincide con la réplica identificada.")
            restored_metadata = metadata(db)
            if fingerprint(db)!=manifest["tables"] or restored_metadata!=manifest["metadata"]:
                raise RecoveryError("La réplica no coincide con las huellas previas al cierre. Puede haber escrituras entre medición y cierre; repetir sin utilizar la aplicación.")
            if any(item[3]!="VALID" for item in restored_metadata["objects"]):
                raise RecoveryError("La copia conserva objetos inválidos; no se declara una recuperación saludable.")
        with connect(cfg, state["dsn"], "MANACO_APP") as app:
            with app.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM django_migrations")
                migrations = cur.fetchone()[0]
                cur.execute("SELECT COUNT(*) FROM INV_BALANCE")
                cur.fetchone()
        project = work / "project"
        project.mkdir(mode=0o700)
        with tarfile.open(folder / "project.tar.gz") as archive:
            archive.extractall(project, filter="data")
        restored_runtime = project / ".runtime"
        restored_runtime.mkdir(mode=0o700)
        private_json(restored_runtime / "local.json", cfg)
        # Ejecutar el proyecto recuperado con el DSN aislado, nunca su arranque
        # local.py (que por diseño apunta al entorno operativo 15210).
        check_project(project, cfg, state["dsn"])
        state.update(verified=True, tables=len(manifest["tables"]), migrations=migrations,
            django_health=200, login_page=200, pending_migrations=0,
            verified_at=datetime.now(timezone.utc).isoformat())
        (work / "target.json").unlink()
        private_json(work / "target.json", state)
        print(f"Restauración verificada: {len(manifest['tables'])} tablas, metadatos idénticos y APP conectado; {migrations} migraciones.", flush=True)
        print(f"Registro privado: {work.relative_to(ROOT)}/target.json; proyecto recuperado en project/.")
    finally:
        if started:
            podman("stop", "--time=60", name)
            print("Réplica detenida para liberar memoria; contenedor y volumen conservados.", flush=True)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["backup", "verify", "restore"])
    parser.add_argument("folder", nargs="?", type=Path)
    parser.add_argument("--pause-approved", action="store_true", help="Autoriza pausa de Oracle durante la copia en frío")
    args = parser.parse_args()
    if args.action!="backup" and args.folder is None:
        parser.error("verify/restore requieren un directorio de respaldo confiable")
    if args.action=="backup" and not args.pause_approved:
        parser.error("backup requiere --pause-approved y no utilizar la aplicación hasta el reinicio de Oracle")
    try:
        with (RUNTIME / "recovery.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RecoveryError("Ya hay una operación de recuperación en curso; no ejecutar dos a la vez.") from None
            if args.action=="backup":
                backup()
            elif args.action=="verify":
                manifest = validate_backup(args.folder)
                print(f"Integridad correcta: tres archivos; {len(manifest['tables'])} tablas registradas. Falta comprobar restauración si aún no se hizo.")
            else:
                restore(args.folder)
    except oracledb.Error as exc:
        code = getattr(exc.args[0], "full_code", "Oracle")
        raise SystemExit(f"Operación detenida ({code}). Conservar archivos privados para diagnóstico; no publicar DDL ni credenciales.") from None
    except subprocess.CalledProcessError:
        raise SystemExit("Falló un subproceso de recuperación (Podman, tar o Django); revisar el estado local. No se restauró sobre la base vigente.") from None
    except (RecoveryError, OSError, ValueError, tarfile.TarError) as exc:
        raise SystemExit(str(exc)) from None


if __name__=="__main__":
    main()

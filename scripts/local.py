"""Operaciones locales explícitas. Nunca borra una base ni un volumen."""
import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
import threading
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
RUNTIME = ROOT / ".runtime"
IMAGE = "container-registry.oracle.com/database/free@sha256:770ca58ab319d8cfde610b0db25c06899ce0af9591c4addfa10d2cb8f0318e65"
CONTAINER = "manaco-oracle-i1"
ACCOUNT_OBJECTS = ("INV_ACCOUNT_ACTIVATION", "INV_ACCOUNT_EVENT", "PKG_CUENTAS")

@dataclass(frozen=True)
class LocalDatabase:
    container: str
    volume: str
    port: int
    settings_file: str

    @property
    def dsn(self):
        return f"127.0.0.1:{self.port}/FREEPDB1"


STANDARD = LocalDatabase(CONTAINER, "manaco-oracle-i1-data", 15210, "local.json")
PRESENTATION = LocalDatabase("manaco-oracle-presentacion", "manaco-oracle-presentacion-data",
                             15211, "presentacion.json")


def config(target=STANDARD):
    RUNTIME.mkdir(exist_ok=True, mode=0o700)
    file = RUNTIME / target.settings_file
    if not file.exists():
        data = {key: "Ma9" + secrets.token_hex(18) for key in ["admin", "owner", "app", "test", "demo"]}
        data["secret_key"] = secrets.token_hex(40)
        file.write_text(json.dumps(data, indent=2))
        file.chmod(0o600)
    return json.loads(file.read_text())


def environment(role="app", target=STANDARD):
    cfg = config(target)
    return {**os.environ, "DJANGO_SETTINGS_MODULE": "config.settings", "DJANGO_SECRET_KEY": cfg["secret_key"], "DJANGO_DEBUG": "true",
            "ORACLE_DSN": target.dsn, "ORACLE_USER": "MANACO_" + role.upper(),
            "ORACLE_PASSWORD": cfg[role], "ORACLE_TEST_PASSWORD": cfg["test"]}


def manage(*args, role="app", target=STANDARD, env_extra=None):
    env = {**environment(role, target), **(env_extra or {})}
    return subprocess.run([sys.executable, str(ROOT / "manage.py"), *args], env=env, cwd=ROOT, check=True)


def db_start(target=STANDARD):
    cfg = config(target)
    if subprocess.run(["podman", "container", "exists", target.container]).returncode == 0:
        subprocess.run(["podman", "start", target.container], check=True)
        return False
    secret = f"{target.container}-pwd"
    if subprocess.run(["podman", "secret", "exists", secret]).returncode != 0:
        subprocess.run(["podman", "secret", "create", secret, "-"], input=cfg["admin"].encode(), check=True,
                       stdout=subprocess.DEVNULL)
    subprocess.run(["podman", "run", "-d", "--name", target.container, "--cpus=2", "--memory=2300m",
                    "--shm-size=1g", "-p", f"127.0.0.1:{target.port}:1521",
                    "--secret", secret + ",target=oracle_pwd,uid=54321",
                    "-e", "ORACLE_CHARACTERSET=AL32UTF8",
                    "-v", f"{target.volume}:/opt/oracle/oradata", IMAGE], check=True)
    return True


def bootstrap(target=STANDARD):
    import oracledb
    cfg = config(target)
    with oracledb.connect(user="system", password=cfg["admin"], dsn=target.dsn) as db:
        with db.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM dba_tablespaces WHERE tablespace_name='MANACO_DATA'")
            if not cur.fetchone()[0]:
                cur.execute("CREATE TABLESPACE MANACO_DATA DATAFILE '/opt/oracle/oradata/manaco_data.dbf' SIZE 100M AUTOEXTEND ON NEXT 10M MAXSIZE 1G")
            for role in ["owner", "app", "test"]:
                name = "MANACO_" + role.upper()
                cur.execute("select count(*) from all_users where username = :name", name=name)
                if not cur.fetchone()[0]:
                    # Solo nombres constantes y contraseña alfanumérica generada por esta herramienta.
                    cur.execute(f'CREATE USER {name} IDENTIFIED BY "{cfg[role]}" DEFAULT TABLESPACE MANACO_DATA QUOTA 100M ON MANACO_DATA')
                cur.execute(f"GRANT CREATE SESSION TO {name}")
                if role != "app":
                    cur.execute(f"GRANT CREATE TABLE, CREATE SEQUENCE, CREATE PROCEDURE, CREATE TRIGGER, CREATE VIEW TO {name}")
    manage("migrate", "--noinput", role="owner", target=target)
    # Sinónimos y permisos se limitan a los objetos de este proyecto.
    with oracledb.connect(user="system", password=cfg["admin"], dsn=target.dsn) as db:
        with db.cursor() as cur:
            cur.execute("select table_name from all_tables where owner='MANACO_OWNER'")
            for (name,) in cur.fetchall():
                cur.execute(f"GRANT SELECT ON MANACO_OWNER.{name} TO MANACO_APP")
                cur.execute(f"CREATE OR REPLACE SYNONYM MANACO_APP.{name} FOR MANACO_OWNER.{name}")
            for package in ["PKG_ACCESO", "PKG_INVENTARIO", "PKG_CUENTAS"]:
                cur.execute(f"GRANT EXECUTE ON MANACO_OWNER.{package} TO MANACO_APP")
                cur.execute(f"CREATE OR REPLACE SYNONYM MANACO_APP.{package} FOR MANACO_OWNER.{package}")
            cur.execute("GRANT INSERT, UPDATE, DELETE ON MANACO_OWNER.DJANGO_SESSION TO MANACO_APP")
            cur.execute("GRANT UPDATE (LAST_LOGIN) ON MANACO_OWNER.AUTH_USER TO MANACO_APP")
            for name in ["INV_PRODUCT", "INV_LOT", "INV_LOCATION"]:
                cur.execute(f"GRANT INSERT ON MANACO_OWNER.{name} TO MANACO_APP")
            # Metadatos del control: versiones/mediciones/escenarios solo anexables.
            for name in ["INV_CONTROL_POLICY", "INV_CONTROL_CALIBRATION", "INV_CONTROL_EVALUATION",
                         "INV_CONTROL_ALERT", "INV_REPL_RECOMMENDATION", "INV_CONTROL_SIMULATION", "INV_SUPPLIER"]:
                cur.execute(f"GRANT INSERT ON MANACO_OWNER.{name} TO MANACO_APP")
            cur.execute("GRANT UPDATE (EVALUATION_ID, ACTIVE) ON MANACO_OWNER.INV_CONTROL_ALERT TO MANACO_APP")
            cur.execute("GRANT UPDATE (STATUS, PURCHASE_LINE_ID) ON MANACO_OWNER.INV_REPL_RECOMMENDATION TO MANACO_APP")
            # Compras reutilizadas por la reposición: ninguna cantidad/valor de Kardex se hace editable.
            cur.execute("GRANT INSERT ON MANACO_OWNER.INV_PURCHASE_ORDER TO MANACO_APP")
            cur.execute('GRANT UPDATE ("NUMBER", STATUS, APPROVED_BY_ID, APPROVED_AT, CANCEL_REASON) ON MANACO_OWNER.INV_PURCHASE_ORDER TO MANACO_APP')
            cur.execute("GRANT INSERT ON MANACO_OWNER.INV_PURCHASE_LINE TO MANACO_APP")
            cur.execute("GRANT UPDATE (RECEIVED_QUANTITY) ON MANACO_OWNER.INV_PURCHASE_LINE TO MANACO_APP")
            cur.execute("GRANT UPDATE (PURCHASE_LINE_ID) ON MANACO_OWNER.INV_MOVEMENT TO MANACO_APP")
            # Reaplicación idempotente de permisos mínimos de metadatos y mantenimiento.
            for sql_file in ["0007_production_permissions.sql", "0009_core_permissions.sql"]:
                source = ROOT / "sql" / sql_file
                for statement in source.read_text().replace("MANACO_SCHEMA", "MANACO_OWNER").split(";"):
                    if statement.strip():
                        cur.execute(statement.strip())
    if target == PRESENTATION:
        manage("seed_presentation", role="owner", target=target,
               env_extra={"MANACO_PRESENTATION_PASSWORD": cfg["demo"]})
    else:
        manage("seed_demo", role="owner")
    print(f"Preparación terminada. Credenciales locales en .runtime/{target.settings_file} (campo demo).")


def upgrade_accounts():
    import oracledb

    manage("migrate", "inventory", "--noinput", role="owner")
    with oracledb.connect(user="system", password=config()["admin"], dsn="127.0.0.1:15210/FREEPDB1") as db:
        with db.cursor() as cursor:
            for name in ACCOUNT_OBJECTS:
                cursor.execute(f"CREATE OR REPLACE SYNONYM MANACO_APP.{name} FOR MANACO_OWNER.{name}")
    print("Gestión de cuentas instalada en el esquema operativo.")


def run_tests(target=STANDARD):
    manage("migrate", "--noinput", role="test", target=target)
    manage("flush", "--noinput", role="test", target=target)
    manage("test", "inventory.tests", "--keepdb", "--noinput", role="owner", target=target,
           env_extra={"MANACO_TEST_SETTINGS_FILE": target.settings_file})


def db_wait(target=STANDARD, *, first_start=False):
    import oracledb
    cfg = config(target)
    interval = 5
    attempts = 120 if first_start else 60
    print(f"Esperando a Oracle en 127.0.0.1:{target.port} (hasta {attempts * interval // 60} minutos)...", flush=True)
    for attempt in range(1, attempts + 1):
        try:
            with oracledb.connect(user="system", password=cfg["admin"],
                    dsn=target.dsn, tcp_connect_timeout=3, retry_count=0) as db:
                with db.cursor() as cur:
                    cur.execute("SELECT 1 FROM DUAL")
                    cur.fetchone()
            print("Oracle está disponible y acepta la conexión local.")
            return
        except oracledb.Error as exc:
            detail = str(exc)
            if "ORA-01017" in detail:
                status = subprocess.run(["podman", "inspect", target.container, "--format", "{{.State.Health.Status}}"], capture_output=True, text=True)
                if status.stdout.strip() == "healthy" and not first_start:
                    raise SystemExit("Oracle respondió, pero la credencial local no coincide. No se modificó la base.") from None
                message = "Oracle responde pero rechaza la credencial; puede seguir arrancando"
            elif "DPY-6001" in detail or "ORA-12514" in detail:
                message = "Oracle aún arrancando: el servicio FREEPDB1 todavía no está registrado"
            elif "DPY-6005" in detail or "DPY-6000" in detail:
                message = f"Oracle aún no acepta conexiones en 127.0.0.1:{target.port}"
            else:
                message = "Oracle aún no disponible: " + detail.splitlines()[0]
            print(f"  intento {attempt}/{attempts}: {message}", flush=True)
            if attempt < attempts:
                time.sleep(interval)
    raise SystemExit("Oracle aún no está disponible. Revise el estado del contenedor.")


def get_local_ips():
    ips = []
    try:
        import subprocess, re
        output = subprocess.check_output(["ip", "-4", "addr", "show"], text=True)
        matches = re.findall(r"inet\s+([0-9]+\.[0-9]+\.[0-9]+\.[0-9]+)/\d+\s+.*scope global", output)
        for ip in matches:
            if ip not in ips and not ip.startswith("127."):
                ips.append(ip)
    except Exception:
        pass
    if not ips:
        import socket
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ips.append(s.getsockname()[0])
            s.close()
        except Exception:
            ips.append("127.0.0.1")
    return ips


def build_defense_env_values(all_ips, port=8000, public_url=None):
    hosts = ["127.0.0.1", "localhost", "[::1]", *all_ips]
    origins = [f"http://127.0.0.1:{port}", f"http://localhost:{port}",
               *(f"http://{ip}:{port}" for ip in all_ips)]
    if public_url and urlparse(public_url).hostname:
        hostname = urlparse(public_url).hostname
        hosts.append(hostname)
        origins.append(f"https://{hostname}")
    return ",".join(dict.fromkeys(hosts)), ",".join(dict.fromkeys(origins))


def render_terminal_qr(url):
    from reportlab.graphics.barcode.qr import QrCodeWidget
    widget = QrCodeWidget(url)
    widget.qr.make()
    modules = widget.qr.modules
    blank = "  " * (len(modules) + 4)
    return "\n".join([blank, blank] + [
        "    " + "".join("██" if cell else "  " for cell in row) + "    "
        for row in modules] + [blank, blank])


def serve_defense(host=None, port=8000):
    import shutil
    import re

    all_ips = get_local_ips()
    if host and host not in all_ips:
        all_ips.append(host)
    env = environment()
    cloudflared_bin = shutil.which("cloudflared")
    if not cloudflared_bin:
        runtime_cf = RUNTIME / "cloudflared"
        if runtime_cf.exists() and os.access(runtime_cf, os.X_OK):
            cloudflared_bin = str(runtime_cf)

    cf_proc = None
    public_url = None

    if cloudflared_bin:
        print("Iniciando túnel seguro Cloudflare...")
        try:
            cf_proc = subprocess.Popen(
                [cloudflared_bin, "tunnel", "--url", f"http://127.0.0.1:{port}"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True, bufsize=1
            )
            found_url = [None]
            url_ready = threading.Event()
            def drain_stderr():
                for line in cf_proc.stderr:
                    if found_url[0] is None:
                        match = re.search(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com", line)
                        if match:
                            found_url[0] = match.group(0)
                            url_ready.set()
            threading.Thread(target=drain_stderr, daemon=True).start()
            url_ready.wait(timeout=15.0)
            public_url = found_url[0]
        except Exception as e:
            print(f"Aviso: No se pudo iniciar túnel: {e}")

    env["DJANGO_ALLOWED_HOSTS"], env["DJANGO_CSRF_ORIGINS"] = build_defense_env_values(all_ips, port, public_url)
    env["DJANGO_DEBUG"] = "false"
    print("\n" + "=" * 78)
    print("MANACO · SERVIDOR DE DEFENSA EN VIVO (RED DUAL)")
    print("=" * 78)
    if public_url:
        print("  ★ OPCIÓN 1 (Recomendada · Túnel HTTPS global para celulares con datos o Wi-Fi):")
        print(f"      {public_url}")
        print(render_terminal_qr(public_url))
        print("Escanee con la cámara del celular para copiar el enlace https:// y use 'Pegar' en la app MANACO.")
        print("      (Sin bloqueos de firewall ni aislamiento de red)")
        print()
    print("  ★ OPCIÓN 2 (Red Local directa):")
    print("Solo en red local controlada (tráfico HTTP sin TLS).")
    for ip in all_ips:
        label = "Wi-Fi" if ip.startswith("10.") else "Cable / Ethernet"
        print(f"      http://{ip}:{port}  [{label}]")
    print("=" * 78)
    print("Presione Ctrl+C para detener el servidor.\n")

    try:
        subprocess.run(
            [sys.executable, "manage.py", "runserver", f"0.0.0.0:{port}", "--noreload", "--insecure"],
            cwd=ROOT, env=env, check=True
        )
    except KeyboardInterrupt:
        print("\nServidor de defensa detenido.")
    finally:
        if cf_proc and cf_proc.poll() is None:
            print("\nCerrando túnel Cloudflare...")
            cf_proc.terminate()
            try:
                cf_proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                cf_proc.kill()
                cf_proc.wait()


def main():
    if sys.argv[1:2] == ["presentacion"]:
        options = argparse.ArgumentParser(prog="local.py presentacion")
        options.add_argument("operation", choices=("iniciar", "preparar", "ejecutar", "pruebas", "carga-test", "detener"))
        options.add_argument("--puerto", type=int, default=8000)
        options.add_argument("--host", default="127.0.0.1")
        args = options.parse_args(sys.argv[2:])
        if args.operation == "iniciar":
            created = db_start(PRESENTATION)
            db_wait(PRESENTATION, first_start=created)
        elif args.operation == "preparar":
            bootstrap(PRESENTATION)
        elif args.operation == "ejecutar":
            host = args.host
            command = ["runserver", f"{host}:{args.puerto}", "--noreload"]
            env_extra = None
            if host != "127.0.0.1":
                import ipaddress
                try:
                    address = ipaddress.IPv4Address(host)
                except ipaddress.AddressValueError:
                    options.error("--host debe ser una dirección IPv4 privada.")
                if not address.is_private or address.is_loopback or address.is_unspecified or address.is_link_local:
                    options.error("--host debe ser una dirección IPv4 privada de esta PC.")
                env_extra = {"DJANGO_DEBUG": "false", "DJANGO_ALLOWED_HOSTS": host,
                             "DJANGO_CSRF_ORIGINS": f"http://{host}:{args.puerto}"}
                command.append("--insecure")
            manage(*command, target=PRESENTATION, env_extra=env_extra)
        elif args.operation == "pruebas":
            run_tests(PRESENTATION)
        elif args.operation == "carga-test":
            manage("seed_presentation", role="test", env_extra={"MANACO_PRESENTATION_PASSWORD": config()["demo"]})
        else:
            subprocess.run(["podman", "stop", "--time", "-1", PRESENTATION.container], check=True)
        return
    if sys.argv[1:2] == ["cuentas-tecnico"]:
        technical = argparse.ArgumentParser(prog="local.py cuentas-tecnico")
        technical.add_argument("--entorno", required=True, choices=("owner", "test"))
        technical.add_argument("--presentacion", action="store_true")
        options, command = technical.parse_known_args(sys.argv[2:])
        manage("cuentas_tecnico", *command, role=options.entorno,
               target=PRESENTATION if options.presentacion else STANDARD)
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["db-start", "db-stop", "db-wait", "setup", "serve", "serve-lan", "serve-defense", "check", "test", "demo-data", "upgrade-accounts"])
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    if args.action == "db-start": db_start()
    elif args.action == "db-wait": db_wait()
    # Espera el cierre normal de Oracle; nunca escalar a SIGKILL por tiempo.
    elif args.action == "db-stop": subprocess.run(["podman", "stop", "--time", "-1", CONTAINER], check=True)
    elif args.action == "setup": bootstrap()
    elif args.action == "upgrade-accounts": upgrade_accounts()
    elif args.action == "demo-data": manage("seed_practice", role="owner")
    elif args.action == "check": manage("check")
    elif args.action == "test":
        run_tests()
    elif args.action == "serve": manage("runserver", "127.0.0.1:8000", "--noreload")
    elif args.action == "serve-defense":
        serve_defense(host=args.host if args.host != "127.0.0.1" else None)
    elif args.action == "serve-lan":
        import ipaddress
        address = ipaddress.ip_address(args.host)
        if address.version != 4 or not address.is_private or address.is_loopback or address.is_unspecified or address.is_link_local or address.is_multicast:
            raise SystemExit("Indique --host con la dirección privada de esta PC en la red local.")
        env = environment()
        env["DJANGO_ALLOWED_HOSTS"] = f"localhost,127.0.0.1,{address}"
        env["DJANGO_CSRF_ORIGINS"] = f"http://{address}:8000"
        subprocess.run([sys.executable, "manage.py", "runserver", f"{address}:8000", "--noreload"],
                       cwd=ROOT, env=env, check=True)


if __name__ == "__main__":
    main()

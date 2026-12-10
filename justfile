default:
    @just --list

instalar:
    uv sync --locked

bd-iniciar:
    uv run scripts/local.py db-start

esperar-bd:
    uv run scripts/local.py db-wait

preparar:
    uv run scripts/local.py setup

ejecutar:
    uv run scripts/local.py serve

presentacion-iniciar:
    uv run scripts/local.py presentacion iniciar

presentacion-preparar:
    uv run scripts/local.py presentacion preparar

presentacion-ejecutar puerto="8000":
    uv run scripts/local.py presentacion ejecutar --puerto {{quote(puerto)}}

presentacion-detener:
    uv run scripts/local.py presentacion detener

presentacion-pruebas:
    uv run scripts/local.py presentacion pruebas

red direccion:
    uv run scripts/local.py serve-lan --host {{quote(direccion)}}

# Inicia el servidor dual para la defensa (LAN 0.0.0.0:8000 + túnel seguro opcional).
defensa:
    uv run scripts/local.py serve-defense

# Compila y firma el paquete instalable dist/manaco-inventario.apk.
apk:
    uv run scripts/build_apk.py

verificar:
    uv run scripts/local.py check

# Añade datos sintéticos y ubicaciones, sin borrar ni duplicar aperturas.
datos-demo:
    uv run scripts/local.py demo-data

pruebas:
    uv run scripts/local.py test

bd-detener:
    uv run scripts/local.py db-stop

# Pausa Oracle para una copia física en frío y vuelve a iniciarlo.
respaldar:
    uv run scripts/recovery.py backup --pause-approved

verificar-respaldo carpeta:
    uv run scripts/recovery.py verify {{quote(carpeta)}}

# Recupera exclusivamente en un contenedor/volumen nuevos y después los detiene.
restaurar-prueba carpeta:
    uv run scripts/recovery.py restore {{quote(carpeta)}}

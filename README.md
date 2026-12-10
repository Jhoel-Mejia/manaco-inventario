# Sistema de inventarios y producción

Aplicación con Django y Oracle para coordinar almacenes en Cochabamba y Santa
Cruz: compras, fabricación, transferencias, reposición y reportes. Se utiliza
desde un navegador y dispone de un contenedor Android con WebView.

Es un proyecto académico contextualizado en MANACO. Los productos, recetas,
costos y escenarios de demostración son sintéticos; no representan información
empresarial verificada.

## Funcionalidades

- Acceso por rol, alta y retiro de acceso por almacén, y cambio de contraseña propio.
- Catálogo compartido (alta y edición conservadora de productos, ubicaciones y
  proveedores), lotes con gestión auditable de calidad (`CUARENTENA` →
  `APTO`/`RECHAZADO`), existencias, reservas y Kardex.
- Compras con aprobación y recepción parcial por línea.
- Fabricación con recetas versionadas, OT, reservas, entregas, retornos,
  mermas, declaración e inspección del terminado.
- Transferencias con despacho, tránsito, recepción parcial y resolución de
  diferencias (`FALTANTE`, `DANADO`, `SOBRANTE`) por Jefatura.
- Reposición SS/ROP/EOQ y simulación comparativa reproducible.
- Reportes históricos y exportación PDF/XLSX.
- Trazabilidad por lote en ambos sentidos con compras, calidad, fabricación y
  transferencias.

## Documentación

- [Manual técnico](docs/manual-tecnico.md) ([Word editable](docs/manual-tecnico.docx)): instalación, configuración,
  arquitectura, rutas de archivos, pruebas y mantenimiento.
- [Manual de usuario](docs/manual-usuario.pdf). Guía visual por rol, con
  pasos y capturas anotadas. Incluye acceso y cuentas por almacén, trazabilidad
  por lote, cambios de calidad y resolución de diferencias en traslados.
- [Estructura SQL de la base de datos](docs/defensa/base-de-datos-completa.sql).
  Contiene definiciones del esquema, sin registros ni contraseñas. Es una
  referencia para lectura e ingeniería inversa; la instalación utiliza las
  migraciones de Django y sus SQL versionados en `sql/`.
- [Modelo entidad–relación](docs/defensa/modelo-entidad-relacion.pdf).
- [Licencia MIT](LICENSE).

## Requisitos

- Linux con Podman en modo rootless.
- Python 3.14, `uv` y `just`.
- Espacio y memoria para Oracle Database Free. El contenedor local tiene
  un límite de 2300 MB de RAM y dos CPU.
- Para Android: JDK y Android SDK con Platform 34 y Build-Tools 34.0.0.
- Para las pruebas de interfaz: Chrome/Chromium y `playwright-cli`.

Las dependencias Python están fijadas en `uv.lock`. Oracle es el único motor
de ejecución; no se requiere MySQL ni SQLite.

## Primera instalación

Desde una copia del repositorio, con las herramientas del sistema disponibles:

```sh
git clone https://github.com/Jhoel-Mejia/manaco-inventario.git
cd manaco-inventario
just instalar
just bd-iniciar
just esperar-bd
just preparar
just verificar
just ejecutar
```

Abrir **http://127.0.0.1:8000/**.

`just preparar` crea los esquemas, aplica las migraciones y carga datos
sintéticos. Es un paso de instalación inicial. Las cuentas de demostración
son `bodega.cba`, `bodega.scz`, `jefatura`, `supervisor` y `consulta`.
La contraseña generada se consulta localmente en el campo `demo` de
`.runtime/local.json`; no se distribuye una contraseña compartida en Git.

La configuración privada y el volumen Oracle forman una instalación vinculada.
Conservarlos juntos: borrar `.runtime/local.json` y conservar el volumen no
constituye una reinstalación válida.

## Presentación reproducible

```sh
just instalar
just presentacion-iniciar
just presentacion-preparar
just presentacion-ejecutar
```

Abrir **http://127.0.0.1:8000/** con `jefatura` o `consulta`. El campo `demo`
de `.runtime/presentacion.json` contiene la contraseña local. La base de
presentación tiene su propio volumen y escucha en `127.0.0.1:15211`. Volver
a preparar la misma instancia conserva sus registros y evita duplicar la carga.

En Cochabamba, **Trazabilidad** permite buscar `ADH-2417` y seguir su recepción,
liberación de calidad y consumo en `PT-CBA-007`. Desde el lote terminado se
pueden abrir sus materiales y seguir la transferencia a Santa Cruz. En
**Control de reposición**, `EMP-STD-01` presenta una recomendación para recorrer
la compra y la recepción. Los productos, importes y operaciones de partida son
inventados para la exposición.

El APK utiliza el mismo sitio. El [manual técnico](docs/manual-tecnico.md#presentación-web-y-anexo-android)
describe el acceso al entorno de presentación por una red privada.

## Arranque habitual

```sh
just bd-iniciar
just esperar-bd
just ejecutar
```

Mantener la terminal del servidor abierta. `Ctrl+C` detiene Django;
`just bd-detener` apaga Oracle conservando su volumen. Reiniciar el servidor
después de cambiar código: los comandos locales usan `--noreload`.

Para acceso desde otro dispositivo de una red privada controlada:

```sh
just red 192.168.1.50
```

Sustituir la dirección de ejemplo por la IPv4 privada actual de la PC.
`just defensa` ofrece una sesión de demostración con enlace HTTPS temporal
si encuentra `cloudflared`. Ambas opciones requieren que servidor y Oracle
permanezcan activos. Los comandos de servidor comparten el puerto 8000:
ejecutar una sola modalidad a la vez.

El servidor integrado se destina al desarrollo y a demostraciones supervisadas.
El [manual técnico](docs/manual-tecnico.md#12-despliegue) describe los requisitos
pendientes para una instalación productiva.

En **Cuentas**, Jefatura concede o retira acceso a Bodega y Supervisión de
Producción. Gerencia hace lo mismo para Jefatura. Cada operación se realiza en
el almacén activo. El [manual técnico](docs/manual-tecnico.md#gestión-de-cuentas)
describe el primer ingreso, el mantenimiento de Gerencia y la actualización de
instalaciones existentes.

## Pruebas

La prueba de contenido de PDF usa `pdftotext`, incluido en Poppler.

```sh
just verificar
uv run python -m unittest scripts/test_local_stop.py
uv run python scripts/test_recovery.py
just pruebas
```

La suite Oracle prepara y vacía **MANACO_TEST**. No ejecutar pruebas contra
MANACO_OWNER ni usar la suite para reiniciar los datos de una demostración.
Las pruebas que comparten TEST deben ejecutarse en secuencia.

Para interfaz, con un servidor local en 8000:

```sh
uv run python scripts/verify_browser.py
uv run python scripts/browser_completions.py
uv run python scripts/browser_core_gaps.py
uv run python scripts/browser_accounts.py
```

El flujo de [CI en GitHub Actions](.github/workflows/ci.yml) ejecuta en cada push
y pull request `ruff`, compilación de sintaxis, `manage.py check`, comprobación
de migraciones, enlaces locales y la suite unitaria sin Oracle.

Los scripts generan capturas y registros en `evidence/`, excluido de Git.
La emulación móvil no sustituye una prueba física en el teléfono.

## Android

```sh
just apk
```

El script localiza el SDK por `ANDROID_HOME`, `ANDROID_SDK_ROOT`,
`~/Android/Sdk` o `.runtime/android-sdk/`. Genera
`dist/manaco-inventario.apk` con una firma de depuración propia de la instalación.
El SDK, el APK y las claves permanecen fuera del repositorio.

## Organización del código

| Ruta | Responsabilidad |
| --- | --- |
| `config/` | Configuración Django y adaptador Oracle |
| `inventory/` | Modelo, formularios, vistas, servicios y pruebas |
| `inventory/migrations/` | Evolución versionada del esquema |
| `sql/` | Paquetes y permisos consumidos por las migraciones |
| `templates/`, `static/` | Interfaz SSR y comportamiento del navegador |
| `android-app/` | Contenedor Android |
| `scripts/` | Operación local, compilación, recuperación y QA |
| `docs/` | Un manual técnico, uno de usuario y referencia SQL |

Para ubicar una funcionalidad concreta, consultar el
[mapa de componentes con rutas completas](docs/manual-tecnico.md#2-mapa-del-código).
Por ejemplo, las consultas de reportes están en `inventory/reports.py`, las
vistas en `inventory/report_views.py` y la exportación en
`inventory/report_exports.py`. No están en `inventory/migrations/`.

## Colaboración

Para proponer una mejora, describir el problema, el comportamiento esperado y
cómo se verificó el cambio. Mantener estas reglas:

- Las escrituras de stock pertenecen a `PKG_INVENTARIO`; los servicios Python
  coordinan la transacción. No añadir una vía alternativa mediante ORM/admin.
- Los paquetes no deben ejecutar `COMMIT` propio.
- Los cambios SQL van en migraciones nuevas. No reescribir migraciones ya
  aplicadas ni su SQL asociado.
- Conservar los controles por rol, almacén, estado y clave de confirmación.
- Agregar verificaciones proporcionales al cambio, con datos separados.
- No subir secretos, sesiones, datos operativos, respaldos, SDK ni outputs.

El `.gitignore` limita los archivos públicos. Para incorporar un archivo nuevo
en la raíz, en `docs/` o en `scripts/`, revisar sus reglas de inclusión.

## Límites actuales

- La confirmación de operaciones requiere conexión; no existe una cola offline.
- Conteos físicos, ajustes y reubicación interna entre estantes quedan como
  ampliaciones posteriores.
- Los parámetros de reposición son estimados y deben justificar su fuente.
- La simulación no altera existencias ni demuestra resultados empresariales.
- El terminado se valora por material consumido; la merma aprobada se separa
  como pérdida. No se incluyen costos laborales o fabriles supuestos.
- Solo Gerencia descarga PDF/XLSX, desde un navegador estándar.

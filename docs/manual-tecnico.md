# Manual técnico

Sistema de inventarios y producción · edición pública, diciembre de 2026.

Este documento está dirigido a quien instala, opera o modifica el código.
Describe la implementación existente y sus límites. Los datos de demostración
son sintéticos y no certifican procesos ni resultados internos de MANACO.

Contenido: [arquitectura](#1-arquitectura), [mapa del código](#2-mapa-del-código),
[instalación](#3-instalación-inicial), [configuración](#4-configuración),
[operación](#5-operación-habitual), [Oracle](#6-base-de-datos),
[reglas funcionales](#7-reglas-y-secuencias), [reportes](#8-reportes),
[conectividad](#9-conectividad-y-seguridad), [Android](#10-android),
[pruebas](#11-pruebas), [despliegue](#12-despliegue),
[recuperación](#13-respaldo-y-recuperación),
[diagnóstico](#14-diagnóstico) y [mantenimiento](#15-mantenimiento).

## 1. Arquitectura

La interfaz es HTML renderizado por Django. El navegador mantiene una sesión
y envía formularios con protección CSRF. Las vistas resuelven usuario, rol y
almacén, validan datos y llaman a servicios de aplicación. Los servicios
coordinan la transacción y llaman a Oracle cuando la operación afecta stock.

`PKG_ACCESO` valida acceso a operaciones. `PKG_INVENTARIO` modifica cantidades,
reservas, valoración y Kardex. Los paquetes no hacen `COMMIT` propio: una
operación completa se confirma o revierte desde el servicio Python.

Android contiene una WebView que accede al mismo servidor. No mantiene una
base de inventario independiente ni un segundo conjunto de reglas de negocio.
La simulación calcula escenarios y guarda resultados sin ejecutar compras ni
modificar existencias operativas.

## 2. Mapa del código

Todas las rutas siguientes parten de la raíz del repositorio. Los nombres son
enlaces a los archivos. Una carpeta de migraciones contiene la evolución del
esquema, no las vistas, consultas ni exportaciones de reportes.

| Componente | Ruta completa | Responsabilidad |
| --- | --- | --- |
| Configuración | [config/settings.py](../config/settings.py) | Aplicaciones, middleware, Oracle, sesiones, estáticos y logging |
| Rutas de acceso | [config/urls.py](../config/urls.py) | Acceso, salida de sesión e inclusión de rutas del inventario |
| Rutas funcionales | [inventory/urls.py](../inventory/urls.py) | URL y vista asociada a cada operación |
| Adaptador Oracle | [config/oracle/base.py](../config/oracle/base.py) | Introspección del historial accesible por la cuenta de aplicación |
| Modelo de datos | [inventory/models.py](../inventory/models.py) | Entidades, restricciones y relaciones del ORM |
| Migraciones | [inventory/migrations/](../inventory/migrations/) | Evolución del esquema y compilación versionada de paquetes |
| SQL versionado | [sql/](../sql/) | Código PL/SQL y permisos utilizados por las migraciones |
| Stock | [inventory/services.py](../inventory/services.py) | Servicios de movimientos y coordinación de operaciones de inventario |
| Vistas generales | [inventory/views.py](../inventory/views.py) | Existencias, Kardex, catálogo, compras, BOM, OT, contexto y salud |
| Catálogo, calidad y cuenta | [inventory/catalog.py](../inventory/catalog.py), [inventory/catalog_views.py](../inventory/catalog_views.py) | Edición conservadora de maestros, calidad de lotes vía PL/SQL y cambio de contraseña propio |
| Formularios generales | [inventory/forms.py](../inventory/forms.py) | Validación de catálogo, calidad, contraseña, movimientos, compras y producción base |
| Compras | [inventory/purchasing.py](../inventory/purchasing.py) | Órdenes, líneas, aprobación, cancelación y recepción |
| Producción base | [inventory/production.py](../inventory/production.py) | Recetas, OT, autorización, reservas y entregas |
| Retornos y mermas | [inventory/dispositions.py](../inventory/dispositions.py), [inventory/disposition_views.py](../inventory/disposition_views.py), [inventory/disposition_forms.py](../inventory/disposition_forms.py) | Disposición de material entregado y revisión de merma |
| Cierre de producción | [inventory/completions.py](../inventory/completions.py), [inventory/completion_views.py](../inventory/completion_views.py), [inventory/completion_forms.py](../inventory/completion_forms.py) | Declaración, devolución para corregir y recepción del terminado |
| Transferencias | [inventory/transfers.py](../inventory/transfers.py), [inventory/transfer_views.py](../inventory/transfer_views.py), [inventory/transfer_forms.py](../inventory/transfer_forms.py) | Guías, reservas, despacho, recepción, actas y resolución de diferencias |
| Reposición | [inventory/control.py](../inventory/control.py), [inventory/control_views.py](../inventory/control_views.py), [inventory/control_forms.py](../inventory/control_forms.py) | Medición, políticas, recomendaciones y compra vinculada |
| Cálculos SS/ROP/EOQ | [inventory/control_math.py](../inventory/control_math.py) | Fórmulas decimales, precisión y redondeo operativo |
| Simulación | [inventory/control_simulation.py](../inventory/control_simulation.py), [static/control.js](../static/control.js) | Motor comparativo y exploración del gráfico diario |
| Consultas de reportes | [inventory/reports.py](../inventory/reports.py) | Autorización, consultas, copias de sesión y formato de valores |
| Vistas de reportes | [inventory/report_views.py](../inventory/report_views.py) | Generación, paginación, descarga y respuestas HTTP |
| Filtros de reportes | [inventory/report_forms.py](../inventory/report_forms.py) | Fechas, producto/familia y validación de filtros |
| Exportación de reportes | [inventory/report_exports.py](../inventory/report_exports.py) | Construcción de PDF y XLSX |
| Pantalla de reportes | [templates/inventory/reports.html](../templates/inventory/reports.html) | Formulario, tabla, resumen y botones de descarga |
| Plantilla común | [templates/base.html](../templates/base.html) | Navegación, contexto, cabecera y acceso a la cuenta |
| Estilos | [static/app.css](../static/app.css) | Diseño y adaptación a escritorio/teléfono |
| Formularios y conectividad | [static/app.js](../static/app.js) | Pre-sonda, avisos de cambios y estado de envío |
| Caché de HTML | [inventory/middleware.py](../inventory/middleware.py) | Política de no almacenamiento del HTML autenticado |
| Android | [android-app/src/bo/edu/manaco/inventario/MainActivity.java](../android-app/src/bo/edu/manaco/inventario/MainActivity.java), [android-app/AndroidManifest.xml](../android-app/AndroidManifest.xml) | Servidor, navegación WebView y recuperación de carga |
| Operación local | [scripts/local.py](../scripts/local.py), [justfile](../justfile) | Oracle local, configuración privada, preparación y servidor |
| Compilación Android | [scripts/build_apk.py](../scripts/build_apk.py) | Herramientas SDK, compilación, alineación y firma de depuración |
| Recuperación | [scripts/recovery.py](../scripts/recovery.py) | Copia física en frío y restauración exclusivamente aislada |
| Integración continua | [.github/workflows/ci.yml](../.github/workflows/ci.yml) | Lint, chequeos Django, enlaces y pruebas unitarias sin Oracle |

### Dónde intervenir según el cambio

- **Añadir un filtro a un reporte:** revisar `inventory/report_forms.py`,
  `inventory/reports.py`, `inventory/report_views.py` y
  `templates/inventory/reports.html`. Agregar cobertura en
  [inventory/tests_reports.py](../inventory/tests_reports.py).
- **Cambiar el PDF o Excel exportado:** revisar `inventory/report_exports.py`.
  Mantener la copia consultada, los permisos, los valores exactos y las guardas
  contra textos ejecutables en hojas de cálculo.
- **Cambiar una regla de OT:** revisar `inventory/production.py` o
  `inventory/completions.py`, según la etapa, y sus formularios/vistas.
  Si afecta stock, conservar la vía PL/SQL y agregar una migración SQL nueva.
- **Modificar el esquema:** actualizar `inventory/models.py` y crear una
  migración nueva en `inventory/migrations/`. Si compila SQL desde archivo,
  agregar un archivo nuevo en `sql/`; no sobrescribir uno aplicado.
- **Corregir una pantalla:** ubicar primero su URL en `inventory/urls.py`,
  seguir la vista y después la plantilla que renderiza. Los estilos comunes
  están en `static/app.css`.
- **Cambiar una URL o validación de Android:** revisar `MainActivity.java` y
  recompilar con `just apk`; una modificación HTML no modifica el selector nativo.

## 3. Instalación inicial

### Requisitos

El flujo automatizado usa Linux, Podman rootless, Python 3.14, `uv` y `just`.
Las dependencias directas son Django 5.2, python-oracledb, ReportLab y openpyxl;
las versiones resueltas se conservan en [uv.lock](../uv.lock).

Oracle corre con la imagen fijada por digest en `scripts/local.py`. El
contenedor dispone de dos CPU, 2300 MB de límite de memoria y 1 GB de memoria
compartida. Estos son límites de configuración, no resultados de capacidad o
concurrencia. Se necesita espacio adicional para imagen, volumen y respaldos.

### Preparar una instalación nueva

```sh
just instalar
just bd-iniciar
just esperar-bd
just preparar
just verificar
just ejecutar
```

`just instalar` sincroniza el entorno con el lockfile. `bd-iniciar` crea o
inicia el contenedor. `esperar-bd` comprueba que el servicio Oracle acepte una
consulta. `preparar` crea cuentas/esquemas, aplica migraciones y prepara datos
sintéticos. El último comando sirve la aplicación en http://127.0.0.1:8000/.

La preparación inicial no es un método para reiniciar una instalación usada.
Conservar su `.runtime/local.json` junto con el volumen Oracle. Si existe un
contenedor con el nombre reservado por este proyecto, revisar a qué instalación
pertenece antes de preparar otra copia del código en el mismo equipo.

### Cuentas de demostración

| Cuenta | Rol y contexto inicial |
| --- | --- |
| `bodega.cba` | Bodega de Cochabamba |
| `bodega.scz` | Bodega de Santa Cruz |
| `jefatura` | Jefe de Almacenes, con asignaciones en ambas ciudades |
| `supervisor` | Supervisor de Producción de Cochabamba |
| `consulta` | Gerente de Operaciones, con asignaciones en ambas ciudades |

La contraseña se genera en cada instalación y se consulta localmente en el
campo `demo` de `.runtime/local.json`. No se incluye un secreto reutilizable
en el repositorio. La creación repetida de datos demo no restablece las
contraseñas de cuentas ya existentes.

## 4. Configuración

`scripts/local.py` inyecta el entorno necesario al ejecutar Django. Los
secretos locales se generan con valores aleatorios y quedan en `.runtime/`,
excluido de Git. `config/settings.py` no carga automáticamente un archivo `.env`.

| Variable | Uso |
| --- | --- |
| `DJANGO_SECRET_KEY` | Clave privada de Django; obligatoria |
| `DJANGO_DEBUG` | Depuración; la configuración general tiene valor predeterminado falso |
| `DJANGO_ALLOWED_HOSTS` | Lista de hosts exactos admitidos, separados por comas |
| `DJANGO_CSRF_ORIGINS` | Orígenes confiables para formularios |
| `ORACLE_DSN` | Servicio Oracle; el flujo local usa `127.0.0.1:15210/FREEPDB1` |
| `ORACLE_USER` | Cuenta de ejecución; normalmente `MANACO_APP` |
| `ORACLE_PASSWORD` | Contraseña privada de la cuenta; obligatoria |
| `ORACLE_TEST_PASSWORD` | Contraseña de `MANACO_TEST` para pruebas |
| `COOKIE_SECURE` | Activa cookies de sesión/CSRF limitadas a HTTPS |
| `ANDROID_HOME`, `ANDROID_SDK_ROOT` | Ubicación de un SDK Android existente |

No incluir valores reales en commits, incidencias, capturas o ejemplos. Una
instalación externa debe crear sus propios secretos. Los comandos locales
configuran el pool Oracle con mínimo 1 y máximo 4 conexiones por proceso.

## 5. Operación habitual

### Iniciar y detener

```sh
just bd-iniciar
just esperar-bd
just ejecutar
```

Mantener el servidor en su terminal. `Ctrl+C` detiene Django;
`just bd-detener` realiza el apagado de Oracle sin borrar el volumen y sin
escalar a una terminación forzada por tiempo. Los datos persisten entre arranques.

### Acceso por red privada

```sh
just red 192.168.1.50
```

La dirección es ilustrativa: sustituirla por la IPv4 privada actual del equipo.
El teléfono debe poder comunicarse con esa red y puerto. Este comando no
modifica el firewall. HTTP local corresponde a una red controlada.

### Demostración con enlace temporal

```sh
just defensa
```

Escucha en `0.0.0.0:8000` y busca `cloudflared` en el PATH o en
`.runtime/cloudflared`. Si obtiene un túnel, muestra enlace HTTPS y QR; sin
túnel imprime las direcciones locales. Solo admite sus hosts y orígenes CSRF
exactos. Usa depuración desactivada y sirve estáticos para la demostración.
El enlace puede cambiar con cada arranque. `Ctrl+C` cierra también el túnel.

Las modalidades de servidor comparten puerto 8000. Elegir una y no iniciarlas
simultáneamente. El arranque usa `--noreload`: reiniciar Django tras cambiar código.

### Presentación web y anexo Android

```sh
just presentacion-iniciar
just presentacion-preparar
just presentacion-ejecutar
```

La presentación instala Oracle en `manaco-oracle-presentacion-data` y usa el
puerto Oracle local 15211. El campo `demo` de `.runtime/presentacion.json`
contiene la clave de los cinco usuarios de la carga. El entorno anterior usa
el volumen `manaco-oracle-i1-data` y los comandos `just bd-iniciar` y
`just ejecutar`. Selecciona un servidor web para usar el puerto 8000.

La carga de presentación crea dos almacenes, nueve SKU, una compra parcial,
dos OT, dos GTI, cambios de calidad y políticas de reposición con simulación.
Se ejecuta en una sola transacción y utiliza los servicios normales para
registrar stock y Kardex. Una repetición reconoce la apertura existente. Para
detener su base conservando el volumen, usa `just presentacion-detener`.

Para el APK en una red privada, detén el servidor web de presentación y
sustituye la dirección de ejemplo por la IPv4 de la PC en esa red.

```sh
uv run python scripts/local.py presentacion ejecutar --host 192.168.1.50
```

En el APK configura la dirección y el puerto 8000. La demostración principal
se realiza en el navegador de la PC. Para PDF y XLSX, usa un navegador estándar.

## 6. Base de datos

### Referencia SQL

La estructura completa está en
[docs/defensa/base-de-datos-completa.sql](defensa/base-de-datos-completa.sql).
Su exportación documenta 40 tablas, 309 columnas, 88 claves foráneas y los tres
paquetes de acceso, inventario y cuentas con sus cuerpos. No contiene filas, contraseñas
ni instrucciones para crear usuarios.
El [modelo entidad–relación](defensa/modelo-entidad-relacion.pdf) resume los
vínculos principales y enumera las claves foráneas vigentes.

El archivo se destina a consulta e ingeniería inversa. No sustituye un
respaldo ni debe ejecutarse sobre el esquema operativo. La instalación y las
actualizaciones siguen las migraciones de Django y los archivos SQL
versionados en `sql/`. La gestión de cuentas está definida en las migraciones
`0020` y `0021` y en [el paquete de cuentas](../sql/0011_account_management.sql).

### Separación de cuentas

| Esquema/cuenta | Responsabilidad |
| --- | --- |
| `MANACO_OWNER` | Objetos operativos y aplicación de migraciones |
| `MANACO_APP` | Cuenta limitada de ejecución, con sinónimos y permisos por objeto/columna |
| `MANACO_TEST` | Datos y objetos aislados para las pruebas |

`SYS`/`SYSTEM` no son cuentas de la aplicación. Las herramientas de preparación
y recuperación utilizan una cuenta administrativa para acciones explícitas
de infraestructura. La ejecución habitual de Django utiliza `MANACO_APP`.

### Evolución y regeneración de referencia

El modelo ORM se declara en `inventory/models.py`. La historia está en
`inventory/migrations/`. Algunas migraciones compilan archivos SQL por su
nombre exacto: deben permanecer junto al código al clonar el repositorio.

Para actualizar la documentación del esquema de una instalación propia:

```sh
uv run python scripts/export_schema_documentation.py
```

Usa `--presentacion` para exportar desde la base de presentación.

El script consulta el diccionario y las fuentes PL/SQL en una transacción de
solo lectura. Reescribe la referencia SQL y genera un inventario JSON local,
excluido de Git. Revisar el SQL antes de publicarlo y no incluir datos de filas.

## 7. Reglas y secuencias

Los permisos se evalúan por usuario, rol y almacén activo. Una cuenta de una
ciudad no obtiene acceso a otra por cambiar un parámetro de URL. Todos los
procesos deben conservar responsable, documento y estado admisible.

### Catálogo, calidad de lotes y cuenta

- **Edición conservadora de maestros:** Jefatura puede editar y activar/desactivar
  productos, ubicaciones y proveedores mediante permisos `UPDATE` por columna.
  `SKU`, `unidad`, `paso` y `código` de proveedor permanecen inmutables para
  proteger el Kardex, la valoración y las políticas. Se bloquea desactivar
  ubicaciones con saldo, reservas o GTI pendientes/reservadas, y productos con
  stock, reservas o documentos abiertos (o desmarcar `fabricable` si existe BOM
  activa u OT abierta).
- **Gestión de calidad de lotes:** solo Jefatura cambia la condición del lote
  mediante `PKG_INVENTARIO.cambiar_calidad_lote`, registrando un historial
  inmutable en `INV_LOT_QUALITY_EVENT` (sin mover stock físico). Transiciones
  admitidas: `CUARENTENA → APTO/RECHAZADO` y `APTO → CUARENTENA/RECHAZADO`.
  `RECHAZADO` es terminal. Se bloquea sacar un lote de `APTO` mientras existan
  reservas activas (`RESERVED > 0`) en cualquier almacén.
- **Cambio de contraseña propio:** cualquier usuario autenticado puede actualizar
  su propia clave desde `/cuenta/contrasena/`, conservando su sesión activa.
  El cambio comprueba que la contraseña vigente siga siendo la que el usuario
  validó. Así, un restablecimiento concurrente invalida el intento anterior.

### Gestión de cuentas

- En **Cuentas**, Jefatura gestiona accesos de Bodega y Supervisión de Producción.
  Gerencia gestiona accesos de Jefatura. La autorización se comprueba para el
  almacén activo en Django y en `PKG_CUENTAS`.
- Para cada alta se genera una clave temporal válida durante 24 horas. La
  persona que da el alta la entrega en privado. El usuario debe cambiarla antes
  de operar. La reemisión desde la aplicación corresponde a la autoridad del
  almacén cuando la cuenta sigue pendiente de activación y tiene un solo
  almacén. El responsable técnico atiende las cuentas con acceso a varios
  almacenes y la recuperación de contraseñas definitivas.
- Para dar acceso a otro almacén se utiliza el usuario existente. Retirar el
  acceso elimina la asignación de ese almacén y conserva la identidad, sus
  operaciones históricas y las asignaciones restantes. El servidor vuelve a
  comprobar la asignación en cada petición.
- `MANACO_APP` ejecuta `PKG_CUENTAS` y lee las tablas de activación y auditoría.
  Las altas, asignaciones y bajas se realizan mediante el paquete, en una
  transacción coordinada por Django. El historial registra quién ejecutó
  cada acción. Las claves se guardan en Oracle como hashes de Django.

Para actualizar una instalación existente, el responsable técnico ejecuta
`uv run python scripts/local.py upgrade-accounts` con Oracle activo y reinicia
Django. Esto aplica las migraciones y prepara los sinónimos de ejecución.

El responsable técnico usa el comando local con `--entorno test` o
`--entorno owner` según el esquema autorizado. Añade `--presentacion` para
administrar la instalación de presentación. Estos ejemplos usan TEST.

```sh
uv run python scripts/local.py cuentas-tecnico --entorno test alta-gerencia gerente.nuevo --almacen DEMO-CBA --nombres "Nombre" --apellidos "Apellido"
uv run python scripts/local.py cuentas-tecnico --entorno test asignar-gerencia gerente.nuevo --almacen DEMO-SCZ
uv run python scripts/local.py cuentas-tecnico --entorno test retirar-gerencia gerente.nuevo --almacen DEMO-SCZ
uv run python scripts/local.py cuentas-tecnico --entorno test restablecer gerente.nuevo
```

El alta y el restablecimiento indican la ruta de un archivo de entrega privado
en `.runtime/claves-temporales/`. El responsable técnico lo entrega por un canal
privado y lo retira después de la entrega.

### Trazabilidad por lote

Jefatura y Gerencia consultan **Trazabilidad** en los almacenes donde tienen
ese rol. La búsqueda combina SKU y código porque el código de lote se puede
repetir en productos distintos. El detalle presenta movimientos, documentos,
calidad por almacén y guías de transferencia que pasan por el almacén activo.
Los enlaces respetan los permisos de la pantalla que recibe la consulta.

El origen y destino de fabricación proceden de consumos positivos y
recepciones confirmadas de producción. Al abrir un lote relacionado se
consulta el siguiente vínculo directo. Las declaraciones sin recepción no
aportan lotes terminados. La consulta solo lee datos de inventario.

### Compras

Jefatura crea OC y líneas, revisa y aprueba. Bodega recibe por línea, en una
o varias recepciones. Cada recepción registra su ingreso, Kardex y cantidad
pendiente en una transacción. Aprobar no incrementa físico; recibir sí.
No puede recibirse más de lo pendiente. Una OC sin recepciones puede
cancelarse según el estado admitido.

### Fabricación

1. Jefatura registra un producto fabricable y una BOM activa con componentes.
2. Supervisor o Jefatura crea OT; se conservan los requerimientos de esa receta.
3. Jefatura autoriza. Bodega reserva por material/lote/ubicación.
4. Bodega entrega contra las reservas. Reservar reduce disponible; entregar
   descuenta físico, consume reserva y registra salida.
5. Bodega registra retorno útil inspeccionado cuando existe. Supervisor
   declara merma; Jefatura la aprueba o rechaza. No se registra otra salida
   física por un material que ya fue entregado.
6. Supervisor confirma consumo y producción real. Las mermas pendientes
   bloquean esta declaración. La OT pasa a `PENDIENTE_CIERRE` y congela materiales.
7. Bodega inspecciona y recibe la totalidad declarada, o devuelve para corregir.
   Recibir ingresa terminado, libera reservas sobrantes y cierra la OT.
   Devolver no ingresa stock y conserva el intento anterior en el historial.

Por entrega: entregado = retorno útil + merma aprobada + consumo declarado.
El terminado se valora con el material consumido. La merma aprobada es pérdida
separada; no se agregan costos laborales o fabriles supuestos. El cierre no
admite recepción parcial. Una OT con entregas no usa la cancelación previa.

### Transferencias

Jefatura crea una GTI autorizada desde origen. Bodega de origen reserva y
despacha. Bodega de destino recibe por partes hasta completar. El despacho
crea tránsito: no es todavía disponible en destino. La recepción conserva el
valor trasladado y recalcula el costo promedio del destino.

Solo se cancela antes del despacho. El acta de diferencia bloquea las recepciones
ordinarias y deja la GTI en `CON_DIFERENCIA` hasta que Jefatura asignada al
almacén de destino resuelva el acta mediante `PKG_INVENTARIO.resolver_diferencia_transferencia`
con clave de confirmación idempotente, documento y motivo:

- **Rechazar acta (`RECHAZADA`):** conserva el acta en el historial y reabre la
  GTI a su estado previo (`EN_TRANSITO` o `RECIBIDA`), permitiendo continuar o
  documentar un incidente posterior.
- **Aprobar `FALTANTE` o `DANADO` (`PERDIDA_TRANSITO`):** descuenta cantidad y
  valor proporcional del tránsito como pérdida sin crear stock en destino. Si
  aún queda saldo pendiente en tránsito, la GTI vuelve a `EN_TRANSITO`; cuando
  se liquida el 100 % (`recibido + perdido = despachado`), cierra como
  `CERRADA_DIFERENCIA`.
- **Aprobar `SOBRANTE`:** Jefatura elige entre **ingresar el excedente** a una
  ubicación activa de destino (`INGRESO_SOBRANTE`, movimiento `ENTRADA` vía
  `PKG_INVENTARIO` valorado al costo unitario de la GTI) o **cierre
  administrativo sin ingreso** (`CIERRE_ADMIN`, devolución física al origen).

### Reposición y simulación

Jefatura conserva versiones de calibración con demanda, plazos, variaciones,
factor de servicio y costos estimados. `inventory/control_math.py` utiliza
Decimal, precisión 40 y las fórmulas implementadas:

- `SS = Z × sqrt(L × sigma_d² + d² × sigma_L²)`.
- `ROP = d × L + SS`.
- `EOQ = sqrt(2 × D × K / H)`.

`d` es demanda diaria; `L`, plazo medio en días calendario; `sigma_d` y
`sigma_L`, sus desviaciones; `D`, demanda anual; `K`, costo por pedido;
`H`, costo anual de tenencia por unidad. `D`, `K` y `H` deben ser positivos.
SS/ROP se redondean hacia arriba al paso; EOQ al paso más cercano, con mínimo
de un paso de compra.

El semáforo usa disponible apto y vigente. La posición para decidir reposición
es apto + OC aprobada pendiente + tránsito apto - compromisos. Se evita contar
dos veces una reserva incluida en OT/GTI. Jefatura puede convertir una
recomendación vigente en OC en borrador; todavía debe aprobarse y recibirse.

Jefatura/Gerencia comparan `(s,Q)` y `(s,S)` con la misma demanda y plazos del
escenario y una semilla reproducible. Se admiten horizontes de 1 a 365 días.
La simulación no altera stock ni emite compras reales. Su subtotal modelado
incluye pedido y tenencia; no precio de compra ni costo de faltantes.

## 8. Reportes

Entrada: `/reportes/`. `inventory/report_views.py` selecciona el formulario de
`inventory/report_forms.py`, llama a `inventory/reports.py` para construir la
consulta y renderiza `templates/inventory/reports.html`. La descarga POST en
`/reportes/exportar/<formato>/` usa `inventory/report_exports.py`.

Jefatura/Gerencia generan existencias al corte y Kardex por período; solamente
Gerencia exporta PDF/XLSX. Los resultados quedan en copias de sesión ligadas al
usuario y almacén: hasta tres copias, 30 minutos y 5000 filas. La paginación y
la exportación reutilizan esa copia; no reconsultan silenciosamente el estado
actual. Una copia vencida o inválida debe generarse de nuevo.

Las cantidades se presentan por unidad; los importes visibles se redondean,
pero los totales se calculan antes. XLSX conserva los valores originales en
la hoja `Exactos` y trata textos como datos no ejecutables. Los reportes no
reconstruyen reservas ni calidad histórica de los lotes.

## 9. Conectividad y seguridad

`GET /salud/` hace una consulta a Oracle y devuelve 200 con estado `ok`, o
503 con `unavailable`, siempre con `Cache-Control: no-store`. Es una
comprobación puntual, no una medición continua de disponibilidad.

El HTML autenticado utiliza una política de no almacenamiento. Los formularios
operativos hacen una pre-sonda antes de enviar. Si se detecta falta de conexión,
se conserva el formulario en esa pestaña y se ofrece reintentar. No hay cola
offline, Service Worker ni sincronización posterior.

Al modificar `static/app.js`, conservar el input oculto
`data-submitter-mirror="1"` de `showPendingSubmission` antes de deshabilitar el
botón: mantiene `confirm=yes` y otras acciones. `_lastSubmitter` debe filtrar
por la propiedad DOM `btn.type === "submit"`. La guarda `beforeunload` advierte
antes de abandonar formularios modificados, pero no los guarda de forma durable.

Si el resultado es incierto después de enviar, consultar el documento antes
de repetir. La clave de confirmación y los controles transaccionales ayudan a
evitar duplicados. No registrar cuerpos de formularios, secretos ni cookies en
logs. La configuración usa sesiones HttpOnly, CSRF y protección frente a frames.

## 10. Android

Fuentes: `android-app/`. Requiere JDK, Android SDK Platform 34 y Build-Tools
34.0.0. No usa Gradle ni AndroidX. El mínimo es API 24 y el objetivo API 34.

```sh
just apk
```

`scripts/build_apk.py` busca herramientas por variables del SDK, `~/Android/Sdk`
y `.runtime/android-sdk`. La salida es `dist/manaco-inventario.apk`, con
keystore de depuración propio en `.runtime/debug.keystore`. La firma de
distribución productiva debe planificarse por separado.

Si faltan herramientas, el script ofrece `uv run scripts/build_apk.py --setup-sdk`.
Ese comando descarga componentes de Google, acepta licencias e intenta
compilar; ejecutarlo solamente al decidir instalar ese SDK. No es necesario
para ejecutar la aplicación web.

La actividad valida el origen del servidor: HTTPS o HTTP privado/loopback,
sin credenciales, rutas adicionales, query ni fragmentos. No resuelve DNS en
el hilo principal. Los errores de red o HTTP 502–504 de la navegación principal
permiten reintentar o cambiar servidor.

La recuperación vuelve a una GET segura, sin reenviar POST. Conservar la guarda
`lastMainFrameNavWasGet` cuando se actualiza `lastSafeGetUrl`. Mantener los
callbacks estáticos para compatibilidad con d8. Las descargas muestran un
aviso para usar un navegador estándar. El APK no funciona como inventario offline.

## 11. Pruebas

La variante `just presentacion-pruebas` prepara el esquema TEST del Oracle de
presentación y ejecuta la misma suite. La base que usa la demostración queda
separada en OWNER.

### Comprobaciones sin vaciar Oracle

```sh
just verificar
uv run python -m unittest scripts/test_local_stop.py
uv run python scripts/test_recovery.py
uv run python scripts/check_migrations.py
uv run python scripts/check_migrations.py --presentacion
```

Los tests de apagado/recuperación usan simulaciones y no apagan ni restauran
el contenedor real. `check_migrations.py` consulta el historial en solo lectura.
`just verificar` realiza el chequeo de configuración de Django.

### Integración Oracle

```sh
just pruebas
```

El comando aplica migraciones y vacía `MANACO_TEST`, y después ejecuta la suite.
Nunca usarlo contra OWNER ni mientras se ensaya con datos de TEST. Las pruebas
se agregan a [inventory/tests.py](../inventory/tests.py), que enlaza los módulos
de producción, transferencias, control, cierre, reportes, conectividad y cierre
de brechas (`inventory/tests_core_gaps.py`), cuentas y trazabilidad. El flujo de
[CI en GitHub Actions](../.github/workflows/ci.yml) verifica lint (`ruff`),
compilación, migraciones, enlaces y la suite unitaria sin Oracle en cada push.

### Navegador

Con Chrome/Chromium y `playwright-cli` instalados y el servidor local activo:

```sh
uv run python scripts/verify_browser.py
uv run python scripts/browser_completions.py
uv run python scripts/browser_core_gaps.py
uv run python scripts/browser_accounts.py
uv run python scripts/browser_traceability.py --presentacion
```

La primera prueba administra un servidor QA local y prepara TEST; la segunda
reutiliza el circuito de producción desde cero y comprueba su cierre. Otros
scripts `scripts/browser_*.py` cubren módulos específicos. Ejecutarlos en
secuencia. `scripts/qa_runtime.py` comprueba que APP resuelva `MANACO_TEST`,
con paquetes locales válidos, antes de admitir las peticiones de QA.

Se generan evidencias locales, excluidas del repositorio. El viewport móvil
comprueba adaptación visual, no conectividad física de un teléfono. Para una
regresión, registrar comando, resultado y escenario; no afirmar pruebas que
no se ejecutaron ni modificar tests para ocultar un fallo.

## 12. Despliegue

La distribución incluye un entorno local de desarrollo y demostración. Una
instalación continua requiere configurar servidor WSGI, HTTPS, estáticos,
supervisión, secretos, respaldos y monitoreo adecuados a su entorno.

`config/wsgi.py` expone la aplicación. Configurar variables privadas, hosts y
orígenes exactos; mantener `DEBUG=false`, activar cookies seguras bajo HTTPS
y servir `STATIC_ROOT` desde el servidor correspondiente. Revisar el logging
sin incorporar datos sensibles y ejecutar `manage.py check --deploy` con la
configuración de destino. El `runserver` integrado no es un servidor productivo.
[Referencia de despliegue de Django](https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/).

No se incluye una configuración productiva universal, una medición de carga
ni una política automática de retención. Publicar el código no publica ni
certifica una instancia productiva.

## 13. Respaldo y recuperación

El procedimiento de esta sección se aplica a `manaco-oracle-i1-data` y a su
configuración `.runtime/local.json`. Para reproducir el punto de partida de la
presentación, utiliza la carga inicial en una instalación nueva de
presentación. Conserva juntos su volumen y `.runtime/presentacion.json` si
necesitas retener operaciones practicadas después de esa carga.

El procedimiento implementado es una copia física con cierre limpio de Oracle
y conservación del volumen completo y de su imagen exacta. No copia datafiles
de una base abierta ni promete portabilidad entre versiones. La variante Lite
utilizada no dispone de la vía Data Pump/XDB comprobada para este proyecto.

### Crear una copia

Coordinar una pausa de la aplicación y evitar cambios de datos, permisos o
código hasta que Oracle termine de reiniciar. `just respaldar` autoriza esa
pausa en el script. Requiere al menos 10 GiB libres:

```sh
just respaldar
```

Genera `.runtime/backups/<identificador>/` con `oracle.tar.gz`,
`project.tar.gz`, `local.json` y `manifest.json`. Incluye secretos, usuarios,
sesiones y todos los esquemas del volumen: es privado y no debe subirse a Git.
El script vuelve a iniciar Oracle en el bloque de finalización.

Si se interrumpe el equipo, conservar la copia parcial, iniciar Oracle con
`just bd-iniciar` y `just esperar-bd`, y no dar el respaldo por válido sin
verificar su manifiesto y ensayar la restauración.

### Verificar y restaurar en aislamiento

```sh
just verificar-respaldo '.runtime/backups/<identificador>'
just restaurar-prueba '.runtime/backups/<identificador>'
```

La integridad SHA-256 detecta alteraciones accidentales; no autentica una
copia maliciosa. Usar respaldos propios de origen confiable. La restauración
requiere 12 GiB libres y al menos 3,5 GiB combinados de RAM disponible y swap.

El script crea un contenedor, volumen y puerto loopback nuevos, restaura allí
y compara tablas, metadatos, paquetes, permisos y acceso APP. También verifica
el código recuperado y el historial de migraciones. No migra, siembra ni vacía
la réplica. Detiene esa réplica al terminar y conserva su volumen y `target.json`.

Conservar el resultado `verified` y la identificación de recursos. La
promoción sobre una instalación habitual y la eliminación de volúmenes son
operaciones separadas: no utilizar la restauración de prueba como sustitución
automática de OWNER. Una copia en el mismo disco no cubre la pérdida de ese disco.

## 14. Diagnóstico

| Síntoma | Qué comprobar | Acción |
| --- | --- | --- |
| Conexión Oracle rechazada al arrancar | Estado de `manaco-oracle-i1` y puerto loopback 15210 | `just bd-iniciar`, luego `just esperar-bd` |
| Oracle responde, pero falta el servicio | Apertura de FREEPDB1 todavía en curso | Esperar la comprobación; no recrear el volumen |
| Credencial local no coincide | Configuración `.runtime/local.json` de esa instalación | Recuperar su configuración correspondiente; no regenerarla a ciegas |
| Puerto 8000 ocupado | Otro servidor ya activo | Usar la instancia existente o cerrar su terminal antes de arrancar otra |
| Acción no disponible | Rol, almacén y estado del documento | Comparar permisos y precondiciones; no saltar controles |
| No aparece un terminado para crear OT | Fabricable activo y BOM activa con componentes | Corregir el catálogo/receta autorizados |
| No permite declarar producción | Entregas, balance y actas de merma pendientes | Resolver las actas y revisar el material por entrega |
| HTTP 410 al abrir/descargar reporte | Copia vencida, reemplazada o ajena | Generar otra consulta con filtros válidos |
| Descarga no disponible en APK | Restricción del contenedor WebView | Usar un navegador estándar como Gerencia |
| El teléfono no llega al servidor local | IP actual, red, puerto, firewall y aislamiento del punto de acceso | Comprobar la conectividad de esa red; actualizar el origen del APK |

Consultar errores Django en la terminal del servidor y estado de Oracle con
`podman ps -a` o `podman logs --tail 30 manaco-oracle-i1`. No adjuntar secretos,
configuración privada ni registros sensibles a una incidencia pública.

## 15. Mantenimiento

1. Ubicar la funcionalidad en el mapa de código y seguir URL, vista, formulario,
   servicio, plantilla y persistencia según lo que se modifica.
2. Conservar separación de permisos, unidades, precisión decimal y estados.
3. Para SQL nuevo, crear migración y archivo nuevos; conservar los aplicados.
4. Si se cambia una pantalla, revisar teclado, foco, errores y vista móvil.
5. Ejecutar pruebas proporcionales y registrar resultados. Las escrituras de
   prueba pertenecen a TEST; nunca vaciar datos operativos.
6. Reiniciar Django para cargar código y actualizar esta documentación si
   cambian comandos, rutas, reglas, configuración o límites públicos.

Las fuentes de ejecución son el código y las migraciones. Los manuales orientan
su uso, pero no reemplazan las validaciones implementadas. Para proponer una
mejora, abrir una incidencia o un pull request con problema, cambio y evidencia.

### Referencias

- [Django 5.2: documentación de bases de datos y Oracle](https://docs.djangoproject.com/en/5.2/ref/databases/#oracle-notes).
- [Django 5.2: despliegue](https://docs.djangoproject.com/en/5.2/howto/deployment/).
- [Django 5.2: comprobaciones de despliegue](https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/).

Estas referencias explican la plataforma. Los comandos, rutas, límites y reglas
de este manual corresponden al código de este repositorio.

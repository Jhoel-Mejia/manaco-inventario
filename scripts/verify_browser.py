"""QA en Chrome aislado. Escrituras de navegador exclusivamente en MANACO_TEST.

Lee credenciales locales sin imprimirlas. Nunca guarda cookies en evidence/.
"""
import json
import os
import subprocess
import sys
from tempfile import NamedTemporaryFile
import time
import urllib.request
from uuid import uuid4
from local import ROOT, RUNTIME, config, environment, manage

sys.path.insert(0, str(ROOT))
EVIDENCE = ROOT / "evidence"
EVIDENCE.mkdir(exist_ok=True)
cfg = config()
session = "manaco-functional"
commands = []
results = []


def cli(*args, sensitive=()):
    result = subprocess.run(["playwright-cli", "-s=" + session, *args], cwd=ROOT,
                            capture_output=True, text=True, timeout=90)
    safe = result.stdout + result.stderr
    for value in (cfg["demo"], *sensitive):
        safe = safe.replace(value, "[REDACTED]")
    commands.append({"command": list(args), "exit": result.returncode, "output": safe})
    if result.returncode or "### Error" in result.stdout:
        raise RuntimeError(safe[-3500:])
    return result.stdout


def code(source):
    return cli("run-code", source)


def private_code(source, *sensitive):
    with NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".js", dir=RUNTIME) as file:
        file.write(source)
        file.flush()
        return cli("run-code", "--filename=" + file.name, sensitive=sensitive)


def login(port, username="bodega.cba"):
    # El archivo privado temporal evita poner contraseñas en argumentos o salida de herramientas.
    source = """async page => {
      page.removeAllListeners('dialog');
      page.on('dialog', async dialog => { await dialog.accept(); });
      await page.goto('http://127.0.0.1:PORT/acceso/');
      if (/académic/i.test(await page.locator('body').innerText())) throw new Error('Quedó una etiqueta académica en el acceso');
      await page.getByLabel('Usuario', {exact:true}).fill(USERNAME);
      await page.getByLabel('Contraseña', {exact:true}).fill(PASSWORD);
      await page.getByRole('button',{name:'Ingresar'}).click();
      await page.getByRole('heading',{name:'Existencias',exact:true}).waitFor();
      if (/académic/i.test(await page.locator('body').innerText())) throw new Error('Quedó una etiqueta académica en la interfaz');
      if (await page.locator('body').getAttribute('class') !== 'look-sobria') throw new Error('No aplica la variante C');
      return {login:true,theme:'sobria'};
    }""".replace("PORT", str(port)).replace("USERNAME", json.dumps(username)).replace("PASSWORD", json.dumps(cfg["demo"]))
    private_code(source)


def main():
    manage("migrate", "--noinput", role="test")
    manage("flush", "--noinput", role="test")
    manage("seed_demo", role="test")
    (RUNTIME / "browser.json").write_text(json.dumps({"browser": {"browserName": "chromium", "isolated": True,
        "launchOptions": {"channel": "chrome", "headless": True, "chromiumSandbox": True},
        "contextOptions": {"viewport": {"width": 1366, "height": 900}}}}))
    os.environ.update(environment("test"))
    import django
    django.setup()
    from inventory.models import (Product, Lot, Warehouse, Location, Balance, Movement,
                                  Supplier, PurchaseOrder, PurchaseOrderLine, WorkOrder)
    from inventory.production import (activate_bom, add_bom_line, authorize_work_order,
                                      create_bom, create_work_order)
    from inventory.services import register_movement
    from django.contrib.auth import get_user_model
    from django.utils import timezone
    product, _ = Product.objects.get_or_create(sku="QA-PAR", defaults={"name": "Par para prueba de interfaz", "family": "Prueba UI", "unit": "PAR", "quantity_step": 1})
    lot, _ = Lot.objects.get_or_create(product=product, code="QA-LOTE")
    oc_product, _ = Product.objects.get_or_create(sku="QA-OC-PAR", defaults={"name": "Par para compra QA", "family": "Prueba UI", "unit": "PAR", "quantity_step": 1})
    prod_component, _ = Product.objects.get_or_create(sku="QA-MAT", defaults={"name": "Material para producción QA", "family": "Prueba UI", "unit": "UNIDAD", "quantity_step": 1})
    prod_finished, _ = Product.objects.get_or_create(sku="QA-PROD", defaults={"name": "Producto terminado QA", "family": "Prueba UI", "unit": "PAR", "quantity_step": 1, "manufacturable": True})
    prod_lot, _ = Lot.objects.get_or_create(product=prod_component, code="QA-MAT-LOTE")
    warehouse = Warehouse.objects.get(code="DEMO-CBA")
    location = Location.objects.filter(warehouse=warehouse).first()
    scz = Warehouse.objects.get(code="DEMO-SCZ")
    chief = get_user_model().objects.get(username="jefatura")
    supervisor = get_user_model().objects.get(username="supervisor")
    worker = get_user_model().objects.get(username="bodega.cba")
    supplier, _ = Supplier.objects.get_or_create(code="QA-PROV", defaults={"name": "Proveedor QA", "lead_time_days": 4})
    oc_order = PurchaseOrder.objects.create(number="OC-QA-001", warehouse=warehouse, supplier=supplier,
        status=PurchaseOrder.Status.APPROVED, created_by=chief, approved_by=chief, approved_at=timezone.now())
    oc_line = PurchaseOrderLine.objects.create(purchase_order=oc_order, product=oc_product, quantity=100, unit_cost=10)
    oc_draft = PurchaseOrder.objects.create(number="OC-QA-DRAFT", warehouse=warehouse, supplier=supplier,
        status=PurchaseOrder.Status.DRAFT, created_by=chief)
    register_movement(key=str(uuid4()), user_id=worker.id, warehouse_id=warehouse.id,
        lot_id=prod_lot.id, location_id=location.id, kind="ENTRADA", quantity="100",
        unit_cost="5", document="QA-PROD-ENTRADA")
    prod_bom = create_bom(product=prod_finished, user=chief)
    add_bom_line(bom=prod_bom, component=prod_component, quantity="2")
    activate_bom(bom=prod_bom)
    prod_order = create_work_order(warehouse=warehouse, product=prod_finished, quantity="10", user=supervisor)
    authorize_work_order(order=prod_order, user=chief)
    prod_material = prod_order.materials.get(product=prod_component)
    if Movement.objects.filter(lot=lot).exists():
        raise RuntimeError("Ejecutar primero just pruebas para preparar MANACO_TEST. No se borran movimientos desde este script.")
    server_log = (RUNTIME / "browser-server.log").open("w")
    server = subprocess.Popen([sys.executable, "manage.py", "runserver", "127.0.0.1:8002", "--noreload"],
        cwd=ROOT, env=environment("test"), stdout=server_log, stderr=subprocess.STDOUT)
    try:
        for _ in range(40):
            try:
                with urllib.request.urlopen("http://127.0.0.1:8002/acceso/", timeout=2) as response:
                    if response.status == 200: break
            except OSError: time.sleep(.5)
        else: raise RuntimeError("El servidor de QA no inició.")
        cli("open", "http://127.0.0.1:8000/acceso/", "--config=" + str(RUNTIME / "browser.json"))
        login(8000)
        code("""async page => {
          await page.setViewportSize({width:1366,height:900});
          await page.screenshot({path:'evidence/desktop.png',fullPage:true});
          await page.setViewportSize({width:390,height:844});
          if (await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw new Error('Desbordamiento móvil');
          const account = page.locator('.mobile-account');
          if (!(await account.innerText()).includes('bodega.cba') || !(await account.innerText()).includes('Bodeguero')) throw new Error('Identidad móvil incompleta');
          const profile = account.locator('summary');
          const box = await profile.boundingBox();
          if (!box || box.width < 44 || box.height < 44) throw new Error('Perfil sin área táctil suficiente');
          await profile.click();
          const exit = await account.getByRole('button', {name:'Cerrar sesión'}).boundingBox();
          if (!exit || exit.width < 44 || exit.height < 44) throw new Error('Salir sin área táctil suficiente');
          await profile.press('Escape');
          if (await account.getByRole('button', {name:'Cerrar sesión'}).isVisible()) throw new Error('El perfil no se cerró con Escape');
          if (!(await page.locator('.warehouse-badge small').isVisible())) throw new Error('Ciudad oculta');
          if (await page.locator('#toggle-offline-sim, #offline-queue-drawer').count()) throw new Error('DOM offline residual');
                    await page.screenshot({path:'evidence/mobile.png',fullPage:true});
          return {runtimeRead:true,mobileOverflow:false};
        }""")
        results.append("Login y lectura con MANACO_APP; C · Sobria; escritorio y móvil sin desbordamiento global.")
        login(8002)
        code(f"""async page => {{
          await page.setViewportSize({{width:1366,height:900}});
          await page.goto('http://127.0.0.1:8002/movimientos/nuevo/?warehouse={warehouse.id}');
          await page.getByLabel('Producto y lote',{{exact:true}}).selectOption('{lot.id}');
          await page.getByLabel('Ubicación',{{exact:true}}).selectOption('{location.id}');
          await page.getByLabel('Cantidad',{{exact:true}}).fill('100');
          await page.locator('#id_unit_cost').fill('10');
          await page.getByLabel('Documento de respaldo',{{exact:true}}).fill('QA-ENTRADA-01');
          await page.getByRole('button',{{name:'Revisar movimiento'}}).click();
          await page.getByRole('heading',{{name:/Entrada.*100/}}).waitFor();
          await page.locator('#id_document').dispatchEvent('input');
          await page.route('**/salud/', route => route.fulfill({{status:503,body:'{{}}'}}));
          await page.getByRole('button',{{name:'Confirmar movimiento'}}).click();
          await page.locator('#connectivity-alert').waitFor({{state:'visible'}});
          if (await page.locator('#id_document').inputValue() !== 'QA-ENTRADA-01') throw new Error('Corte perdió entradas');
          const blockedUrl = page.url();
          await page.getByRole('link',{{name:'Existencias',exact:true}}).click();
          if (page.url() !== blockedUrl) throw new Error('Enlace navegó sin conexión');
          const dirty = await page.evaluate(() => {{
            const event = new Event('beforeunload',{{cancelable:true}});
            window.dispatchEvent(event);
            return event.defaultPrevented;
          }});
          if (!dirty) throw new Error('Guarda perdida tras corte');
          const blockedGet = await page.evaluate(() => {{
            const form=document.createElement('form'); form.method='get'; document.body.append(form);
            const event=new Event('submit',{{bubbles:true,cancelable:true}}); form.dispatchEvent(event);
            form.remove(); return event.defaultPrevented;
          }});
          if (!blockedGet) throw new Error('Filtro GET no bloqueado');
          await page.unroute('**/salud/');
          await page.locator('#retry-connectivity-btn').click();
          await page.locator('#connectivity-alert').waitFor({{state:'hidden'}});
          const posted = page.waitForRequest(r => r.method()==='POST' && r.url().includes('/movimientos/nuevo/'));
          await page.getByRole('button',{{name:'Confirmar movimiento'}}).click();
          if (!(await posted).postData().includes('confirm=yes')) throw new Error('Confirmación perdida');
          await page.getByRole('heading',{{name:'Todo registrado.'}}).waitFor();
          await page.screenshot({{path:'evidence/receipt-entry.png',fullPage:true}});
          return {{entry:true}};
        }}""")
        if Balance.objects.get(lot=lot).quantity != 100: raise RuntimeError("Saldo de entrada distinto de 100.")
        results.append("Entrada de 100 mediante revisión y confirmación real del formulario; comprobante y saldo correctos.")
        code(f"""async page => {{
          await page.goto('http://127.0.0.1:8002/movimientos/nuevo/?warehouse={warehouse.id}');
          await page.getByLabel('Tipo de movimiento',{{exact:true}}).selectOption('SALIDA');
          await page.getByLabel('Producto y lote',{{exact:true}}).selectOption('{lot.id}');
          await page.getByLabel('Ubicación',{{exact:true}}).selectOption('{location.id}');
          await page.getByLabel('Cantidad',{{exact:true}}).fill('101');
          await page.getByLabel('Documento de respaldo',{{exact:true}}).fill('QA-EXCESO-01');
          await page.getByRole('button',{{name:'Revisar movimiento'}}).click();
          await page.getByRole('button',{{name:'Confirmar movimiento'}}).click();
          await page.getByText('Stock disponible insuficiente.',{{exact:false}}).waitFor();
          if (await page.locator('#id_quantity').inputValue() !== '101') throw new Error('Perdió cantidad');
          if (await page.locator('#id_document').inputValue() !== 'QA-EXCESO-01') throw new Error('Perdió documento');
          if (!await page.locator('#form-error').evaluate(el=>el===document.activeElement)) throw new Error('Error sin foco');
          await page.screenshot({{path:'evidence/error-preserved.png',fullPage:true}});
          await page.locator('#id_quantity').fill('30');
          await page.locator('#id_document').fill('QA-SALIDA-01');
          await page.getByRole('button',{{name:'Revisar movimiento'}}).click();
          await page.getByRole('button',{{name:'Confirmar movimiento'}}).click();
          await page.getByRole('heading',{{name:'Todo registrado.'}}).waitFor();
          await page.reload();
          return {{excessRejected:true,inputPreserved:true,recovered:true}};
        }}""")
        if Balance.objects.get(lot=lot).quantity != 70 or Movement.objects.filter(lot=lot).count() != 2:
            raise RuntimeError("La salida o el recargo del comprobante alteraron el saldo inesperadamente.")
        results.append("Salida excesiva rechazada con foco y entradas conservadas; corregir a 30 deja 70 y dos asientos.")
        code(f"""async page => {{
          await page.goto('http://127.0.0.1:8002/?warehouse={warehouse.id}&q=QA-PAR');
          await page.setViewportSize({{width:390,height:844}});
          await page.screenshot({{path:'evidence/mobile-70.png',fullPage:true}});
          if (await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw new Error('Desbordamiento');
          await page.goto('http://127.0.0.1:8002/movimientos/nuevo/?warehouse={warehouse.id}');
          await page.locator('#id_quantity').focus();
          await page.keyboard.press('Tab');
          if (!await page.locator('#id_unit_cost').evaluate(el=>el===document.activeElement)) throw new Error('Orden de teclado incorrecto');
          await page.locator('#id_quantity').fill('12');
          await page.setViewportSize({{width:844,height:390}});
          if (await page.locator('#id_quantity').inputValue() !== '12') throw new Error('Perdió formulario al rotar');
          await page.setViewportSize({{width:390,height:844}});
          await page.screenshot({{path:'evidence/mobile-form.png',fullPage:true}});
          return {{keyboard:true,rotationPreservesInput:true}};
        }}""")
        results.append("Teclado y cambio de orientación emulados conservan entrada; formulario móvil revisado.")
        code("""async page => {
          let prompted = false;
          page.removeAllListeners('dialog');
          page.once('dialog', async dialog => { prompted = true; await dialog.dismiss(); });
          await page.getByRole('link',{name:'Existencias',exact:true}).click();
          await page.waitForTimeout(400);
          if (!prompted) throw new Error('No se advirtió el abandono de un movimiento pendiente');
          return {unsavedWarning:true};
        }""")
        results.append("El navegador advierte antes de abandonar un movimiento pendiente; la cancelación conserva el formulario.")
        qa_location_code = "QA-UBI-SCZ / E-02 / N-01"
        login(8002, "jefatura")
        code(f"""async page => {{
          page.removeAllListeners('dialog');
          page.on('dialog', async dialog => {{ await dialog.accept(); }});
          await page.setViewportSize({{width:1366,height:900}});
          await page.goto('http://127.0.0.1:8002/?warehouse={warehouse.id}');
          await page.getByLabel('Almacén activo',{{exact:true}}).selectOption('{scz.id}');
          await page.getByRole('button',{{name:'Cambiar'}}).click();
          await page.waitForLoadState('networkidle');
          if (await page.getByLabel('Almacén activo').locator('option:checked').getAttribute('value') !== '{scz.id}') throw new Error('Existencias no cambió a Santa Cruz');
          if (!(await page.locator('.warehouse-badge').innerText()).includes('Santa Cruz')) throw new Error('Falta distintivo de almacén activo');
          await page.screenshot({{path:'evidence/stock-scz.png',fullPage:true}});
          await page.getByRole('link',{{name:'Catálogo y ubicaciones'}}).click();
          await page.waitForLoadState('networkidle');
          if (await page.getByLabel('Almacén activo').locator('option:checked').getAttribute('value') !== '{scz.id}') throw new Error('Catálogo perdió Santa Cruz');
          if (/académic/i.test(await page.locator('body').innerText())) throw new Error('Quedó una etiqueta académica en Catálogo');
          const rows = await page.locator('#ubicaciones table tbody tr').count();
          if (rows < 1) throw new Error('Catálogo sin listado de ubicaciones');
          await page.locator('#id_location-code').fill('{qa_location_code}');
          await page.getByRole('button',{{name:'Crear ubicación'}}).click();
          await page.waitForLoadState('networkidle');
          await page.getByText('creada en Almacén Santa Cruz',{{exact:false}}).waitFor();
          if (await page.getByText('{qa_location_code}',{{exact:true}}).count() < 1) throw new Error('No aparece la ubicación creada');
          await page.evaluate(() => window.scrollTo(0,0));
          await page.screenshot({{path:'evidence/catalog-scz.png',fullPage:true}});
          await page.locator('#id_location-code').fill('{qa_location_code}');
          await page.getByRole('button',{{name:'Crear ubicación'}}).click();
          await page.waitForLoadState('networkidle');
          await page.getByText('Ya existe la ubicación',{{exact:false}}).waitFor();
          if (await page.locator('#id_location-code').inputValue() !== '{qa_location_code}') throw new Error('Duplicado perdió el código');
          await page.locator('#id_location-code').focus();
          await page.keyboard.press('Tab');
          const focused = await page.evaluate(() => document.activeElement?.textContent?.trim());
          if (focused !== 'Crear ubicación') throw new Error('Foco de teclado inesperado: ' + focused);
          await page.locator('a.brand').click();
          await page.waitForLoadState('networkidle');
          if (await page.getByLabel('Almacén activo').locator('option:checked').getAttribute('value') !== '{scz.id}') throw new Error('La marca perdió Santa Cruz');
          await page.getByRole('link',{{name:'Kardex',exact:true}}).click();
          await page.waitForLoadState('networkidle');
          if (await page.getByLabel('Almacén activo').locator('option:checked').getAttribute('value') !== '{scz.id}') throw new Error('Kardex perdió Santa Cruz');
          await page.screenshot({{path:'evidence/kardex-scz.png',fullPage:true}});
          await page.goto('http://127.0.0.1:8002/catalogo/?warehouse={scz.id}');
          await page.setViewportSize({{width:390,height:844}});
          if (await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw new Error('Desbordamiento móvil en ubicaciones');
          await page.screenshot({{path:'evidence/mobile-ubicaciones.png',fullPage:true}});
          return {{catalogRows:rows,created:true,duplicate:true,keyboard:true,brand:true,kardex:true}};
        }}""")
        results.append("Jefatura cambia a Santa Cruz, crea una ubicación, ve confirmación/listado, duplicado rechazado y conserva contexto en marca y Kardex.")
        login(8002, "bodega.scz")
        code(f"""async page => {{
          await page.setViewportSize({{width:1366,height:900}});
          await page.goto('http://127.0.0.1:8002/movimientos/nuevo/?warehouse={scz.id}');
          if (/académic/i.test(await page.locator('body').innerText())) throw new Error('Quedó una etiqueta académica en Movimientos');
          const options = await page.getByLabel('Ubicación',{{exact:true}}).locator('option').allTextContents();
          if (!options.some(x => x.includes('QA-UBI-SCZ'))) throw new Error('Bodega Santa Cruz no ve la ubicación creada');
          await page.getByLabel('Ubicación',{{exact:true}}).selectOption({{label:'QA-UBI-SCZ / E-02 / N-01'}});
          await page.screenshot({{path:'evidence/movement-scz.png',fullPage:true}});
          return {{sczLocationVisible:true}};
        }}""")
        login(8002, "bodega.cba")
        code(f"""async page => {{
          await page.goto('http://127.0.0.1:8002/movimientos/nuevo/?warehouse={warehouse.id}');
          const options = await page.getByLabel('Ubicación',{{exact:true}}).locator('option').allTextContents();
          if (options.some(x => x.includes('QA-UBI-SCZ'))) throw new Error('Bodega Cochabamba ve una ubicación ajena');
          return {{foreignLocationHidden:true}};
        }}""")
        login(8002, "consulta")
        code(f"""async page => {{
          const response = await page.goto('http://127.0.0.1:8002/catalogo/?warehouse={scz.id}');
          if (response.status() !== 403) throw new Error('Consulta no recibió 403 al abrir catálogo');
          await page.getByText('Esta tarea requiere otro permiso.').waitFor();
          return {{catalogForbidden:true}};
        }}""")
        results.append("Bodega Santa Cruz ve la ubicación, bodega Cochabamba no la ve y la cuenta de consulta recibe 403 en Catálogo.")
        login(8002, "jefatura")
        code(f"""async page => {{
          await page.setViewportSize({{width:1366,height:900}});
          await page.goto('http://127.0.0.1:8002/compras/?warehouse={warehouse.id}');
          if (/académic/i.test(await page.locator('body').innerText())) throw new Error('Quedó una etiqueta académica en Compras');
          await page.getByRole('link',{{name:'OC-QA-001',exact:true}}).waitFor();
          await page.screenshot({{path:'evidence/purchases-jefe.png',fullPage:true}});
          await page.getByRole('link',{{name:'OC-QA-001',exact:true}}).click();
          await page.waitForLoadState('networkidle');
          await page.getByRole('heading',{{name:'OC-QA-001',exact:true}}).waitFor();
          await page.screenshot({{path:'evidence/purchase-detail.png',fullPage:true}});
          await page.goto('http://127.0.0.1:8002/compras/{oc_draft.id}/?warehouse={warehouse.id}');
          await page.getByRole('link',{{name:'Agregar línea',exact:true}}).waitFor();
          await page.screenshot({{path:'evidence/purchase-draft.png',fullPage:true}});
          await page.setViewportSize({{width:390,height:844}});
          await page.goto('http://127.0.0.1:8002/compras/?warehouse={warehouse.id}');
          if (await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw new Error('Desbordamiento móvil en Compras');
          await page.screenshot({{path:'evidence/mobile-compras.png',fullPage:true}});
          await page.goto('http://127.0.0.1:8002/compras/{oc_order.id}/?warehouse={warehouse.id}');
          if (await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw new Error('Desbordamiento móvil en detalle de OC');
          await page.screenshot({{path:'evidence/mobile-purchase-detail.png',fullPage:true}});
          await page.setViewportSize({{width:1366,height:900}});
          return {{orderVisible:true,draftVisible:true,mobile:true}};
        }}""")
        login(8002, "bodega.cba")
        code(f"""async page => {{
          await page.setViewportSize({{width:1366,height:900}});
          await page.goto('http://127.0.0.1:8002/compras/{oc_order.id}/?warehouse={warehouse.id}');
          await page.getByRole('link',{{name:'Recibir',exact:true}}).click();
          await page.waitForLoadState('networkidle');
          await page.locator('#id_quantity').fill('60');
          await page.locator('#id_lot_code').fill('QA-OC-LOTE');
          await page.locator('#id_quality').selectOption('APTO');
          await page.locator('#id_location').selectOption({{label:'Z-A / E-01 / N-01'}});
          await page.locator('#id_document').fill('QA-OC-REC-01');
          await page.getByRole('button',{{name:/Revisar recepción/}}).click();
          await page.getByRole('heading',{{name:/Recibir 60/}}).waitFor();
          await page.getByRole('button',{{name:'Confirmar recepción'}}).click();
          await page.getByRole('heading',{{name:'Todo registrado.'}}).waitFor();
          await page.getByRole('link',{{name:'OC-QA-001',exact:true}}).waitFor();
          await page.screenshot({{path:'evidence/receipt-purchase.png',fullPage:true}});
          await page.goto('http://127.0.0.1:8002/compras/{oc_order.id}/?warehouse={warehouse.id}');
          await page.getByRole('link',{{name:'Recibir',exact:true}}).click();
          await page.waitForLoadState('networkidle');
          await page.locator('#id_quantity').fill('40');
          await page.locator('#id_lot_code').fill('QA-OC-LOTE');
          await page.locator('#id_quality').selectOption('APTO');
          await page.locator('#id_location').selectOption({{label:'Z-A / E-01 / N-01'}});
          await page.locator('#id_document').fill('QA-OC-REC-02');
          await page.getByRole('button',{{name:/Revisar recepción/}}).click();
          await page.getByRole('heading',{{name:/Recibir 40/}}).waitFor();
          await page.getByRole('button',{{name:'Confirmar recepción'}}).click();
          await page.getByRole('heading',{{name:'Todo registrado.'}}).waitFor();
          await page.goto('http://127.0.0.1:8002/compras/{oc_order.id}/?warehouse={warehouse.id}');
          if (await page.getByRole('link',{{name:'Recibir',exact:true}}).count()) throw new Error('OC cerrada todavía ofrece recibir');
          await page.getByText('Cerrada',{{exact:false}}).waitFor();
          await page.screenshot({{path:'evidence/purchase-detail-closed.png',fullPage:true}});
          return {{partial:true,closed:true}};
        }}""")
        oc_line.refresh_from_db()
        oc_order.refresh_from_db()
        oc_balance = Balance.objects.get(lot__product=oc_product, location=location).quantity
        if oc_line.received_quantity != 100 or oc_order.status != PurchaseOrder.Status.CLOSED or oc_balance != 100:
            raise RuntimeError("La recepción de compras no cerró la OC o el saldo no es 100.")
        results.append("Compras: jefatura ve la OC aprobada; bodega recibe 60 y 40; el pendiente, el stock y el Kardex cierran la OC en 100.")
        login(8002, "supervisor")
        code(f"""async page => {{
          await page.setViewportSize({{width:1366,height:900}});
          await page.goto('http://127.0.0.1:8002/produccion/?warehouse={warehouse.id}');
          if (/académic/i.test(await page.locator('body').innerText())) throw new Error('Quedó una etiqueta académica en Producción');
          await page.getByRole('link',{{name:'{prod_order.number}',exact:true}}).waitFor();
          await page.screenshot({{path:'evidence/production-supervisor.png',fullPage:true}});
          await page.getByRole('link',{{name:'{prod_order.number}',exact:true}}).click();
          await page.getByRole('heading',{{name:'{prod_order.number}',exact:true}}).waitFor();
          await page.screenshot({{path:'evidence/production-detail.png',fullPage:true}});
          return {{orderVisible:true}};
        }}""")
        login(8002, "bodega.cba")
        code(f"""async page => {{
          await page.setViewportSize({{width:1366,height:900}});
          await page.goto('http://127.0.0.1:8002/produccion/ot/{prod_order.id}/?warehouse={warehouse.id}');
          await page.getByRole('link',{{name:'Reservar material',exact:true}}).click();
          await page.waitForLoadState('networkidle');
          await page.locator('#id_quantity').fill('20');
          await page.locator('#id_lot').selectOption('{prod_lot.id}');
          await page.locator('#id_location').selectOption('{location.id}');
          await page.getByRole('button',{{name:'Reservar',exact:true}}).click();
          await page.waitForLoadState('networkidle');
          await page.getByText('Material reservado',{{exact:false}}).waitFor();
          await page.screenshot({{path:'evidence/work-order-reserved.png',fullPage:true}});
          await page.getByRole('link',{{name:'Entregar',exact:true}}).click();
          await page.waitForLoadState('networkidle');
          await page.locator('#id_quantity').fill('8');
          await page.locator('#id_document').fill('QA-PROD-SAL-01');
          await page.getByRole('button',{{name:/Revisar entrega/}}).click();
          await page.getByRole('heading',{{name:/Entregar 8/}}).waitFor();
          await page.getByRole('button',{{name:'Confirmar entrega'}}).click();
          await page.getByRole('heading',{{name:'Todo registrado.'}}).waitFor();
          await page.screenshot({{path:'evidence/work-order-receipt.png',fullPage:true}});
          await page.goto('http://127.0.0.1:8002/produccion/ot/{prod_order.id}/?warehouse={warehouse.id}');
          await page.getByRole('link',{{name:'Entregar',exact:true}}).click();
          await page.waitForLoadState('networkidle');
          await page.locator('#id_quantity').fill('12');
          await page.locator('#id_document').fill('QA-PROD-SAL-02');
          await page.getByRole('button',{{name:/Revisar entrega/}}).click();
          await page.getByRole('heading',{{name:/Entregar 12/}}).waitFor();
          await page.getByRole('button',{{name:'Confirmar entrega'}}).click();
          await page.getByRole('heading',{{name:'Todo registrado.'}}).waitFor();
          await page.goto('http://127.0.0.1:8002/produccion/ot/{prod_order.id}/?warehouse={warehouse.id}');
          if (await page.getByRole('link',{{name:'Entregar',exact:true}}).count()) throw new Error('Reserva agotada todavía ofrece entregar');
          await page.getByText('En ejecución',{{exact:false}}).waitFor();
          await page.screenshot({{path:'evidence/production-detail-final.png',fullPage:true}});
          return {{reserved:true,delivered:true}};
        }}""")
        prod_material.refresh_from_db()
        prod_order.refresh_from_db()
        prod_balance = Balance.objects.get(lot=prod_lot, location=location).quantity
        if (prod_material.delivered_quantity != 20 or prod_material.reserved_quantity != 0
                or prod_order.status != WorkOrder.Status.IN_PROGRESS or prod_balance != 80):
            raise RuntimeError("La entrega de producción no dejó stock 80 o la OT no está en ejecución.")
        login(8002, "consulta")
        code(f"""async page => {{
          await page.goto('http://127.0.0.1:8002/reportes/?warehouse={warehouse.id}&kind=stock');
          await page.getByRole('button',{{name:'Generar reporte',exact:true}}).click();
          if (!(await page.locator('.export-note').innerText()).includes('navegador web estándar')) throw new Error('Falta nota de exportación');
          for (const name of ['Descargar PDF','Descargar XLSX']) {{
            const download = page.waitForEvent('download');
            const button = page.getByRole('button',{{name,exact:true}});
            await button.click();
            const file = await download;
            if (await file.failure()) throw new Error('Falló descarga');
            if (!(await button.isEnabled())) throw new Error('Exportación bloqueada');
          }}
          return {{exports:true}};
        }}""")
        results.append("Producción: supervisor ve la OT autorizada; bodega reserva 20 y entrega 8+12; stock 80, reserva 0 y OT en ejecución.")
        login(8002, "jefatura")
        code(f"""async page => {{
          await page.goto('http://127.0.0.1:8002/produccion/bom/?warehouse={warehouse.id}');
          if (/académic/i.test(await page.locator('body').innerText())) throw new Error('Quedó una etiqueta académica en BOM');
          await page.getByRole('link',{{name:'Producto terminado QA',exact:true}}).waitFor();
          await page.screenshot({{path:'evidence/bom-list.png',fullPage:true}});
          await page.getByRole('link',{{name:'Producto terminado QA',exact:true}}).click();
          await page.getByRole('heading',{{name:'Producto terminado QA',exact:true}}).waitFor();
          await page.screenshot({{path:'evidence/bom-detail.png',fullPage:true}});
          return {{bomVisible:true}};
        }}""")
        from browser_transfers import verify_transfers
        verify_transfers(code=code, login=login, results=results, source=warehouse,
                         destination=scz, location=location)
        from browser_control import verify_control
        verify_control(code=code,login=login,results=results,warehouse=warehouse,location=location)
        report = {"date": str(timezone.localdate()), "timezone": "America/La_Paz", "passed": True,
                  "browser": "Chrome, perfil aislado, sandbox activo", "write_schema": "MANACO_TEST",
                  "runtime_schema": "MANACO_OWNER mediante MANACO_APP (solo lectura/login en esta prueba)",
                  "control_qa": "MANACO_APP con CURRENT_SCHEMA=MANACO_TEST, permisos replicados y guarda por petición",
                  "checks": results, "limits": ["Teléfono emulado; no se probó dispositivo físico ni red LAN.",
                    "La ubicación, la OC, la OT, las GTI, las políticas y los escenarios QA se crearon en MANACO_TEST; la lectura de MANACO_OWNER fue solo de consulta."]}
        (EVIDENCE / "browser.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps({"passed": True, "checks": len(results), "final_balance": "70", "oc_balance": "100", "production_balance": "80", "schema": "MANACO_TEST"}))
    finally:
        try: cli("close")
        finally:
            server.terminate()
            server.wait(timeout=15)
            server_log.close()
            (RUNTIME / "browser-commands.json").write_text(json.dumps(commands, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

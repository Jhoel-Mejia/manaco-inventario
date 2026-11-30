"""QA I4-A en Chrome con MANACO_APP/TEST. Limpia exclusivamente MANACO_TEST."""
import json
import os
from uuid import uuid4

from local import ROOT, RUNTIME, environment, manage
from qa_runtime import runtime_qa_server
import verify_browser as browser


def main():
    manage("migrate", "--noinput", role="test")
    manage("flush", "--noinput", role="test")
    manage("seed_demo", role="test")
    os.environ.update(environment("test"))
    import django
    django.setup()
    from django.contrib.auth import get_user_model
    from django.db import connection
    from inventory.models import Balance, Location, Lot, MaterialDisposition, Movement, Product, Warehouse
    from inventory.production import (activate_bom, add_bom_line, authorize_work_order,
        create_bom, create_work_order, deliver_material, reserve_material)
    from inventory.services import register_movement
    assert connection.settings_dict["USER"] == "MANACO_TEST"
    warehouse = Warehouse.objects.get(code="DEMO-CBA")
    location = Location.objects.filter(warehouse=warehouse, active=True).first()
    worker = get_user_model().objects.get(username="bodega.cba")
    chief = get_user_model().objects.get(username="jefatura")
    supervisor = get_user_model().objects.get(username="supervisor")
    product = Product.objects.create(sku="QA-RET-MAT", name="Material para devolución QA", family="QA", unit="UNIDAD", quantity_step=1)
    finished = Product.objects.create(sku="QA-RET-PT", name="Producto para devolución QA", family="QA", unit="PAR", quantity_step=1, manufacturable=True)
    lot = Lot.objects.create(product=product, code="QA-RET-LOTE")
    register_movement(key=uuid4(), user_id=worker.pk, warehouse_id=warehouse.pk,
        lot_id=lot.pk, location_id=location.pk, kind="ENTRADA", quantity=100, unit_cost=10, document="QA-RET-APERTURA")
    bom = create_bom(product=finished, user=chief)
    add_bom_line(bom=bom, component=product, quantity=2)
    activate_bom(bom=bom)
    order = create_work_order(warehouse=warehouse, product=finished, quantity=15, user=supervisor)
    authorize_work_order(order=order, user=chief)
    reservation = reserve_material(key=uuid4(), user_id=worker.pk, warehouse_id=warehouse.pk,
        order_id=order.pk, material_id=order.materials.get().pk, lot_id=lot.pk, location_id=location.pk, quantity=30)
    delivery = deliver_material(key=uuid4(), user_id=worker.pk, warehouse_id=warehouse.pk,
        order_id=order.pk, reservation_id=reservation.pk, quantity=30, document="QA-RET-ENTREGA")
    config_file = RUNTIME / "browser-i4a.json"
    config_file.write_text(json.dumps({"browser": {"browserName": "chromium", "isolated": True,
        "launchOptions": {"channel": "chrome", "headless": True, "chromiumSandbox": True},
        "contextOptions": {"viewport": {"width": 1366, "height": 900}}}}))
    browser.session = "manaco-dispositions"
    results = []
    opened = False
    try:
        with runtime_qa_server() as port:
            origin = f"http://127.0.0.1:{port}"
            browser.cli("open", origin + "/acceso/", "--config=" + str(config_file))
            opened = True
            browser.login(port, "bodega.cba")
            browser.code(f"""async page => {{
              const response = await page.goto('{origin}/produccion/ot/{order.pk}/?warehouse={warehouse.pk}');
              if (!response.headers()['x-inventory-qa']) throw new Error('Falta guarda QA');
              await page.getByRole('link', {{name:'Devoluciones y mermas #{delivery.pk}',exact:true}}).click();
              await page.getByRole('heading',{{name:'Devoluciones y mermas',exact:true}}).waitFor();
              await page.screenshot({{path:'evidence/disposition-empty.png',fullPage:true}});
              await page.getByRole('link',{{name:'Registrar devolución útil',exact:true}}).click();
              await page.locator('#id_quantity').fill('5');
              await page.locator('#id_document').fill('QA-RETORNO-5');
              await page.locator('#id_note').fill('Material inspeccionado apto');
              await page.getByRole('button',{{name:'Revisar devolución',exact:true}}).click();
              await page.getByRole('button',{{name:'Confirmar devolución',exact:true}}).click();
              await page.getByRole('heading',{{name:'Devolución útil',exact:true}}).waitFor();
              await page.screenshot({{path:'evidence/disposition-return.png',fullPage:true}});
            }}""")
            assert Balance.objects.get(lot=lot).quantity == 75
            assert MaterialDisposition.objects.get(delivery=delivery).total_cost == 50
            results.append("APP/TEST: OT → entrega → revisión → devolución útil de 5, entrada y valor histórico 50 BOB.")
            browser.code(f"""async page => {{
              await page.goto('{origin}/produccion/entregas/{delivery.pk}/devolver/?warehouse={warehouse.pk}');
              await page.locator('#id_quantity').fill('26');
              await page.locator('#id_document').fill('QA-EXCESO');
              await page.locator('#id_note').fill('Conservar al rechazar');
              await page.getByRole('button',{{name:'Revisar devolución',exact:true}}).click();
              await page.getByRole('button',{{name:'Confirmar devolución',exact:true}}).click();
              await page.getByText('La cantidad supera el saldo justificable de esta entrega.',{{exact:true}}).waitFor();
              if (await page.locator('#id_quantity').inputValue() !== '26') throw new Error('Cantidad perdida');
              if (await page.locator('#id_document').inputValue() !== 'QA-EXCESO') throw new Error('Documento perdido');
              if (!await page.locator('#form-error').evaluate(el=>el===document.activeElement)) throw new Error('Error sin foco');
              await page.screenshot({{path:'evidence/disposition-error.png',fullPage:true}});
              await page.locator('#id_quantity').fill('10');
              await page.getByRole('button',{{name:'Revisar devolución',exact:true}}).click();
              await page.getByRole('button',{{name:'Confirmar devolución',exact:true}}).click();
              await page.getByRole('heading',{{name:'Devolución útil',exact:true}}).waitFor();
            }}""")
            assert Balance.objects.get(lot=lot).quantity == 85
            results.append("Entrega 30 menos devolución 5: rechaza 26 conservando cantidad/documento/foco; acepta corrección a 10.")
            browser.login(port, "supervisor")
            browser.code(f"""async page => {{
              await page.goto('{origin}/produccion/entregas/{delivery.pk}/?warehouse={warehouse.pk}');
              if (await page.getByRole('link',{{name:'Registrar devolución útil',exact:true}}).count()) throw new Error('Permiso indebido');
              await page.getByRole('link',{{name:'Declarar merma',exact:true}}).click();
              await page.locator('#id_quantity').fill('4');
              await page.locator('#id_document').fill('QA-MERMA-4');
              await page.locator('#id_note').fill('Recorte no recuperable de demostración');
              await page.getByRole('button',{{name:'Revisar merma',exact:true}}).click();
              await page.getByRole('button',{{name:'Confirmar declaración',exact:true}}).click();
              await page.getByText('Pendiente de aprobación',{{exact:true}}).waitFor();
              await page.screenshot({{path:'evidence/disposition-scrap-pending.png',fullPage:true}});
            }}""")
            pending = MaterialDisposition.objects.get(delivery=delivery, kind="MERMA")
            assert pending.status == "PENDIENTE" and Movement.objects.filter(lot=lot).count() == 4
            browser.login(port, "jefatura")
            browser.code(f"""async page => {{
              await page.goto('{origin}/produccion/disposiciones/{pending.pk}/?warehouse={warehouse.pk}');
              await page.getByLabel('Motivo de revisión:',{{exact:true}}).fill('Merma justificada de demostración');
              await page.getByRole('button',{{name:'Revisar decisión',exact:true}}).click();
              await page.getByRole('button',{{name:'Confirmar revisión',exact:true}}).click();
              await page.getByText('Aprobada',{{exact:true}}).waitFor();
              await page.screenshot({{path:'evidence/disposition-scrap-approved.png',fullPage:true}});
            }}""")
            pending.refresh_from_db()
            assert pending.status == "APROBADA" and Balance.objects.get(lot=lot).quantity == 85
            results.append("Supervisor declara 4 de merma, jefatura revisa/aprueba; stock sigue en 85 y no se crea otra salida.")
            browser.login(port, "supervisor")
            browser.code(f"""async page => {{
              await page.goto('{origin}/produccion/entregas/{delivery.pk}/merma/?warehouse={warehouse.pk}');
              await page.locator('#id_quantity').fill('3');
              await page.locator('#id_document').fill('QA-MERMA-RECHAZAR');
              await page.locator('#id_note').fill('Pendiente de inspección');
              await page.getByRole('button',{{name:'Revisar merma',exact:true}}).click();
              await page.getByRole('button',{{name:'Confirmar declaración',exact:true}}).click();
              await page.getByText('Pendiente de aprobación',{{exact:true}}).waitFor();
            }}""")
            rejected = MaterialDisposition.objects.get(document="QA-MERMA-RECHAZAR")
            browser.login(port, "jefatura")
            browser.code(f"""async page => {{
              await page.goto('{origin}/produccion/disposiciones/{rejected.pk}/?warehouse={warehouse.pk}');
              await page.locator('#id_decision').selectOption('RECHAZADA');
              await page.locator('#id_reason').fill('Inspección: material recuperable');
              await page.getByRole('button',{{name:'Revisar decisión',exact:true}}).click();
              await page.getByRole('button',{{name:'Confirmar revisión',exact:true}}).click();
              await page.getByText('Rechazada',{{exact:true}}).waitFor();
              await page.goto('{origin}/produccion/entregas/{delivery.pk}/?warehouse={warehouse.pk}');
              const quantity = await page.locator('.metrics > div').last().locator('strong').innerText();
              if (quantity !== '11') throw new Error('Saldo justificable incorrecto: '+quantity);
              await page.screenshot({{path:'evidence/disposition-history.png',fullPage:true}});
              await page.setViewportSize({{width:390,height:844}});
              if (await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw new Error('Desbordamiento móvil');
              await page.screenshot({{path:'evidence/mobile-disposition-history.png',fullPage:true}});
              await page.goto('{origin}/produccion/ot/{order.pk}/?warehouse={warehouse.pk}');
              if (await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw new Error('OT desborda móvil');
              await page.screenshot({{path:'evidence/mobile-disposition-order.png',fullPage:true}});
            }}""")
            results.append("Rechazo con motivo libera 3; historial muestra justificable 11. Escritorio y móvil 390 px sin desbordamiento.")
            browser.login(port, "bodega.cba")
            browser.code(f"""async page => {{
              await page.goto('{origin}/produccion/entregas/{delivery.pk}/devolver/?warehouse={warehouse.pk}');
              await page.locator('#id_quantity').focus();
              await page.keyboard.press('Tab');
              if (!await page.locator('#id_location').evaluate(el=>el===document.activeElement)) throw new Error('Orden de foco de ubicación');
              await page.keyboard.press('Tab');
              if (!await page.locator('#id_document').evaluate(el=>el===document.activeElement)) throw new Error('Orden de foco de documento');
              if (await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw new Error('Formulario desborda móvil');
              await page.screenshot({{path:'evidence/mobile-disposition-form.png',fullPage:true}});
            }}""")
            results.append("Formulario móvil: orden de teclado cantidad → ubicación → documento, sin desbordamiento.")
            browser.login(port, "consulta")
            browser.code(f"""async page => {{
              const response = await page.goto('{origin}/produccion/entregas/{delivery.pk}/?warehouse={warehouse.pk}');
              if (response.status() !== 403) throw new Error('Gerencia pudo operar producción');
            }}""")
            results.append("Gerencia recibe 403 en el circuito de producción.")
        print(json.dumps({"passed": len(results), "results": results}, ensure_ascii=False, indent=2))
    finally:
        try:
            if opened:
                browser.cli("close")
        finally:
            (ROOT / "evidence/browser-i4a.json").write_text(json.dumps({"passed": len(results), "results": results}, ensure_ascii=False, indent=2))
            (ROOT / "evidence/browser-i4a-commands.json").write_text(json.dumps(browser.commands, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

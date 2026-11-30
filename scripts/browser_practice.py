"""QA real APP/TEST de ubicaciones, unidades y vencimiento de terminado."""
import json
import os
from uuid import uuid4

from local import ROOT, RUNTIME, environment, manage
from qa_runtime import runtime_qa_server
import verify_browser as browser

EVIDENCE = ROOT / "evidence" / "practice"


def main():
    manage("flush", "--noinput", role="test")
    manage("seed_demo", role="test")
    manage("seed_practice", role="test")
    os.environ.update(environment("test"))
    import django
    django.setup()
    from django.contrib.auth import get_user_model
    from django.db import connection
    from inventory.completions import declare_production
    from inventory.models import Balance, Product, Warehouse
    from inventory.production import create_work_order, authorize_work_order, reserve_material, deliver_material
    if connection.settings_dict["USER"]!="MANACO_TEST":
        raise RuntimeError("QA detenida fuera de TEST")
    warehouse=Warehouse.objects.get(code="DEMO-CBA")
    worker=get_user_model().objects.get(username="bodega.cba")
    chief=get_user_model().objects.get(username="jefatura")
    supervisor=get_user_model().objects.get(username="supervisor")

    def pending(size, perishable=False):
        product=Product.objects.get(sku="DEMO-GUIA-CALZ-"+size)
        if perishable:
            product.perishable=True  # Solo fixture TEST para comprobar el campo obligatorio.
            product.save(update_fields=["perishable"])
        order=create_work_order(warehouse=warehouse,product=product,quantity=2,user=supervisor)
        authorize_work_order(order=order,user=chief)
        reservations=[]
        for material in order.materials.select_related("product"):
            balance=Balance.objects.filter(lot__product=material.product,location__warehouse=warehouse,
                quantity__gte=material.required_quantity).order_by("pk").first()
            reservation=reserve_material(key=uuid4(),user_id=worker.pk,warehouse_id=warehouse.pk,
                order_id=order.pk,material_id=material.pk,lot_id=balance.lot_id,
                location_id=balance.location_id,quantity=material.required_quantity)
            reservations.append(reservation)
        for reservation in reservations:
            deliver_material(key=uuid4(),user_id=worker.pk,warehouse_id=warehouse.pk,
                order_id=order.pk,reservation_id=reservation.pk,quantity=reservation.quantity,
                document="QA-GUIA-ENTREGA")
        return declare_production(key=uuid4(),user_id=supervisor.pk,warehouse_id=warehouse.pk,
            order_id=order.pk,quantity=2,document="QA-GUIA-DECLARACION",consumption_confirmed=True)

    ordinary=pending("40")
    perishable=pending("41",True)
    configuration=RUNTIME/"browser-practice.json"
    configuration.write_text(json.dumps({"browser":{"browserName":"chromium","isolated":True,
        "launchOptions":{"channel":"chrome","headless":True,"chromiumSandbox":True},
        "contextOptions":{"viewport":{"width":1366,"height":900}}}}))
    browser.session="manaco-practice"
    opened=False
    results=[]
    try:
        with runtime_qa_server() as port:
            origin=f"http://127.0.0.1:{port}"
            browser.cli("open",origin+"/acceso/","--config="+str(configuration))
            opened=True
            browser.login(port,"jefatura")
            browser.code(f"""async page => {{
              const response=await page.goto('{origin}/catalogo/?warehouse={warehouse.pk}');
              if (!response.headers()['x-inventory-qa']) throw new Error('Falta guarda APP/TEST');
              const section=page.locator('#ubicaciones');
              const row=section.locator('tbody tr').filter({{hasText:'Z-A / E-01 / N-01'}});
              const physical=await row.locator('td').nth(3).innerText();
              for (const unit of ['DM2','LITRO','PAR']) if (!physical.includes(unit)) throw new Error('Se mezclaron unidades');
              if (await section.locator('tbody tr').count()!==9) throw new Error('Faltan zonas/estantes/niveles');
              await section.screenshot({{path:'evidence/practice/locations.png'}});
              await page.locator('#location-search').fill('Z-PT');
              await page.getByRole('button',{{name:'Buscar',exact:true}}).click();
              if (await page.locator('#ubicaciones tbody tr').count()!==2) throw new Error('Filtro zona incorrecto');
              await page.setViewportSize({{width:390,height:844}});
              if (await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw new Error('Catálogo desborda móvil');
              await page.locator('#ubicaciones').screenshot({{path:'evidence/practice/mobile-locations.png'}});
              await page.setViewportSize({{width:1366,height:900}});
            }}""")
            results.append("Catálogo APP/TEST: nueve ubicaciones, saldos por DM2/LITRO/PAR, filtro Z-PT y 390 px sin overflow global.")
            browser.login(port,"bodega.cba")
            browser.code(f"""async page => {{
              await page.goto('{origin}/produccion/declaraciones/{ordinary.pk}/?warehouse={warehouse.pk}');
              const expiry=page.locator('#id_expires_on');
              if (await expiry.evaluate(el=>el.required)) throw new Error('Calzado exige vencimiento');
              await page.getByText('Este producto no requiere vencimiento: deje vacío. No es la fecha de fabricación ni de recepción.',{{exact:true}}).waitFor();
              await page.locator('#id_lot_code').fill('QA-GUIA-TERMINADO');
              await page.locator('#id_location').selectOption({{label:'Z-PT / E-02 / N-01'}});
              await expiry.fill('2020-01-01');
              await page.locator('#id_document').fill('QA-GUIA-RECEPCION');
              await page.locator('#id_inspection_note').fill('Dos pares inspeccionados aptos, solo demostración');
              await page.locator('#id_inspected').check();
              await page.getByRole('button',{{name:'Revisar recepción y cierre',exact:true}}).click();
              await page.locator('#id_expires_on[aria-invalid=true]').waitFor();
              if (await page.locator('#id_lot_code').inputValue()!=='QA-GUIA-TERMINADO') throw new Error('Se perdió el lote');
              if (!await page.locator('#id_expires_on').evaluate(el=>el===document.activeElement)) throw new Error('Error sin foco');
              await page.screenshot({{path:'evidence/practice/expiry-error.png',fullPage:true}});
              await page.locator('#id_expires_on').fill('');
              await page.getByRole('button',{{name:'Revisar recepción y cierre',exact:true}}).click();
              await page.getByRole('button',{{name:'Confirmar recepción y cierre',exact:true}}).click();
              await page.getByText('Recibida',{{exact:true}}).waitFor();
              await page.screenshot({{path:'evidence/practice/received-no-expiry.png',fullPage:true}});
            }}""")
            ordinary.refresh_from_db()
            if ordinary.status!="RECIBIDA" or ordinary.movement.lot.expires_on is not None:
                raise RuntimeError("Recepción sin vencimiento no conservada")
            if ordinary.movement.location.code!="Z-PT / E-02 / N-01":
                raise RuntimeError("Ubicación de terminado incorrecta")
            results.append("Calzado permite fecha vacía; fecha pasada conserva entradas/foco; recepción real de dos pares en estante PT distinto sin vencimiento.")
            browser.code(f"""async page => {{
              await page.goto('{origin}/produccion/declaraciones/{perishable.pk}/?warehouse={warehouse.pk}');
              if (!await page.locator('#id_expires_on').evaluate(el=>el.required)) throw new Error('Perecedero permite omitir fecha');
              await page.getByText('Este producto requiere una fecha de vencimiento futura.',{{exact:true}}).waitFor();
              await page.screenshot({{path:'evidence/practice/perishable-required.png',fullPage:true}});
            }}""")
            results.append("Producto perecedero de fixture TEST exige fecha; bandera de producto se respeta en la interfaz.")
        print(json.dumps({"passed":len(results),"results":results},ensure_ascii=False,indent=2))
    finally:
        if opened:
            browser.cli("close")
        (EVIDENCE/"browser.json").write_text(json.dumps({"passed":len(results),"results":results},ensure_ascii=False,indent=2))
        (EVIDENCE/"browser-commands.json").write_text(json.dumps(browser.commands,ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()

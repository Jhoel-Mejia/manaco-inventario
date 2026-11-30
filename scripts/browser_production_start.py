"""QA de producción desde cero con APP/TEST; no prepara BOM/OT como fixtures."""
from decimal import Decimal
import json
import os

from local import ROOT, RUNTIME, environment, manage
from qa_runtime import runtime_qa_server
import verify_browser as browser


def main(*, include_completion=False):
    manage("migrate", "--noinput", role="test")
    manage("flush", "--noinput", role="test")
    manage("seed_demo", role="test")
    os.environ.update(environment("test"))
    import django
    django.setup()
    from django.db import connection
    from django.urls import reverse
    from inventory.models import Balance, BillOfMaterials, Location, Lot, Movement, Product, Reservation, Warehouse, WorkOrder
    assert connection.settings_dict["USER"] == "MANACO_TEST"
    assert not BillOfMaterials.objects.exists() and not WorkOrder.objects.exists()
    warehouse = Warehouse.objects.get(code="DEMO-CBA")
    location = Location.objects.filter(warehouse=warehouse, active=True).first()
    adhesive = Product.objects.get(sku="DEMO-ADHESIVO")
    sole = Product.objects.get(sku="DEMO-SUELA-39")
    lots = {product.pk: Lot.objects.get(product=product, code="DEMO-APERTURA") for product in [adhesive, sole]}
    before = {product.pk: Balance.objects.get(lot=lots[product.pk], location=location).quantity for product in [adhesive, sole]}
    moves_before = Movement.objects.count()
    config_file = RUNTIME / "browser-production-start.json"
    config_file.write_text(json.dumps({"browser": {"browserName": "chromium", "isolated": True,
        "launchOptions": {"channel": "chrome", "headless": True, "chromiumSandbox": True},
        "contextOptions": {"viewport": {"width": 1366, "height": 900}}}}))
    browser.session = "manaco-production-start"
    report_name = "browser-i4b" if include_completion else "browser-production-start"
    results, opened = [], False
    try:
        with runtime_qa_server() as port:
            origin = f"http://127.0.0.1:{port}"
            browser.cli("open", origin + "/acceso/", "--config=" + str(config_file))
            opened = True
            browser.login(port, "jefatura")
            browser.code(f"""async page => {{
              const response = await page.goto('{origin}/produccion/?warehouse={warehouse.pk}');
              if (!response.headers()['x-inventory-qa']) throw new Error('Falta guarda APP/TEST');
              await page.getByRole('link',{{name:'Preparar receta (BOM)',exact:true}}).click();
              await page.getByRole('heading',{{name:'No hay BOM registradas',exact:true}}).waitFor();
              await page.screenshot({{path:'evidence/production-start-empty.png',fullPage:true}});
              await page.goto('{origin}/catalogo/?warehouse={warehouse.pk}');
              await page.locator('#id_product-sku').fill('QA-START-PAR');
              await page.locator('#id_product-name').fill('Calzado QA · receta sintética');
              await page.locator('#id_product-family').fill('Calzado de demostración');
              await page.locator('#id_product-manufacturable').check();
              await page.locator('#id_product-unit').selectOption('PAR');
              await page.locator('#id_product-quantity_step').fill('1');
              await page.screenshot({{path:'evidence/production-start-catalog.png',fullPage:true}});
              await page.getByRole('button',{{name:'Crear producto',exact:true}}).click();
              await page.getByText('Producto «QA-START-PAR» creado.',{{exact:false}}).waitFor();
            }}""")
            product = Product.objects.get(sku="QA-START-PAR")
            assert product.manufacturable and not adhesive.manufacturable and not sole.manufacturable
            results.append("Inicio con cero BOM/OT: jefatura ve el paso previo y crea desde catálogo un producto explícitamente fabricable.")
            browser.code(f"""async page => {{
              await page.goto('{origin}/produccion/bom/nueva/?warehouse={warehouse.pk}');
              const choices = await page.locator('#id_product option').allTextContents();
              if (choices.some(text=>/DEMO-ADHESIVO|DEMO-CUERO|DEMO-SUELA/.test(text))) throw new Error('Insumo comprado ofrecido como salida');
              await page.locator('#id_product').selectOption('{product.pk}');
              await page.screenshot({{path:'evidence/production-start-bom-select.png',fullPage:true}});
              await page.getByRole('button',{{name:'Crear BOM',exact:true}}).click();
              await page.getByRole('heading',{{name:'Esta BOM no tiene componentes',exact:true}}).waitFor();
              if (await page.getByRole('button',{{name:'Activar BOM',exact:true}}).count()) throw new Error('Receta vacía activable');
            }}""")
            bom = BillOfMaterials.objects.get(product=product)
            results.append("APP crea BOM real desde UI; solo ofrece fabricables y no permite activar una receta vacía.")
            for component, quantity in [(adhesive, "0.02"), (sole, "1")]:
                component_url = reverse("bom_line_new", args=[bom.pk])
                # Cantidades exclusivamente sintéticas para ejercitar litros y pares.
                error_check = """
                  await page.locator('#id_quantity').fill('0.5');
                  await page.getByRole('button',{name:'Agregar componente',exact:true}).click();
                  await page.locator('#id_quantity[aria-invalid=true]').waitFor();
                  if (await page.locator('#id_component').inputValue() !== 'COMPONENT') throw new Error('Componente perdido');
                  await page.screenshot({path:'evidence/production-start-component-error.png',fullPage:true});
                """.replace("COMPONENT", str(component.pk)) if component.pk == sole.pk else ""
                browser.code(f"""async page => {{
                  await page.goto('{origin}{component_url}?warehouse={warehouse.pk}');
                  await page.locator('#id_component').selectOption('{component.pk}');
                  {error_check}
                  await page.locator('#id_quantity').fill('{quantity}');
                  await page.getByRole('button',{{name:'Agregar componente',exact:true}}).click();
                  await page.getByRole('heading',{{name:'Calzado QA · receta sintética',exact:true}}).waitFor();
                }}""")
            browser.code(f"""async page => {{
              await page.getByRole('button',{{name:'Activar BOM',exact:true}}).click();
              await page.getByText('Activa',{{exact:true}}).waitFor();
              await page.screenshot({{path:'evidence/production-start-bom-active.png',fullPage:true}});
            }}""")
            bom.refresh_from_db()
            assert bom.active and bom.lines.count() == 2 and Movement.objects.count() == moves_before
            results.append("APP agrega adhesivo/suela comprados y activa; fracción de par rechazada conservando selección. BOM no mueve stock.")
            browser.login(port, "supervisor")
            browser.code(f"""async page => {{
              await page.goto('{origin}/produccion/ot/nueva/?warehouse={warehouse.pk}');
              const choices = await page.locator('#id_product option').allTextContents();
              if (choices.some(text=>/DEMO-ADHESIVO|DEMO-SUELA|DEMO-CALZ/.test(text))) throw new Error('OT ofrece producto sin receta válida');
              await page.locator('#id_product').selectOption('{product.pk}');
              await page.locator('#id_quantity').fill('5');
              await page.locator('#id_notes').fill('Orden sintética QA desde cero');
              await page.getByRole('button',{{name:'Crear OT',exact:true}}).click();
              await page.getByText('Borrador',{{exact:true}}).waitFor();
              await page.screenshot({{path:'evidence/production-start-order-draft.png',fullPage:true}});
            }}""")
            order = WorkOrder.objects.get(product=product)
            assert order.materials.get(product=adhesive).required_quantity == Decimal("0.1")
            assert order.materials.get(product=sole).required_quantity == 5
            assert Movement.objects.count() == moves_before
            results.append("Supervisor crea OT real por cinco pares; calcula 0,1 L y cinco pares de suela, sin mover stock al crear.")
            browser.login(port, "jefatura")
            browser.code(f"""async page => {{
              await page.goto('{origin}/produccion/ot/{order.pk}/?warehouse={warehouse.pk}');
              await page.getByRole('button',{{name:'Autorizar OT',exact:true}}).click();
              await page.getByText('Autorizada',{{exact:true}}).waitFor();
            }}""")
            assert Movement.objects.count() == moves_before
            browser.login(port, "bodega.cba")
            materials = list(order.materials.select_related("product"))
            for material in materials:
                reserve_url = reverse("work_order_reserve", args=[order.pk, material.pk])
                browser.code(f"""async page => {{
                  await page.goto('{origin}{reserve_url}?warehouse={warehouse.pk}');
                  await page.locator('#id_lot').selectOption('{lots[material.product_id].pk}');
                  await page.locator('#id_location').selectOption('{location.pk}');
                  await page.locator('#id_quantity').fill('{material.required_quantity}');
                  await page.getByRole('button',{{name:'Reservar',exact:true}}).click();
                  await page.getByRole('heading',{{name:'{order.number}',exact:true}}).waitFor();
                }}""")
            assert Movement.objects.count() == moves_before
            for material in materials:
                balance = Balance.objects.get(lot=lots[material.product_id], location=location)
                assert balance.quantity == before[material.product_id]
                assert balance.reserved == material.required_quantity
            for material in materials:
                reservation = Reservation.objects.get(material=material)
                delivery_url = reverse("reservation_deliver", args=[reservation.pk])
                browser.code(f"""async page => {{
                  await page.goto('{origin}{delivery_url}?warehouse={warehouse.pk}');
                  await page.locator('#id_quantity').fill('{material.required_quantity}');
                  await page.locator('#id_document').fill('QA-START-ENTREGA-{material.pk}');
                  await page.getByRole('button',{{name:'Revisar entrega',exact:true}}).click();
                  await page.getByRole('button',{{name:'Confirmar entrega',exact:true}}).click();
                  await page.getByRole('heading',{{name:'Todo registrado.',exact:true}}).waitFor();
                }}""")
                balance = Balance.objects.get(lot=lots[material.product_id], location=location)
                assert balance.quantity == before[material.product_id] - material.required_quantity
                assert balance.reserved == 0
            order.refresh_from_db()
            assert order.status == "EN_EJECUCION" and Movement.objects.count() == moves_before + 2
            results.append("Jefatura autoriza; bodega reserva/entrega ambos materiales con APP. Saldos y vínculo de reserva en Kardex correctos.")
            browser.code(f"""async page => {{
              await page.goto('{origin}/produccion/ot/{order.pk}/?warehouse={warehouse.pk}');
              await page.screenshot({{path:'evidence/production-start-order-delivered.png',fullPage:true}});
              await page.setViewportSize({{width:390,height:844}});
              if (await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw new Error('OT desborda móvil');
              await page.screenshot({{path:'evidence/mobile-production-start-order.png',fullPage:true}});
              const response = await page.goto('{origin}/produccion/bom/nueva/?warehouse={warehouse.pk}');
              if (response.status() !== 403) throw new Error('Bodega pudo definir receta');
            }}""")
            browser.login(port, "supervisor")
            browser.code(f"""async page => {{
              await page.goto('{origin}/produccion/ot/nueva/?warehouse={warehouse.pk}');
              await page.locator('#id_product').focus();
              await page.keyboard.press('Tab');
              if (!await page.locator('#id_quantity').evaluate(el=>el===document.activeElement)) throw new Error('Orden de foco incorrecto');
              if (await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw new Error('Formulario desborda móvil');
              await page.screenshot({{path:'evidence/mobile-production-start-form.png',fullPage:true}});
            }}""")
            results.append("Móvil 390 px y teclado comprobados; bodega recibe 403 al intentar definir BOM.")
            if include_completion:
                from browser_completions import verify_completions
                verify_completions(code=browser.code, login=browser.login, results=results,
                    port=port, order=order, warehouse=warehouse, location=location)
        print(json.dumps({"passed": len(results), "results": results}, ensure_ascii=False, indent=2))
    finally:
        try:
            if opened:
                browser.cli("close")
        finally:
            (ROOT / f"evidence/{report_name}.json").write_text(json.dumps({"passed": len(results), "results": results}, ensure_ascii=False, indent=2))
            (ROOT / f"evidence/{report_name}-commands.json").write_text(json.dumps(browser.commands, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

"""QA I4-B después de crear realmente BOM/OT y entregar con APP en TEST."""
from decimal import Decimal


def verify_completions(*, code, login, results, port, order, warehouse, location):
    from django.db import connection
    from django.urls import reverse
    from inventory.models import Balance, MaterialDisposition, Movement, ProductionCompletion, Valuation
    assert connection.settings_dict["USER"] == "MANACO_TEST"
    origin = f"http://127.0.0.1:{port}"
    sole = Movement.objects.get(reservation__material__work_order=order,
        lot__product__sku="DEMO-SUELA-39", kind="SALIDA")
    sole_before = Balance.objects.get(lot=sole.lot, location=location).quantity
    login(port, "bodega.cba")
    code(f"""async page => {{
      await page.setViewportSize({{width:1366,height:900}});
      await page.goto('{origin}{reverse('disposition_return',args=[sole.pk])}?warehouse={warehouse.pk}');
      await page.locator('#id_quantity').fill('1');
      await page.locator('#id_document').fill('QA-CIERRE-RETORNO');
      await page.locator('#id_note').fill('Par de suelas inspeccionado útil, demostración');
      await page.getByRole('button',{{name:'Revisar devolución',exact:true}}).click();
      await page.getByRole('button',{{name:'Confirmar devolución',exact:true}}).click();
      await page.getByRole('heading',{{name:'Devolución útil',exact:true}}).waitFor();
    }}""")
    login(port, "supervisor")
    code(f"""async page => {{
      await page.goto('{origin}{reverse('disposition_scrap',args=[sole.pk])}?warehouse={warehouse.pk}');
      await page.locator('#id_quantity').fill('1');
      await page.locator('#id_document').fill('QA-CIERRE-MERMA');
      await page.locator('#id_note').fill('Pérdida de un par, solo demostración sintética');
      await page.getByRole('button',{{name:'Revisar merma',exact:true}}).click();
      await page.getByRole('button',{{name:'Confirmar declaración',exact:true}}).click();
      await page.getByText('Pendiente de aprobación',{{exact:true}}).waitFor();
      await page.goto('{origin}{reverse('production_declare',args=[order.pk])}?warehouse={warehouse.pk}');
      await page.getByText('Hay actas de merma pendientes. Jefatura debe resolverlas antes de declarar el cierre.',{{exact:true}}).waitFor();
      if (!await page.getByRole('button',{{name:'Revisar declaración',exact:true}}).isDisabled()) throw new Error('Merma pendiente permitió cierre');
      await page.screenshot({{path:'evidence/completion-pending-scrap.png',fullPage:true}});
    }}""")
    results.append("I4-B: retorno útil real y declaración de merma; acta pendiente bloquea cierre, sin doble salida de bodega.")
    scrap = MaterialDisposition.objects.get(document="QA-CIERRE-MERMA")
    login(port, "jefatura")
    code(f"""async page => {{
      await page.goto('{origin}{reverse('disposition_detail',args=[scrap.pk])}?warehouse={warehouse.pk}');
      await page.getByRole('button',{{name:'Revisar decisión',exact:true}}).click();
      await page.getByRole('button',{{name:'Confirmar revisión',exact:true}}).click();
      await page.getByText('Aprobada',{{exact:true}}).waitFor();
    }}""")
    login(port, "supervisor")
    declare_url = origin + reverse("production_declare", args=[order.pk]) + f"?warehouse={warehouse.pk}"
    code(f"""async page => {{
      await page.goto('{declare_url}');
      await page.locator('#id_quantity').fill('3');
      await page.locator('#id_document').fill('QA-CIERRE-DECL');
      await page.locator('#id_consumption_confirmed').check();
      await page.getByRole('button',{{name:'Revisar declaración',exact:true}}).click();
      await page.getByRole('button',{{name:'Confirmar declaración',exact:true}}).click();
      await page.getByText('Justifique la producción menor o las diferencias de materiales respecto del plan.',{{exact:true}}).waitFor();
      if (await page.locator('#id_document').inputValue()!=='QA-CIERRE-DECL') throw new Error('Documento perdido');
      if (!await page.locator('#form-error').evaluate(el=>el===document.activeElement)) throw new Error('Falta foco de error');
      await page.screenshot({{path:'evidence/completion-declaration-error.png',fullPage:true}});
      await page.locator('#id_reason').fill('Menor producción y variación sintética de consumo con retorno y merma aprobada');
      await page.getByRole('button',{{name:'Revisar declaración',exact:true}}).click();
      await page.getByRole('button',{{name:'Confirmar declaración',exact:true}}).click();
      await page.getByRole('heading',{{name:'Producción declarada',exact:true}}).waitFor();
      await page.screenshot({{path:'evidence/completion-declared.png',fullPage:true}});
    }}""")
    completion = ProductionCompletion.objects.get(work_order=order)
    assert (completion.delivered_value, completion.returned_value, completion.scrap_value, completion.consumed_value) == (
        Decimal("77.3"), Decimal("14.5"), Decimal("14.5"), Decimal("48.3"))
    order.refresh_from_db()
    assert order.status == "PENDIENTE_CIERRE"
    results.append("Supervisor confirma consumo y tres pares; motivo obligatorio preserva entradas/foco. Valores 77,3−14,5−14,5=48,3 BOB congelados.")
    login(port, "bodega.cba")
    code(f"""async page => {{
      await page.goto('{origin}{reverse('completion_detail',args=[completion.pk])}?warehouse={warehouse.pk}');
      await page.locator('#id_return-reason').fill('Revisar documento e inspección antes de ingresar');
      await page.getByRole('button',{{name:'Revisar devolución al supervisor',exact:true}}).click();
      await page.getByRole('button',{{name:'Confirmar devolución al supervisor',exact:true}}).click();
      await page.getByText('Devuelta para corregir',{{exact:true}}).waitFor();
    }}""")
    login(port, "supervisor")
    code(f"""async page => {{
      await page.goto('{declare_url}');
      await page.locator('#id_quantity').fill('3');
      await page.locator('#id_document').fill('QA-CIERRE-REVISADA');
      await page.locator('#id_reason').fill('Declaración revisada, menor producción y consumo real de demostración');
      await page.locator('#id_consumption_confirmed').check();
      await page.getByRole('button',{{name:'Revisar declaración',exact:true}}).click();
      await page.getByRole('button',{{name:'Confirmar declaración',exact:true}}).click();
      await page.getByRole('heading',{{name:'Producción declarada',exact:true}}).waitFor();
    }}""")
    revised = ProductionCompletion.objects.get(work_order=order, status="PENDIENTE")
    completion.refresh_from_db()
    assert completion.status=="DEVUELTA" and completion.consumed_value==revised.consumed_value
    results.append("Bodega devuelve con motivo; supervisor presenta otro intento. Declaración anterior y balances conservados, sin ingreso prematuro.")
    login(port, "bodega.cba")
    detail_url = origin + reverse("completion_detail", args=[revised.pk]) + f"?warehouse={warehouse.pk}"
    code(f"""async page => {{
      await page.goto('{detail_url}');
      await page.locator('#id_lot_code').fill('QA-CIERRE-FABRICADO');
      await page.locator('#id_location').selectOption('{location.pk}');
      await page.locator('#id_expires_on').fill('2020-01-01');
      await page.locator('#id_document').fill('QA-CIERRE-RECIBIDO');
      await page.locator('#id_inspection_note').fill('Tres pares inspeccionados aptos, demostración');
      await page.locator('#id_inspected').check();
      await page.getByRole('button',{{name:'Revisar recepción y cierre',exact:true}}).click();
      await page.getByText('Indique un vencimiento futuro o deje vacío si el producto no lo requiere.',{{exact:true}}).waitFor();
      if (await page.locator('#id_lot_code').inputValue()!=='QA-CIERRE-FABRICADO') throw new Error('Lote perdido');
      await page.screenshot({{path:'evidence/completion-receive-error.png',fullPage:true}});
      await page.locator('#id_expires_on').fill('');
      await page.getByRole('button',{{name:'Revisar recepción y cierre',exact:true}}).click();
      await page.getByRole('button',{{name:'Confirmar recepción y cierre',exact:true}}).click();
      await page.getByText('Recibida',{{exact:true}}).waitFor();
      await page.screenshot({{path:'evidence/completion-received.png',fullPage:true}});
      await page.getByRole('link',{{name:'Ver ingreso y Kardex ↗',exact:true}}).click();
      await page.getByRole('heading',{{name:'Todo registrado.',exact:true}}).waitFor();
      await page.screenshot({{path:'evidence/completion-receipt.png',fullPage:true}});
    }}""")
    order.refresh_from_db()
    revised.refresh_from_db()
    assert order.status=="CERRADA" and revised.status=="RECIBIDA"
    value = Valuation.objects.get(product=order.product, warehouse=warehouse)
    assert value.quantity==3 and value.total_value==Decimal("48.3")
    assert revised.movement.total_cost==Decimal("48.3") and revised.movement.unit_cost==Decimal("16.1")
    assert Balance.objects.get(lot=sole.lot, location=location).quantity==sole_before+1
    results.append("Bodega rechaza vencimiento pasado conservando lote; luego recibe tres pares por 48,3 BOB y cierra, sin segunda salida de material.")
    code(f"""async page => {{
      await page.goto('{origin}/produccion/ot/{order.pk}/?warehouse={warehouse.pk}');
      await page.getByText('Cerrada',{{exact:true}}).waitFor();
      await page.setViewportSize({{width:390,height:844}});
      if (await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw new Error('Cierre desborda móvil');
      await page.screenshot({{path:'evidence/mobile-completion-order.png',fullPage:true}});
      await page.goto('{detail_url}');
      if (await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw new Error('Comprobante desborda móvil');
      await page.screenshot({{path:'evidence/mobile-completion-received.png',fullPage:true}});
    }}""")
    login(port, "consulta")
    code(f"""async page => {{
      const response = await page.goto('{detail_url}');
      if (response.status()!==403) throw new Error('Gerencia pudo operar declaración');
    }}""")
    results.append("OT cerrada y comprobante móvil 390 px sin desbordamiento; gerencia recibe 403 en la declaración.")


if __name__ == "__main__":
    from browser_production_start import main
    main(include_completion=True)

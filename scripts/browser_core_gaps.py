"""QA real APP/TEST de resolución GTI, calidad de lotes, catálogos y cambio de clave."""
import json
import os
from secrets import token_urlsafe
from uuid import uuid4

from local import ROOT, RUNTIME, config, environment, manage
from qa_runtime import runtime_qa_server
import verify_browser as browser

EVIDENCE = ROOT / "evidence" / "core-gaps"


def main():
    manage("flush", "--noinput", role="test")
    manage("seed_demo", role="test")
    os.environ.update(environment("test"))
    import django
    django.setup()
    from django.contrib.auth import get_user_model
    from django.db import connection
    from inventory.models import Balance, Location, Lot, Product, Supplier, Transfer, Warehouse
    from inventory.services import register_movement
    from inventory.transfers import (create_transfer, dispatch_transfer, receive_transfer,
                                     report_discrepancy, reserve_transfer)

    if connection.settings_dict["USER"] != "MANACO_TEST":
        raise RuntimeError("QA detenida fuera de TEST")

    cba = Warehouse.objects.get(code="DEMO-CBA")
    scz = Warehouse.objects.get(code="DEMO-SCZ")
    loc_cba = Location.objects.filter(warehouse=cba, active=True).first()
    loc_empty = Location.objects.create(warehouse=cba, code="Z-QA / E-99 / N-01")
    loc_scz = Location.objects.filter(warehouse=scz, active=True).first()
    chief = get_user_model().objects.get(username="jefatura")
    sender = get_user_model().objects.get(username="bodega.cba")
    receiver = get_user_model().objects.get(username="bodega.scz")

    product = Product.objects.create(
        sku="QA-CORE-PAR", name="Calzado QA Core", family="Calzado",
        manufacturable=True, unit="PAR", quantity_step=1,
    )
    lot_ok = Lot.objects.create(product=product, code="QA-CORE-OK", quality=Lot.Quality.FIT)
    lot_q = Lot.objects.create(product=product, code="QA-CORE-Q", quality=Lot.Quality.QUARANTINE)
    register_movement(
        key=uuid4(), user_id=sender.pk, warehouse_id=cba.pk, lot_id=lot_ok.pk,
        location_id=loc_cba.pk, kind="ENTRADA", quantity="100", unit_cost="10", document="QA-CORE-AP",
    )
    register_movement(
        key=uuid4(), user_id=sender.pk, warehouse_id=cba.pk, lot_id=lot_q.pk,
        location_id=loc_cba.pk, kind="ENTRADA", quantity="15", unit_cost="10", document="QA-CORE-QAP",
    )

    # GTI 1: 60 despachados, 20 recibidos, 10 dañados pendientes de resolución
    tr_loss = create_transfer(
        key=uuid4(), user=chief, source_id=cba.pk, destination_id=scz.pk,
        lot_id=lot_ok.pk, location_id=loc_cba.pk, quantity="60", document="QA-SOL-LOSS",
    )
    reserve_transfer(key=uuid4(), user_id=sender.pk, warehouse_id=cba.pk, transfer_id=tr_loss.pk)
    dispatch_transfer(key=uuid4(), user_id=sender.pk, warehouse_id=cba.pk, transfer_id=tr_loss.pk, document="QA-DESP-LOSS")
    receive_transfer(
        key=uuid4(), user_id=receiver.pk, warehouse_id=scz.pk, transfer_id=tr_loss.pk,
        quantity="20", location_id=loc_scz.pk, document="QA-REC-LOSS-1",
    )
    diff_loss = report_discrepancy(
        key=uuid4(), user_id=receiver.pk, warehouse_id=scz.pk, transfer_id=tr_loss.pk,
        kind="DANADO", quantity="10", document="QA-ACTA-DAN", reason="Diez pares dañados en traslado",
    )

    # GTI 2: 10 despachados, 10 recibidos, 4 sobrantes pendientes de resolución
    tr_surplus = create_transfer(
        key=uuid4(), user=chief, source_id=cba.pk, destination_id=scz.pk,
        lot_id=lot_ok.pk, location_id=loc_cba.pk, quantity="10", document="QA-SOL-SOB",
    )
    reserve_transfer(key=uuid4(), user_id=sender.pk, warehouse_id=cba.pk, transfer_id=tr_surplus.pk)
    dispatch_transfer(key=uuid4(), user_id=sender.pk, warehouse_id=cba.pk, transfer_id=tr_surplus.pk, document="QA-DESP-SOB")
    receive_transfer(
        key=uuid4(), user_id=receiver.pk, warehouse_id=scz.pk, transfer_id=tr_surplus.pk,
        quantity="10", location_id=loc_scz.pk, document="QA-REC-SOB-1",
    )
    diff_surplus = report_discrepancy(
        key=uuid4(), user_id=receiver.pk, warehouse_id=scz.pk, transfer_id=tr_surplus.pk,
        kind="SOBRANTE", quantity="4", document="QA-ACTA-SOB", reason="Cuatro pares adicionales recibidos",
    )

    supplier = Supplier.objects.first()
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    configuration = RUNTIME / "browser-core-gaps.json"
    configuration.write_text(json.dumps({
        "browser": {
            "browserName": "chromium",
            "isolated": True,
            "launchOptions": {"channel": "chrome", "headless": True, "chromiumSandbox": True},
            "contextOptions": {"viewport": {"width": 1366, "height": 900}},
        }
    }))
    browser.session = "manaco-core-gaps"
    opened = False
    results = []
    try:
        with runtime_qa_server() as port:
            origin = f"http://127.0.0.1:{port}"
            browser.cli("open", origin + "/acceso/", "--config=" + str(configuration))
            opened = True

            # 1. Jefatura resuelve pérdida parcial en tránsito y Bodega SCZ cierra el resto
            browser.login(port, "jefatura")
            browser.code(f"""async page => {{
              const resp = await page.goto('{origin}/transferencias/{tr_loss.pk}/?warehouse={scz.pk}');
              if (!resp.headers()['x-inventory-qa']) throw new Error('Falta guarda APP/TEST');
              if (await page.locator('nav').innerText() === '' || /Propuestas visuales/.test(await page.locator('nav').innerText())) {{
                throw new Error('Quedó Propuestas visuales en navegación');
              }}
              const diseno = await page.goto('{origin}/diseno/');
              if (diseno.status() !== 404) throw new Error('Ruta /diseno/ no devolvió 404');
              await page.goto('{origin}/transferencias/{tr_loss.pk}/?warehouse={scz.pk}');
              await page.getByRole('link', {{name: 'Resolver diferencia', exact: true}}).click();
              await page.getByLabel('Resolución de jefatura:', {{exact: true}}).selectOption('PERDIDA_TRANSITO');
              await page.getByLabel('Documento de resolución:', {{exact: true}}).fill('QA-RES-PERD-1');
              await page.getByLabel('Motivo de resolución:', {{exact: true}}).fill('Daño confirmado por jefatura');
              await page.getByRole('button', {{name: 'Revisar resolución', exact: true}}).click();
              await page.getByRole('button', {{name: 'Confirmar resolución', exact: true}}).click();
              await page.getByText('Pérdida en tránsito').first().waitFor();
              await page.screenshot({{path: 'evidence/core-gaps/gti-loss-resolved.png', fullPage: true}});
            }}""")
            tr_loss.refresh_from_db()
            assert tr_loss.status == Transfer.Status.IN_TRANSIT and tr_loss.lost_quantity == 10 and tr_loss.in_transit == 30
            results.append(f"GTI {tr_loss.number}: jefatura aprueba pérdida parcial de 10 (acta #{diff_loss.pk}); saldo restante de 30 vuelve a tránsito.")

            browser.login(port, "bodega.scz")
            browser.code(f"""async page => {{
              await page.goto('{origin}/transferencias/{tr_loss.pk}/?warehouse={scz.pk}');
              await page.getByRole('link', {{name: 'Recibir transferencia', exact: true}}).click();
              await page.getByLabel('Ubicación de destino:', {{exact: true}}).selectOption('{loc_scz.pk}');
              await page.getByLabel('Documento de recepción:', {{exact: true}}).fill('QA-REC-LOSS-2');
              await page.getByRole('button', {{name: 'Revisar recepción', exact: true}}).click();
              await page.getByRole('button', {{name: 'Confirmar recepción', exact: true}}).click();
              await page.getByRole('heading', {{name: 'Todo registrado.', exact: true}}).waitFor();
              await page.getByRole('link', {{name: '{tr_loss.number}', exact: true}}).click();
              await page.getByText('Cerrada con diferencia', {{exact: true}}).waitFor();
              await page.setViewportSize({{width: 390, height: 844}});
              if (await page.evaluate(() => document.documentElement.scrollWidth > innerWidth)) throw new Error('GTI desborda móvil');
              await page.screenshot({{path: 'evidence/core-gaps/mobile-gti-closed-diff.png', fullPage: true}});
              await page.setViewportSize({{width: 1366, height: 900}});
            }}""")
            tr_loss.refresh_from_db()
            assert tr_loss.status == Transfer.Status.CLOSED_DIFF and tr_loss.in_transit == 0
            results.append("Bodega SCZ recibe los 30 pares restantes y la GTI cierra como Cerrada con diferencia sin desbordamiento móvil.")

            # 2. Jefatura resuelve sobrante con ingreso a destino
            browser.login(port, "jefatura")
            browser.code(f"""async page => {{
              await page.goto('{origin}/transferencias/{tr_surplus.pk}/diferencias/{diff_surplus.pk}/resolver/?warehouse={scz.pk}');
              await page.getByLabel('Resolución de jefatura:', {{exact: true}}).selectOption('INGRESO_SOBRANTE');
              await page.getByLabel('Ubicación de destino para ingreso del sobrante:', {{exact: true}}).selectOption('{loc_scz.pk}');
              await page.getByLabel('Documento de resolución:', {{exact: true}}).fill('QA-RES-SOB-1');
              await page.getByLabel('Motivo de resolución:', {{exact: true}}).fill('Ingreso aprobado en destino');
              await page.getByRole('button', {{name: 'Revisar resolución', exact: true}}).click();
              await page.getByRole('button', {{name: 'Confirmar resolución', exact: true}}).click();
              await page.getByRole('heading', {{name: 'Todo registrado.', exact: true}}).waitFor();
              await page.screenshot({{path: 'evidence/core-gaps/gti-surplus-receipt.png', fullPage: true}});
            }}""")
            assert Balance.objects.get(lot=lot_ok, location=loc_scz).quantity == 64
            results.append("Jefatura resuelve sobrante de 4 pares con ingreso a destino vía PKG_INVENTARIO; saldo SCZ actualizado a 64.")

            # 3. Jefatura libera lote en cuarentena desde Catálogo -> Calidad
            browser.code(f"""async page => {{
              await page.goto('{origin}/catalogo/lotes/{lot_q.pk}/calidad/?warehouse={cba.pk}');
              await page.getByLabel('Nueva condición de calidad:', {{exact: true}}).selectOption('APTO');
              await page.getByLabel('Documento de respaldo:', {{exact: true}}).fill('QA-INSP-01');
              await page.getByLabel('Motivo del cambio:', {{exact: true}}).fill('Muestra conforme en inspección');
              await page.getByRole('button', {{name: 'Revisar cambio', exact: true}}).click();
              await page.getByRole('button', {{name: 'Confirmar cambio de calidad', exact: true}}).click();
              await page.getByText('Calidad del lote «QA-CORE-Q» actualizada: En cuarentena → Apto.').waitFor();
              await page.setViewportSize({{width: 390, height: 844}});
              if (await page.evaluate(() => document.documentElement.scrollWidth > innerWidth)) throw new Error('Calidad desborda móvil');
              await page.screenshot({{path: 'evidence/core-gaps/mobile-lot-quality.png', fullPage: true}});
              await page.setViewportSize({{width: 1366, height: 900}});
            }}""")
            lot_q.refresh_from_db()
            assert lot_q.quality == Lot.Quality.FIT and lot_q.quality_events.count() == 1
            results.append("Jefatura libera lote QA-CORE-Q de Cuarentena a Apto con historial auditable y vista móvil 390 px correcta.")

            # 4. Edición conservadora de producto, ubicación vacía y proveedor
            browser.code(f"""async page => {{
              await page.goto('{origin}/catalogo/productos/{product.pk}/editar/?warehouse={cba.pk}');
              await page.getByLabel('Producto:', {{exact: true}}).fill('Calzado QA Core Editado');
              await page.getByRole('button', {{name: 'Guardar cambios', exact: true}}).click();
              await page.getByText('Producto «QA-CORE-PAR» actualizado.').waitFor();
              const row = page.locator('#ubicaciones tbody tr').filter({{hasText: 'Z-QA / E-99 / N-01'}});
              await row.getByRole('button', {{name: 'Desactivar', exact: true}}).click();
              await page.getByText('Ubicación «Z-QA / E-99 / N-01» desactivada.').waitFor();
              await page.setViewportSize({{width: 390, height: 844}});
              if (await page.evaluate(() => document.documentElement.scrollWidth > innerWidth)) throw new Error('Catálogo desborda móvil');
              await page.setViewportSize({{width: 1366, height: 900}});
              await page.goto('{origin}/proveedores/{supplier.pk}/editar/?warehouse={cba.pk}');
              await page.getByLabel('Plazo estimado en días:', {{exact: true}}).fill('8');
              await page.getByRole('button', {{name: 'Guardar proveedor', exact: true}}).click();
              await page.getByText('Proveedor «{supplier.code}» actualizado.').waitFor();
            }}""")
            product.refresh_from_db()
            loc_empty.refresh_from_db()
            supplier.refresh_from_db()
            assert product.name == "Calzado QA Core Editado" and not loc_empty.active and supplier.lead_time_days == 8
            results.append("Edición conservadora de producto, desactivación de ubicación vacía y edición de proveedor verificadas bajo MANACO_APP.")

            # 5. Cambio de contraseña propio para Bodega bajo MANACO_APP
            demo_pwd = config()["demo"]
            new_pwd = token_urlsafe(32)
            browser.login(port, "bodega.cba")
            browser.private_code(f"""async page => {{
              await page.goto('{origin}/cuenta/contrasena/?warehouse={cba.pk}');
              await page.getByLabel('Contraseña actual:', {{exact: true}}).fill({json.dumps(demo_pwd)});
              await page.getByLabel('Contraseña nueva:', {{exact: true}}).fill({json.dumps(new_pwd)});
              await page.getByLabel('Confirmar contraseña nueva:', {{exact: true}}).fill({json.dumps(new_pwd)});
              await page.getByRole('button', {{name: 'Actualizar contraseña', exact: true}}).click();
              await page.getByText('Tu contraseña se actualizó correctamente.').waitFor();
              await page.screenshot({{path: 'evidence/core-gaps/account-password.png', fullPage: true}});
              await page.locator('.account summary').click();
              await page.locator('.account').getByRole('button', {{name: 'Cerrar sesión'}}).click();
              await page.locator('#id_username').waitFor();
              await page.locator('#id_username').fill('bodega.cba');
              await page.locator('#id_password').fill({json.dumps(new_pwd)});
              await page.getByRole('button', {{name: 'Ingresar'}}).click();
              await page.getByRole('heading', {{name: 'Existencias'}}).waitFor();
            }}""", new_pwd)
            results.append("Cambio de contraseña propio verificado bajo MANACO_APP: clave actualizada, cierre de sesión y reingreso exitoso.")

            report = {"passed": True, "checks": len(results), "results": results}
            (EVIDENCE / "browser.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
            print(json.dumps(report, indent=2, ensure_ascii=False))
    finally:
        if opened:
            try:
                browser.cli("close")
            except Exception:
                pass


if __name__ == "__main__":
    main()

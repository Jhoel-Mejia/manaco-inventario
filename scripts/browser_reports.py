"""QA de reportes APP/TEST: descargas reales y copia estable ante entradas nuevas."""
from datetime import timedelta
from decimal import Decimal
import json
import os
from uuid import uuid4

from local import ROOT,RUNTIME,environment,manage
from qa_runtime import runtime_qa_server
import verify_browser as browser

EVIDENCE = ROOT / "evidence" / "i5"


def main():
    EVIDENCE.mkdir(exist_ok=True)
    manage("flush","--noinput",role="test")
    manage("seed_demo",role="test")
    os.environ.update(environment("test"))
    import django
    django.setup()
    from django.contrib.auth import get_user_model
    from django.db import connection
    from django.utils import timezone
    from inventory.models import Balance,Location,Lot,Product,Warehouse
    from inventory.services import register_movement
    from openpyxl import load_workbook
    assert connection.settings_dict["USER"]=="MANACO_TEST"
    warehouse=Warehouse.objects.get(code="DEMO-CBA")
    location=Location.objects.filter(warehouse=warehouse,active=True).first()
    worker=get_user_model().objects.get(username="bodega.cba")
    product=Product.objects.create(sku="QA-REPORT-PAR",name="Par para reporte Niño Ñ",family="Reportes QA",unit="PAR",quantity_step=1)
    lot=Lot.objects.create(product=product,code="QA-REPORT-LOTE")
    def movement(kind,quantity,cost=None,document="QA-REPORTE"):
        return register_movement(key=uuid4(),user_id=worker.pk,warehouse_id=warehouse.pk,
            lot_id=lot.pk,location_id=location.pk,kind=kind,quantity=quantity,unit_cost=cost,document=document)
    movement("ENTRADA",100,"1.234567")
    for n in range(35):
        movement("SALIDA",1,document="=1+2" if n==0 else f"QA-REPORTE-{n:02}")
    assert Balance.objects.get(lot=lot).quantity==65
    today=timezone.localdate()
    configuration=RUNTIME/"browser-reports.json"
    configuration.write_text(json.dumps({"browser":{"browserName":"chromium","isolated":True,
        "launchOptions":{"channel":"chrome","headless":True,"chromiumSandbox":True},
        "contextOptions":{"viewport":{"width":1366,"height":900},"acceptDownloads":True}}}))
    browser.session="manaco-reports"
    results,opened=[],False
    try:
        with runtime_qa_server() as port:
            origin=f"http://127.0.0.1:{port}"
            browser.cli("open",origin+"/acceso/","--config="+str(configuration))
            opened=True
            browser.login(port,"jefatura")
            browser.code(f"""async page => {{
              const response=await page.goto('{origin}/reportes/?warehouse={warehouse.pk}');
              if (!response.headers()['x-inventory-qa']) throw new Error('Falta guarda APP/TEST');
              await page.locator('#id_as_of').fill('{today.isoformat()}');
              await page.locator('#id_sku').fill('{product.sku}');
              await page.getByRole('button',{{name:'Generar reporte',exact:true}}).click();
              await page.getByRole('heading',{{name:'Consulta generada',exact:true}}).waitFor();
              if (await page.getByRole('button',{{name:'Descargar PDF',exact:true}}).count()) throw new Error('Jefatura pudo exportar');
            }}""")
            results.append("Jefatura genera existencias al corte con APP/TEST; consulta sin botones de exportación.")
            browser.login(port,"consulta")
            browser.code(f"""async page => {{
              await page.goto('{origin}/reportes/?warehouse={warehouse.pk}');
              await page.locator('#id_as_of').fill('{today.isoformat()}');
              await page.locator('#id_sku').fill('{product.sku}');
              await page.getByRole('button',{{name:'Generar reporte',exact:true}}).click();
              await page.getByRole('heading',{{name:'Consulta generada',exact:true}}).waitFor();
              if ((await page.locator('tbody tr').first().locator('td').nth(4).innerText())!=='65') throw new Error('Físico inicial incorrecto');
              if ((await page.locator('tbody tr').first().locator('td').nth(5).innerText())!=='80,25') throw new Error('Importe legible incorrecto');
              await page.screenshot({{path:'evidence/i5/reports-stock.png',fullPage:true}});
            }}""")
            # Registrar después de la copia: los archivos deben seguir mostrando 65.
            movement("ENTRADA",10,9,document="QA-POSTERIOR-A-CONSULTA")
            assert Balance.objects.get(lot=lot).quantity==75
            browser.code("""async page => {
              for (const [button,path] of [['Descargar XLSX','evidence/i5/reports-stock.xlsx'],['Descargar PDF','evidence/i5/reports-stock.pdf']]) {
                const waiting=page.waitForEvent('download');
                await page.getByRole('button',{name:button,exact:true}).click();
                const download=await waiting;
                await download.saveAs(path);
              }
            }""")
            workbook=load_workbook(EVIDENCE/"reports-stock.xlsx")
            assert workbook["Datos"]["E2"].value==65
            assert workbook["Exactos"]["F2"].value=="80.246855"
            assert workbook["Datos"]["F2"].number_format=="#,##0.00"
            assert workbook["Datos"]["F2"].value==80.246855
            assert workbook["Consulta"]["B5"].value=="consulta"
            results.append("Gerencia descarga copia fija: 65 y 80,25 BOB visibles; XLSX numérico 80.246855 y Exactos intactos, aunque el saldo actual ya es 75.")
            browser.code("""async page => {
              await page.getByRole('button',{name:'Generar reporte',exact:true}).click();
              await page.getByRole('heading',{name:'Consulta generada',exact:true}).waitFor();
              if ((await page.locator('tbody tr').first().locator('td').nth(4).innerText())!=='75') throw new Error('Nueva consulta no actualizó físico');
            }""")
            results.append("Generar otra consulta actualiza a 75; descargar no reconsulta ni cambia los datos de la copia anterior.")
            browser.code(f"""async page => {{
              await page.getByRole('link',{{name:'Kardex por período',exact:true}}).click();
              await page.locator('#id_sku').selectOption('{product.sku}');
              await page.locator('#id_date_from').fill('{today.isoformat()}');
              await page.locator('#id_date_to').fill('{(today-timedelta(days=1)).isoformat()}');
              await page.getByRole('button',{{name:'Generar reporte',exact:true}}).click();
              await page.locator('#id_date_from[aria-invalid=true]').waitFor();
              if (await page.locator('#id_sku').inputValue()!=='{product.sku}') throw new Error('Filtro SKU perdido');
              if (!await page.locator('#id_date_from').evaluate(el=>el===document.activeElement)) throw new Error('Error sin foco');
              await page.screenshot({{path:'evidence/i5/reports-filter-error.png',fullPage:true}});
              await page.locator('#id_date_to').fill('{today.isoformat()}');
              await page.getByRole('button',{{name:'Generar reporte',exact:true}}).click();
              await page.getByRole('heading',{{name:'Consulta generada',exact:true}}).waitFor();
              if (await page.locator('tbody tr').count()!==25) throw new Error('No pagina a 25');
              if ((await page.locator('tbody tr').first().locator('td').nth(8).innerText())!=='1,234567') throw new Error('Unitario perdió precisión');
              await page.screenshot({{path:'evidence/i5/reports-ledger.png',fullPage:true}});
              await page.getByRole('link',{{name:'Siguiente',exact:true}}).click();
              if (await page.locator('tbody tr').count()!==12) throw new Error('Segunda página incorrecta');
              for (const [button,path] of [['Descargar XLSX','evidence/i5/reports-ledger.xlsx'],['Descargar PDF','evidence/i5/reports-ledger.pdf']]) {{
                const waiting=page.waitForEvent('download');
                await page.getByRole('button',{{name:button,exact:true}}).click();
                const download=await waiting; await download.saveAs(path);
              }}
            }}""")
            workbook=load_workbook(EVIDENCE/"reports-ledger.xlsx",data_only=False)
            assert workbook["Datos"].max_row==38
            assert workbook["Exactos"]["L38"].value=="170.246855"
            assert any(cell.value=="=1+2" and cell.data_type=="s" for row in workbook["Datos"] for cell in row)
            assert not any(cell.data_type=="f" for sheet in workbook for row in sheet for cell in row)
            results.append("Kardex rango inválido conserva SKU/foco; 37 movimientos en dos páginas y exportación completa, fórmula =1+2 tratada como texto.")
            browser.code("""async page => {
              await page.setViewportSize({width:390,height:844});
              if (await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw new Error('Reporte desborda móvil');
              await page.evaluate(()=>window.scrollTo(0,0));
              await page.screenshot({path:'evidence/i5/mobile-reports-ledger.png',fullPage:true});
              await page.locator('#id_sku').focus(); await page.keyboard.press('Tab');
              if (!await page.locator('#id_date_from').evaluate(el=>el===document.activeElement)) throw new Error('Foco de filtros incorrecto');
            }""")
            results.append("Reporte móvil 390 px sin overflow global; orden de teclado SKU → Desde correcto.")
            browser.login(port,"bodega.cba")
            browser.code(f"""async page => {{
              const response=await page.goto('{origin}/reportes/?warehouse={warehouse.pk}');
              if (response.status()!==403) throw new Error('Bodega obtuvo reportes reservados a jefatura/gerencia');
            }}""")
            results.append("Bodega recibe 403; roles de consulta/exportación contrastados con APP real.")
        print(json.dumps({"passed":len(results),"results":results},ensure_ascii=False,indent=2))
    finally:
        try:
            if opened: browser.cli("close")
        finally:
            (EVIDENCE/"browser.json").write_text(json.dumps({"passed":len(results),"results":results},ensure_ascii=False,indent=2))
            (EVIDENCE/"browser-commands.json").write_text(json.dumps(browser.commands,ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()

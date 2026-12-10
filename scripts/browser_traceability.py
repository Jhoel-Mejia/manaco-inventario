"""Recorrido en Chrome de trazabilidad con el lote de la carga de presentación."""
import argparse
from contextlib import nullcontext
import json
import os
from tempfile import NamedTemporaryFile

from local import PRESENTATION, ROOT, RUNTIME, STANDARD, config, environment
from qa_runtime import runtime_qa_server
import verify_browser as browser


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--presentacion", action="store_true")
    parser.add_argument("--puerto", type=int, default=8000)
    options = parser.parse_args()
    target = PRESENTATION if options.presentacion else STANDARD
    os.environ.update(environment("owner" if options.presentacion else "test", target))
    import django
    django.setup()
    from inventory.models import Warehouse

    cba, scz = [Warehouse.objects.get(code=code) for code in ("CBA", "SCZ")]
    browser.session = "manaco-trazabilidad"
    browser.cfg = config(target)
    evidence = ROOT / "evidence" / "cierre"
    evidence.mkdir(parents=True, exist_ok=True)
    config_value = {"browser": {"isolated": True, "browserName": "chromium",
        "launchOptions": {"channel": "chrome", "headless": True},
        "contextOptions": {"viewport": {"width": 1366, "height": 900}}}}
    server = nullcontext(options.puerto) if options.presentacion else runtime_qa_server()
    with server as port, NamedTemporaryFile(mode="w", suffix=".json", dir=RUNTIME) as file:
        json.dump(config_value, file)
        file.flush()
        origin = f"http://127.0.0.1:{port}"
        browser.cli("open", origin + "/acceso/", "--config=" + file.name)
        try:
            browser.login(port, "jefatura")
            browser.code(f"""async page => {{
              const origin = {json.dumps(origin)}, cba = {cba.pk}, scz = {scz.pk};
              await page.goto(origin + '/trazabilidad/?warehouse=' + cba);
              await page.getByLabel('Código de lote', {{exact: true}}).fill('PT-CBA-007');
              await page.getByRole('button', {{name: 'Buscar', exact: true}}).click();
              await page.getByRole('link', {{name: 'PT-CBA-007', exact: true}}).click();
              await page.getByRole('heading', {{name: 'PT-CBA-007', exact: true}}).waitFor();
              const finished = new URL(page.url());
              await page.locator('#origen').getByRole('link', {{name: 'ADH-2417', exact: true}}).waitFor();
              await page.screenshot({{path:'evidence/cierre/trazabilidad-producto.png',fullPage:true}});
              await page.locator('#origen').screenshot({{path:'evidence/cierre/materiales-consumidos.png'}});
              await page.locator('#transferencias').screenshot({{path:'evidence/cierre/ruta-transferencia.png'}});
              await page.locator('#origen').getByRole('link', {{name: 'ADH-2417', exact: true}}).click();
              await page.getByRole('heading', {{name: 'ADH-2417', exact: true}}).waitFor();
              await page.locator('#movimientos').getByRole('link', {{name:'REC-CBA-031', exact:true}}).waitFor();
              await page.locator('#calidad').getByText('CAL-CBA-017', {{exact:true}}).waitFor();
              await page.locator('#destino').getByRole('link', {{name: 'PT-CBA-007', exact: true}}).waitFor();
              await page.screenshot({{path:'evidence/cierre/trazabilidad-material.png',fullPage:true}});
              await page.locator('#movimientos').screenshot({{path:'evidence/cierre/recepcion-lote.png'}});
              await page.locator('#destino').screenshot({{path:'evidence/cierre/destino-lote.png'}});
              await page.setViewportSize({{width:390,height:844}});
              if (await page.evaluate(() => document.documentElement.scrollWidth > innerWidth)) throw Error('Desborde móvil');
              await page.screenshot({{path:'evidence/cierre/trazabilidad-movil.png',fullPage:true}});
              await page.setViewportSize({{width:1366,height:900}});
              finished.searchParams.set('warehouse', scz);
              await page.goto(finished.href);
              await page.locator('#transferencias').getByText('Cochabamba → Santa Cruz', {{exact:true}}).waitFor();
              if (await page.getByText('DEC-CBA-007', {{exact:true}}).count() || await page.getByText('ADH-2417', {{exact:true}}).count()) throw Error('Se mostraron detalles de otro almacén');
              if (/Datos (sintéticos|de demostración)/i.test(await page.locator('body').innerText())) throw Error('Quedó un aviso de datos');
            }}""")
            browser.login(port, "consulta")
            browser.code(f"""async page => {{
              await page.goto('{origin}/trazabilidad/?warehouse={cba.pk}&lote=ADH-2417');
              await page.getByRole('link', {{name:'ADH-2417',exact:true}}).click();
              await page.locator('#destino').getByRole('link', {{name:'PT-CBA-007',exact:true}}).waitFor();
            }}""")
            browser.login(port, "bodega.scz")
            browser.code(f"""async page => {{
              const res = await page.goto('{origin}/trazabilidad/?warehouse={scz.pk}');
              if (res.status() !== 403) throw Error('Bodega puede abrir trazabilidad');
            }}""")
        finally:
            browser.cli("close")
    summary = {"runtime": "MANACO_APP", "target": "presentación" if options.presentacion else "MANACO_TEST",
        "checks": ["origen y destino directo", "OC y calidad", "GTI y alcance por almacén",
                   "permisos por rol y vista móvil"], "passed": True}
    report = evidence / ("browser-presentacion.json" if options.presentacion else "browser-test.json")
    report.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    print(f"Chrome real: trazabilidad verificada en {summary['target']}.")


if __name__ == "__main__":
    main()

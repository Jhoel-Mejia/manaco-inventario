"""Recorrido de cuentas en Chrome real con MANACO_APP sobre MANACO_TEST."""
import json
import os
from uuid import uuid4

from local import ROOT, RUNTIME, environment
from qa_runtime import runtime_qa_server
import verify_browser as browser


def main():
    os.environ.update(environment("test"))
    import django
    django.setup()
    from django.db import connection
    from inventory.models import AccountEvent, Assignment, Warehouse

    if connection.settings_dict["USER"] != "MANACO_TEST":
        raise RuntimeError("El recorrido requiere MANACO_TEST.")
    cba = Warehouse.objects.get(code="DEMO-CBA")
    scz = Warehouse.objects.get(code="DEMO-SCZ")
    username = f"qa-cuentas-{uuid4().hex[:8]}"
    evidence = ROOT / "evidence" / "accounts"
    evidence.mkdir(parents=True, exist_ok=True)
    config_file = RUNTIME / "browser-accounts.json"
    config_file.write_text(json.dumps({
        "browser": {"browserName": "chromium", "isolated": True,
                    "launchOptions": {"channel": "chrome", "headless": True, "chromiumSandbox": True},
                    "contextOptions": {"viewport": {"width": 1366, "height": 900}}},
    }))
    browser.session = "manaco-accounts"
    with runtime_qa_server() as port:
        origin = f"http://127.0.0.1:{port}"
        browser.cli("open", origin + "/acceso/", "--config=" + str(config_file))
        try:
            browser.login(port, "jefatura")
            output = browser.code(f"""async page => {{
              const origin = {json.dumps(origin)}, user = {json.dumps(username)};
              const cba = {cba.pk}, scz = {scz.pk};
              let workerContext, step = 'abrir el formulario de alta';
              try {{
                await page.goto(origin + '/cuentas/?warehouse=' + cba);
                const create = page.locator('form').filter({{has: page.getByRole('heading', {{name: 'Crear cuenta'}})}});
                await create.locator('#id_new-username').fill(user);
                await create.getByLabel('Nombres').fill('Bodega de prueba');
                await create.getByLabel('Rol en este almacén').selectOption('BODEGUERO');
                step = 'confirmar el alta';
                const created = page.waitForResponse(res => res.request().method() === 'POST' && res.url().includes('/cuentas/'));
                await create.getByRole('button', {{name: 'Crear cuenta'}}).click();
                if (!(await created).headers()['cache-control']?.includes('no-store')) throw Error();
                const temporary = await page.getByLabel('Clave temporal', {{exact: true}}).inputValue();
                if (temporary.length < 24) throw Error();
                await page.getByRole('link', {{name: 'Volver a cuentas'}}).click();
                await page.getByRole('row').filter({{hasText: user}}).getByText('Activación pendiente').waitFor();
                if (await page.locator('#temporary-password').count()) throw Error();
                await page.screenshot({{path: 'evidence/accounts/alta.png', fullPage: true}});

                step = 'primer ingreso';
                workerContext = await page.context().browser().newContext({{viewport: {{width: 390, height: 844}}}});
                const worker = await workerContext.newPage();
                await worker.goto(origin + '/acceso/');
                await worker.getByLabel('Usuario', {{exact: true}}).fill(user);
                await worker.getByLabel('Contraseña', {{exact: true}}).fill(temporary);
                await worker.getByRole('button', {{name: 'Ingresar'}}).click();
                await worker.getByRole('heading', {{name: 'Cambiar clave temporal'}}).waitFor();
                await worker.goto(origin + '/kardex/');
                await worker.getByRole('heading', {{name: 'Cambiar clave temporal'}}).waitFor();
                if (await worker.evaluate(() => document.documentElement.scrollWidth > innerWidth)) throw Error();
                await worker.screenshot({{path: 'evidence/accounts/activacion-movil.png', fullPage: true}});
                const permanent = 'QA-' + await worker.evaluate(() => crypto.randomUUID());
                await worker.locator('#id_old_password').fill(temporary);
                await worker.locator('#id_new_password1').fill(permanent);
                await worker.locator('#id_new_password2').fill(permanent);
                await worker.getByRole('button', {{name: 'Actualizar contraseña'}}).click();
                await worker.getByRole('heading', {{name: 'Existencias', exact: true}}).waitFor();

                step = 'asignación adicional';
                await page.goto(origin + '/cuentas/?warehouse=' + scz);
                const assign = page.locator('form').filter({{has: page.getByRole('heading', {{name: 'Dar acceso a una cuenta existente'}})}});
                await assign.locator('#id_existing-username').fill(user);
                await assign.getByLabel('Rol en este almacén').selectOption('BODEGUERO');
                await assign.getByRole('button', {{name: 'Dar acceso'}}).click();
                await page.getByText('Acceso concedido en este almacén.', {{exact: true}}).waitFor();
                if ((await worker.goto(origin + '/?warehouse=' + scz)).status() !== 200) throw Error();

                step = 'retiro con sesión abierta';
                const access = page.getByRole('row').filter({{hasText: user}}).filter({{
                  has: page.getByRole('link', {{name: 'Retirar acceso'}})
                }});
                await access.getByRole('link', {{name: 'Retirar acceso'}}).click();
                await page.getByRole('button', {{name: 'Confirmar retiro'}}).click();
                await page.getByText('Acceso retirado de este almacén.', {{exact: true}}).waitFor();
                if ((await worker.goto(origin + '/?warehouse=' + scz)).status() !== 404) throw Error();
                if ((await worker.goto(origin + '/?warehouse=' + cba)).status() !== 200) throw Error();
                await page.screenshot({{path: 'evidence/accounts/baja.png', fullPage: true}});
                return {{passed: true}};
              }} catch {{
                return {{passed: false, step}};
              }} finally {{
                if (await page.locator('#temporary-password').count()) await page.goto(origin + '/cuentas/');
                await workerContext?.close();
              }}
            }}""")
            result = output.split("### Result", maxsplit=1)[-1].split("###", maxsplit=1)[0].strip()
            parsed = json.loads(result)
            if not parsed["passed"]:
                raise RuntimeError(f"Chrome no completó el paso de {parsed['step']}.")
        finally:
            browser.cli("close")

    matches = AccountEvent.objects.filter(user__username=username)
    expected = {AccountEvent.Action.CREATED, AccountEvent.Action.ACTIVATED,
                AccountEvent.Action.ASSIGNED, AccountEvent.Action.REVOKED}
    if set(matches.values_list("action", flat=True)) != expected:
        raise RuntimeError("Falta un evento de auditoría en TEST.")
    if list(Assignment.objects.filter(user__username=username).values_list("warehouse_id", flat=True)) != [cba.pk]:
        raise RuntimeError("El retiro afectó a otro almacén.")
    summary = {
        "schema": "MANACO_TEST", "runtime": "MANACO_APP", "passed": True,
        "checks": ["alta", "primer ingreso", "asignación adicional", "retiro con sesión abierta"],
    }
    (evidence / "browser.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    print("Chrome real: 4 recorridos de cuentas aprobados en MANACO_TEST.")


if __name__ == "__main__":
    main()

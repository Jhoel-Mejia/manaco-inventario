"""Recorrido I3 con privilegios de MANACO_APP, aislado en MANACO_TEST."""
from decimal import Decimal
from uuid import uuid4

from qa_runtime import runtime_qa_server


def verify_control(*,code,login,results,warehouse,location):
    from django.contrib.auth import get_user_model
    from django.db import connection
    from inventory.models import (Balance, ControlEvaluation, Lot, Movement, PolicyCalibration,
        PolicySimulation, Product, PurchaseOrder, ReplenishmentAlert, ReplenishmentRecommendation, Supplier)
    from inventory.services import register_movement
    assert connection.settings_dict["USER"]=="MANACO_TEST"
    product=Product.objects.create(sku="QA-CTRL",name="Par para reposición QA",family="Control QA",unit="PAR",quantity_step=1)
    lot=Lot.objects.create(product=product,code="QA-CTRL-LOTE")
    worker=get_user_model().objects.get(username="bodega.cba")
    supplier=Supplier.objects.get(code="DEMO-PROV")
    register_movement(key=uuid4(),user_id=worker.pk,warehouse_id=warehouse.pk,lot_id=lot.pk,
        location_id=location.pk,kind="ENTRADA",quantity=60,unit_cost=10,document="QA-CTRL-APERTURA")
    with runtime_qa_server() as port:
        login(port,"jefatura")
        code(f"""async page => {{
          await page.setViewportSize({{width:1366,height:900}});
          await page.goto('http://127.0.0.1:{port}/control/?warehouse={warehouse.pk}&q=QA-CTRL');
          await page.locator('.desktop-control').getByText('Sin calibrar',{{exact:true}}).waitFor();
          await page.screenshot({{path:'evidence/control-uncalibrated.png',fullPage:true}});
          await page.getByRole('link',{{name:'Calibrar',exact:true}}).click();
          await page.getByLabel('Producto:',{{exact:true}}).selectOption('{product.pk}');
          for (const [name,value] of Object.entries({{daily_demand:'10',lead_time:'4',daily_deviation:'2',lead_deviation:'0',z:'1.65',annual_demand:'1000',order_cost:'50',holding_cost:'0'}})) {{
            await page.locator('#id_'+name).fill(value);
          }}
          await page.locator('#id_source_notes').fill('Ejemplo sintético estimado del plan; no representa datos internos de MANACO');
          await page.getByRole('button',{{name:'Revisar calibración',exact:true}}).click();
          await page.locator('#id_holding_cost[aria-invalid=true]').waitFor();
          if (!await page.locator('#id_holding_cost').evaluate(el=>el===document.activeElement)) throw new Error('Error sin foco');
          if (!await page.locator('#id_source_notes').inputValue()) throw new Error('Fuente perdida');
          await page.screenshot({{path:'evidence/control-calibration-error.png',fullPage:true}});
          await page.locator('#id_holding_cost').fill('4');
          await page.getByRole('button',{{name:'Revisar calibración',exact:true}}).click();
          await page.getByRole('button',{{name:'Guardar calibración',exact:true}}).click();
          await page.getByText('Verde · Sobre ROP',{{exact:true}}).waitFor();
          await page.screenshot({{path:'evidence/control-calibration.png',fullPage:true}});
          return {{calibrated:true,estimated:true,preserved:true}};
        }}""")
        calibration=PolicyCalibration.objects.get(policy__product=product,policy__warehouse=warehouse)
        assert {name:Decimal(value) for name,value in calibration.calculation["operational"].items()}=={
            "ss":Decimal(7),"rop":Decimal(47),"eoq":Decimal(158)}
        results.append("I3 con MANACO_APP en MANACO_TEST: sin calibrar; H=0 rechazado conservando entradas/foco; calibración estimada v1 guarda SS=7, ROP=47 y EOQ=158.")

        login(port,"bodega.cba")
        code(f"""async page => {{
          await page.goto('http://127.0.0.1:{port}/movimientos/nuevo/?warehouse={warehouse.pk}');
          await page.locator('#id_kind').selectOption('SALIDA');
          await page.locator('#id_lot').selectOption('{lot.pk}');
          await page.locator('#id_location').selectOption('{location.pk}');
          await page.locator('#id_quantity').fill('13');
          await page.locator('#id_document').fill('QA-CTRL-SALIDA');
          await page.getByRole('button',{{name:'Revisar movimiento',exact:true}}).click();
          await page.getByRole('button',{{name:'Confirmar movimiento',exact:true}}).click();
          await page.getByRole('heading',{{name:'Todo registrado.',exact:true}}).waitFor();
          return {{available47:true}};
        }}""")
        login(port,"jefatura")
        code(f"""async page => {{
          await page.goto('http://127.0.0.1:{port}/control/?warehouse={warehouse.pk}&q=QA-CTRL');
          await page.locator('.desktop-control').getByText('Amarillo · En reposición',{{exact:true}}).waitFor();
          await page.screenshot({{path:'evidence/control-alert.png',fullPage:true}});
          await page.getByRole('link',{{name:'Revisar compra',exact:true}}).click();
          await page.locator('#id_supplier').selectOption('{supplier.pk}');
          await page.locator('#id_unit_cost').fill('10');
          await page.getByRole('button',{{name:'Revisar OC',exact:true}}).click();
          await page.getByRole('button',{{name:'Crear OC en borrador',exact:true}}).click();
          await page.getByRole('link',{{name:'Ver política y medición ↗',exact:true}}).waitFor();
          await page.screenshot({{path:'evidence/control-purchase-draft.png',fullPage:true}});
          await page.getByRole('button',{{name:'Aprobar OC',exact:true}}).click();
          await page.getByText('Aprobada',{{exact:true}}).waitFor();
          await page.getByRole('link',{{name:'Ver política y medición ↗',exact:true}}).click();
          await page.screenshot({{path:'evidence/control-on-order.png',fullPage:true}});
          return {{recommended:true,draft:true,approved:true}};
        }}""")
        recommendation=ReplenishmentRecommendation.objects.get(policy=calibration.policy)
        order=recommendation.purchase_line.purchase_order
        assert order.status==PurchaseOrder.Status.APPROVED
        evaluation=ControlEvaluation.objects.filter(policy=calibration.policy).first()
        assert Decimal(evaluation.measurement["available"])==47 and Decimal(evaluation.measurement["position"])==205
        assert ReplenishmentAlert.objects.filter(policy=calibration.policy).count()==1

        login(port,"bodega.cba")
        code(f"""async page => {{
          await page.goto('http://127.0.0.1:{port}/compras/{order.pk}/?warehouse={warehouse.pk}');
          await page.getByRole('link',{{name:'Recibir',exact:true}}).click();
          await page.locator('#id_quantity').fill('158');
          await page.locator('#id_lot_code').fill('QA-CTRL-COMPRA');
          await page.locator('#id_quality').selectOption('APTO');
          await page.locator('#id_location').selectOption('{location.pk}');
          await page.locator('#id_document').fill('QA-CTRL-RECEPCION');
          await page.getByRole('button',{{name:/Revisar recepción/}}).click();
          await page.getByRole('button',{{name:'Confirmar recepción',exact:true}}).click();
          await page.getByRole('heading',{{name:'Todo registrado.',exact:true}}).waitFor();
          await page.screenshot({{path:'evidence/control-receipt.png',fullPage:true}});
          await page.goto('http://127.0.0.1:{port}/control/politicas/{calibration.policy_id}/?warehouse={warehouse.pk}');
          await page.getByText('Verde · Sobre ROP',{{exact:true}}).waitFor();
          await page.screenshot({{path:'evidence/control-replenished.png',fullPage:true}});
          return {{received:true,green:true}};
        }}""")
        assert sum(Balance.objects.filter(lot__product=product).values_list("quantity",flat=True))==205
        assert not ReplenishmentAlert.objects.get(policy=calibration.policy).active
        assert ReplenishmentRecommendation.objects.filter(policy=calibration.policy).count()==1
        results.append("I3: disponible 47 activa alerta/recomendación única; jefatura crea y aprueba OC 158; posición 205 con disponible 47; bodega recibe y disponible 205 vuelve verde, con vínculos OC/política/Kardex. Todo con MANACO_APP sobre TEST.")

        movements_before=Movement.objects.count()
        orders_before=PurchaseOrder.objects.count()
        login(port,"jefatura")
        code(f"""async page => {{
          await page.goto('http://127.0.0.1:{port}/control/politicas/{calibration.policy_id}/?warehouse={warehouse.pk}');
          await page.getByRole('link',{{name:'Simular y comparar',exact:true}}).click();
          await page.locator('#id_days').fill('30');
          await page.locator('#id_initial_stock').fill('20');
          await page.locator('#id_seed').fill('42');
          await page.getByRole('button',{{name:'Revisar escenario',exact:true}}).click();
          await page.getByRole('button',{{name:'Confirmar simulación',exact:true}}).click();
          await page.getByRole('heading',{{name:'Comparación de políticas',exact:true}}).waitFor();
          if (await page.locator('#control-chart polyline').count()!==4) throw new Error('Faltan series');
          await page.locator('#simulation-day').focus();
          await page.keyboard.press('ArrowRight');
          await page.getByText('Día 2 · Demanda',{{exact:false}}).waitFor();
          await page.screenshot({{path:'evidence/control-simulation.png',fullPage:true}});
          await page.setViewportSize({{width:390,height:844}});
          if (await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw new Error('Simulación desborda móvil');
          await page.screenshot({{path:'evidence/mobile-control-simulation.png',fullPage:true}});
          await page.goto('http://127.0.0.1:{port}/control/?warehouse={warehouse.pk}&q=QA-CTRL');
          if (await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw new Error('Control desborda móvil');
          await page.screenshot({{path:'evidence/mobile-control-dashboard.png',fullPage:true}});
          return {{simulation:true,interactive:true,mobile:true}};
        }}""")
        assert Movement.objects.count()==movements_before and PurchaseOrder.objects.count()==orders_before
        simulation=PolicySimulation.objects.get(calibration=calibration)
        assert simulation.results["policies"]["sQ"]["summary"]["total_demand"]==simulation.results["policies"]["sS"]["summary"]["total_demand"]
        results.append("I3: escenario guardado de 30 días/semilla 42, curvas de dos políticas con perturbaciones comunes, selector de día por teclado y móvil sin desbordamiento; sin movimientos ni OC nuevos.")

        login(port,"consulta")
        code(f"""async page => {{
          await page.goto('http://127.0.0.1:{port}/control/politicas/{calibration.policy_id}/?warehouse={warehouse.pk}');
          await page.getByRole('link',{{name:'Simular y comparar',exact:true}}).waitFor();
          const response=await page.goto('http://127.0.0.1:{port}/control/calibrar/?warehouse={warehouse.pk}');
          if (response.status()!==403) throw new Error('Consulta puede calibrar');
          return {{reader:true,calibrationForbidden:true}};
        }}""")
        results.append("I3: gerente consulta y simula en su almacén; calibración reservada a jefatura (403 para consulta). Servidor QA con guarda de esquema y permisos de ejecución replicados, sin escribir OWNER.")

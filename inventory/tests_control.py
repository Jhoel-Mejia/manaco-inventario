from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
import threading
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.utils import timezone

from .control_math import ControlError, calculate, stock_level
from .control import calibrate_policy, convert_recommendation, evaluate_policy, measure_inventory
from .control_simulation import save_simulation, simulate
from .models import (Assignment, Balance, ControlEvaluation, Location, Lot, Movement, Product,
                     PurchaseOrder, ReplenishmentAlert, ReplenishmentRecommendation, Supplier, Warehouse)
from .production import (activate_bom, add_bom_line, authorize_work_order, create_bom,
                         create_work_order, deliver_material, reserve_material)
from .purchasing import approve_purchase_order, cancel_purchase_order, receive_purchase_line
from .services import register_movement
from .transfers import create_transfer, dispatch_transfer, report_discrepancy, reserve_transfer


EXAMPLE = dict(daily_demand="10",lead_time="4",daily_deviation="2",lead_deviation="0",z="1.65",
               annual_demand="1000",order_cost="50",holding_cost="4")


class ControlMathTests(SimpleTestCase):
    def test_reference_values_and_threshold_boundaries(self):
        calculation = calculate(EXAMPLE,step="1",unit="PAR")
        self.assertEqual(Decimal(calculation["raw"]["ss"]),Decimal("6.60"))
        self.assertEqual(Decimal(calculation["raw"]["rop"]),Decimal("46.60"))
        self.assertAlmostEqual(Decimal(calculation["raw"]["eoq"]),Decimal("158.113883"),places=6)
        self.assertEqual(calculation["operational"],{"ss":"7","rop":"47","eoq":"158"})
        self.assertEqual([stock_level(Decimal(n),calculation) for n in (48,47,7)],["VERDE","AMARILLO","ROJO"])

    def test_fractional_step_is_not_rounded_to_whole_units(self):
        calculation = calculate(EXAMPLE,step="0.25",unit="LITRO")
        self.assertEqual(Decimal(calculation["operational"]["ss"]),Decimal("6.75"))
        self.assertEqual(Decimal(calculation["operational"]["rop"]),Decimal("46.75"))
        self.assertEqual(Decimal(calculation["operational"]["eoq"]),Decimal("158.00"))

    def test_invalid_costs_non_finite_and_overflow_are_rejected(self):
        for name,value in [("holding_cost","0"),("order_cost","-1"),("z","NaN"),
                           ("daily_deviation","Infinity"),("lead_time","10000000000")]:
            with self.subTest(name=name), self.assertRaises(ControlError):
                calculate({**EXAMPLE,name:value},step="1",unit="PAR")

    def test_simulation_reproducible_common_disturbances_and_balance(self):
        calculation = calculate({**EXAMPLE,"lead_deviation":"2"},step="1",unit="PAR")
        result = simulate(calculation,days=40,initial_stock="20",seed=42)
        self.assertEqual(result,simulate(calculation,days=40,initial_stock="20",seed=42))
        for policy in result["policies"].values():
            received = served = demand = Decimal("0")
            for row,scenario in zip(policy["rows"],result["scenarios"]):
                received += Decimal(row["received"])
                served += Decimal(row["served"])
                demand += Decimal(row["demand"])
                self.assertEqual((row["demand"],row["lead"]),(scenario["demand"],scenario["lead"]))
                self.assertEqual(Decimal(row["stock"]),20+received-served)
                self.assertEqual(Decimal(row["backlog"]),demand-served)
                self.assertGreaterEqual(Decimal(row["stock"]),0)
                self.assertGreaterEqual(Decimal(row["backlog"]),0)

    def test_simulation_limits_and_zero_demand_have_no_fictional_service(self):
        calculation = calculate({**EXAMPLE,"daily_demand":"0","daily_deviation":"0"},step="1",unit="PAR")
        result = simulate(calculation,days=5,initial_stock="0",seed=0)
        self.assertIsNone(result["policies"]["sQ"]["summary"]["immediate_service"])
        for kwargs in [dict(days=0,initial_stock=0,seed=0),dict(days=366,initial_stock=0,seed=0),
                       dict(days=5,initial_stock=-1,seed=0),dict(days=5,initial_stock=0,seed=-1)]:
            with self.subTest(kwargs=kwargs),self.assertRaises(ControlError): simulate(calculation,**kwargs)


@override_settings(ALLOWED_HOSTS=["testserver"])
class ControlAcceptanceTests(TransactionTestCase):
    def setUp(self):
        self.warehouse = Warehouse.objects.create(code="CTL-CBA",name="Control CBA",city="Cochabamba")
        self.other = Warehouse.objects.create(code="CTL-SCZ",name="Control SCZ",city="Santa Cruz")
        self.location = Location.objects.create(warehouse=self.warehouse,code="CTL-A")
        self.target = Location.objects.create(warehouse=self.other,code="CTL-B")
        self.product = Product.objects.create(sku="CTL-PAR",name="Par de control",family="Control QA",unit="PAR",quantity_step=1)
        self.lot = Lot.objects.create(product=self.product,code="CTL-1")
        self.lot2 = Lot.objects.create(product=self.product,code="CTL-2")
        self.chief = get_user_model().objects.create_user(username="ctl-jefe")
        self.worker = get_user_model().objects.create_user(username="ctl-bodega")
        self.receiver = get_user_model().objects.create_user(username="ctl-receptor")
        self.reader = get_user_model().objects.create_user(username="ctl-gerente")
        for user,warehouse,role in [(self.chief,self.warehouse,"JEFE"),(self.chief,self.other,"JEFE"),
            (self.worker,self.warehouse,"BODEGUERO"),(self.receiver,self.other,"BODEGUERO"),(self.reader,self.warehouse,"GERENTE")]:
            Assignment.objects.create(user=user,warehouse=warehouse,role=role)
        self.supplier = Supplier.objects.create(code="CTL-PROV",name="Proveedor sintético control")
        self.move("ENTRADA",30,lot=self.lot)
        self.move("ENTRADA",30,lot=self.lot2)

    def move(self,kind,quantity,lot=None):
        return register_movement(key=uuid4(),user_id=self.worker.pk,warehouse_id=self.warehouse.pk,
            lot_id=(lot or self.lot).pk,location_id=self.location.pk,kind=kind,quantity=quantity,
            unit_cost="10" if kind == "ENTRADA" else None,document="CTL-MOV")

    def calibrate(self,**overrides):
        data = dict(key=uuid4(),user=self.chief,warehouse_id=self.warehouse.pk,product_id=self.product.pk,
                    parameters=EXAMPLE,source_notes="Ejemplo estimado del plan")
        data.update(overrides)
        return calibrate_policy(**data)

    def evaluate(self,calibration,user=None):
        return evaluate_policy(user_id=(user or self.chief).pk,policy_id=calibration.policy_id)

    def convert(self,recommendation,**overrides):
        data=dict(user=self.chief,recommendation_id=recommendation.pk,supplier_id=self.supplier.pk,unit_cost="10")
        data.update(overrides)
        return convert_recommendation(**data)

    def test_versioned_calibration_replay_and_history_unchanged(self):
        key=uuid4()
        first=self.calibrate(key=key)
        original=first.calculation
        self.assertEqual(self.calibrate(key=key).pk,first.pk)
        with self.assertRaises(ControlError): self.calibrate(key=key,source_notes="Otra fuente")
        second=self.calibrate(parameters={**EXAMPLE,"daily_demand":"20"})
        first.refresh_from_db()
        self.assertEqual(first.calculation,original)
        self.assertEqual((first.version,second.version),(1,2))

    def test_position_tracks_ot_once_and_transfer_in_both_nodes(self):
        finished=Product.objects.create(sku="CTL-FIN",name="Terminado",family="Control QA",unit="PAR",quantity_step=1, manufacturable=True)
        bom=create_bom(product=finished,user=self.chief)
        add_bom_line(bom=bom,component=self.product,quantity="20")
        activate_bom(bom=bom)
        order=create_work_order(warehouse=self.warehouse,product=finished,quantity=1,user=self.chief)
        authorize_work_order(order=order,user=self.chief)
        material=order.materials.get()
        reservation=reserve_material(key=uuid4(),user_id=self.worker.pk,warehouse_id=self.warehouse.pk,
            order_id=order.pk,material_id=material.pk,lot_id=self.lot.pk,location_id=self.location.pk,quantity=10)
        measured=measure_inventory(product_id=self.product.pk,warehouse_id=self.warehouse.pk)
        self.assertEqual(Decimal(measured["available"]),50)
        self.assertEqual(Decimal(measured["committed"]),20)
        self.assertEqual(Decimal(measured["position"]),40)
        deliver_material(key=uuid4(),user_id=self.worker.pk,warehouse_id=self.warehouse.pk,order_id=order.pk,
            reservation_id=reservation.pk,quantity=5,document="CTL-OT")
        transfer=create_transfer(key=uuid4(),user=self.chief,source_id=self.warehouse.pk,destination_id=self.other.pk,
            lot_id=self.lot.pk,location_id=self.location.pk,quantity=10,document="CTL-GTI")
        reserve_transfer(key=uuid4(),user_id=self.worker.pk,warehouse_id=self.warehouse.pk,transfer_id=transfer.pk)
        measured=measure_inventory(product_id=self.product.pk,warehouse_id=self.warehouse.pk)
        self.assertEqual((Decimal(measured["available"]),Decimal(measured["position"])),(40,30))
        dispatch_transfer(key=uuid4(),user_id=self.worker.pk,warehouse_id=self.warehouse.pk,transfer_id=transfer.pk,document="CTL-GTI-DESP")
        self.assertEqual(Decimal(measure_inventory(product_id=self.product.pk,warehouse_id=self.other.pk)["position"]),10)
        report_discrepancy(key=uuid4(),user_id=self.receiver.pk,warehouse_id=self.other.pk,transfer_id=transfer.pk,
            kind="DANADO",quantity=1,document="CTL-ACTA",reason="Daño sintético")
        target=measure_inventory(product_id=self.product.pk,warehouse_id=self.other.pk)
        self.assertEqual((Decimal(target["position"]),Decimal(target["in_difference"])),(0,10))

    def test_aggregate_levels_and_idempotent_alert_and_recommendation(self):
        calibration=self.calibrate()
        self.assertEqual(self.evaluate(calibration)["level"],"VERDE")
        self.move("SALIDA",13)
        first=self.evaluate(calibration)
        self.assertEqual(first["level"],"AMARILLO")
        self.assertEqual(first["recommendation"].quantity,158)
        second=self.evaluate(calibration)
        self.assertEqual(first["evaluation"].pk,second["evaluation"].pk)
        self.assertEqual(ReplenishmentAlert.objects.count(),1)
        self.assertEqual(ReplenishmentRecommendation.objects.count(),1)
        self.move("SALIDA",17)
        self.move("SALIDA",23,lot=self.lot2)
        self.assertEqual(self.evaluate(calibration)["level"],"ROJO")
        self.assertEqual(ReplenishmentRecommendation.objects.count(),1)

    def test_recommendation_to_draft_approved_receipt_and_new_measurement(self):
        calibration=self.calibrate()
        self.move("SALIDA",13)
        recommendation=self.evaluate(calibration)["recommendation"]
        self.assertEqual(PurchaseOrder.objects.count(),0)
        order=self.convert(recommendation)
        self.assertEqual(order.status,"BORRADOR")
        self.assertEqual(self.convert(recommendation).pk,order.pk)
        with self.assertRaises(ControlError): self.convert(recommendation,unit_cost="11")
        self.assertIsNone(self.evaluate(calibration)["recommendation"])
        approve_purchase_order(order=order,user=self.chief)
        measurement=self.evaluate(calibration)["measurement"]
        self.assertEqual((Decimal(measurement["available"]),Decimal(measurement["position"])),(47,205))
        line=order.lines.get()
        receive_purchase_line(key=uuid4(),user_id=self.worker.pk,warehouse_id=self.warehouse.pk,
            order_id=order.pk,line_id=line.pk,quantity=158,lot_code="CTL-COMPRA",expires_on=None,quality="APTO",
            location_id=self.location.pk,document="CTL-RECEPCION")
        result=self.evaluate(calibration)
        self.assertEqual(result["level"],"VERDE")
        self.assertFalse(ReplenishmentAlert.objects.get().active)
        self.assertEqual(Decimal(result["measurement"]["position"]),205)
        self.assertEqual(Movement.objects.get(purchase_line=line).quantity,158)

    def test_closed_need_cannot_convert_stale_recommendation(self):
        calibration=self.calibrate()
        self.move("SALIDA",13)
        recommendation=self.evaluate(calibration)["recommendation"]
        self.move("ENTRADA",10)
        with self.assertRaisesMessage(ControlError,"cambió"):
            self.convert(recommendation)
        self.assertFalse(PurchaseOrder.objects.exists())

    def test_cancelled_purchase_stops_supply_and_allows_new_recommendation(self):
        calibration=self.calibrate()
        self.move("SALIDA",13)
        recommendation=self.evaluate(calibration)["recommendation"]
        order=self.convert(recommendation)
        approve_purchase_order(order=order,user=self.chief)
        self.assertIsNone(self.evaluate(calibration)["recommendation"])
        cancel_purchase_order(order=order,reason="Compra sintética retirada")
        result=self.evaluate(calibration)
        self.assertIsNotNone(result["recommendation"])
        self.assertNotEqual(result["recommendation"].pk,recommendation.pk)
        self.assertEqual(Decimal(result["measurement"]["on_order"]),0)

    def test_expiration_and_quality_measured_without_stock_movement(self):
        self.lot.expires_on=timezone.localdate()+timedelta(days=1)
        self.lot.save(update_fields=["expires_on"])
        self.lot2.quality="CUARENTENA"
        self.lot2.save(update_fields=["quality"])
        before=Movement.objects.count()
        now=measure_inventory(product_id=self.product.pk,warehouse_id=self.warehouse.pk)
        tomorrow=measure_inventory(product_id=self.product.pk,warehouse_id=self.warehouse.pk,as_of=self.lot.expires_on)
        self.assertEqual((Decimal(now["available"]),Decimal(tomorrow["available"])),(30,0))
        self.assertEqual(Decimal(tomorrow["unusable"]),60)
        self.assertEqual(Movement.objects.count(),before)

    def test_permissions_and_simulation_do_not_change_stock_or_purchase_orders(self):
        with self.assertRaises(ControlError): self.calibrate(user=self.worker)
        calibration=self.calibrate()
        self.evaluate(calibration,user=self.reader)
        before=list(Balance.objects.order_by("pk").values_list("quantity","reserved"))
        args=dict(key=uuid4(),user=self.reader,calibration_id=calibration.pk,days=30,initial_stock="20",seed=42)
        scenario=save_simulation(**args)
        self.assertEqual(save_simulation(**args).pk,scenario.pk)
        with self.assertRaises(ControlError): save_simulation(**{**args,"seed":43})
        with self.assertRaises(ControlError): save_simulation(**{**args,"key":uuid4(),"user":self.worker})
        self.assertEqual(list(Balance.objects.order_by("pk").values_list("quantity","reserved")),before)
        self.assertFalse(PurchaseOrder.objects.exists())
        self.assertEqual(Movement.objects.count(),2)

    def test_concurrent_evaluations_keep_one_current_alert_and_recommendation(self):
        calibration=self.calibrate()
        self.move("SALIDA",13)
        barrier=threading.Barrier(2)
        def evaluate_once(_):
            try:
                barrier.wait(timeout=15)
                return self.evaluate(calibration)["recommendation"].pk
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as executor:
            ids=list(executor.map(evaluate_once,[1,2]))
        self.assertEqual(ids[0],ids[1])
        self.assertEqual(ReplenishmentAlert.objects.count(),1)
        self.assertEqual(ReplenishmentRecommendation.objects.count(),1)
        self.assertEqual(ControlEvaluation.objects.count(),1)

    def test_calibration_view_preserves_errors_requires_review_and_renders_policy(self):
        self.client.force_login(self.chief)
        data={**EXAMPLE,"warehouse":self.warehouse.pk,"key":str(uuid4()),"product":self.product.pk,
              "source_notes":"Fuente de prueba estimada conservada","holding_cost":"0"}
        response=self.client.post("/control/calibrar/",data)
        self.assertEqual(response.status_code,200)
        self.assertContains(response,"Fuente de prueba estimada conservada")
        data["holding_cost"]="4"
        response=self.client.post("/control/calibrar/",data)
        self.assertTrue(response.context["preview"])
        self.assertEqual(self.product.replenishmentpolicy_set.count(),0)
        data["confirm"]="yes"
        response=self.client.post("/control/calibrar/",data)
        self.assertEqual(response.status_code,302)
        response=self.client.get(response.url)
        self.assertContains(response,"Calibración v1")
        self.assertContains(response,"Parámetros estimados")
        self.assertEqual(response.context["level"],"VERDE")

    def test_dashboard_permissions_foreign_calibration_and_empty_search(self):
        calibration=self.calibrate()
        other=self.calibrate(warehouse_id=self.other.pk)
        self.client.force_login(self.worker)
        self.assertEqual(self.client.get("/control/").status_code,200)
        self.assertEqual(self.client.post("/control/calibrar/",{}).status_code,403)
        self.assertEqual(self.client.get(f"/control/politicas/{calibration.policy_id}/simular/").status_code,403)
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(f"/control/politicas/{other.policy_id}/?warehouse={self.warehouse.pk}").status_code,404)
        self.assertContains(self.client.get("/control/?q=noexiste"),"No hay productos para estos filtros")
        response=self.client.post(f"/control/politicas/{calibration.policy_id}/simular/",{
            "warehouse":self.warehouse.pk,"key":str(uuid4()),"calibration":other.pk,
            "days":30,"initial_stock":"20","seed":42,"confirm":"yes"})
        self.assertEqual(response.status_code,200)
        self.assertTrue(response.context["form"].errors)

    def test_order_and_simulation_views_keep_trace_and_saved_results(self):
        calibration=self.calibrate()
        self.move("SALIDA",13)
        recommendation=self.evaluate(calibration)["recommendation"]
        self.client.force_login(self.chief)
        response=self.client.post(f"/control/recomendaciones/{recommendation.pk}/comprar/",{
            "warehouse":self.warehouse.pk,"supplier":self.supplier.pk,"unit_cost":"10","confirm":"yes"})
        self.assertEqual(response.status_code,302)
        self.assertContains(self.client.get(response.url),"Ver política y medición")
        response=self.client.post(f"/control/politicas/{calibration.policy_id}/simular/",{
            "warehouse":self.warehouse.pk,"key":str(uuid4()),"calibration":calibration.pk,"days":30,
            "initial_stock":"20","seed":42,"confirm":"yes"})
        self.assertEqual(response.status_code,302)
        result=self.client.get(response.url)
        self.assertContains(result,"Comparación de políticas")
        self.assertContains(result,'id="simulation-data"')
        self.assertEqual(result.context["scenario"].results["policies"]["sQ"]["summary"]["total_demand"],
                         result.context["scenario"].results["policies"]["sS"]["summary"]["total_demand"])

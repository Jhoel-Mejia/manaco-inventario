"""I4-B sobre Oracle TEST: balance, cierre, congelación y concurrencia."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
import threading
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from .completions import declare_production, receive_production, return_production
from .control import measure_inventory
from .dispositions import register_disposition, review_scrap
from .models import (Assignment, Balance, Location, Lot, Movement, Operation, Product,
                     ProductionCompletion, ProductionConsumption, Reservation, Valuation, Warehouse, WorkOrder)
from .production import (ProductionError, activate_bom, add_bom_line, authorize_work_order,
    create_bom, create_work_order, deliver_material, reserve_material)
from .services import InventoryError, register_movement


@override_settings(ALLOWED_HOSTS=["testserver"])
class CompletionAcceptanceTests(TransactionTestCase):
    def setUp(self):
        self.warehouse = Warehouse.objects.create(code="CLOSE-CBA", name="Cierre QA", city="Cochabamba")
        self.other = Warehouse.objects.create(code="CLOSE-SCZ", name="Otro QA", city="Santa Cruz")
        self.location = Location.objects.create(warehouse=self.warehouse, code="CLOSE-01")
        self.other_location = Location.objects.create(warehouse=self.other, code="CLOSE-01")
        self.product = Product.objects.create(sku="CLOSE-MAT", name="Material QA", family="QA", unit="UNIDAD", quantity_step=1)
        self.finished = Product.objects.create(sku="CLOSE-FIN", name="Fabricado QA", family="QA", unit="PAR", quantity_step=1, manufacturable=True)
        self.lot = Lot.objects.create(product=self.product, code="CLOSE-LOT")
        for name, role in [("worker", "BODEGUERO"), ("supervisor", "SUPERVISOR"), ("chief", "JEFE"), ("manager", "GERENTE")]:
            user = get_user_model().objects.create_user(username="close-"+name)
            setattr(self, name, user)
            Assignment.objects.create(user=user, warehouse=self.warehouse, role=role)
        register_movement(key=uuid4(), user_id=self.worker.pk, warehouse_id=self.warehouse.pk,
            lot_id=self.lot.pk, location_id=self.location.pk, kind="ENTRADA", quantity=100, unit_cost=10, document="CLOSE-APERTURA")
        self.bom = create_bom(product=self.finished, user=self.chief)
        add_bom_line(bom=self.bom, component=self.product, quantity=2)
        activate_bom(bom=self.bom)
        self.order, self.reservation, self.delivery = self.executing_order(15, 30, 30)

    def executing_order(self, quantity, reserved, delivered):
        order = create_work_order(warehouse=self.warehouse, product=self.finished, quantity=quantity, user=self.supervisor)
        authorize_work_order(order=order, user=self.chief)
        reservation = reserve_material(key=uuid4(), user_id=self.worker.pk, warehouse_id=self.warehouse.pk,
            order_id=order.pk, material_id=order.materials.get().pk, lot_id=self.lot.pk,
            location_id=self.location.pk, quantity=reserved)
        movement = deliver_material(key=uuid4(), user_id=self.worker.pk, warehouse_id=self.warehouse.pk,
            order_id=order.pk, reservation_id=reservation.pk, quantity=delivered, document="CLOSE-ENTREGA")
        return order, reservation, movement

    def declare(self, **overrides):
        data = dict(key=uuid4(), user_id=self.supervisor.pk, warehouse_id=self.warehouse.pk,
            order_id=self.order.pk, quantity=15, document="DECLARACION", reason="",
            consumption_confirmed=True)
        data.update(overrides)
        return declare_production(**data)

    def receive(self, completion, **overrides):
        data = dict(key=uuid4(), user_id=self.worker.pk, warehouse_id=self.warehouse.pk,
            completion_id=completion.pk, lot_code="CLOSE-NUEVO", location_id=self.location.pk,
            document="RECEPCION", inspection_note="Inspeccionado apto", inspected=True)
        data.update(overrides)
        return receive_production(**data)

    def reject(self, completion, reason="Corregir declaración", **overrides):
        data = dict(user_id=self.worker.pk, warehouse_id=self.warehouse.pk,
            completion_id=completion.pk, reason=reason)
        data.update(overrides)
        return return_production(**data)

    def disposition(self, quantity, kind="DEVOLUCION"):
        return register_disposition(key=uuid4(), user_id=self.worker.pk if kind=="DEVOLUCION" else self.supervisor.pk,
            warehouse_id=self.warehouse.pk, delivery_id=self.delivery.pk, kind=kind, quantity=quantity,
            location_id=self.location.pk if kind=="DEVOLUCION" else None, document="CLOSE-DISP",
            note="Resultado de inspección / justificación QA")

    def test_value_300_50_30_220_and_finished_cpp(self):
        self.disposition(5)
        scrap = self.disposition(3, "MERMA")
        review_scrap(user_id=self.chief.pk, warehouse_id=self.warehouse.pk, disposition_id=scrap.pk, decision="APROBADA")
        old_lot = Lot.objects.create(product=self.finished, code="CLOSE-PREVIO")
        register_movement(key=uuid4(), user_id=self.worker.pk, warehouse_id=self.warehouse.pk,
            lot_id=old_lot.pk, location_id=self.location.pk, kind="ENTRADA", quantity=20, unit_cost=5, document="TERMINADO-PREVIO")
        completion = self.declare(quantity=10, reason="Menor producción; sobrante útil y merma documentados")
        self.assertEqual((completion.delivered_value, completion.returned_value, completion.scrap_value, completion.consumed_value),
            (300, 50, 30, 220))
        line = completion.consumptions.get()
        self.assertEqual((line.returned_quantity, line.scrap_quantity, line.consumed_quantity), (5, 3, 22))
        result = self.receive(completion)
        self.assertEqual(result.status, "RECIBIDA")
        self.assertEqual((result.movement.quantity, result.movement.total_cost, result.movement.unit_cost), (10, 220, 22))
        value = Valuation.objects.get(product=self.finished)
        self.assertEqual((value.quantity, value.total_value), (30, 320))
        self.assertEqual(Balance.objects.get(lot=self.lot).quantity, 75)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "CERRADA")
        self.assertEqual(self.order.materials.get().delivered_quantity, 30)

    def test_declaration_replay_freezes_materials_and_altered_key_is_rejected(self):
        key = uuid4()
        completion = self.declare(key=key)
        self.assertEqual(self.declare(key=key).pk, completion.pk)
        with self.assertRaisesMessage(InventoryError, "datos diferentes"):
            self.declare(key=key, document="OTRO")
        with self.assertRaisesMessage(InventoryError, "ejecución"):
            self.disposition(1)
        with self.assertRaises(ProductionError):
            deliver_material(key=uuid4(), user_id=self.worker.pk, warehouse_id=self.warehouse.pk,
                order_id=self.order.pk, reservation_id=self.reservation.pk, quantity=1, document="NO")
        self.assertEqual(ProductionCompletion.objects.count(), 1)
        self.assertEqual(Movement.objects.count(), 2)

    def test_return_preserves_history_and_replay_does_not_unfreeze_new_attempt(self):
        original = self.declare()
        self.reject(original)
        self.disposition(1)
        revised = self.declare(reason="Se recuperó un sobrante útil")
        self.assertEqual(self.reject(original).pk, original.pk)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "PENDIENTE_CIERRE")
        self.assertEqual(original.consumptions.get().consumed_quantity, 30)
        self.assertEqual(revised.consumptions.get().consumed_quantity, 29)
        with self.assertRaisesMessage(InventoryError, "pendiente"):
            self.receive(original)
        self.assertEqual(self.receive(revised).movement.total_cost, 290)

    def test_pending_scrap_blocks_and_rejected_act_does_not_reduce_value(self):
        scrap = self.disposition(2, "MERMA")
        with self.assertRaisesMessage(InventoryError, "actas de merma pendientes"):
            self.declare()
        self.assertFalse(ProductionCompletion.objects.exists())
        review_scrap(user_id=self.chief.pk, warehouse_id=self.warehouse.pk, disposition_id=scrap.pk,
            decision="RECHAZADA", reason="Recuperable, no fue merma")
        self.assertEqual(self.declare().consumed_value, 300)

    def test_invalid_declaration_and_missing_consumption_have_no_side_effect(self):
        for override in [dict(quantity=0), dict(quantity=16), dict(quantity="1.5"), dict(quantity="NaN"),
                         dict(quantity=10), dict(consumption_confirmed=False), dict(document=""), dict(key="invalida")]:
            with self.subTest(override=override), self.assertRaises(InventoryError):
                self.declare(**override)
        self.assertFalse(ProductionCompletion.objects.exists())
        self.disposition(30)
        with self.assertRaisesMessage(InventoryError, "consumo real"):
            self.declare()
        self.assertFalse(ProductionConsumption.objects.exists())

    def test_roles_warehouse_and_inactive_user_checked_in_package(self):
        for actor in [self.worker, self.chief, self.manager]:
            with self.subTest(actor=actor.pk), self.assertRaisesMessage(InventoryError, "permiso"):
                self.declare(user_id=actor.pk)
        with self.assertRaisesMessage(InventoryError, "almacén"):
            self.declare(warehouse_id=self.other.pk)
        completion = self.declare()
        for actor in [self.supervisor, self.chief, self.manager]:
            with self.subTest(actor=actor.pk), self.assertRaisesMessage(InventoryError, "permiso"):
                self.receive(completion, user_id=actor.pk)
        self.worker.is_active = False
        self.worker.save(update_fields=["is_active"])
        with self.assertRaisesMessage(InventoryError, "permiso"):
            self.reject(completion)

    def test_residual_reservations_released_once_and_position_tracks_pending_close(self):
        order, reservation, delivery = self.executing_order(10, 20, 8)
        before = measure_inventory(product_id=self.product.pk, warehouse_id=self.warehouse.pk)
        self.assertEqual(Decimal(before["work_committed"]), 12)
        completion = self.declare(order_id=order.pk, quantity=4, reason="Cierre menor y requerimiento residual justificado")
        pending = measure_inventory(product_id=self.product.pk, warehouse_id=self.warehouse.pk)
        self.assertEqual(pending["position"], before["position"])
        self.assertEqual(Decimal(pending["work_committed"]), 12)
        key = uuid4()
        received = self.receive(completion, key=key)
        self.assertEqual(self.receive(completion, key=key).pk, received.pk)
        reservation.refresh_from_db()
        self.assertEqual(reservation.released_quantity, 12)
        self.assertEqual(order.materials.get().reserved_quantity, 0)
        balance = Balance.objects.get(lot=self.lot)
        self.assertEqual((balance.quantity, balance.reserved), (62, 0))
        after = measure_inventory(product_id=self.product.pk, warehouse_id=self.warehouse.pk)
        self.assertEqual(Decimal(after["work_committed"]), 0)
        self.assertEqual(Decimal(after["position"]), 62)

    def test_exact_value_with_periodic_output_unit_cost(self):
        register_movement(key=uuid4(), user_id=self.worker.pk, warehouse_id=self.warehouse.pk,
            lot_id=self.lot.pk, location_id=self.location.pk, kind="SALIDA", quantity=70, document="VACIA-QA")
        for cost in [".333333", ".333333", ".333334"]:
            register_movement(key=uuid4(), user_id=self.worker.pk, warehouse_id=self.warehouse.pk,
                lot_id=self.lot.pk, location_id=self.location.pk, kind="ENTRADA", quantity=1, unit_cost=cost, document="CPP-PERIODICO")
        order, _, _ = self.executing_order(3, 3, 3)
        completion = self.declare(order_id=order.pk, quantity=3, reason="Consumo real distinto del nominal")
        received = self.receive(completion)
        self.assertEqual(received.movement.total_cost, 1)
        self.assertEqual(received.movement.unit_cost, Decimal(".333333"))
        self.assertEqual(Valuation.objects.get(product=self.finished).total_value, 1)

    def test_inspection_location_lot_and_expiry_are_validated(self):
        completion = self.declare()
        for override in [dict(inspected=False), dict(inspection_note=""), dict(document=""),
                         dict(location_id=self.other_location.pk), dict(lot_code=""),
                         dict(expires_on=timezone.localdate()-timedelta(days=1))]:
            with self.subTest(override=override), self.assertRaises(InventoryError):
                self.receive(completion, **override)
        Product.objects.filter(pk=self.finished.pk).update(perishable=True)
        with self.assertRaisesMessage(InventoryError, "vencimiento"):
            self.receive(completion)
        self.assertFalse(Lot.objects.filter(product=self.finished).exists())
        self.assertEqual(ProductionCompletion.objects.get(pk=completion.pk).status, "PENDIENTE")

    def test_failure_after_reserve_release_rolls_back_lot_stock_and_metadata(self):
        order, reservation, _ = self.executing_order(10, 20, 8)
        completion = self.declare(order_id=order.pk, quantity=4, reason="Producción menor")
        Lot.objects.create(product=self.finished, code="DUPLICADO")
        with self.assertRaisesMessage(InventoryError, "lote ya existe"):
            self.receive(completion, lot_code="DUPLICADO")
        reservation.refresh_from_db()
        self.assertEqual(reservation.released_quantity, 0)
        self.assertEqual(Balance.objects.get(lot=self.lot).reserved, 12)
        key = uuid4()
        with patch("inventory.completions.ProductionCompletion.objects.get", side_effect=RuntimeError("Fallo posterior")):
            with self.assertRaises(RuntimeError):
                self.receive(completion, key=key)
        self.assertFalse(Operation.objects.filter(key=str(key)).exists())
        self.assertFalse(Lot.objects.filter(product=self.finished, code="CLOSE-NUEVO").exists())
        self.assertEqual(Balance.objects.get(lot=self.lot).reserved, 12)
        self.assertEqual(WorkOrder.objects.get(pk=order.pk).status, "PENDIENTE_CIERRE")

    def test_concurrent_receipt_replay_is_one_entry(self):
        completion = self.declare()
        key, barrier = uuid4(), threading.Barrier(2)
        def attempt(_):
            try:
                barrier.wait(timeout=15)
                return self.receive(completion, key=key).pk
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as executor:
            ids = list(executor.map(attempt, [1, 2]))
        self.assertEqual(ids[0], ids[1])
        self.assertEqual(Movement.objects.filter(lot__product=self.finished).count(), 1)
        self.assertEqual(Valuation.objects.get(product=self.finished).quantity, 15)

    def test_concurrent_declarations_cannot_freeze_two_attempts(self):
        barrier = threading.Barrier(2)
        def attempt(_):
            try:
                barrier.wait(timeout=15)
                self.declare()
                return "ok"
            except InventoryError:
                return "rejected"
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(attempt, [1, 2]))
        self.assertCountEqual(outcomes, ["ok", "rejected"])
        self.assertEqual(ProductionCompletion.objects.count(), 1)

    def test_receive_and_return_race_has_one_terminal_result(self):
        completion, barrier = self.declare(), threading.Barrier(2)
        def attempt(action):
            try:
                barrier.wait(timeout=15)
                return (self.receive(completion) if action=="receive" else self.reject(completion)).status
            except InventoryError:
                return "rejected"
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(attempt, ["receive", "return"]))
        self.assertEqual(outcomes.count("rejected"), 1)
        result = ProductionCompletion.objects.get(pk=completion.pk)
        self.assertIn(result.status, ["RECIBIDA", "DEVUELTA"])
        self.assertEqual(Movement.objects.filter(lot__product=self.finished).count(), 1 if result.status=="RECIBIDA" else 0)

    def test_ui_declare_receive_errors_and_replay(self):
        self.client.force_login(self.supervisor)
        url = f"/produccion/ot/{self.order.pk}/declarar/"
        values = dict(key=str(uuid4()), quantity="10", document="UI-DECL", reason="", consumption_confirmed="on")
        response = self.client.post(url, values)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(ProductionCompletion.objects.exists())
        values["confirm"] = "yes"
        response = self.client.post(url, values)
        self.assertEqual(response.context["form"]["document"].value(), "UI-DECL")
        self.assertIn("Justifique", str(response.context["form"].non_field_errors()))
        values["reason"] = "Menor producción de demostración"
        response = self.client.post(url, values)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.post(url, values).url, response.url)
        detail = response.url
        self.assertEqual(self.client.post(detail, {"action": "receive"}).status_code, 403)
        self.client.force_login(self.worker)
        values = dict(action="receive", key=str(uuid4()), lot_code="UI-CLOSE", location=self.location.pk,
            document="UI-REC", inspection_note="Inspección apta", inspected="on", confirm="yes")
        response = self.client.post(detail, values)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.post(detail, values).url, response.url)
        self.assertEqual(WorkOrder.objects.get(pk=self.order.pk).status, "CERRADA")
        self.assertEqual(self.client.get(detail+f"?warehouse={self.other.pk}").status_code, 404)

    def test_ui_return_requires_bodega_reason_and_preserves_snapshot(self):
        completion = self.declare()
        url = f"/produccion/declaraciones/{completion.pk}/"
        self.client.force_login(self.worker)
        response = self.client.post(url, {"action": "return", "return-reason": "", "confirm": "yes"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("reason", response.context["return_form"].errors)
        response = self.client.post(url, {"action": "return", "return-reason": "Corregir inspección", "confirm": "yes"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(WorkOrder.objects.get(pk=self.order.pk).status, "EN_EJECUCION")
        self.assertEqual(completion.consumptions.get().consumed_value, 300)

    def test_later_input_cpp_does_not_reprice_historical_consumption(self):
        register_movement(key=uuid4(), user_id=self.worker.pk, warehouse_id=self.warehouse.pk,
            lot_id=self.lot.pk, location_id=self.location.pk, kind="ENTRADA", quantity=70,
            unit_cost=30, document="CPP-POSTERIOR")
        material_value = Valuation.objects.get(product=self.product)
        self.assertEqual(material_value.total_value / material_value.quantity, 20)
        completion = self.declare()
        self.assertEqual(completion.consumed_value, 300)
        self.assertEqual(self.receive(completion).movement.total_cost, 300)

    def test_python_failure_after_declaration_unfreezes_everything(self):
        key = uuid4()
        with patch("inventory.completions.ProductionCompletion.objects.get", side_effect=RuntimeError("Fallo posterior")):
            with self.assertRaises(RuntimeError):
                self.declare(key=key)
        self.assertFalse(ProductionCompletion.objects.filter(key=str(key)).exists())
        self.assertFalse(ProductionConsumption.objects.exists())
        self.assertEqual(WorkOrder.objects.get(pk=self.order.pk).status, "EN_EJECUCION")
        self.assertEqual(self.declare(key=key).status, "PENDIENTE")

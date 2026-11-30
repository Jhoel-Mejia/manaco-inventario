"""Contrato I4-A: Oracle real en MANACO_TEST; sin escrituras operativas."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
import threading
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import connections, transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from .dispositions import deliveries_with_dispositions, register_disposition, review_scrap
from .models import (Assignment, Balance, Location, Lot, MaterialDisposition, Movement,
                     Operation, Product, Valuation, Warehouse, WorkOrder)
from .production import (activate_bom, add_bom_line, authorize_work_order, create_bom,
                         create_work_order, deliver_material, reserve_material)
from .services import InventoryError, register_movement


@override_settings(ALLOWED_HOSTS=["testserver"])
class DispositionAcceptanceTests(TransactionTestCase):
    def setUp(self):
        self.warehouse = Warehouse.objects.create(code="DIS-CBA", name="Almacén QA", city="Cochabamba")
        self.other = Warehouse.objects.create(code="DIS-SCZ", name="Otro QA", city="Santa Cruz")
        self.location = Location.objects.create(warehouse=self.warehouse, code="DIS-01")
        self.other_location = Location.objects.create(warehouse=self.other, code="DIS-01")
        self.product = Product.objects.create(sku="DIS-MAT", name="Material QA", family="QA", unit="UNIDAD", quantity_step=1)
        self.finished = Product.objects.create(sku="DIS-PT", name="Terminado QA", family="QA", unit="PAR", quantity_step=1, manufacturable=True)
        self.lot = Lot.objects.create(product=self.product, code="DIS-LOT")
        for attr, role in [("worker", "BODEGUERO"), ("supervisor", "SUPERVISOR"), ("chief", "JEFE"), ("manager", "GERENTE")]:
            user = get_user_model().objects.create_user(username="disp-" + attr)
            setattr(self, attr, user)
            Assignment.objects.create(user=user, warehouse=self.warehouse, role=role)
        register_movement(key=uuid4(), user_id=self.worker.pk, warehouse_id=self.warehouse.pk,
            lot_id=self.lot.pk, location_id=self.location.pk, kind="ENTRADA", quantity="100", unit_cost="10", document="DIS-APERTURA")
        bom = create_bom(product=self.finished, user=self.chief)
        add_bom_line(bom=bom, component=self.product, quantity="2")
        activate_bom(bom=bom)
        self.order = create_work_order(warehouse=self.warehouse, product=self.finished, quantity="15", user=self.supervisor)
        authorize_work_order(order=self.order, user=self.chief)
        self.material = self.order.materials.get()
        reservation = reserve_material(key=uuid4(), user_id=self.worker.pk, warehouse_id=self.warehouse.pk,
            order_id=self.order.pk, material_id=self.material.pk, lot_id=self.lot.pk,
            location_id=self.location.pk, quantity="30")
        self.delivery = deliver_material(key=uuid4(), user_id=self.worker.pk, warehouse_id=self.warehouse.pk,
            order_id=self.order.pk, reservation_id=reservation.pk, quantity="30", document="DIS-ENTREGA")

    def register(self, quantity="5", kind="DEVOLUCION", **overrides):
        values = dict(key=uuid4(), user_id=self.worker.pk if kind == "DEVOLUCION" else self.supervisor.pk,
            warehouse_id=self.warehouse.pk, delivery_id=self.delivery.pk, kind=kind, quantity=quantity,
            location_id=self.location.pk if kind == "DEVOLUCION" else None,
            document="DIS-DOC", note="Inspección apta" if kind == "DEVOLUCION" else "Recorte no recuperable")
        values.update(overrides)
        return register_disposition(**values)

    def review(self, event, decision="APROBADA", **overrides):
        values = dict(user_id=self.chief.pk, warehouse_id=self.warehouse.pk,
            disposition_id=event.pk, decision=decision, reason="")
        values.update(overrides)
        return review_scrap(**values)

    def test_return_limit_replay_and_immutable_delivery(self):
        self.register("5")
        with self.assertRaisesMessage(InventoryError, "saldo justificable"):
            self.register("26")
        key = uuid4()
        event = self.register("10", key=key)
        self.assertEqual(self.register("10", key=key).pk, event.pk)
        with self.assertRaisesMessage(InventoryError, "datos diferentes"):
            self.register("11", key=key)
        self.assertEqual(Balance.objects.get(lot=self.lot).quantity, 85)
        summary = deliveries_with_dispositions(self.order).get()
        self.assertEqual((summary.returned, summary.justifiable), (15, 15))
        self.material.refresh_from_db()
        self.assertEqual(self.material.delivered_quantity, 30)
        self.assertEqual(Movement.objects.get(pk=self.delivery.pk).quantity, 30)

    def test_return_uses_historical_value_after_cpp_changes(self):
        register_movement(key=uuid4(), user_id=self.worker.pk, warehouse_id=self.warehouse.pk,
            lot_id=self.lot.pk, location_id=self.location.pk, kind="ENTRADA", quantity="70", unit_cost="30", document="CAMBIA-CPP")
        event = self.register("10")
        self.assertEqual(event.total_cost, Decimal("100"))
        self.assertEqual(event.movement.total_cost, Decimal("100"))
        self.assertEqual(event.movement.unit_cost, Decimal("10"))
        value = Valuation.objects.get(product=self.product)
        self.assertEqual((value.quantity, value.total_value), (150, 2900))

    def test_scrap_pending_approval_and_rejection_share_return_limit(self):
        key = uuid4()
        event = self.register("25", kind="MERMA", key=key)
        self.assertEqual(self.register("25", kind="MERMA", key=key).pk, event.pk)
        self.assertEqual(event.status, "PENDIENTE")
        with self.assertRaisesMessage(InventoryError, "saldo justificable"):
            self.register("6")
        self.assertEqual(Movement.objects.count(), 2)
        self.assertEqual(Balance.objects.get(lot=self.lot).quantity, 70)
        self.assertEqual(self.review(event).status, "APROBADA")
        self.assertEqual(self.review(event).pk, event.pk)
        with self.assertRaisesMessage(InventoryError, "otra confirmación"):
            self.review(event, decision="RECHAZADA", reason="Cambiar resultado")
        self.register("5")
        summary = deliveries_with_dispositions(self.order).get()
        self.assertEqual((summary.scrapped, summary.scrap_pending, summary.justifiable), (25, 0, 0))
        self.assertEqual(Balance.objects.get(lot=self.lot).quantity, 75)

    def test_rejected_scrap_releases_quantity_and_value(self):
        event = self.register("30", kind="MERMA")
        with self.assertRaisesMessage(InventoryError, "motivo"):
            self.review(event, decision="RECHAZADA")
        self.review(event, decision="RECHAZADA", reason="Material recuperable")
        returned = self.register("30")
        self.assertEqual(returned.total_cost, self.delivery.total_cost)
        self.assertEqual(deliveries_with_dispositions(self.order).get().justifiable, 0)
        self.assertEqual(Balance.objects.get(lot=self.lot).quantity, 100)

    def test_last_allocation_takes_exact_residual_not_rounded_unit_cost(self):
        # Construir un CPP periódico mediante movimientos reales: tres unidades
        # valen exactamente uno. No alterar el Kardex para fabricar el caso.
        register_movement(key=uuid4(), user_id=self.worker.pk, warehouse_id=self.warehouse.pk,
            lot_id=self.lot.pk, location_id=self.location.pk, kind="SALIDA", quantity="70", document="VACIA-QA")
        for cost in ["0.333333", "0.333333", "0.333334"]:
            register_movement(key=uuid4(), user_id=self.worker.pk, warehouse_id=self.warehouse.pk,
                lot_id=self.lot.pk, location_id=self.location.pk, kind="ENTRADA", quantity="1",
                unit_cost=cost, document="CPP-PERIODICO-QA")
        order = create_work_order(warehouse=self.warehouse, product=self.finished, quantity="2", user=self.supervisor)
        authorize_work_order(order=order, user=self.chief)
        reservation = reserve_material(key=uuid4(), user_id=self.worker.pk, warehouse_id=self.warehouse.pk,
            order_id=order.pk, material_id=order.materials.get().pk, lot_id=self.lot.pk,
            location_id=self.location.pk, quantity="3")
        self.delivery = deliver_material(key=uuid4(), user_id=self.worker.pk, warehouse_id=self.warehouse.pk,
            order_id=order.pk, reservation_id=reservation.pk, quantity="3", document="CPP-PERIODICO-SALIDA")
        first = self.register("1")
        pending = self.register("1", kind="MERMA")
        last = self.register("1")
        self.assertEqual(first.total_cost, Decimal("0.333333"))
        self.assertEqual(last.total_cost, Decimal("0.333334"))
        self.assertEqual(first.total_cost + pending.total_cost + last.total_cost, Decimal("1"))
        self.review(pending, decision="RECHAZADA", reason="Recuperado")
        replacement = self.register("1")
        self.assertEqual(replacement.total_cost, pending.total_cost)

    def test_invalid_quantity_reference_and_document_are_atomic(self):
        for quantity in ["0", "-1", "1.5", "10000000000", "NaN"]:
            with self.subTest(quantity=quantity), self.assertRaises(InventoryError):
                self.register(quantity)
        for override in [dict(document=""), dict(note=""), dict(document="x" * 61),
                         dict(note="x" * 241), dict(delivery_id=Movement.objects.filter(kind="ENTRADA").get().pk),
                         dict(location_id=self.other_location.pk), dict(warehouse_id=self.other.pk)]:
            with self.subTest(override=override), self.assertRaises(InventoryError):
                self.register(**override)
        self.assertFalse(MaterialDisposition.objects.exists())
        self.assertEqual(Movement.objects.count(), 2)

    def test_lot_quality_expiry_and_closed_order_rejected(self):
        Lot.objects.filter(pk=self.lot.pk).update(quality="CUARENTENA")
        with self.assertRaisesMessage(InventoryError, "calidad"):
            self.register()
        Lot.objects.filter(pk=self.lot.pk).update(quality="APTO", expires_on=timezone.localdate()-timedelta(days=1))
        with self.assertRaisesMessage(InventoryError, "vencido"):
            self.register()
        Lot.objects.filter(pk=self.lot.pk).update(expires_on=None)
        for status in ["CERRADA", "CANCELADA", "BORRADOR"]:
            WorkOrder.objects.filter(pk=self.order.pk).update(status=status)
            with self.assertRaisesMessage(InventoryError, "ejecución"):
                self.register()
        self.assertFalse(MaterialDisposition.objects.exists())

    def test_database_permissions_cannot_be_bypassed_by_service_calls(self):
        for user in [self.supervisor, self.chief, self.manager]:
            with self.subTest(role=user.username), self.assertRaisesMessage(InventoryError, "permiso"):
                self.register(user_id=user.pk)
        with self.assertRaisesMessage(InventoryError, "permiso"):
            self.register(kind="MERMA", user_id=self.worker.pk)
        event = self.register(kind="MERMA")
        for user in [self.worker, self.supervisor, self.manager]:
            with self.subTest(review=user.username), self.assertRaisesMessage(InventoryError, "permiso"):
                self.review(event, user_id=user.pk)
        self.worker.is_active = False
        self.worker.save(update_fields=["is_active"])
        with self.assertRaisesMessage(InventoryError, "permiso"):
            self.register()

    def test_transaction_failure_after_package_rolls_back_all_writes(self):
        key = uuid4()
        with patch("inventory.dispositions.MaterialDisposition.objects.get", side_effect=RuntimeError("Fallo posterior")):
            with self.assertRaises(RuntimeError):
                self.register(key=key)
        self.assertFalse(MaterialDisposition.objects.filter(key=key).exists())
        self.assertFalse(Operation.objects.filter(key=key).exists())
        self.assertEqual(Balance.objects.get(lot=self.lot).quantity, 70)
        event = self.register(kind="MERMA")
        with transaction.atomic():
            self.review(event)
            transaction.set_rollback(True)
        event.refresh_from_db()
        self.assertEqual(event.status, "PENDIENTE")

    def test_concurrent_return_and_scrap_cannot_overallocate(self):
        barrier = threading.Barrier(2)
        def attempt(kind):
            try:
                barrier.wait(timeout=15)
                self.register("20", kind=kind)
                return "confirmed"
            except InventoryError:
                return "rejected"
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(attempt, ["DEVOLUCION", "MERMA"]))
        self.assertCountEqual(outcomes, ["confirmed", "rejected"])
        self.assertEqual(MaterialDisposition.objects.count(), 1)
        self.assertEqual(deliveries_with_dispositions(self.order).get().justifiable, 10)

    def test_concurrent_identical_return_replays_one_entry(self):
        barrier, key = threading.Barrier(2), uuid4()
        def attempt(_):
            try:
                barrier.wait(timeout=15)
                return self.register("30", key=key).pk
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as executor:
            ids = list(executor.map(attempt, [1, 2]))
        self.assertEqual(ids[0], ids[1])
        self.assertEqual(Movement.objects.count(), 3)
        self.assertEqual(Balance.objects.get(lot=self.lot).quantity, 100)

    def test_ui_preview_error_replay_and_warehouse_permissions(self):
        url = f"/produccion/entregas/{self.delivery.pk}/devolver/"
        self.client.force_login(self.worker)
        self.assertContains(self.client.get(f"/produccion/ot/{self.order.pk}/"), "Devoluciones y mermas")
        data = dict(warehouse=self.warehouse.pk, key=str(uuid4()), quantity="31", location=self.location.pk,
            document="UI-RETORNO", note="Material inspeccionado")
        response = self.client.post(url, data)
        self.assertContains(response, "Confirmar devolución")
        self.assertFalse(MaterialDisposition.objects.exists())
        data["confirm"] = "yes"
        self.assertContains(self.client.post(url, data), "saldo justificable", count=1)
        response = self.client.post(url, data)
        self.assertEqual(response.context["form"]["document"].value(), "UI-RETORNO")
        data["quantity"] = "30"
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.post(url, data).url, response.url)
        self.assertContains(self.client.get(response.url), "Valor histórico")
        self.assertEqual(self.client.get(url+f"?warehouse={self.other.pk}").status_code, 404)
        for user in [self.supervisor, self.chief, self.manager]:
            self.client.force_login(user)
            self.assertEqual(self.client.post(url, data).status_code, 403)

    def test_ui_scrap_review_and_disposition_history(self):
        self.client.force_login(self.supervisor)
        response = self.client.post(f"/produccion/entregas/{self.delivery.pk}/merma/", dict(
            warehouse=self.warehouse.pk, key=str(uuid4()), quantity="5", document="UI-MERMA",
            note="Recorte no recuperable", confirm="yes"))
        self.assertEqual(response.status_code, 302)
        url = response.url
        self.assertEqual(self.client.post(url, {"decision": "APROBADA"}).status_code, 403)
        self.client.force_login(self.chief)
        data = {"decision": "RECHAZADA", "reason": ""}
        self.assertContains(self.client.post(url, data), "por qué rechaza")
        data.update(reason="Material recuperable", confirm="yes")
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertContains(self.client.get(url), "Rechazada")
        self.assertContains(self.client.get(f"/produccion/entregas/{self.delivery.pk}/"), "Aún justificable")

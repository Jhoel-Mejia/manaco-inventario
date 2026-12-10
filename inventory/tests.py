"""Aceptación técnica de I1/I1.1, I1b-A e I1b-B, siempre contra Oracle y MANACO_TEST."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
import json
import os
import threading
from unittest.mock import patch
from uuid import uuid4

import oracledb
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection, connections, DatabaseError
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from .models import (Assignment, Balance, Location, Lot, Movement, Product,
                     PurchaseOrder, PurchaseOrderLine, Supplier, Valuation, Warehouse)
from .purchasing import (PurchaseError, approve_purchase_order, cancel_purchase_order,
                         receive_purchase_line)
from .services import InventoryError, register_movement


@override_settings(ALLOWED_HOSTS=["testserver"])
class InventoryAcceptanceTests(TransactionTestCase):
    def setUp(self):
        self.warehouse = Warehouse.objects.create(code="TEST-CBA", name="Pruebas CBA", city="Cochabamba")
        self.other = Warehouse.objects.create(code="TEST-SCZ", name="Pruebas SCZ", city="Santa Cruz")
        self.location = Location.objects.create(warehouse=self.warehouse, code="A-01-01")
        self.other_location = Location.objects.create(warehouse=self.other, code="A-01-01")
        self.product = Product.objects.create(sku="TEST-PAR", name="Par de prueba", family="Calzado", unit="PAR", quantity_step=1)
        self.lot = Lot.objects.create(product=self.product, code="TEST-LOT")
        self.user = get_user_model().objects.create_user(username="operador", password="Prueba-local-2026")
        Assignment.objects.create(user=self.user, warehouse=self.warehouse, role="BODEGUERO")

    def movement(self, kind="ENTRADA", quantity="100", cost="10", **overrides):
        values = dict(key=uuid4(), user_id=self.user.id, warehouse_id=self.warehouse.id,
                      lot_id=self.lot.id, location_id=self.location.id, kind=kind,
                      quantity=quantity, unit_cost=cost, document="DOC-PRUEBA")
        values.update(overrides)
        return register_movement(**values)

    def test_packages_compile_and_function_executes(self):
        with connection.cursor() as cur:
            cur.execute("select count(*) from user_errors where type in ('PACKAGE','PACKAGE BODY')")
            self.assertEqual(cur.fetchone()[0], 0)
            cur.execute("select PKG_INVENTARIO.disponible(%s,%s) from dual", [self.lot.id, self.location.id])
            self.assertEqual(cur.fetchone()[0], 0)

    def test_entry_exit_and_ledger_reconcile(self):
        entry = self.movement()
        out = self.movement(kind="SALIDA", quantity="30")
        self.assertEqual(entry.next_qty, Decimal("100"))
        self.assertEqual(out.previous_qty, Decimal("100"))
        self.assertEqual(out.next_qty, Decimal("70"))
        self.assertEqual(Balance.objects.get().quantity, Decimal("70"))
        self.assertEqual(Valuation.objects.get().quantity, Decimal("70"))
        self.assertEqual(Movement.objects.count(), 2)

    def test_excess_exit_has_no_side_effect(self):
        self.movement(quantity="100")
        with self.assertRaisesMessage(InventoryError, "insuficiente"):
            self.movement(kind="SALIDA", quantity="101")
        self.assertEqual(Balance.objects.get().quantity, Decimal("100"))
        self.assertEqual(Movement.objects.count(), 1)

    def test_negative_and_fractional_pairs_rejected(self):
        with self.assertRaises(InventoryError):
            self.movement(quantity="0")
        with self.assertRaises(InventoryError):
            self.movement(quantity="-1")
        with self.assertRaises(InventoryError):
            self.movement(quantity="1.5")
        self.assertFalse(Balance.objects.exists())

    def test_reserves_are_not_available_for_exit(self):
        self.movement(quantity="100")
        balance = Balance.objects.get()
        Balance.objects.filter(pk=balance.pk).update(reserved=Decimal("100"))
        with self.assertRaisesMessage(InventoryError, "insuficiente"):
            self.movement(kind="SALIDA", quantity="1")

    def test_blocked_and_expired_lots_rejected(self):
        self.movement(quantity="100")
        Lot.objects.filter(pk=self.lot.pk).update(quality="CUARENTENA")
        with self.assertRaisesMessage(InventoryError, "bloqueado"):
            self.movement(kind="SALIDA", quantity="1")
        Lot.objects.filter(pk=self.lot.pk).update(quality="APTO", expires_on=timezone.localdate() - timedelta(days=1))
        with self.assertRaisesMessage(InventoryError, "bloqueado"):
            self.movement(kind="SALIDA", quantity="1")

    def test_perishable_lot_requires_expiration(self):
        Product.objects.filter(pk=self.product.pk).update(perishable=True)
        Lot.objects.filter(pk=self.lot.pk).update(expires_on=None)
        with self.assertRaisesMessage(InventoryError, "vencimiento"):
            self.movement()

    def test_wrong_location_warehouse_is_rejected(self):
        with self.assertRaisesMessage(InventoryError, "almacén"):
            self.movement(location_id=self.other_location.id)

    def test_permission_and_disabled_user_checked_in_package(self):
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])
        with self.assertRaisesMessage(InventoryError, "permiso"):
            self.movement()
        self.user.is_active = True
        self.user.save(update_fields=["is_active"])
        stranger = get_user_model().objects.create_user(username="ajeno", password="Prueba-local-2026")
        Assignment.objects.create(user=stranger, warehouse=self.other, role="BODEGUERO")
        with self.assertRaisesMessage(InventoryError, "permiso"):
            self.movement(user_id=stranger.id)

    def test_manager_can_read_but_cannot_write(self):
        Assignment.objects.filter(user=self.user).update(role="GERENTE")
        with self.assertRaisesMessage(InventoryError, "permiso"):
            self.movement()
        self.client.force_login(self.user)
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.get("/movimientos/nuevo/").status_code, 403)
        self.assertEqual(self.client.get("/catalogo/").status_code, 403)

    def test_chief_creates_catalog_without_duplicate_field_ids(self):
        Assignment.objects.filter(user=self.user).update(role="JEFE")
        self.client.force_login(self.user)
        page = self.client.get("/catalogo/")
        self.assertContains(page, 'id="id_lot-code"')
        self.assertContains(page, 'id="id_location-code"')
        response = self.client.post("/catalogo/", {"form_type": "product", "warehouse": self.warehouse.id,
            "product-sku": "nuevo-par", "product-name": "Nuevo par de prueba", "product-family": "Calzado",
            "product-unit": "PAR", "product-quantity_step": "1"})
        self.assertEqual(response.status_code, 302)
        product = Product.objects.get(sku="NUEVO-PAR")
        response = self.client.post("/catalogo/", {"form_type": "lot", "warehouse": self.warehouse.id,
            "lot-product": product.id, "lot-code": "NUEVO-LOTE", "lot-quality": "APTO"})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Lot.objects.filter(product=product, code="NUEVO-LOTE").exists())

    def test_duplicate_confirmation_and_changed_payload(self):
        key = uuid4()
        first = self.movement(key=key)
        again = self.movement(key=key)
        self.assertEqual(first.pk, again.pk)
        self.assertEqual(Movement.objects.count(), 1)
        with self.assertRaisesMessage(InventoryError, "diferentes"):
            self.movement(key=key, quantity="99")

    def test_weighted_average_valuation(self):
        self.movement(quantity="100", cost="10")
        self.movement(quantity="100", cost="14")
        out = self.movement(kind="SALIDA", quantity="50")
        self.assertEqual(out.unit_cost, Decimal("12"))
        valuation = Valuation.objects.get()
        self.assertEqual(valuation.quantity, 150)
        self.assertEqual(valuation.total_value, 1800)

    def test_rollback_of_entire_case_of_use(self):
        with patch.object(Movement.objects, "select_related", side_effect=RuntimeError("fallo posterior")):
            with self.assertRaises(RuntimeError):
                self.movement()
        self.assertFalse(Balance.objects.exists())
        self.assertFalse(Movement.objects.exists())
        self.assertFalse(Valuation.objects.exists())

    def test_failure_at_ledger_insert_rolls_back_balance(self):
        with patch.object(Movement.objects, "select_related", side_effect=DatabaseError("fallo de ledger")):
            with self.assertRaises(DatabaseError):
                self.movement()
        self.assertFalse(Balance.objects.exists())
        self.assertFalse(Movement.objects.exists())
        self.assertFalse(Valuation.objects.exists())

    def test_numeric_overflow_is_explained_without_partial_stock(self):
        with self.assertRaisesMessage(InventoryError, "precisión"):
            self.movement(quantity="9999999999", cost="999999999999")
        self.assertFalse(Balance.objects.exists())
        self.assertFalse(Movement.objects.exists())

    def test_two_concurrent_withdrawals_cannot_oversell(self):
        self.movement(quantity="100")
        barrier = threading.Barrier(2)

        def withdraw(index):
            barrier.wait()
            try:
                self.movement(kind="SALIDA", quantity="80")
                return "confirmed"
            except InventoryError:
                return "rejected"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(withdraw, [1, 2]))
        self.assertCountEqual(outcomes, ["confirmed", "rejected"])
        self.assertEqual(Balance.objects.get().quantity, 20)
        self.assertEqual(Movement.objects.count(), 2)

    def test_form_error_preserves_input_and_post_confirmation(self):
        self.client.force_login(self.user)
        self.movement()
        data = dict(key=str(uuid4()), warehouse=self.warehouse.id, kind="SALIDA", lot=self.lot.id,
                    location=self.location.id, quantity="101", document="MI-DOCUMENTO", confirm="yes")
        response = self.client.post("/movimientos/nuevo/", data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "MI-DOCUMENTO")
        self.assertContains(response, "insuficiente")
        data["quantity"] = "30"
        response = self.client.post("/movimientos/nuevo/", data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Balance.objects.get().quantity, 70)

    def test_anonymous_session_and_foreign_warehouse(self):
        self.assertEqual(self.client.get("/").status_code, 302)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(f"/?warehouse={self.other.id}").status_code, 404)
        self.assertEqual(self.client.get("/?warehouse=invalid").status_code, 404)

    def test_runtime_account_cannot_modify_ledger_or_balances(self):
        settings_file = os.environ.get("MANACO_TEST_SETTINGS_FILE", "local.json")
        cfg = json.loads((settings.BASE_DIR / ".runtime" / settings_file).read_text())
        with oracledb.connect(user="MANACO_APP", password=cfg["app"], dsn=settings.DATABASES["default"]["NAME"]) as db:
            with db.cursor() as cur:
                for table in ["INV_MOVEMENT", "INV_BALANCE", "INV_VALUATION"]:
                    with self.assertRaises(oracledb.DatabaseError):
                        cur.execute(f"DELETE FROM {table} WHERE 1=0")

    def test_warehouse_context_session_and_permissions(self):
        Assignment.objects.create(user=self.user, warehouse=self.other, role="JEFE")
        Assignment.objects.filter(user=self.user, warehouse=self.warehouse).update(role="JEFE")
        self.client.force_login(self.user)
        first = self.client.get("/")
        self.assertEqual(first.context["warehouse"], self.warehouse)
        self.assertEqual(self.client.session["warehouse_id"], self.warehouse.id)
        selected = self.client.get(f"/?warehouse={self.other.id}")
        self.assertEqual(selected.context["warehouse"], self.other)
        self.assertEqual(self.client.session["warehouse_id"], self.other.id)
        catalog = self.client.get("/catalogo/")
        self.assertEqual(catalog.context["warehouse"], self.other)
        self.assertContains(catalog, "Pruebas SCZ")
        foreign = Warehouse.objects.create(code="TEST-EXT", name="Externo", city="La Paz")
        self.assertEqual(self.client.get(f"/?warehouse={foreign.id}").status_code, 404)
        Assignment.objects.filter(user=self.user, warehouse=self.other).delete()
        fallback = self.client.get("/catalogo/")
        self.assertEqual(fallback.context["warehouse"], self.warehouse)
        self.assertEqual(self.client.session["warehouse_id"], self.warehouse.id)

    def test_catalog_lists_locations_of_active_warehouse(self):
        Assignment.objects.create(user=self.user, warehouse=self.other, role="JEFE")
        Assignment.objects.filter(user=self.user, warehouse=self.warehouse).update(role="JEFE")
        Location.objects.create(warehouse=self.warehouse, code="CBA-UNICA")
        Location.objects.create(warehouse=self.other, code="SCZ-UNICA")
        self.client.force_login(self.user)
        response = self.client.get(f"/catalogo/?warehouse={self.other.id}")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "SCZ-UNICA")
        self.assertNotContains(response, "CBA-UNICA")
        self.assertContains(response, "Sin movimientos")
        self.assertEqual(response.context["location_total"], 2)

    def test_location_creation_confirmation_and_duplicate(self):
        Assignment.objects.create(user=self.user, warehouse=self.other, role="JEFE")
        Assignment.objects.filter(user=self.user, warehouse=self.warehouse).update(role="JEFE")
        self.client.force_login(self.user)
        data = {"form_type": "location", "warehouse": self.other.id, "location-code": "Z-B / E-02 / N-01"}
        response = self.client.post("/catalogo/", data)
        self.assertEqual(response.status_code, 302)
        location = Location.objects.get(warehouse=self.other, code="Z-B / E-02 / N-01")
        self.assertIn(f"warehouse={self.other.id}", response.url)
        self.assertIn(f"created={location.id}", response.url)
        page = self.client.get(f"/catalogo/?warehouse={self.other.id}&created={location.id}")
        self.assertContains(page, "Z-B / E-02 / N-01")
        self.assertContains(page, "creada en")
        self.assertContains(page, "Pruebas SCZ")
        duplicate = self.client.post("/catalogo/", data)
        self.assertEqual(duplicate.status_code, 200)
        self.assertContains(duplicate, "Ya existe la ubicación")
        self.assertEqual(duplicate.context["forms"]["location"]["code"].value(), "Z-B / E-02 / N-01")
        other_data = dict(data, warehouse=self.warehouse.id)
        other_response = self.client.post("/catalogo/", other_data)
        self.assertEqual(other_response.status_code, 302)
        self.assertTrue(Location.objects.filter(warehouse=self.warehouse, code="Z-B / E-02 / N-01").exists())

    def test_catalog_post_permissions(self):
        foreign = Warehouse.objects.create(code="TEST-EXT", name="Externo", city="La Paz")
        Assignment.objects.filter(user=self.user, warehouse=self.warehouse).update(role="JEFE")
        self.client.force_login(self.user)
        response = self.client.post("/catalogo/", {"form_type": "location", "warehouse": foreign.id, "location-code": "EXT-1"})
        self.assertEqual(response.status_code, 404)
        Assignment.objects.filter(user=self.user, warehouse=self.warehouse).update(role="BODEGUERO")
        response = self.client.post("/catalogo/", {"form_type": "location", "warehouse": self.warehouse.id, "location-code": "NO-AUTORIZADA"})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Location.objects.filter(code="NO-AUTORIZADA").exists())
        Assignment.objects.filter(user=self.user, warehouse=self.warehouse).update(role="GERENTE")
        response = self.client.post("/catalogo/", {"form_type": "location", "warehouse": self.warehouse.id, "location-code": "NO-AUTORIZADA"})
        self.assertEqual(response.status_code, 403)

    def test_movement_form_limits_locations_to_active_warehouse(self):
        Location.objects.filter(pk=self.location.pk).update(code="CBA-DISPONIBLE")
        Location.objects.filter(pk=self.other_location.pk).update(code="SCZ-AJENA")
        Location.objects.create(warehouse=self.warehouse, code="CBA-INACTIVA", active=False)
        self.client.force_login(self.user)
        response = self.client.get(f"/movimientos/nuevo/?warehouse={self.warehouse.id}")
        self.assertContains(response, "CBA-DISPONIBLE")
        self.assertNotContains(response, "SCZ-AJENA")
        self.assertNotContains(response, "CBA-INACTIVA")
        self.assertContains(response, "Salida de almacén")
        self.assertNotContains(response, "Salida a producción")

    def test_stock_empty_states_distinguish_locations(self):
        self.client.force_login(self.user)
        response = self.client.get(f"/?warehouse={self.warehouse.id}")
        self.assertContains(response, "Las ubicaciones existen")
        self.assertNotContains(response, "no tiene ubicaciones activas")
        empty = Warehouse.objects.create(code="TEST-VACIO", name="Vacío", city="Oruro")
        Assignment.objects.create(user=self.user, warehouse=empty, role="BODEGUERO")
        response = self.client.get(f"/?warehouse={empty.id}")
        self.assertContains(response, "no tiene ubicaciones activas")
        response = self.client.get(f"/movimientos/nuevo/?warehouse={empty.id}")
        self.assertContains(response, "no tiene ubicaciones activas")
        self.assertNotContains(response, 'id="movement-form"')

    def test_location_listing_marks_zero_stock_without_positive(self):
        Balance.objects.create(lot=self.lot, location=self.location, quantity=0, reserved=0)
        Assignment.objects.filter(user=self.user, warehouse=self.warehouse).update(role="JEFE")
        self.client.force_login(self.user)
        response = self.client.get(f"/catalogo/?warehouse={self.warehouse.id}")
        self.assertContains(response, "Sin saldo")
        self.assertNotContains(response, "Con saldo")
        location = response.context["locations"].get(pk=self.location.pk)
        self.assertEqual(location.quantity, 0)
        self.assertEqual(location.lot_count, 1)

    def test_brand_link_preserves_warehouse(self):
        Assignment.objects.create(user=self.user, warehouse=self.other, role="BODEGUERO")
        self.client.force_login(self.user)
        response = self.client.get(f"/?warehouse={self.other.id}")
        self.assertContains(response, f'href="/?warehouse={self.other.id}"')
        self.assertContains(response, f'/kardex/?warehouse={self.other.id}')


@override_settings(ALLOWED_HOSTS=["testserver"])
class PurchaseAcceptanceTests(TransactionTestCase):
    def setUp(self):
        self.warehouse = Warehouse.objects.create(code="OC-CBA", name="Compras CBA", city="Cochabamba")
        self.other = Warehouse.objects.create(code="OC-SCZ", name="Compras SCZ", city="Santa Cruz")
        self.location = Location.objects.create(warehouse=self.warehouse, code="OC-A-01")
        self.other_location = Location.objects.create(warehouse=self.other, code="OC-A-01")
        self.product = Product.objects.create(sku="OC-PAR", name="Par de compra", family="Calzado", unit="PAR", quantity_step=1)
        self.supplier = Supplier.objects.create(code="PROV-1", name="Proveedor de prueba", lead_time_days=5)
        self.chief = get_user_model().objects.create_user(username="jefeoc", password="Prueba-compras-2026")
        self.worker = get_user_model().objects.create_user(username="bodegaoc", password="Prueba-compras-2026")
        self.manager = get_user_model().objects.create_user(username="gerenteoc", password="Prueba-compras-2026")
        Assignment.objects.create(user=self.chief, warehouse=self.warehouse, role="JEFE")
        Assignment.objects.create(user=self.worker, warehouse=self.warehouse, role="BODEGUERO")
        Assignment.objects.create(user=self.manager, warehouse=self.warehouse, role="GERENTE")
        self.order = PurchaseOrder.objects.create(number="OC-TEST-1", warehouse=self.warehouse,
            supplier=self.supplier, status=PurchaseOrder.Status.APPROVED, created_by=self.chief,
            approved_by=self.chief, approved_at=timezone.now())
        self.line = PurchaseOrderLine.objects.create(purchase_order=self.order, product=self.product,
            quantity=100, unit_cost=10)

    def receive(self, quantity="60", key=None, **overrides):
        values = dict(key=key or uuid4(), user_id=self.worker.id, warehouse_id=self.warehouse.id,
            order_id=self.order.id, line_id=self.line.id, quantity=quantity, lot_code="OC-LOTE",
            expires_on=None, quality=Lot.Quality.FIT, location_id=self.location.id, document="OC-REC-1")
        values.update(overrides)
        return receive_purchase_line(**values)

    def test_partial_and_full_receipt_update_stock_and_order(self):
        first = self.receive("60")
        self.line.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.line.received_quantity, Decimal("60"))
        self.assertEqual(self.order.status, PurchaseOrder.Status.PARTIAL)
        self.assertEqual(self.order.pending_quantity, Decimal("40"))
        self.assertEqual(Balance.objects.get(lot__product=self.product, location=self.location).quantity, Decimal("60"))
        self.assertEqual(first.purchase_line_id, self.line.id)
        self.assertEqual(first.unit_cost, Decimal("10"))
        self.assertEqual(Movement.objects.filter(lot__product=self.product).count(), 1)
        self.receive("40")
        self.line.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.line.received_quantity, Decimal("100"))
        self.assertEqual(self.order.pending_quantity, Decimal("0"))
        self.assertEqual(self.order.status, PurchaseOrder.Status.CLOSED)
        self.assertEqual(Balance.objects.get(lot__product=self.product, location=self.location).quantity, Decimal("100"))
        self.assertEqual(Movement.objects.filter(lot__product=self.product).count(), 2)

    def test_over_receipt_is_rejected_without_side_effects(self):
        self.receive("60")
        with self.assertRaisesMessage(PurchaseError, "pendiente"):
            self.receive("41")
        self.line.refresh_from_db()
        self.assertEqual(self.line.received_quantity, Decimal("60"))
        self.assertEqual(Balance.objects.get(lot__product=self.product, location=self.location).quantity, Decimal("60"))
        self.assertEqual(Movement.objects.filter(lot__product=self.product).count(), 1)

    def test_duplicate_confirmation_does_not_double_receive(self):
        key = uuid4()
        first = self.receive("60", key=key)
        again = self.receive("60", key=key)
        self.assertEqual(first.pk, again.pk)
        self.line.refresh_from_db()
        self.assertEqual(self.line.received_quantity, Decimal("60"))
        self.assertEqual(Balance.objects.get(lot__product=self.product, location=self.location).quantity, Decimal("60"))
        self.assertEqual(Movement.objects.filter(lot__product=self.product).count(), 1)

    def test_failure_after_stock_rolls_back_everything(self):
        with patch.object(PurchaseOrderLine, "save", side_effect=RuntimeError("fallo simulado")):
            with self.assertRaises(RuntimeError):
                self.receive("60")
        self.assertFalse(Balance.objects.filter(lot__product=self.product).exists())
        self.assertFalse(Movement.objects.filter(lot__product=self.product).exists())
        self.assertFalse(Lot.objects.filter(product=self.product).exists())
        self.line.refresh_from_db()
        self.assertEqual(self.line.received_quantity, Decimal("0"))

    def test_receipt_rejects_foreign_warehouse_and_location(self):
        with self.assertRaisesMessage(PurchaseError, "almacén"):
            self.receive(warehouse_id=self.other.id)
        with self.assertRaisesMessage(PurchaseError, "ubicación"):
            self.receive(location_id=self.other_location.id)
        self.assertFalse(Balance.objects.filter(lot__product=self.product).exists())

    def test_approve_and_cancel_rules(self):
        draft = PurchaseOrder.objects.create(number="OC-DRAFT-1", warehouse=self.warehouse,
            supplier=self.supplier, status=PurchaseOrder.Status.DRAFT, created_by=self.chief)
        PurchaseOrderLine.objects.create(purchase_order=draft, product=self.product, quantity=10, unit_cost=5)
        approved = approve_purchase_order(order=draft, user=self.chief)
        self.assertEqual(approved.status, PurchaseOrder.Status.APPROVED)
        self.assertEqual(approved.approved_by, self.chief)
        self.assertIsNotNone(approved.approved_at)
        with self.assertRaises(PurchaseError):
            approve_purchase_order(order=approved, user=self.chief)
        cancelled = cancel_purchase_order(order=approved, reason="Replanificación")
        self.assertEqual(cancelled.status, PurchaseOrder.Status.CANCELLED)
        self.assertEqual(cancelled.cancel_reason, "Replanificación")
        self.receive("10")
        with self.assertRaises(PurchaseError):
            cancel_purchase_order(order=self.order, reason="No debe cancelarse")

    def test_purchase_views_create_add_approve(self):
        self.client.force_login(self.chief)
        self.assertEqual(self.client.get(f"/compras/?warehouse={self.warehouse.id}").status_code, 200)
        response = self.client.post("/compras/nueva/", {"warehouse": self.warehouse.id,
            "supplier": self.supplier.id, "expected_on": "2026-11-01", "notes": "Prueba de compra"})
        self.assertEqual(response.status_code, 302)
        created = PurchaseOrder.objects.exclude(pk=self.order.pk).get()
        self.assertTrue(created.number.startswith("OC-"))
        self.assertEqual(created.status, PurchaseOrder.Status.DRAFT)
        response = self.client.post(f"/compras/{created.pk}/lineas/nueva/", {"warehouse": self.warehouse.id,
            "product": self.product.id, "quantity": "10", "unit_cost": "5"})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(created.lines.filter(product=self.product).exists())
        response = self.client.post(f"/compras/{created.pk}/aprobar/", {"warehouse": self.warehouse.id})
        self.assertEqual(response.status_code, 302)
        created.refresh_from_db()
        self.assertEqual(created.status, PurchaseOrder.Status.APPROVED)

    def test_purchase_permissions_and_foreign_order(self):
        self.client.force_login(self.worker)
        self.assertEqual(self.client.get(f"/compras/?warehouse={self.warehouse.id}").status_code, 200)
        self.assertEqual(self.client.post("/compras/nueva/", {"warehouse": self.warehouse.id}).status_code, 403)
        self.assertEqual(self.client.post(f"/compras/{self.order.pk}/aprobar/", {"warehouse": self.warehouse.id}).status_code, 403)
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(f"/compras/?warehouse={self.warehouse.id}").status_code, 403)
        self.assertEqual(self.client.get(f"/compras/{self.order.pk}/lineas/{self.line.pk}/recibir/?warehouse={self.warehouse.id}").status_code, 403)
        self.client.force_login(self.chief)
        self.assertEqual(self.client.get(f"/compras/{self.order.pk}/lineas/{self.line.pk}/recibir/?warehouse={self.warehouse.id}").status_code, 403)
        foreign = PurchaseOrder.objects.create(number="OC-FOREIGN-1", warehouse=self.other,
            supplier=self.supplier, status=PurchaseOrder.Status.APPROVED, created_by=self.chief)
        self.assertEqual(self.client.get(f"/compras/{foreign.pk}/").status_code, 404)

    def test_receive_view_creates_movement_and_links_order(self):
        self.client.force_login(self.worker)
        response = self.client.get(f"/compras/{self.order.pk}/lineas/{self.line.pk}/recibir/?warehouse={self.warehouse.id}")
        self.assertEqual(response.status_code, 200)
        key = uuid4()
        response = self.client.post(f"/compras/{self.order.pk}/lineas/{self.line.pk}/recibir/", {
            "warehouse": self.warehouse.id, "key": str(key), "quantity": "60", "lot_code": "OC-VIEW-LOTE",
            "quality": Lot.Quality.FIT, "location": self.location.id, "document": "OC-VIEW-1", "note": "", "confirm": "yes"})
        self.assertEqual(response.status_code, 302)
        self.line.refresh_from_db()
        self.assertEqual(self.line.received_quantity, Decimal("60"))
        movement = Movement.objects.get(lot__product=self.product)
        self.assertEqual(movement.purchase_line_id, self.line.id)
        self.assertEqual(Balance.objects.get(lot__product=self.product, location=self.location).quantity, Decimal("60"))


from .tests_production import ProductionAcceptanceTests  # noqa: E402,F401
from .tests_transfers import TransferAcceptanceTests  # noqa: E402,F401
from .tests_migrations import MigrationIntrospectionTests  # noqa: E402,F401
from .tests_control import ControlMathTests, ControlAcceptanceTests  # noqa: E402,F401
from .tests_dispositions import DispositionAcceptanceTests  # noqa: E402,F401
from .tests_completions import CompletionAcceptanceTests  # noqa: E402,F401
from .tests_reports import ReportAcceptanceTests, ReportExportTests  # noqa: E402,F401
from .tests_practice import PracticeDataTests, ReceptionExpiryTests  # noqa: E402,F401
from .tests_realtime_offline import PWAEndpointsTests, HealthAndSecurityMiddlewareTests  # noqa: E402,F401
from .tests_core_gaps import CoreGapsFormTests, CoreGapsAcceptanceTests  # noqa: E402,F401
from .tests_accounts import AccountManagementTests  # noqa: E402,F401
from .tests_traceability import TraceabilityTests  # noqa: E402,F401

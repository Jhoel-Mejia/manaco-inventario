

from decimal import Decimal
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TransactionTestCase, override_settings

from .models import (Assignment, Balance, BillOfMaterials, Location, Lot, Movement, Product,
                     Reservation, Warehouse, WorkOrder)
from .production import (ProductionError, activate_bom, add_bom_line, authorize_work_order,
                         cancel_work_order, create_bom, create_work_order, deliver_material,
                         reserve_material)
from .services import InventoryError, register_movement
from .forms import BOMForm, BOMLineForm, ProductForm, WorkOrderForm


@override_settings(ALLOWED_HOSTS=["testserver"])
class ProductionAcceptanceTests(TransactionTestCase):
    def setUp(self):
        self.warehouse = Warehouse.objects.create(code="PR-CBA", name="Producción CBA", city="Cochabamba")
        self.other = Warehouse.objects.create(code="PR-SCZ", name="Producción SCZ", city="Santa Cruz")
        self.location = Location.objects.create(warehouse=self.warehouse, code="PR-A-01")
        self.other_location = Location.objects.create(warehouse=self.other, code="PR-A-01")
        self.component = Product.objects.create(sku="PR-MAT", name="Material de prueba", family="Componentes", unit="UNIDAD", quantity_step=1)
        self.finished = Product.objects.create(sku="PR-PROD", name="Producto de prueba", family="Calzado", unit="PAR", quantity_step=1, manufacturable=True)
        self.lot = Lot.objects.create(product=self.component, code="PR-LOTE")
        self.chief = get_user_model().objects.create_user(username="jefepr", password="Prueba-produccion-2026")
        self.supervisor = get_user_model().objects.create_user(username="supervisorpr", password="Prueba-produccion-2026")
        self.worker = get_user_model().objects.create_user(username="bodegapr", password="Prueba-produccion-2026")
        self.manager = get_user_model().objects.create_user(username="gerentepr", password="Prueba-produccion-2026")
        Assignment.objects.create(user=self.chief, warehouse=self.warehouse, role="JEFE")
        Assignment.objects.create(user=self.supervisor, warehouse=self.warehouse, role="SUPERVISOR")
        Assignment.objects.create(user=self.worker, warehouse=self.warehouse, role="BODEGUERO")
        Assignment.objects.create(user=self.manager, warehouse=self.warehouse, role="GERENTE")
        register_movement(key=uuid4(), user_id=self.worker.id, warehouse_id=self.warehouse.id,
            lot_id=self.lot.id, location_id=self.location.id, kind="ENTRADA", quantity="100",
            unit_cost="10", document="PR-ENTRADA")
        self.bom = create_bom(product=self.finished, user=self.chief)
        add_bom_line(bom=self.bom, component=self.component, quantity="2")
        activate_bom(bom=self.bom)
        self.order = create_work_order(warehouse=self.warehouse, product=self.finished,
            quantity="10", user=self.supervisor)
        authorize_work_order(order=self.order, user=self.chief)
        self.material = self.order.materials.get(product=self.component)

    def reserve(self, quantity="20", key=None, **overrides):
        values = dict(key=key or uuid4(), user_id=self.worker.id, warehouse_id=self.warehouse.id,
            order_id=self.order.id, material_id=self.material.id, lot_id=self.lot.id,
            location_id=self.location.id, quantity=quantity)
        values.update(overrides)
        return reserve_material(**values)

    def deliver(self, reservation, quantity="8", key=None, **overrides):
        values = dict(key=key or uuid4(), user_id=self.worker.id, warehouse_id=self.warehouse.id,
            order_id=self.order.id, reservation_id=reservation.id, quantity=quantity,
            document="PR-SAL-1", note="")
        values.update(overrides)
        return deliver_material(**values)

    def test_purchased_component_is_not_a_manufacturing_output(self):
        self.assertNotIn(self.component, BOMForm().fields["product"].queryset)
        self.assertNotIn(self.component, WorkOrderForm().fields["product"].queryset)
        self.assertIn(self.finished, BOMForm().fields["product"].queryset)
        self.assertIn(self.finished, WorkOrderForm().fields["product"].queryset)
        self.assertFalse(BOMForm({"product": self.component.pk}).is_valid())
        self.assertFalse(WorkOrderForm({"product": self.component.pk, "quantity": "1"}).is_valid())
        with self.assertRaisesMessage(ProductionError, "fabricable"):
            create_bom(product=self.component, user=self.chief)
        with self.assertRaisesMessage(ProductionError, "fabricable"):
            create_work_order(warehouse=self.warehouse, product=self.component, quantity="1", user=self.supervisor)

    def test_manufacturable_is_independent_of_family_and_allows_bought_components(self):
        Product.objects.filter(pk=self.finished.pk).update(family="Componente intermedio")
        bom = create_bom(product=self.finished, user=self.chief)
        form = BOMLineForm({"component": self.component.pk, "quantity": "2"}, bom=bom)
        self.assertTrue(form.is_valid(), form.errors)
        add_bom_line(bom=bom, component=self.component, quantity="2")
        activate_bom(bom=bom)
        self.assertIn(self.finished, WorkOrderForm().fields["product"].queryset)
        self.assertFalse(self.component.manufacturable)

    def test_service_checks_live_product_and_nonempty_active_recipe(self):
        draft = create_bom(product=self.finished, user=self.chief)
        Product.objects.filter(pk=self.finished.pk).update(manufacturable=False)
        with self.assertRaisesMessage(ProductionError, "fabricable"):
            create_bom(product=self.finished, user=self.chief)
        with self.assertRaisesMessage(ProductionError, "fabricable"):
            create_work_order(warehouse=self.warehouse, product=self.finished, quantity="1", user=self.supervisor)
        with self.assertRaisesMessage(ProductionError, "fabricable"):
            activate_bom(bom=draft)
        Product.objects.filter(pk=self.finished.pk).update(manufacturable=True)
        BillOfMaterials.objects.filter(product=self.finished).update(active=False)
        BillOfMaterials.objects.filter(pk=draft.pk).update(active=True)
        self.assertNotIn(self.finished, WorkOrderForm().fields["product"].queryset)
        with self.assertRaisesMessage(ProductionError, "componentes"):
            create_work_order(warehouse=self.warehouse, product=self.finished, quantity="1", user=self.supervisor)

    def test_empty_production_guides_roles_to_recipe_and_catalog(self):
        BillOfMaterials.objects.all().update(active=False)
        # setUp ya tiene una OT en CBA; SCZ representa el almacén sin órdenes.
        Assignment.objects.create(user=self.chief, warehouse=self.other, role="JEFE")
        self.client.force_login(self.chief)
        response = self.client.get(f"/produccion/?warehouse={self.other.pk}")
        self.assertContains(response, "Preparar receta (BOM)")
        self.assertNotContains(response, "＋ Nueva OT")
        response = self.client.get("/produccion/ot/nueva/")
        self.assertContains(response, "Preparar receta (BOM)")
        self.assertNotContains(response, 'name="quantity"')
        Product.objects.all().update(manufacturable=False)
        response = self.client.get("/produccion/bom/nueva/")
        self.assertContains(response, "Ir al catálogo")
        self.assertNotContains(response, 'name="product"')
        self.client.force_login(self.supervisor)
        response = self.client.get("/produccion/ot/nueva/")
        self.assertContains(response, "Solicite a jefatura")
        self.assertNotContains(response, "Preparar receta (BOM)")

    def test_catalog_requires_explicit_manufacturable_selection(self):
        values = {"sku": "PR-NUEVO", "name": "Componente fabricable", "family": "Componentes",
            "unit": "PAR", "quantity_step": "1", "manufacturable": "on"}
        form = ProductForm(values)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertTrue(form.save(commit=False).manufacturable)
        values.pop("manufacturable")
        form = ProductForm(values)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertFalse(form.save(commit=False).manufacturable)

    def test_bom_snapshot_does_not_change_existing_work_order(self):
        self.assertEqual(self.material.required_quantity, Decimal("20"))
        bom2 = create_bom(product=self.finished, user=self.chief)
        add_bom_line(bom=bom2, component=self.component, quantity="3")
        activate_bom(bom=bom2)
        self.order.refresh_from_db()
        self.material.refresh_from_db()
        self.assertEqual(self.order.bom_id, self.bom.id)
        self.assertEqual(self.material.required_quantity, Decimal("20"))
        self.assertEqual(BillOfMaterials.objects.get(product=self.finished, active=True).version, 2)

    def test_unauthorized_work_order_cannot_reserve(self):
        draft = create_work_order(warehouse=self.warehouse, product=self.finished,
            quantity="5", user=self.supervisor)
        material = draft.materials.get(product=self.component)
        with self.assertRaisesMessage(ProductionError, "autorizada"):
            reserve_material(key=uuid4(), user_id=self.worker.id, warehouse_id=self.warehouse.id,
                order_id=draft.id, material_id=material.id, lot_id=self.lot.id,
                location_id=self.location.id, quantity="10")
        self.assertFalse(Reservation.objects.filter(material=material).exists())
        self.assertEqual(Balance.objects.get(lot=self.lot).reserved, 0)

    def test_partial_reservation_and_delivery(self):
        reservation = self.reserve("20")
        self.material.refresh_from_db()
        self.order.refresh_from_db()
        balance = Balance.objects.get(lot=self.lot)
        self.assertEqual(balance.reserved, Decimal("20"))
        self.assertEqual(balance.quantity, Decimal("100"))
        self.assertEqual(self.material.reserved_quantity, Decimal("20"))
        self.assertEqual(self.order.status, WorkOrder.Status.RESERVED)
        self.assertEqual(reservation.remaining, Decimal("20"))
        movement = self.deliver(reservation, "8")
        self.material.refresh_from_db()
        self.order.refresh_from_db()
        reservation.refresh_from_db()
        balance.refresh_from_db()
        self.assertEqual(balance.quantity, Decimal("92"))
        self.assertEqual(balance.reserved, Decimal("12"))
        self.assertEqual(self.material.reserved_quantity, Decimal("12"))
        self.assertEqual(self.material.delivered_quantity, Decimal("8"))
        self.assertEqual(self.order.status, WorkOrder.Status.IN_PROGRESS)
        self.assertEqual(reservation.delivered_quantity, Decimal("8"))
        self.assertEqual(movement.reservation_id, reservation.id)
        self.deliver(reservation, "12")
        self.material.refresh_from_db()
        reservation.refresh_from_db()
        balance.refresh_from_db()
        self.assertEqual(balance.quantity, Decimal("80"))
        self.assertEqual(balance.reserved, Decimal("0"))
        self.assertEqual(self.material.delivered_quantity, Decimal("20"))
        self.assertEqual(reservation.remaining, Decimal("0"))

    def test_reserved_stock_blocks_other_exit(self):
        reservation = self.reserve("20")
        with self.assertRaisesMessage(InventoryError, "insuficiente"):
            register_movement(key=uuid4(), user_id=self.worker.id, warehouse_id=self.warehouse.id,
                lot_id=self.lot.id, location_id=self.location.id, kind="SALIDA", quantity="90",
                unit_cost=None, document="PR-MANUAL-90")
        register_movement(key=uuid4(), user_id=self.worker.id, warehouse_id=self.warehouse.id,
            lot_id=self.lot.id, location_id=self.location.id, kind="SALIDA", quantity="80",
            unit_cost=None, document="PR-MANUAL-80")
        balance = Balance.objects.get(lot=self.lot)
        self.assertEqual(balance.quantity, Decimal("20"))
        self.assertEqual(balance.reserved, Decimal("20"))
        self.deliver(reservation, "20")
        balance.refresh_from_db()
        self.assertEqual(balance.quantity, Decimal("0"))
        self.assertEqual(balance.reserved, Decimal("0"))

    def test_over_reservation_is_rejected(self):
        self.reserve("20")
        with self.assertRaisesMessage(ProductionError, "Solo quedan"):
            self.reserve("1")
        self.assertEqual(Reservation.objects.count(), 1)
        self.assertEqual(Balance.objects.get(lot=self.lot).reserved, Decimal("20"))

    def test_cancel_releases_pending_reservations(self):
        reservation = self.reserve("20")
        order = cancel_work_order(order=self.order, user=self.chief, reason="Replanificación")
        reservation.refresh_from_db()
        self.material.refresh_from_db()
        self.assertEqual(order.status, WorkOrder.Status.CANCELLED)
        self.assertEqual(reservation.released_quantity, Decimal("20"))
        self.assertEqual(self.material.reserved_quantity, Decimal("0"))
        self.assertEqual(Balance.objects.get(lot=self.lot).reserved, Decimal("0"))
        self.assertEqual(Balance.objects.get(lot=self.lot).quantity, Decimal("100"))

    def test_duplicate_reservation_and_delivery_do_not_duplicate(self):
        key = uuid4()
        first = self.reserve("20", key=key)
        again = self.reserve("20", key=key)
        self.assertEqual(first.pk, again.pk)
        self.assertEqual(Reservation.objects.count(), 1)
        self.assertEqual(Balance.objects.get(lot=self.lot).reserved, Decimal("20"))
        delivery_key = uuid4()
        movement = self.deliver(first, "5", key=delivery_key)
        again_movement = self.deliver(first, "5", key=delivery_key)
        self.assertEqual(movement.pk, again_movement.pk)
        self.assertEqual(Movement.objects.filter(lot=self.lot, kind="SALIDA").count(), 1)
        self.assertEqual(Balance.objects.get(lot=self.lot).quantity, Decimal("95"))
        self.assertEqual(Reservation.objects.get(pk=first.pk).delivered_quantity, Decimal("5"))

    def test_production_permissions_and_bom_views(self):
        self.client.force_login(self.worker)
        self.assertEqual(self.client.get(f"/produccion/?warehouse={self.warehouse.id}").status_code, 200)
        self.assertEqual(self.client.post(f"/produccion/ot/nueva/?warehouse={self.warehouse.id}", {
            "warehouse": self.warehouse.id, "product": self.finished.id, "quantity": "5"}).status_code, 403)
        self.assertEqual(self.client.get(f"/produccion/bom/?warehouse={self.warehouse.id}").status_code, 403)
        self.client.force_login(self.chief)
        self.assertEqual(self.client.get(f"/produccion/bom/?warehouse={self.warehouse.id}").status_code, 200)
        self.assertEqual(self.client.post(f"/produccion/ot/{self.order.pk}/material/{self.material.pk}/reservar/?warehouse={self.warehouse.id}", {
            "warehouse": self.warehouse.id}).status_code, 403)
        self.client.force_login(self.supervisor)
        self.assertEqual(self.client.post(f"/produccion/ot/{self.order.pk}/autorizar/", {
            "warehouse": self.warehouse.id}).status_code, 403)
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(f"/produccion/?warehouse={self.warehouse.id}").status_code, 403)

    def test_ui_reserve_and_deliver(self):
        self.client.force_login(self.worker)
        response = self.client.get(f"/produccion/ot/{self.order.pk}/material/{self.material.pk}/reservar/?warehouse={self.warehouse.id}")
        self.assertEqual(response.status_code, 200)
        response = self.client.post(f"/produccion/ot/{self.order.pk}/material/{self.material.pk}/reservar/", {
            "warehouse": self.warehouse.id, "key": str(uuid4()), "lot": self.lot.id,
            "location": self.location.id, "quantity": "20"})
        self.assertEqual(response.status_code, 302)
        self.material.refresh_from_db()
        reservation = Reservation.objects.get(material=self.material)
        self.assertEqual(self.material.reserved_quantity, Decimal("20"))
        response = self.client.get(f"/produccion/reservas/{reservation.pk}/entregar/?warehouse={self.warehouse.id}")
        self.assertEqual(response.status_code, 200)
        response = self.client.post(f"/produccion/reservas/{reservation.pk}/entregar/", {
            "warehouse": self.warehouse.id, "key": str(uuid4()), "quantity": "5",
            "document": "PR-UI-SAL", "note": "", "confirm": "yes"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Balance.objects.get(lot=self.lot).quantity, Decimal("95"))
        self.assertEqual(Reservation.objects.get(pk=reservation.pk).delivered_quantity, Decimal("5"))

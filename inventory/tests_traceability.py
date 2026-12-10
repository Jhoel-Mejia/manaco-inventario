from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .completions import declare_production, receive_production
from .models import Assignment, Location, Lot, Product, Warehouse
from .production import (activate_bom, add_bom_line, authorize_work_order, create_bom,
                         create_work_order, deliver_material, reserve_material)
from .services import register_movement
from .transfers import create_transfer


class TraceabilityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.cba = Warehouse.objects.create(code="TRAZ-CBA", city="Cochabamba", name="Origen")
        cls.scz = Warehouse.objects.create(code="TRAZ-SCZ", city="Santa Cruz", name="Destino")
        source = Location.objects.create(code="OR-A", warehouse=cls.cba)
        destination = Location.objects.create(code="DE-A", warehouse=cls.scz)
        cls.users = {}
        for role, warehouse, username in (
            (Assignment.Role.CHIEF, cls.cba, "traz-jefatura"),
            (Assignment.Role.MANAGER, cls.cba, "traz-gerencia"),
            (Assignment.Role.OPERATOR, cls.cba, "traz-bodega"),
            (Assignment.Role.OPERATOR, cls.scz, "traz-bodega-destino"),
            (Assignment.Role.SUPERVISOR, cls.cba, "traz-supervisor"),
        ):
            user = get_user_model().objects.create_user(username)
            Assignment.objects.create(user=user, warehouse=warehouse, role=role)
            cls.users[username] = user
        Assignment.objects.create(user=cls.users["traz-gerencia"], warehouse=cls.scz, role=Assignment.Role.MANAGER)
        material = Product.objects.create(sku="TRAZ-CU", name="Cuero", unit="DM2", family="Material")
        product = Product.objects.create(sku="TRAZ-PT", name="Par", unit="PAR", family="Calzado", manufacturable=True)
        cls.origin = Lot.objects.create(product=material, code="TRAZ-001")
        cls.foreign = Lot.objects.create(product=product, code="TRAZ-001")
        for lot, location, worker, document in (
            (cls.origin, source, cls.users["traz-bodega"], "TRAZ-ENTRADA-LOCAL"),
            (cls.foreign, destination, cls.users["traz-bodega-destino"], "TRAZ-ENTRADA-AJENA"),
        ):
            register_movement(key=uuid4(), user_id=worker.pk, warehouse_id=location.warehouse_id, lot_id=lot.pk,
                              location_id=location.pk, kind="ENTRADA", quantity="10", unit_cost="5", document=document)
        chief, worker, supervisor = [cls.users[x] for x in ("traz-jefatura", "traz-bodega", "traz-supervisor")]
        bom = create_bom(product=product, user=chief)
        add_bom_line(bom=bom, component=material, quantity="2")
        activate_bom(bom=bom)
        order = create_work_order(warehouse=cls.cba, product=product, quantity="2", user=supervisor)
        authorize_work_order(order=order, user=chief)
        reservation = reserve_material(key=uuid4(), user_id=worker.pk, warehouse_id=cls.cba.pk, order_id=order.pk,
                                       material_id=order.materials.get().pk, lot_id=cls.origin.pk,
                                       location_id=source.pk, quantity="4")
        deliver_material(key=uuid4(), user_id=worker.pk, warehouse_id=cls.cba.pk, order_id=order.pk,
                         reservation_id=reservation.pk, quantity="4", document="TRAZ-VALE")
        declaration = declare_production(key=uuid4(), user_id=supervisor.pk, warehouse_id=cls.cba.pk,
                                         order_id=order.pk, quantity="2", document="TRAZ-DEC",
                                         consumption_confirmed=True)
        received = receive_production(key=uuid4(), user_id=worker.pk, warehouse_id=cls.cba.pk,
            completion_id=declaration.pk, lot_code="TRAZ-PT-002", location_id=source.pk, document="TRAZ-PT-REC",
            inspection_note="Conforme.", inspected=True)
        cls.finished = received.movement.lot
        cls.transfer = create_transfer(key=uuid4(), user=chief, source_id=cls.cba.pk, destination_id=cls.scz.pk,
            lot_id=cls.finished.pk, location_id=source.pk, quantity="1", document="TRAZ-GTI")

    def detail(self, lot, warehouse):
        return f"{reverse('trace_detail', args=[lot.pk])}?warehouse={warehouse.pk}"

    def test_direct_trace_in_both_directions(self):
        self.client.force_login(self.users["traz-jefatura"])
        result = self.client.get(self.detail(self.finished, self.cba))
        self.assertContains(result, f'href="{self.detail(self.origin, self.cba)}"')
        self.assertContains(result, "TRAZ-PT-REC")
        self.assertContains(result, self.transfer.number)
        result = self.client.get(self.detail(self.origin, self.cba))
        self.assertContains(result, f'href="{self.detail(self.finished, self.cba)}"')
        self.assertContains(result, "TRAZ-VALE")

    def test_transfer_route_visible_without_foreign_movements_or_consumption(self):
        self.client.force_login(self.users["traz-gerencia"])
        result = self.client.get(self.detail(self.finished, self.scz))
        self.assertContains(result, self.transfer.number)
        self.assertContains(result, "Cochabamba → Santa Cruz")
        self.assertNotContains(result, "TRAZ-PT-REC")
        self.assertNotContains(result, self.origin.code)
        self.assertEqual(self.client.get(self.detail(self.origin, self.scz)).status_code, 404)

    def test_lookup_and_links_are_scoped(self):
        self.client.force_login(self.users["traz-jefatura"])
        result = self.client.get(reverse("trace_list"), {"warehouse": self.cba.pk, "lote": "TRAZ-001", "sku": "TRAZ"})
        self.assertContains(result, self.detail(self.origin, self.cba))
        self.assertNotContains(result, self.detail(self.foreign, self.cba))
        self.assertEqual(self.client.get(self.detail(self.foreign, self.cba)).status_code, 404)
        self.assertEqual(self.client.get(self.detail(self.foreign, self.scz)).status_code, 404)

    def test_other_roles_cannot_use_traceability(self):
        for username in ("traz-bodega", "traz-supervisor"):
            self.client.force_login(self.users[username])
            self.assertEqual(self.client.get(reverse("trace_list")).status_code, 403)
            self.assertEqual(self.client.get(self.detail(self.finished, self.cba)).status_code, 403)

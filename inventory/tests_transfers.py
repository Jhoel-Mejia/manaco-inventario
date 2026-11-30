"""Contrato I2 sobre Oracle: tránsito, valor, reenvíos, permisos y concurrencia."""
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

from .models import (Assignment, Balance, Location, Lot, Movement, Operation, Product,
                     Transfer, TransferDiscrepancy, Valuation, Warehouse)
from .services import InventoryError, register_movement
from .transfers import (create_transfer, reserve_transfer, cancel_transfer, dispatch_transfer,
                        receive_transfer, report_discrepancy)


@override_settings(ALLOWED_HOSTS=["testserver"])
class TransferAcceptanceTests(TransactionTestCase):
    def setUp(self):
        self.source = Warehouse.objects.create(code="TR-CBA", name="Origen QA", city="Cochabamba")
        self.destination = Warehouse.objects.create(code="TR-SCZ", name="Destino QA", city="Santa Cruz")
        self.location = Location.objects.create(warehouse=self.source, code="TR-A")
        self.target = Location.objects.create(warehouse=self.destination, code="TR-B")
        self.product = Product.objects.create(sku="TR-PAR", name="Transferencia QA", family="QA", unit="PAR", quantity_step=1)
        self.lot = Lot.objects.create(product=self.product, code="TR-LOTE")
        self.chief = get_user_model().objects.create_user(username="tr-jefe")
        self.sender = get_user_model().objects.create_user(username="tr-emisor")
        self.receiver = get_user_model().objects.create_user(username="tr-receptor")
        self.reader = get_user_model().objects.create_user(username="tr-consulta")
        for user, warehouse, role in [(self.chief,self.source,"JEFE"), (self.chief,self.destination,"JEFE"),
            (self.sender,self.source,"BODEGUERO"), (self.receiver,self.destination,"BODEGUERO"),
            (self.reader,self.source,"GERENTE")]:
            Assignment.objects.create(user=user, warehouse=warehouse, role=role)
        self.entry(self.sender, self.source, self.location, 100, 10)
        self.entry(self.receiver, self.destination, self.target, 20, 20)

    def entry(self, user, warehouse, location, quantity, cost):
        return register_movement(key=uuid4(), user_id=user.pk, warehouse_id=warehouse.pk,
            lot_id=self.lot.pk, location_id=location.pk, kind="ENTRADA", quantity=quantity,
            unit_cost=cost, document="TR-APERTURA")

    def create(self, **overrides):
        data = dict(key=uuid4(), user=self.chief, source_id=self.source.pk,
            destination_id=self.destination.pk, lot_id=self.lot.pk, location_id=self.location.pk,
            quantity="60", document="SOL-QA")
        data.update(overrides)
        return create_transfer(**data)

    def reserve(self, transfer, **overrides):
        data = dict(key=uuid4(), user_id=self.sender.pk, warehouse_id=self.source.pk, transfer_id=transfer.pk)
        data.update(overrides)
        return reserve_transfer(**data)

    def dispatch(self, transfer, **overrides):
        data = dict(key=uuid4(), user_id=self.sender.pk, warehouse_id=self.source.pk,
                    transfer_id=transfer.pk, document="GTI-QA-DESPACHO")
        data.update(overrides)
        return dispatch_transfer(**data)

    def receive(self, transfer, quantity="60", **overrides):
        data = dict(key=uuid4(), user_id=self.receiver.pk, warehouse_id=self.destination.pk,
            transfer_id=transfer.pk, quantity=quantity, location_id=self.target.pk, document="GTI-QA-RECEPCION")
        data.update(overrides)
        return receive_transfer(**data)

    def shipped(self, **overrides):
        transfer = self.create(**overrides)
        self.reserve(transfer)
        self.dispatch(transfer)
        transfer.refresh_from_db()
        return transfer

    def assert_totals(self, transfer, source, transit, destination, value=Decimal("1400")):
        transfer.refresh_from_db()
        self.assertEqual(Balance.objects.get(lot=self.lot,location=self.location).quantity, source)
        self.assertEqual(transfer.in_transit, transit)
        self.assertEqual(Balance.objects.get(lot=self.lot,location=self.target).quantity, destination)
        total = sum(Valuation.objects.filter(product=self.product).values_list("total_value", flat=True))
        self.assertEqual(total + transfer.transit_value, value)

    def test_full_circuit_partial_receipts_and_cpp_preserve_quantity_and_value(self):
        transfer = self.create()
        self.assert_totals(transfer,100,0,20)
        self.reserve(transfer)
        self.assertEqual(Balance.objects.get(location=self.location).available, 40)
        dispatch = self.dispatch(transfer)
        self.assertEqual(dispatch.transfer_id, transfer.pk)
        self.assertEqual(dispatch.total_cost, 600)
        self.assert_totals(transfer,40,60,20)
        self.receive(transfer,"25")
        self.assert_totals(transfer,40,35,45)
        self.receive(transfer,"35")
        self.assert_totals(transfer,40,0,80)
        self.assertEqual(transfer.status, Transfer.Status.RECEIVED)
        target = Valuation.objects.get(product=self.product,warehouse=self.destination)
        self.assertEqual(target.total_value/target.quantity, Decimal("12.5"))

    def test_cancel_releases_reservation_once_and_other_exit_cannot_consume_it(self):
        transfer = self.create()
        key = uuid4()
        self.reserve(transfer,key=key)
        self.reserve(transfer,key=key)
        with self.assertRaisesMessage(InventoryError,"insuficiente"):
            register_movement(key=uuid4(), user_id=self.sender.pk, warehouse_id=self.source.pk,
                lot_id=self.lot.pk, location_id=self.location.pk, kind="SALIDA", quantity=41, document="OTRA-SALIDA")
        for _ in range(2):
            cancel_transfer(user_id=self.sender.pk,warehouse_id=self.source.pk,transfer_id=transfer.pk,reason="Solicitud retirada")
        self.reserve(transfer,key=key)
        self.assertEqual(Balance.objects.get(location=self.location).reserved, 0)
        with self.assertRaises(InventoryError): self.dispatch(transfer)
        self.assert_totals(transfer,100,0,20)

    def test_create_and_movement_replays_after_completion_and_changed_payload_rejected(self):
        create_key = uuid4()
        transfer = self.create(key=create_key)
        self.assertEqual(self.create(key=create_key).pk,transfer.pk)
        with self.assertRaisesMessage(InventoryError,"datos diferentes"):
            self.create(key=create_key,quantity="59")
        self.reserve(transfer)
        dispatch_key, receive_key = uuid4(), uuid4()
        sent = self.dispatch(transfer,key=dispatch_key)
        received = self.receive(transfer,key=receive_key)
        self.assertEqual(self.receive(transfer,key=receive_key).pk,received.pk)
        self.assertEqual(self.dispatch(transfer,key=dispatch_key).pk,sent.pk)
        with self.assertRaisesMessage(InventoryError,"datos diferentes"):
            self.receive(transfer,key=receive_key,document="OTRO-DOCUMENTO")
        with self.assertRaises(InventoryError): self.receive(transfer)
        with self.assertRaisesMessage(InventoryError,"antes del despacho"):
            cancel_transfer(user_id=self.chief.pk,warehouse_id=self.source.pk,transfer_id=transfer.pk,reason="Tarde")
        self.assertEqual(transfer.movements.count(),2)
        self.assert_totals(transfer,40,0,80)

    def test_rounding_preserves_exact_historical_amount_with_last_receipt_remainder(self):
        self.entry(self.sender,self.source,self.location,2,0)
        transfer = self.shipped(quantity="3")
        sent = transfer.movements.get(kind="SALIDA")
        self.assertNotEqual(sent.unit_cost*sent.quantity,sent.total_cost)
        one = self.receive(transfer,"1")
        two = self.receive(transfer,"2")
        self.assertEqual(one.total_cost+two.total_cost,sent.total_cost)
        self.assert_totals(transfer,99,0,23)

    def test_difference_missing_is_documented_idempotently_and_keeps_pending_value(self):
        transfer = self.shipped()
        self.receive(transfer,"55")
        args = dict(key=uuid4(), user_id=self.receiver.pk,warehouse_id=self.destination.pk,
            transfer_id=transfer.pk,kind="FALTANTE",quantity="5",document="ACTA-QA",reason="Cinco unidades no llegaron")
        report = report_discrepancy(**args)
        self.assertEqual(report_discrepancy(**args).pk,report.pk)
        with self.assertRaises(InventoryError): report_discrepancy(**{**args,"quantity":"4"})
        self.assert_totals(transfer,40,5,75)
        self.assertEqual(transfer.status,Transfer.Status.DIFFERENCE)
        self.assertEqual(transfer.transit_value,50)
        with self.assertRaises(InventoryError): self.receive(transfer,"5")

    def test_damage_and_surplus_do_not_create_stock_or_change_global_lot_quality(self):
        for kind, quantity in [("DANADO","5"),("SOBRANTE","7")]:
            with self.subTest(kind=kind):
                transfer = self.shipped(quantity="10")
                report_discrepancy(key=uuid4(), user_id=self.receiver.pk,warehouse_id=self.destination.pk,
                    transfer_id=transfer.pk,kind=kind,quantity=quantity,document="ACTA",reason="Revisión física")
                self.assertEqual(transfer.movements.filter(kind="ENTRADA").count(),0)
        self.lot.refresh_from_db()
        self.assertEqual(self.lot.quality,"APTO")
        self.assertEqual(Balance.objects.get(location=self.target).quantity,20)

    def test_direct_calls_enforce_node_role_and_current_assignments(self):
        transfer = self.create()
        for user, warehouse in [(self.chief,self.source),(self.receiver,self.source),(self.sender,self.destination)]:
            with self.subTest(user=user.username,warehouse=warehouse.code), self.assertRaises(InventoryError):
                self.reserve(transfer,user_id=user.pk,warehouse_id=warehouse.pk)
        self.reserve(transfer)
        self.dispatch(transfer)
        with self.assertRaises(InventoryError): self.receive(transfer,user_id=self.sender.pk)
        Assignment.objects.filter(user=self.receiver).delete()
        with self.assertRaises(InventoryError): self.receive(transfer)
        self.assert_totals(transfer,40,60,20)

    def test_same_operator_can_work_both_nodes_when_assigned(self):
        transfer = self.shipped()
        Assignment.objects.create(user=self.sender,warehouse=self.destination,role="BODEGUERO")
        self.receive(transfer,user_id=self.sender.pk)
        self.assert_totals(transfer,40,0,80)

    def test_reverse_direction_and_direct_creation_permission(self):
        with self.assertRaisesMessage(InventoryError,"Solo jefatura"):
            self.create(user=self.sender)
        transfer = self.create(source_id=self.destination.pk,destination_id=self.source.pk,
                               location_id=self.target.pk,quantity="10")
        self.reserve(transfer,user_id=self.receiver.pk,warehouse_id=self.destination.pk)
        self.dispatch(transfer,user_id=self.receiver.pk,warehouse_id=self.destination.pk)
        self.receive(transfer,"10",user_id=self.sender.pk,warehouse_id=self.source.pk,location_id=self.location.pk)
        self.assert_totals(transfer,110,0,10)

    def test_invalid_receipts_and_missing_acta_leave_no_side_effects(self):
        transfer = self.shipped()
        count = Operation.objects.count()
        for kwargs in [dict(quantity="61"), dict(quantity="0"), dict(quantity="NaN"),
                       dict(quantity="1.5"), dict(location_id=self.location.pk),dict(document="")]:
            with self.subTest(kwargs=kwargs), self.assertRaises(InventoryError): self.receive(transfer,**kwargs)
        with self.assertRaises(InventoryError):
            report_discrepancy(key=uuid4(),user_id=self.receiver.pk,warehouse_id=self.destination.pk,
                transfer_id=transfer.pk,kind="FALTANTE",quantity="5",document="",reason="Sin acta")
        self.assertFalse(TransferDiscrepancy.objects.exists())
        self.assertEqual(Operation.objects.count(),count)
        self.assert_totals(transfer,40,60,20)

    def test_expired_lot_and_insufficient_available_stock_cannot_be_reserved(self):
        transfer = self.create()
        self.lot.expires_on = timezone.localdate()-timedelta(days=1)
        self.lot.save(update_fields=["expires_on"])
        with self.assertRaises(InventoryError): self.reserve(transfer)
        self.assertEqual(Balance.objects.get(location=self.location).reserved,0)
        self.lot.expires_on = None
        self.lot.save(update_fields=["expires_on"])
        self.reserve(transfer)
        other = self.create(quantity="41")
        with self.assertRaises(InventoryError): self.reserve(other)

    def test_failed_python_confirmation_rolls_back_stock_ledger_and_transit(self):
        transfer = self.create()
        self.reserve(transfer)
        with patch("inventory.transfers.Movement.objects.get",side_effect=RuntimeError("Fallo posterior a PL/SQL")):
            with self.assertRaises(RuntimeError): self.dispatch(transfer)
        self.assertEqual(Balance.objects.get(location=self.location).reserved,60)
        self.assert_totals(transfer,100,0,20)
        self.assertEqual(transfer.status,Transfer.Status.RESERVED)
        self.dispatch(transfer)
        with patch("inventory.transfers.Movement.objects.get",side_effect=RuntimeError("Fallo posterior")):
            with self.assertRaises(RuntimeError): self.receive(transfer)
        self.assert_totals(transfer,40,60,20)
        self.assertEqual(transfer.movements.count(),1)

    def test_concurrent_receipts_cannot_receive_twice(self):
        transfer = self.shipped()
        barrier = threading.Barrier(2)
        def receive_once(_):
            try:
                barrier.wait(timeout=15)
                self.receive(transfer)
                return "confirmed"
            except InventoryError:
                return "rejected"
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(receive_once,[1,2]))
        self.assertCountEqual(outcomes,["confirmed","rejected"])
        self.assert_totals(transfer,40,0,80)

    def test_concurrent_dispatch_replay_is_one_movement(self):
        transfer = self.create()
        self.reserve(transfer)
        key = uuid4()
        barrier = threading.Barrier(2)
        def dispatch_once(_):
            try:
                barrier.wait(timeout=15)
                return self.dispatch(transfer,key=key).pk
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as executor:
            ids = list(executor.map(dispatch_once,[1,2]))
        self.assertEqual(ids[0],ids[1])
        self.assertEqual(transfer.movements.count(),1)
        self.assert_totals(transfer,40,60,20)

    def test_views_preserve_input_context_and_reject_manipulated_permissions(self):
        transfer = self.shipped()
        self.client.force_login(self.receiver)
        url = f"/transferencias/{transfer.pk}/recibir/"
        data = dict(warehouse=self.destination.pk,key=str(uuid4()),quantity="61",
                    location=self.target.pk,document="MI-RECEPCION",confirm="yes")
        response = self.client.post(url,data)
        self.assertEqual(response.status_code,200)
        self.assertContains(response,"MI-RECEPCION")
        self.assertContains(response,"pendiente en tránsito")
        data["quantity"] = "60"
        response = self.client.post(url,data)
        self.assertEqual(response.status_code,302)
        self.assertContains(self.client.get(response.url),transfer.number)
        self.assertEqual(self.client.post(url,data).status_code,302)
        self.client.force_login(self.sender)
        self.assertEqual(self.client.post(url,{**data,"warehouse":self.source.pk}).status_code,403)
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get("/transferencias/").status_code,403)
        self.assertEqual(self.client.post(f"/transferencias/{transfer.pk}/cancelar/",{"reason":"No autorizado"}).status_code,403)

    def test_create_view_requires_chief_and_rejects_same_node_and_wrong_location(self):
        self.client.force_login(self.sender)
        self.assertEqual(self.client.get("/transferencias/nueva/").status_code,403)
        self.client.force_login(self.chief)
        data = dict(warehouse=self.source.pk,key=str(uuid4()),destination=self.destination.pk,
                    lot=self.lot.pk,location=self.location.pk,quantity="60",request_document="SOL-VISTA",confirm="yes")
        response = self.client.post("/transferencias/nueva/",data)
        self.assertEqual(response.status_code,302)
        self.assertEqual(self.client.post("/transferencias/nueva/",data).url,response.url)
        self.assertEqual(Transfer.objects.count(),1)
        with self.assertRaises(InventoryError): self.create(destination_id=self.source.pk)
        with self.assertRaises(InventoryError): self.create(location_id=self.target.pk)

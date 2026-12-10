"""Pruebas de cierre de brechas Core: resolución GTI, calidad de lotes, catálogos y clave propia."""
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import authenticate, get_user_model
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from .catalog import (CatalogError, change_lot_quality, toggle_location_active,
                      update_product, update_supplier)
from .control import measure_inventory
from .forms import LotQualityForm, OwnPasswordChangeForm, ProductEditForm, SupplierEditForm
from .models import (Assignment, Balance, Location, Lot,
                     LotQualityEvent, Movement, Operation, Product, Supplier, Transfer, TransferDiscrepancy,
                     Warehouse)
from .production import activate_bom, add_bom_line, create_bom
from .purchasing import add_purchase_line, create_purchase_order
from .services import InventoryError, register_movement
from .transfer_forms import TransferResolveForm
from .transfers import (create_transfer, dispatch_transfer, receive_transfer,
                        report_discrepancy, reserve_transfer, resolve_discrepancy)


class CoreGapsFormTests(SimpleTestCase):
    """Pruebas unitarias sin Oracle ejecutables también en CI."""

    def test_product_edit_form_keeps_sku_unit_and_step_immutable(self):
        self.assertNotIn("sku", ProductEditForm.Meta.fields)
        self.assertNotIn("unit", ProductEditForm.Meta.fields)
        self.assertNotIn("quantity_step", ProductEditForm.Meta.fields)

    def test_supplier_edit_form_keeps_code_immutable(self):
        self.assertNotIn("code", SupplierEditForm.Meta.fields)

    def test_lot_quality_form_excludes_current_quality(self):
        lot = Lot(code="L-1", quality=Lot.Quality.QUARANTINE)
        form = LotQualityForm(lot=lot)
        choices = [value for value, _ in form.fields["new_quality"].choices]
        self.assertEqual(choices, [Lot.Quality.FIT, Lot.Quality.REJECTED])

    def test_transfer_resolve_form_choices_match_discrepancy_kind(self):
        warehouse = Warehouse(id=1, code="SCZ", name="Santa Cruz", city="Santa Cruz")
        missing = TransferDiscrepancy(kind=TransferDiscrepancy.Kind.MISSING, quantity=Decimal("5"))
        missing_form = TransferResolveForm(discrepancy=missing, warehouse=warehouse)
        self.assertNotIn("location", missing_form.fields)
        self.assertEqual(
            [v for v, _ in missing_form.fields["decision"].choices],
            [TransferDiscrepancy.Resolution.LOSS, TransferDiscrepancy.Resolution.DISMISSED],
        )

        surplus = TransferDiscrepancy(kind=TransferDiscrepancy.Kind.SURPLUS, quantity=Decimal("3"))
        surplus_form = TransferResolveForm(discrepancy=surplus, warehouse=warehouse)
        self.assertIn("location", surplus_form.fields)
        self.assertEqual(
            [v for v, _ in surplus_form.fields["decision"].choices],
            [
                TransferDiscrepancy.Resolution.RECEIVE_SURPLUS,
                TransferDiscrepancy.Resolution.ADMIN_CLOSE,
                TransferDiscrepancy.Resolution.DISMISSED,
            ],
        )

    def test_own_password_form_updates_only_password_column(self):
        calls = []

        class DummyUser:
            def __init__(self):
                self.password = ""

            def set_password(self, raw):
                self.password = f"hashed:{raw}"

            def save(self, **kwargs):
                calls.append(kwargs)

        user = DummyUser()
        form = OwnPasswordChangeForm(user=user)
        form.cleaned_data = {"new_password1": "ClaveSegura2026!"}
        form.save(commit=True)
        self.assertEqual(calls, [{"update_fields": ["password"]}])
        self.assertEqual(user.password, "hashed:ClaveSegura2026!")


@override_settings(ALLOWED_HOSTS=["testserver"])
class CoreGapsAcceptanceTests(TransactionTestCase):
    def setUp(self):
        self.source = Warehouse.objects.create(code="CG-CBA", name="Origen Core", city="Cochabamba")
        self.destination = Warehouse.objects.create(code="CG-SCZ", name="Destino Core", city="Santa Cruz")
        self.loc_src = Location.objects.create(warehouse=self.source, code="Z-A / E-01 / N-01")
        self.loc_empty = Location.objects.create(warehouse=self.source, code="Z-A / E-02 / N-01")
        self.loc_dst = Location.objects.create(warehouse=self.destination, code="Z-B / E-01 / N-01")
        self.product = Product.objects.create(
            sku="CG-PAR", name="Calzado Core", family="Calzado",
            manufacturable=True, unit="PAR", quantity_step=1,
        )
        self.component = Product.objects.create(
            sku="CG-SUELA", name="Suela Core", family="Componentes",
            manufacturable=False, unit="PAR", quantity_step=1,
        )
        self.lot = Lot.objects.create(product=self.product, code="CG-LOTE-1")
        self.q_lot = Lot.objects.create(product=self.component, code="CG-LOTE-Q", quality=Lot.Quality.QUARANTINE)
        self.supplier = Supplier.objects.create(code="CG-PROV", name="Proveedor Core", lead_time_days=5, contact="Demo")

        User = get_user_model()
        self.chief = User.objects.create_user(username="cg-jefe", password="Clave-inicial-2026")
        self.chief_src_only = User.objects.create_user(username="cg-jefe-cba", password="Clave-inicial-2026")
        self.sender = User.objects.create_user(username="cg-bodega-cba", password="Clave-inicial-2026")
        self.receiver = User.objects.create_user(username="cg-bodega-scz", password="Clave-inicial-2026")
        self.manager = User.objects.create_user(username="cg-gerente", password="Clave-inicial-2026")

        for user, warehouse, role in [
            (self.chief, self.source, "JEFE"),
            (self.chief, self.destination, "JEFE"),
            (self.chief_src_only, self.source, "JEFE"),
            (self.sender, self.source, "BODEGUERO"),
            (self.receiver, self.destination, "BODEGUERO"),
            (self.manager, self.source, "GERENTE"),
            (self.manager, self.destination, "GERENTE"),
        ]:
            Assignment.objects.create(user=user, warehouse=warehouse, role=role)

        register_movement(
            key=uuid4(), user_id=self.sender.pk, warehouse_id=self.source.pk,
            lot_id=self.lot.pk, location_id=self.loc_src.pk, kind="ENTRADA",
            quantity="100", unit_cost="10", document="CG-APERTURA-SRC",
        )
        register_movement(
            key=uuid4(), user_id=self.receiver.pk, warehouse_id=self.destination.pk,
            lot_id=self.lot.pk, location_id=self.loc_dst.pk, kind="ENTRADA",
            quantity="20", unit_cost="20", document="CG-APERTURA-DST",
        )

    def _shipped_transfer(self, quantity="60"):
        transfer = create_transfer(
            key=uuid4(), user=self.chief, source_id=self.source.pk,
            destination_id=self.destination.pk, lot_id=self.lot.pk,
            location_id=self.loc_src.pk, quantity=quantity, document="CG-SOL",
        )
        reserve_transfer(key=uuid4(), user_id=self.sender.pk, warehouse_id=self.source.pk, transfer_id=transfer.pk)
        dispatch_transfer(
            key=uuid4(), user_id=self.sender.pk, warehouse_id=self.source.pk,
            transfer_id=transfer.pk, document="CG-DESP",
        )
        transfer.refresh_from_db()
        return transfer

    def test_gti_discrepancy_reject_reopens_and_allows_subsequent_acta(self):
        transfer = self._shipped_transfer("60")
        first = report_discrepancy(
            key=uuid4(), user_id=self.receiver.pk, warehouse_id=self.destination.pk,
            transfer_id=transfer.pk, kind="FALTANTE", quantity="10",
            document="ACTA-ERR-1", reason="Error inicial de conteo",
        )
        resolve_key = uuid4()
        resolved = resolve_discrepancy(
            key=resolve_key, user_id=self.chief.pk, warehouse_id=self.destination.pk,
            discrepancy_id=first.pk, decision=TransferDiscrepancy.Resolution.DISMISSED,
            document="RES-RECH-1", reason="Se localizaron los 10 pares en andén",
        )
        self.assertEqual(resolved.status, TransferDiscrepancy.Status.REJECTED)
        self.assertEqual(resolved.resolved_value, Decimal("0"))
        # Replay idempotente
        self.assertEqual(
            resolve_discrepancy(
                key=resolve_key, user_id=self.chief.pk, warehouse_id=self.destination.pk,
                discrepancy_id=first.pk, decision=TransferDiscrepancy.Resolution.DISMISSED,
                document="RES-RECH-1", reason="Se localizaron los 10 pares en andén",
            ).pk,
            resolved.pk,
        )
        with self.assertRaisesMessage(InventoryError, "datos diferentes"):
            resolve_discrepancy(
                key=resolve_key, user_id=self.chief.pk, warehouse_id=self.destination.pk,
                discrepancy_id=first.pk, decision=TransferDiscrepancy.Resolution.DISMISSED,
                document="RES-OTRO", reason="Otro motivo",
            )
        transfer.refresh_from_db()
        self.assertEqual(transfer.status, Transfer.Status.IN_TRANSIT)
        self.assertEqual(transfer.in_transit, Decimal("60"))
        # Permite nueva acta tras rechazo conservando historial
        second = report_discrepancy(
            key=uuid4(), user_id=self.receiver.pk, warehouse_id=self.destination.pk,
            transfer_id=transfer.pk, kind="DANADO", quantity="5",
            document="ACTA-REAL-2", reason="Cinco pares dañados por humedad",
        )
        self.assertEqual(transfer.discrepancies.count(), 2)
        self.assertNotEqual(first.pk, second.pk)

    def test_gti_partial_and_full_transit_loss_preserves_value_and_updates_control(self):
        transfer = self._shipped_transfer("60")
        receive_transfer(
            key=uuid4(), user_id=self.receiver.pk, warehouse_id=self.destination.pk,
            transfer_id=transfer.pk, quantity="20", location_id=self.loc_dst.pk, document="REC-1",
        )
        diff = report_discrepancy(
            key=uuid4(), user_id=self.receiver.pk, warehouse_id=self.destination.pk,
            transfer_id=transfer.pk, kind="DANADO", quantity="10",
            document="ACTA-DAN-1", reason="Diez pares dañados en ruta",
        )
        resolved = resolve_discrepancy(
            key=uuid4(), user_id=self.chief.pk, warehouse_id=self.destination.pk,
            discrepancy_id=diff.pk, decision=TransferDiscrepancy.Resolution.LOSS,
            document="RES-PERD-1", reason="Aprobado como pérdida en tránsito",
        )
        self.assertEqual(resolved.status, TransferDiscrepancy.Status.APPROVED)
        self.assertEqual(resolved.resolved_value, Decimal("100"))
        transfer.refresh_from_db()
        self.assertEqual(transfer.status, Transfer.Status.IN_TRANSIT)
        self.assertEqual(transfer.lost_quantity, Decimal("10"))
        self.assertEqual(transfer.lost_value, Decimal("100"))
        self.assertEqual(transfer.in_transit, Decimal("30"))
        self.assertEqual(transfer.transit_value, Decimal("300"))
        self.assertEqual(measure_inventory(product_id=self.product.pk, warehouse_id=self.destination.pk)["in_transit"], "30.0000")

        # Recibir los 30 restantes cierra como CERRADA_DIFERENCIA
        receive_transfer(
            key=uuid4(), user_id=self.receiver.pk, warehouse_id=self.destination.pk,
            transfer_id=transfer.pk, quantity="30", location_id=self.loc_dst.pk, document="REC-2",
        )
        transfer.refresh_from_db()
        self.assertEqual(transfer.status, Transfer.Status.CLOSED_DIFF)
        self.assertEqual(transfer.in_transit, Decimal("0"))
        self.assertEqual(transfer.transit_value, Decimal("0"))
        self.assertEqual(transfer.received_value + transfer.lost_value, transfer.dispatched_value)
        self.assertEqual(Balance.objects.get(lot=self.lot, location=self.loc_dst).quantity, Decimal("70"))
        self.assertEqual(measure_inventory(product_id=self.product.pk, warehouse_id=self.destination.pk)["in_transit"], "0.0000")

    def test_gti_full_missing_loss_closes_transfer_directly(self):
        transfer = self._shipped_transfer("15")
        receive_transfer(
            key=uuid4(), user_id=self.receiver.pk, warehouse_id=self.destination.pk,
            transfer_id=transfer.pk, quantity="10", location_id=self.loc_dst.pk, document="REC-10",
        )
        diff = report_discrepancy(
            key=uuid4(), user_id=self.receiver.pk, warehouse_id=self.destination.pk,
            transfer_id=transfer.pk, kind="FALTANTE", quantity="5",
            document="ACTA-FALT-5", reason="Cinco pares extraviados",
        )
        resolve_discrepancy(
            key=uuid4(), user_id=self.chief.pk, warehouse_id=self.destination.pk,
            discrepancy_id=diff.pk, decision=TransferDiscrepancy.Resolution.LOSS,
            document="RES-FALT-5", reason="Cierre por faltante comprobado",
        )
        transfer.refresh_from_db()
        self.assertEqual(transfer.status, Transfer.Status.CLOSED_DIFF)
        self.assertEqual(transfer.in_transit, Decimal("0"))
        self.assertEqual(transfer.transit_value, Decimal("0"))
        self.assertEqual(transfer.received_value + transfer.lost_value, transfer.dispatched_value)

    def test_gti_surplus_receive_and_admin_close_and_permissions(self):
        # Caso 1: sobrante con ingreso al costo unitario de la GTI (10 BOB/par)
        transfer1 = self._shipped_transfer("20")
        receive_transfer(
            key=uuid4(), user_id=self.receiver.pk, warehouse_id=self.destination.pk,
            transfer_id=transfer1.pk, quantity="20", location_id=self.loc_dst.pk, document="REC-T1",
        )
        diff1 = report_discrepancy(
            key=uuid4(), user_id=self.receiver.pk, warehouse_id=self.destination.pk,
            transfer_id=transfer1.pk, kind="SOBRANTE", quantity="4",
            document="ACTA-SOB-1", reason="Cuatro pares extra en caja",
        )
        # Roles no autorizados rechazados en PL/SQL
        for bad_user, wh in [(self.receiver, self.destination), (self.chief_src_only, self.source), (self.manager, self.destination)]:
            with self.assertRaises(InventoryError):
                resolve_discrepancy(
                    key=uuid4(), user_id=bad_user.pk, warehouse_id=wh.pk,
                    discrepancy_id=diff1.pk, decision=TransferDiscrepancy.Resolution.ADMIN_CLOSE,
                    document="RES-NO", reason="Intento no autorizado",
                )
        resolved1 = resolve_discrepancy(
            key=uuid4(), user_id=self.chief.pk, warehouse_id=self.destination.pk,
            discrepancy_id=diff1.pk, decision=TransferDiscrepancy.Resolution.RECEIVE_SURPLUS,
            location_id=self.loc_dst.pk, document="RES-SOB-ING", reason="Se incorpora sobrante a destino",
        )
        self.assertEqual(resolved1.status, TransferDiscrepancy.Status.APPROVED)
        self.assertIsNotNone(resolved1.movement_id)
        self.assertEqual(resolved1.resolved_value, Decimal("40"))
        self.assertEqual(resolved1.movement.quantity, Decimal("4"))
        self.assertEqual(resolved1.movement.total_cost, Decimal("40"))
        transfer1.refresh_from_db()
        self.assertEqual(transfer1.status, Transfer.Status.RECEIVED)
        self.assertEqual(transfer1.received_quantity, Decimal("20"))
        self.assertEqual(Balance.objects.get(lot=self.lot, location=self.loc_dst).quantity, Decimal("44"))

        # Caso 2: sobrante con cierre administrativo sin movimiento
        transfer2 = self._shipped_transfer("10")
        receive_transfer(
            key=uuid4(), user_id=self.receiver.pk, warehouse_id=self.destination.pk,
            transfer_id=transfer2.pk, quantity="10", location_id=self.loc_dst.pk, document="REC-T2",
        )
        diff2 = report_discrepancy(
            key=uuid4(), user_id=self.receiver.pk, warehouse_id=self.destination.pk,
            transfer_id=transfer2.pk, kind="SOBRANTE", quantity="2",
            document="ACTA-SOB-2", reason="Dos pares sobrantes devueltos en camión",
        )
        before_movs = Movement.objects.count()
        resolved2 = resolve_discrepancy(
            key=uuid4(), user_id=self.chief.pk, warehouse_id=self.destination.pk,
            discrepancy_id=diff2.pk, decision=TransferDiscrepancy.Resolution.ADMIN_CLOSE,
            document="RES-SOB-ADM", reason="Devuelto físicamente a origen",
        )
        self.assertIsNone(resolved2.movement_id)
        self.assertEqual(Movement.objects.count(), before_movs)
        transfer2.refresh_from_db()
        self.assertEqual(transfer2.status, Transfer.Status.RECEIVED)

    def test_gti_resolve_rollback_on_python_failure(self):
        transfer = self._shipped_transfer("10")
        diff = report_discrepancy(
            key=uuid4(), user_id=self.receiver.pk, warehouse_id=self.destination.pk,
            transfer_id=transfer.pk, kind="SOBRANTE", quantity="2",
            document="ACTA-RB", reason="Prueba rollback",
        )
        before_ops = Operation.objects.count()
        with patch("inventory.transfers.TransferDiscrepancy.objects.select_related", side_effect=RuntimeError("Fallo simulado")):
            with self.assertRaises(RuntimeError):
                resolve_discrepancy(
                    key=uuid4(), user_id=self.chief.pk, warehouse_id=self.destination.pk,
                    discrepancy_id=diff.pk, decision=TransferDiscrepancy.Resolution.RECEIVE_SURPLUS,
                    location_id=self.loc_dst.pk, document="RES-RB", reason="Debe revertir",
                )
        transfer.refresh_from_db()
        diff.refresh_from_db()
        self.assertEqual(transfer.status, Transfer.Status.DIFFERENCE)
        self.assertEqual(diff.status, TransferDiscrepancy.Status.PENDING)
        self.assertEqual(Operation.objects.count(), before_ops)

    def test_lot_quality_transitions_audit_reservation_brake_and_terminal_rejected(self):
        # Ingresar lote en cuarentena: físico 50, disponible 0
        register_movement(
            key=uuid4(), user_id=self.sender.pk, warehouse_id=self.source.pk,
            lot_id=self.q_lot.pk, location_id=self.loc_src.pk, kind="ENTRADA",
            quantity="50", unit_cost="5", document="ING-Q",
        )
        self.assertEqual(Balance.objects.get(lot=self.q_lot, location=self.loc_src).available, 0)
        # Bodeguero y Gerente no pueden cambiar calidad
        for bad_user in (self.sender, self.manager):
            with self.assertRaisesMessage(InventoryError, "Solo jefatura"):
                change_lot_quality(
                    key=uuid4(), user_id=bad_user.pk, warehouse_id=self.source.pk,
                    lot_id=self.q_lot.pk, new_quality=Lot.Quality.FIT,
                    document="CAL-NO", reason="Sin permiso",
                )
        # Liberar cuarentena -> APTO
        rel_key = uuid4()
        ev1 = change_lot_quality(
            key=rel_key, user_id=self.chief.pk, warehouse_id=self.source.pk,
            lot_id=self.q_lot.pk, new_quality=Lot.Quality.FIT,
            document="INSP-01", reason="Inspección conforme",
        )
        self.assertEqual(ev1.previous_quality, Lot.Quality.QUARANTINE)
        self.assertEqual(ev1.new_quality, Lot.Quality.FIT)
        self.q_lot.refresh_from_db()
        self.assertEqual(self.q_lot.quality, Lot.Quality.FIT)
        self.assertEqual(Balance.objects.get(lot=self.q_lot, location=self.loc_src).available, Decimal("50"))
        # Idempotencia
        self.assertEqual(
            change_lot_quality(
                key=rel_key, user_id=self.chief.pk, warehouse_id=self.source.pk,
                lot_id=self.q_lot.pk, new_quality=Lot.Quality.FIT,
                document="INSP-01", reason="Inspección conforme",
            ).pk,
            ev1.pk,
        )
        # Freno ante reservas activas: reservar vía GTI impide pasar APTO -> CUARENTENA/RECHAZADO
        tr = create_transfer(
            key=uuid4(), user=self.chief, source_id=self.source.pk,
            destination_id=self.destination.pk, lot_id=self.q_lot.pk,
            location_id=self.loc_src.pk, quantity="10", document="SOL-Q",
        )
        reserve_transfer(key=uuid4(), user_id=self.sender.pk, warehouse_id=self.source.pk, transfer_id=tr.pk)
        with self.assertRaisesMessage(InventoryError, "reservas activas"):
            change_lot_quality(
                key=uuid4(), user_id=self.chief.pk, warehouse_id=self.source.pk,
                lot_id=self.q_lot.pk, new_quality=Lot.Quality.QUARANTINE,
                document="INSP-02", reason="Intento con reserva activa",
            )
        # Liberar reserva y rechazar lote -> terminal
        from .transfers import cancel_transfer
        cancel_transfer(user_id=self.chief.pk, warehouse_id=self.source.pk, transfer_id=tr.pk, reason="Liberar para cuarentena")
        ev2 = change_lot_quality(
            key=uuid4(), user_id=self.chief.pk, warehouse_id=self.source.pk,
            lot_id=self.q_lot.pk, new_quality=Lot.Quality.REJECTED,
            document="INSP-03", reason="Defecto definitivo",
        )
        self.assertEqual(ev2.new_quality, Lot.Quality.REJECTED)
        self.assertEqual(LotQualityEvent.objects.filter(lot=self.q_lot).count(), 2)
        with self.assertRaisesMessage(InventoryError, "terminal"):
            change_lot_quality(
                key=uuid4(), user_id=self.chief.pk, warehouse_id=self.source.pk,
                lot_id=self.q_lot.pk, new_quality=Lot.Quality.FIT,
                document="INSP-04", reason="Intento revertir rechazo",
            )

    def test_catalog_conservative_edits_and_deactivation_guards(self):
        # Producto con stock no puede desactivarse
        with self.assertRaisesMessage(CatalogError, "existencias"):
            update_product(
                product_id=self.product.pk, name="Calzado Editado", family="Calzado",
                manufacturable=True, size="40", color="Negro", perishable=False, active=False,
            )
        # Producto con BOM activa no puede perder manufacturable
        bom = create_bom(product=self.product, user=self.chief)
        add_bom_line(bom=bom, component=self.component, quantity=Decimal("1"))
        activate_bom(bom=bom)
        with self.assertRaisesMessage(CatalogError, "BOM activa"):
            update_product(
                product_id=self.product.pk, name="Calzado Editado", family="Calzado",
                manufacturable=False, size="40", color="Negro", perishable=False, active=True,
            )
        # Producto sin stock ni documentos sí puede editarse y desactivarse
        idle_product = Product.objects.create(
            sku="CG-IDLE", name="Producto Libre", family="Insumos", unit="UNIDAD", quantity_step=1,
        )
        updated = update_product(
            product_id=idle_product.pk, name="Producto Libre Editado", family="Accesorios",
            manufacturable=False, size="", color="Gris", perishable=False, active=False,
        )
        self.assertEqual(updated.sku, "CG-IDLE")
        self.assertEqual(updated.name, "Producto Libre Editado")
        self.assertFalse(updated.active)

        # Producto con OC abierta no puede desactivarse
        po = create_purchase_order(warehouse=self.source, supplier=self.supplier, user=self.chief)
        idle_product.active = True
        idle_product.save(update_fields=["active"])
        add_purchase_line(order=po, product=idle_product, quantity=Decimal("5"), unit_cost=Decimal("2"))
        with self.assertRaisesMessage(CatalogError, "órdenes de compra abiertas"):
            update_product(
                product_id=idle_product.pk, name="Producto Libre Editado", family="Accesorios",
                manufacturable=False, size="", color="Gris", perishable=False, active=False,
            )

        # Ubicación con saldo bloqueada; ubicación vacía sí se desactiva y reactiva
        with self.assertRaisesMessage(CatalogError, "saldo físico"):
            toggle_location_active(location_id=self.loc_src.pk, warehouse_id=self.source.pk, active=False)
        toggled = toggle_location_active(location_id=self.loc_empty.pk, warehouse_id=self.source.pk, active=False)
        self.assertFalse(toggled.active)
        toggled = toggle_location_active(location_id=self.loc_empty.pk, warehouse_id=self.source.pk, active=True)
        self.assertTrue(toggled.active)

        # Proveedor editable sin cambiar código
        sup = update_supplier(
            supplier_id=self.supplier.pk, name="Proveedor Core Actualizado",
            active=False, lead_time_days=9, contact="Contacto actualizado",
        )
        self.assertEqual(sup.code, "CG-PROV")
        self.assertEqual(sup.lead_time_days, 9)
        self.assertFalse(sup.active)

    def test_views_for_resolution_quality_catalog_password_and_removed_design(self):
        # /diseno/ retirado (404)
        self.client.force_login(self.chief)
        self.assertEqual(self.client.get("/diseno/").status_code, 404)

        # Cambio de contraseña propio para Bodeguero
        self.client.force_login(self.sender)
        url_pwd = reverse("account_password")
        self.assertEqual(self.client.get(f"{url_pwd}?warehouse={self.source.pk}").status_code, 200)
        resp = self.client.post(url_pwd, {
            "warehouse": self.source.pk,
            "old_password": "Clave-inicial-2026",
            "new_password1": "Nueva-Clave-2026!",
            "new_password2": "Nueva-Clave-2026!",
        })
        self.assertEqual(resp.status_code, 302)
        self.assertIsNotNone(authenticate(username="cg-bodega-cba", password="Nueva-Clave-2026!"))
        # Bodeguero no puede editar catálogo ni cambiar calidad
        self.assertEqual(self.client.get(reverse("product_edit", args=[self.product.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("lot_quality", args=[self.q_lot.pk])).status_code, 403)

        # Jefatura resuelve diferencia GTI vía vista con revisión y confirmación
        transfer = self._shipped_transfer("10")
        diff = report_discrepancy(
            key=uuid4(), user_id=self.receiver.pk, warehouse_id=self.destination.pk,
            transfer_id=transfer.pk, kind="FALTANTE", quantity="3",
            document="ACTA-UI-1", reason="Tres faltantes",
        )
        self.client.force_login(self.chief)
        resolve_url = reverse("transfer_resolve", args=[transfer.pk, diff.pk])
        self.assertEqual(self.client.get(f"{resolve_url}?warehouse={self.destination.pk}").status_code, 200)
        r_key = str(uuid4())
        preview = self.client.post(resolve_url, {
            "warehouse": self.destination.pk, "key": r_key,
            "decision": TransferDiscrepancy.Resolution.LOSS,
            "document": "RES-UI-1", "reason": "Pérdida verificada",
        })
        self.assertEqual(preview.status_code, 200)
        self.assertContains(preview, "Confirmar resolución")
        done = self.client.post(resolve_url, {
            "warehouse": self.destination.pk, "key": r_key,
            "decision": TransferDiscrepancy.Resolution.LOSS,
            "document": "RES-UI-1", "reason": "Pérdida verificada", "confirm": "yes",
        })
        self.assertEqual(done.status_code, 302)
        transfer.refresh_from_db()
        self.assertEqual(transfer.lost_quantity, Decimal("3"))
        self.assertEqual(transfer.status, Transfer.Status.IN_TRANSIT)

        # Jefatura libera cuarentena desde vista
        q_url = reverse("lot_quality", args=[self.q_lot.pk])
        q_key = str(uuid4())
        q_done = self.client.post(q_url, {
            "warehouse": self.source.pk, "key": q_key,
            "new_quality": Lot.Quality.FIT,
            "document": "LAB-UI-1", "reason": "Lote aprobado", "confirm": "yes",
        })
        self.assertEqual(q_done.status_code, 302)
        self.q_lot.refresh_from_db()
        self.assertEqual(self.q_lot.quality, Lot.Quality.FIT)

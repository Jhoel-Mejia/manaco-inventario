"""Carga de presentación. Usa el mismo circuito de la aplicación para mover stock."""
from datetime import timedelta
from decimal import Decimal
import os
from uuid import NAMESPACE_URL, uuid5

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone

from inventory.catalog import change_lot_quality
from inventory.completions import declare_production, receive_production
from inventory.control import calibrate_policy, evaluate_policy
from inventory.control_simulation import save_simulation
from inventory.models import Assignment, Location, Lot, Operation, Product, Supplier, Warehouse
from inventory.production import (activate_bom, add_bom_line, authorize_work_order, create_bom,
                                  create_work_order, deliver_material, reserve_material)
from inventory.purchasing import add_purchase_line, approve_purchase_order, create_purchase_order, receive_purchase_line
from inventory.services import register_movement
from inventory.transfers import (create_transfer, dispatch_transfer, receive_transfer, report_discrepancy,
                                 reserve_transfer, resolve_discrepancy)


def key(document):
    return uuid5(NAMESPACE_URL, f"manaco/presentacion/v1/{document}")


PRODUCTS = (
    ("CU-NGR-DM2", "Cuero negro flor corregida", "Materia prima", "DM2", ".0001", False, False, "340", "220", "1.85"),
    ("SUE-GOM-39", "Suela de goma antideslizante 39", "Componentes", "PAR", "1", False, False, "240", "96", "15.40"),
    ("SUE-GOM-40", "Suela de goma antideslizante 40", "Componentes", "PAR", "1", False, False, "180", "75", "15.40"),
    ("ADH-PU-01", "Adhesivo de poliuretano", "Insumos químicos", "LITRO", ".0001", False, True, "54", "24", "46.80"),
    ("COR-NEG-100", "Cordón negro 100 cm", "Componentes", "PAR", "1", False, False, "160", "80", "3.60"),
    ("EMP-STD-01", "Caja de cartón reforzada", "Empaque", "UNIDAD", "1", False, False, "7", "20", "4.20"),
    ("CAL-SEG-39", "Calzado de seguridad · talla 39", "Seguridad industrial", "PAR", "1", True, False, "47", "58", "111.30"),
    ("CAL-SEG-40", "Calzado de seguridad · talla 40", "Seguridad industrial", "PAR", "1", True, False, "62", "34", "114.20"),
    ("CAL-ESC-38", "Calzado escolar negro · talla 38", "Escolar", "PAR", "1", False, False, "125", "92", "87.50"),
)

LOCATION_CODES = ("MP-A01-N01", "MP-A02-N01", "PT-B01-N01", "PT-B02-N01", "QC-C01-N01", "INS-D01-N01")


class Command(BaseCommand):
    help = "Carga el circuito de presentación en TEST o en una instalación nueva de presentación."

    @transaction.atomic
    def handle(self, **options):
        with connection.cursor() as cursor:
            cursor.execute("SELECT USER, SYS_CONTEXT('USERENV','CURRENT_SCHEMA') FROM DUAL")
            user, schema = cursor.fetchone()
            presentation = (user == schema == "MANACO_OWNER"
                            and connection.settings_dict["NAME"] == "127.0.0.1:15211/FREEPDB1")
            if user != schema or (user != "MANACO_TEST" and not presentation):
                raise CommandError("La carga requiere MANACO_TEST o la instalación aislada de presentación.")
            cursor.execute("LOCK TABLE INV_WAREHOUSE IN EXCLUSIVE MODE WAIT 5")
        if Operation.objects.filter(pk=key("AP-CBA-01")).exists():
            self.stdout.write("La carga de presentación ya está registrada.")
            return
        if Warehouse.objects.filter(code__in=("CBA", "SCZ")).exists() or (presentation and Warehouse.objects.exists()):
            raise CommandError("Los almacenes de presentación deben estar libres para la primera carga.")
        password = os.environ.get("MANACO_PRESENTATION_PASSWORD")
        if not password:
            raise CommandError("Inicia la carga desde la herramienta local de presentación.")

        cba = Warehouse.objects.create(code="CBA", city="Cochabamba", name="Almacén Cochabamba")
        scz = Warehouse.objects.create(code="SCZ", city="Santa Cruz", name="Almacén Santa Cruz")
        locations = {warehouse.code: {code: Location.objects.create(warehouse=warehouse, code=code)
                                     for code in LOCATION_CODES} for warehouse in (cba, scz)}
        users = self._users(cba, scz, password)
        products, lots = self._stock(cba, scz, locations, users)
        chemistry = Supplier.objects.create(code="PRO-QA-01", name="Química Andina Industrial",
                                            lead_time_days=7, contact="Área de despachos")
        packaging = Supplier.objects.create(code="PRO-EM-02", name="Empaques Valle Central",
                                            lead_time_days=6, contact="Área comercial")
        adhesive = self._purchase(cba, locations[cba.code], users, chemistry, products["ADH-PU-01"])
        finished = self._production(cba, locations[cba.code], users, products, lots, adhesive)
        self._transfers(cba, scz, locations, users, lots, finished)
        self._control(cba, users["jefatura"], products, packaging)
        self.stdout.write(self.style.SUCCESS("Carga terminada: dos almacenes, compras, fabricación, GTI y reposición."))

    def _users(self, cba, scz, password):
        users = {}
        for username, name, role, warehouses in (
            ("bodega.cba", "Bodega Cochabamba", Assignment.Role.OPERATOR, (cba,)),
            ("bodega.scz", "Bodega Santa Cruz", Assignment.Role.OPERATOR, (scz,)),
            ("jefatura", "Jefatura de Almacenes", Assignment.Role.CHIEF, (cba, scz)),
            ("supervisor", "Supervisión de Producción", Assignment.Role.SUPERVISOR, (cba,)),
            ("consulta", "Gerencia de Operaciones", Assignment.Role.MANAGER, (cba, scz)),
        ):
            user, created = get_user_model().objects.get_or_create(username=username, defaults={"first_name": name})
            if created:
                user.set_password(password)
                user.save(update_fields=["password"])
            for warehouse in warehouses:
                Assignment.objects.create(user=user, warehouse=warehouse, role=role)
            users[username] = user
        return users

    def _stock(self, cba, scz, locations, users):
        products, lots = {}, {}
        for index, spec in enumerate(PRODUCTS, start=1):
            sku, name, family, unit, step, manufacture, perishable, opening_cba, opening_scz, cost = spec
            product = Product.objects.create(sku=sku, name=name, family=family, unit=unit,
                quantity_step=Decimal(step), manufacturable=manufacture, perishable=perishable)
            products[sku] = product
            for warehouse, amount in ((cba, opening_cba), (scz, opening_scz)):
                node = warehouse.code
                lot = Lot.objects.create(product=product, code=f"{node}-L{index:03}-01",
                    expires_on=timezone.localdate() + timedelta(days=180) if perishable else None)
                location = "PT-B01-N01" if sku.startswith("CAL-") else "MP-A01-N01"
                doc = f"AP-{node}-{index:02}"
                register_movement(key=key(doc), user_id=users[f"bodega.{node.lower()}"].pk,
                    warehouse_id=warehouse.pk, lot_id=lot.pk, location_id=locations[node][location].pk,
                    kind="ENTRADA", quantity=amount, unit_cost=cost, document=doc,
                    note="Saldo de apertura por ubicación.")
                lots[(node, sku)] = lot
        return products, lots

    def _purchase(self, warehouse, locations, users, supplier, product):
        chief, worker = users["jefatura"], users["bodega.cba"]
        order = create_purchase_order(warehouse=warehouse, supplier=supplier, user=chief,
            expected_on=timezone.localdate() + timedelta(days=4), notes="Reposición de adhesivo para fabricación.")
        line = add_purchase_line(order=order, product=product, quantity="150", unit_cost="44.80")
        approve_purchase_order(order=order, user=chief)
        receive_purchase_line(key=key("REC-CBA-031"), user_id=worker.pk, warehouse_id=warehouse.pk,
            order_id=order.pk, line_id=line.pk, quantity="80", lot_code="ADH-2417",
            expires_on=timezone.localdate() + timedelta(days=240), quality=Lot.Quality.QUARANTINE,
            location_id=locations["MP-A02-N01"].pk, document="REC-CBA-031")
        lot = Lot.objects.get(product=product, code="ADH-2417")
        change_lot_quality(key=key("CAL-CBA-017"), user_id=chief.pk, warehouse_id=warehouse.pk,
            lot_id=lot.pk, new_quality=Lot.Quality.FIT, document="CAL-CBA-017",
            reason="Inspección de recepción conforme. Se autoriza el uso en fabricación.")
        return lot

    def _production(self, warehouse, locations, users, products, lots, adhesive):
        chief, worker, supervisor = users["jefatura"], users["bodega.cba"], users["supervisor"]
        components = {"CU-NGR-DM2": "0.8", "SUE-GOM-39": "1", "ADH-PU-01": "0.06", "COR-NEG-100": "1"}
        finished = products["CAL-SEG-39"]
        bom = create_bom(product=finished, user=chief)
        for sku, amount in components.items():
            add_bom_line(bom=bom, component=products[sku], quantity=amount)
        activate_bom(bom=bom)
        orders = []
        for quantity, sequence in ((24, "07"), (16, "08")):
            order = create_work_order(warehouse=warehouse, product=finished, quantity=quantity,
                                      user=supervisor, notes=f"Fabricación planificada · turno {sequence}.")
            authorize_work_order(order=order, user=chief)
            reservations = []
            for index, material in enumerate(order.materials.select_related("product").order_by("pk"), start=1):
                sku = material.product.sku
                lot = adhesive if sku == "ADH-PU-01" else lots[(warehouse.code, sku)]
                location = "MP-A02-N01" if lot == adhesive else "MP-A01-N01"
                reservation = reserve_material(key=key(f"RES-{sequence}-{index}"),
                    user_id=worker.pk, warehouse_id=warehouse.pk, order_id=order.pk, material_id=material.pk,
                    lot_id=lot.pk, location_id=locations[location].pk, quantity=material.required_quantity)
                reservations.append((index, reservation))
            for index, reservation in reservations if sequence == "07" else reservations[:1]:
                doc = f"VALE-{sequence}-{index:02}"
                deliver_material(key=key(doc), user_id=worker.pk, warehouse_id=warehouse.pk, order_id=order.pk,
                    reservation_id=reservation.pk, quantity=reservation.quantity, document=doc)
            orders.append(order)
        completion = declare_production(key=key("DEC-CBA-007"), user_id=supervisor.pk, warehouse_id=warehouse.pk,
            order_id=orders[0].pk, quantity="24", document="DEC-CBA-007", consumption_confirmed=True)
        receipt = receive_production(key=key("PT-CBA-007"), user_id=worker.pk, warehouse_id=warehouse.pk,
            completion_id=completion.pk, lot_code="PT-CBA-007", location_id=locations["PT-B02-N01"].pk,
            document="PT-CBA-007", inspection_note="Inspección visual y de empaque conforme.", inspected=True)
        return receipt.movement.lot

    def _transfers(self, cba, scz, locations, users, lots, finished):
        for source, destination, lot, amount, receive, source_location, number in (
            (cba, scz, finished, "8", "6", "PT-B02-N01", "042"),
            (scz, cba, lots[("SCZ", "CAL-SEG-40")], "10", "4", "PT-B01-N01", "043"),
        ):
            origin = users[f"bodega.{source.code.lower()}"]
            target = users[f"bodega.{destination.code.lower()}"]
            request = f"SOL-GTI-{number}"
            transfer = create_transfer(key=key(request), user=users["jefatura"], source_id=source.pk,
                destination_id=destination.pk, lot_id=lot.pk, location_id=locations[source.code][source_location].pk,
                quantity=amount, document=request)
            reserve_transfer(key=key(f"RES-GTI-{number}"), user_id=origin.pk, warehouse_id=source.pk, transfer_id=transfer.pk)
            dispatch_transfer(key=key(f"DSP-GTI-{number}"), user_id=origin.pk, warehouse_id=source.pk,
                transfer_id=transfer.pk, document=f"DSP-GTI-{number}")
            receive_transfer(key=key(f"REC-GTI-{number}"), user_id=target.pk, warehouse_id=destination.pk,
                transfer_id=transfer.pk, quantity=receive, location_id=locations[destination.code]["PT-B01-N01"].pk,
                document=f"REC-GTI-{number}")
            if number == "042":
                difference = report_discrepancy(key=key("ACT-GTI-042"), user_id=target.pk,
                    warehouse_id=destination.pk, transfer_id=transfer.pk, kind="DANADO", quantity="2",
                    document="ACT-GTI-042", reason="Dos pares con daño confirmado durante la recepción.")
                resolve_discrepancy(key=key("RES-ACT-042"), user_id=users["jefatura"].pk,
                    warehouse_id=destination.pk, discrepancy_id=difference.pk, decision="PERDIDA_TRANSITO",
                    document="RES-ACT-042", reason="Pérdida en tránsito aprobada por inspección.")

    def _control(self, warehouse, chief, products, supplier):
        for sku, daily, initial in (("EMP-STD-01", "4", "7"), ("ADH-PU-01", "9", "132")):
            calibration = calibrate_policy(key=key(f"CALIB-{sku}"), user=chief, warehouse_id=warehouse.pk,
                product_id=products[sku].pk, parameters={"daily_demand": daily, "lead_time": str(supplier.lead_time_days),
                "daily_deviation": "2", "lead_deviation": "1", "z": "1.65", "annual_demand": "1800",
                "order_cost": "50", "holding_cost": "8"},
                source_notes="Estimación inicial para el horizonte de reposición. Revisar al cierre de mes.")
            evaluate_policy(user_id=chief.pk, policy_id=calibration.policy_id)
            if sku == "EMP-STD-01":
                save_simulation(key=key("SIM-EMP-01"), user=chief, calibration_id=calibration.pk,
                    days=28, initial_stock=initial, seed=42)

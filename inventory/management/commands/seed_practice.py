"""Escenario aditivo de orientación; nunca reorganiza stock o recetas existentes."""
from datetime import timedelta
from decimal import Decimal
import json
from uuid import NAMESPACE_URL, uuid5

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone

from inventory.models import Assignment, BillOfMaterials, Location, Lot, Movement, Product, Warehouse
from inventory.production import activate_bom, add_bom_line, create_bom
from inventory.services import register_movement

LOCATIONS = ["Z-MP / E-01 / N-01", "Z-MP / E-01 / N-02",
    "Z-COMP / E-01 / N-01", "Z-COMP / E-02 / N-01",
    "Z-QUIM / E-01 / N-01", "Z-QUIM / E-01 / N-02",
    "Z-PT / E-01 / N-01", "Z-PT / E-02 / N-01"]

# Cantidades, costes y recetas son sintéticos; no describen procesos de MANACO.
PRODUCTS = [
    ("CUERO", "Cuero negro · demo guiada", "Materia prima", "DM2", ".0001", "", False, False),
    ("ADH", "Adhesivo · demo guiada", "Químicos", "LITRO", ".0001", "", True, False),
    ("SUELA-40", "Suelas talla 40 · demo guiada", "Componentes", "PAR", "1", "40", False, False),
    ("SUELA-41", "Suelas talla 41 · demo guiada", "Componentes", "PAR", "1", "41", False, False),
    ("CALZ-40", "Calzado talla 40 · demo guiada", "Calzado terminado", "PAR", "1", "40", False, True),
    ("CALZ-41", "Calzado talla 41 · demo guiada", "Calzado terminado", "PAR", "1", "41", False, True),
]
# Producto, ubicación, CBA/SCZ, coste unitario, lote, días de vencimiento.
ENTRIES = [
    ("CUERO", 0, ("240", "100"), "1.85", "01", None),
    ("CUERO", 1, ("40", "30"), "1.85", "02", None),
    ("SUELA-40", 2, ("30", "12"), "14.50", "01", None),
    ("SUELA-41", 3, ("24", "10"), "15", "01", None),
    ("ADH", 4, ("10", "4"), "48", "01", 180),
    ("ADH", 5, ("4", "2"), "48", "02", 365),
    ("CALZ-40", 6, ("8", "5"), "110", "01", None),
    ("CALZ-41", 7, ("6", "4"), "115", "01", None),
]


class Command(BaseCommand):
    help = "Añade demo guiada: seis SKU, ubicaciones, lotes, entradas y dos BOM; no borra ni repone datos al repetir."

    @transaction.atomic
    def handle(self, **options):
        with connection.cursor() as cursor:
            cursor.execute("SELECT USER,SYS_CONTEXT('USERENV','CURRENT_SCHEMA') FROM DUAL")
            user, schema = cursor.fetchone()
        if user not in {"MANACO_OWNER", "MANACO_TEST"} or user!=schema:
            raise CommandError("Carga permitida solo como propietario de MANACO_OWNER o MANACO_TEST.")
        try:
            # Serializa dos cargas simultáneas sin bloquear los saldos anteriores.
            warehouses = [Warehouse.objects.select_for_update().get(code=code, active=True)
                for code in ("DEMO-CBA", "DEMO-SCZ")]
            chief = get_user_model().objects.get(username="jefatura", is_active=True)
            workers = [get_user_model().objects.get(username=name, is_active=True)
                for name in ("bodega.cba", "bodega.scz")]
        except (Warehouse.DoesNotExist, get_user_model().DoesNotExist) as exc:
            raise CommandError("Faltan los almacenes/cuentas iniciales de demostración. No se modificaron datos.") from exc
        for warehouse, worker in zip(warehouses, workers):
            if not Assignment.objects.filter(user=worker, warehouse=warehouse, role="BODEGUERO").exists():
                raise CommandError("La cuenta de bodega no tiene su asignación de demostración.")
        stats = dict(products=0, locations=0, lots=0, entries=0, recipes=0)
        products = {}
        for short, name, family, unit, step, size, perishable, manufacturable in PRODUCTS:
            defaults = dict(name=name, family=family, unit=unit, quantity_step=Decimal(step), size=size,
                color="Negro" if short!="ADH" else "", perishable=perishable, manufacturable=manufacturable, active=True)
            product, created = Product.objects.get_or_create(sku="DEMO-GUIA-"+short, defaults=defaults)
            if not created and any(getattr(product, key)!=value for key, value in defaults.items()):
                raise CommandError(f"El SKU {product.sku} ya tiene otros datos. Se conserva; carga revertida.")
            products[short] = product
            stats["products"] += int(created)
        for index, (warehouse, worker) in enumerate(zip(warehouses, workers)):
            places = []
            for code in LOCATIONS:
                place, created = Location.objects.get_or_create(warehouse=warehouse, code=code)
                if not place.active:
                    raise CommandError(f"La ubicación {code} está inactiva; no se modifica.")
                places.append(place)
                stats["locations"] += int(created)
            tag = warehouse.code.removeprefix("DEMO-")
            for short, place_index, amounts, cost, lot_number, days in ENTRIES:
                lot, created = Lot.objects.get_or_create(product=products[short], code=f"DEMO-GUIA-{tag}-{lot_number}",
                    defaults={"expires_on":timezone.localdate()+timedelta(days=days) if days else None})
                stats["lots"] += int(created)
                key = str(uuid5(NAMESPACE_URL, f"manaco/demo-guiada/v1/{tag}/{short}/{lot_number}"))
                already = Movement.objects.filter(operation_id=key).exists()
                register_movement(key=key, user_id=worker.pk, warehouse_id=warehouse.pk,
                    lot_id=lot.pk, location_id=places[place_index].pk, kind="ENTRADA",
                    quantity=amounts[index], unit_cost=cost, document="DEMO-GUIA-APERTURA",
                    note="Cantidad y coste ficticios de práctica; no son existencias verificadas de MANACO.")
                stats["entries"] += int(not already)
        for size in ("40", "41"):
            product = products["CALZ-"+size]
            # Una receta modificada por el usuario no se reactiva ni reemplaza.
            if BillOfMaterials.objects.filter(product=product).exists():
                continue
            bom = create_bom(product=product, user=chief)
            for component, quantity in [("CUERO", "10"), ("SUELA-"+size, "1"), ("ADH", ".02")]:
                add_bom_line(bom=bom, component=products[component], quantity=quantity)
            activate_bom(bom=bom)
            stats["recipes"] += 1
        self.stdout.write("Demo guiada añadida sin sustituir datos previos: "+json.dumps(stats))

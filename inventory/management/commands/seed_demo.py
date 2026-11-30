"""Datos de demostración: nunca importa la semilla original como hechos de fábrica."""
import json
from datetime import timedelta
from decimal import Decimal
from uuid import uuid5, NAMESPACE_URL
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone
from inventory.models import Warehouse, Location, Product, Lot, Assignment, Movement, Supplier
from inventory.services import register_movement


class Command(BaseCommand):
    help = "Crea cuentas y datos ficticios identificados; se puede repetir sin duplicar aperturas."

    @transaction.atomic
    def handle(self, **options):
        password = json.loads((settings.BASE_DIR / ".runtime/local.json").read_text())["demo"]
        cba, _ = Warehouse.objects.get_or_create(code="DEMO-CBA", defaults={"name": "Almacén Cochabamba", "city": "Cochabamba"})
        scz, _ = Warehouse.objects.get_or_create(code="DEMO-SCZ", defaults={"name": "Almacén Santa Cruz", "city": "Santa Cruz"})
        loc, _ = Location.objects.get_or_create(warehouse=cba, code="Z-A / E-01 / N-01")
        Location.objects.get_or_create(warehouse=scz, code="Z-A / E-01 / N-01")
        Supplier.objects.get_or_create(code="DEMO-PROV", defaults={
            "name": "Proveedor de demostración", "lead_time_days": 5, "contact": "Contacto sintético"})
        users = {}
        for username, role, warehouse, first_name in [
            ("bodega.cba", "BODEGUERO", cba, "Bodega Cochabamba"),
            ("bodega.scz", "BODEGUERO", scz, "Bodega Santa Cruz"),
            ("jefatura", "JEFE", cba, "Jefatura"),
            ("consulta", "GERENTE", cba, "Consulta"),
            ("supervisor", "SUPERVISOR", cba, "Supervisor")]:
            user, created = get_user_model().objects.get_or_create(username=username, defaults={"first_name": first_name})
            if created:
                user.set_password(password)
                user.save(update_fields=["password"])
            Assignment.objects.get_or_create(user=user, warehouse=warehouse, defaults={"role": role})
            users[username] = user
        for username in ["jefatura", "consulta"]:
            Assignment.objects.get_or_create(user=users[username], warehouse=scz, defaults={"role": "JEFE" if username == "jefatura" else "GERENTE"})
        get_user_model().objects.filter(username="supervisor", first_name="Supervisor de Producción").update(first_name="Supervisor")
        examples = [
            ("DEMO-CUERO", "Cuero negro · ejemplo", "Materia prima", "DM2", ".0001", "1250", "1.85"),
            ("DEMO-SUELA-39", "Suela escolar · talla 39", "Componentes", "PAR", "1", "120", "14.50"),
            ("DEMO-ADHESIVO", "Adhesivo · ejemplo", "Químicos", "LITRO", ".0001", "130", "48"),
            ("DEMO-CALZ-39", "Calzado escolar · talla 39", "Calzado terminado", "PAR", "1", "450", "110"),
        ]
        for sku, name, family, unit, step, quantity, cost in examples:
            product, _ = Product.objects.get_or_create(sku=sku, defaults={"name": name, "family": family,
                "unit": unit, "quantity_step": Decimal(step), "size": "39" if "39" in sku else "", "color": "Negro" if "ADHESIVO" not in sku else "", "perishable": unit == "LITRO", "manufacturable": sku == "DEMO-CALZ-39"})
            lot, _ = Lot.objects.get_or_create(product=product, code="DEMO-APERTURA", defaults={"expires_on": timezone.localdate() + timedelta(days=365) if product.perishable else None})
            key = str(uuid5(NAMESPACE_URL, "manaco-academico-i1/" + sku))
            if not Movement.objects.filter(operation_id=key).exists():
                register_movement(key=key, user_id=users["bodega.cba"].id, warehouse_id=cba.id,
                    lot_id=lot.id, location_id=loc.id, kind="ENTRADA", quantity=quantity,
                    unit_cost=cost, document="APERTURA-DEMO", note="Saldo y costo sintéticos para demostración.")
        self.stdout.write(self.style.SUCCESS("Datos de demostración preparados; cuentas: bodega.cba, bodega.scz, jefatura, consulta, supervisor."))

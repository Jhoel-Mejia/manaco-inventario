"""Quita etiquetas «académico» de los datos de demostración existentes.

Es una migración de datos, no de esquema. Conserva IDs, saldos, movimientos y
permisos; solo renombra etiquetas visibles creadas por la semilla. Los
movimientos históricos conservan su clave de idempotencia y su fecha.
"""
from uuid import NAMESPACE_URL, uuid5

from django.conf import settings
from django.db import migrations


DEMO_SKUS = ["DEMO-CUERO", "DEMO-SUELA-39", "DEMO-ADHESIVO", "DEMO-CALZ-39"]
OLD_DOCUMENT = "APERTURA-ACADEMICA"
NEW_DOCUMENT = "APERTURA-DEMO"


def _movement_keys():
    return [str(uuid5(NAMESPACE_URL, "manaco-academico-i1/" + sku)) for sku in DEMO_SKUS]


def clean_labels(apps, schema_editor):
    Warehouse = apps.get_model("inventory", "Warehouse")
    Product = apps.get_model("inventory", "Product")
    Movement = apps.get_model("inventory", "Movement")
    User = apps.get_model(*settings.AUTH_USER_MODEL.split("."))

    Warehouse.objects.filter(code="DEMO-CBA", name="Almacén académico Cochabamba").update(name="Almacén Cochabamba")
    Warehouse.objects.filter(code="DEMO-SCZ", name="Almacén académico Santa Cruz").update(name="Almacén Santa Cruz")
    User.objects.filter(username="jefatura", first_name="Jefatura académica").update(first_name="Jefatura")
    User.objects.filter(username="consulta", first_name="Consulta académica").update(first_name="Consulta")
    Product.objects.filter(sku="DEMO-CUERO", name="Cuero negro · ejemplo académico").update(name="Cuero negro · ejemplo")
    Product.objects.filter(sku="DEMO-ADHESIVO", name="Adhesivo · ejemplo académico").update(name="Adhesivo · ejemplo")
    Movement.objects.filter(operation_id__in=_movement_keys(), document=OLD_DOCUMENT).update(document=NEW_DOCUMENT)


def restore_labels(apps, schema_editor):
    Warehouse = apps.get_model("inventory", "Warehouse")
    Product = apps.get_model("inventory", "Product")
    Movement = apps.get_model("inventory", "Movement")
    User = apps.get_model(*settings.AUTH_USER_MODEL.split("."))

    Warehouse.objects.filter(code="DEMO-CBA", name="Almacén Cochabamba").update(name="Almacén académico Cochabamba")
    Warehouse.objects.filter(code="DEMO-SCZ", name="Almacén Santa Cruz").update(name="Almacén académico Santa Cruz")
    User.objects.filter(username="jefatura", first_name="Jefatura").update(first_name="Jefatura académica")
    User.objects.filter(username="consulta", first_name="Consulta").update(first_name="Consulta académica")
    Product.objects.filter(sku="DEMO-CUERO", name="Cuero negro · ejemplo").update(name="Cuero negro · ejemplo académico")
    Product.objects.filter(sku="DEMO-ADHESIVO", name="Adhesivo · ejemplo").update(name="Adhesivo · ejemplo académico")
    Movement.objects.filter(operation_id__in=_movement_keys(), document=NEW_DOCUMENT).update(document=OLD_DOCUMENT)


class Migration(migrations.Migration):
    dependencies = [("inventory", "0002_packages")]
    operations = [migrations.RunPython(clean_labels, restore_labels)]

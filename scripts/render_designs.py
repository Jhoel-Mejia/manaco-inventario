"""Bocetos HTML locales de la misma pantalla, sin conectar a la base de datos."""
import os
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace
from decimal import Decimal
from local import ROOT, environment

sys.path.insert(0, str(ROOT))
os.environ.update(environment())
import django
django.setup()
from django.core.paginator import Paginator
from django.template.loader import render_to_string
from django.test import RequestFactory
from inventory.models import Warehouse, Product, Lot, Location, Balance

out = ROOT / ".runtime/design"
(out / "static").mkdir(parents=True, exist_ok=True)
for asset in ["app.css", "app.js", "favicon.svg"]:
    shutil.copyfile(ROOT / "static" / asset, out / "static" / asset)
warehouse = Warehouse(pk=1, code="DEMO-CBA", name="Almacén Cochabamba", city="Cochabamba")
location = Location(pk=1, warehouse=warehouse, code="Z-A / E-01 / N-01")
balances = []
for i, (name, sku, unit, quantity) in enumerate([
    ("Cuero negro · ejemplo", "DEMO-CUERO", "DM2", "1250"),
    ("Suela escolar · talla 39", "DEMO-SUELA-39", "PAR", "120"),
    ("Adhesivo · ejemplo", "DEMO-ADHESIVO", "LITRO", "130"),
    ("Calzado escolar · talla 39", "DEMO-CALZ-39", "PAR", "450")], start=1):
    product = Product(pk=i, name=name, sku=sku, unit=unit)
    lot = Lot(pk=i, product=product, code="DEMO-APERTURA")
    balances.append(Balance(pk=i, lot=lot, location=location, quantity=Decimal(quantity), reserved=Decimal(0)))
request = RequestFactory().get("/")
request.user = SimpleNamespace(username="bodega.cba", first_name="Bodega Cochabamba", is_authenticated=True)
request.resolver_match = SimpleNamespace(url_name="stock")
for variant in ["calida", "definida", "sobria"]:
    html = render_to_string("inventory/stock.html", {
        "warehouse": warehouse, "warehouses": [warehouse], "role": "Bodeguero",
        "can_write": True, "look": variant, "page": Paginator(balances, 20).page(1),
        "product_count": 4, "lot_count": 4, "movement_count": 4, "prototype": True,
    }, request=request)
    (out / f"{variant}.html").write_text(html)
print("Bocetos generados en .runtime/design: calida.html, definida.html y sobria.html.")

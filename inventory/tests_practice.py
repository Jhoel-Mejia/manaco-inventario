"""Carga guiada aditiva y recepción: pruebas funcionales exclusivamente en TEST."""
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command, CommandError
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.utils import timezone

from .completion_forms import ReceiveProductionForm
from .models import Balance, BillOfMaterials, Location, Lot, Movement, Product, Warehouse
from .production import create_bom, add_bom_line, activate_bom
from .services import register_movement


class ReceptionExpiryTests(SimpleTestCase):
    def form(self, perishable=False):
        return ReceiveProductionForm(warehouse=Warehouse(pk=1), product=Product(perishable=perishable))

    def test_footwear_allows_blank_but_perishable_requires_expiry(self):
        form=self.form()
        self.assertIsNone(form.fields["expires_on"].clean(""))
        with self.assertRaises(ValidationError):
            self.form(True).fields["expires_on"].clean("")

    def test_provided_expiry_must_be_future_for_either_product(self):
        for perishable in (False, True):
            form=self.form(perishable)
            for value in (timezone.localdate(), timezone.localdate()-timedelta(days=1)):
                form.cleaned_data={"expires_on":value}
                with self.assertRaises(ValidationError):
                    form.clean_expires_on()
            tomorrow=timezone.localdate()+timedelta(days=1)
            form.cleaned_data={"expires_on":tomorrow}
            self.assertEqual(form.clean_expires_on(),tomorrow)


@override_settings(ALLOWED_HOSTS=["testserver"])
class PracticeDataTests(TransactionTestCase):
    def setUp(self):
        call_command("seed_demo",stdout=StringIO())
        self.warehouse=Warehouse.objects.get(code="DEMO-CBA")
        self.chief=get_user_model().objects.get(username="jefatura")
        self.worker=get_user_model().objects.get(username="bodega.cba")

    def seed(self):
        call_command("seed_practice",stdout=StringIO())

    def test_additive_repeat_does_not_replenish_or_replace_user_recipe(self):
        product=Product.objects.get(sku="DEMO-CALZ-39")
        bom=create_bom(product=product,user=self.chief)
        add_bom_line(bom=bom,component=Product.objects.get(sku="DEMO-ADHESIVO"),quantity=2)
        activate_bom(bom=bom)
        old_movements=list(Movement.objects.values())
        old_balances=list(Balance.objects.values())
        self.seed()
        self.assertEqual(Product.objects.filter(sku__startswith="DEMO-GUIA-").count(),6)
        self.assertEqual(Location.objects.count(),18)
        self.assertEqual(Movement.objects.count(),len(old_movements)+16)
        self.assertEqual(BillOfMaterials.objects.count(),3)
        self.assertEqual(list(Movement.objects.filter(pk__in=[m["id"] for m in old_movements]).values()),old_movements)
        self.assertEqual(list(Balance.objects.filter(pk__in=[b["id"] for b in old_balances]).values()),old_balances)
        balance=Balance.objects.get(lot__product__sku="DEMO-GUIA-CALZ-40",location__warehouse=self.warehouse)
        register_movement(key=uuid4(),user_id=self.worker.pk,warehouse_id=self.warehouse.pk,
            lot_id=balance.lot_id,location_id=balance.location_id,kind="SALIDA",quantity=1,document="MANUAL-PRUEBA")
        before=Movement.objects.count()
        self.seed()
        balance.refresh_from_db()
        self.assertEqual(balance.quantity,7)
        self.assertEqual(Movement.objects.count(),before)
        self.assertEqual(BillOfMaterials.objects.count(),3)
        self.assertEqual(bom.lines.get().quantity,2)

    def test_failure_rolls_back_metadata_and_package_entries_together(self):
        before=(Product.objects.count(),Location.objects.count(),Lot.objects.count(),Movement.objects.count(),Balance.objects.count())
        calls=0
        def fail_second(**kwargs):
            nonlocal calls
            calls+=1
            if calls==2:
                raise RuntimeError("Fallo de prueba tras primera entrada")
            return register_movement(**kwargs)
        with patch("inventory.management.commands.seed_practice.register_movement",side_effect=fail_second):
            with self.assertRaisesMessage(RuntimeError,"Fallo de prueba"):
                self.seed()
        self.assertEqual((Product.objects.count(),Location.objects.count(),Lot.objects.count(),Movement.objects.count(),Balance.objects.count()),before)

    def test_conflicting_sku_is_preserved_without_partial_load(self):
        custom=Product.objects.create(sku="DEMO-GUIA-ADH",name="Personalizado",family="Otra",unit="UNIDAD",quantity_step=1)
        before=Product.objects.count()
        with self.assertRaisesMessage(CommandError,"otros datos"):
            self.seed()
        custom.refresh_from_db()
        self.assertEqual(custom.name,"Personalizado")
        self.assertEqual(Product.objects.count(),before)
        self.assertFalse(Product.objects.filter(sku="DEMO-GUIA-CUERO").exists())

    def test_runtime_account_cannot_load_data(self):
        with patch("inventory.management.commands.seed_practice.connection") as mocked:
            mocked.cursor.return_value.__enter__.return_value.fetchone.return_value=("MANACO_APP","MANACO_OWNER")
            with self.assertRaisesMessage(CommandError,"solo como propietario"):
                self.seed()
        self.assertEqual(Movement.objects.count(),4)

    def test_catalog_separates_quantities_with_different_units(self):
        self.client.force_login(self.chief)
        response=self.client.get("/catalogo/",{"warehouse":self.warehouse.pk})
        self.assertEqual(response.status_code,200)
        location=list(response.context["locations"])[0]
        totals={item["lot__product__unit"]:item["quantity"] for item in location.unit_totals}
        self.assertEqual(totals,{"DM2":Decimal("1250"),"LITRO":Decimal("130"),"PAR":Decimal("570")})
        self.assertContains(response,"1250 DM2")
        self.assertContains(response,"130 LITRO")
        self.assertContains(response,"570 PAR")

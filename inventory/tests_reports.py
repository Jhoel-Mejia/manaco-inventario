"""I4-C: historia real Oracle y exportaciones del mismo conjunto de consulta."""
from datetime import datetime, time, timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, connection
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.utils import timezone
from openpyxl import load_workbook

from .models import Assignment, Balance, Location, Lot, Movement, Product, Warehouse
from .report_exports import render_pdf, render_xlsx
from .reports import (LEDGER_COLUMNS, SESSION_REPORTS, STOCK_COLUMNS, ReportError,
    build_report, load_report, save_report)
from .services import register_movement


@override_settings(ALLOWED_HOSTS=["testserver"])
class ReportAcceptanceTests(TransactionTestCase):
    def setUp(self):
        self.warehouse=Warehouse.objects.create(code="REP-CBA",name="Reporte CBA",city="Cochabamba")
        self.other=Warehouse.objects.create(code="REP-SCZ",name="Reporte SCZ",city="Santa Cruz")
        self.location=Location.objects.create(warehouse=self.warehouse,code="REP-01")
        self.product=Product.objects.create(sku="REP-PAR",name="Artículo Niño Ñ",family="Familia QA",unit="PAR",quantity_step=1)
        self.lot=Lot.objects.create(product=self.product,code="REP-LOTE")
        for name,role in [("worker","BODEGUERO"),("supervisor","SUPERVISOR"),("chief","JEFE"),("manager","GERENTE")]:
            user=get_user_model().objects.create_user(username="report-"+name)
            setattr(self,name,user)
            Assignment.objects.create(user=user,warehouse=self.warehouse,role=role)
        Assignment.objects.create(user=self.manager,warehouse=self.other,role="GERENTE")
        self.day=timezone.localdate()-timedelta(days=5)
        midnight=datetime.combine(self.day,time.min,tzinfo=timezone.get_default_timezone())
        self.entry=self.movement("ENTRADA",100,"1.234567")
        self.exit=self.movement("SALIDA",30)
        self.second=self.movement("ENTRADA",20,3)
        self.future=self.movement("SALIDA",5)
        for movement,stamp in [(self.entry,midnight-timedelta(seconds=1)),(self.exit,midnight),
            (self.second,midnight+timedelta(days=1,microseconds=-1)),(self.future,midnight+timedelta(days=1))]:
            Movement.objects.filter(pk=movement.pk).update(happened_at=stamp)

    def movement(self,kind,quantity,cost=None):
        return register_movement(key=uuid4(),user_id=self.worker.pk,warehouse_id=self.warehouse.pk,
            lot_id=self.lot.pk,location_id=self.location.pk,kind=kind,quantity=quantity,unit_cost=cost,document="REP-DOC")

    def report(self,kind="stock",**filters):
        data={"as_of":self.day,"sku":"","family":""} if kind=="stock" else {
            "date_from":self.day,"date_to":self.day,"sku":self.product.sku}
        data.update(filters)
        return build_report(user=self.manager,warehouse=self.warehouse,kind=kind,filters=data)

    def test_cutoff_reconstructs_old_balance_not_current(self):
        report=self.report()
        self.assertEqual(report["rows"][0][4:],["90.0000","146.419690"])
        self.assertEqual(Balance.objects.get(lot=self.lot).quantity,85)
        self.assertEqual(self.report(as_of=self.day-timedelta(days=1))["rows"][0][4:],
            ["100.0000","123.456700"])
        self.assertEqual(self.report(as_of=self.day-timedelta(days=2))["rows"],[])
        self.assertEqual(self.report(sku="NO-EXISTE")["rows"],[])

    def test_ledger_day_bounds_and_exact_totals(self):
        report=self.report("kardex")
        self.assertEqual([row[0] for row in report["rows"]],[str(self.exit.pk),str(self.second.pk)])
        self.assertEqual([(item["quantity"],item["value"]) for item in report["summary"]],
            [("100.0000","123.456700"),("20.0000","60.000000"),
             ("30.0000","37.037010"),("90.0000","146.419690")])
        self.assertEqual(report["rows"][-1][-2:],["90.0000","146.419690"])

    def test_quantities_total_by_unit_and_family_filter(self):
        product=Product.objects.create(sku="REP-KG",name="Material kg",family="Otra QA",unit="KILOGRAMO",quantity_step=".0001")
        lot=Lot.objects.create(product=product,code="REP-KG")
        movement=register_movement(key=uuid4(),user_id=self.worker.pk,warehouse_id=self.warehouse.pk,
            lot_id=lot.pk,location_id=self.location.pk,kind="ENTRADA",quantity="2.5",unit_cost=4,document="REP-KG")
        Movement.objects.filter(pk=movement.pk).update(happened_at=datetime.combine(self.day,time(12),tzinfo=timezone.get_default_timezone()))
        report=self.report()
        self.assertEqual({item["unit"]:item["quantity"] for item in report["summary"] if "quantity" in item},
            {"PAR":"90.0000","KILOGRAMO":"2.5000"})
        self.assertEqual(report["summary"][-1]["value"],"156.419690")
        self.assertEqual(len(self.report(family="Familia QA")["rows"]),1)

    def test_service_roles_warehouse_and_dates(self):
        for user in [self.worker,self.supervisor]:
            with self.subTest(role=user.username),self.assertRaises(PermissionDenied):
                build_report(user=user,warehouse=self.warehouse,kind="stock",filters={"as_of":self.day})
        for kind,values in [("otra",{}),("stock",{"as_of":timezone.localdate()+timedelta(days=1)}),
            ("kardex",{"sku":self.product.sku,"date_from":self.day+timedelta(days=1),"date_to":self.day})]:
            with self.subTest(kind=kind),self.assertRaises(ReportError):
                build_report(user=self.manager,warehouse=self.warehouse,kind=kind,filters=values)
        data=build_report(user=self.manager,warehouse=self.other,kind="stock",filters={"as_of":self.day})
        self.assertEqual(data["rows"],[])

    def test_snapshot_remains_fixed_after_later_movements(self):
        report=self.report(as_of=timezone.localdate())
        session={}
        save_report(session,report)
        self.movement("ENTRADA",3,7)
        saved=load_report(session,report["id"],user=self.manager,warehouse=self.warehouse,export=True)
        self.assertEqual(saved["rows"][0][4],"85.0000")
        self.assertEqual(self.report(as_of=timezone.localdate())["rows"][0][4],"88.0000")
        workbook=load_workbook(BytesIO(render_xlsx(saved)))
        self.assertEqual(workbook["Datos"]["E2"].value,85)

    def test_snapshot_expiry_capacity_and_owner_warehouse(self):
        session={}
        reports=[self.report() for _ in range(4)]
        for report in reports:
            save_report(session,report)
        self.assertEqual(len(session[SESSION_REPORTS]),3)
        with self.assertRaises(ReportError):
            load_report(session,reports[0]["id"],user=self.manager,warehouse=self.warehouse)
        with self.assertRaises(PermissionDenied):
            load_report(session,reports[-1]["id"],user=self.chief,warehouse=self.warehouse)
        with self.assertRaises(PermissionDenied):
            load_report(session,reports[-1]["id"],user=self.manager,warehouse=self.other)
        session[SESSION_REPORTS][0]["issued_at"]-=1801
        with self.assertRaises(ReportError) as captured:
            load_report(session,reports[-1]["id"],user=self.manager,warehouse=self.warehouse)
        self.assertEqual(captured.exception.filters["as_of"],self.day.isoformat())

    def test_row_limit_refuses_incomplete_report_and_ends_readonly_transaction(self):
        with patch("inventory.reports.MAX_ROWS",1):
            with self.assertRaisesMessage(ReportError,"Restrinja"):
                self.report("kardex")
        # La transacción de lectura ya terminó; no bloquea operaciones posteriores.
        self.movement("ENTRADA",1,1)
        self.assertEqual(Balance.objects.get(lot=self.lot).quantity,86)

    def test_large_decimal_cursor_is_exact(self):
        from .reports import _readonly_cursor
        with _readonly_cursor() as cursor:
            cursor.execute("SELECT CAST(1234567890123456.123456 AS NUMBER(22,6)) FROM DUAL")
            self.assertEqual(cursor.fetchone()[0],Decimal("1234567890123456.123456"))

    def test_views_permissions_exports_session_and_invalid_filters(self):
        for user in [self.worker,self.supervisor]:
            self.client.force_login(user)
            self.assertEqual(self.client.get("/reportes/").status_code,403)
        self.client.force_login(self.chief)
        self.assertEqual(self.client.get("/reportes/").status_code,200)
        self.assertEqual(self.client.post("/reportes/exportar/xlsx/",{}).status_code,403)
        self.client.force_login(self.manager)
        response=self.client.get("/reportes/",{"generate":"yes","as_of":self.day.isoformat(),"kind":"stock"})
        self.assertEqual(response.status_code,302)
        detail=self.client.get(response.url)
        self.assertEqual(detail.status_code,200)
        snapshot=detail.context["report"]
        export=self.client.post("/reportes/exportar/xlsx/",{"warehouse":self.warehouse.pk,"report":snapshot["id"]})
        self.assertEqual(export.status_code,200)
        workbook=load_workbook(BytesIO(b"".join(export.streaming_content)))
        self.assertEqual(workbook["Datos"]["E2"].value,90)
        self.assertEqual(export["Cache-Control"],"no-store, private")
        self.assertEqual(self.client.get("/reportes/exportar/pdf/").status_code,405)
        self.assertEqual(self.client.post("/reportes/exportar/pdf/",{"report":"inexistente"}).status_code,410)
        response=self.client.get("/reportes/",{"kind":"kardex","generate":"yes","sku":self.product.sku,
            "date_from":self.day.isoformat(),"date_to":(self.day-timedelta(days=1)).isoformat()})
        self.assertIn("date_from",response.context["form"].errors)
        self.assertEqual(response.context["form"]["sku"].value(),self.product.sku)

    def test_expired_view_preserves_filters_and_snapshot_cross_session_is_denied(self):
        self.client.force_login(self.manager)
        response=self.client.get("/reportes/",{"kind":"kardex","generate":"yes","sku":self.product.sku,
            "date_from":self.day.isoformat(),"date_to":self.day.isoformat()})
        self.assertEqual(response.status_code,302)
        session=self.client.session
        snapshot=session[SESSION_REPORTS][0]
        snapshot["issued_at"]-=1801
        session[SESSION_REPORTS]=[snapshot]
        session.save()
        response=self.client.get(response.url)
        self.assertEqual(response.status_code,410)
        self.assertEqual(response.context["kind"],"kardex")
        self.assertEqual(response.context["form"]["sku"].value(),self.product.sku)

    def test_replaced_snapshot_preserves_filters_but_never_requeries(self):
        self.client.force_login(self.manager)
        data={"kind":"kardex","generate":"yes","sku":self.product.sku,
            "date_from":self.day.isoformat(),"date_to":self.day.isoformat()}
        first=self.client.get("/reportes/",data)
        first_id=self.client.session[SESSION_REPORTS][0]["id"]
        for _ in range(3):
            self.assertEqual(self.client.get("/reportes/",data).status_code,302)
        with patch("inventory.report_views.build_report",side_effect=AssertionError("No rehacer consulta")):
            response=self.client.get(first.url)
            self.assertEqual(response.status_code,410)
            self.assertEqual(response.context["form"]["sku"].value(),self.product.sku)
            response=self.client.post("/reportes/exportar/xlsx/",{**data,"report":first_id})
            self.assertEqual(response.status_code,410)
            self.assertEqual(response.context["form"]["date_from"].value(),self.day.isoformat())

    def test_schema_change_retries_entire_read_transaction_once(self):
        from .reports import _ledger
        calls=[]
        def changed_once(cursor,warehouse_id,filters):
            data=_ledger(cursor,warehouse_id,filters)
            calls.append(connection.in_atomic_block)
            if len(calls)==1:
                raise DatabaseError("ORA-01466: table definition has changed")
            return data
        with patch("inventory.reports._ledger",side_effect=changed_once):
            report=self.report("kardex")
        self.assertEqual(calls,[True,True])
        self.assertEqual(report["summary"][-1]["value"],"146.419690")
        self.movement("ENTRADA",1,1)

    def test_persistent_schema_change_is_explicit_and_other_database_errors_are_not_retried(self):
        with patch("inventory.reports._ledger",side_effect=DatabaseError("ORA-01466")) as query:
            with self.assertRaisesMessage(ReportError,"cambió"):
                self.report("kardex")
            self.assertEqual(query.call_count,2)
        with patch("inventory.reports._ledger",side_effect=DatabaseError("ORA-01031")) as query:
            with self.assertRaises(DatabaseError):
                self.report("kardex")
            self.assertEqual(query.call_count,1)


class ReportExportTests(SimpleTestCase):
    def snapshot(self,rows=None):
        return {"id":str(uuid4()),"kind":"stock","title":"Existencias físicas al corte","owner":1,
            "warehouse_id":1,"warehouse_name":"Almacén Niño Ñ","generated_at":"2026-10-31T12:00:00+00:00",
            "issued_at":0,"actor":"consulta","filters":{"as_of":"2026-10-30","sku":"","family":""},
            "columns":[list(item) for item in STOCK_COLUMNS],"product_label":"",
            "rows":rows if rows is not None else [["=1+2","Niño Ñ","@familia","PAR","12.0000","1234567890123456.123456"]],
            "summary":[{"label":"Total físico","quantity":"12.0000","unit":"PAR"},
                {"label":"Valor histórico total","value":"1234567890123456.123456","unit":"BOB"}]}

    def test_xlsx_numeric_literal_formulas_and_exact_decimal(self):
        report=self.snapshot()
        workbook=load_workbook(BytesIO(render_xlsx(report)),data_only=False)
        self.assertEqual(workbook["Datos"]["A2"].value,"=1+2")
        self.assertEqual(workbook["Datos"]["A2"].data_type,"s")
        self.assertEqual(workbook["Datos"]["E2"].data_type,"n")
        self.assertEqual(workbook["Exactos"]["F2"].value,"1234567890123456.123456")
        self.assertEqual(workbook["Exactos"]["F2"].data_type,"s")
        self.assertEqual(workbook["Consulta"]["B2"].value,"Almacén Niño Ñ")
        self.assertEqual(workbook["Datos"].freeze_panes,"A2")
        self.assertFalse(any(cell.data_type=="f" for sheet in workbook for row in sheet for cell in row))

    def test_xlsx_exports_all_rows_and_empty_headers(self):
        workbook=load_workbook(BytesIO(render_xlsx(self.snapshot(rows=[[str(n),"Producto","Familia","PAR","1.0000","2.000000"] for n in range(40)]))))
        self.assertEqual(workbook["Datos"].max_row,41)
        empty=load_workbook(BytesIO(render_xlsx(self.snapshot(rows=[]))))
        self.assertEqual(empty["Datos"].max_row,1)
        self.assertEqual(empty["Datos"]["A1"].value,"SKU")

    def test_pdf_preserves_spanish_text_numbers_and_repeated_headers(self):
        report=self.snapshot(rows=[[f"SKU-{n}","Niño Ñ - ejemplo","Familia","PAR","1.0000","2.123456"] for n in range(90)])
        content=render_pdf(report)
        self.assertTrue(content.startswith(b"%PDF"))
        with TemporaryDirectory() as folder:
            path=Path(folder)/"report.pdf"
            path.write_bytes(content)
            text=subprocess.run(["pdftotext","-layout",str(path),"-"],capture_output=True,text=True,check=True).stdout
            self.assertIn("Niño Ñ",text)
            self.assertIn("2,12",text)
            self.assertGreater(text.count("SKU"),1)
            self.assertIn("Página 2",text)
            self.assertIn("2026-10-30",text)

    def test_unsupported_pdf_glyph_and_illegal_excel_control_are_explicit(self):
        report=self.snapshot(rows=[["SKU","测试","Familia","PAR","1.0000","2.000000"]])
        with self.assertRaisesMessage(ReportError,"glifo"):
            render_pdf(report)
        self.assertEqual(load_workbook(BytesIO(render_xlsx(report)))["Datos"]["B2"].value,"测试")
        report["rows"][0][1]="Control\x01"
        with self.assertRaisesMessage(ReportError,"caracteres de control"):
            render_xlsx(report)

    def test_ledger_export_dates_and_exact_values(self):
        report=self.snapshot()
        report.update(kind="kardex",columns=[list(item) for item in LEDGER_COLUMNS],
            product_label="REP-PAR · Niño Ñ · PAR",summary=[{"label":"Saldo final","quantity":"1.0000","value":"2.123456","unit":"PAR"}],
            rows=[["12","2026-10-30T04:00:00+00:00","DOC","LOTE","UBI","consulta","ENTRADA",
                "1.0000","2.123456","2.123456","1.0000","2.123456"]])
        workbook=load_workbook(BytesIO(render_xlsx(report)))
        self.assertEqual(workbook["Datos"]["B2"].value,datetime(2026,10,30))
        self.assertEqual(workbook["Exactos"]["J2"].value,"2.123456")
        self.assertEqual(workbook["Datos"]["I2"].number_format,"#,##0.000000")
        self.assertEqual(workbook["Datos"]["J2"].number_format,"#,##0.00")
        self.assertEqual(workbook["Datos"]["H2"].number_format,"#,##0")
        self.assertEqual(workbook["Datos"]["J2"].value,2.123456)
        self.assertTrue(render_pdf(report).startswith(b"%PDF"))

    def test_readable_decimals_do_not_change_snapshot_or_exact_sheet(self):
        from .reports import display_cell
        for value, kind, expected in [
            ("67252.600000","money","67.252,60"),
            ("1.005000","money","1,01"),
            ("-1.005000","money","-1,01"),
            ("-0.000001","money","0,00"),
            ("1234.0000","quantity","1.234"),
            ("0.0020","quantity","0,002"),
            ("2.500000","unit_cost","2,5"),
            ("0.000001","unit_cost","0,000001"),
            ("1234567890123456.123456","money","1.234.567.890.123.456,12"),
        ]:
            with self.subTest(value=value, kind=kind):
                self.assertEqual(display_cell(value,kind),expected)
        report=self.snapshot(rows=[["SKU","Producto","Familia","PAR","12.0000","67252.600000"]])
        workbook=load_workbook(BytesIO(render_xlsx(report)))
        self.assertEqual(workbook["Exactos"]["F2"].value,"67252.600000")
        self.assertEqual(workbook["Datos"]["F2"].value,67252.6)
        self.assertEqual(workbook["Datos"]["F2"].number_format,"#,##0.00")
        self.assertEqual(report["rows"][0][5],"67252.600000")

    def test_previous_session_schema_is_explicitly_invalidated(self):
        report=self.snapshot()
        session={"inventory_reports_v1":[report]}
        with patch("inventory.reports.authorize_report"):
            with self.assertRaisesMessage(ReportError,"Genérela de nuevo"):
                load_report(session,report["id"],user=SimpleNamespace(pk=1),warehouse=SimpleNamespace(pk=1))
        self.assertNotIn("inventory_reports_v1",session)
        self.assertEqual(session[SESSION_REPORTS],[])

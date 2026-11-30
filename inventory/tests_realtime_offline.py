"""Garantías SSR y activos PWA sin cola ni pulso periódico."""
import json
import struct
from io import BytesIO, StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from django.conf import settings
from django.core.management import call_command
from django.db import DatabaseError
from django.http import FileResponse, HttpResponse
from django.template.loader import get_template
from django.test import TestCase, TransactionTestCase, RequestFactory, override_settings
from .middleware import NoStoreAuthenticatedHtmlMiddleware


@override_settings(ALLOWED_HOSTS=["testserver"])
class PWAEndpointsTests(TestCase):
    def test_manifest(self):
        response = self.client.get("/manifest.webmanifest")
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content)
        self.assertEqual(data["background_color"], "#f5f5f0")
        self.assertEqual(data["theme_color"], "#25322c")
        self.assertEqual({i["src"] for i in data["icons"]},
                         {"/static/icon-192.png", "/static/icon-512.png"})
        self.assertTrue(all(i["purpose"] == "any maskable" for i in data["icons"]))

    def test_png_assets(self):
        for size in (192, 512):
            data = (Path(settings.BASE_DIR) / "static" / f"icon-{size}.png").read_bytes()
            self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual(struct.unpack(">II", data[16:24]), (size, size))
            self.assertEqual(data[25], 6)  # PNG RGBA

    def test_retired_routes(self):
        for route in ("/sw.js", "/api/estado-almacen/"):
            self.assertEqual(self.client.get(route).status_code, 404)


@override_settings(ALLOWED_HOSTS=["testserver"])
class HealthAndSecurityMiddlewareTests(TransactionTestCase):
    def setUp(self):
        call_command("seed_demo", stdout=StringIO())

    def test_health(self):
        response = self.client.get("/salud/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})
        self.assertEqual(response["Cache-Control"], "no-store")

    def test_health_database_unavailable(self):
        with patch("inventory.views.connection.cursor", side_effect=DatabaseError):
            response = self.client.get("/salud/")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response["Cache-Control"], "no-store")

    def test_middleware_boundaries(self):
        for authenticated, response, expected in (
            (True, HttpResponse("HTML"), "private, no-store"),
            (False, HttpResponse("HTML"), None),
            (True, HttpResponse(b"pdf", content_type="application/pdf"), None),
            (True, FileResponse(BytesIO(b"pdf")), None),
            (True, HttpResponse("HTML", headers={"Cache-Control": "max-age=1"}), "max-age=1"),
        ):
            request = RequestFactory().get("/")
            request.user = SimpleNamespace(is_authenticated=authenticated)
            result = NoStoreAuthenticatedHtmlMiddleware(lambda r: response)(request)
            self.assertEqual(result.get("Cache-Control"), expected)
            result.close()

    def test_error_templates_without_context(self):
        for code in (404, 500):
            html = get_template(f"{code}.html").render()
            self.assertIn('href="/"', html)
            self.assertIn('lang="es"', html)

    def test_completion_status_templates(self):
        completion = SimpleNamespace(id=1, pk=1, quantity=1, get_status_display="Estado")
        order = SimpleNamespace(pk=1, number="TEST", product=SimpleNamespace(name="Producto", unit="par"))
        warehouse = SimpleNamespace(id=1, city="Cochabamba")
        for state, suffix in (("PENDIENTE", "warn"), ("DEVUELTA", "danger"), ("RECIBIDA", "")):
            completion.status = state
            html = get_template("inventory/completion_detail.html").render(
                {"completion": completion, "order": order, "warehouse": warehouse})
            self.assertIn(f'class="status {suffix}"', html)
            html = get_template("inventory/work_order_detail.html").render(
                {"completions": [completion], "order": order, "warehouse": warehouse})
            self.assertIn(f'class="status {suffix}"', html)

    def test_report_export_exemption(self):
        from django.contrib.auth import get_user_model
        self.client.force_login(get_user_model().objects.get(username="consulta"))
        response = self.client.get("/reportes/?generate=yes")
        self.assertEqual(response.status_code, 200)
        # Render with a fixed report to verify binary-export controls without querying history.
        html = get_template("inventory/reports.html").render({
            "report": {"id": "test", "filters": {}}, "can_export_reports": True,
            "warehouse": SimpleNamespace(id=1)})
        self.assertIn("data-no-preprobe", html)
        self.assertIn("Las descargas PDF y XLSX requieren abrir el sistema desde un navegador web estándar (PC o móvil).", html)

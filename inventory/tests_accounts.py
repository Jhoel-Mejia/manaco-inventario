from datetime import timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import accounts
from .models import AccountActivation, AccountEvent, Assignment, Warehouse


@override_settings(ALLOWED_HOSTS=["testserver"])
class AccountManagementTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.cba = Warehouse.objects.create(code="ACCOUNTS-CBA", name="Prueba cuentas CBA", city="Cochabamba")
        cls.scz = Warehouse.objects.create(code="ACCOUNTS-SCZ", name="Prueba cuentas SCZ", city="Santa Cruz")
        users = get_user_model()
        cls.chief = users.objects.create_user(username="test-cuentas-jefe")
        cls.other_chief = users.objects.create_user(username="test-cuentas-jefe-scz")
        cls.manager = users.objects.create_user(username="test-cuentas-gerente")
        cls.worker = users.objects.create_user(username="test-cuentas-bodega", password="Prueba-Bodega-Segura")
        for user, warehouse, role in (
            (cls.chief, cls.cba, Assignment.Role.CHIEF),
            (cls.other_chief, cls.scz, Assignment.Role.CHIEF),
            (cls.manager, cls.cba, Assignment.Role.MANAGER),
            (cls.worker, cls.cba, Assignment.Role.OPERATOR),
        ):
            Assignment.objects.create(user=user, warehouse=warehouse, role=role)

    def url(self, name, warehouse=None, *, pk=None):
        path = reverse(name, kwargs={"pk": pk} if pk else None)
        return f"{path}?warehouse={warehouse.pk}" if warehouse else path

    def create_user(self, username="test-cuentas-alta", role=Assignment.Role.OPERATOR):
        password = accounts.create_account(
            actor_id=self.chief.pk, warehouse_id=self.cba.pk, role=role,
            username=username, first_name="Persona", last_name="Prueba",
        )
        return get_user_model().objects.get(username=username), password

    def login(self, client, user, password):
        return client.post(reverse("login"), {"username": user.username, "password": password})

    def test_jefatura_creates_operator_and_supervisor_with_one_time_display(self):
        self.client.force_login(self.chief)
        url = self.url("accounts", self.cba)
        for role in (Assignment.Role.OPERATOR, Assignment.Role.SUPERVISOR):
            username = f"test-cuentas-{role.lower()}"
            response = self.client.post(url, {
                "operation": "create", "new-username": username.upper(), "new-first_name": "Persona",
                "new-last_name": "Prueba", "new-role": role,
            })
            self.assertTemplateUsed(response, "inventory/account_temporary_key.html")
            self.assertIn("no-store", response.headers["Cache-Control"])
            user = get_user_model().objects.get(username=username)
            self.assertTrue(user.check_password(response.context["temporary_password"]))
            self.assertFalse(user.is_staff or user.is_superuser)
            self.assertTrue(Assignment.objects.filter(user=user, warehouse=self.cba, role=role).exists())
            expiry = AccountActivation.objects.get(user=user).expires_at
            self.assertLess(abs(expiry - timezone.now() - timedelta(hours=24)), timedelta(seconds=15))
            self.assertTrue(AccountEvent.objects.filter(
                user=user, actor=self.chief, warehouse=self.cba, role=role, action=AccountEvent.Action.CREATED,
            ).exists())
            self.assertNotContains(self.client.get(url), 'id="temporary-password"')

    def test_scope_and_role_checked_in_web_and_database(self):
        self.client.force_login(self.worker)
        self.assertEqual(self.client.get(self.url("accounts", self.cba)).status_code, 403)
        self.client.force_login(self.chief)
        self.assertEqual(self.client.get(self.url("accounts", self.scz)).status_code, 404)
        for actor, warehouse, role in (
            (self.chief, self.cba, Assignment.Role.CHIEF),
            (self.chief, self.scz, Assignment.Role.OPERATOR),
            (self.manager, self.cba, Assignment.Role.MANAGER),
            (self.manager, self.cba, Assignment.Role.OPERATOR),
        ):
            with self.assertRaises(accounts.AccountError):
                accounts.create_account(actor_id=actor.pk, warehouse_id=warehouse.pk,
                    role=role, username="test-cuentas-denegada", first_name="Persona", last_name="")
        self.assertFalse(get_user_model().objects.filter(username="test-cuentas-denegada").exists())
        self.client.force_login(self.manager)
        response = self.client.post(self.url("accounts", self.cba), {
            "operation": "create", "new-username": "test-cuentas-nueva-jefatura",
            "new-first_name": "Jefatura", "new-last_name": "Prueba", "new-role": Assignment.Role.CHIEF,
        })
        self.assertTemplateUsed(response, "inventory/account_temporary_key.html")
        self.assertTrue(Assignment.objects.filter(user__username="test-cuentas-nueva-jefatura",
                                                  warehouse=self.cba, role=Assignment.Role.CHIEF).exists())

    def test_existing_account_grant_and_revoke_preserve_other_assignment_and_password(self):
        password_hash = self.worker.password
        self.client.force_login(self.other_chief)
        url = self.url("accounts", self.scz)
        form = {"operation": "assign", "existing-username": self.worker.username,
                "existing-role": Assignment.Role.OPERATOR}
        self.assertRedirects(self.client.post(url, form), url)
        self.assertContains(self.client.post(url, form), "ya tiene un rol")
        existing = Assignment.objects.get(user=self.worker, warehouse=self.scz)
        worker_client = Client()
        worker_client.force_login(self.worker)
        self.assertEqual(worker_client.get(self.url("stock", self.scz)).status_code, 200)
        revoke = self.url("account_revoke", self.scz, pk=existing.pk)
        self.assertContains(self.client.get(revoke), "Confirmar retiro")
        self.assertRedirects(self.client.post(revoke), url)
        self.assertEqual(worker_client.get(self.url("stock", self.scz)).status_code, 404)
        self.assertEqual(worker_client.get(self.url("stock", self.cba)).status_code, 200)
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.password, password_hash)
        self.assertEqual(list(AccountEvent.objects.filter(user=self.worker).values_list("action", flat=True)),
                         [AccountEvent.Action.REVOKED, AccountEvent.Action.ASSIGNED])

    def test_temporary_key_blocks_all_operations_until_password_change(self):
        user, initial = self.create_user()
        self.assertEqual(self.login(self.client, user, initial).status_code, 302)
        change = reverse("account_password")
        self.assertRedirects(self.client.get(reverse("stock")), change, fetch_redirect_response=False)
        self.assertRedirects(self.client.post(reverse("movement_new")),
                             change, fetch_redirect_response=False)
        unchanged = self.client.post(change, {
            "old_password": initial, "new_password1": initial, "new_password2": initial,
        })
        self.assertContains(unchanged, "distinta de la clave temporal")
        permanent = "Clave-propia-2026-comprobada"
        response = self.client.post(change, {
            "old_password": initial, "new_password1": permanent, "new_password2": permanent,
        })
        self.assertRedirects(response, reverse("stock"))
        self.assertFalse(AccountActivation.objects.filter(user=user).exists())
        self.assertEqual(self.login(Client(), user, initial).status_code, 200)
        self.assertEqual(self.login(Client(), user, permanent).status_code, 302)
        self.assertTrue(AccountEvent.objects.filter(user=user, actor=user, action=AccountEvent.Action.ACTIVATED).exists())

    def test_expiration_and_reissue_only_while_pending_and_scoped(self):
        user, initial = self.create_user()
        pending = Client()
        self.login(pending, user, initial)
        AccountActivation.objects.filter(user=user).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.login(Client(), user, initial).status_code, 200)
        self.assertContains(pending.get(reverse("account_password")), "Tu clave temporal venció")
        self.client.force_login(self.chief)
        assignment = Assignment.objects.get(user=user, warehouse=self.cba)
        url = self.url("account_reissue", self.cba, pk=assignment.pk)
        response = self.client.post(url)
        replacement = response.context["temporary_password"]
        self.assertEqual(self.login(Client(), user, initial).status_code, 200)
        self.assertEqual(self.login(Client(), user, replacement).status_code, 302)
        accounts.assign_account(actor_id=self.other_chief.pk, warehouse_id=self.scz.pk,
                                role=Assignment.Role.OPERATOR, username=user.username)
        self.assertContains(self.client.post(url), "responsable técnico")
        self.assertEqual(self.login(Client(), user, replacement).status_code, 302)

    def test_existing_user_can_still_change_own_password(self):
        self.client.force_login(self.worker)
        path = self.url("account_password", self.cba)
        response = self.client.post(path, {
            "old_password": "Prueba-Bodega-Segura", "new_password1": "Cambio-Bodega-Seguro",
            "new_password2": "Cambio-Bodega-Seguro",
        })
        self.assertRedirects(response, path)
        self.worker.refresh_from_db()
        self.assertTrue(self.worker.check_password("Cambio-Bodega-Seguro"))
        self.assertFalse(AccountActivation.objects.filter(user=self.worker).exists())

    def test_technical_cli_provisions_management_and_resets_existing_user(self):
        with TemporaryDirectory() as temporary, override_settings(BASE_DIR=Path(temporary)):
            output = StringIO()
            call_command("cuentas_tecnico", "alta-gerencia", "test-cuentas-tecnica", almacen=self.cba.code,
                         nombres="Persona", apellidos="Prueba", stdout=output)
            user = get_user_model().objects.get(username="test-cuentas-tecnica")
            self.assertTrue(Assignment.objects.filter(user=user, warehouse=self.cba, role=Assignment.Role.MANAGER).exists())
            directory = Path(temporary) / ".runtime/claves-temporales"
            files = list(directory.iterdir())
            self.assertEqual(len(files), 1)
            self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)
            password = files[0].read_text().splitlines()[1].removeprefix("Clave temporal: ")
            self.assertTrue(user.check_password(password))
            self.assertFalse(password in output.getvalue(), "La clave apareció en la salida del comando.")
            call_command("cuentas_tecnico", "restablecer", self.worker.username, stdout=output)
            self.assertTrue(AccountActivation.objects.filter(user=self.worker).exists())
            self.assertTrue(AccountEvent.objects.filter(user=self.worker, actor=None,
                                                        action=AccountEvent.Action.RESET).exists())

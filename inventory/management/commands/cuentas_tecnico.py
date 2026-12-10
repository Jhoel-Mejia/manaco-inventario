from pathlib import Path
from tempfile import NamedTemporaryFile

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connection, transaction
from django.views.decorators.debug import sensitive_variables

from inventory import accounts
from inventory.account_forms import AccountCreationForm
from inventory.models import Assignment, Warehouse


class Command(BaseCommand):
    help = "Gestiona el acceso de Gerencia y recupera contraseñas por el canal técnico."

    def add_arguments(self, parser):
        parser.add_argument("operation", choices=("alta-gerencia", "asignar-gerencia", "retirar-gerencia", "restablecer"))
        parser.add_argument("username")
        parser.add_argument("--almacen")
        parser.add_argument("--nombres")
        parser.add_argument("--apellidos", default="")

    @sensitive_variables("password")
    def handle(self, *, operation, username, almacen, nombres, apellidos, **options):
        with connection.cursor() as cursor:
            cursor.execute("SELECT USER, SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA') FROM DUAL")
            owner, schema = cursor.fetchone()
        if owner != schema or owner not in {"MANACO_OWNER", "MANACO_TEST"}:
            raise CommandError("Usa la cuenta propietaria del esquema operativo o de pruebas.")

        warehouse = None
        if operation != "restablecer":
            warehouse = Warehouse.objects.filter(code=almacen, active=True).first()
            if not warehouse:
                raise CommandError("Indica un código de almacén activo con --almacen.")

        receipt = None
        completed = False
        try:
            with transaction.atomic():
                if operation in {"alta-gerencia", "restablecer"}:
                    if operation == "alta-gerencia":
                        form = AccountCreationForm({
                            "username": username, "first_name": nombres, "last_name": apellidos,
                            "role": Assignment.Role.MANAGER,
                        }, roles=(Assignment.Role.MANAGER,))
                        if not form.is_valid():
                            raise CommandError(" ".join(message for field in form.errors.values() for message in field))
                        username = form.cleaned_data["username"]
                        password = accounts.create_account(actor_id=None, warehouse_id=warehouse.pk, **form.cleaned_data)
                    else:
                        password = accounts.reset_password(username)
                    directory = settings.BASE_DIR / ".runtime" / "claves-temporales"
                    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
                    with NamedTemporaryFile(mode="w", encoding="utf-8", prefix="entrega-", dir=directory,
                                            delete=False) as private_file:
                        receipt = Path(private_file.name)
                        private_file.write(f"Usuario: {username}\nClave temporal: {password}\nVigencia: 24 horas\n")
                elif operation == "asignar-gerencia":
                    accounts.assign_account(actor_id=None, warehouse_id=warehouse.pk,
                                            role=Assignment.Role.MANAGER, username=username)
                else:
                    user_id = get_user_model().objects.filter(username=username).values_list("pk", flat=True).first()
                    if user_id is None:
                        raise CommandError("No se encontró ese usuario.")
                    accounts.revoke_account(actor_id=None, warehouse_id=warehouse.pk, user_id=user_id)
            completed = True
        except (accounts.AccountError, OSError) as exc:
            raise CommandError(str(exc)) from exc
        except DatabaseError as exc:
            raise CommandError("Oracle no pudo guardar la operación. Revisa el estado del esquema.") from exc
        finally:
            if receipt is not None and not completed:
                receipt.unlink(missing_ok=True)

        if receipt:
            self.stdout.write(f"Entrega privada: {receipt.relative_to(settings.BASE_DIR)}")
        else:
            self.stdout.write("Acceso actualizado.")

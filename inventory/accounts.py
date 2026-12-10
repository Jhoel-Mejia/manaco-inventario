"""Operaciones de identidad y asignación. Oracle valida y registra cada escritura."""
import re
import secrets

from django.contrib.auth.hashers import make_password
from django.db import DatabaseError, connection, transaction
from django.views.decorators.debug import sensitive_variables

from .models import Assignment


MANAGEABLE_ROLES = {
    Assignment.Role.CHIEF: (Assignment.Role.OPERATOR, Assignment.Role.SUPERVISOR),
    Assignment.Role.MANAGER: (Assignment.Role.CHIEF,),
}


class AccountError(Exception):
    pass


@sensitive_variables("parameters")
def _call(procedure, *parameters):
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.callproc(f"PKG_CUENTAS.{procedure}", parameters)
    except DatabaseError as exc:
        message = str(exc)
        business_error = re.search(r"ORA-2010[0-6]: ([^\n]+)", message)
        if business_error:
            raise AccountError(business_error[1]) from None
        if any(code in message for code in ("ORA-30006", "ORA-00060", "ORA-00054")):
            raise AccountError("La cuenta está siendo actualizada. Intenta de nuevo.") from None
        raise


@sensitive_variables("password")
def create_account(*, actor_id, warehouse_id, role, username, first_name, last_name):
    password = secrets.token_urlsafe(24)
    _call("crear", actor_id, warehouse_id, role, username, first_name, last_name, make_password(password))
    return password


def assign_account(*, actor_id, warehouse_id, role, username):
    _call("asignar", actor_id, warehouse_id, role, username)


def revoke_account(*, actor_id, warehouse_id, user_id):
    _call("retirar", actor_id, warehouse_id, user_id)


@sensitive_variables("password")
def reissue_password(*, actor_id, warehouse_id, user_id):
    password = secrets.token_urlsafe(24)
    _call("reemitir", actor_id, warehouse_id, user_id, make_password(password))
    return password


@sensitive_variables("password")
def reset_password(username):
    password = secrets.token_urlsafe(24)
    _call("restablecer", username, make_password(password))
    return password


@sensitive_variables("previous_hash")
def change_password(user, previous_hash):
    _call("cambiar_clave", user.pk, previous_hash, user.password)

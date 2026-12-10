from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods

from . import accounts
from .account_forms import AccountAssignmentForm, AccountCreationForm, AccountPasswordForm
from .models import AccountActivation, AccountEvent, Assignment
from .views import context


def _account_context(request):
    ctx = context(request)
    roles = accounts.MANAGEABLE_ROLES.get(ctx["role_code"])
    if not roles:
        raise PermissionDenied
    return ctx, roles


def _assignments(warehouse, roles):
    return Assignment.objects.filter(warehouse=warehouse, role__in=roles, user__is_active=True)


def _accounts_url(warehouse):
    return f"{reverse('accounts')}?warehouse={warehouse.pk}"


@sensitive_variables("password")
def _show_password(request, ctx, username, password):
    return render(request, "inventory/account_temporary_key.html", {
        **ctx, "username": username, "temporary_password": password,
    })


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
@sensitive_variables("password")
def account_list(request):
    ctx, roles = _account_context(request)
    warehouse = ctx["warehouse"]
    operation = request.POST.get("operation")
    creation = AccountCreationForm(request.POST if operation == "create" else None, roles=roles, prefix="new")
    assignment = AccountAssignmentForm(request.POST if operation == "assign" else None, roles=roles, prefix="existing")
    if request.method == "POST":
        form = {"create": creation, "assign": assignment}.get(operation)
        if form is None:
            raise PermissionDenied
        if form.is_valid():
            try:
                params = {"actor_id": request.user.pk, "warehouse_id": warehouse.pk, **form.cleaned_data}
                if operation == "create":
                    password = accounts.create_account(**params)
                    return _show_password(request, ctx, form.cleaned_data["username"], password)
                accounts.assign_account(**params)
            except accounts.AccountError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, "Acceso concedido en este almacén.")
                return redirect(_accounts_url(warehouse))
    assignments = _assignments(warehouse, roles).select_related("user").defer("user__password").annotate(
        pending=Exists(AccountActivation.objects.filter(user_id=OuterRef("user_id"))),
        other_warehouses=Exists(Assignment.objects.filter(user_id=OuterRef("user_id")).exclude(warehouse=warehouse)),
    ).order_by("user__username")
    page = Paginator(assignments, 40).get_page(request.GET.get("page"))
    events = AccountEvent.objects.filter(warehouse=warehouse, role__in=roles).select_related(
        "actor", "user",
    ).defer("actor__password", "user__password")[:12]
    return render(request, "inventory/accounts.html", {
        **ctx, "creation": creation, "assignment": assignment, "page": page, "events": events,
    })


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
@sensitive_variables("password")
def account_action(request, pk, operation):
    ctx, roles = _account_context(request)
    warehouse = ctx["warehouse"]
    assignment = get_object_or_404(
        _assignments(warehouse, roles).select_related("user").defer("user__password"), pk=pk,
    )
    reissue = operation == "reissue"
    error = None
    if request.method == "POST":
        params = {"actor_id": request.user.pk, "warehouse_id": warehouse.pk, "user_id": assignment.user_id}
        try:
            if reissue:
                password = accounts.reissue_password(**params)
                return _show_password(request, ctx, assignment.user.username, password)
            accounts.revoke_account(**params)
        except accounts.AccountError as exc:
            error = str(exc)
        else:
            messages.success(request, "Acceso retirado de este almacén.")
            return redirect(_accounts_url(warehouse))
    return render(request, "inventory/account_action.html", {
        **ctx, "assignment": assignment, "reissue": reissue, "error": error,
    })


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters()
@sensitive_variables("previous_hash")
def account_password(request):
    pending = request.account_activation
    ctx = {} if pending else context(request)
    expired = bool(pending and pending.expires_at <= timezone.now())
    form = AccountPasswordForm(request.user, request.POST or None, temporary=bool(pending))
    if request.method == "POST" and not expired and form.is_valid():
        previous_hash = request.user.password
        user = form.save(commit=False)
        try:
            accounts.change_password(user, previous_hash)
        except accounts.AccountError as exc:
            request.user.password = previous_hash
            form.add_error(None, str(exc))
        else:
            update_session_auth_hash(request, user)
            if pending:
                messages.success(request, "Contraseña actualizada. Ya puedes ingresar al almacén.")
                return redirect("stock")
            messages.success(request, "Tu contraseña se actualizó correctamente.")
            return redirect(reverse("account_password") + f"?warehouse={ctx['warehouse'].pk}")
    template = "inventory/account_activate.html" if pending else "inventory/account_password.html"
    return render(request, template, {**ctx, "form": form, "expired": expired})

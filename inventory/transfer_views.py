from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods

from .models import Balance, Transfer, TransferDiscrepancy
from .services import InventoryError
from .transfer_forms import (TransferForm, TransferReserveForm, TransferCancelForm,
                             TransferDispatchForm, TransferReceiveForm, TransferDifferenceForm,
                             TransferResolveForm)
from .transfers import (create_transfer, reserve_transfer, cancel_transfer, dispatch_transfer,
                        receive_transfer, report_discrepancy, resolve_discrepancy)
from .views import context


def _transfer(request, pk):
    ctx = context(request)
    if not ctx["can_transfer"]:
        raise PermissionDenied
    transfer = get_object_or_404(Transfer.objects.select_related(
        "source", "destination", "lot__product", "location", "created_by"),
        Q(source=ctx["warehouse"]) | Q(destination=ctx["warehouse"]), pk=pk)
    return ctx, transfer


@login_required
@require_GET
def transfer_list(request):
    ctx = context(request)
    if not ctx["can_transfer"]:
        raise PermissionDenied
    items = Transfer.objects.filter(Q(source=ctx["warehouse"]) | Q(destination=ctx["warehouse"])).select_related(
        "source", "destination", "lot__product")
    ctx["page"] = Paginator(items, 20).get_page(request.GET.get("page"))
    return render(request, "inventory/transfers.html", ctx)


@login_required
@require_http_methods(["GET", "POST"])
def transfer_new(request):
    ctx = context(request)
    if not ctx["can_catalog"]:
        raise PermissionDenied
    form = TransferForm(request.POST if request.method == "POST" else None, warehouse=ctx["warehouse"])
    preview = False
    if request.method == "POST" and form.is_valid():
        if request.POST.get("confirm") == "yes":
            data = form.cleaned_data
            try:
                transfer = create_transfer(key=data["key"], user=request.user, source_id=ctx["warehouse"].id,
                    destination_id=data["destination"].id, lot_id=data["lot"].id, location_id=data["location"].id,
                    quantity=data["quantity"], document=data["request_document"], notes=data["notes"])
            except InventoryError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, f"{transfer.number} creada y autorizada; pendiente de reserva en origen.")
                return redirect(reverse("transfer_detail", args=[transfer.pk]) + f"?warehouse={ctx['warehouse'].id}")
        else:
            preview = True
    ctx.update({"form": form, "preview": preview})
    return render(request, "inventory/transfer_form.html", ctx)


@login_required
@require_GET
def transfer_detail(request, pk):
    ctx, transfer = _transfer(request, pk)
    origin = ctx["warehouse"].id == transfer.source_id
    operator = ctx["can_operate_transfer"]
    pending = transfer.status in (Transfer.Status.PENDING, Transfer.Status.RESERVED)
    balance = Balance.objects.filter(lot=transfer.lot, location=transfer.location).select_related("lot").first() if origin else None
    discrepancies = list(transfer.discrepancies.select_related("created_by", "resolved_by", "movement"))
    pending_discrepancy = next((item for item in discrepancies if item.status == TransferDiscrepancy.Status.PENDING), None)
    ctx.update({"transfer": transfer, "balance": balance,
        "discrepancies": discrepancies, "pending_discrepancy": pending_discrepancy,
        "can_reserve_transfer": origin and operator and transfer.status == Transfer.Status.PENDING,
        "can_dispatch_transfer": origin and operator and transfer.status == Transfer.Status.RESERVED,
        "can_cancel_transfer": origin and pending,
        "can_receive_transfer": not origin and operator and transfer.status == Transfer.Status.IN_TRANSIT,
        "can_report_difference": not origin and operator and pending_discrepancy is None and transfer.status in (
            Transfer.Status.IN_TRANSIT, Transfer.Status.RECEIVED, Transfer.Status.CLOSED_DIFF),
        "can_resolve_difference": not origin and ctx["can_catalog"]
            and transfer.status == Transfer.Status.DIFFERENCE and pending_discrepancy is not None,
        "movements": transfer.movements.select_related("location__warehouse", "user").order_by("happened_at", "id")})
    return render(request, "inventory/transfer_detail.html", ctx)


@login_required
@require_http_methods(["GET", "POST"])
def transfer_resolve(request, pk, discrepancy_id):
    ctx, transfer = _transfer(request, pk)
    if ctx["warehouse"].id != transfer.destination_id or not ctx["can_catalog"]:
        raise PermissionDenied
    discrepancy = get_object_or_404(
        TransferDiscrepancy.objects.select_related("created_by", "resolved_by", "movement"),
        pk=discrepancy_id, transfer=transfer,
    )
    if transfer.status != Transfer.Status.DIFFERENCE or discrepancy.status != TransferDiscrepancy.Status.PENDING:
        messages.error(request, "Esta acta ya fue resuelta o la GTI no tiene una diferencia pendiente.")
        return redirect(reverse("transfer_detail", args=[transfer.pk]) + f"?warehouse={ctx['warehouse'].id}")
    form = TransferResolveForm(request.POST if request.method == "POST" else None,
                               discrepancy=discrepancy, warehouse=ctx["warehouse"])
    preview = False
    if request.method == "POST" and form.is_valid():
        if request.POST.get("confirm") == "yes":
            data = form.cleaned_data
            location = data.get("location")
            try:
                resolved = resolve_discrepancy(
                    key=data["key"], user_id=request.user.id, warehouse_id=ctx["warehouse"].id,
                    discrepancy_id=discrepancy.pk, decision=data["decision"],
                    location_id=location.pk if location else None,
                    document=data["document"], reason=data["reason"],
                )
            except InventoryError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, f"Resolución registrada para {transfer.number}: {resolved.get_resolution_display()}.")
                if resolved.movement_id:
                    return redirect("receipt", pk=resolved.movement_id)
                return redirect(reverse("transfer_detail", args=[transfer.pk]) + f"?warehouse={ctx['warehouse'].id}")
        else:
            preview = True
    decision_labels = dict(form.fields["decision"].choices)
    ctx.update({
        "transfer": transfer, "discrepancy": discrepancy, "form": form, "preview": preview,
        "preview_decision_label": decision_labels.get(form.cleaned_data.get("decision"), "") if preview else "",
    })
    return render(request, "inventory/transfer_resolve.html", ctx)


ACTIONS = {
    "reserve": (TransferReserveForm, reserve_transfer, "Reservar transferencia", "La reserva reduce el disponible en origen; el stock físico no cambia.", "reserva"),
    "cancel": (TransferCancelForm, cancel_transfer, "Cancelar transferencia", "Solo antes del despacho. Se liberará exactamente la reserva de esta GTI.", "cancelación"),
    "dispatch": (TransferDispatchForm, dispatch_transfer, "Despachar transferencia", "Confirme la salida física. La mercancía quedará en tránsito y ya no podrá cancelar.", "despacho"),
    "receive": (TransferReceiveForm, receive_transfer, "Recibir transferencia", "Registre solo la cantidad conforme. El resto permanece en tránsito para otra recepción o acta.", "recepción"),
    "difference": (TransferDifferenceForm, report_discrepancy, "Documentar diferencia", "El acta bloquea nuevas recepciones. La cantidad y el valor quedan pendientes de resolución por jefatura; no se ajusta stock.", "acta"),
}


@login_required
@require_http_methods(["GET", "POST"])
def transfer_action(request, pk, action):
    ctx, transfer = _transfer(request, pk)
    destination_action = action in ("receive", "difference")
    expected = transfer.destination_id if destination_action else transfer.source_id
    if ctx["warehouse"].id != expected or (action != "cancel" and not ctx["can_operate_transfer"]):
        raise PermissionDenied
    form_class, operation, title, help_text, label = ACTIONS[action]
    kwargs = {"transfer": transfer, "warehouse": ctx["warehouse"]} if action == "receive" else {}
    form = form_class(request.POST if request.method == "POST" else None, **kwargs)
    preview = False
    if request.method == "POST" and form.is_valid():
        if request.POST.get("confirm") == "yes":
            data = dict(form.cleaned_data)
            if "location" in data:
                data["location_id"] = data.pop("location").id
            try:
                result = operation(user_id=request.user.id, warehouse_id=ctx["warehouse"].id,
                                   transfer_id=transfer.id, **data)
            except InventoryError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, f"{title}: confirmación registrada para {transfer.number}.")
                if action in ("dispatch", "receive"):
                    return redirect("receipt", pk=result.pk)
                return redirect(reverse("transfer_detail", args=[transfer.pk]) + f"?warehouse={ctx['warehouse'].id}")
        else:
            preview = True
    ctx.update({"transfer": transfer, "form": form, "preview": preview,
                "action_title": title, "action_help": help_text, "action_label": label, "action": action})
    return render(request, "inventory/transfer_action.html", ctx)

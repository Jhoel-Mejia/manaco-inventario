from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from .completion_forms import DeclareProductionForm, ReceiveProductionForm, ReturnProductionForm
from .completions import declare_production, receive_production, return_production
from .dispositions import deliveries_with_dispositions
from .models import MaterialDisposition, ProductionCompletion, WorkOrder
from .services import InventoryError
from .views import context


@login_required
@require_http_methods(["GET", "POST"])
def production_declare(request, pk):
    ctx = context(request)
    if not ctx["can_declare_scrap"]:
        raise PermissionDenied
    order = get_object_or_404(WorkOrder.objects.select_related("product"), pk=pk, warehouse=ctx["warehouse"])
    form = DeclareProductionForm(request.POST or None, order=order)
    preview = False
    if request.method == "POST" and form.is_valid():
        if request.POST.get("confirm") == "yes":
            values = form.cleaned_data
            try:
                result = declare_production(key=values["key"], user_id=request.user.pk,
                    warehouse_id=ctx["warehouse"].pk, order_id=order.pk, quantity=values["quantity"],
                    document=values["document"], reason=values["reason"],
                    consumption_confirmed=values["consumption_confirmed"])
            except InventoryError as exc:
                form.add_error(None, str(exc))
            else:
                return redirect("completion_detail", pk=result.pk)
        else:
            preview = True
    pending = MaterialDisposition.objects.filter(delivery__reservation__material__work_order=order,
        status=MaterialDisposition.Status.PENDING).exists()
    ctx.update({"order": order, "form": form, "preview": preview, "pending_scrap": pending,
        "deliveries": Paginator(deliveries_with_dispositions(order), 20).get_page(request.GET.get("page")),
        "can_submit": order.status == WorkOrder.Status.IN_PROGRESS and not pending})
    return render(request, "inventory/production_declare.html", ctx)


@login_required
@require_http_methods(["GET", "POST"])
def completion_detail(request, pk):
    ctx = context(request)
    if not ctx["can_production"]:
        raise PermissionDenied
    completion = get_object_or_404(ProductionCompletion.objects.select_related(
        "work_order__product", "created_by", "reviewed_by", "movement__lot", "movement__location"),
        pk=pk, work_order__warehouse=ctx["warehouse"])
    action = request.POST.get("action", "receive")
    receive_form = ReceiveProductionForm(request.POST if request.method=="POST" and action=="receive" else None,
        warehouse=ctx["warehouse"], product=completion.work_order.product)
    return_form = ReturnProductionForm(request.POST if request.method=="POST" and action=="return" else None,
        prefix="return")
    preview = False
    if request.method == "POST":
        if not ctx["can_reserve_production"] or action not in {"receive", "return"}:
            raise PermissionDenied
        form = receive_form if action=="receive" else return_form
        if form.is_valid():
            if request.POST.get("confirm") == "yes":
                values = form.cleaned_data
                try:
                    if action == "receive":
                        receive_production(key=values["key"], user_id=request.user.pk,
                            warehouse_id=ctx["warehouse"].pk, completion_id=completion.pk,
                            lot_code=values["lot_code"], location_id=values["location"].pk,
                            expires_on=values["expires_on"], document=values["document"],
                            inspection_note=values["inspection_note"], inspected=values["inspected"])
                    else:
                        return_production(user_id=request.user.pk, warehouse_id=ctx["warehouse"].pk,
                            completion_id=completion.pk, reason=values["reason"])
                except InventoryError as exc:
                    form.add_error(None, str(exc))
                else:
                    messages.success(request, "Recepción y cierre registrados." if action=="receive" else "Declaración devuelta para corregir.")
                    return redirect("completion_detail", pk=completion.pk)
            else:
                preview = True
    rows = completion.consumptions.select_related("delivery__lot__product", "delivery__location")
    ctx.update({"completion": completion, "order": completion.work_order,
        "lines": Paginator(rows, 20).get_page(request.GET.get("page")),
        "receive_form": receive_form, "return_form": return_form, "action": action, "preview": preview,
        "can_review": ctx["can_reserve_production"] and (
            completion.status == ProductionCompletion.Status.PENDING or request.method=="POST")})
    return render(request, "inventory/completion_detail.html", ctx)

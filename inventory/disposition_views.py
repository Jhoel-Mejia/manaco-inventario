from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_http_methods

from .disposition_forms import DispositionForm, ScrapReviewForm
from .dispositions import deliveries_with_dispositions, register_disposition, review_scrap
from .models import MaterialDisposition, Movement, WorkOrder
from .services import InventoryError
from .views import context


def _delivery(pk, ctx):
    if not ctx["can_production"]:
        raise PermissionDenied
    source = get_object_or_404(Movement.objects.select_related("reservation__material__work_order"),
        pk=pk, kind="SALIDA", reservation__isnull=False,
        reservation__material__work_order__warehouse=ctx["warehouse"], location__warehouse=ctx["warehouse"])
    order = source.reservation.material.work_order
    return get_object_or_404(deliveries_with_dispositions(order), pk=pk), order


@login_required
@require_GET
def delivery_dispositions(request, pk):
    ctx = context(request)
    delivery, order = _delivery(pk, ctx)
    events = delivery.dispositions.select_related("created_by", "reviewed_by", "movement", "location")
    ctx.update({"delivery": delivery, "order": order,
        "events": Paginator(events, 20).get_page(request.GET.get("page")),
        "can_return": ctx["can_reserve_production"] and order.status == WorkOrder.Status.IN_PROGRESS,
        "can_declare_scrap": ctx["can_declare_scrap"] and order.status == WorkOrder.Status.IN_PROGRESS})
    return render(request, "inventory/delivery_dispositions.html", ctx)


@login_required
@require_http_methods(["GET", "POST"])
def disposition_new(request, pk, kind):
    ctx = context(request)
    delivery, order = _delivery(pk, ctx)
    is_return = kind == MaterialDisposition.Kind.RETURN
    if not (ctx["can_reserve_production"] if is_return else ctx["can_declare_scrap"]):
        raise PermissionDenied
    form = DispositionForm(request.POST or None, delivery=delivery, warehouse=ctx["warehouse"], kind=kind)
    preview = False
    if request.method == "POST" and form.is_valid():
        if request.POST.get("confirm") == "yes":
            values = form.cleaned_data
            try:
                event = register_disposition(key=values["key"], user_id=request.user.id,
                    warehouse_id=ctx["warehouse"].id, delivery_id=delivery.pk, kind=kind,
                    quantity=values["quantity"], document=values["document"], note=values["note"],
                    location_id=values["location"].pk if is_return else None)
            except InventoryError as exc:
                form.add_error(None, str(exc))
            else:
                return redirect("disposition_detail", pk=event.pk)
        else:
            preview = True
    ctx.update({"delivery": delivery, "order": order, "form": form, "preview": preview,
        "is_return": is_return, "action_title": "Devolución útil" if is_return else "Declarar merma"})
    return render(request, "inventory/disposition_form.html", ctx)


@login_required
@require_http_methods(["GET", "POST"])
def disposition_detail(request, pk):
    ctx = context(request)
    if not ctx["can_production"]:
        raise PermissionDenied
    event = get_object_or_404(MaterialDisposition.objects.select_related(
        "delivery__lot__product", "delivery__reservation__material__work_order", "created_by",
        "reviewed_by", "location", "movement"), pk=pk,
        delivery__reservation__material__work_order__warehouse=ctx["warehouse"])
    can_review = ctx["can_authorize"] and event.kind == MaterialDisposition.Kind.SCRAP
    form = ScrapReviewForm(request.POST or None)
    preview = False
    if request.method == "POST":
        if not can_review:
            raise PermissionDenied
        if form.is_valid():
            if request.POST.get("confirm") == "yes":
                try:
                    review_scrap(user_id=request.user.id, warehouse_id=ctx["warehouse"].id,
                        disposition_id=event.pk, decision=form.cleaned_data["decision"],
                        reason=form.cleaned_data["reason"])
                except InventoryError as exc:
                    form.add_error(None, str(exc))
                else:
                    messages.success(request, "Revisión de merma registrada.")
                    return redirect("disposition_detail", pk=event.pk)
            else:
                preview = True
    ctx.update({"event": event, "order": event.delivery.reservation.material.work_order,
        "form": form, "preview": preview,
        "show_review": can_review and (event.status == MaterialDisposition.Status.PENDING or request.method == "POST")})
    return render(request, "inventory/disposition_detail.html", ctx)

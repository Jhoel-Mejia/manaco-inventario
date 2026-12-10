"""Vistas de mantenimiento conservador de catálogos y calidad de lotes."""
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST, require_http_methods

from .catalog import (CatalogError, change_lot_quality, toggle_location_active,
                      update_product, update_supplier)
from .forms import LotQualityForm, ProductEditForm, SupplierEditForm
from .models import Balance, Location, Lot, Product, Supplier
from .services import InventoryError
from .views import context


@login_required
@require_http_methods(["GET", "POST"])
def product_edit(request, pk):
    ctx = context(request)
    if not ctx["can_catalog"]:
        raise PermissionDenied
    product = get_object_or_404(Product, pk=pk)
    form = ProductEditForm(request.POST or None, instance=product)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            product = update_product(
                product_id=product.pk,
                name=data["name"],
                family=data["family"],
                manufacturable=data["manufacturable"],
                size=data["size"],
                color=data["color"],
                perishable=data["perishable"],
                active=data["active"],
            )
        except CatalogError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, f"Producto «{product.sku}» actualizado.")
            return redirect(reverse("catalog") + f"?warehouse={ctx['warehouse'].id}#productos")
    ctx.update({"product": product, "form": form})
    return render(request, "inventory/product_edit.html", ctx)


@login_required
@require_http_methods(["GET", "POST"])
def lot_quality(request, pk):
    ctx = context(request)
    if not ctx["can_catalog"]:
        raise PermissionDenied
    lot = get_object_or_404(Lot.objects.select_related("product"), pk=pk)
    balances = list(
        Balance.objects.filter(lot=lot)
        .select_related("location__warehouse")
        .order_by("location__warehouse__city", "location__code")
    )
    total_reserved = sum((b.reserved for b in balances), Decimal("0"))
    events = list(lot.quality_events.select_related("warehouse", "created_by")[:20])
    is_terminal = lot.quality == Lot.Quality.REJECTED
    form = None if is_terminal else LotQualityForm(request.POST if request.method == "POST" else None, lot=lot)
    preview = False
    if request.method == "POST" and form is not None and form.is_valid():
        if request.POST.get("confirm") == "yes":
            data = form.cleaned_data
            try:
                event = change_lot_quality(
                    key=data["key"],
                    user_id=request.user.id,
                    warehouse_id=ctx["warehouse"].id,
                    lot_id=lot.pk,
                    new_quality=data["new_quality"],
                    document=data["document"],
                    reason=data["reason"],
                )
            except InventoryError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(
                    request,
                    f"Calidad del lote «{lot.code}» actualizada: {event.get_previous_quality_display()} → {event.get_new_quality_display()}.",
                )
                return redirect(reverse("lot_quality", args=[lot.pk]) + f"?warehouse={ctx['warehouse'].id}")
        else:
            preview = True
    preview_label = ""
    if preview and form is not None:
        preview_label = dict(form.fields["new_quality"].choices).get(form.cleaned_data.get("new_quality"), "")
    ctx.update({
        "lot": lot,
        "balances": balances,
        "total_reserved": total_reserved,
        "events": events,
        "is_terminal": is_terminal,
        "form": form,
        "preview": preview,
        "preview_label": preview_label,
    })
    return render(request, "inventory/lot_quality.html", ctx)


@login_required
@require_POST
def location_toggle(request, pk):
    ctx = context(request)
    if not ctx["can_catalog"]:
        raise PermissionDenied
    location = get_object_or_404(Location, pk=pk, warehouse=ctx["warehouse"])
    target = not location.active
    try:
        location = toggle_location_active(location_id=location.pk, warehouse_id=ctx["warehouse"].id, active=target)
    except CatalogError as exc:
        messages.error(request, str(exc))
    else:
        state = "activada" if location.active else "desactivada"
        messages.success(request, f"Ubicación «{location.code}» {state}.")
    return redirect(reverse("catalog") + f"?warehouse={ctx['warehouse'].id}#ubicaciones")


@login_required
@require_http_methods(["GET", "POST"])
def supplier_edit(request, pk):
    ctx = context(request)
    if not ctx["can_catalog"]:
        raise PermissionDenied
    supplier = get_object_or_404(Supplier, pk=pk)
    form = SupplierEditForm(request.POST or None, instance=supplier)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            supplier = update_supplier(
                supplier_id=supplier.pk,
                name=data["name"],
                active=data["active"],
                lead_time_days=data["lead_time_days"],
                contact=data["contact"],
            )
        except CatalogError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, f"Proveedor «{supplier.code}» actualizado.")
            return redirect(reverse("supplier_list") + f"?warehouse={ctx['warehouse'].id}")
    ctx.update({"supplier": supplier, "form": form})
    return render(request, "inventory/supplier_edit.html", ctx)

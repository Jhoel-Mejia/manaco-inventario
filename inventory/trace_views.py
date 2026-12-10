from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_GET

from .traceability import direct_consumptions, lot_movements, movement_order, transfers_for, visible_lots
from .views import context


def _trace_context(request):
    ctx = context(request)
    if not ctx["can_report"]:
        raise PermissionDenied
    return ctx


@login_required
@require_GET
def trace_list(request):
    ctx = _trace_context(request)
    sku = request.GET.get("sku", "").strip()[:40]
    code = request.GET.get("lote", "").strip()[:40]
    lots = visible_lots(ctx["warehouse"])
    if sku:
        lots = lots.filter(product__sku__icontains=sku)
    if code:
        lots = lots.filter(code__icontains=code)
    page = Paginator(lots.order_by("product__sku", "code", "pk"), 25).get_page(request.GET.get("page"))
    return render(request, "inventory/trace_list.html", {**ctx, "page": page, "sku": sku, "code": code})


@login_required
@require_GET
def trace_detail(request, pk):
    ctx = _trace_context(request)
    warehouse = ctx["warehouse"]
    lot = get_object_or_404(visible_lots(warehouse), pk=pk)
    consumptions = direct_consumptions(warehouse)
    sections = [
        ("movimientos", "Movimientos y documentos", lot_movements(lot, warehouse)),
        ("calidad", "Cambios de calidad", lot.quality_events.filter(warehouse=warehouse).select_related("created_by")),
        ("transferencias", "Transferencias", transfers_for(warehouse).filter(lot=lot).select_related("source", "destination").order_by("-created_at", "-pk")),
        ("origen", "Materiales consumidos", consumptions.filter(completion__movement__lot=lot)),
        ("destino", "Lotes fabricados con este material", consumptions.filter(delivery__lot=lot)),
    ]
    pages = [{"key": key, "title": title, "page": Paginator(rows, 20).get_page(request.GET.get(key))}
             for key, title, rows in sections]
    for movement in pages[0]["page"]:
        movement.trace_order = movement_order(movement)
    return render(request, "inventory/trace_detail.html", {**ctx, "lot": lot, "sections": pages})

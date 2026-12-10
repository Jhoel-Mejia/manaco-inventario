from decimal import Decimal
import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import connection, DatabaseError, IntegrityError, transaction
from django.db.models import Count, Q, Sum
from django.db.models.functions import Coalesce
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST, require_http_methods
from .forms import (MovementForm, ProductForm, LotForm, LocationForm, SupplierForm,
                    PurchaseOrderForm, PurchaseLineForm, ReceivePurchaseForm,
                    BOMForm, BOMLineForm, WorkOrderForm, ReserveMaterialForm, DeliverMaterialForm)
from .models import (Assignment, Balance, BillOfMaterials, Location, Lot, Movement,
                     Product, PurchaseOrder, PurchaseOrderLine, Reservation, Supplier,
                     WorkOrder, WorkOrderMaterial, ReplenishmentRecommendation)
from .production import (ProductionError, activate_bom, add_bom_line, authorize_work_order,
                         cancel_work_order, create_bom, create_work_order, deliver_material,
                         reserve_material)
from .purchasing import (PurchaseError, add_purchase_line, approve_purchase_order,
                         cancel_purchase_order, create_purchase_order, receive_purchase_line)
from .services import InventoryError, register_movement
from .dispositions import deliveries_with_dispositions


SESSION_WAREHOUSE = "warehouse_id"


def context(request, warehouse_id=None, remember=True):
    """Resuelve el almacén activo y comprueba la asignación vigente en cada petición.

    Prioridad: almacén indicado por la vista o por URL/formulario, preferencia de
    sesión y, por último, la primera asignación ordenada de forma determinista.
    Una preferencia guardada no concede acceso: se contrasta siempre con las
    asignaciones actuales del usuario.
    """
    assignments = list(Assignment.objects.filter(
        user=request.user, warehouse__active=True
    ).select_related("warehouse").order_by("warehouse__city", "warehouse__code"))
    if not assignments:
        raise PermissionDenied("No tiene un almacén asignado.")

    requested = warehouse_id or request.GET.get("warehouse") or request.POST.get("warehouse")
    explicit = requested not in (None, "")
    if not explicit:
        requested = request.session.get(SESSION_WAREHOUSE)

    chosen = None
    if requested not in (None, ""):
        if not str(requested).isdigit() or len(str(requested)) > 18:
            raise Http404
        requested_id = int(requested)
        chosen = next((a for a in assignments if a.warehouse_id == requested_id), None)
        if chosen is None and explicit:
            raise Http404
    if chosen is None:
        chosen = assignments[0]
    if remember:
        request.session[SESSION_WAREHOUSE] = chosen.warehouse_id
    return {"warehouses": [a.warehouse for a in assignments], "warehouse": chosen.warehouse,
            "role": ("Producción" if chosen.role == "SUPERVISOR" else chosen.get_role_display()),
            "role_code": chosen.role, "can_manage_accounts": chosen.role in ("JEFE", "GERENTE"),
            "can_write": chosen.role in ["BODEGUERO", "JEFE"],
            "can_catalog": chosen.role == "JEFE", "can_purchase": chosen.role in ["BODEGUERO", "JEFE"],
            "can_receive_purchase": chosen.role == "BODEGUERO",
            "can_production": chosen.role in ["SUPERVISOR", "JEFE", "BODEGUERO"],
            "can_create_work_order": chosen.role in ["SUPERVISOR", "JEFE"],
            "can_authorize": chosen.role == "JEFE",
            "can_cancel_work_order": chosen.role == "JEFE",
            "can_reserve_production": chosen.role == "BODEGUERO",
            "can_declare_scrap": chosen.role == "SUPERVISOR",
            "can_bom": chosen.role == "JEFE",
            "can_report": chosen.role in ["JEFE", "GERENTE"],
            "can_export_reports": chosen.role == "GERENTE",
            "can_transfer": chosen.role in ["BODEGUERO", "JEFE"],
            "can_operate_transfer": chosen.role == "BODEGUERO",
            "can_calibrate": chosen.role == "JEFE",
            "can_simulate": chosen.role in ["JEFE", "GERENTE"],
            "can_control": chosen.role in Assignment.Role.values}


@login_required
@require_GET
def stock(request):
    ctx = context(request)
    balances = Balance.objects.filter(location__warehouse=ctx["warehouse"]).select_related("lot__product", "location")
    query = request.GET.get("q", "").strip()[:100]
    if query:
        balances = balances.filter(Q(lot__product__sku__icontains=query) | Q(lot__product__name__icontains=query) | Q(lot__code__icontains=query))
    locations = Location.objects.filter(warehouse=ctx["warehouse"])
    ctx.update({"page": Paginator(balances.order_by("lot__product__name", "id"), 20).get_page(request.GET.get("page")),
                "query": query, "product_count": balances.values("lot__product").distinct().count(),
                "lot_count": balances.values("lot").distinct().count(),
                "movement_count": Movement.objects.filter(location__warehouse=ctx["warehouse"]).count(),
                "location_count": locations.count(),
                "active_location_count": locations.filter(active=True).count()})
    return render(request, "inventory/stock.html", ctx)


@login_required
@require_http_methods(["GET", "POST"])
def movement_new(request):
    ctx = context(request)
    if not ctx["can_write"]:
        raise PermissionDenied
    ctx["active_location_count"] = Location.objects.filter(warehouse=ctx["warehouse"], active=True).count()
    form = MovementForm(request.POST or None, warehouse=ctx["warehouse"])
    preview = False
    if request.method == "POST" and form.is_valid():
        if request.POST.get("confirm") == "yes":
            values = form.cleaned_data
            try:
                result = register_movement(key=values["key"], user_id=request.user.id,
                    warehouse_id=ctx["warehouse"].id, lot_id=values["lot"].id, location_id=values["location"].id,
                    kind=values["kind"], quantity=values["quantity"], unit_cost=values["unit_cost"],
                    document=values["document"], note=values["note"])
            except InventoryError as exc:
                form.add_error(None, str(exc))
            else:
                return redirect("receipt", pk=result.pk)
        else:
            preview = True
    ctx.update({"form": form, "preview": preview})
    return render(request, "inventory/movement.html", ctx)


@login_required
@require_GET
def receipt(request, pk):
    movement = get_object_or_404(Movement.objects.select_related("lot__product", "location__warehouse", "user", "purchase_line__purchase_order", "transfer", "material_return", "production_completion"), pk=pk,
        location__warehouse__assignment__user=request.user)
    ctx = context(request, warehouse_id=movement.location.warehouse_id, remember=False)
    ctx["movement"] = movement
    ctx["warehouse"] = movement.location.warehouse
    return render(request, "inventory/receipt.html", ctx)


@login_required
@require_GET
def kardex(request):
    ctx = context(request)
    items = Movement.objects.filter(location__warehouse=ctx["warehouse"]).select_related("lot__product", "location", "user")
    sku = request.GET.get("sku", "").strip()[:40]
    if sku:
        items = items.filter(lot__product__sku=sku)
    ctx.update({"page": Paginator(items, 25).get_page(request.GET.get("page")), "sku": sku})
    return render(request, "inventory/kardex.html", ctx)


@login_required
@require_http_methods(["GET", "POST"])
def catalog(request):
    ctx = context(request)
    if not ctx["can_catalog"]:
        raise PermissionDenied
    form_type = request.POST.get("form_type", "product")
    classes = {"product": ProductForm, "lot": LotForm, "location": LocationForm}
    if form_type not in classes:
        raise PermissionDenied
    forms = {key: klass(request.POST if request.method == "POST" and key == form_type else None, prefix=key)
             for key, klass in classes.items()}
    if request.method == "POST" and forms[form_type].is_valid():
        obj = forms[form_type].save(commit=False)
        if form_type == "location":
            obj.warehouse = ctx["warehouse"]
            duplicate = f"Ya existe la ubicación «{obj.code}» en {obj.warehouse.name}. Use un código distinto."
            if Location.objects.filter(warehouse=obj.warehouse, code=obj.code).exists():
                forms[form_type].add_error("code", duplicate)
            else:
                try:
                    with transaction.atomic():
                        obj.save()
                except IntegrityError:
                    forms[form_type].add_error("code", duplicate)
                else:
                    return redirect(reverse("catalog") + f"?warehouse={obj.warehouse.id}&created={obj.pk}#ubicaciones")
        else:
            obj.save()
            if form_type == "product":
                messages.success(request, f"Producto «{obj.sku}» creado. El catálogo de productos y lotes es compartido entre almacenes.")
            else:
                messages.success(request, f"Lote «{obj.code}» creado para «{obj.product.name}». Es compartido entre almacenes.")
            return redirect(reverse("catalog") + f"?warehouse={ctx['warehouse'].id}")
    locations = Location.objects.filter(warehouse=ctx["warehouse"]).annotate(
        lot_count=Count("balance__lot", distinct=True),
        # Solo distingue cero de saldo positivo; las cifras se muestran por unidad.
        quantity=Coalesce(Sum("balance__quantity"), Decimal("0")),
    ).order_by("code")
    location_total = locations.count()
    active_location_total = locations.filter(active=True).count()
    query = request.GET.get("q", "").strip()[:100]
    if query:
        locations = locations.filter(code__icontains=query)
    unit_totals = {}
    for item in Balance.objects.filter(location__in=locations).values(
            "location_id", "lot__product__unit").annotate(quantity=Sum("quantity"), reserved=Sum("reserved")).order_by("lot__product__unit"):
        unit_totals.setdefault(item["location_id"], []).append(item)
    for location in locations:
        location.unit_totals = unit_totals.get(location.pk, [])
    created_location = None
    created_id = request.GET.get("created", "")
    if request.method == "GET" and created_id.isdigit() and len(created_id) <= 18:
        created_location = Location.objects.filter(warehouse=ctx["warehouse"], pk=int(created_id)).first()
    products = Product.objects.order_by("sku")
    lots = Lot.objects.select_related("product").annotate(
        total_quantity=Coalesce(Sum("balance__quantity"), Decimal("0")),
        total_reserved=Coalesce(Sum("balance__reserved"), Decimal("0")),
    ).order_by("product__sku", "code")
    ctx.update({"forms": forms, "locations": locations, "query": query,
                "location_total": location_total, "active_location_total": active_location_total,
                "created_location": created_location,
                "products": products, "lots": lots,
                "product_count": products.count(), "lot_count": lots.count()})
    return render(request, "inventory/catalog.html", ctx)


@login_required
@require_GET
def purchase_list(request):
    ctx = context(request)
    if not ctx["can_purchase"]:
        raise PermissionDenied
    orders = PurchaseOrder.objects.filter(warehouse=ctx["warehouse"]).select_related(
        "supplier", "created_by", "approved_by").prefetch_related("lines__product")
    status = request.GET.get("status", "").strip()
    if status in PurchaseOrder.Status.values:
        orders = orders.filter(status=status)
    else:
        status = ""
    ctx.update({"page": Paginator(orders, 20).get_page(request.GET.get("page")),
                "status": status, "statuses": PurchaseOrder.Status.choices,
                "supplier_count": Supplier.objects.filter(active=True).count()})
    return render(request, "inventory/purchases.html", ctx)


@login_required
@require_http_methods(["GET", "POST"])
def purchase_new(request):
    ctx = context(request)
    if not ctx["can_catalog"]:
        raise PermissionDenied
    form = PurchaseOrderForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            order = create_purchase_order(warehouse=ctx["warehouse"], supplier=form.cleaned_data["supplier"],
                user=request.user, expected_on=form.cleaned_data["expected_on"], notes=form.cleaned_data["notes"])
        except PurchaseError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, f"OC {order.number} creada en borrador. Agregue líneas y apruébela.")
            return redirect("purchase_detail", pk=order.pk)
    ctx["form"] = form
    return render(request, "inventory/purchase_form.html", ctx)


@login_required
@require_GET
def purchase_detail(request, pk):
    ctx = context(request)
    if not ctx["can_purchase"]:
        raise PermissionDenied
    order = get_object_or_404(PurchaseOrder.objects.select_related("supplier", "created_by", "approved_by")
        .prefetch_related("lines__product"), pk=pk, warehouse=ctx["warehouse"])
    ctx.update({"order": order,
                "replenishments": ReplenishmentRecommendation.objects.filter(purchase_line__purchase_order=order).select_related("policy__product"),
                "has_received": order.lines.filter(received_quantity__gt=0).exists(),
                "can_receive": ctx["can_receive_purchase"] and order.status in (PurchaseOrder.Status.APPROVED, PurchaseOrder.Status.PARTIAL)})
    return render(request, "inventory/purchase_detail.html", ctx)


@login_required
@require_http_methods(["GET", "POST"])
def purchase_line_new(request, pk):
    ctx = context(request)
    if not ctx["can_catalog"]:
        raise PermissionDenied
    order = get_object_or_404(PurchaseOrder, pk=pk, warehouse=ctx["warehouse"])
    if order.status != PurchaseOrder.Status.DRAFT:
        messages.error(request, "Solo se agregan líneas a una OC en borrador.")
        return redirect("purchase_detail", pk=order.pk)
    form = PurchaseLineForm(request.POST or None, order=order)
    if request.method == "POST" and form.is_valid():
        try:
            add_purchase_line(order=order, product=form.cleaned_data["product"],
                quantity=form.cleaned_data["quantity"], unit_cost=form.cleaned_data["unit_cost"])
        except PurchaseError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Línea agregada a la OC.")
            return redirect("purchase_detail", pk=order.pk)
    ctx.update({"order": order, "form": form})
    return render(request, "inventory/purchase_line_form.html", ctx)


@login_required
@require_POST
def purchase_approve(request, pk):
    ctx = context(request)
    if not ctx["can_catalog"]:
        raise PermissionDenied
    order = get_object_or_404(PurchaseOrder, pk=pk, warehouse=ctx["warehouse"])
    try:
        order = approve_purchase_order(order=order, user=request.user)
    except PurchaseError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"OC {order.number} aprobada. Ya puede recibirse.")
    return redirect("purchase_detail", pk=order.pk)


@login_required
@require_POST
def purchase_cancel(request, pk):
    ctx = context(request)
    if not ctx["can_catalog"]:
        raise PermissionDenied
    order = get_object_or_404(PurchaseOrder, pk=pk, warehouse=ctx["warehouse"])
    try:
        order = cancel_purchase_order(order=order, reason=request.POST.get("reason", ""))
    except PurchaseError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"OC {order.number} cancelada.")
    return redirect("purchase_detail", pk=order.pk)


@login_required
@require_http_methods(["GET", "POST"])
def purchase_receive(request, pk, line_id):
    ctx = context(request)
    if not ctx["can_receive_purchase"]:
        raise PermissionDenied
    order = get_object_or_404(PurchaseOrder.objects.select_related("supplier"), pk=pk, warehouse=ctx["warehouse"])
    line = get_object_or_404(PurchaseOrderLine.objects.select_related("product"), pk=line_id, purchase_order=order)
    if order.status not in (PurchaseOrder.Status.APPROVED, PurchaseOrder.Status.PARTIAL):
        messages.error(request, "Esta OC no admite recepciones.")
        return redirect("purchase_detail", pk=order.pk)
    form = ReceivePurchaseForm(request.POST or None, line=line, warehouse=ctx["warehouse"])
    preview = False
    if request.method == "POST" and form.is_valid():
        if request.POST.get("confirm") == "yes":
            try:
                movement = receive_purchase_line(
                    key=form.cleaned_data["key"], user_id=request.user.id, warehouse_id=ctx["warehouse"].id,
                    order_id=order.id, line_id=line.id, quantity=form.cleaned_data["quantity"],
                    lot_code=form.cleaned_data["lot_code"], expires_on=form.cleaned_data["expires_on"],
                    quality=form.cleaned_data["quality"], location_id=form.cleaned_data["location"].id,
                    document=form.cleaned_data["document"], note=form.cleaned_data["note"])
            except (PurchaseError, InventoryError) as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, f"Recepción registrada en {order.number}.")
                return redirect("receipt", pk=movement.pk)
        else:
            preview = True
    ctx.update({"order": order, "line": line, "form": form, "preview": preview})
    return render(request, "inventory/purchase_receive.html", ctx)


@login_required
@require_http_methods(["GET", "POST"])
def supplier_list(request):
    ctx = context(request)
    if not ctx["can_catalog"]:
        raise PermissionDenied
    form = SupplierForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        supplier = form.save()
        messages.success(request, f"Proveedor {supplier.name} creado.")
        return redirect("supplier_list")
    ctx.update({"form": form, "suppliers": Supplier.objects.all().order_by("name")})
    return render(request, "inventory/suppliers.html", ctx)


@login_required
@require_GET
def production_list(request):
    ctx = context(request)
    if not ctx["can_production"]:
        raise PermissionDenied
    orders = WorkOrder.objects.filter(warehouse=ctx["warehouse"]).select_related(
        "product", "bom", "created_by", "authorized_by").prefetch_related("materials")
    ready_count = BillOfMaterials.objects.filter(active=True, product__active=True,
        product__manufacturable=True, lines__isnull=False).distinct().count()
    ctx.update({"page": Paginator(orders, 20).get_page(request.GET.get("page")),
                "bom_count": ready_count, "has_ready_bom": ready_count > 0})
    return render(request, "inventory/production.html", ctx)


@login_required
@require_http_methods(["GET", "POST"])
def work_order_new(request):
    ctx = context(request)
    if not ctx["can_create_work_order"]:
        raise PermissionDenied
    form = WorkOrderForm(request.POST or None)
    ctx["has_ready_bom"] = form.fields["product"].queryset.exists()
    if request.method == "POST" and form.is_valid():
        try:
            order = create_work_order(warehouse=ctx["warehouse"], product=form.cleaned_data["product"],
                quantity=form.cleaned_data["quantity"], user=request.user, notes=form.cleaned_data["notes"])
        except ProductionError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, f"OT {order.number} creada en borrador. Jefatura debe autorizarla.")
            return redirect("work_order_detail", pk=order.pk)
    ctx["form"] = form
    return render(request, "inventory/work_order_form.html", ctx)


@login_required
@require_GET
def work_order_detail(request, pk):
    ctx = context(request)
    if not ctx["can_production"]:
        raise PermissionDenied
    order = get_object_or_404(WorkOrder.objects.select_related("product", "bom", "created_by", "authorized_by"),
        pk=pk, warehouse=ctx["warehouse"])
    materials = list(order.materials.select_related("product").prefetch_related(
        "reservations__lot", "reservations__location"))
    has_reservations = any(reservation.remaining > 0 for material in materials for reservation in material.reservations.all())
    has_delivered = any(material.delivered_quantity > 0 for material in materials)
    ctx.update({"order": order, "materials": materials,
                "completions": Paginator(order.completions.select_related("created_by", "reviewed_by"), 5).get_page(request.GET.get("completions_page")),
                "can_declare_production": ctx["can_declare_scrap"] and order.status == WorkOrder.Status.IN_PROGRESS and has_delivered,
                "deliveries": Paginator(deliveries_with_dispositions(order), 20).get_page(request.GET.get("deliveries_page")),
                "can_authorize_order": ctx["can_authorize"] and order.status == WorkOrder.Status.DRAFT,
                "can_cancel_order": ctx["can_cancel_work_order"] and order.status in (
                    WorkOrder.Status.DRAFT, WorkOrder.Status.AUTHORIZED,
                    WorkOrder.Status.PARTIAL_RESERVED, WorkOrder.Status.RESERVED) and not has_delivered,
                "can_reserve_material": ctx["can_reserve_production"] and order.status in (
                    WorkOrder.Status.AUTHORIZED, WorkOrder.Status.PARTIAL_RESERVED, WorkOrder.Status.RESERVED),
                "can_deliver_reservation": ctx["can_reserve_production"] and has_reservations and order.status in (
                    WorkOrder.Status.RESERVED, WorkOrder.Status.PARTIAL_RESERVED, WorkOrder.Status.IN_PROGRESS)})
    return render(request, "inventory/work_order_detail.html", ctx)


@login_required
@require_POST
def work_order_authorize(request, pk):
    ctx = context(request)
    if not ctx["can_authorize"]:
        raise PermissionDenied
    order = get_object_or_404(WorkOrder, pk=pk, warehouse=ctx["warehouse"])
    try:
        order = authorize_work_order(order=order, user=request.user)
    except ProductionError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"OT {order.number} autorizada. El bodeguero puede reservar materiales.")
    return redirect("work_order_detail", pk=order.pk)


@login_required
@require_POST
def work_order_cancel(request, pk):
    ctx = context(request)
    if not ctx["can_cancel_work_order"]:
        raise PermissionDenied
    order = get_object_or_404(WorkOrder, pk=pk, warehouse=ctx["warehouse"])
    try:
        order = cancel_work_order(order=order, user=request.user, reason=request.POST.get("reason", ""))
    except ProductionError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"OT {order.number} cancelada; las reservas pendientes se liberaron.")
    return redirect("work_order_detail", pk=order.pk)


@login_required
@require_http_methods(["GET", "POST"])
def work_order_reserve(request, pk, material_id):
    ctx = context(request)
    if not ctx["can_reserve_production"]:
        raise PermissionDenied
    order = get_object_or_404(WorkOrder, pk=pk, warehouse=ctx["warehouse"])
    material = get_object_or_404(WorkOrderMaterial.objects.select_related("product", "work_order"),
        pk=material_id, work_order=order)
    if order.status not in (WorkOrder.Status.AUTHORIZED, WorkOrder.Status.PARTIAL_RESERVED, WorkOrder.Status.RESERVED):
        messages.error(request, "Esta OT no está autorizada para reservar.")
        return redirect("work_order_detail", pk=order.pk)
    form = ReserveMaterialForm(request.POST or None, material=material, warehouse=ctx["warehouse"])
    if request.method == "POST" and form.is_valid():
        try:
            reserve_material(key=form.cleaned_data["key"], user_id=request.user.id,
                warehouse_id=ctx["warehouse"].id, order_id=order.id, material_id=material.id,
                lot_id=form.cleaned_data["lot"].id, location_id=form.cleaned_data["location"].id,
                quantity=form.cleaned_data["quantity"])
        except (ProductionError, InventoryError) as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Material reservado. La reserva reduce el disponible, no el stock físico.")
            return redirect("work_order_detail", pk=order.pk)
    ctx.update({"order": order, "material": material, "form": form})
    return render(request, "inventory/work_order_reserve.html", ctx)


@login_required
@require_http_methods(["GET", "POST"])
def reservation_deliver(request, pk):
    ctx = context(request)
    if not ctx["can_reserve_production"]:
        raise PermissionDenied
    reservation = get_object_or_404(Reservation.objects.select_related(
        "material__product", "material__work_order__warehouse", "lot", "location"), pk=pk)
    order = reservation.material.work_order
    if order.warehouse_id != ctx["warehouse"].id:
        raise Http404
    if order.status not in (WorkOrder.Status.RESERVED, WorkOrder.Status.PARTIAL_RESERVED, WorkOrder.Status.IN_PROGRESS):
        messages.error(request, "Esta reserva no está disponible para entregar.")
        return redirect("work_order_detail", pk=order.pk)
    form = DeliverMaterialForm(request.POST or None, reservation=reservation)
    preview = False
    if request.method == "POST" and form.is_valid():
        if request.POST.get("confirm") == "yes":
            try:
                movement = deliver_material(key=form.cleaned_data["key"], user_id=request.user.id,
                    warehouse_id=ctx["warehouse"].id, order_id=order.id, reservation_id=reservation.id,
                    quantity=form.cleaned_data["quantity"], document=form.cleaned_data["document"],
                    note=form.cleaned_data["note"])
            except (ProductionError, InventoryError) as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, f"Entrega registrada para la OT {order.number}.")
                return redirect("receipt", pk=movement.pk)
        else:
            preview = True
    ctx.update({"order": order, "reservation": reservation, "form": form, "preview": preview})
    return render(request, "inventory/reservation_deliver.html", ctx)


@login_required
@require_GET
def bom_list(request):
    ctx = context(request)
    if not ctx["can_bom"]:
        raise PermissionDenied
    boms = BillOfMaterials.objects.select_related("product", "created_by").prefetch_related("lines__component")
    ctx["boms"] = boms
    return render(request, "inventory/bom_list.html", ctx)


@login_required
@require_http_methods(["GET", "POST"])
def bom_new(request):
    ctx = context(request)
    if not ctx["can_bom"]:
        raise PermissionDenied
    form = BOMForm(request.POST or None)
    ctx["has_manufacturable"] = form.fields["product"].queryset.exists()
    if request.method == "POST" and form.is_valid():
        try:
            bom = create_bom(product=form.cleaned_data["product"], user=request.user)
        except ProductionError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, f"BOM v{bom.version} creada en borrador. Agregue componentes y actívela.")
            return redirect("bom_detail", pk=bom.pk)
    ctx["form"] = form
    return render(request, "inventory/bom_form.html", ctx)


@login_required
@require_GET
def bom_detail(request, pk):
    ctx = context(request)
    if not ctx["can_bom"]:
        raise PermissionDenied
    bom = get_object_or_404(BillOfMaterials.objects.select_related("product", "created_by")
        .prefetch_related("lines__component"), pk=pk)
    ctx.update({"bom": bom, "can_add_line": not bom.active, "can_activate": not bom.active and bom.lines.exists()})
    return render(request, "inventory/bom_detail.html", ctx)


@login_required
@require_http_methods(["GET", "POST"])
def bom_line_new(request, pk):
    ctx = context(request)
    if not ctx["can_bom"]:
        raise PermissionDenied
    bom = get_object_or_404(BillOfMaterials.objects.select_related("product"), pk=pk)
    if bom.active:
        messages.error(request, "Una BOM activa no se edita; cree una nueva versión.")
        return redirect("bom_detail", pk=bom.pk)
    form = BOMLineForm(request.POST or None, bom=bom)
    if request.method == "POST" and form.is_valid():
        try:
            add_bom_line(bom=bom, component=form.cleaned_data["component"], quantity=form.cleaned_data["quantity"])
        except ProductionError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Componente agregado a la BOM.")
            return redirect("bom_detail", pk=bom.pk)
    ctx.update({"bom": bom, "form": form})
    return render(request, "inventory/bom_line_form.html", ctx)


@login_required
@require_POST
def bom_activate(request, pk):
    ctx = context(request)
    if not ctx["can_bom"]:
        raise PermissionDenied
    bom = get_object_or_404(BillOfMaterials, pk=pk)
    try:
        bom = activate_bom(bom=bom)
    except ProductionError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"BOM v{bom.version} activa para {bom.product.name}.")
    return redirect("bom_detail", pk=bom.pk)


@require_GET
def health(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 FROM DUAL")
            cursor.fetchone()
    except DatabaseError:
        response = JsonResponse({"status": "unavailable"}, status=503)
    else:
        response = JsonResponse({"status": "ok"})
    response["Cache-Control"] = "no-store"
    return response


@require_GET
def pwa_manifest(request):
    manifest = {
        "name": "MANACO · Sistema de Control de Inventario",
        "short_name": "MANACO",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#f5f5f0",
        "theme_color": "#25322c",
        "description": "Sistema de Control de Inventarios y Producción MANACO",
        "icons": [
            {
                "src": "/static/icon-192.png",
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any maskable"
            },
            {
                "src": "/static/icon-512.png",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any maskable"
            }
        ]
    }
    return HttpResponse(json.dumps(manifest, indent=2), content_type="application/manifest+json")

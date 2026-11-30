from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods
from .control import calibrate_policy, convert_recommendation, evaluate_policy, measure_inventory
from .control_forms import CalibrationForm, INPUT_LABELS, RecommendationForm, SimulationForm
from .control_math import ControlError, PARAMETERS
from .control_simulation import save_simulation
from .models import PolicySimulation, Product, ReplenishmentPolicy, ReplenishmentRecommendation
from .purchasing import PurchaseError
from .views import context


def _policy(ctx,pk):
    if not ctx["can_control"]:
        raise PermissionDenied
    return get_object_or_404(ReplenishmentPolicy.objects.select_related("product","warehouse"),pk=pk,warehouse=ctx["warehouse"])


@login_required
@require_GET
def control_dashboard(request):
    ctx=context(request)
    if not ctx["can_control"]:
        raise PermissionDenied
    query=request.GET.get("q","").strip()[:100]
    family=request.GET.get("family","").strip()[:60]
    products=Product.objects.filter(active=True)
    if query:
        products=products.filter(Q(sku__icontains=query)|Q(name__icontains=query))
    if family:
        products=products.filter(family=family)
    page=Paginator(products,20).get_page(request.GET.get("page"))
    policies={p.product_id:p for p in ReplenishmentPolicy.objects.filter(
        warehouse=ctx["warehouse"],product__in=list(page.object_list)).select_related("product")}
    rows=[]
    for product in page:
        row={"product":product,"level":"SIN_CALIBRAR","policy":policies.get(product.pk)}
        try:
            if row["policy"]:
                row.update(evaluate_policy(user_id=request.user.pk,policy_id=row["policy"].pk))
            else:
                row["measurement"]=measure_inventory(product_id=product.pk,warehouse_id=ctx["warehouse"].pk)
        except ControlError as exc:
            row["error"]=str(exc)
        rows.append(row)
    ctx.update({"rows":rows,"page":page,"query":query,"family":family,"consulted_at":timezone.now(),
        "families":Product.objects.filter(active=True).order_by("family").values_list("family",flat=True).distinct()})
    return render(request,"inventory/control_dashboard.html",ctx)


@login_required
@require_http_methods(["GET","POST"])
def control_calibrate(request):
    ctx=context(request)
    if not ctx["can_calibrate"]:
        raise PermissionDenied
    initial={}
    selected=request.GET.get("product","")
    if selected.isdigit() and len(selected)<=18:
        initial["product"]=selected
    form=CalibrationForm(request.POST if request.method=="POST" else None,initial=initial)
    preview=False
    if request.method=="POST" and form.is_valid():
        if request.POST.get("confirm")=="yes":
            data=form.cleaned_data
            try:
                calibration=calibrate_policy(key=data["key"],user=request.user,warehouse_id=ctx["warehouse"].pk,
                    product_id=data["product"].pk,parameters={name:data[name] for name in PARAMETERS},source_notes=data["source_notes"])
            except ControlError as exc:
                form.add_error(None,str(exc))
            else:
                messages.success(request,f"Calibración v{calibration.version} guardada con datos estimados y trazabilidad.")
                return redirect(reverse("control_policy",args=[calibration.policy_id])+f"?warehouse={ctx['warehouse'].pk}")
        else:
            preview=True
    ctx.update({"form":form,"preview":preview})
    return render(request,"inventory/control_calibrate.html",ctx)


@login_required
@require_GET
def control_policy(request,pk):
    ctx=context(request)
    policy=_policy(ctx,pk)
    ctx.update({"policy":policy,"calibration":policy.calibrations.first(),
        "history":Paginator(policy.calibrations.select_related("created_by"),10).get_page(request.GET.get("page")),
        "recommendations":policy.recommendations.select_related("purchase_line__purchase_order","evaluation")[:10],
        "simulations":PolicySimulation.objects.filter(calibration__policy=policy)[:10],"consulted_at":timezone.now()})
    try:
        ctx.update(evaluate_policy(user_id=request.user.pk,policy_id=policy.pk))
    except ControlError as exc:
        ctx["error"]=str(exc)
    calibration=ctx.get("calibration")
    ctx["inputs"]=[(label,calibration.calculation["inputs"][name]) for name,label in INPUT_LABELS.items()] if calibration else []
    return render(request,"inventory/control_policy.html",ctx)


@login_required
@require_http_methods(["GET","POST"])
def control_order(request,pk):
    ctx=context(request)
    if not ctx["can_calibrate"]:
        raise PermissionDenied
    recommendation=get_object_or_404(ReplenishmentRecommendation.objects.select_related(
        "policy__product","policy__warehouse","evaluation"),pk=pk,policy__warehouse=ctx["warehouse"])
    form=RecommendationForm(request.POST if request.method=="POST" else None)
    preview=False
    if request.method=="POST" and form.is_valid():
        if request.POST.get("confirm")=="yes":
            data=form.cleaned_data
            try:
                order=convert_recommendation(user=request.user,recommendation_id=recommendation.pk,
                    supplier_id=data["supplier"].pk,unit_cost=data["unit_cost"],expected_on=data["expected_on"],notes=data["notes"])
            except (ControlError,PurchaseError) as exc:
                form.add_error(None,str(exc))
            else:
                messages.success(request,"OC creada en borrador desde la recomendación. Revise y apruebe en Compras.")
                return redirect(reverse("purchase_detail",args=[order.pk])+f"?warehouse={ctx['warehouse'].pk}")
        else:
            preview=True
    ctx.update({"recommendation":recommendation,"policy":recommendation.policy,"form":form,"preview":preview})
    return render(request,"inventory/control_order.html",ctx)


@login_required
@require_http_methods(["GET","POST"])
def simulation_new(request,pk):
    ctx=context(request)
    if not ctx["can_simulate"]:
        raise PermissionDenied
    policy=_policy(ctx,pk)
    form=SimulationForm(request.POST if request.method=="POST" else None,policy=policy)
    preview=False
    if request.method=="POST" and form.is_valid():
        if request.POST.get("confirm")=="yes":
            data=form.cleaned_data
            try:
                scenario=save_simulation(key=data["key"],user=request.user,calibration_id=data["calibration"].pk,
                    days=data["days"],initial_stock=data["initial_stock"],seed=data["seed"])
            except ControlError as exc:
                form.add_error(None,str(exc))
            else:
                return redirect(reverse("simulation_detail",args=[scenario.pk])+f"?warehouse={ctx['warehouse'].pk}")
        else:
            preview=True
    ctx.update({"policy":policy,"form":form,"preview":preview})
    return render(request,"inventory/simulation_form.html",ctx)


@login_required
@require_GET
def simulation_detail(request,pk):
    ctx=context(request)
    if not ctx["can_simulate"]:
        raise PermissionDenied
    scenario=get_object_or_404(PolicySimulation.objects.select_related("calibration__policy__product","created_by"),
                              pk=pk,calibration__policy__warehouse=ctx["warehouse"])
    policies=scenario.results["policies"]
    combined=[{"day":a["day"],"demand":a["demand"],"lead":a["lead"],"q":a,"s":b}
              for a,b in zip(policies["sQ"]["rows"],policies["sS"]["rows"])]
    ctx.update({"scenario":scenario,"policy":scenario.calibration.policy,"calibration":scenario.calibration,
        "summaries":[("(s,Q)",policies["sQ"]["summary"]),("(s,S)",policies["sS"]["summary"])],
        "days_page":Paginator(combined,20).get_page(request.GET.get("page")),"chart_data":combined})
    return render(request,"inventory/simulation_detail.html",ctx)

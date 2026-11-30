from io import BytesIO
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import FileResponse, Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from .report_exports import render_pdf, render_xlsx
from .report_forms import LedgerReportForm, StockReportForm, report_filters
from .reports import (REPORT_TITLES, ReportError, authorize_report, build_report, display_cell,
    load_report, report_metadata, save_report)
from .views import context


def _form(kind,*args,**kwargs):
    return (StockReportForm if kind=="stock" else LedgerReportForm)(*args,**kwargs)


def _filter_defaults(data):
    # Solo para volver a mostrar filtros si la copia ya fue reemplazada.
    # Nunca se usan para rehacer una exportación silenciosamente.
    return {key:data[key] for key in ["as_of","date_from","date_to","sku","family"] if key in data}


def _report_query(report):
    return urlencode({"warehouse":report["warehouse_id"],"kind":report["kind"],
        "report":report["id"],**report["filters"]})


def _render(request,ctx,kind,form,report=None,*,status=200,error=""):
    ctx.update({"kind":kind,"form":form,"report":report,"report_error":error})
    if report:
        rows=[[{"text":display_cell(value,type_),"numeric":type_ in {"quantity","money","unit_cost"},
            "movement_id":value if report["kind"]=="kardex" and index==0 else None}
            for index,(value,(_,type_)) in enumerate(zip(row,report["columns"]))] for row in report["rows"]]
        ctx.update({"page":Paginator(rows,25).get_page(request.GET.get("page")),
            "metadata":report_metadata(report), "report_query":_report_query(report), "summary":[{**item,
                **({"quantity":display_cell(item["quantity"],"quantity")} if "quantity" in item else {}),
                **({"value":display_cell(item["value"],"money")} if "value" in item else {})} for item in report["summary"]]})
    return render(request,"inventory/reports.html",ctx,status=status)


@login_required
@require_GET
def reports(request):
    ctx=context(request)
    authorize_report(request.user.pk,ctx["warehouse"].pk)
    kind=request.GET.get("kind","stock")
    if kind not in REPORT_TITLES:
        raise Http404
    if request.GET.get("report"):
        try:
            report=load_report(request.session,request.GET["report"],user=request.user,warehouse=ctx["warehouse"])
        except ReportError as exc:
            kind=exc.filters.get("kind",kind)
            return _render(request,ctx,kind,_form(kind,initial=exc.filters or _filter_defaults(request.GET)),status=410,error=str(exc))
        kind=report["kind"]
        return _render(request,ctx,kind,_form(kind,initial=report["filters"]),report)
    form=_form(kind,request.GET if request.GET.get("generate")=="yes" else None)
    if form.is_bound and form.is_valid():
        try:
            report=build_report(user=request.user,warehouse=ctx["warehouse"],kind=kind,filters=report_filters(form,kind))
        except ReportError as exc:
            form.add_error(None,str(exc))
        else:
            save_report(request.session,report)
            return redirect(reverse("reports")+"?"+_report_query(report))
    return _render(request,ctx,kind,form)


@login_required
@require_POST
def report_export(request,format):
    ctx=context(request)
    authorize_report(request.user.pk,ctx["warehouse"].pk,export=True)
    if format not in {"pdf","xlsx"}:
        raise Http404
    try:
        report=load_report(request.session,request.POST.get("report",""),user=request.user,
            warehouse=ctx["warehouse"],export=True)
    except ReportError as exc:
        kind=exc.filters.get("kind",request.POST.get("kind","stock"))
        if kind not in REPORT_TITLES:
            kind="stock"
        return _render(request,ctx,kind,_form(kind,initial=exc.filters or _filter_defaults(request.POST)),status=410,error=str(exc))
    try:
        content=render_pdf(report) if format=="pdf" else render_xlsx(report)
    except ReportError as exc:
        return _render(request,ctx,report["kind"],_form(report["kind"],initial=report["filters"]),
            report,status=422,error=str(exc))
    mime="application/pdf" if format=="pdf" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    response=FileResponse(BytesIO(content),as_attachment=True,
        filename=f"inventario-{report['kind']}-{report['id'][:8]}.{format}",content_type=mime)
    response["Cache-Control"]="no-store, private"
    return response

from datetime import timedelta

from django import forms
from django.utils import timezone

from .models import Product


def month_start():
    return timezone.localdate()-timedelta(days=30)


class StockReportForm(forms.Form):
    as_of = forms.DateField(label="Fecha de corte (día completo)", initial=timezone.localdate,
        widget=forms.DateInput(attrs={"type":"date"},format="%Y-%m-%d"))
    sku = forms.CharField(label="SKU exacto", max_length=40, required=False)
    family = forms.ChoiceField(label="Familia actual", required=False)

    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.fields["family"].choices=[("","Todas las familias"),
            *[(value,value) for value in Product.objects.order_by("family").values_list("family",flat=True).distinct() if value]]
        self.fields["as_of"].widget.attrs["max"]=timezone.localdate().isoformat()

    def clean_as_of(self):
        value=self.cleaned_data["as_of"]
        if value>timezone.localdate():
            raise forms.ValidationError("Seleccione una fecha hasta hoy; este reporte no proyecta existencias futuras.")
        return value

    def clean_sku(self):
        return self.cleaned_data["sku"].strip().upper()


class LedgerReportForm(forms.Form):
    sku = forms.ModelChoiceField(label="SKU del Kardex",queryset=Product.objects.none(),to_field_name="sku",
        empty_label="Seleccione un producto")
    date_from = forms.DateField(label="Desde (inclusive)", initial=month_start,
        widget=forms.DateInput(attrs={"type":"date"},format="%Y-%m-%d"))
    date_to = forms.DateField(label="Hasta (inclusive)", initial=timezone.localdate,
        widget=forms.DateInput(attrs={"type":"date"},format="%Y-%m-%d"))

    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.fields["sku"].queryset=Product.objects.all()
        for name in ["date_from","date_to"]:
            self.fields[name].widget.attrs["max"]=timezone.localdate().isoformat()

    def clean(self):
        data=super().clean()
        start,end=data.get("date_from"),data.get("date_to")
        if end and end>timezone.localdate():
            self.add_error("date_to","No se admiten fechas futuras.")
        if start and end and start>end:
            self.add_error("date_from","Desde no puede ser posterior a Hasta.")
        return data


def report_filters(form,kind):
    data=form.cleaned_data.copy()
    if kind=="kardex":
        data["sku"]=data["sku"].sku
    return data

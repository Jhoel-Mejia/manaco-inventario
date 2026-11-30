import uuid
from decimal import Decimal
from django import forms
from .control_math import PARAMETERS, calculate, quantity, ControlError
from .models import PolicyCalibration, Product, Supplier

INPUT_LABELS = {
    "daily_demand":"Demanda media diaria d · unidades/día",
    "lead_time":"Plazo medio L · días calendario",
    "daily_deviation":"Desviación de demanda σd · unidades/día",
    "lead_deviation":"Desviación del plazo σL · días",
    "z":"Factor de servicio Z",
    "annual_demand":"Demanda anual D · unidades/año",
    "order_cost":"Costo por pedido K · BOB/pedido",
    "holding_cost":"Tenencia H · BOB/unidad/año",
}


class CalibrationForm(forms.Form):
    key = forms.UUIDField(widget=forms.HiddenInput,initial=uuid.uuid4)
    product = forms.ModelChoiceField(label="Producto",queryset=Product.objects.filter(active=True))
    source_notes = forms.CharField(label="Fuente y supuestos de los datos estimados",max_length=500,
        widget=forms.Textarea(attrs={"rows":3}),help_text="Indique de dónde salen los valores. No se presentan como datos internos verificados de MANACO.")

    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        for name,label in INPUT_LABELS.items():
            self.fields[name] = forms.DecimalField(label=label,max_digits=16,decimal_places=6,
                min_value=Decimal("0.000001") if name in ("annual_demand","order_cost","holding_cost") else 0,
                localize=True,widget=forms.TextInput(attrs={"inputmode":"decimal","autocomplete":"off"}))
        self.order_fields(["key","product",*PARAMETERS,"source_notes"])
        self.fields["annual_demand"].help_text="Estimación anual independiente; no se deduce automáticamente de d."

    def clean(self):
        data=super().clean()
        product=data.get("product")
        if product and all(name in data for name in PARAMETERS):
            try:
                data["calculation"]=calculate({name:data[name] for name in PARAMETERS},step=product.quantity_step,unit=product.unit)
            except ControlError as exc:
                raise forms.ValidationError(str(exc)) from exc
        return data


class RecommendationForm(forms.Form):
    supplier = forms.ModelChoiceField(label="Proveedor",queryset=Supplier.objects.filter(active=True))
    unit_cost = forms.DecimalField(label="Costo unitario propuesto · BOB",max_digits=18,decimal_places=6,min_value=0,
        localize=True,widget=forms.TextInput(attrs={"inputmode":"decimal"}))
    expected_on = forms.DateField(label="Fecha prevista",required=False,widget=forms.DateInput(attrs={"type":"date"},format="%Y-%m-%d"))
    notes = forms.CharField(label="Observación",max_length=120,required=False,widget=forms.Textarea(attrs={"rows":3}))


class SimulationForm(forms.Form):
    key = forms.UUIDField(widget=forms.HiddenInput,initial=uuid.uuid4)
    calibration = forms.ModelChoiceField(label="Calibración",queryset=PolicyCalibration.objects.none())
    days = forms.IntegerField(label="Horizonte · días calendario",min_value=1,max_value=365,initial=30)
    initial_stock = forms.DecimalField(label="Stock inicial simulado",max_digits=14,decimal_places=4,min_value=0,
        localize=True,widget=forms.TextInput(attrs={"inputmode":"decimal"}))
    seed = forms.IntegerField(label="Semilla reproducible",min_value=0,max_value=4294967295,initial=42)

    def __init__(self,*args,policy,**kwargs):
        super().__init__(*args,**kwargs)
        self.fields["calibration"].queryset=policy.calibrations.all()
        self.fields["calibration"].label_from_instance=lambda calibration:f"Versión {calibration.version} · {calibration.created_at:%d/%m/%Y}"
        latest=policy.calibrations.first()
        if latest and not self.is_bound:
            self.fields["calibration"].initial=latest.pk

    def clean(self):
        data=super().clean()
        calibration=data.get("calibration")
        if calibration and data.get("initial_stock") is not None:
            try:
                quantity(data["initial_stock"],Decimal(calibration.calculation["step"]))
                if Decimal(calibration.calculation["inputs"]["lead_time"]) < 1:
                    raise ControlError("La simulación diaria necesita un plazo medio de al menos un día.")
            except ControlError as exc:
                raise forms.ValidationError(str(exc)) from exc
        return data

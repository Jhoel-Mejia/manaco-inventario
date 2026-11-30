from decimal import Decimal
from uuid import uuid4

from django import forms
from django.utils import timezone

from .models import Location


class DeclareProductionForm(forms.Form):
    key = forms.UUIDField(initial=uuid4, widget=forms.HiddenInput)
    quantity = forms.DecimalField(label="Cantidad realmente producida", min_value=Decimal("0.0001"),
        max_digits=14, decimal_places=4, localize=True,
        widget=forms.TextInput(attrs={"inputmode": "decimal"}))
    document = forms.CharField(label="Documento de producción", max_length=60)
    reason = forms.CharField(label="Justificación de diferencias", max_length=240, required=False,
        help_text="Obligatoria si produjo menos o si consumo/entregas difieren del plan.",
        widget=forms.Textarea(attrs={"rows": 3}))
    consumption_confirmed = forms.BooleanField(label="Confirmo que el remanente mostrado fue consumido en esta OT",
        help_text="Resuelva devoluciones y mermas antes de declarar. Lo entregado no se considera consumido sin esta confirmación.")

    def __init__(self, *args, order, **kwargs):
        super().__init__(*args, **kwargs)
        self.order = order
        self.fields["quantity"].initial = order.quantity
        self.fields["quantity"].help_text = f"Planificado: {order.quantity} {order.product.unit}; paso {order.product.quantity_step}."

    def clean_quantity(self):
        quantity = self.cleaned_data["quantity"]
        if quantity > self.order.quantity or quantity % self.order.product.quantity_step:
            raise forms.ValidationError("Respete el paso del producto y no supere la cantidad planificada.")
        return quantity


class ReceiveProductionForm(forms.Form):
    key = forms.UUIDField(initial=uuid4, widget=forms.HiddenInput)
    lot_code = forms.CharField(label="Código de nuevo lote fabricado", max_length=40,
        help_text="Debe ser nuevo para este producto; quedará enlazado a la OT.")
    location = forms.ModelChoiceField(label="Ubicación de ingreso", queryset=Location.objects.none())
    expires_on = forms.DateField(label="Vencimiento (si aplica)", required=False,
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    document = forms.CharField(label="Documento de recepción", max_length=60)
    inspection_note = forms.CharField(label="Resultado de inspección", max_length=240,
        widget=forms.Textarea(attrs={"rows": 3}))
    inspected = forms.BooleanField(label="Confirmo inspección apta y cantidad conforme a la declaración")

    def __init__(self, *args, warehouse, product, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["location"].queryset = Location.objects.filter(warehouse=warehouse, active=True)
        self.fields["location"].help_text = "Elija zona, estante y nivel donde guardará el producto terminado."
        expiry = self.fields["expires_on"]
        expiry.required = product.perishable
        expiry.help_text = ("Este producto requiere una fecha de vencimiento futura."
            if product.perishable else
            "Este producto no requiere vencimiento: deje vacío. No es la fecha de fabricación ni de recepción.")

    def clean_expires_on(self):
        value = self.cleaned_data["expires_on"]
        if value and value <= timezone.localdate():
            raise forms.ValidationError("Indique un vencimiento futuro o deje vacío si el producto no lo requiere.")
        return value


class ReturnProductionForm(forms.Form):
    reason = forms.CharField(label="Motivo para devolver al supervisor", max_length=240,
        widget=forms.Textarea(attrs={"rows": 3}))

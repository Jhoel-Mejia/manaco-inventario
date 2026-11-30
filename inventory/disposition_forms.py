from decimal import Decimal
from uuid import uuid4

from django import forms

from .models import Location, MaterialDisposition


class DispositionForm(forms.Form):
    key = forms.UUIDField(initial=uuid4, widget=forms.HiddenInput)
    quantity = forms.DecimalField(label="Cantidad", min_value=Decimal("0.0001"),
        max_digits=14, decimal_places=4, localize=True,
        widget=forms.TextInput(attrs={"inputmode": "decimal", "autocomplete": "off"}))
    location = forms.ModelChoiceField(label="Ubicación de reingreso", queryset=Location.objects.none())
    document = forms.CharField(label="Documento de respaldo", max_length=60)
    note = forms.CharField(label="Resultado de inspección", max_length=240,
        widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, delivery, warehouse, kind, **kwargs):
        super().__init__(*args, **kwargs)
        self.delivery = delivery
        self.fields["quantity"].help_text = (
            f"Paso: {delivery.lot.product.quantity_step} {delivery.lot.product.unit}. "
            "El saldo se comprueba nuevamente al confirmar.")
        if kind == MaterialDisposition.Kind.RETURN:
            self.fields["location"].queryset = Location.objects.filter(warehouse=warehouse, active=True)
            self.fields["location"].initial = delivery.location_id
        else:
            del self.fields["location"]
            self.fields["note"].label = "Justificación de la merma"

    def clean_quantity(self):
        quantity = self.cleaned_data["quantity"]
        if quantity % self.delivery.lot.product.quantity_step:
            raise forms.ValidationError("La cantidad no respeta el paso del producto.")
        # Oracle comprueba el límite dinámico y recupera los reenvíos idénticos.
        return quantity


class ScrapReviewForm(forms.Form):
    decision = forms.ChoiceField(label="Decisión", choices=[
        (MaterialDisposition.Status.APPROVED, "Aprobar merma"),
        (MaterialDisposition.Status.REJECTED, "Rechazar merma"),
    ])
    reason = forms.CharField(label="Motivo de revisión", max_length=240, required=False,
        help_text="Obligatorio si rechaza la merma.", widget=forms.Textarea(attrs={"rows": 3}))

    def clean(self):
        data = super().clean()
        if data.get("decision") == MaterialDisposition.Status.REJECTED and not data.get("reason"):
            self.add_error("reason", "Indique por qué rechaza esta merma.")
        return data

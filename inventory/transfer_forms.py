import uuid
from decimal import Decimal

from django import forms
from django.db.models import Q
from django.utils import timezone

from .models import Location, Lot, Transfer, TransferDiscrepancy, Warehouse


class TransferForm(forms.ModelForm):
    key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid.uuid4)

    class Meta:
        model = Transfer
        fields = ["destination", "lot", "location", "quantity", "request_document", "notes"]
        labels = {"destination": "Almacén de destino", "lot": "Producto y lote",
                  "location": "Ubicación de origen", "quantity": "Cantidad a transferir"}
        widgets = {"notes": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, warehouse, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["destination"].queryset = Warehouse.objects.filter(active=True).exclude(pk=warehouse.pk)
        self.fields["location"].queryset = Location.objects.filter(warehouse=warehouse, active=True)
        self.fields["lot"].queryset = Lot.objects.filter(product__active=True, quality=Lot.Quality.FIT).filter(
            Q(expires_on__isnull=True) | Q(expires_on__gt=timezone.localdate())).select_related("product")
        self.fields["request_document"].help_text = "Solicitud que jefatura autoriza al crear esta GTI."
        self.fields["quantity"].help_text = "Una GTI por lote y ubicación. Crear no reserva ni mueve stock."

    def clean_quantity(self):
        quantity = self.cleaned_data["quantity"]
        lot = self.cleaned_data.get("lot")
        if quantity <= 0 or (lot and quantity % lot.product.quantity_step):
            raise forms.ValidationError("Indique una cantidad positiva que respete el paso del producto.")
        return quantity


class TransferReserveForm(forms.Form):
    key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid.uuid4)


class TransferCancelForm(forms.Form):
    reason = forms.CharField(label="Motivo de cancelación", max_length=240,
                             widget=forms.Textarea(attrs={"rows": 3}))


class TransferDispatchForm(TransferReserveForm):
    document = forms.CharField(label="Documento de despacho", max_length=60,
                               help_text="Guía o comprobante que respalda la salida física.")
    note = forms.CharField(label="Observación", max_length=240, required=False,
                          widget=forms.Textarea(attrs={"rows": 3}))


class TransferReceiveForm(TransferReserveForm):
    quantity = forms.DecimalField(label="Cantidad conforme recibida", max_digits=14, decimal_places=4,
        min_value=Decimal("0.0001"), localize=True, widget=forms.TextInput(attrs={"inputmode": "decimal"}))
    location = forms.ModelChoiceField(label="Ubicación de destino", queryset=Location.objects.none())
    document = forms.CharField(label="Documento de recepción", max_length=60)
    note = forms.CharField(label="Observación", max_length=240, required=False,
                          widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, transfer, warehouse, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["location"].queryset = Location.objects.filter(warehouse=warehouse, active=True)
        self.fields["quantity"].help_text = f"En tránsito: {transfer.in_transit} {transfer.lot.product.unit}. Puede recibir una parte."
        if not self.is_bound:
            self.fields["quantity"].initial = transfer.in_transit


class TransferDifferenceForm(TransferReserveForm):
    kind = forms.ChoiceField(label="Tipo de diferencia", choices=TransferDiscrepancy.Kind.choices)
    quantity = forms.DecimalField(label="Cantidad con diferencia", max_digits=14, decimal_places=4,
        min_value=Decimal("0.0001"), localize=True, widget=forms.TextInput(attrs={"inputmode": "decimal"}))
    document = forms.CharField(label="Acta de diferencia", max_length=60)
    reason = forms.CharField(label="Motivo", max_length=240, widget=forms.Textarea(attrs={"rows": 3}))

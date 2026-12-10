import uuid
from decimal import Decimal
from django import forms
from django.contrib.auth.forms import PasswordChangeForm
from django.db.models import Q
from django.utils import timezone
from .models import (BillOfMaterials, BOMLine, Location, Lot, Product, PurchaseOrder,
                     PurchaseOrderLine, Supplier, WorkOrder)


class MovementForm(forms.Form):
    key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid.uuid4)
    kind = forms.ChoiceField(label="Tipo de movimiento", choices=[("ENTRADA", "Entrada"), ("SALIDA", "Salida de almacén")],
        help_text="La salida descuenta existencias del almacén activo. El documento de respaldo indica el destino.")
    lot = forms.ModelChoiceField(label="Producto y lote", queryset=Lot.objects.none(), empty_label="Seleccione un lote")
    location = forms.ModelChoiceField(label="Ubicación", queryset=Location.objects.none(), empty_label="Seleccione una ubicación")
    quantity = forms.DecimalField(label="Cantidad", max_digits=14, decimal_places=4,
        min_value=Decimal("0.0001"), localize=True, widget=forms.TextInput(attrs={"inputmode": "decimal", "placeholder": "0"}))
    unit_cost = forms.DecimalField(label="Costo unitario de entrada · BOB", max_digits=18, decimal_places=6,
        min_value=0, required=False, localize=True, widget=forms.TextInput(attrs={"inputmode": "decimal", "placeholder": "0,00"}))
    document = forms.CharField(label="Documento de respaldo", max_length=60,
        help_text="Indique el comprobante o vale que respalda este movimiento.")
    note = forms.CharField(label="Observación", max_length=240, required=False, widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, warehouse, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["lot"].queryset = Lot.objects.filter(product__active=True).select_related("product")
        self.fields["location"].queryset = Location.objects.filter(warehouse=warehouse, active=True)
        for field in self.fields.values():
            field.widget.attrs.setdefault("autocomplete", "off")
        self.fields["document"].widget.attrs["spellcheck"] = "false"
        self.fields["unit_cost"].help_text = "Obligatorio para entradas. Las salidas usan el costo promedio del almacén."

    def clean(self):
        data = super().clean()
        if data.get("kind") == "ENTRADA" and data.get("unit_cost") is None:
            self.add_error("unit_cost", "Indique el costo unitario de esta entrada.")
        lot, quantity = data.get("lot"), data.get("quantity")
        if lot and quantity and quantity % lot.product.quantity_step:
            self.add_error("quantity", f"La cantidad debe ser múltiplo de {lot.product.quantity_step} {lot.product.unit}.")
        return data


class ProductForm(forms.ModelForm):
    unit = forms.ChoiceField(label="Unidad de medida", choices=[(x, x) for x in ["PAR", "UNIDAD", "DM2", "M2", "LITRO", "KILOGRAMO", "METRO"]])

    class Meta:
        model = Product
        fields = ["sku", "name", "family", "manufacturable", "unit", "quantity_step", "size", "color", "perishable"]
        labels = {"sku": "SKU", "quantity_step": "Paso de cantidad", "perishable": "Requiere vencimiento"}
        help_texts = {"quantity_step": "Use 1 para pares/unidades; para cantidades fraccionarias indique el paso permitido."}

    def clean_sku(self):
        return self.cleaned_data["sku"].strip().upper()

    def clean_quantity_step(self):
        step = self.cleaned_data["quantity_step"]
        if step <= 0:
            raise forms.ValidationError("El paso de cantidad debe ser mayor que cero.")
        return step

    def clean(self):
        data = super().clean()
        if data.get("unit") in ["PAR", "UNIDAD"] and data.get("quantity_step") != 1:
            self.add_error("quantity_step", "Pares y unidades se registran en cantidades enteras; use paso 1.")
        return data


class LotForm(forms.ModelForm):
    class Meta:
        model = Lot
        fields = ["product", "code", "expires_on", "quality"]
        labels = {"product": "Producto", "quality": "Condición de calidad"}
        widgets = {"expires_on": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}

    def clean(self):
        data = super().clean()
        if data.get("product") and data["product"].perishable and not data.get("expires_on"):
            self.add_error("expires_on", "El producto perecedero requiere fecha de vencimiento.")
        return data


class LocationForm(forms.ModelForm):
    class Meta:
        model = Location
        fields = ["code"]
        labels = {"code": "Código de ubicación"}
        help_texts = {"code": "Formato: zona / estante / nivel. Ejemplo: Z-B / E-02 / N-01."}

    def clean_code(self):
        return self.cleaned_data["code"].strip()


class SupplierForm(forms.ModelForm):
    class Meta:
        model = Supplier
        fields = ["code", "name", "active", "lead_time_days", "contact"]
        labels = {"code": "Código", "name": "Proveedor", "lead_time_days": "Plazo estimado en días",
                  "contact": "Contacto"}

    def clean_code(self):
        return self.cleaned_data["code"].strip().upper()

    def clean_lead_time_days(self):
        days = self.cleaned_data["lead_time_days"]
        if days < 0:
            raise forms.ValidationError("El plazo no puede ser negativo.")
        return days


class PurchaseOrderForm(forms.ModelForm):
    class Meta:
        model = PurchaseOrder
        fields = ["supplier", "expected_on", "notes"]
        labels = {"supplier": "Proveedor", "expected_on": "Fecha prevista", "notes": "Observación"}
        widgets = {"expected_on": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["supplier"].queryset = Supplier.objects.filter(active=True)
        self.fields["supplier"].empty_label = "Seleccione un proveedor"


class PurchaseLineForm(forms.ModelForm):
    class Meta:
        model = PurchaseOrderLine
        fields = ["product", "quantity", "unit_cost"]
        labels = {"product": "Producto", "quantity": "Cantidad pedida", "unit_cost": "Costo unitario · BOB"}
        help_texts = {"quantity": "Debe respetar el paso de la unidad del producto."}

    def __init__(self, *args, order, **kwargs):
        super().__init__(*args, **kwargs)
        used = order.lines.values_list("product_id", flat=True)
        self.fields["product"].queryset = Product.objects.filter(active=True).exclude(pk__in=used)
        self.fields["product"].empty_label = "Seleccione un producto"

    def clean_quantity(self):
        quantity = self.cleaned_data["quantity"]
        product = self.cleaned_data.get("product")
        if quantity <= 0:
            raise forms.ValidationError("La cantidad debe ser mayor que cero.")
        if product and quantity % product.quantity_step:
            raise forms.ValidationError(f"La cantidad debe ser múltiplo de {product.quantity_step} {product.unit}.")
        return quantity

    def clean_unit_cost(self):
        cost = self.cleaned_data["unit_cost"]
        if cost < 0:
            raise forms.ValidationError("El costo unitario no puede ser negativo.")
        return cost


class ReceivePurchaseForm(forms.Form):
    key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid.uuid4)
    quantity = forms.DecimalField(label="Cantidad recibida", max_digits=14, decimal_places=4,
        min_value=Decimal("0.0001"), localize=True,
        widget=forms.TextInput(attrs={"inputmode": "decimal", "placeholder": "0"}))
    lot_code = forms.CharField(label="Código de lote", max_length=40,
        help_text="Use un código nuevo o uno existente con la misma fecha y condición.")
    expires_on = forms.DateField(label="Vencimiento", required=False,
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    quality = forms.ChoiceField(label="Condición de calidad", choices=Lot.Quality.choices)
    location = forms.ModelChoiceField(label="Ubicación de destino", queryset=Location.objects.none(),
        empty_label="Seleccione una ubicación")
    document = forms.CharField(label="Documento de recepción", max_length=60,
        help_text="Guía de remisión, nota de entrega o comprobante equivalente.")
    note = forms.CharField(label="Observación", max_length=240, required=False,
        widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, line, warehouse, **kwargs):
        super().__init__(*args, **kwargs)
        self.line = line
        self.fields["location"].queryset = Location.objects.filter(warehouse=warehouse, active=True)
        self.fields["quantity"].help_text = f"Pendiente: {line.pending} {line.product.unit}."
        if not self.is_bound:
            self.fields["quantity"].initial = line.pending
        if line.product.perishable:
            self.fields["expires_on"].required = True
            self.fields["expires_on"].help_text = "Obligatorio para productos perecederos."
        for field in self.fields.values():
            field.widget.attrs.setdefault("autocomplete", "off")
        self.fields["document"].widget.attrs["spellcheck"] = "false"

    def clean_quantity(self):
        quantity = self.cleaned_data["quantity"]
        if quantity <= 0:
            raise forms.ValidationError("La cantidad debe ser mayor que cero.")
        if quantity % self.line.product.quantity_step:
            raise forms.ValidationError(
                f"La cantidad debe ser múltiplo de {self.line.product.quantity_step} {self.line.product.unit}.")
        if quantity > self.line.pending:
            raise forms.ValidationError(f"El pendiente es {self.line.pending} {self.line.product.unit}.")
        return quantity

    def clean_lot_code(self):
        code = self.cleaned_data["lot_code"].strip()
        if not code:
            raise forms.ValidationError("Indique el código del lote.")
        return code

    def clean(self):
        data = super().clean()
        if self.line.product.perishable and not data.get("expires_on"):
            self.add_error("expires_on", "El producto es perecedero y el lote necesita fecha de vencimiento.")
        return data


class BOMForm(forms.ModelForm):
    class Meta:
        model = BillOfMaterials
        fields = ["product"]
        labels = {"product": "Producto a fabricar"}
        help_texts = {"product": "Solo productos activos marcados como fabricables. Agregue componentes y active la receta para crear una OT."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = Product.objects.filter(active=True, manufacturable=True)
        self.fields["product"].empty_label = "Seleccione un producto fabricable"


class BOMLineForm(forms.ModelForm):
    class Meta:
        model = BOMLine
        fields = ["component", "quantity"]
        labels = {"component": "Componente", "quantity": "Cantidad por unidad"}
        help_texts = {"quantity": "Cantidad del componente necesaria para una unidad del producto a fabricar."}

    def __init__(self, *args, bom, **kwargs):
        super().__init__(*args, **kwargs)
        used = bom.lines.values_list("component_id", flat=True)
        self.fields["component"].queryset = Product.objects.filter(active=True).exclude(
            pk=bom.product_id).exclude(pk__in=used)
        self.fields["component"].empty_label = "Seleccione un componente"

    def clean_quantity(self):
        quantity = self.cleaned_data["quantity"]
        component = self.cleaned_data.get("component")
        if quantity <= 0:
            raise forms.ValidationError("La cantidad debe ser mayor que cero.")
        if component and quantity % component.quantity_step:
            raise forms.ValidationError(f"La cantidad debe ser múltiplo de {component.quantity_step} {component.unit}.")
        return quantity


class WorkOrderForm(forms.ModelForm):
    class Meta:
        model = WorkOrder
        fields = ["product", "quantity", "notes"]
        labels = {"product": "Producto a fabricar", "quantity": "Cantidad a producir", "notes": "Observación"}
        widgets = {"notes": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = Product.objects.filter(
            active=True, manufacturable=True, boms__active=True, boms__lines__isnull=False).distinct()
        self.fields["product"].empty_label = "Seleccione un producto con BOM activa"

    def clean_quantity(self):
        quantity = self.cleaned_data["quantity"]
        product = self.cleaned_data.get("product")
        if quantity <= 0:
            raise forms.ValidationError("La cantidad debe ser mayor que cero.")
        if product and quantity % product.quantity_step:
            raise forms.ValidationError(f"La cantidad debe ser múltiplo de {product.quantity_step} {product.unit}.")
        return quantity


class ReserveMaterialForm(forms.Form):
    key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid.uuid4)
    lot = forms.ModelChoiceField(label="Lote", queryset=Lot.objects.none(), empty_label="Seleccione un lote")
    location = forms.ModelChoiceField(label="Ubicación", queryset=Location.objects.none(),
        empty_label="Seleccione una ubicación")
    quantity = forms.DecimalField(label="Cantidad a reservar", max_digits=14, decimal_places=4,
        min_value=Decimal("0.0001"), localize=True,
        widget=forms.TextInput(attrs={"inputmode": "decimal", "placeholder": "0"}))

    def __init__(self, *args, material, warehouse, **kwargs):
        super().__init__(*args, **kwargs)
        self.material = material
        self.fields["lot"].queryset = Lot.objects.filter(
            product=material.product, quality=Lot.Quality.FIT).filter(
            Q(expires_on__isnull=True) | Q(expires_on__gt=timezone.localdate())).select_related("product")
        self.fields["location"].queryset = Location.objects.filter(warehouse=warehouse, active=True)
        self.fields["quantity"].help_text = f"Pendiente de reservar: {material.to_reserve} {material.product.unit}."
        if not self.is_bound:
            self.fields["quantity"].initial = material.to_reserve
        for field in self.fields.values():
            field.widget.attrs.setdefault("autocomplete", "off")

    def clean_quantity(self):
        quantity = self.cleaned_data["quantity"]
        if quantity <= 0:
            raise forms.ValidationError("La cantidad debe ser mayor que cero.")
        if quantity % self.material.product.quantity_step:
            raise forms.ValidationError(
                f"La cantidad debe ser múltiplo de {self.material.product.quantity_step} {self.material.product.unit}.")
        if quantity > self.material.to_reserve:
            raise forms.ValidationError(f"Solo quedan {self.material.to_reserve} por reservar.")
        return quantity


class DeliverMaterialForm(forms.Form):
    key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid.uuid4)
    quantity = forms.DecimalField(label="Cantidad a entregar", max_digits=14, decimal_places=4,
        min_value=Decimal("0.0001"), localize=True,
        widget=forms.TextInput(attrs={"inputmode": "decimal", "placeholder": "0"}))
    document = forms.CharField(label="Documento de entrega", max_length=60,
        help_text="Vale de requisición, nota de entrega o comprobante equivalente.")
    note = forms.CharField(label="Observación", max_length=240, required=False,
        widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, reservation, **kwargs):
        super().__init__(*args, **kwargs)
        self.reservation = reservation
        self.fields["quantity"].help_text = f"Reservado disponible: {reservation.remaining} {reservation.material.product.unit}."
        if not self.is_bound:
            self.fields["quantity"].initial = reservation.remaining
        for field in self.fields.values():
            field.widget.attrs.setdefault("autocomplete", "off")
        self.fields["document"].widget.attrs["spellcheck"] = "false"

    def clean_quantity(self):
        quantity = self.cleaned_data["quantity"]
        if quantity <= 0:
            raise forms.ValidationError("La cantidad debe ser mayor que cero.")
        if quantity % self.reservation.material.product.quantity_step:
            raise forms.ValidationError(
                f"La cantidad debe ser múltiplo de {self.reservation.material.product.quantity_step} "
                f"{self.reservation.material.product.unit}.")
        if quantity > self.reservation.remaining:
            raise forms.ValidationError(f"Solo quedan {self.reservation.remaining} reservados.")
        return quantity


class ProductEditForm(forms.ModelForm):
    class Meta:
        model = Product
        fields = ["name", "family", "manufacturable", "size", "color", "perishable", "active"]
        labels = {"perishable": "Requiere vencimiento", "active": "Producto activo"}
        help_texts = {
            "active": "Para desactivar, el producto no debe tener stock, reservas ni OC/OT/GTI abiertas.",
        }


class SupplierEditForm(forms.ModelForm):
    class Meta:
        model = Supplier
        fields = ["name", "active", "lead_time_days", "contact"]
        labels = {"name": "Proveedor", "active": "Proveedor activo",
                  "lead_time_days": "Plazo estimado en días", "contact": "Contacto"}

    def clean_lead_time_days(self):
        days = self.cleaned_data["lead_time_days"]
        if days < 0:
            raise forms.ValidationError("El plazo no puede ser negativo.")
        return days


class LotQualityForm(forms.Form):
    key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid.uuid4)
    new_quality = forms.ChoiceField(label="Nueva condición de calidad", choices=[])
    document = forms.CharField(label="Documento de respaldo", max_length=60,
        help_text="Acta de inspección, informe de calidad o resolución interna.")
    reason = forms.CharField(label="Motivo del cambio", max_length=240,
        widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, lot, **kwargs):
        super().__init__(*args, **kwargs)
        self.lot = lot
        self.fields["new_quality"].choices = [
            (value, label) for value, label in Lot.Quality.choices if value != lot.quality
        ]
        for field in self.fields.values():
            field.widget.attrs.setdefault("autocomplete", "off")
        self.fields["document"].widget.attrs["spellcheck"] = "false"


class OwnPasswordChangeForm(PasswordChangeForm):
    """Actualiza únicamente AUTH_USER.PASSWORD para preservar mínimo privilegio en MANACO_APP."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["old_password"].label = "Contraseña actual"
        self.fields["new_password1"].label = "Contraseña nueva"
        self.fields["new_password2"].label = "Confirmar contraseña nueva"

    def save(self, commit=True):
        password = self.cleaned_data["new_password1"]
        self.user.set_password(password)
        if commit:
            self.user.save(update_fields=["password"])
        return self.user

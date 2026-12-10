"""Datos de I1. Las escrituras de stock se realizan mediante PKG_INVENTARIO."""
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q


class Warehouse(models.Model):
    code = models.CharField("código", max_length=24, unique=True)
    name = models.CharField("nombre", max_length=100)
    city = models.CharField("ciudad", max_length=40)
    active = models.BooleanField(default=True)

    class Meta:
        db_table = "INV_WAREHOUSE"
        ordering = ["code"]

    def __str__(self):
        return f"{self.name} · {self.city}"


class Assignment(models.Model):
    class Role(models.TextChoices):
        OPERATOR = "BODEGUERO", "Bodeguero"
        SUPERVISOR = "SUPERVISOR", "Supervisor de Producción"
        CHIEF = "JEFE", "Jefe de Almacenes"
        MANAGER = "GERENTE", "Gerente de Operaciones"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT)
    role = models.CharField(max_length=16, choices=Role.choices)

    class Meta:
        db_table = "INV_ASSIGNMENT"
        constraints = [models.UniqueConstraint(fields=["user", "warehouse"], name="INV_ASSIGN_UQ")]


class AccountActivation(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, primary_key=True, on_delete=models.PROTECT)
    expires_at = models.DateTimeField()

    class Meta:
        db_table = "INV_ACCOUNT_ACTIVATION"


class AccountEvent(models.Model):
    class Action(models.TextChoices):
        CREATED = "ALTA", "Alta de cuenta"
        ASSIGNED = "ASIGNACION", "Acceso concedido"
        REVOKED = "BAJA", "Acceso retirado"
        REISSUED = "REEMISION", "Clave temporal reemitida"
        RESET = "RESTABLECIMIENTO", "Contraseña restablecida"
        ACTIVATED = "ACTIVACION", "Cuenta activada"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="account_events")
    warehouse = models.ForeignKey(Warehouse, null=True, blank=True, on_delete=models.PROTECT)
    role = models.CharField(max_length=16, choices=Assignment.Role.choices, blank=True)
    action = models.CharField(max_length=18, choices=Action.choices)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                              on_delete=models.PROTECT, related_name="account_actions")
    technical_actor = models.CharField(max_length=128, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "INV_ACCOUNT_EVENT"
        ordering = ["-id"]


class Location(models.Model):
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT)
    code = models.CharField("zona / estante / nivel", max_length=40)
    active = models.BooleanField(default=True)

    class Meta:
        db_table = "INV_LOCATION"
        ordering = ["code"]
        constraints = [models.UniqueConstraint(fields=["warehouse", "code"], name="INV_LOC_UQ")]

    def __str__(self):
        return self.code


class Product(models.Model):
    sku = models.CharField(max_length=40, unique=True)
    name = models.CharField("producto", max_length=120)
    family = models.CharField("familia", max_length=60)
    manufacturable = models.BooleanField("Se fabrica internamente", default=False,
        help_text="Permite definir una receta y crear OT. Puede aplicarse a calzado o componentes fabricados.")
    unit = models.CharField("unidad", max_length=12)
    quantity_step = models.DecimalField(max_digits=8, decimal_places=4, default=1)
    size = models.CharField("talla", max_length=12, blank=True)
    color = models.CharField("color", max_length=32, blank=True)
    perishable = models.BooleanField(default=False)
    active = models.BooleanField(default=True)

    class Meta:
        db_table = "INV_PRODUCT"
        ordering = ["name"]
        constraints = [models.CheckConstraint(condition=Q(quantity_step__gt=0), name="INV_STEP_POS")]

    def __str__(self):
        return f"{self.sku} · {self.name} ({self.unit})"


class Lot(models.Model):
    class Quality(models.TextChoices):
        FIT = "APTO", "Apto"
        QUARANTINE = "CUARENTENA", "En cuarentena"
        REJECTED = "RECHAZADO", "Rechazado"

    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    code = models.CharField("lote", max_length=40)
    expires_on = models.DateField("vencimiento", null=True, blank=True)
    quality = models.CharField(max_length=16, choices=Quality.choices, default=Quality.FIT)

    class Meta:
        db_table = "INV_LOT"
        ordering = ["code"]
        constraints = [models.UniqueConstraint(fields=["product", "code"], name="INV_LOT_UQ")]

    def __str__(self):
        return f"{self.code} · {self.product.name} · {self.product.sku} ({self.product.unit})"


class LotQualityEvent(models.Model):
    """Historial inmutable de cambios de calidad de lote; escrito solo por PKG_INVENTARIO."""
    key = models.CharField(max_length=36, unique=True)
    payload_hash = models.CharField(max_length=64)
    lot = models.ForeignKey(Lot, on_delete=models.PROTECT, related_name="quality_events")
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT)
    previous_quality = models.CharField(max_length=16, choices=Lot.Quality.choices)
    new_quality = models.CharField(max_length=16, choices=Lot.Quality.choices)
    document = models.CharField("Documento de respaldo", max_length=60)
    reason = models.CharField("Motivo", max_length=240)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="lot_quality_events")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "INV_LOT_QUALITY_EVENT"
        ordering = ["-id"]
        constraints = [
            models.CheckConstraint(condition=~Q(previous_quality=models.F("new_quality")), name="INV_LQE_DIFF"),
            models.CheckConstraint(condition=~Q(previous_quality=Lot.Quality.REJECTED), name="INV_LQE_NOT_FROM_REJ"),
        ]


class Balance(models.Model):
    lot = models.ForeignKey(Lot, on_delete=models.PROTECT)
    location = models.ForeignKey(Location, on_delete=models.PROTECT)
    quantity = models.DecimalField(max_digits=14, decimal_places=4, default=0)
    reserved = models.DecimalField(max_digits=14, decimal_places=4, default=0)

    class Meta:
        db_table = "INV_BALANCE"
        constraints = [
            models.UniqueConstraint(fields=["lot", "location"], name="INV_BAL_UQ"),
            models.CheckConstraint(condition=Q(quantity__gte=0), name="INV_QTY_NONNEG"),
            models.CheckConstraint(condition=Q(reserved__gte=0) & Q(reserved__lte=models.F("quantity")), name="INV_RES_VALID"),
        ]

    @property
    def available(self):
        from django.utils import timezone
        if self.lot.quality != Lot.Quality.FIT or (self.lot.expires_on and self.lot.expires_on <= timezone.localdate()):
            return 0
        return self.quantity - self.reserved


class Valuation(models.Model):
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT)
    quantity = models.DecimalField(max_digits=14, decimal_places=4, default=0)
    total_value = models.DecimalField(max_digits=22, decimal_places=6, default=0)

    class Meta:
        db_table = "INV_VALUATION"
        constraints = [
            models.UniqueConstraint(fields=["product", "warehouse"], name="INV_VAL_UQ"),
            models.CheckConstraint(condition=Q(quantity__gte=0) & Q(total_value__gte=0), name="INV_VALUE_NONNEG"),
        ]


class Operation(models.Model):
    """Una fila por intento lógico: serializa reenvíos con la misma clave."""
    key = models.CharField(max_length=36, primary_key=True)
    payload_hash = models.CharField(max_length=64)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)

    class Meta:
        db_table = "INV_OPERATION"


class Movement(models.Model):
    operation = models.OneToOneField(Operation, on_delete=models.PROTECT)
    transfer = models.ForeignKey("Transfer", null=True, blank=True, on_delete=models.PROTECT, related_name="movements")
    purchase_line = models.ForeignKey("PurchaseOrderLine", null=True, blank=True, on_delete=models.PROTECT, related_name="movements")
    reservation = models.ForeignKey("Reservation", null=True, blank=True, on_delete=models.PROTECT, related_name="movements")
    lot = models.ForeignKey(Lot, on_delete=models.PROTECT)
    location = models.ForeignKey(Location, on_delete=models.PROTECT)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    kind = models.CharField(max_length=8, choices=[("ENTRADA", "Entrada"), ("SALIDA", "Salida")])
    quantity = models.DecimalField(max_digits=14, decimal_places=4)
    previous_qty = models.DecimalField(max_digits=14, decimal_places=4)
    next_qty = models.DecimalField(max_digits=14, decimal_places=4)
    unit_cost = models.DecimalField(max_digits=18, decimal_places=6)
    total_cost = models.DecimalField(max_digits=22, decimal_places=6)
    warehouse_qty = models.DecimalField(max_digits=14, decimal_places=4)
    warehouse_value = models.DecimalField(max_digits=22, decimal_places=6)
    document = models.CharField(max_length=60)
    note = models.CharField(max_length=240, blank=True)
    happened_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "INV_MOVEMENT"
        ordering = ["-id"]
        constraints = [models.CheckConstraint(condition=Q(quantity__gt=0), name="INV_MOV_POS")]
        indexes = [models.Index(fields=["lot", "happened_at"], name="INV_MOV_LOT_DATE")]


class Supplier(models.Model):
    code = models.CharField("código", max_length=24, unique=True)
    name = models.CharField("proveedor", max_length=100)
    active = models.BooleanField(default=True)
    lead_time_days = models.PositiveIntegerField("plazo estimado en días", default=0)
    contact = models.CharField("contacto ficticio", max_length=120, blank=True)

    class Meta:
        db_table = "INV_SUPPLIER"
        ordering = ["name"]

    def __str__(self):
        return f"{self.name} · {self.code}"


class PurchaseOrder(models.Model):
    class Status(models.TextChoices):
        DRAFT = "BORRADOR", "Borrador"
        APPROVED = "APROBADA", "Aprobada"
        PARTIAL = "RECIBIDA_PARCIAL", "Recibida parcial"
        CLOSED = "CERRADA", "Cerrada"
        CANCELLED = "CANCELADA", "Cancelada"

    number = models.CharField("número", max_length=24, unique=True)
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT)
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    expected_on = models.DateField("fecha prevista", null=True, blank=True)
    notes = models.CharField("observación", max_length=240, blank=True)
    cancel_reason = models.CharField("motivo de cancelación", max_length=240, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="purchase_orders_created")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name="purchase_orders_approved")
    created_at = models.DateTimeField(auto_now_add=True)
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "INV_PURCHASE_ORDER"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.number} · {self.supplier.name}"

    @property
    def pending_quantity(self):
        return sum((line.pending for line in self.lines.all()), Decimal("0"))

    @property
    def pending_lines(self):
        return sum(1 for line in self.lines.all() if line.pending > 0)

    @property
    def total_value(self):
        return sum((line.total for line in self.lines.all()), Decimal("0"))


class PurchaseOrderLine(models.Model):
    purchase_order = models.ForeignKey(PurchaseOrder, on_delete=models.PROTECT, related_name="lines")
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    quantity = models.DecimalField("cantidad pedida", max_digits=14, decimal_places=4)
    received_quantity = models.DecimalField("cantidad recibida", max_digits=14, decimal_places=4, default=0)
    unit_cost = models.DecimalField("costo unitario", max_digits=18, decimal_places=6)

    class Meta:
        db_table = "INV_PURCHASE_LINE"
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["purchase_order", "product"], name="INV_POL_UQ"),
            models.CheckConstraint(condition=Q(quantity__gt=0), name="INV_POL_QTY_POS"),
            models.CheckConstraint(condition=Q(received_quantity__gte=0) & Q(received_quantity__lte=models.F("quantity")),
                name="INV_POL_RECV_VALID"),
        ]

    def __str__(self):
        return f"{self.purchase_order.number} · {self.product.sku}"

    @property
    def pending(self):
        return self.quantity - self.received_quantity

    @property
    def total(self):
        return self.quantity * self.unit_cost


class BillOfMaterials(models.Model):
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="boms")
    version = models.PositiveIntegerField("versión")
    active = models.BooleanField(default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="boms_created")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "INV_BOM"
        ordering = ["product_id", "-version"]
        constraints = [models.UniqueConstraint(fields=["product", "version"], name="INV_BOM_UQ")]

    def __str__(self):
        return f"{self.product.sku} · BOM v{self.version}"


class BOMLine(models.Model):
    bom = models.ForeignKey(BillOfMaterials, on_delete=models.PROTECT, related_name="lines")
    component = models.ForeignKey(Product, on_delete=models.PROTECT)
    quantity = models.DecimalField("cantidad por unidad", max_digits=14, decimal_places=4)

    class Meta:
        db_table = "INV_BOM_LINE"
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["bom", "component"], name="INV_BOM_LINE_UQ"),
            models.CheckConstraint(condition=Q(quantity__gt=0), name="INV_BOM_LINE_POS"),
        ]

    def __str__(self):
        return f"{self.bom} · {self.component.sku}"


class WorkOrder(models.Model):
    class Status(models.TextChoices):
        DRAFT = "BORRADOR", "Borrador"
        AUTHORIZED = "AUTORIZADA", "Autorizada"
        PARTIAL_RESERVED = "RESERVADA_PARCIAL", "Reservada parcial"
        RESERVED = "RESERVADA", "Reservada"
        IN_PROGRESS = "EN_EJECUCION", "En ejecución"
        PENDING_CLOSE = "PENDIENTE_CIERRE", "Pendiente de cierre"
        CLOSED = "CERRADA", "Cerrada"
        CANCELLED = "CANCELADA", "Cancelada"

    number = models.CharField("número", max_length=24, unique=True)
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT)
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="work_orders")
    bom = models.ForeignKey(BillOfMaterials, on_delete=models.PROTECT)
    quantity = models.DecimalField("cantidad a producir", max_digits=14, decimal_places=4)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.DRAFT)
    notes = models.CharField("observación", max_length=240, blank=True)
    cancel_reason = models.CharField("motivo de cancelación", max_length=240, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="work_orders_created")
    authorized_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name="work_orders_authorized")
    created_at = models.DateTimeField(auto_now_add=True)
    authorized_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "INV_WORK_ORDER"
        ordering = ["-created_at"]
        constraints = [models.CheckConstraint(condition=Q(quantity__gt=0), name="INV_WO_QTY_POS")]

    def __str__(self):
        return f"{self.number} · {self.product.sku}"


class WorkOrderMaterial(models.Model):
    work_order = models.ForeignKey(WorkOrder, on_delete=models.PROTECT, related_name="materials")
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    required_quantity = models.DecimalField("cantidad requerida", max_digits=14, decimal_places=4)
    reserved_quantity = models.DecimalField("cantidad reservada", max_digits=14, decimal_places=4, default=0)
    delivered_quantity = models.DecimalField("cantidad entregada", max_digits=14, decimal_places=4, default=0)

    class Meta:
        db_table = "INV_WORK_ORDER_MATERIAL"
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["work_order", "product"], name="INV_WOM_UQ"),
            models.CheckConstraint(condition=Q(required_quantity__gt=0), name="INV_WOM_REQ_POS"),
            models.CheckConstraint(condition=Q(reserved_quantity__gte=0) & Q(delivered_quantity__gte=0),
                name="INV_WOM_QTY_NONNEG"),
        ]

    def __str__(self):
        return f"{self.work_order.number} · {self.product.sku}"

    @property
    def pending(self):
        return self.required_quantity - self.delivered_quantity

    @property
    def to_reserve(self):
        return self.required_quantity - self.reserved_quantity - self.delivered_quantity


class Reservation(models.Model):
    key = models.CharField(max_length=36, unique=True)
    material = models.ForeignKey(WorkOrderMaterial, on_delete=models.PROTECT, related_name="reservations")
    lot = models.ForeignKey(Lot, on_delete=models.PROTECT)
    location = models.ForeignKey(Location, on_delete=models.PROTECT)
    quantity = models.DecimalField("cantidad reservada", max_digits=14, decimal_places=4)
    delivered_quantity = models.DecimalField("cantidad entregada", max_digits=14, decimal_places=4, default=0)
    released_quantity = models.DecimalField("cantidad liberada", max_digits=14, decimal_places=4, default=0)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="reservations_created")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "INV_RESERVATION"
        ordering = ["id"]
        constraints = [
            models.CheckConstraint(condition=Q(quantity__gt=0), name="INV_RES_QTY_POS"),
            models.CheckConstraint(condition=Q(delivered_quantity__gte=0) & Q(released_quantity__gte=0),
                name="INV_RES_QTY_NONNEG"),
        ]

    def __str__(self):
        return f"{self.material} · {self.lot.code}"

    @property
    def remaining(self):
        return self.quantity - self.delivered_quantity - self.released_quantity


class MaterialDisposition(models.Model):
    """Liquidación parcial de una entrega; toda escritura pertenece al paquete."""

    class Kind(models.TextChoices):
        RETURN = "DEVOLUCION", "Devolución útil"
        SCRAP = "MERMA", "Merma no recuperable"

    class Status(models.TextChoices):
        CONFIRMED = "CONFIRMADA", "Confirmada"
        PENDING = "PENDIENTE", "Pendiente de aprobación"
        APPROVED = "APROBADA", "Aprobada"
        REJECTED = "RECHAZADA", "Rechazada"

    key = models.CharField(max_length=36, unique=True)
    payload_hash = models.CharField(max_length=64)
    delivery = models.ForeignKey(Movement, on_delete=models.PROTECT, related_name="dispositions")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    status = models.CharField(max_length=10, choices=Status.choices)
    quantity = models.DecimalField(max_digits=14, decimal_places=4)
    total_cost = models.DecimalField(max_digits=22, decimal_places=6)
    location = models.ForeignKey(Location, null=True, blank=True, on_delete=models.PROTECT)
    movement = models.OneToOneField(Movement, null=True, blank=True, on_delete=models.PROTECT,
        related_name="material_return")
    document = models.CharField(max_length=60)
    note = models.CharField(max_length=240)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="dispositions_created")
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.PROTECT, related_name="dispositions_reviewed")
    review_reason = models.CharField(max_length=240, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "INV_MATERIAL_DISPOSITION"
        ordering = ["-id"]
        constraints = [
            models.CheckConstraint(condition=Q(quantity__gt=0) & Q(total_cost__gte=0), name="INV_DISP_AMT_VALID"),
            models.CheckConstraint(condition=(
                Q(kind="DEVOLUCION", status="CONFIRMADA", location__isnull=False)
                | Q(kind="MERMA", status__in=["PENDIENTE", "APROBADA", "RECHAZADA"],
                    location__isnull=True, movement__isnull=True)), name="INV_DISP_KIND_STATE"),
            models.CheckConstraint(condition=(
                Q(status__in=["CONFIRMADA", "PENDIENTE"], reviewed_by__isnull=True, reviewed_at__isnull=True)
                | Q(status__in=["APROBADA", "RECHAZADA"], reviewed_by__isnull=False, reviewed_at__isnull=False)),
                name="INV_DISP_REVIEW_VALID"),
        ]


class ProductionCompletion(models.Model):
    """Declaración versionada por intento. Escritura exclusiva del paquete."""

    class Status(models.TextChoices):
        PENDING = "PENDIENTE", "Pendiente de recepción"
        RECEIVED = "RECIBIDA", "Recibida"
        RETURNED = "DEVUELTA", "Devuelta para corregir"

    key = models.CharField(max_length=36, unique=True)
    payload_hash = models.CharField(max_length=64)
    work_order = models.ForeignKey(WorkOrder, on_delete=models.PROTECT, related_name="completions")
    quantity = models.DecimalField("cantidad producida", max_digits=14, decimal_places=4)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    document = models.CharField(max_length=60)
    reason = models.CharField(max_length=240, blank=True)
    delivered_value = models.DecimalField(max_digits=22, decimal_places=6)
    returned_value = models.DecimalField(max_digits=22, decimal_places=6)
    scrap_value = models.DecimalField(max_digits=22, decimal_places=6)
    consumed_value = models.DecimalField(max_digits=22, decimal_places=6)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="completions_declared")
    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.PROTECT, related_name="completions_reviewed")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_reason = models.CharField(max_length=240, blank=True)
    receive_key = models.CharField(max_length=36, null=True, blank=True, unique=True)
    receive_hash = models.CharField(max_length=64, blank=True)
    movement = models.OneToOneField(Movement, null=True, blank=True, on_delete=models.PROTECT,
        related_name="production_completion")

    class Meta:
        db_table = "INV_PROD_COMPLETION"
        ordering = ["-id"]
        constraints = [
            models.CheckConstraint(condition=Q(quantity__gt=0) & Q(delivered_value__gte=0)
                & Q(returned_value__gte=0) & Q(scrap_value__gte=0) & Q(consumed_value__gte=0),
                name="INV_PC_AMOUNTS_VALID"),
            models.CheckConstraint(condition=Q(delivered_value=models.F("returned_value")
                + models.F("scrap_value") + models.F("consumed_value")), name="INV_PC_VALUE_BALANCE"),
            models.CheckConstraint(condition=(
                Q(status="PENDIENTE", movement__isnull=True, reviewed_by__isnull=True, reviewed_at__isnull=True)
                | Q(status="DEVUELTA", movement__isnull=True, reviewed_by__isnull=False, reviewed_at__isnull=False)
                | Q(status="RECIBIDA", movement__isnull=False, receive_key__isnull=False,
                    reviewed_by__isnull=False, reviewed_at__isnull=False)), name="INV_PC_STATE_VALID"),
        ]


class ProductionConsumption(models.Model):
    """Balance confirmado por supervisor, conservado aunque se devuelva el intento."""
    completion = models.ForeignKey(ProductionCompletion, on_delete=models.PROTECT, related_name="consumptions")
    delivery = models.ForeignKey(Movement, on_delete=models.PROTECT, related_name="production_consumptions")
    returned_quantity = models.DecimalField(max_digits=14, decimal_places=4)
    scrap_quantity = models.DecimalField(max_digits=14, decimal_places=4)
    consumed_quantity = models.DecimalField(max_digits=14, decimal_places=4)
    returned_value = models.DecimalField(max_digits=22, decimal_places=6)
    scrap_value = models.DecimalField(max_digits=22, decimal_places=6)
    consumed_value = models.DecimalField(max_digits=22, decimal_places=6)

    class Meta:
        db_table = "INV_PROD_CONSUMPTION"
        ordering = ["delivery_id"]
        constraints = [
            models.UniqueConstraint(fields=["completion", "delivery"], name="INV_PCONS_DELIVERY_UQ"),
            models.CheckConstraint(condition=Q(returned_quantity__gte=0) & Q(scrap_quantity__gte=0)
                & Q(consumed_quantity__gte=0) & Q(returned_value__gte=0) & Q(scrap_value__gte=0)
                & Q(consumed_value__gte=0), name="INV_PCONS_NONNEG"),
        ]


class Transfer(models.Model):
    """Una GTI identifica un lote/ubicación; tránsito y valor se confirman en PL/SQL."""
    class Status(models.TextChoices):
        PENDING = "PENDIENTE", "Pendiente de reserva"
        RESERVED = "RESERVADA", "Reservada"
        IN_TRANSIT = "EN_TRANSITO", "En tránsito"
        RECEIVED = "RECIBIDA", "Recibida"
        DIFFERENCE = "CON_DIFERENCIA", "Con diferencia"
        CLOSED_DIFF = "CERRADA_DIFERENCIA", "Cerrada con diferencia"
        CANCELLED = "CANCELADA", "Cancelada"

    key = models.CharField(max_length=36, unique=True)
    number = models.CharField(max_length=24, unique=True)
    source = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="outgoing_transfers")
    destination = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="incoming_transfers")
    lot = models.ForeignKey(Lot, on_delete=models.PROTECT)
    location = models.ForeignKey(Location, on_delete=models.PROTECT)
    quantity = models.DecimalField(max_digits=14, decimal_places=4)
    received_quantity = models.DecimalField(max_digits=14, decimal_places=4, default=0)
    lost_quantity = models.DecimalField(max_digits=14, decimal_places=4, default=0)
    dispatched_value = models.DecimalField(max_digits=22, decimal_places=6, default=0)
    received_value = models.DecimalField(max_digits=22, decimal_places=6, default=0)
    lost_value = models.DecimalField(max_digits=22, decimal_places=6, default=0)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    request_document = models.CharField("Documento de solicitud", max_length=60)
    notes = models.CharField("Observación", max_length=240, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="transfers_authorized")
    created_at = models.DateTimeField(auto_now_add=True)
    reserved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="transfers_reserved")
    reserved_at = models.DateTimeField(null=True)
    reserve_key = models.CharField(max_length=36, null=True, unique=True)
    dispatched_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="transfers_dispatched")
    dispatched_at = models.DateTimeField(null=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="transfers_cancelled")
    cancelled_at = models.DateTimeField(null=True)
    cancel_reason = models.CharField(max_length=240, blank=True)

    class Meta:
        db_table = "INV_TRANSFER"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(condition=~Q(source=models.F("destination")), name="INV_TR_NODES_DIFF"),
            models.CheckConstraint(condition=Q(quantity__gt=0), name="INV_TR_QTY_POS"),
            models.CheckConstraint(condition=Q(received_quantity__gte=0) & Q(received_quantity__lte=models.F("quantity")), name="INV_TR_RECV_VALID"),
            models.CheckConstraint(condition=Q(dispatched_value__gte=0) & Q(received_value__gte=0) & Q(received_value__lte=models.F("dispatched_value")), name="INV_TR_VALUE_VALID"),
            models.CheckConstraint(
                condition=Q(lost_quantity__gte=0) & Q(lost_value__gte=0)
                & Q(received_quantity__lte=models.F("quantity") - models.F("lost_quantity"))
                & Q(received_value__lte=models.F("dispatched_value") - models.F("lost_value")),
                name="INV_TR_LOSS_VALID",
            ),
        ]

    @property
    def in_transit(self):
        return self.quantity - self.received_quantity - self.lost_quantity if self.dispatched_at else Decimal("0")

    @property
    def transit_value(self):
        return self.dispatched_value - self.received_value - self.lost_value

    @property
    def pending_discrepancy(self):
        return self.discrepancies.filter(status=TransferDiscrepancy.Status.PENDING).first()

    def __str__(self):
        return self.number


class TransferDiscrepancy(models.Model):
    class Kind(models.TextChoices):
        MISSING = "FALTANTE", "Faltante"
        DAMAGED = "DANADO", "Daño"
        SURPLUS = "SOBRANTE", "Sobrante"

    class Status(models.TextChoices):
        PENDING = "PENDIENTE", "Pendiente de resolución"
        APPROVED = "APROBADA", "Aprobada"
        REJECTED = "RECHAZADA", "Rechazada"

    class Resolution(models.TextChoices):
        LOSS = "PERDIDA_TRANSITO", "Pérdida en tránsito"
        RECEIVE_SURPLUS = "INGRESO_SOBRANTE", "Ingreso de sobrante"
        ADMIN_CLOSE = "CIERRE_ADMIN", "Cierre administrativo"
        DISMISSED = "RECHAZADA", "Acta rechazada"

    key = models.CharField(max_length=36, unique=True)
    transfer = models.ForeignKey(Transfer, on_delete=models.PROTECT, related_name="discrepancies")
    kind = models.CharField(max_length=12, choices=Kind.choices)
    quantity = models.DecimalField(max_digits=14, decimal_places=4)
    document = models.CharField("Acta de diferencia", max_length=60)
    reason = models.CharField("Motivo", max_length=240)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    previous_status = models.CharField(max_length=20, choices=Transfer.Status.choices, default=Transfer.Status.IN_TRANSIT)
    resolution = models.CharField(max_length=20, choices=Resolution.choices, blank=True)
    resolved_value = models.DecimalField(max_digits=22, decimal_places=6, default=0)
    resolve_key = models.CharField(max_length=36, null=True, blank=True, unique=True)
    resolve_hash = models.CharField(max_length=64, blank=True)
    resolution_document = models.CharField("Documento de resolución", max_length=60, blank=True)
    resolution_reason = models.CharField("Motivo de resolución", max_length=240, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.PROTECT, related_name="transfer_discrepancies_resolved")
    resolved_at = models.DateTimeField(null=True, blank=True)
    movement = models.OneToOneField(Movement, null=True, blank=True, on_delete=models.PROTECT,
        related_name="transfer_surplus_resolution")

    class Meta:
        db_table = "INV_TRANSFER_DIFF"
        ordering = ["-id"]
        constraints = [
            models.CheckConstraint(condition=Q(quantity__gt=0), name="INV_TR_DIFF_POS"),
            models.CheckConstraint(condition=Q(resolved_value__gte=0), name="INV_TR_DIFF_VAL_NONNEG"),
            models.CheckConstraint(
                condition=(
                    Q(status="PENDIENTE", resolved_by__isnull=True, resolved_at__isnull=True, movement__isnull=True)
                    | Q(status="RECHAZADA", resolution="RECHAZADA", resolve_key__isnull=False,
                        resolved_by__isnull=False, resolved_at__isnull=False, movement__isnull=True)
                    | Q(status="APROBADA", resolve_key__isnull=False, resolved_by__isnull=False,
                        resolved_at__isnull=False, kind__in=["FALTANTE", "DANADO"],
                        resolution="PERDIDA_TRANSITO", movement__isnull=True)
                    | Q(status="APROBADA", resolve_key__isnull=False, resolved_by__isnull=False,
                        resolved_at__isnull=False, kind="SOBRANTE",
                        resolution="CIERRE_ADMIN", movement__isnull=True)
                    | Q(status="APROBADA", resolve_key__isnull=False, resolved_by__isnull=False,
                        resolved_at__isnull=False, kind="SOBRANTE",
                        resolution="INGRESO_SOBRANTE", movement__isnull=False)
                ),
                name="INV_TR_DIFF_STATE",
            ),
        ]


class ReplenishmentPolicy(models.Model):
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT)
    product = models.ForeignKey(Product, on_delete=models.PROTECT)

    class Meta:
        db_table = "INV_CONTROL_POLICY"
        constraints = [models.UniqueConstraint(fields=["warehouse", "product"], name="INV_CTRL_POLICY_UQ")]


class PolicyCalibration(models.Model):
    key = models.CharField(max_length=36, unique=True)
    policy = models.ForeignKey(ReplenishmentPolicy, on_delete=models.PROTECT, related_name="calibrations")
    version = models.PositiveIntegerField()
    calculation = models.JSONField()
    source_notes = models.CharField(max_length=500)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "INV_CONTROL_CALIBRATION"
        ordering = ["-version"]
        constraints = [models.UniqueConstraint(fields=["policy", "version"], name="INV_CTRL_CAL_UQ")]


class ControlEvaluation(models.Model):
    policy = models.ForeignKey(ReplenishmentPolicy, on_delete=models.PROTECT, related_name="evaluations")
    calibration = models.ForeignKey(PolicyCalibration, on_delete=models.PROTECT)
    measurement = models.JSONField()
    level = models.CharField(max_length=10, choices=[("VERDE", "Verde"), ("AMARILLO", "Amarillo"), ("ROJO", "Rojo")])
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "INV_CONTROL_EVALUATION"
        ordering = ["-created_at", "-id"]


class ReplenishmentAlert(models.Model):
    policy = models.OneToOneField(ReplenishmentPolicy, on_delete=models.PROTECT, related_name="alert")
    evaluation = models.ForeignKey(ControlEvaluation, on_delete=models.PROTECT)
    active = models.BooleanField(default=True)

    class Meta:
        db_table = "INV_CONTROL_ALERT"


class ReplenishmentRecommendation(models.Model):
    class Status(models.TextChoices):
        OPEN = "ABIERTA", "Pendiente de revisión"
        ORDERED = "CON_OC", "Vinculada a OC"
        OBSOLETE = "SUPERADA", "Superada por nueva medición"

    policy = models.ForeignKey(ReplenishmentPolicy, on_delete=models.PROTECT, related_name="recommendations")
    evaluation = models.ForeignKey(ControlEvaluation, on_delete=models.PROTECT)
    quantity = models.DecimalField(max_digits=14, decimal_places=4)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.OPEN)
    purchase_line = models.OneToOneField(PurchaseOrderLine, on_delete=models.PROTECT, null=True, blank=True,
                                        related_name="recommendation")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "INV_REPL_RECOMMENDATION"
        ordering = ["-created_at", "-id"]
        constraints = [models.CheckConstraint(condition=Q(quantity__gt=0), name="INV_REPL_QTY_POS")]


class PolicySimulation(models.Model):
    calibration = models.ForeignKey(PolicyCalibration, on_delete=models.PROTECT, related_name="simulations")
    key = models.CharField(max_length=36, unique=True)
    parameters = models.JSONField()
    results = models.JSONField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "INV_CONTROL_SIMULATION"
        ordering = ["-created_at", "-id"]

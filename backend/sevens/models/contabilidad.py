from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.db.models.functions import Lower

from .base import VGAuditoria, hoy_local


class VGCuentaManual(VGAuditoria):
    class Direccion(models.TextChoices):
        PAGAR = 'pagar', 'Por pagar'
        COBRAR = 'cobrar', 'Por cobrar'

    class Tipo(models.TextChoices):
        GENERAL = 'general', 'General'
        PRESTAMO_EMPLEADO = 'prestamo_empleado', 'Préstamo a empleado'

    direccion = models.CharField(max_length=6, choices=Direccion.choices)
    tipo = models.CharField(max_length=18, choices=Tipo.choices, default=Tipo.GENERAL)
    nombre = models.CharField(max_length=150)
    motivo = models.CharField(max_length=500)
    referencia = models.CharField(max_length=100)
    fecha = models.DateField()
    moneda = models.CharField(max_length=3, choices=[('USD', 'Dólares'), ('VES', 'Bolívares')])
    monto = models.DecimalField(max_digits=14, decimal_places=2)

    anulado_en = models.DateTimeField(null=True, blank=True)
    anulado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='+',
    )
    motivo_anulacion = models.CharField(max_length=500, blank=True)

    class Meta:
        db_table = 'vg_cuentas_manuales'
        ordering = ['-fecha', '-id']
        indexes = [models.Index(fields=['direccion', '-fecha', '-id'], name='idx_cuenta_manual_lista')]
        constraints = [
            models.UniqueConstraint(
                'direccion', Lower('nombre'), Lower('referencia'), name='uq_cuenta_manual_referencia',
            ),
            models.CheckConstraint(condition=models.Q(monto__gt=0), name='ck_cuenta_manual_monto'),
            models.CheckConstraint(
                condition=models.Q(tipo='general') | models.Q(tipo='prestamo_empleado', direccion='cobrar'),
                name='ck_cuenta_manual_tipo',
            ),
        ]


class VGMovimientoCuentaManual(VGAuditoria):
    DESEMBOLSO = 'desembolso'
    ABONO = 'abono'
    DESCUENTO_NOMINA = 'descuento_nomina'
    TIPOS_APLICADOS = (ABONO, DESCUENTO_NOMINA)

    cuenta = models.ForeignKey(VGCuentaManual, on_delete=models.PROTECT, related_name='movimientos')
    tipo = models.CharField(max_length=16, choices=[
        (DESEMBOLSO, 'Desembolso'), (ABONO, 'Abono'), (DESCUENTO_NOMINA, 'Descuento de nómina'),
    ])
    operacion_id = models.UUIDField(null=True, blank=True)
    metodo_pago = models.ForeignKey('VGMetodoPago', on_delete=models.PROTECT, null=True, blank=True)
    fecha_pago = models.DateField()
    referencia = models.CharField(max_length=100, blank=True)
    moneda = models.CharField(max_length=3, choices=[('USD', 'Dólares'), ('VES', 'Bolívares')])
    importe = models.DecimalField(max_digits=14, decimal_places=2)
    monto = models.DecimalField(max_digits=20, decimal_places=6, null=True, blank=True)
    importe_aplicado = models.DecimalField(max_digits=14, decimal_places=2)
    tasa_cambio_referencia = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)

    anulado_en = models.DateTimeField(null=True, blank=True)
    anulado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='+',
    )
    motivo_anulacion = models.CharField(max_length=500, blank=True)

    class Meta:
        db_table = 'vg_movimientos_cuentas_manuales'
        ordering = ['fecha_pago', 'id']
        indexes = [models.Index(fields=['metodo_pago', 'fecha_pago'], name='idx_mov_manual_metodo_fecha')]
        constraints = [
            models.UniqueConstraint(fields=['cuenta', 'operacion_id'], name='uq_abono_cuenta_manual_operacion'),
            models.UniqueConstraint(
                fields=['cuenta'], condition=models.Q(tipo='desembolso'), name='uq_desembolso_cuenta_manual',
            ),
            models.CheckConstraint(
                condition=models.Q(importe__gt=0, importe_aplicado__gt=0),
                name='ck_mov_cuenta_manual_importes',
            ),
            models.CheckConstraint(
                condition=models.Q(tipo='descuento_nomina', metodo_pago__isnull=True, monto__isnull=True)
                | models.Q(tipo__in=('desembolso', 'abono'), metodo_pago__isnull=False, monto__isnull=False, monto__gt=0),
                name='ck_mov_cuenta_manual_caja',
            ),
        ]


# ---------------------------------------------------------------------------
# Metodos de pago (configurables por el analista)
# ---------------------------------------------------------------------------
class VGMetodoPago(VGAuditoria):
    """
    Tipo de metodo de pago disponible al cobrar (Efectivo, Tarjeta, Binance,
    Zelle, ...). El analista puede agregar nuevos desde el Panel analista;
    desactivarlos (activo=False) los quita del selector de cobro sin borrar
    el historico de VGPago que ya los uso (metodo_pago usa on_delete=PROTECT).
    es_efectivo marca cuales cuentan como dinero fisico en caja para el
    cuadre diario (ver sevens/reportes.py); los demas solo se muestran
    como referencia informativa en ese reporte.

    moneda indica en que moneda se recibe el dinero fisicamente (VES para
    metodos como transferencia/pago movil, USD para zelle/binance/efectivo).
    Los montos siempre se guardan en USD en VGPago (asi funciona el precio de
    los productos); para un metodo en VES, el reporte de cuadre de caja
    convierte ese monto a bolivares con la tasa BCV del dia, para mostrarlo
    en la moneda real que recibio el cajero.

    cuenta_bancaria agrupa varios metodos que en la practica caen en el mismo
    banco real (ej. Pago Movil y Punto de Venta, ambos Banesco) — dos metodos
    con el mismo texto aca se muestran combinados en Disponibilidad Bancaria
    (ver disponibilidad_por_cuenta en reportes.py), sin dejar de poder ver el
    detalle de cada uno por separado. Vacio significa que ese metodo no se
    agrupa con ningun otro.
    """
    MONEDAS = [
        ("USD", "Dólares"),
        ("VES", "Bolívares"),
    ]
    nombre = models.CharField(max_length=50, unique=True)
    moneda = models.CharField(max_length=3, choices=MONEDAS, default="USD")
    es_efectivo = models.BooleanField(
        default=False,
        help_text="Si esta activo, este metodo cuenta como efectivo fisico en el cuadre de caja.",
    )
    cuenta_bancaria = models.CharField(
        max_length=80,
        blank=True,
        help_text="Banco/entidad real donde cae este metodo (ej. 'Banesco'). Varios metodos con el mismo texto se agrupan en Disponibilidad Bancaria. Vacio = no se agrupa.",
    )
    activo = models.BooleanField(default=True)

    # Un metodo marcado es_punto_venta (debito/credito) NO suma al saldo de su
    # cuenta el dia del cobro: sus cobros se agrupan en lotes (VGLotePOS) y el
    # saldo sube cuando alguien, tras revisar el punto/banco, toca "Acreditar" en
    # el lote cerrado. Sin porcentajes, dias ni calendario: es un clic. Solo un
    # metodo en bolivares (moneda='VES') puede ser punto de venta.
    es_punto_venta = models.BooleanField(
        default=False,
        help_text="Cobros por punto de venta: se agrupan en lotes y suman al saldo cuando el lote se acredita.",
    )

    # Un metodo marcado es_cashea es la cuenta "Por cobrar a Cashea": lo que
    # Cashea financia a un cliente se cobra con este metodo (nota queda pagada
    # por la parte del cliente + la de Cashea), pero NO es dinero disponible
    # hasta que Cashea liquida la semana (ver VGLiquidacionCashea). Su saldo es
    # lo que Cashea nos debe, y se excluye de los totales de disponibilidad.
    es_cashea = models.BooleanField(
        default=False,
        help_text="Cuenta 'Por cobrar a Cashea': su saldo es lo que Cashea debe y no cuenta como disponible.",
    )

    class Meta:
        db_table = "vg_metodos_pago"
        verbose_name = "Metodo de pago"
        verbose_name_plural = "Metodos de pago"
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre


class IngresoExtraQuerySet(models.QuerySet):
    def vigentes(self):
        return self.filter(fecha_anulacion__isnull=True)


class VGIngresoExtra(VGAuditoria):
    """
    Dinero que la cajera recibe junto con el cobro de una nota de entrega pero que
    NO es parte de la venta — dos casos: la propina para los meseros, o el
    "vuelto" que el cliente redondeó de más y no pidió de vuelta. El cliente suele
    pagar todo en un solo movimiento (nota de entrega + esto), así que se registra
    aparte para no mezclarlo con el total de la nota/factura, en la cuenta
    (metodo_pago) donde de verdad quedó ese dinero — normalmente una cuenta de
    banco propia para esto, que el analista agrega como un método de pago más
    (ver VGMetodoPago) igual que cualquier otra cuenta.

    Si se cobra por POS, forma parte del lote y queda pendiente hasta su acreditación.

    Igual que una nota de entrega o factura: si la cuenta elegida es en
    bolivares, lo que la cajera cuenta y escribe es el monto en bolivares
    (no dolares) — `monto` se guarda siempre convertido a USD, y
    `tasa_cambio_referencia` congela la tasa BCV usada para esa conversion,
    para que el monto en bolivares que se muestre despues (en Cobro o en el
    cuadre de caja) sea siempre el mismo que se contó, sin importar que el
    BCV cambie después. Ver ingresos_extra_view.

    monto usa 6 decimales (no 2) a proposito: con la tasa BCV actual (por
    encima de Bs 800/$), redondear a centavos de dolar equivale a redondear
    en saltos de varios bolivares — una propina de Bs 2.000 se guardaria
    como $2.48 y, al reconvertir para mostrarla, salia Bs 2.002,32 en vez de
    Bs 2.000,00. Con 6 decimales el redondeo es indetectable en bolivares.

    'ingreso_no_facturado' (ver ingresos_extra_view) es un tercer caso que
    reusa este mismo modelo a proposito en vez de crear uno nuevo: dinero que
    entro a una cuenta sin pasar por ningun cobro de venta (un deposito de un
    socio, un reembolso de un proveedor...) — mismo mecanismo de conversion
    de moneda que propina/pago_extra, pero con `descripcion` OBLIGATORIA (es
    la unica forma de documentar de donde salio ese dinero) y visible en un
    historial administrativo aparte (admin_ingresos_no_facturados_view), no
    solo en el resumen de turno de Cobro.
    """
    TIPOS = [
        ("propina", "Propina"),
        ("pago_extra", "Pago extra"),
        ("ingreso_no_facturado", "Ingreso no facturado"),
    ]
    tipo = models.CharField(max_length=20, choices=TIPOS)
    monto = models.DecimalField(max_digits=14, decimal_places=6, validators=[MinValueValidator(0)])
    tasa_cambio_referencia = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    descripcion = models.CharField(max_length=255, blank=True)
    metodo_pago = models.ForeignKey(VGMetodoPago, on_delete=models.PROTECT, related_name="ingresos_extra")
    lote_pos = models.ForeignKey(
        "sevens.VGLotePOS", on_delete=models.PROTECT, null=True, blank=True, related_name="ingresos_extra",
    )
    cierre_turno = models.ForeignKey(
        "sevens.VGCierreTurno", on_delete=models.PROTECT, null=True, blank=True, related_name="ingresos_extra",
        help_text="Cierre de turno que confirmó esta propina/pago extra. Null = pendiente de cierre (ver cierre_turno.py).",
    )

    objects = IngresoExtraQuerySet.as_manager()
    fecha_anulacion = models.DateTimeField(null=True, blank=True)
    anulado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name="ingresos_extra_anulados",
    )
    anulacion_solicitada_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='+',
    )
    motivo_anulacion = models.TextField(blank=True, default="")

    class Meta:
        db_table = "vg_ingresos_extra"
        verbose_name = "Ingreso extra"
        verbose_name_plural = "Ingresos extra"
        ordering = ["-fecha_creacion"]

    def __str__(self):
        return f"{self.get_tipo_display()} ${self.monto} — {self.metodo_pago}"


class VGCorreccionMetodoPago(VGAuditoria):
    """
    Auditoría de cada corrección de cuenta (metodo_pago) hecha desde el cuadre
    de caja — cuando la cajera cobró con la cuenta equivocada y hay que
    "mover" el dinero a la correcta (ver reporte_cuadre_caja_view, acción
    'cambiar_metodo_pago'). El motivo es obligatorio a propósito: es lo que
    deja registrado un rastro auditable de por qué se movió cada plata entre
    cuentas, en vez de solo el hecho de que se movió. creado_por (de
    VGAuditoria) es quién hizo el cambio.
    """
    TIPOS = [
        ("pago", "Pago"),
        ("ingreso_extra", "Ingreso extra"),
    ]
    tipo = models.CharField(max_length=20, choices=TIPOS)
    registro_id = models.PositiveIntegerField(help_text="ID de la VGPago o VGIngresoExtra corregida.")
    metodo_anterior = models.ForeignKey(
        VGMetodoPago, on_delete=models.PROTECT, related_name="correcciones_desde",
    )
    metodo_nuevo = models.ForeignKey(
        VGMetodoPago, on_delete=models.PROTECT, related_name="correcciones_hacia",
    )
    motivo = models.CharField(max_length=255)

    class Meta:
        db_table = "vg_correcciones_metodo_pago"
        verbose_name = "Corrección de cuenta"
        verbose_name_plural = "Correcciones de cuenta"
        ordering = ["-fecha_creacion"]

    def __str__(self):
        return f"{self.get_tipo_display()} #{self.registro_id}: {self.metodo_anterior} → {self.metodo_nuevo}"


class VGTransferenciaCuenta(VGAuditoria):
    """
    Movimiento real de dinero entre dos cuentas/métodos de pago propios (ej.
    de la caja física en bolívares hacia una cuenta bancaria en dólares) —
    distinto de VGCorreccionMetodoPago, que solo reclasifica a qué cuenta
    quedó atado un cobro/ingreso ya existente sin mover dinero de verdad.

    monto_origen/monto_destino quedan cada uno en la moneda de su propia
    cuenta (nunca se asume conversión automática): si origen y destino
    comparten moneda, deben ser iguales; si no, el usuario escribe ambos a
    mano (o monto_destino se deriva de `tasa_cambio`, ver
    contabilidad_views.transferencias_cuentas_view) para que cuadre céntimo a
    céntimo con lo que de verdad cayó en el banco, sin depender de la tasa
    BCV automática.

    monto_usd es el equivalente ya normalizado a dólares (igual a
    monto_origen si la cuenta origen es USD, o monto_origen/tasa_cambio si es
    VES) — se guarda aparte para no tener que rehacer esa cuenta cada vez que
    disponibilidad_por_cuenta (reportes.py) arma el saldo general en dólares.
    """
    fecha = models.DateField(help_text="Fecha contable del movimiento (igual que el resto de reportes).")
    cuenta_origen = models.ForeignKey(
        VGMetodoPago, on_delete=models.PROTECT, related_name="transferencias_salientes",
    )
    cuenta_destino = models.ForeignKey(
        VGMetodoPago, on_delete=models.PROTECT, related_name="transferencias_entrantes",
    )
    moneda_origen = models.CharField(max_length=3, choices=VGMetodoPago.MONEDAS)
    moneda_destino = models.CharField(max_length=3, choices=VGMetodoPago.MONEDAS)
    monto_origen = models.DecimalField(max_digits=14, decimal_places=2, validators=[MinValueValidator(Decimal('0.01'))])
    monto_destino = models.DecimalField(max_digits=14, decimal_places=2, validators=[MinValueValidator(Decimal('0.01'))])
    tasa_cambio = models.DecimalField(
        max_digits=12, decimal_places=4, null=True, blank=True,
        help_text="Tasa acordada a mano por el usuario para el cruce de monedas — nunca la BCV automática.",
    )
    monto_usd = models.DecimalField(max_digits=14, decimal_places=2)
    referencia = models.CharField(max_length=100, blank=True, default='')
    concepto = models.CharField(max_length=255)

    class Meta:
        db_table = "vg_transferencias_cuentas"
        ordering = ["-fecha", "-id"]
        verbose_name = "Transferencia entre cuentas"
        verbose_name_plural = "Transferencias entre cuentas"

    def __str__(self):
        return f"Transferencia #{self.pk}: {self.cuenta_origen} → {self.cuenta_destino} ({self.fecha})"


# ---------------------------------------------------------------------------
# Cuadre de caja diario
# ---------------------------------------------------------------------------
class VGConsignacionCaja(VGAuditoria):
    """
    Entrega parcial de efectivo durante el turno (ej. cuando la caja acumula
    mucho dinero y se deposita/entrega antes del cierre). Puede haber varias
    en un mismo día; creado_por (de VGAuditoria) registra quién la hizo.
    """
    fecha = models.DateField()
    monto = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)])
    notas = models.TextField(blank=True)

    class Meta:
        db_table = "vg_consignaciones_caja"
        verbose_name = "Consignación de caja"
        verbose_name_plural = "Consignaciones de caja"
        ordering = ["fecha", "fecha_creacion"]

    def __str__(self):
        return f"Consignación {self.monto} — {self.fecha}"


class VGCierreCaja(VGAuditoria):
    """
    Cierre único al final del día, lo hace la última persona del turno.
    efectivo_esperado es el snapshot de lo cobrado en efectivo ese día (vía
    VGPago; los demás métodos —tarjeta, transferencia, binance, zelle...— no
    pasan por la caja física y solo se muestran como referencia en el
    reporte, no entran en este cuadre); total_consignado es la suma de las
    VGConsignacionCaja del día; efectivo_contado_final es lo que la persona
    contó físicamente en caja al momento de cerrar.
    """
    fecha = models.DateField(unique=True)
    efectivo_esperado = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    total_consignado = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    efectivo_contado_final = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    diferencia = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    notas = models.TextField(blank=True)
    # Los cierres anteriores a los lotes POS contaban el efectivo fisico a mano
    # (conteo_efectivo_realizado=True, el default, para esas filas). El cierre
    # nuevo ya NO pide ese conteo: guarda efectivo_contado_final = esperado −
    # consignado y diferencia = 0, y deja esta marca en False para que ninguna
    # pantalla presente ese "contado" como si alguien lo hubiera contado.
    conteo_efectivo_realizado = models.BooleanField(default=True)
    # Snapshot INMUTABLE (USD) de lo que quedaba por acreditar de los lotes POS
    # (abiertos/cerrados) al momento de cerrar la caja de `fecha`.
    pos_por_acreditar_usd = models.DecimalField(max_digits=14, decimal_places=6, default=0)

    class Meta:
        db_table = "vg_cierres_caja"
        verbose_name = "Cierre de caja"
        verbose_name_plural = "Cierres de caja"
        ordering = ["-fecha"]

    def __str__(self):
        return f"Cierre de caja — {self.fecha}"


# ---------------------------------------------------------------------------
# Cierre de turno por cajera
# ---------------------------------------------------------------------------
class VGConfiguracionCierreTurno(VGAuditoria):
    """
    Configuración global del cierre de turno (fila única, mismo criterio que
    VGConfiguracionCosteo.obtener_config()).

    fecha_activacion es el DÍA desde el que cuentan las transacciones como
    "pendientes de cierre" (desde las 00:00 locales de ese día). Mientras sea
    None el cierre de turno está inactivo: no hay pendientes y nada bloquea el
    cierre diario. Así, desplegar la función no hace aparecer de golpe todo el
    histórico por cerrar.

    umbral_tardio_horas: un cierre del propio titular cuya transacción
    pendiente más vieja tenga MÁS horas que esto se registra como 'tardio'.
    """
    umbral_tardio_horas = models.PositiveIntegerField(
        default=20, validators=[MinValueValidator(1)],
        help_text="Horas desde la transacción pendiente más vieja a partir de las cuales el cierre propio se marca como tardío.",
    )
    fecha_activacion = models.DateField(
        null=True, blank=True,
        help_text="Día desde el que cuentan las transacciones pendientes de cierre. Vacío = cierre de turno inactivo.",
    )

    class Meta:
        db_table = "vg_configuracion_cierre_turno"
        verbose_name = "Configuración de cierre de turno"
        verbose_name_plural = "Configuración de cierre de turno"

    def __str__(self):
        if self.fecha_activacion:
            return f"Cierre de turno activo desde {self.fecha_activacion} (umbral {self.umbral_tardio_horas} h)"
        return "Cierre de turno inactivo"

    @property
    def activo(self):
        return self.fecha_activacion is not None

    @classmethod
    def obtener_config(cls):
        config = cls.objects.first()
        if config is None:
            config = cls.objects.create()
        return config


class VGCierreTurno(VGAuditoria):
    """
    Acta del cierre de turno de UN titular (quien cobró las transacciones): la
    lista de todo lo que cobró (VGPago que no es de punto de venta + propinas /
    pagos extra) desde su último cierre, con cada transacción confirmada
    ("llegó") o marcada "no llegó" por quien cierra.

    titular != cerrado_por cuando otra persona cierra por él (tipo
    'por_tercero'): las transacciones siguen siendo del titular — conservan su
    creado_por — y el acta deja los dos nombres y roles. Cualquier usuario que
    pueda cobrar (cajera, administrador, contador, dueño) puede ser titular o
    cerrar por otro, con la misma lógica.

    Los nombres/roles se copian al cerrar (snapshot) para que el acta impresa
    siga igual si después se renombra o elimina un usuario.
    """
    TIPOS = [
        ("normal", "Normal"),
        ("tardio", "Tardío"),
        ("por_tercero", "Cerrado por otra persona"),
    ]
    numero = models.PositiveIntegerField(unique=True, help_text="Correlativo de la serie 'CIERRE_TURNO'.")
    tipo = models.CharField(max_length=12, choices=TIPOS)
    titular = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="cierres_turno_titular",
    )
    titular_nombre = models.CharField(max_length=150)
    titular_rol = models.CharField(max_length=50, blank=True)
    cerrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="cierres_turno_cerrados",
    )
    cerrado_por_nombre = models.CharField(max_length=150)
    cerrado_por_rol = models.CharField(max_length=50, blank=True)
    fecha_cierre = models.DateTimeField()
    desde = models.DateTimeField(null=True, blank=True, help_text="Hora de la primera transacción incluida.")
    hasta = models.DateTimeField(null=True, blank=True, help_text="Hora de la última transacción incluida.")
    novedad = models.TextField(blank=True)
    total_lineas = models.PositiveIntegerField(default=0)
    total_confirmadas = models.PositiveIntegerField(default=0)
    total_no_llegaron = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "vg_cierres_turno"
        verbose_name = "Cierre de turno"
        verbose_name_plural = "Cierres de turno"
        ordering = ["-numero"]

    @property
    def codigo(self):
        return f"CT-{self.numero:06d}"

    def __str__(self):
        return f"Cierre de turno #{self.numero} — {self.titular_nombre} ({self.get_tipo_display()})"


class VGCierreTurnoLinea(models.Model):
    """
    Copia congelada de una transacción en el momento del cierre. Lo que la
    cajera firmó no cambia aunque después se anule el pago o se mueva de
    cuenta: eso se detecta comparando contra el original (origen/origen_id),
    nunca reescribiendo esta fila.
    """
    ORIGENES = [
        ("pago", "Pago"),
        ("ingreso_extra", "Propina / pago extra"),
    ]
    ESTADOS = [
        ("confirmada", "Llegó"),
        ("no_llego", "No llegó"),
    ]
    cierre = models.ForeignKey(VGCierreTurno, on_delete=models.CASCADE, related_name="lineas")
    origen = models.CharField(max_length=15, choices=ORIGENES)
    origen_id = models.PositiveIntegerField()
    fecha_transaccion = models.DateTimeField()
    concepto = models.CharField(max_length=255)
    documento = models.CharField(max_length=80, blank=True)
    cliente = models.CharField(max_length=300, blank=True)
    numero_cobro = models.PositiveIntegerField(null=True, blank=True)
    saldo_posterior = models.DecimalField(max_digits=14, decimal_places=6, null=True, blank=True)
    referencia = models.CharField(max_length=100, blank=True)
    metodo_pago = models.ForeignKey(VGMetodoPago, on_delete=models.PROTECT, related_name="lineas_cierre_turno")
    metodo_pago_nombre = models.CharField(max_length=50)
    moneda = models.CharField(max_length=3, choices=VGMetodoPago.MONEDAS)
    es_efectivo = models.BooleanField(default=False)
    monto_usd = models.DecimalField(max_digits=14, decimal_places=6)
    monto_bs = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    tasa_cambio_referencia = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    estado = models.CharField(max_length=10, choices=ESTADOS)
    nota = models.TextField(blank=True)

    class Meta:
        db_table = "vg_cierres_turno_lineas"
        verbose_name = "Línea de cierre de turno"
        verbose_name_plural = "Líneas de cierre de turno"
        ordering = ["fecha_transaccion", "id"]
        constraints = [
            models.UniqueConstraint(fields=["origen", "origen_id"], name="una_linea_de_cierre_por_transaccion"),
        ]

    def __str__(self):
        return f"{self.get_origen_display()} #{self.origen_id} — {self.get_estado_display()}"


class VGConciliacionBancaria(VGAuditoria):
    """
    Conciliación bancaria por cuenta/banco: compara lo que el sistema calcula
    que debería haber en cada cuenta (ver disponibilidad_por_cuenta en
    reportes.py) contra el saldo real que muestra el estado de cuenta o la
    app del banco en `fecha`. Es el equivalente de VGCierreCaja pero para las
    cuentas que sí caen en un banco real (Pago Móvil, Punto de Venta,
    Binance, Zelle...) — VGCierreCaja solo cuadra el efectivo físico.

    banco_nombre identifica la cuenta con el mismo criterio que ya usa
    disponibilidad_por_cuenta para agrupar (VGMetodoPago.cuenta_bancaria
    cuando varios métodos comparten un banco real, o el nombre del método
    cuando va solo) — no es una FK a VGMetodoPago porque un banco agrupado
    no corresponde a un único método.

    saldo_sistema queda congelado al momento de conciliar (no se recalcula
    después): si una corrección posterior modifica el histórico, esta fila
    sigue reflejando lo que el sistema decía CUANDO se concilió, igual que
    VGCierreCaja.efectivo_esperado. moneda/tasa_cambio_referencia dejan
    registrado en qué moneda escribió saldo_banco quien concilió y con qué
    tasa BCV se convirtió a USD (si la cuenta es en bolívares), para poder
    reconstruir despues el monto en bolívares exacto que se contó, sin
    importar que el BCV cambie más adelante — mismo criterio que
    VGIngresoExtra.monto.

    diferencia = saldo_banco − saldo_sistema, ya en USD: positiva si el banco
    tiene MÁS de lo que el sistema esperaba (ej. un ingreso no registrado),
    negativa si tiene MENOS (ej. una comisión del banco no descontada, o un
    pago que el sistema registró pero nunca llegó a acreditarse). Mismo signo
    que VGCierreCaja.diferencia (lo real menos lo esperado).
    """
    fecha = models.DateField()
    banco_nombre = models.CharField(max_length=80)
    moneda = models.CharField(max_length=3, choices=VGMetodoPago.MONEDAS)
    saldo_sistema = models.DecimalField(max_digits=14, decimal_places=6)
    saldo_banco = models.DecimalField(max_digits=14, decimal_places=6)
    tasa_cambio_referencia = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    diferencia = models.DecimalField(max_digits=14, decimal_places=6)
    notas = models.TextField(blank=True)

    class Meta:
        db_table = "vg_conciliaciones_bancarias"
        verbose_name = "Conciliación bancaria"
        verbose_name_plural = "Conciliaciones bancarias"
        ordering = ["-fecha", "banco_nombre"]
        constraints = [
            models.UniqueConstraint(fields=["fecha", "banco_nombre"], name="uniq_conciliacion_fecha_banco"),
        ]

    def __str__(self):
        return f"Conciliación {self.banco_nombre} — {self.fecha}"


# ---------------------------------------------------------------------------
# Conciliación bancaria por movimiento (extracto del banco vs. registros del sistema)
# ---------------------------------------------------------------------------
class VGExtractoBancario(VGAuditoria):
    """
    Un archivo de movimientos del banco (el Excel que se exporta de la banca en linea)
    cargado al sistema para conciliar una cuenta. Puede cubrir un dia, un rango o un mes:
    los archivos pueden solaparse (subir el dia 1 y luego todo el mes) porque cada linea
    se identifica por su huella (ver VGMovimientoBancario.huella) y las repetidas se omiten.

    cuenta_bancaria identifica la cuenta con el mismo criterio que VGConciliacionBancaria.
    banco_nombre: VGMetodoPago.cuenta_bancaria (sin espacios sobrantes).
    saltos_saldo cuenta cuantas veces la columna Saldo del archivo no encadena con la fila
    anterior: una pista de que pueden faltar movimientos en el archivo.
    """
    cuenta_bancaria = models.CharField(max_length=80)
    nombre_archivo = models.CharField(max_length=255, blank=True)
    huella_archivo = models.CharField(max_length=64, blank=True)
    fecha_desde = models.DateField(null=True, blank=True)
    fecha_hasta = models.DateField(null=True, blank=True)
    movimientos_leidos = models.PositiveIntegerField(default=0)
    movimientos_nuevos = models.PositiveIntegerField(default=0)
    duplicados_omitidos = models.PositiveIntegerField(default=0)
    omitidos_dia_cerrado = models.PositiveIntegerField(default=0)
    saltos_saldo = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "vg_extractos_bancarios"
        verbose_name = "Extracto bancario"
        verbose_name_plural = "Extractos bancarios"
        ordering = ["-fecha_creacion"]

    def __str__(self):
        return f"Extracto {self.cuenta_bancaria} — {self.nombre_archivo}"


class VGMovimientoBancario(VGAuditoria):
    """
    Una linea del extracto del banco. `monto` se guarda siempre positivo, en la moneda de la
    cuenta (hoy solo bolivares); el sentido lo da `tipo`. `clase` es lo que el sistema entiende
    de la descripcion (pago movil recibido, comision, POS...) y decide contra que registros se
    compara (ver conciliacion_bancaria.py).

    estado: pendiente (aun no se concilio), conciliado (tiene un vinculo confirmado), por_revisar
    (el sistema sugiere un registro y falta que alguien lo confirme), sin_coincidencia, ignorado
    (alguien decidio que no necesita registro en el sistema, con motivo).
    """
    TIPOS = [("debito", "Débito"), ("credito", "Crédito")]
    ESTADOS = [
        ("pendiente", "Pendiente"),
        ("conciliado", "Conciliado"),
        ("por_revisar", "Por revisar"),
        ("sin_coincidencia", "Sin coincidencia"),
        ("ignorado", "Ignorado"),
    ]
    CLASES = [
        ("pago_movil_recibido", "Pago móvil recibido"),
        ("transferencia_recibida", "Transferencia recibida"),
        ("pos", "Punto de venta"),
        ("comision", "Comisión"),
        ("pago_movil_enviado", "Pago móvil enviado"),
        ("transferencia_enviada", "Transferencia enviada"),
        ("compra_tarjeta", "Compra con tarjeta"),
        ("otro_credito", "Otro crédito"),
        ("otro_debito", "Otro débito"),
    ]
    extracto = models.ForeignKey(VGExtractoBancario, on_delete=models.CASCADE, related_name="movimientos")
    cuenta_bancaria = models.CharField(max_length=80)
    fecha = models.DateTimeField()
    referencia = models.CharField(max_length=40, blank=True)
    descripcion = models.CharField(max_length=255, blank=True)
    tipo = models.CharField(max_length=7, choices=TIPOS)
    monto = models.DecimalField(max_digits=16, decimal_places=2, validators=[MinValueValidator(0)])
    saldo = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    observacion = models.CharField(max_length=255, blank=True)
    clase = models.CharField(max_length=24, choices=CLASES)
    huella = models.CharField(max_length=40)
    estado = models.CharField(max_length=20, choices=ESTADOS, default="pendiente")
    motivo_ignorado = models.CharField(max_length=255, blank=True)

    class Meta:
        db_table = "vg_movimientos_bancarios"
        verbose_name = "Movimiento bancario"
        verbose_name_plural = "Movimientos bancarios"
        ordering = ["-fecha", "-id"]
        indexes = [models.Index(fields=["cuenta_bancaria", "fecha"], name="idx_movbanc_cuenta_fecha")]
        constraints = [
            models.UniqueConstraint(fields=["cuenta_bancaria", "huella"], name="uniq_movbanc_cuenta_huella"),
        ]

    def __str__(self):
        return f"{self.get_tipo_display()} {self.monto} — {self.descripcion}"


class VGConciliacionMovimiento(VGAuditoria):
    """
    Vinculo entre un movimiento del banco y un registro del sistema (un pago, un abono de gasto
    o de compra, una transferencia entre cuentas, un ingreso extra, un gasto de comision...).
    `origen_tipo` + `origen_id` apuntan al registro sin FK porque son varias tablas distintas.

    estado: sugerido (propuesta del sistema, falta confirmar), confirmado, rechazado (alguien dijo
    que NO es ese registro; no se vuelve a sugerir para ese movimiento).

    Un registro del sistema solo puede quedar confirmado contra UN movimiento, salvo los gastos
    de comision: ahi muchos movimientos de comision de un dia suman un solo gasto del dia
    (metodo "comision_dia").
    """
    ORIGENES = [
        ("pago", "Pago de cobro"),
        ("abono_gasto", "Abono de gasto"),
        ("abono_compra", "Abono de compra"),
        ("adelanto_compra", "Adelanto a proveedor"),
        ("reintegro_adelanto", "Reintegro de adelanto"),
        ("cuenta_manual", "Movimiento de cuenta por cobrar"),
        ("transferencia", "Transferencia entre cuentas"),
        ("ingreso_extra", "Ingreso extra"),
        ("gasto", "Gasto"),
        ("lote_pos", "Lote POS"),
    ]
    METODOS = [
        ("referencia", "Por referencia"),
        ("monto_fecha", "Por monto y fecha"),
        ("comision_dia", "Comisiones del día"),
        ("manual", "Manual"),
    ]
    ESTADOS = [("sugerido", "Sugerido"), ("confirmado", "Confirmado"), ("rechazado", "Rechazado")]
    movimiento = models.ForeignKey(VGMovimientoBancario, on_delete=models.CASCADE, related_name="vinculos")
    origen_tipo = models.CharField(max_length=20, choices=ORIGENES)
    origen_id = models.PositiveIntegerField()
    monto_sistema = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    diferencia = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    metodo = models.CharField(max_length=20, choices=METODOS)
    puntaje = models.PositiveSmallIntegerField(default=0)
    estado = models.CharField(max_length=12, choices=ESTADOS, default="sugerido")
    nota = models.CharField(max_length=255, blank=True)

    class Meta:
        db_table = "vg_conciliaciones_movimiento"
        verbose_name = "Vínculo de conciliación"
        verbose_name_plural = "Vínculos de conciliación"
        ordering = ["movimiento_id", "-puntaje"]
        constraints = [
            models.UniqueConstraint(
                fields=["movimiento", "origen_tipo", "origen_id"], name="uniq_vinculo_movimiento_origen",
            ),
            models.UniqueConstraint(
                fields=["origen_tipo", "origen_id"],
                condition=models.Q(estado="confirmado") & ~models.Q(metodo="comision_dia"),
                name="uniq_vinculo_origen_confirmado",
            ),
        ]

    def __str__(self):
        return f"Movimiento #{self.movimiento_id} ↔ {self.origen_tipo} #{self.origen_id} ({self.estado})"


class VGCierreConciliacion(VGAuditoria):
    """
    Cierre de la conciliacion de UN dia de UNA cuenta bancaria: la constancia de que alguien reviso
    ese dia contra el extracto del banco y todo quedo resuelto. Guarda una foto de los numeros del
    dia (movimientos, conciliados, creditos, debitos, saldo del banco...) para que al cerrar el mes se
    compare contra algo que ya no cambia.

    Un dia solo se cierra si no le quedan movimientos por revisar ni sin coincidencia. Una vez
    cerrado, sus movimientos no se pueden tocar ni se importan lineas nuevas de ese dia: para cambiar
    algo hay que reabrir el cierre (con motivo), y la reapertura queda registrada. Reabrir no borra
    nada: la fila queda con estado "reabierto" y el nuevo cierre es una fila nueva — asi el historial
    muestra quien cerro, quien reabrio y por que.

    saldo_final_banco es el saldo de la ultima linea del dia en el extracto; saldo_inicial_banco se
    deriva (final menos lo que se movio ese dia). Entre dos dias cerrados, el saldo inicial de uno debe
    ser el final del anterior: si no, falta algun movimiento entre ambos.
    """
    ESTADOS = [("vigente", "Vigente"), ("reabierto", "Reabierto")]
    cuenta_bancaria = models.CharField(max_length=80)
    fecha = models.DateField()
    estado = models.CharField(max_length=10, choices=ESTADOS, default="vigente")
    movimientos_total = models.PositiveIntegerField(default=0)
    conciliados = models.PositiveIntegerField(default=0)
    ignorados = models.PositiveIntegerField(default=0)
    pendientes_pos = models.PositiveIntegerField(default=0)
    creditos = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    debitos = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    saldo_inicial_banco = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    saldo_final_banco = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    saltos_saldo = models.PositiveIntegerField(default=0)
    registros_sin_banco = models.PositiveIntegerField(default=0)
    pos_banco = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    pos_sistema = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    nota = models.CharField(max_length=255, blank=True)
    reabierto_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="cierres_conciliacion_reabiertos",
    )
    fecha_reapertura = models.DateTimeField(null=True, blank=True)
    motivo_reapertura = models.CharField(max_length=255, blank=True)

    class Meta:
        db_table = "vg_cierres_conciliacion"
        verbose_name = "Cierre de conciliación"
        verbose_name_plural = "Cierres de conciliación"
        ordering = ["-fecha", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["cuenta_bancaria", "fecha"], condition=models.Q(estado="vigente"),
                name="uniq_cierre_conciliacion_vigente",
            ),
        ]

    def __str__(self):
        return f"Cierre {self.cuenta_bancaria} — {self.fecha} ({self.get_estado_display()})"


# ---------------------------------------------------------------------------
# Lotes de Punto de Venta (POS)
# ---------------------------------------------------------------------------
class VGLotePOS(VGAuditoria):
    """
    Lote de cobros por punto de venta (debito/credito) de UN metodo de pago
    es_punto_venta — el "cierre de lote" de la maquina fisica. El dinero de un
    cobro POS no esta disponible el dia de la venta: queda "por acreditar" hasta
    que el personal revisa el punto/banco y, si el lote cayo, toca Acreditar.

    Ciclo de vida: abierto (recibe cada cobro POS automaticamente; hay UNO por
    metodo, ver la constraint) → cerrado (la cajera lo cierra, o se autoclausura
    al cerrar la caja) → acreditado (un clic: el monto del lote suma al saldo de
    la cuenta con fecha_abono_real = hoy). 'anulado' = descartado con motivo.
    Un acreditado por error se revierte a 'cerrado' (revertir_acreditacion).

    Se acredita el monto que el sistema registro, tal cual (bruto, en USD y en Bs
    con la tasa congelada de cada cobro): no hay porcentajes, retenciones ni
    estimaciones de fecha. La cuenta transitoria "POS por cobrar" NO es una tabla:
    es el saldo calculado de los lotes abierto/cerrado. Motor de partida doble:
    diferido (FASE 7).
    """
    ESTADOS = [
        ("abierto", "Abierto"),
        ("cerrado", "Cerrado"),
        ("acreditado", "Acreditado"),
        ("anulado", "Anulado"),
    ]
    numero = models.PositiveIntegerField(unique=True, help_text="Correlativo de la serie 'LOTE_POS'.")
    metodo_pago = models.ForeignKey(VGMetodoPago, on_delete=models.PROTECT, related_name="lotes_pos")
    cuenta_bancaria = models.CharField(max_length=80, blank=True, help_text="Snapshot de VGMetodoPago.cuenta_bancaria al abrir el lote.")
    fecha_operacion = models.DateField(help_text="Dia (local) del primer cobro del lote.")
    fecha_cierre = models.DateTimeField(null=True, blank=True)
    estado = models.CharField(max_length=12, choices=ESTADOS, default="abierto")
    notas = models.TextField(blank=True)
    cerrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="lotes_pos_cerrados",
    )
    acreditado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="lotes_pos_acreditados",
    )
    moneda = models.CharField(max_length=3, choices=VGMetodoPago.MONEDAS, default="VES")
    monto_bruto_usd = models.DecimalField(max_digits=14, decimal_places=6, default=0)
    monto_bruto_sistema_bs = models.DecimalField(
        max_digits=18, decimal_places=2, default=0,
        help_text="Suma en Bs de los cobros del lote, cada uno a su tasa congelada.",
    )
    fecha_abono_real = models.DateField(null=True, blank=True, help_text="Dia en que se acredito (sumo al saldo de la cuenta).")
    fecha_acreditacion = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "vg_lotes_pos"
        verbose_name = "Lote POS"
        verbose_name_plural = "Lotes POS"
        ordering = ["-numero"]
        constraints = [
            models.UniqueConstraint(
                fields=["metodo_pago"], condition=models.Q(estado="abierto"),
                name="un_lote_abierto_por_metodo",
            ),
        ]

    def __str__(self):
        return f"Lote POS #{self.numero} — {self.metodo_pago} ({self.get_estado_display()})"


class VGTrasladoLotePOS(models.Model):
    """Registro permanente del movimiento original y los saldos de ambos lotes."""
    TIPOS = [('pago', 'Cobro'), ('propina', 'Propina'), ('pago_extra', 'Pago extra')]
    fecha = models.DateTimeField(auto_now_add=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    nombre_usuario = models.CharField(max_length=320)
    tipo = models.CharField(max_length=16, choices=TIPOS)
    registro_id = models.PositiveBigIntegerField()
    origen = models.ForeignKey(VGLotePOS, on_delete=models.PROTECT, related_name='traslados_salientes')
    destino = models.ForeignKey(VGLotePOS, on_delete=models.PROTECT, related_name='traslados_entrantes')
    monto_bs = models.DecimalField(max_digits=18, decimal_places=2)
    monto_usd = models.DecimalField(max_digits=14, decimal_places=6)
    origen_antes_bs = models.DecimalField(max_digits=18, decimal_places=2)
    origen_antes_usd = models.DecimalField(max_digits=14, decimal_places=6)
    origen_despues_bs = models.DecimalField(max_digits=18, decimal_places=2)
    origen_despues_usd = models.DecimalField(max_digits=14, decimal_places=6)
    destino_antes_bs = models.DecimalField(max_digits=18, decimal_places=2)
    destino_antes_usd = models.DecimalField(max_digits=14, decimal_places=6)
    destino_despues_bs = models.DecimalField(max_digits=18, decimal_places=2)
    destino_despues_usd = models.DecimalField(max_digits=14, decimal_places=6)
    motivo = models.TextField()

    class Meta:
        db_table = 'vg_traslados_lote_pos'
        ordering = ['-fecha', '-id']
        constraints = [
            models.CheckConstraint(condition=~models.Q(origen=models.F('destino')), name='traslado_lotes_distintos'),
        ]


# ---------------------------------------------------------------------------
# Liquidacion semanal de Cashea
# ---------------------------------------------------------------------------
class VGLiquidacionCashea(VGAuditoria):
    """
    Pago semanal de Cashea al restaurante: Cashea "compra" lo financiado de las
    ordenes de la semana y deposita el neto, EN BOLIVARES a la tasa del dia, en
    una cuenta registrada en el sistema.

    Cada cobro con un metodo es_cashea (VGPago, referencia = numero de orden de
    Cashea) queda por cobrar mientras tenga saldo. La liquidación cubre lo que
    queda después de descontar sus depósitos directos. Al
    registrarla (ver cashea_views.liquidaciones_cashea_view) se crean, en una
    sola transaccion:
      - una VGTransferenciaCuenta desde la cuenta Cashea (USD) hacia la cuenta
        destino (VES) por el neto depositado: baja "Por cobrar" y sube el banco,
      - un VGGasto 'Comisión Cashea' (categoria propia) pagado con la cuenta
        Cashea por la diferencia: servicios tecnologicos + IVA - retencion +
        descuento por adelanto - lo devuelto por cancelaciones.
    Asi la cuenta Cashea queda en cero para lo liquidado y la comision aparece
    como gasto aparte, nunca como una venta menor.

    monto_financiado_usd es el saldo de los cobros incluidos; ajuste_cancelaciones_usd
    es lo financiado de ordenes de semanas anteriores que se cancelaron (el
    reporte de Cashea lo descuenta de este pago). neto_usd = deposito_bs / tasa.
    """
    ESTADOS = [
        ("registrada", "Registrada"),
        ("anulada", "Anulada"),
    ]
    numero = models.PositiveIntegerField(unique=True, help_text="Correlativo de la serie 'CASHEA_LIQ'.")
    fecha_deposito = models.DateField(help_text="Dia en que Cashea deposito.")
    periodo_desde = models.DateField(null=True, blank=True)
    periodo_hasta = models.DateField(null=True, blank=True)
    cuenta_cashea = models.ForeignKey(VGMetodoPago, on_delete=models.PROTECT, related_name="liquidaciones_cashea_origen")
    cuenta_destino = models.ForeignKey(VGMetodoPago, on_delete=models.PROTECT, related_name="liquidaciones_cashea_destino")
    tasa_cambio = models.DecimalField(max_digits=12, decimal_places=4)
    deposito_bs = models.DecimalField(max_digits=18, decimal_places=2)
    monto_financiado_usd = models.DecimalField(max_digits=14, decimal_places=6)
    ajuste_cancelaciones_usd = models.DecimalField(max_digits=14, decimal_places=6, default=0)
    neto_usd = models.DecimalField(max_digits=14, decimal_places=6)
    comision_usd = models.DecimalField(max_digits=14, decimal_places=6)
    referencia = models.CharField(max_length=100, blank=True)
    notas = models.TextField(blank=True)
    estado = models.CharField(max_length=12, choices=ESTADOS, default="registrada")
    transferencia = models.ForeignKey(
        VGTransferenciaCuenta, on_delete=models.PROTECT, null=True, blank=True, related_name="liquidaciones_cashea",
    )
    gasto = models.ForeignKey(
        "sevens.VGGasto", on_delete=models.PROTECT, null=True, blank=True, related_name="liquidaciones_cashea",
    )

    class Meta:
        db_table = "vg_liquidaciones_cashea"
        verbose_name = "Liquidación de Cashea"
        verbose_name_plural = "Liquidaciones de Cashea"
        ordering = ["-fecha_deposito", "-numero"]

    @property
    def codigo(self):
        return f"CAS-{self.numero:06d}"

    def __str__(self):
        return f"Liquidación Cashea {self.codigo}"


class VGAbonoCashea(VGAuditoria):
    """Depósito de un cliente aplicado al financiamiento de una orden Cashea."""
    pago = models.ForeignKey('sevens.VGPago', on_delete=models.PROTECT, related_name='abonos_cashea')
    cuenta_destino = models.ForeignKey(VGMetodoPago, on_delete=models.PROTECT, related_name='abonos_cashea')
    transferencia = models.OneToOneField(
        VGTransferenciaCuenta, on_delete=models.PROTECT, null=True, blank=True, related_name='abono_cashea',
    )
    fecha_abono = models.DateField()
    referencia = models.CharField(max_length=100)
    monto_bs = models.DecimalField(max_digits=14, decimal_places=2)
    monto_usd = models.DecimalField(max_digits=14, decimal_places=6)
    motivo_anulacion = models.TextField(blank=True)

    class Meta:
        db_table = 'vg_abonos_cashea'
        ordering = ['-fecha_abono', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['cuenta_destino', 'fecha_abono', 'referencia'],
                condition=models.Q(transferencia__isnull=False),
                name='uniq_abono_cashea_deposito_vigente',
            ),
        ]


# ---------------------------------------------------------------------------
# Datos fiscales y numeración correlativa
# ---------------------------------------------------------------------------
class VGDatosFiscalesEmisor(models.Model):
    """
    Datos del negocio que se imprimen en el encabezado de cada factura
    (RIF, razón social, domicilio...). Se espera una sola fila en la tabla;
    la vista de administración se encarga de eso, el modelo no lo fuerza.
    """
    rif = models.CharField(max_length=20)
    razon_social = models.CharField(max_length=200)
    nombre_comercial = models.CharField(max_length=200, blank=True)
    domicilio_fiscal = models.CharField(max_length=255, blank=True)
    telefono = models.CharField(max_length=20, blank=True)
    porcentaje_iva_default = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("16.00"))

    class Meta:
        db_table = "vg_datos_fiscales_emisor"
        verbose_name = "Datos fiscales del emisor"
        verbose_name_plural = "Datos fiscales del emisor"

    def __str__(self):
        return self.razon_social


class VGCorrelativoFiscal(models.Model):
    """
    Contador atómico por serie (ej: "FACTURA", "CONTROL", "PREFACTURA").
    siguiente() usa select_for_update para que dos cobros simultáneos nunca
    generen el mismo número — y los números nunca se reutilizan, ni cuando
    se anula el documento que los consumió, tal como exige un correlativo
    fiscal.
    """
    serie = models.CharField(max_length=30, unique=True)
    ultimo_numero = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "vg_correlativos_fiscales"
        verbose_name = "Correlativo fiscal"
        verbose_name_plural = "Correlativos fiscales"

    def __str__(self):
        return f"{self.serie} — {self.ultimo_numero}"

    @classmethod
    def siguiente(cls, serie):
        with transaction.atomic():
            correlativo, _ = cls.objects.select_for_update().get_or_create(serie=serie)
            correlativo.ultimo_numero += 1
            correlativo.save(update_fields=["ultimo_numero"])
            return correlativo.ultimo_numero


# ---------------------------------------------------------------------------
# Documentos de venta — base reutilizable
# ---------------------------------------------------------------------------
class VGLineaVentaBase(models.Model):
    """
    Estructura común de una línea de venta (qué se vendió, a qué precio y
    cómo se desglosa el IVA). Abstracta a propósito: la heredan las líneas
    de pre-factura y factura hoy, y cualquier futuro documento de venta
    (ej. nota de crédito) mañana, sin duplicar campos ni lógica de cálculo.
    """
    descripcion = models.CharField(max_length=255)
    producto = models.ForeignKey(
        "sevens.VGProducto", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="%(class)s_lineas",
        help_text="Producto del menú de origen, cuando la línea viene de un pedido del restaurante.",
    )
    cantidad = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("1"))
    precio_unitario = models.DecimalField(max_digits=12, decimal_places=4)
    porcentaje_iva = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("16.00"))
    base_imponible = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    monto_iva = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    class Meta:
        abstract = True

    def calcular_montos(self):
        """
        precio_unitario ya es el precio final de venta (el mismo que se cobra en la
        nota de entrega) — el IVA viene incluido, no se suma aparte. Por eso
        `subtotal` (lo que paga el cliente) sale directo de cantidad × precio, y
        base_imponible/monto_iva son ese mismo monto DESGLOSADO, nunca un cargo
        adicional. Así una factura y una nota de entrega del mismo pedido siempre
        dan el mismo total; monto_iva se calcula como resto (subtotal - base) para
        que la suma cuadre exacto centavo a centavo pese al redondeo.
        """
        self.subtotal = (self.cantidad * self.precio_unitario).quantize(Decimal("0.01"))
        divisor = Decimal("1") + (self.porcentaje_iva / Decimal("100"))
        self.base_imponible = (self.subtotal / divisor).quantize(Decimal("0.01")) if divisor > 0 else self.subtotal
        self.monto_iva = self.subtotal - self.base_imponible


# ---------------------------------------------------------------------------
# Pre-factura — vista previa de cuenta, sin efecto fiscal ni contable
# ---------------------------------------------------------------------------
class VGPreFactura(VGAuditoria):
    """
    Lo que se le muestra al cliente que pide ver la cuenta antes de pagar.
    No consume numeración fiscal ni genera deuda: es solo un snapshot
    imprimible. Si el cliente acepta, se convierte en una VGFactura real
    (ver VGFactura.pre_factura).
    """
    ESTADOS = [
        ("vigente", "Vigente"),
        ("convertida", "Convertida en factura"),
        ("anulada", "Anulada"),
    ]
    numero = models.PositiveIntegerField(unique=True)
    cliente = models.ForeignKey(
        "sevens.VGCliente", on_delete=models.SET_NULL, null=True, blank=True, related_name="prefacturas",
    )
    pedidos = models.ManyToManyField("sevens.VGPedido", blank=True, related_name="prefacturas")
    fecha_emision = models.DateTimeField(auto_now_add=True)
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_iva = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    moneda = models.CharField(
        max_length=3, choices=VGMetodoPago.MONEDAS, default="USD",
        help_text="Moneda en la que se muestra esta cuenta (tomada del método de pago elegido al generarla). Los montos siempre se calculan en USD por dentro; esto solo controla en qué moneda se despliega/imprime.",
    )
    tasa_cambio_referencia = models.DecimalField(max_digits=10, decimal_places=4, null=True, blank=True)
    tasa_fijada_en = models.DateTimeField(
        null=True, blank=True,
        help_text=(
            "Cuando se congelo la tasa de esta cuenta. Una pre-factura generada de nuevo para los mismos pedidos "
            "dentro de la ventana hereda tasa y hora de la anterior (reimprimir no estira la tasa vieja); la "
            "ventana de VENTANA_TASA_PREFACTURA_MIN cuenta desde aqui. Vacio = usa fecha_emision (ver tasa_cuenta.py)."
        ),
    )
    estado = models.CharField(max_length=20, choices=ESTADOS, default="vigente")
    notas = models.TextField(blank=True)

    class Meta:
        db_table = "vg_prefacturas"
        verbose_name = "Pre-factura"
        verbose_name_plural = "Pre-facturas"
        ordering = ["-fecha_emision"]

    def __str__(self):
        return f"Pre-factura PF-{self.numero:06d}"

    def recalcular_totales(self):
        lineas = list(self.lineas.all())
        self.subtotal = sum((linea.base_imponible for linea in lineas), Decimal("0"))
        self.total_iva = sum((linea.monto_iva for linea in lineas), Decimal("0"))
        self.total = self.subtotal + self.total_iva


class VGPreFacturaLinea(VGLineaVentaBase):
    prefactura = models.ForeignKey(VGPreFactura, on_delete=models.CASCADE, related_name="lineas")

    class Meta:
        db_table = "vg_prefactura_lineas"
        verbose_name = "Línea de pre-factura"
        verbose_name_plural = "Líneas de pre-factura"

    def __str__(self):
        return f"{self.prefactura} — {self.descripcion}"


# ---------------------------------------------------------------------------
# Factura — documento fiscal real
# ---------------------------------------------------------------------------
class VGFactura(VGAuditoria):
    """
    Documento de venta con numeración fiscal. No depende de VGPedido: puede
    nacer de uno o varios pedidos del restaurante (pedidos M2M) o quedar
    vacía de pedidos para futuros usos contables no ligados al restaurante
    (ver VGLineaVentaBase). numero_factura y numero_control se generan con
    VGCorrelativoFiscal.siguiente(...) al emitir, nunca se reutilizan.
    """
    ESTADOS = [
        ("pendiente_pago", "Pendiente de pago"),
        ("abonada_parcial", "Abonada parcialmente"),
        ("pagada", "Pagada"),
        ("anulada", "Anulada"),
    ]
    numero_factura = models.PositiveIntegerField(unique=True)
    numero_control = models.PositiveIntegerField(unique=True)
    cliente = models.ForeignKey("sevens.VGCliente", on_delete=models.PROTECT, related_name="facturas")
    pre_factura = models.ForeignKey(
        VGPreFactura, on_delete=models.SET_NULL, null=True, blank=True, related_name="facturas",
    )
    pedidos = models.ManyToManyField("sevens.VGPedido", blank=True, related_name="facturas")
    fecha_emision = models.DateTimeField(auto_now_add=True)
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_iva = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    descuento = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    # 6 decimales, no 2 (igual que VGPago.monto) — total/saldo_pendiente tienen
    # que poder guardar EXACTO lo que un abono en bolivares convierte a dolares
    # (ver nota_entrega_abono_view/factura_abono_view): con 2 decimales, restar
    # un abono redondeaba el saldo a centavos de dolar, lo que al reconvertir a
    # bolivares para mostrarlo dejaba un residuo de varios bolivares frente a
    # lo que el cliente de verdad pago (reportado 2026-09, ver aplicar_ajuste_parcial
    # en devoluciones_views.py, donde el problema se volvio visible por primera vez).
    total = models.DecimalField(max_digits=14, decimal_places=6, default=0)
    saldo_pendiente = models.DecimalField(max_digits=14, decimal_places=6, default=0)
    moneda = models.CharField(
        max_length=3, choices=VGMetodoPago.MONEDAS, default="USD",
        help_text="Moneda en la que se muestra esta factura (tomada del método de pago elegido al emitirla). Los montos siempre se calculan en USD por dentro; esto solo controla en qué moneda se despliega/imprime.",
    )
    tasa_cambio_referencia = models.DecimalField(max_digits=10, decimal_places=4, null=True, blank=True)
    estado = models.CharField(max_length=20, choices=ESTADOS, default="pendiente_pago")
    motivo_anulacion = models.CharField(max_length=255, blank=True)
    notas = models.TextField(blank=True)

    class Meta:
        db_table = "vg_facturas"
        verbose_name = "Factura"
        verbose_name_plural = "Facturas"
        ordering = ["-fecha_emision"]

    def __str__(self):
        return f"Factura {self.numero_factura:06d}"

    def recalcular_totales(self):
        lineas = list(self.lineas.all())
        self.subtotal = sum((linea.base_imponible for linea in lineas), Decimal("0"))
        self.total_iva = sum((linea.monto_iva for linea in lineas), Decimal("0"))
        self.total = self.subtotal + self.total_iva - self.descuento


class VGFacturaLinea(VGLineaVentaBase):
    factura = models.ForeignKey(VGFactura, on_delete=models.CASCADE, related_name="lineas")

    class Meta:
        db_table = "vg_factura_lineas"
        verbose_name = "Línea de factura"
        verbose_name_plural = "Líneas de factura"

    def __str__(self):
        return f"{self.factura} — {self.descripcion}"


# ---------------------------------------------------------------------------
# Cuentas por cobrar
# ---------------------------------------------------------------------------
class VGOrdenCobro(VGAuditoria):
    """
    La deuda viva de una factura: lo que la cajera debe perseguir hasta
    saldar. Se crea junto con la factura cuando queda saldo pendiente; los
    abonos son VGPago con factura=esta_factura (ver VGPago en
    restaurant.py) y cada uno debe descontar saldo_pendiente aquí y en la
    factura dentro de la misma transacción.
    """
    ESTADOS = [
        ("pendiente", "Pendiente"),
        ("parcial", "Abonada parcialmente"),
        ("saldada", "Saldada"),
        ("anulada", "Anulada"),
    ]
    factura = models.OneToOneField(VGFactura, on_delete=models.CASCADE, related_name="orden_cobro")
    # 6 decimales — mismo motivo que VGFactura.total/saldo_pendiente, ya que
    # esta orden siempre se mantiene en espejo con esos dos campos.
    monto_total = models.DecimalField(max_digits=14, decimal_places=6)
    saldo_pendiente = models.DecimalField(max_digits=14, decimal_places=6)
    estado = models.CharField(max_length=20, choices=ESTADOS, default="pendiente")
    fecha_limite = models.DateField(null=True, blank=True)
    responsable = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="ordenes_cobro",
    )
    notas = models.TextField(blank=True)

    class Meta:
        db_table = "vg_ordenes_cobro"
        verbose_name = "Orden de cobro"
        verbose_name_plural = "Órdenes de cobro"
        ordering = ["-fecha_creacion"]

    def __str__(self):
        return f"Orden de cobro — {self.factura}"


# ---------------------------------------------------------------------------
# Nota de entrega — recibo de venta sin efecto fiscal
# ---------------------------------------------------------------------------
class VGNotaEntrega(VGAuditoria):
    """
    Recibo de venta SIN efecto fiscal: lo que hoy se emite en el mostrador en
    vez de una factura mientras el SENIAT termina de homologar el sistema.
    A diferencia de VGFactura, no tiene numero_factura/numero_control — no
    consume VGCorrelativoFiscal, su "numero" es simplemente su id interno
    (ver codigo).

    Igual que una VGFactura, nace con saldo_pendiente = total y estado
    'pendiente_pago': el pedido ya queda 'pagado' (inventario descontado,
    cocina cerrada) al emitirla, pero el DINERO se cobra aparte, en uno o
    varios abonos (ver nota_entrega_abono_view en facturacion_views.py) —
    metodo_pago acá es solo el método declarado al emitir (define en qué
    moneda se imprime/muestra la nota), no implica que ya se cobró; cada
    abono registra su propio VGPago con su propio método.

    No duplica el detalle de cada pedido (platos, acompañantes, adicionales,
    notas, mesa) en líneas propias: guarda solo la relación a los VGPedido
    de origen, y el ticket — tanto el original como cualquier reimpresión —
    se reconstruye leyendo ese detalle en vivo desde ellos (ver
    imprimir_nota_entrega_caja en impresion_lpd.py), igual que ya hacía el
    recibo de caja de siempre.
    """
    ESTADOS = [
        ("pendiente_pago", "Pendiente de pago"),
        ("abonada_parcial", "Abonada parcialmente"),
        ("pagada", "Pagada"),
        ("anulada", "Anulada"),
    ]
    cliente = models.ForeignKey(
        "sevens.VGCliente", on_delete=models.PROTECT, null=True, blank=True, related_name="notas_entrega",
    )
    pedidos = models.ManyToManyField("sevens.VGPedido", related_name="notas_entrega")
    metodo_pago = models.ForeignKey(VGMetodoPago, on_delete=models.PROTECT, related_name="notas_entrega")
    fecha_emision = models.DateTimeField(auto_now_add=True)
    # 6 decimales — ver el mismo comentario en VGFactura.total/saldo_pendiente.
    total = models.DecimalField(max_digits=14, decimal_places=6, default=0)
    saldo_pendiente = models.DecimalField(max_digits=14, decimal_places=6, default=0)
    estado = models.CharField(max_length=20, choices=ESTADOS, default="pendiente_pago")
    moneda = models.CharField(max_length=3, choices=VGMetodoPago.MONEDAS, default="USD")
    tasa_cambio_referencia = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    referencia = models.CharField(max_length=100, blank=True)
    descuento_monto = models.DecimalField(
        max_digits=12, decimal_places=2, default=0,
        help_text="Descuento manual en dólares aplicado al cobrar (ej. cliente frecuente, cortesía). "
                   "0 = sin descuento, se cobra el total completo de los pedidos.",
    )
    descuento_motivo = models.CharField(
        max_length=255, blank=True,
        help_text="Por qué se aplicó el descuento — obligatorio si descuento_monto > 0, para auditoría.",
    )
    motivo_anulacion = models.CharField(
        max_length=255, blank=True,
        help_text="Por qué se anuló esta nota — se llena al revertirla (ver VGNotaCredito) o al anularla manualmente.",
    )

    class Meta:
        db_table = "vg_notas_entrega"
        verbose_name = "Nota de entrega"
        verbose_name_plural = "Notas de entrega"
        ordering = ["-fecha_emision"]

    @property
    def codigo(self):
        return f"{self.id:08d}"

    def __str__(self):
        return f"Nota de entrega {self.codigo}"


# ---------------------------------------------------------------------------
# Devoluciones — anulación de un documento ya cobrado y reapertura del pedido
# ---------------------------------------------------------------------------
class VGNotaCredito(VGAuditoria):
    """
    Reversión (total o parcial) de una VGNotaEntrega o VGFactura que YA fue
    cobrada total o parcialmente — ver tipo_resolucion para el detalle de
    cada caso, resuelto en revertir_y_reabrir_pedido en devoluciones_views.py:
      - 'reembolso'/'canje'/'credito_futuro' anulan el documento original al
        100% (nunca se reutiliza),
      - 'ajuste_parcial' NO anula nada: solo baja el total/saldo_pendiente
        del documento por `monto` — para cuando parte del pedido tuvo un
        problema (ej. medio pollo dañado) y se cobró de menos, pero el
        cliente ya se fue y no hay nada que reabrir ni reembolsar.
    numero se genera con VGCorrelativoFiscal.siguiente('NOTA_CREDITO'), igual
    que numero_factura/numero_control en VGFactura: nunca se reutiliza.
    """
    DOCUMENTO_TIPOS = [
        ("nota_entrega", "Nota de entrega"),
        ("factura", "Factura"),
    ]
    MOTIVOS = [
        ("calidad_plato", "Calidad del plato"),
        ("error_mesero", "Error de mesero / toma de pedido"),
        ("cliente_cambio", "Cliente cambió de opinión"),
        ("error_cobro", "Error en el cobro"),
        ("otro", "Otro"),
    ]
    # motivo responde "por qué se anuló"; tipo_resolucion responde "qué pasó con
    # el dinero" — son preguntas independientes. La anulación fiscal (esta
    # tabla) SIEMPRE se emite, pero solo 'reembolso' saca plata del banco/caja
    # de verdad (ver VGPago.anulado_por_nota_credito en revertir_y_reabrir_pedido):
    # si el cliente se lleva otro plato o un crédito, la plata nunca salió del
    # negocio y no debe descontarse del cuadre de caja.
    TIPOS_RESOLUCION = [
        ("reembolso", "Reembolso — se devuelve el dinero al cliente"),
        ("canje", "Canje — el cliente se lleva otro plato del mismo valor"),
        ("credito_futuro", "Crédito — queda a favor del cliente para una próxima compra"),
        ("ajuste_parcial", "Ajuste parcial — se baja el monto del documento sin anularlo"),
        ("canje_item", "Canje de un ítem — solo se cambia un plato, el resto de la nota sigue igual"),
    ]

    numero = models.PositiveIntegerField(unique=True)
    documento_tipo = models.CharField(max_length=15, choices=DOCUMENTO_TIPOS)
    nota_entrega = models.ForeignKey(
        VGNotaEntrega, on_delete=models.PROTECT, null=True, blank=True, related_name="notas_credito",
    )
    factura = models.ForeignKey(
        "sevens.VGFactura", on_delete=models.PROTECT, null=True, blank=True, related_name="notas_credito",
    )
    # 6 decimales — mismo motivo que VGNotaEntrega/VGFactura.total: este monto
    # sale de restar un pago exacto (VGPago.monto, 6 decimales) del total, y
    # necesita la misma precision para no perder fracciones de centavo al
    # reconvertir a bolivares.
    monto = models.DecimalField(max_digits=14, decimal_places=6)
    moneda = models.CharField(max_length=3, choices=VGMetodoPago.MONEDAS)
    motivo = models.CharField(max_length=20, choices=MOTIVOS)
    motivo_detalle = models.TextField(
        blank=True, help_text="Explicación libre de la cajera/mesero sobre lo ocurrido.",
    )
    tipo_resolucion = models.CharField(
        max_length=20, choices=TIPOS_RESOLUCION,
        help_text="Qué pasa con el dinero — determina si se descuenta o no del banco/caja (ver docstring de la clase).",
    )
    autorizado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="notas_credito_autorizadas",
        help_text="Gerente/Supervisor que re-autenticó la anulación (segundo factor, vía usuario y contraseña).",
    )
    numero_control_referenciado = models.CharField(
        max_length=50, blank=True,
        help_text="numero_control de la VGFactura original, o el código de la VGNotaEntrega original.",
    )
    detalle_pedido_origen = models.ForeignKey(
        "sevens.VGDetallePedido", on_delete=models.SET_NULL, null=True, blank=True, related_name="notas_credito",
        help_text="Solo para tipo_resolucion='canje_item': la línea puntual del pedido original que se cambió — el resto de la nota/pedido no se toca.",
    )
    pedido_nuevo = models.ForeignKey(
        "sevens.VGPedido", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
        help_text="Primer pedido reabierto en Cobro por esta devolución (ver VGPedido.nota_credito_origen para todos).",
    )
    fecha_emision = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "vg_notas_credito"
        verbose_name = "Nota de crédito"
        verbose_name_plural = "Notas de crédito"
        ordering = ["-fecha_emision"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(documento_tipo="nota_entrega", nota_entrega__isnull=False, factura__isnull=True)
                    | models.Q(documento_tipo="factura", factura__isnull=False, nota_entrega__isnull=True)
                ),
                name="nota_credito_un_solo_documento_origen",
            ),
        ]

    @property
    def codigo(self):
        return f"NC-{self.numero:06d}"

    @property
    def documento_original(self):
        return self.nota_entrega if self.documento_tipo == "nota_entrega" else self.factura

    def __str__(self):
        return f"Nota de crédito {self.codigo}"


class VGMerma(models.Model):
    """
    Plato devuelto que NO vuelve al inventario de insumos: cuando se cobró
    el pedido original, sus ingredientes ya se descontaron de stock (ver
    VGMovimientoInventario en pedidos_cobro_view) — reingresarlos sería
    reingresar comida ya preparada/potencialmente dañada. Esta tabla solo
    deja constancia de qué se botó y por qué, para el reporte de mermas.
    """
    MOTIVOS = [
        ("devolucion_cliente", "Devolución del cliente"),
        ("dano_calidad", "Daño / calidad"),
        ("otro", "Otro"),
    ]
    nota_credito = models.ForeignKey(VGNotaCredito, on_delete=models.CASCADE, related_name="mermas")
    producto = models.ForeignKey("sevens.VGProducto", on_delete=models.PROTECT, related_name="mermas")
    cantidad = models.PositiveSmallIntegerField()
    motivo = models.CharField(max_length=20, choices=MOTIVOS, default="devolucion_cliente")
    registrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
    )
    fecha_registro = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "vg_mermas"
        verbose_name = "Merma"
        verbose_name_plural = "Mermas"
        ordering = ["-fecha_registro"]

    def __str__(self):
        return f"Merma — {self.producto} x {self.cantidad}"


class VGCreditoCliente(VGAuditoria):
    """
    Saldo a favor de un cliente generado por una VGNotaCredito con
    tipo_resolucion='credito_futuro': el dinero de la venta original NO se
    devuelve ni se descuenta del banco/caja (nunca salió del negocio), pero
    tampoco se aplica a nada todavía — queda aquí, disponible para descontarse
    de una futura nota de entrega/factura de ese mismo cliente.

    OneToOne con VGNotaCredito porque cada devolución de este tipo genera
    exactamente un crédito. saldo_disponible arranca igual a monto y baja a
    medida que se consume (la vista que aplique el crédito en un cobro futuro
    es el siguiente paso — todavía no existe, este modelo solo lleva el
    saldo para que no se pierda el rastro de que existe).
    """
    ESTADOS = [
        ("vigente", "Vigente"),
        ("usado", "Usado por completo"),
        ("vencido", "Vencido"),
    ]
    nota_credito = models.OneToOneField(VGNotaCredito, on_delete=models.PROTECT, related_name="credito_generado")
    cliente = models.ForeignKey("sevens.VGCliente", on_delete=models.PROTECT, related_name="creditos")
    # 6 decimales — mismo motivo que VGNotaCredito.monto, del que sale este valor.
    monto = models.DecimalField(max_digits=14, decimal_places=6)
    saldo_disponible = models.DecimalField(max_digits=14, decimal_places=6)
    moneda = models.CharField(max_length=3, choices=VGMetodoPago.MONEDAS)
    estado = models.CharField(max_length=20, choices=ESTADOS, default="vigente")
    notas = models.TextField(blank=True)

    class Meta:
        db_table = "vg_creditos_cliente"
        verbose_name = "Crédito de cliente"
        verbose_name_plural = "Créditos de cliente"
        ordering = ["-fecha_creacion"]

    def __str__(self):
        return f"Crédito {self.cliente} — ${self.saldo_disponible}"


# ---------------------------------------------------------------------------
# Gastos operativos (alquiler, servicios, nomina, mantenimiento...)
# ---------------------------------------------------------------------------
class VGCategoriaGasto(VGAuditoria):
    """
    Clasificacion de gastos operativos (Alquiler, Servicios, Nomina...),
    configurable por el analista igual que VGMetodoPago. Desactivarla
    (activo=False) la quita del selector al registrar un gasto nuevo sin
    borrar el historico de VGGasto que ya la uso (categoria usa PROTECT).
    """
    nombre = models.CharField(max_length=80, unique=True)
    activo = models.BooleanField(default=True)

    class Meta:
        db_table = "vg_categorias_gasto"
        verbose_name = "Categoría de gasto"
        verbose_name_plural = "Categorías de gasto"
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre


class VGGasto(VGAuditoria):
    """
    Un gasto operativo del negocio (alquiler, luz, nomina...) — no pasa por
    inventario, a diferencia de VGCompra. Arranca con saldo_pendiente=monto
    y estado_pago='pendiente'; si se registra como ya pagado, el mismo flujo
    de alta le crea de una vez su VGAbonoGasto por el monto completo (ver
    gastos_views._registrar_abono_gasto). Un gasto pagado en efectivo se
    descuenta del efectivo esperado del cuadre de caja del dia
    (reportes.efectivo_esperado_dia).

    monto usa 6 decimales (no 2), igual que VGPago.monto — un gasto se puede
    cargar en bolivares (ver gastos_views.admin_gastos_view), y con la tasa
    BCV actual (por encima de Bs 800/$) redondear a centavos de dolar perdia
    varios bolivares al reconvertir para mostrarlo (un gasto de Bs 20.000 se
    guardaba como $24.58 y, al reconvertir, salia Bs 20.001,63 en vez de
    Bs 20.000,00 exactos — reportado 2026-09). Con 6 decimales el redondeo es
    indetectable en bolivares. saldo_pendiente tambien va en 6 decimales
    (antes se quedaba a proposito en 2, asumiendo que un gasto siempre se
    debe en un monto "limpio" en dolares — pero eso NO es cierto para un
    gasto cargado en bolivares, cuyo monto real en dolares ya viene con 6
    decimales; redondearlo a centavos desde el arranque, y de nuevo en cada
    abono parcial, dejaba un residuo o rechazaba el pago final al saldar la
    deuda exacta en bolivares — mismo bug que VGCompra.saldo_pendiente, ver
    el comentario ahi, reportado 2026-09).
    """
    ESTADOS_PAGO = [
        ("pendiente", "Pendiente"),
        ("abonada_parcial", "Abonado parcialmente"),
        ("pagado", "Pagado"),
    ]
    categoria = models.ForeignKey(VGCategoriaGasto, on_delete=models.PROTECT, related_name="gastos")
    descripcion = models.CharField(
        max_length=255, help_text="Ej: Factura de luz de agosto, Alquiler de septiembre.",
    )
    proveedor_nombre = models.CharField(
        max_length=150, blank=True, help_text="A quien se le paga este gasto (opcional).",
    )
    numero_comprobante = models.CharField(max_length=100, blank=True)
    monto = models.DecimalField(max_digits=14, decimal_places=6, validators=[MinValueValidator(0)])
    saldo_pendiente = models.DecimalField(max_digits=14, decimal_places=6, default=0)
    estado_pago = models.CharField(max_length=20, choices=ESTADOS_PAGO, default="pendiente")
    fecha_gasto = models.DateField(
        help_text="Fecha real del gasto/factura (puede ser distinta a cuando se registro en el sistema).",
    )
    notas = models.TextField(blank=True)
    tasa_cambio_referencia = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    MONEDAS_ORIGEN = [("USD", "Dólares"), ("VES", "Bolívares")]
    moneda_origen = models.CharField(
        max_length=3, choices=MONEDAS_ORIGEN, default="USD",
        help_text=(
            "En que moneda se ingreso el gasto originalmente. Un gasto en VES "
            "queda fijo en ese monto de bolivares (se reconstruye siempre con "
            "tasa_cambio_referencia, la tasa del dia que se registro); uno en "
            "USD se muestra en bolivares con la tasa ACTUAL, para que la deuda "
            "en bs se actualice si el BCV cambia mientras sigue pendiente."
        ),
    )

    inhabilitado = models.BooleanField(
        default=False, db_index=True,
        help_text=(
            "Un gasto inhabilitado deja de contar en todos lados: sus pagos ya no salen del banco ni de la caja "
            "(el dinero 'vuelve'), ni suma al estado de resultados, a las cuentas por pagar ni a la conciliacion. "
            "No se borra: queda con su historial y se puede rehabilitar. Siempre con motivo "
            "(ver VGInhabilitacionGasto y gastos_inhabilitacion.py)."
        ),
    )

    class Meta:
        db_table = "vg_gastos"
        verbose_name = "Gasto"
        verbose_name_plural = "Gastos"
        ordering = ["-fecha_creacion"]

    def __str__(self):
        return f"{self.categoria} — {self.descripcion}"


class VGAbonoGasto(models.Model):
    """
    Pago del restaurante hacia un gasto operativo (egreso). Modelo aparte de
    VGPago por la misma razon que VGAbonoCompra: VGPago alimenta el cuadre de
    caja como dinero que ENTRA, mezclar egresos ahi lo contaminaria.

    monto usa 6 decimales, igual que VGGasto.monto (ver ese docstring) — un
    gasto pagado de una vez completo crea su abono por el mismo monto exacto
    del gasto, asi que necesita la misma precision para no perderla al guardarlo.
    """
    gasto = models.ForeignKey(VGGasto, on_delete=models.PROTECT, related_name="abonos")
    monto = models.DecimalField(max_digits=14, decimal_places=6)
    metodo_pago = models.ForeignKey(VGMetodoPago, on_delete=models.PROTECT, related_name="abonos_gasto")
    referencia = models.CharField(max_length=100, blank=True)
    # Momento EXACTO en que se registro el abono en el sistema (automatico, no se edita).
    fecha_pago = models.DateTimeField(auto_now_add=True)
    # Dia en que de verdad se pago (lo elige quien lo registra, puede ser anterior a hoy si se
    # le olvido cargarlo). ESTA es la fecha que usan la caja, el banco y la conciliacion, no
    # fecha_pago. Se corrige con auditoria desde correcciones_fecha_views.py.
    fecha_abono = models.DateField(default=hoy_local)
    creado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
    )
    tasa_cambio_referencia = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    tasa_manual = models.BooleanField(default=False)

    class Meta:
        db_table = "vg_abonos_gasto"

    def __str__(self):
        return f"Abono {self.monto} — Gasto #{self.gasto_id}"


class VGCorreccionGasto(VGAuditoria):
    """
    Auditoría de una edición manual a un gasto ya registrado (monto, método
    de pago de su abono, o fecha del gasto) — hecha desde el reporte de
    gastos operativos cuando hay que corregir un dato después de guardado.
    El motivo es obligatorio a propósito, igual que VGCorreccionMetodoPago:
    deja un rastro auditable de POR QUÉ se corrigió el gasto, no solo que se
    corrigió. Cada campo _anterior/_nuevo queda en null si ese campo no
    cambió en esta edición en particular (una edición puede tocar uno, dos o
    los tres campos a la vez).
    """
    gasto = models.ForeignKey(VGGasto, on_delete=models.CASCADE, related_name="correcciones")
    monto_anterior = models.DecimalField(max_digits=14, decimal_places=6, null=True, blank=True)
    monto_nuevo = models.DecimalField(max_digits=14, decimal_places=6, null=True, blank=True)
    fecha_gasto_anterior = models.DateField(null=True, blank=True)
    fecha_gasto_nueva = models.DateField(null=True, blank=True)
    metodo_anterior = models.ForeignKey(
        VGMetodoPago, on_delete=models.PROTECT, null=True, blank=True, related_name="correcciones_gasto_desde",
    )
    metodo_nuevo = models.ForeignKey(
        VGMetodoPago, on_delete=models.PROTECT, null=True, blank=True, related_name="correcciones_gasto_hacia",
    )
    motivo = models.CharField(max_length=255)

    class Meta:
        db_table = "vg_correcciones_gasto"
        verbose_name = "Corrección de gasto"
        verbose_name_plural = "Correcciones de gasto"
        ordering = ["-fecha_creacion"]

    def __str__(self):
        return f"Corrección gasto #{self.gasto_id}: {self.motivo[:40]}"


class VGCorreccionFecha(VGAuditoria):
    """
    Auditoría de cada vez que se corrige la FECHA de un abono (de gasto o de compra) o de una compra
    ya registrados (ver correcciones_fecha_views.py). Guarda quién, cuándo y por qué, la fecha que
    tenía y la nueva, y qué advertencias vio y aceptó (ej. que ese día ya tenía la caja cerrada).
    `objeto_id` apunta al abono o a la compra sin FK porque son tablas distintas; `gasto`/`compra`
    sí son FK para poder abrir el historial desde el documento. La fecha del gasto en sí se sigue
    corrigiendo desde el reporte de gastos (VGCorreccionGasto).
    """
    TIPOS = [
        ("abono_gasto", "Abono de gasto"),
        ("abono_compra", "Abono de compra"),
        ("compra", "Compra"),
    ]
    tipo = models.CharField(max_length=15, choices=TIPOS)
    objeto_id = models.PositiveIntegerField()
    gasto = models.ForeignKey(
        "sevens.VGGasto", on_delete=models.PROTECT, null=True, blank=True, related_name="correcciones_fecha",
    )
    compra = models.ForeignKey(
        "sevens.VGCompra", on_delete=models.PROTECT, null=True, blank=True, related_name="correcciones_fecha",
    )
    descripcion = models.CharField(max_length=255, help_text="Texto legible de lo que se corrigió, para el historial.")
    fecha_anterior = models.DateField()
    fecha_nueva = models.DateField()
    motivo = models.CharField(max_length=255)
    advertencias_aceptadas = models.JSONField(default=list, blank=True)

    class Meta:
        db_table = "vg_correcciones_fecha"
        verbose_name = "Corrección de fecha"
        verbose_name_plural = "Correcciones de fecha"
        ordering = ["-fecha_creacion", "-id"]
        indexes = [models.Index(fields=["tipo", "objeto_id"], name="idx_corrfecha_tipo_obj")]

    def __str__(self):
        return f"Corrección de fecha ({self.get_tipo_display()} #{self.objeto_id}): {self.fecha_anterior} → {self.fecha_nueva}"


class VGInhabilitacionGasto(VGAuditoria):
    """
    Auditoría OBLIGATORIA de cada vez que un gasto se inhabilita o se rehabilita (ver
    gastos_inhabilitacion.py). Guarda quién, cuándo y por qué, qué advertencias vio y aceptó, y qué
    cambió en el banco: cuánto dinero 'volvió' (o volvió a salir) de cada cuenta y qué vínculos de
    conciliación se deshicieron. El motivo nunca puede ir vacío.
    """
    ACCIONES = [("inhabilitado", "Inhabilitado"), ("rehabilitado", "Rehabilitado")]
    gasto = models.ForeignKey(VGGasto, on_delete=models.CASCADE, related_name="inhabilitaciones")
    accion = models.CharField(max_length=15, choices=ACCIONES)
    motivo = models.TextField()
    monto_gasto = models.DecimalField(max_digits=14, decimal_places=6)
    estado_pago = models.CharField(max_length=20, blank=True)
    abonos_afectados = models.PositiveIntegerField(default=0)
    # Dólares que vuelven al banco/caja (inhabilitar) o que vuelven a salir (rehabilitar).
    monto_usd_afectado = models.DecimalField(max_digits=14, decimal_places=6, default=0)
    # [{cuenta, metodo, abonos, usd, bs}] — lo que cambia en cada cuenta.
    efecto_cuentas = models.JSONField(default=list, blank=True)
    # [{codigo, mensaje}] — las advertencias que la persona vio y aceptó.
    advertencias_aceptadas = models.JSONField(default=list, blank=True)
    # [{movimiento_id, fecha, monto, referencia}] — movimientos del banco que quedaron sin ese vínculo.
    vinculos_deshechos = models.JSONField(default=list, blank=True)

    class Meta:
        db_table = "vg_inhabilitaciones_gasto"
        verbose_name = "Inhabilitación de gasto"
        verbose_name_plural = "Inhabilitaciones de gasto"
        ordering = ["-fecha_creacion"]

    def __str__(self):
        return f"{self.get_accion_display()} gasto #{self.gasto_id}: {self.motivo[:40]}"

from decimal import Decimal

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.models import AbstractUser
from django.core.validators import MinValueValidator
from django.db import models

from .base import VGAuditoria, hoy_local
from .contabilidad import VGMetodoPago


# ---------------------------------------------------------------------------
# Usuarios y roles — extiende auth.User en vez de reemplazarlo
# ---------------------------------------------------------------------------
class VGRol(VGAuditoria):
    nombre_role = models.CharField(max_length=50, unique=True)
    descripcion = models.CharField(max_length=255, blank=True)

    class Meta:
        db_table = "vg_roles"
        verbose_name = "Rol"
        verbose_name_plural = "Roles"

    def __str__(self):
        return self.nombre_role


class VGUsuario(AbstractUser):
    """
    Reemplaza a auth.User. Hereda username, first_name, last_name, email,
    password, is_staff, is_active, is_superuser, date_joined, etc., y le
    agrega los campos propios del restaurante en la misma tabla.
    Requiere AUTH_USER_MODEL = "<tu_app>.VGUsuario" en settings.py, definido
    ANTES de correr la primera migración del proyecto.
    """
    cedula = models.CharField(max_length=20, unique=True)
    telefono = models.CharField(max_length=20, blank=True)
    fecha_nacimiento = models.DateField(null=True, blank=True)
    id_role = models.ForeignKey(
        VGRol, on_delete=models.PROTECT, null=True, blank=True, related_name="usuarios",
    )

    class Meta:
        db_table = "vg_usuarios"
        verbose_name = "Usuario"
        verbose_name_plural = "Usuarios"

    def __str__(self):
        return self.get_full_name() or self.username


# ---------------------------------------------------------------------------
# Mesas y clientes
# ---------------------------------------------------------------------------
class VGMesa(VGAuditoria):
    ESTADOS = [
        ("libre", "Libre"),
        ("ocupada", "Ocupada"),
        ("reservada", "Reservada"),
        ("mantenimiento", "Mantenimiento"),
    ]
    numero = models.PositiveIntegerField(unique=True)
    capacidad = models.PositiveSmallIntegerField(default=4)
    ubicacion = models.CharField(max_length=100, blank=True)
    estado = models.CharField(max_length=20, choices=ESTADOS, default="libre")

    class Meta:
        db_table = "vg_mesas"

    def __str__(self):
        return f"Mesa {self.numero}"


class VGCliente(models.Model):
    TIPOS_DOCUMENTO = [
        ("V", "Cédula (V)"),
        ("E", "Cédula de extranjero (E)"),
        ("J", "RIF jurídico (J)"),
        ("G", "RIF gubernamental (G)"),
        ("P", "Pasaporte (P)"),
    ]
    nombre = models.CharField(max_length=150)
    apellido = models.CharField(max_length=150, blank=True)
    telefono = models.CharField(max_length=20, blank=True)
    correo = models.EmailField(blank=True)
    tipo_documento = models.CharField(max_length=1, choices=TIPOS_DOCUMENTO, blank=True)
    numero_documento = models.CharField(
        max_length=20, blank=True,
        help_text="Cédula o RIF sin el prefijo (ej: 12345678). Vacío para consumidor final sin datos fiscales.",
    )
    direccion_fiscal = models.CharField(max_length=255, blank=True)
    fecha_registro = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "vg_clientes"
        constraints = [
            models.UniqueConstraint(
                fields=["tipo_documento", "numero_documento"],
                condition=~models.Q(numero_documento=""),
                name="uniq_cliente_documento",
            ),
        ]

    @property
    def nombre_completo(self):
        return f"{self.nombre} {self.apellido}".strip()

    def __str__(self):
        return self.nombre


# ---------------------------------------------------------------------------
# Menú
# ---------------------------------------------------------------------------
class VGCategoriaProducto(VGAuditoria):
    nombre = models.CharField(max_length=100, unique=True)
    descripcion = models.CharField(max_length=255, blank=True)
    ip_impresora = models.CharField(
        max_length=45, blank=True,
        help_text="IP en la red local de la impresora térmica que imprime las comandas de esta categoría. Vacío = no imprime.",
    )
    puerto_impresora = models.PositiveIntegerField(
        default=9100,
        help_text="Puerto TCP de impresión cruda de la impresora (ESC/POS estándar: 9100).",
    )
    ip_impresora_secundaria = models.CharField(
        max_length=45, blank=True,
        help_text=(
            "IP de una segunda impresora que también recibe la comanda de esta categoría, en versión "
            "reducida (solo cantidad/peso + nota, sin guarniciones ni adicionales) — ej: Especialidad de "
            "la Casa imprimiendo la carne en cocina Y en la parrilla. Vacío = no duplica."
        ),
    )
    puerto_impresora_secundaria = models.PositiveIntegerField(
        default=9100,
        help_text="Puerto TCP de la impresora secundaria (ESC/POS estándar: 9100).",
    )
    arma_plato_automatico = models.BooleanField(
        default=False,
        help_text=(
            "Si está activo, al mesero agregar un producto de esta categoría al pedido se arma y cierra "
            "su propio 'plato' automáticamente, sin pasar por los botones 'Armar plato'/'Terminar'."
        ),
    )
    prioridad_comanda = models.BooleanField(
        default=False,
        help_text=(
            "Si está activo, los platos de esta categoría siempre salen primero en la comanda —antes que "
            "cualquier otro plato del pedido— y se resaltan con su propio encabezado 'PLATO N - CATEGORÍA', "
            "sin importar el orden en que el mesero los agregó ni cuántas líneas tengan. Pensado para "
            "entradas, que deben salir antes que el plato principal."
        ),
    )
    no_requiere_cocina = models.BooleanField(
        default=False,
        help_text=(
            "Si está activo, un pedido donde TODOS los productos sean de categorías marcadas así se "
            "registra directamente como 'entregado' — salta cocina y queda listo para cobrar de "
            "inmediato, sin imprimir comanda. Pensado para productos empacados para llevar (carnes al "
            "vacío, patacones, empanaditas...) que no necesitan preparación. Si el pedido combina esto "
            "con un plato normal, ese plato sigue el flujo de cocina de siempre."
        ),
    )

    activa = models.BooleanField(
        default=True,
        help_text="Si está desactivada, sus productos no se le muestran a los meseros al tomar un pedido (siguen existiendo y se pueden volver a activar).",
    )

    class Meta:
        db_table = "vg_categorias_productos"
        verbose_name = "Categoría de producto"
        verbose_name_plural = "Categorías de productos"

    def __str__(self):
        return self.nombre


class VGProducto(VGAuditoria):
    nombre = models.CharField(max_length=150)
    descripcion = models.TextField(blank=True)
    categoria = models.ForeignKey(VGCategoriaProducto, on_delete=models.PROTECT, related_name="productos")
    precio_venta = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)])
    costo_estimado = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    margen_ganancia_pct = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True,
        help_text="Porcentaje de ganancia propio de este producto sobre su costo de receta (ej: 40.00 = 40%). Vacío usa el margen por defecto de VGConfiguracionCosteo.",
    )
    imagen_url = models.URLField(blank=True)
    disponible = models.BooleanField(default=True)
    tiempo_preparacion_min = models.PositiveSmallIntegerField(default=0)
    venta_por_peso = models.BooleanField(
        default=False,
        help_text="Si está activo, precio_venta es el precio por KILOGRAMO y el pedido registra los gramos vendidos en vez de unidades (ej: cortes de carne).",
    )
    receta_vinculada = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="productos_vinculados",
        help_text="Receta del catálogo (VGProducto de categoría 'Recetas') que compone este producto vendible.",
    )
    subreceta_vinculada = models.ForeignKey(
        "VGPreparacion", on_delete=models.SET_NULL, null=True, blank=True, related_name="productos_vinculados",
        help_text="Subreceta que compone este producto vendible.",
    )
    apta_comida_empleados = models.BooleanField(
        default=False,
        help_text="Solo para recetas (categoría 'Recetas'): si está activo, la receta se puede elegir en 'Comida de empleados'.",
    )

    class Meta:
        db_table = "vg_productos"
        constraints = [
            models.CheckConstraint(
                condition=~(
                    models.Q(receta_vinculada__isnull=False) & models.Q(subreceta_vinculada__isnull=False)
                ),
                name="producto_vinculo_unico",
            ),
        ]

    def __str__(self):
        return self.nombre

    def nombres_composicion(self):
        if self.receta_vinculada_id:
            return [
                (componente.ingrediente.nombre if componente.ingrediente_id else componente.preparacion.nombre)
                for componente in self.receta_vinculada.receta.all()
            ]
        if self.subreceta_vinculada_id:
            if self.subreceta_vinculada.bloqueada:
                return []  # receta secreta: ni el mesero ve de qué está hecha (ver subrecetas_bloqueadas.py)
            return [
                (componente.ingrediente.nombre if componente.ingrediente_id else componente.sub_preparacion.nombre)
                for componente in self.subreceta_vinculada.componentes.all()
            ]
        return []


# ---------------------------------------------------------------------------
# Inventario
# ---------------------------------------------------------------------------
class VGCategoriaIngrediente(VGAuditoria):
    """
    Categoría del inventario (Condimentos, Carnes, Granos, Bolsas, Cajas...) para
    agrupar los ingredientes/insumos, filtrar el inventario y imprimirlo por
    categoría. No confundir con VGCategoriaProducto, que clasifica lo que se
    VENDE (platos y bebidas) y define las impresoras de cocina.

    Se crean y renombran desde "Categorías de inventario"; desactivarla la quita
    de los selectores sin perder la clasificación de los ingredientes que ya la
    tienen.
    """
    nombre = models.CharField(max_length=80, unique=True)
    activo = models.BooleanField(default=True)

    class Meta:
        db_table = "vg_categorias_ingrediente"
        verbose_name = "Categoría de inventario"
        verbose_name_plural = "Categorías de inventario"
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre


class VGIngrediente(VGAuditoria):
    # Solo estas tres: el negocio ya no maneja kilos ni litros, todo se carga
    # directo en gramos/mililitros/unidad (ej. 100 kg de carne se registra
    # como 100000 g). Ver migración 00XX_solo_gramos_ml_unidad para el
    # reescalado de los datos que ya existían en kg/l.
    UNIDADES = [
        ("g", "Gramos"),
        ("ml", "Mililitros"),
        ("unidad", "Unidad"),
    ]
    nombre = models.CharField(max_length=150)
    categoria = models.ForeignKey(
        VGCategoriaIngrediente, on_delete=models.SET_NULL, null=True, blank=True, related_name="ingredientes",
        help_text="Categoría del inventario (Condimentos, Carnes, Bolsas...). Vacío = sin categoría.",
    )
    unidad_medida = models.CharField(max_length=10, choices=UNIDADES)
    stock_actual = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    stock_minimo = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    # decimal_places=6 (antes 4): al pasar de "costo por kg" a "costo por
    # gramo" (÷1000), un ingrediente barato (ej. sal, hielo) puede quedar por
    # debajo de $0.01/g — con 4 decimales eso se truncaba a 0.
    costo_unitario = models.DecimalField(max_digits=14, decimal_places=6, default=0)
    contenido_envase = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text=(
            "Contenido del envase tal como viene etiquetado, en la misma unidad del "
            "ingrediente (g/ml/unidad) — ej. 1000 para una bolsa de 1kg. Junto con "
            "'Peso real' se usa para calcular el costo real por gramo/ml/unidad al "
            "confirmar una compra (ver compras_views.admin_compra_borrador_confirmar_view)."
        ),
    )
    peso_real = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text=(
            "Cuánto de ese envase queda realmente utilizable después de mermas de "
            "preparación (pelado, deshuesado, limpieza...). Igual al contenido del envase "
            "si no hay pérdida. Si falta este dato o 'Contenido del envase', el costo se "
            "calcula con la cantidad comprada tal cual, sin ajustar por merma."
        ),
    )
    descuenta_merma = models.BooleanField(
        default=False,
        help_text=(
            "Si está activo, al vender se descuenta del inventario lo que realmente se consumió: la cantidad de la "
            "receta (en gramos aprovechables) x contenido del envase / peso real. Ej.: 500 g de aguacate en la receta, "
            "con envase de 1000 g y peso real de 500 g, descuentan 1000 g. Solo aplica a g/ml con peso real menor al "
            "envase. Se activa en Costeo > Configuración de merma, cuando las recetas de este ingrediente están "
            "escritas en gramos ya limpios (no en gramos tal como se compran)."
        ),
    )
    precio_compra = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text=(
            "Precio pagado por el envase/paquete tal como viene etiquetado (el mismo envase "
            "de 'Contenido del envase'). Junto con 'Peso real' determina el costo real por "
            "gramo/ml/unidad (costo_unitario = precio_compra / peso_real), independiente del "
            "contenido nominal del envase — se recalcula automáticamente al crear/editar el "
            "ingrediente."
        ),
    )
    ultimo_proveedor = models.CharField(
        max_length=150, blank=True,
        help_text="Nombre del último proveedor que despachó este ingrediente (sin tabla propia: los proveedores cambian seguido).",
    )
    ingrediente_crudo_equivalente = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="empacados_equivalentes",
        help_text=(
            "Si este ingrediente es un producto empacado para reventa (ej. carne al vacío, patacones "
            "empacados), a qué ingrediente crudo se le repone el stock al abrir un paquete — ver la "
            "acción 'Reponer cocina' en el reporte de ingredientes. Vacío si este ingrediente no es un "
            "empacado."
        ),
    )
    rendimiento_ingrediente_crudo = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text=(
            "Cuánto (en la unidad del ingrediente crudo equivalente) rinde CADA paquete de este "
            "empacado — ej. 500 si cada paquete de churrasco al vacío trae 500g de carne cruda."
        ),
    )

    class Meta:
        db_table = "vg_ingredientes"

    def __str__(self):
        return self.nombre


class VGEjecucionAlertaStock(models.Model):
    """
    Un registro por dia de la alerta diaria de stock minimo por Telegram (ver alertas_stock.ejecutar).

    El comando alertas_stock_minimo se revisa cada hora, pero solo envia si hoy todavia no hay un registro
    'enviado' o 'sin_alertas': asi sale una sola vez al dia, se reintenta cada hora si fallo y, si el servidor
    estuvo apagado, se pone al dia en cuanto vuelve. Tambien deja constancia de que dia corrio y como le fue.
    """
    ENVIADO = "enviado"
    SIN_ALERTAS = "sin_alertas"
    FALLIDO = "fallido"
    PENDIENTE = "pendiente"
    ESTADOS = [
        (PENDIENTE, "Pendiente"),
        (ENVIADO, "Enviado"),
        (SIN_ALERTAS, "Sin ingredientes en su mínimo"),
        (FALLIDO, "Fallido"),
    ]
    fecha = models.DateField(unique=True, help_text="Día (hora de Venezuela) al que corresponde el aviso.")
    estado = models.CharField(max_length=12, choices=ESTADOS, default=PENDIENTE)
    cantidad_ingredientes = models.PositiveIntegerField(default=0)
    intentos = models.PositiveIntegerField(default=0)
    ultimo_error = models.TextField(blank=True)
    chats_enviados = models.TextField(
        blank=True,
        help_text="Chats de Telegram que ya recibieron el aviso de hoy (separados por coma): al reintentar solo se manda a los que faltan.",
    )
    completado_en = models.DateTimeField(null=True, blank=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "vg_ejecuciones_alerta_stock"
        verbose_name = "Ejecución de la alerta de stock mínimo"
        verbose_name_plural = "Ejecuciones de la alerta de stock mínimo"
        ordering = ["-fecha"]

    def __str__(self):
        return f"Alerta de stock {self.fecha}: {self.get_estado_display()}"


class VGCategoriaActivo(VGAuditoria):
    """
    Categoría de los utensilios y equipos del restaurante (Electrodomésticos, Vajilla,
    Cubiertos, Mobiliario, Uniformes...). Aparte de VGCategoriaIngrediente a propósito:
    los utensilios no son ingredientes y no deben mezclarse con ellos.
    """
    nombre = models.CharField(max_length=80, unique=True)
    activo = models.BooleanField(default=True)

    class Meta:
        db_table = "vg_categorias_activo"
        verbose_name = "Categoría de utensilios"
        verbose_name_plural = "Categorías de utensilios"
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre


class VGActivo(VGAuditoria):
    """
    Un artículo, utensilio o equipo del restaurante (nevera, impresora, platos, tenedores,
    franelas para los empleados...). NO es un ingrediente: no tiene relación con VGIngrediente,
    no entra a ninguna receta, no descuenta stock de cocina y no suma al costo de ventas ni a
    los gastos del estado de resultados (valor_unitario es solo informativo). Es una tabla
    aparte para que el inventario de ingredientes y sus costos queden intactos.

    tipo: 'equipo' (se queda en el negocio: neveras, platos, mesas; solo se ajusta por rotura,
    pérdida o baja) o 'dotacion' (se entrega a las personas: franelas, delantales; su cantidad
    baja con cada entrega, ver VGMovimientoActivo).
    """
    TIPOS = [
        ("equipo", "Equipo / mobiliario"),
        ("dotacion", "Dotación"),
    ]
    ESTADOS = [
        ("bueno", "Bueno"),
        ("regular", "Regular"),
        ("danado", "Dañado"),
        ("baja", "Dado de baja"),
    ]
    nombre = models.CharField(max_length=150)
    tipo = models.CharField(max_length=10, choices=TIPOS, default="equipo")
    categoria = models.ForeignKey(
        VGCategoriaActivo, on_delete=models.SET_NULL, null=True, blank=True, related_name="activos",
    )
    cantidad = models.PositiveIntegerField(default=0)
    cantidad_minima = models.PositiveIntegerField(
        default=0, help_text="Avisa cuando la cantidad baja de este número (útil en dotación). 0 = sin aviso.",
    )
    estado = models.CharField(max_length=10, choices=ESTADOS, default="bueno")
    ubicacion = models.CharField(max_length=80, blank=True, help_text="Cocina, barra, salón, caja, almacén...")
    valor_unitario = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="Solo informativo: no entra al estado de resultados.",
    )
    fecha_adquisicion = models.DateField(null=True, blank=True)
    proveedor = models.CharField(max_length=150, blank=True)
    serial = models.CharField(max_length=100, blank=True, help_text="Serial o código (neveras, impresoras...).")
    notas = models.TextField(blank=True)
    activo = models.BooleanField(default=True)

    class Meta:
        db_table = "vg_activos"
        verbose_name = "Utensilio o equipo"
        verbose_name_plural = "Utensilios y equipos"
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre

    @property
    def valor_total(self):
        return (self.valor_unitario or 0) * self.cantidad


class VGMovimientoActivo(VGAuditoria):
    """
    Cada cambio de cantidad de un VGActivo, con su motivo: compra (entrada), entrega a un
    empleado, baja (rota, perdida, deteriorada) o ajuste de conteo. delta es con signo y
    cantidad_resultante la existencia después del movimiento. Las entregas llevan quien
    recibió (texto libre) y un número de comprobante (serie ENTREGA_ACTIVO, ENT-000001).
    """
    TIPOS = [
        ("entrada", "Entrada"),
        ("entrega", "Entrega a empleado"),
        ("baja", "Baja"),
        ("ajuste", "Ajuste de conteo"),
    ]
    activo_ref = models.ForeignKey(VGActivo, on_delete=models.CASCADE, related_name="movimientos")
    tipo = models.CharField(max_length=10, choices=TIPOS)
    delta = models.IntegerField()
    cantidad_resultante = models.PositiveIntegerField()
    motivo = models.CharField(max_length=255, blank=True)
    receptor = models.CharField(max_length=150, blank=True, help_text="A quién se entregó (solo en entregas).")
    numero_comprobante = models.PositiveIntegerField(null=True, blank=True, unique=True)

    class Meta:
        db_table = "vg_movimientos_activo"
        verbose_name = "Movimiento de utensilio"
        verbose_name_plural = "Movimientos de utensilios"
        ordering = ["-fecha_creacion", "-id"]

    @property
    def codigo_comprobante(self):
        return f"ENT-{self.numero_comprobante:06d}" if self.numero_comprobante else ""

    def __str__(self):
        return f"{self.get_tipo_display()} {self.delta:+d} — {self.activo_ref}"


class VGPreparacion(VGAuditoria):
    """
    Una elaboración intermedia (salsa, base, marinado, aderezo...) que no se
    vende directamente, pero tiene su propia receta y se usa como componente
    dentro de la receta de un producto — o dentro de otra preparación.
    """
    nombre = models.CharField(max_length=150)
    rendimiento_cantidad = models.DecimalField(
        max_digits=10, decimal_places=3,
        help_text="Cuánto produce una tanda de esta receta (ej: 1 tanda = 2 litros de salsa).",
    )
    rendimiento_unidad = models.CharField(max_length=10, choices=VGIngrediente.UNIDADES)
    es_adicional = models.BooleanField(
        default=False,
        help_text="Si está activo, el mesero puede ofrecer esta preparación como un extra pagado en cualquier plato.",
    )
    margen_ganancia = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True,
        help_text="Porcentaje de ganancia sobre el costo unitario (ej: 40.00 = 40%). Solo aplica cuando es_adicional=True.",
    )
    bloqueada = models.BooleanField(
        default=False,
        help_text=(
            "Receta secreta: en la aplicación no se muestran sus ingredientes, cantidades ni costo sin el código, "
            "y solo se modifica desde el Django Admin. Solo un superusuario puede bloquear o desbloquear."
        ),
    )
    codigo_acceso = models.CharField(
        max_length=128, blank=True, editable=False,
        help_text="Código de acceso guardado como una contraseña (hash): no se puede leer, solo cambiar.",
    )

    class Meta:
        db_table = "vg_preparaciones"
        verbose_name = "Preparación"
        verbose_name_plural = "Preparaciones"

    def __str__(self):
        return self.nombre

    def poner_codigo(self, codigo):
        self.codigo_acceso = make_password(codigo)

    def codigo_correcto(self, codigo):
        return bool(self.codigo_acceso) and check_password(codigo, self.codigo_acceso)


class VGAccesoSubreceta(models.Model):
    """Cada intento de abrir una subreceta bloqueada (bueno o malo): auditoría y freno a quien adivina el código."""
    preparacion = models.ForeignKey(VGPreparacion, on_delete=models.CASCADE, related_name="accesos")
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="accesos_subrecetas",
    )
    exitoso = models.BooleanField()
    fecha = models.DateTimeField(auto_now_add=True)
    ip = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        db_table = "vg_accesos_subreceta"
        verbose_name = "Acceso a subreceta bloqueada"
        verbose_name_plural = "Accesos a subrecetas bloqueadas"
        ordering = ["-fecha", "-id"]
        indexes = [models.Index(fields=["usuario", "preparacion", "fecha"], name="vg_acceso_sub_idx")]

    def __str__(self):
        return f"{self.usuario} · {self.preparacion} · {'abrió' if self.exitoso else 'código errado'}"


class VGGrupoOpcionProducto(models.Model):
    """
    Un grupo de opciones propio de un producto (ej: "Acompañante" en una sopa
    de costilla, con Arepas/Casabe para elegir). A diferencia de VGPreparacion
    con es_adicional=True (extras globales ofrecibles a cualquier plato), este
    grupo está ligado a UN producto específico y aparece como un paso
    obligatorio u opcional al tomar el pedido de ese plato.
    """
    producto = models.ForeignKey(VGProducto, on_delete=models.CASCADE, related_name="grupos_opciones")
    nombre = models.CharField(max_length=100, help_text="Ej: Acompañante, Término de la carne, Extras.")
    obligatorio = models.BooleanField(
        default=True,
        help_text="Si está activo, el mesero debe elegir al menos una opción de este grupo antes de agregar el plato al pedido. Sin efecto en grupos dinámicos (categoria_opciones): esos nunca bloquean, solo avisan.",
    )
    seleccion_multiple = models.BooleanField(
        default=False,
        help_text="Si está activo, se puede elegir más de una opción del grupo (ej: varios extras). Si no, es una sola (ej: arepas O casabe).",
    )
    categoria_opciones = models.ForeignKey(
        VGCategoriaProducto, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="grupos_opciones_dinamicos",
        help_text=(
            "Si se define, este grupo es dinámico: el mesero elige entre los productos "
            "disponibles de esta categoría en ese momento (ej. Guarniciones), en vez de una "
            "lista fija de opciones curadas por el analista. Deja vacío para el modo curado "
            "de siempre (usa las opciones de abajo, ligadas a una subreceta específica)."
        ),
    )
    maximo_selecciones = models.PositiveSmallIntegerField(
        null=True, blank=True,
        help_text="Solo aplica a grupos dinámicos: tope de cuántas opciones puede elegir el mesero, sin importar cuántas haya disponibles en la categoría. Vacío = sin tope.",
    )
    peso_minimo_selecciones_gramos = models.PositiveIntegerField(
        null=True, blank=True, help_text="Peso de la porción desde el cual cambia el máximo de opciones.",
    )
    maximo_selecciones_desde_peso = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text="Máximo de opciones desde el peso mínimo configurado.",
    )
    gramos_base_racion = models.PositiveIntegerField(
        null=True, blank=True,
        help_text=(
            "Gramos del plato principal que equivalen a 1 ración completa del acompañante elegido "
            "(ej: 250 = 1 ración de guarnición por cada 250g de carne pedidos). Solo tiene efecto en "
            "productos vendidos por peso; si el peso no cae en un múltiplo exacto, se redondea a la "
            "ración más cercana (mínimo 1 ración). Vacío = el acompañante se descuenta a la par del "
            "peso del plato, sin lógica de raciones."
        ),
    )
    orden = models.PositiveSmallIntegerField(default=0)

    class Meta:
        db_table = "vg_grupos_opcion_producto"
        verbose_name = "Grupo de opciones de producto"
        verbose_name_plural = "Grupos de opciones de producto"
        ordering = ["orden", "id"]

    def __str__(self):
        return f"{self.producto} — {self.nombre}"

    def limite_selecciones(self, peso_gramos):
        if (
            self.peso_minimo_selecciones_gramos
            and self.maximo_selecciones_desde_peso
            and peso_gramos is not None
            and peso_gramos >= self.peso_minimo_selecciones_gramos
        ):
            return self.maximo_selecciones_desde_peso
        return self.maximo_selecciones

    def ids_productos_configurados(self):
        """Una tabla vacía permite elegir de toda la categoría."""
        return {fila.producto_id for fila in self.raciones_por_tamano.all()}


class VGOpcionProducto(models.Model):
    """
    Una opción concreta dentro de un VGGrupoOpcionProducto (ej: "Arepas" dentro
    del grupo "Acompañante"). Se apoya en una VGPreparacion ya existente (su
    propia receta) para que elegir esta opción sepa qué descontar de
    inventario y cuánto cuesta, igual que el resto del sistema de recetas.
    """
    grupo = models.ForeignKey(VGGrupoOpcionProducto, on_delete=models.CASCADE, related_name="opciones")
    preparacion = models.ForeignKey(
        VGPreparacion, on_delete=models.PROTECT, related_name="usado_en_opciones_producto",
    )
    precio_adicional = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        help_text="Cuánto se le suma al precio del plato si se elige esta opción (0 si es una sustitución sin costo).",
    )
    orden = models.PositiveSmallIntegerField(default=0)

    class Meta:
        db_table = "vg_opciones_producto"
        verbose_name = "Opción de producto"
        verbose_name_plural = "Opciones de producto"
        ordering = ["orden", "id"]

    def __str__(self):
        return f"{self.grupo} — {self.preparacion.nombre}"


class VGGrupoOpcionRacionPorTamano(models.Model):
    """
    Tabla de referencia física para grupos dinámicos (categoria_opciones): cuánta
    cantidad de un producto acompañante específico corresponde a cada tramo de
    peso del plato principal (ej: proteína de 500g -> 200g de ensalada). Existe
    porque estas cantidades vienen de una tabla física con valores desiguales
    por tamaño (no proporcionales, ej. Papas fritas se queda igual entre 250g y
    500g) — no se pueden derivar con una fórmula como gramos_base_racion.

    Si el grupo tiene filas, solo ofrece los productos de esta tabla y sus
    porciones prevalecen sobre gramos_base_racion. Los pedidos existentes
    pueden conservar opciones anteriores y resolver sus porciones sin tabla.
    """
    grupo = models.ForeignKey(
        VGGrupoOpcionProducto, on_delete=models.CASCADE, related_name="raciones_por_tamano",
    )
    producto = models.ForeignKey(
        VGProducto, on_delete=models.CASCADE, related_name="+",
        help_text="Producto acompañante (de la categoría dinámica del grupo) al que aplica esta fila.",
    )
    tramo_peso_gramos = models.PositiveIntegerField(
        help_text="Peso del plato principal, en gramos, al que aplica esta fila (ej: 500).",
    )
    unidad_porcion = models.CharField(
        max_length=1, choices=[('g', 'Gramos'), ('u', 'Unidades')], blank=True, default='',
        help_text="Unidad de la porción. Vacía conserva la unidad de venta del acompañante.",
    )
    cantidad = models.DecimalField(
        max_digits=10, decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))],
        help_text=(
            "Cuánto descontar de este producto en este tramo. Si el producto tiene "
            "venta_por_peso activo son GRAMOS (ej: 120.00); si no, son UNIDADES directas "
            "(ej: 3.00 patacones)."
        ),
    )

    class Meta:
        db_table = "vg_grupo_opcion_raciones_por_tamano"
        verbose_name = "Ración por tamaño"
        verbose_name_plural = "Raciones por tamaño"
        constraints = [
            models.UniqueConstraint(
                fields=["grupo", "producto", "tramo_peso_gramos"],
                name="racion_por_tamano_unica",
            ),
        ]
        ordering = ["grupo_id", "producto_id", "tramo_peso_gramos"]

    def __str__(self):
        return f"{self.grupo} — {self.producto} @ {self.tramo_peso_gramos}g = {self.cantidad}"


class VGRecetaPreparacion(models.Model):
    """
    Componentes de una VGPreparacion. Cada fila es un ingrediente crudo O
    otra preparación (nunca ambos) — así una salsa puede llevar otra
    sub-salsa dentro, con la profundidad de anidado que haga falta.
    """
    preparacion = models.ForeignKey(VGPreparacion, on_delete=models.CASCADE, related_name="componentes")
    ingrediente = models.ForeignKey(
        VGIngrediente, on_delete=models.PROTECT, null=True, blank=True, related_name="usado_en_preparaciones",
    )
    sub_preparacion = models.ForeignKey(
        VGPreparacion, on_delete=models.PROTECT, null=True, blank=True, related_name="usado_en",
    )
    cantidad_requerida = models.DecimalField(max_digits=10, decimal_places=3)

    class Meta:
        db_table = "vg_receta_preparacion"
        verbose_name = "Componente de preparación"
        verbose_name_plural = "Componentes de preparación"
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(ingrediente__isnull=False, sub_preparacion__isnull=True)
                    | models.Q(ingrediente__isnull=True, sub_preparacion__isnull=False)
                ),
                name="receta_preparacion_un_solo_componente",
            ),
        ]

    def __str__(self):
        componente = self.ingrediente or self.sub_preparacion
        return f"{self.preparacion} — {componente} ({self.cantidad_requerida})"


class VGRecetaProducto(models.Model):
    """
    Componentes de un VGProducto. Igual que en VGRecetaPreparacion: cada
    fila es un ingrediente crudo O una preparación (nunca ambos) — un plato
    puede llevar arroz directo y, aparte, una cucharada de una salsa que ya
    tiene su propia receta.
    """
    producto = models.ForeignKey(VGProducto, on_delete=models.CASCADE, related_name="receta")
    ingrediente = models.ForeignKey(
        VGIngrediente, on_delete=models.PROTECT, null=True, blank=True, related_name="usado_en",
    )
    preparacion = models.ForeignKey(
        VGPreparacion, on_delete=models.PROTECT, null=True, blank=True, related_name="usado_en_productos",
    )
    cantidad_requerida = models.DecimalField(max_digits=10, decimal_places=3)

    class Meta:
        db_table = "vg_receta_producto"
        verbose_name = "Ingrediente de receta"
        verbose_name_plural = "Recetas de productos"
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(ingrediente__isnull=False, preparacion__isnull=True)
                    | models.Q(ingrediente__isnull=True, preparacion__isnull=False)
                ),
                name="receta_producto_un_solo_componente",
            ),
            models.UniqueConstraint(
                fields=["producto", "ingrediente"], condition=models.Q(ingrediente__isnull=False),
                name="uniq_producto_ingrediente",
            ),
            models.UniqueConstraint(
                fields=["producto", "preparacion"], condition=models.Q(preparacion__isnull=False),
                name="uniq_producto_preparacion",
            ),
        ]

    def __str__(self):
        componente = self.ingrediente or self.preparacion
        return f"{self.producto} — {componente} ({self.cantidad_requerida})"


class VGCompra(VGAuditoria):
    ESTADOS = [
        ("pendiente", "Pendiente"),
        ("recibido", "Recibido"),
        ("cancelado", "Cancelado"),
    ]
    ESTADOS_PAGO = [
        ("pendiente", "Pendiente"),
        ("abonada_parcial", "Abonada parcialmente"),
        ("pagada", "Pagada"),
    ]
    proveedor_nombre = models.CharField(max_length=150)
    numero_factura_proveedor = models.CharField(
        max_length=100, blank=True,
        help_text="Número de la factura física del proveedor, para poder rastrear de dónde vino este lote.",
    )
    # Dia en que de verdad se hizo la compra (lo elige quien la registra; se corrige con auditoria
    # desde correcciones_fecha_views.py). Siempre viene con valor al registrar; null solo en datos
    # muy viejos. El momento exacto del registro es fecha_compra/fecha_creacion (automaticos).
    fecha_factura = models.DateField(
        null=True, blank=True,
        help_text="Fecha real de la factura del proveedor (puede ser distinta a cuándo se cargó al sistema).",
    )
    fecha_compra = models.DateTimeField(auto_now_add=True)
    # 6 decimales, no 2 (mismo motivo que VGFactura.total/saldo_pendiente,
    # ver el comentario ahí): con 2 decimales, cada abono en bolívares
    # redondeaba saldo_pendiente a centavos de dólar, y ese redondeo se
    # acumulaba con cada abono parcial — un pago final que debía saldar la
    # cuenta exacta terminaba rechazado ("el monto excede el saldo
    # pendiente") o dejando un residuo de varios bolívares (reportado
    # 2026-09, lote #26).
    total = models.DecimalField(max_digits=14, decimal_places=6, default=0)
    estado = models.CharField(max_length=20, choices=ESTADOS, default="pendiente")
    saldo_pendiente = models.DecimalField(
        max_digits=14, decimal_places=6, default=0,
        help_text="Deuda viva con el proveedor por este lote (cuenta por pagar). Baja con cada VGAbonoCompra.",
    )
    estado_pago = models.CharField(max_length=20, choices=ESTADOS_PAGO, default="pendiente")
    tasa_cambio_referencia = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    # El monto EXACTO en bolívares que el analista escribió al confirmar (ver
    # _importar_ingredientes / factura_total_bs), cuando el total en dólares que
    # salió de sumar cada línea no coincidía con lo que el proveedor cobró. Se
    # guarda aparte de `total` (que sigue en USD, redondeado a centavos, y es lo
    # que de verdad mueve la deuda/abonos) porque reconvertir `total * tasa` para
    # volver a mostrarlo en bolívares perdía varios bolívares por el redondeo a
    # 2 decimales — con este campo, `_serialize_compra` muestra el monto tal
    # cual se escribió, sin ese vaivén de conversión.
    total_bs_factura = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    # En qué moneda escribió el analista el total de la factura al confirmarla
    # (ver factura_total_bs/factura_total_usd en _importar_ingredientes) —
    # por ahora solo se registra en la importación por Excel, el resto de los
    # flujos (carga manual por lote) lo deja vacío y sigue con el
    # comportamiento de siempre. Cuando es 'USD', el equivalente en bolívares
    # que se le muestra al analista (`_serialize_compra`) se recalcula con la
    # tasa BCV VIGENTE cada vez que se consulta — la deuda real está en
    # dólares, así que lo que cuesta hoy en bolívares cambia con el BCV, igual
    # que ya hace VGGasto.moneda_origen para un gasto en dólares — en vez de
    # quedarse pegado a la tasa del día en que se cargó la factura.
    MONEDAS_ORIGEN = [("USD", "Dólares"), ("VES", "Bolívares")]
    moneda_origen = models.CharField(max_length=3, choices=MONEDAS_ORIGEN, blank=True, default='')

    class Meta:
        db_table = "vg_compras"

    def __str__(self):
        return f"Compra #{self.pk} — {self.proveedor_nombre}"


class VGDetalleCompra(models.Model):
    compra = models.ForeignKey(VGCompra, on_delete=models.CASCADE, related_name="detalles")
    ingrediente = models.ForeignKey(VGIngrediente, on_delete=models.PROTECT, related_name="compras")
    cantidad = models.DecimalField(max_digits=10, decimal_places=2)
    costo_unitario = models.DecimalField(max_digits=14, decimal_places=6)

    class Meta:
        db_table = "vg_detalle_compras"

    @property
    def subtotal(self):
        return self.cantidad * self.costo_unitario

    def __str__(self):
        return f"{self.ingrediente} x {self.cantidad}"


class VGCompraBorrador(VGAuditoria):
    """
    Factura de proveedor a medio armar: el analista va agregando ingredientes uno por
    uno (ver VGDetalleCompraBorrador) a medida que los lee de la factura física, y esto
    queda guardado en el servidor entre sesiones — si cierra la pestaña o vuelve al día
    siguiente, el borrador sigue ahí. Al confirmar (ver compras_views.confirmar_view) se
    convierte en una VGCompra real y el borrador se elimina. Por decisión del negocio hay
    un único borrador "abierto" compartido a la vez entre todos los administradores.
    """
    ESTADOS = [("abierto", "Abierto"), ("confirmado", "Confirmado")]
    estado = models.CharField(max_length=20, choices=ESTADOS, default="abierto")

    class Meta:
        db_table = "vg_compras_borrador"

    def __str__(self):
        return f"Borrador de compra #{self.pk}"


class VGDetalleCompraBorrador(models.Model):
    borrador = models.ForeignKey(VGCompraBorrador, on_delete=models.CASCADE, related_name="detalles")
    ingrediente = models.ForeignKey(
        VGIngrediente, on_delete=models.PROTECT, related_name="detalles_compra_borrador",
    )
    cantidad = models.DecimalField(max_digits=10, decimal_places=2)
    # 6 decimales, no 2 (igual que VGAbonoCompra.monto/VGGasto.monto) — esta
    # linea se puede cargar en bolivares (ver admin_compra_borrador_agregar_view)
    # y convertir con la tasa BCV del dia; con 2 decimales el redondeo perdia
    # bolivares al reconvertir para mostrarla despues.
    precio_total = models.DecimalField(
        max_digits=14, decimal_places=6,
        help_text="Lo pagado por esa cantidad de ese ingrediente, según la factura del proveedor.",
    )
    # Tasa BCV congelada al momento de AGREGAR esta linea al borrador (no al
    # confirmar el lote completo): si se cargo en bolivares, esta es la tasa
    # que reconstruye exactamente ese monto en bs sin importar que el BCV
    # cambie despues, incluso entre lineas agregadas en dias distintos.
    tasa_cambio_referencia = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    creado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
    )
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "vg_detalle_compra_borrador"

    @property
    def costo_unitario(self):
        return (self.precio_total / self.cantidad) if self.cantidad else Decimal("0")

    def __str__(self):
        return f"{self.ingrediente} x {self.cantidad}"


class VGAbonoCompra(models.Model):
    """
    Pago del restaurante A un proveedor por una VGCompra (egreso). Es un modelo aparte
    de VGPago a propósito: VGPago representa dinero que ENTRA a caja y alimenta el
    cuadre de caja diario (reportes.py); mezclar egresos ahí contaminaría ese reporte.
    """
    compra = models.ForeignKey(VGCompra, on_delete=models.PROTECT, related_name="abonos")
    # 6 decimales, no 2 (igual que VGGasto.monto/VGAbonoGasto.monto) — un abono
    # se puede pagar en bolivares y convertir a dolares con la tasa BCV del dia
    # (ver compra_abono_view); con 2 decimales el redondeo perdia bolivares al
    # reconvertir para mostrarlo despues (mismo bug reportado 2026-09 para gastos).
    monto = models.DecimalField(max_digits=14, decimal_places=6)
    metodo_pago = models.ForeignKey(
        VGMetodoPago, on_delete=models.PROTECT, related_name="abonos_compra",
    )
    referencia = models.CharField(max_length=100, blank=True)
    # Momento EXACTO en que se registro el abono en el sistema (automatico, no se edita).
    fecha_pago = models.DateTimeField(auto_now_add=True)
    # Dia en que de verdad se pago (lo elige quien lo registra); es la fecha que usan la caja, el
    # banco y la conciliacion. Ver VGAbonoGasto.fecha_abono.
    fecha_abono = models.DateField(default=hoy_local)
    creado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
    )
    tasa_cambio_referencia = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    # True cuando quien pago escribio SU tasa (la que le cobro el proveedor o con la que
    # compro los Bs en el banco) en vez de la de la factura/BCV. Los Bs de este abono son
    # monto * esa tasa y NO se tocan despues, aunque no cuadren con la tasa de la factura:
    # lo que cuenta es lo que de verdad salio del banco.
    tasa_manual = models.BooleanField(default=False)

    class Meta:
        db_table = "vg_abonos_compra"

    def __str__(self):
        return f"Abono {self.monto} — Compra #{self.compra_id}"


class VGNotaCreditoCompra(VGAuditoria):
    """
    Nota de credito de un PROVEEDOR sobre una factura de compra (VGCompra): baja lo
    que se le debe cuando la factura se cargo con un monto equivocado (o el proveedor
    rebaja el precio) y hay que justificar ese ajuste con un documento. No tiene nada
    que ver con VGNotaCredito (devoluciones de VENTAS a clientes).

    Solo baja la deuda: total y saldo_pendiente de la compra bajan por `monto`, que
    nunca puede superar el saldo pendiente (si ya se pago, no hay a quien rebajarle).
    No toca el inventario ni los costos de los ingredientes (el total a pagar de una
    compra se escribe aparte de sus lineas) ni los abonos ya hechos. Se puede anular
    (con motivo): devuelve el monto al total y al saldo. monto_bs guarda cuantos
    bolivares se restaron de total_bs_factura (null si la compra no lo usa), para
    poder revertirlo exacto.
    """
    ESTADOS = [("vigente", "Vigente"), ("anulada", "Anulada")]
    compra = models.ForeignKey(VGCompra, on_delete=models.PROTECT, related_name="notas_credito")
    numero = models.PositiveIntegerField(unique=True, help_text="Correlativo interno, serie 'NC_COMPRA'.")
    numero_documento_proveedor = models.CharField(
        max_length=100, blank=True, help_text="Numero de la nota de credito que emitio el proveedor (si la trae).",
    )
    fecha = models.DateField(help_text="Fecha de la nota de credito.")
    monto = models.DecimalField(max_digits=14, decimal_places=6)
    monto_bs = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    tasa_cambio_referencia = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    motivo = models.CharField(max_length=255)
    estado = models.CharField(max_length=10, choices=ESTADOS, default="vigente")
    motivo_anulacion = models.CharField(max_length=255, blank=True)
    fecha_anulacion = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "vg_notas_credito_compra"
        verbose_name = "Nota de credito de compra"
        verbose_name_plural = "Notas de credito de compra"
        ordering = ["-numero"]

    def __str__(self):
        return f"NCC-{self.numero:06d} — Compra #{self.compra_id} (${self.monto})"


class VGAnulacionCompra(VGAuditoria):
    """
    Auditoría OBLIGATORIA de cada factura de compra que se anula (ver compras_anulacion.py): quién, cuándo
    y por qué, qué advertencias vio y aceptó, cuánto stock se devolvió ingrediente por ingrediente, qué
    pasó con el dinero ya pagado y qué vínculos de conciliación se deshicieron. El motivo nunca va vacío.
    """
    compra = models.ForeignKey(VGCompra, on_delete=models.CASCADE, related_name="anulaciones")
    motivo = models.TextField()
    total_compra = models.DecimalField(max_digits=14, decimal_places=6)
    saldo_pendiente = models.DecimalField(max_digits=14, decimal_places=6, default=0)
    estado_pago = models.CharField(max_length=20, blank=True)
    # [{ingrediente_id, nombre, unidad, cantidad, stock_antes, stock_despues}]
    stock_revertido = models.JSONField(default=list, blank=True)
    abonos_afectados = models.PositiveIntegerField(default=0)
    # Dólares ya pagados que "vuelven" al banco/caja.
    monto_usd_afectado = models.DecimalField(max_digits=14, decimal_places=6, default=0)
    # [{cuenta, metodo, abonos, usd, bs}] — lo que recupera cada cuenta.
    efecto_cuentas = models.JSONField(default=list, blank=True)
    # [{codigo, mensaje}] — las advertencias que la persona vio y aceptó.
    advertencias_aceptadas = models.JSONField(default=list, blank=True)
    # [{movimiento_id, cuenta, fecha, monto, referencia}] — movimientos del banco que quedaron sin ese vínculo.
    vinculos_deshechos = models.JSONField(default=list, blank=True)

    class Meta:
        db_table = "vg_anulaciones_compra"
        verbose_name = "Anulación de compra"
        verbose_name_plural = "Anulaciones de compra"
        ordering = ["-fecha_creacion"]

    def __str__(self):
        return f"Anulación compra #{self.compra_id}: {self.motivo[:40]}"


class VGHistorialCostoIngrediente(VGAuditoria):
    """
    Cada vez que cambia el costo de un ingrediente (el que ven los reportes y las recetas, ver
    api_views._costo_unitario_efectivo) queda una fila: costo anterior y nuevo, de donde vino el cambio y
    quien lo hizo (ver costos_historial.py, que lo registra desde una senal de VGIngrediente, asi que cubre
    cualquier via: lote manual, Excel, edicion del ingrediente...). Si la variacion supera el umbral de
    VGConfiguracionCosteo.alerta_variacion_costo_pct la fila es una ALERTA que alguien debe revisar: es la
    forma de notar a tiempo un precio mal cargado antes de que dane el costo de las recetas.
    """
    ingrediente = models.ForeignKey(VGIngrediente, on_delete=models.CASCADE, related_name="historial_costos")
    costo_anterior = models.DecimalField(max_digits=16, decimal_places=6)
    costo_nuevo = models.DecimalField(max_digits=16, decimal_places=6)
    # (nuevo - anterior) / anterior x 100; null cuando no habia costo anterior (ingrediente nuevo).
    variacion_pct = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    origen = models.CharField(max_length=80, blank=True)
    compra = models.ForeignKey(
        VGCompra, on_delete=models.SET_NULL, null=True, blank=True, related_name="historial_costos",
    )
    es_alerta = models.BooleanField(default=False)
    revisada = models.BooleanField(default=False)
    revisada_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="costos_revisados",
    )
    fecha_revision = models.DateTimeField(null=True, blank=True)
    nota_revision = models.CharField(max_length=255, blank=True)

    class Meta:
        db_table = "vg_historial_costos_ingrediente"
        verbose_name = "Cambio de costo de ingrediente"
        verbose_name_plural = "Cambios de costo de ingredientes"
        ordering = ["-fecha_creacion", "-id"]
        indexes = [models.Index(fields=["es_alerta", "revisada"])]

    def __str__(self):
        return f"{self.ingrediente_id}: {self.costo_anterior} -> {self.costo_nuevo}"


class VGMovimientoInventario(models.Model):
    TIPOS = [
        ("entrada", "Entrada"),
        ("salida", "Salida"),
        ("ajuste", "Ajuste"),
    ]
    ingrediente = models.ForeignKey(VGIngrediente, on_delete=models.PROTECT, related_name="movimientos")
    tipo_movimiento = models.CharField(max_length=10, choices=TIPOS)
    cantidad = models.DecimalField(max_digits=10, decimal_places=2)
    motivo = models.CharField(max_length=255, blank=True)
    id_referencia = models.PositiveIntegerField(null=True, blank=True)
    compra = models.ForeignKey(
        VGCompra, on_delete=models.SET_NULL, null=True, blank=True, related_name="movimientos",
        help_text="Lote de compra que originó este movimiento (solo entradas ligadas a una compra documentada).",
    )
    fecha_movimiento = models.DateTimeField(auto_now_add=True)
    creado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
    )

    class Meta:
        db_table = "vg_movimientos_inventario"

    def __str__(self):
        return f"{self.tipo_movimiento} — {self.ingrediente} ({self.cantidad})"


class VGComidaEmpleados(VGAuditoria):
    """
    Comida que se prepara para los empleados: no se vende ni se factura, solo descuenta del inventario los
    ingredientes de una receta, una subreceta o un ingrediente suelto (ver comida_empleados_views). Cada
    ingrediente descontado queda en VGDetalleComidaEmpleados con su cantidad y su costo de ese momento, para
    poder anularla reponiendo exactamente lo descontado aunque la receta cambie despues.
    """
    TIPOS_ORIGEN = [("receta", "Receta"), ("subreceta", "Subreceta"), ("ingrediente", "Ingrediente")]
    TURNOS = [("desayuno", "Desayuno"), ("almuerzo", "Almuerzo"), ("cena", "Cena"), ("otro", "Otro")]
    ESTADOS = [("registrada", "Registrada"), ("anulada", "Anulada")]

    fecha = models.DateField()
    turno = models.CharField(max_length=10, choices=TURNOS, blank=True)
    tipo_origen = models.CharField(max_length=12, choices=TIPOS_ORIGEN)
    receta = models.ForeignKey(VGProducto, on_delete=models.SET_NULL, null=True, blank=True, related_name="comidas_empleados")
    subreceta = models.ForeignKey("VGPreparacion", on_delete=models.SET_NULL, null=True, blank=True, related_name="comidas_empleados")
    ingrediente = models.ForeignKey(VGIngrediente, on_delete=models.SET_NULL, null=True, blank=True, related_name="comidas_empleados")
    nombre_origen = models.CharField(max_length=150, help_text="Nombre de lo que se uso, tal como se llamaba al registrarla.")
    cantidad = models.DecimalField(max_digits=10, decimal_places=2, help_text="Porciones (receta) o cantidad en la unidad de la subreceta/ingrediente.")
    unidad = models.CharField(max_length=15, help_text="'porciones' para una receta; g/ml/unidad para una subreceta o un ingrediente.")
    nota = models.CharField(max_length=255, blank=True)
    estado = models.CharField(max_length=12, choices=ESTADOS, default="registrada")
    costo_total = models.DecimalField(max_digits=14, decimal_places=4, default=0, help_text="USD, congelado al registrarla.")
    tasa_cambio_referencia = models.DecimalField(max_digits=14, decimal_places=4, null=True, blank=True)
    anulada_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="comidas_empleados_anuladas",
    )
    fecha_anulacion = models.DateTimeField(null=True, blank=True)
    motivo_anulacion = models.CharField(max_length=255, blank=True)

    class Meta:
        db_table = "vg_comidas_empleados"
        ordering = ["-fecha", "-id"]
        verbose_name = "Comida de empleados"
        verbose_name_plural = "Comidas de empleados"

    def __str__(self):
        return f"Comida de empleados #{self.pk} — {self.nombre_origen} ({self.fecha})"


class VGDetalleComidaEmpleados(models.Model):
    comida = models.ForeignKey(VGComidaEmpleados, on_delete=models.CASCADE, related_name="detalles")
    ingrediente = models.ForeignKey(VGIngrediente, on_delete=models.PROTECT, related_name="detalles_comida_empleados")
    cantidad = models.DecimalField(max_digits=12, decimal_places=2)
    costo_unitario = models.DecimalField(max_digits=14, decimal_places=6, default=0)

    class Meta:
        db_table = "vg_detalle_comida_empleados"

    def __str__(self):
        return f"{self.ingrediente} x {self.cantidad}"


class VGCierreInventario(VGAuditoria):
    """
    Cierre mensual del modulo de ajuste de inventario (ver VGAjusteInventario):
    una vez creado el cierre de un anio/mes, ese mes queda de solo lectura —
    ya no se pueden crear ni editar ajustes para el (ver
    ajustes_inventario_views._mes_cerrado).
    """
    anio = models.PositiveIntegerField()
    mes = models.PositiveSmallIntegerField()
    fecha_cierre = models.DateTimeField(auto_now_add=True)
    notas = models.TextField(blank=True)

    class Meta:
        db_table = "vg_cierres_inventario"
        constraints = [
            models.UniqueConstraint(fields=["anio", "mes"], name="unico_cierre_inventario_por_mes"),
        ]
        ordering = ["-anio", "-mes"]

    def __str__(self):
        return f"Cierre inventario {self.mes:02d}/{self.anio}"


class VGAjusteInventario(VGAuditoria):
    """
    Cabecera de una "hoja" de ajuste de inventario — el `id` de este registro ES
    el "numero de nota" que ve el analista. Cada hoja agrupa los ajustes de una
    misma tarea (ej. "Conteo cocina"); un mismo dia puede tener varias. El
    `titulo` es opcional: sin el, la pantalla muestra "Ajuste #id".

    `estado='confirmado'` no significa que la hoja este cerrada a mas ediciones:
    solo indica que ya tiene al menos una linea aplicada al stock (ver
    VGDetalleAjusteInventario.aplicado) — la hoja sigue disponible para
    agregarle mas lineas despues, hasta que se cierre el mes completo (ver
    VGCierreInventario).
    """
    ESTADOS = [("abierto", "Abierto"), ("confirmado", "Confirmado")]
    estado = models.CharField(max_length=20, choices=ESTADOS, default="abierto")
    anio = models.PositiveIntegerField()
    mes = models.PositiveSmallIntegerField()
    titulo = models.CharField(max_length=120, blank=True)
    notas = models.TextField(blank=True)

    class Meta:
        db_table = "vg_ajustes_inventario"
        ordering = ["-fecha_creacion"]

    def __str__(self):
        return f"Ajuste de inventario #{self.pk} — {self.mes:02d}/{self.anio}"


class VGDetalleAjusteInventario(models.Model):
    TIPOS = [("suma", "Suma al stock"), ("resta", "Resta al stock")]
    ajuste = models.ForeignKey(VGAjusteInventario, on_delete=models.CASCADE, related_name="detalles")
    ingrediente = models.ForeignKey(
        VGIngrediente, on_delete=models.PROTECT, related_name="detalles_ajuste_inventario",
    )
    tipo = models.CharField(max_length=10, choices=TIPOS)
    cantidad = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    motivo = models.CharField(max_length=255, blank=True)
    # Cuanto de `cantidad` ya fue efectivamente aplicado al stock_actual — al
    # guardar el ajuste (ver admin_ajuste_inventario_guardar_view) queda igual
    # a `cantidad`; si el analista despues edita la cantidad de una linea ya
    # aplicada, la diferencia entre ambas es el delta que se vuelve a aplicar,
    # sin revertir ni reprocesar lo que ya se habia movido (para no perder
    # trazabilidad frente a VGMovimientoInventario).
    cantidad_aplicada = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    aplicado = models.BooleanField(default=False)
    creado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
    )
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "vg_detalle_ajuste_inventario"

    def __str__(self):
        return f"{self.tipo} {self.cantidad} — {self.ingrediente} (ajuste #{self.ajuste_id})"


# ---------------------------------------------------------------------------
# Pedidos y pagos
# ---------------------------------------------------------------------------
class VGZonaDelivery(VGAuditoria):
    """
    Tarifa de delivery por zona (Cerca / Media / Lejos, o los sectores que el negocio
    quiera). Al registrar un pedido delivery se elige una zona y su tarifa se copia al
    pedido como `cargo_delivery` (ver VGPedido): cambiar la tarifa aqui no toca los
    pedidos ya registrados.
    """
    nombre = models.CharField(max_length=80, unique=True)
    tarifa = models.DecimalField(
        max_digits=10, decimal_places=2, default=0, validators=[MinValueValidator(0)],
        help_text="Tarifa en dolares que se cobra por defecto en esta zona.",
    )
    activo = models.BooleanField(
        default=True, help_text="Una zona inactiva no se ofrece al registrar pedidos nuevos.",
    )
    orden = models.PositiveSmallIntegerField(default=0, help_text="Orden en que se muestran las zonas.")

    class Meta:
        db_table = "vg_zonas_delivery"
        ordering = ["orden", "nombre"]

    def __str__(self):
        return f"{self.nombre} (${self.tarifa})"


class VGServicioAdicional(VGAuditoria):
    """
    Servicio adicional que se le cobra al cliente junto con su pedido (descorche, decoración, alquiler de salón,
    torta de cumpleaños...). Lo crea el administrador o el contador. No es un producto ni un ingrediente: no sale
    en cocina, no descuenta inventario y no lleva IVA, así que lo que se cobra es una entrada neta (100 % de
    ganancia, sin costo de ventas). El precio es siempre el del catálogo, en dólares; cambiarlo aquí no toca los
    pedidos ya registrados (cada línea guarda el precio con el que se cobró, ver VGPedidoServicio). No se borra:
    se desactiva, y deja de ofrecerse en los pedidos nuevos.
    """
    nombre = models.CharField(max_length=120, unique=True)
    descripcion = models.CharField(max_length=255, blank=True)
    precio = models.DecimalField(
        max_digits=10, decimal_places=2, validators=[MinValueValidator(0)],
        help_text="Precio en dólares que se cobra por cada vez que se agrega a un pedido.",
    )
    activo = models.BooleanField(default=True, help_text="Un servicio inactivo no se ofrece en los pedidos nuevos.")
    orden = models.PositiveSmallIntegerField(default=0, help_text="Orden en que se muestran los servicios.")

    class Meta:
        db_table = "vg_servicios_adicionales"
        verbose_name = "Servicio adicional"
        verbose_name_plural = "Servicios adicionales"
        ordering = ["orden", "nombre"]

    def __str__(self):
        return f"{self.nombre} (${self.precio})"


class VGPedido(VGAuditoria):
    TIPOS = [
        ("local", "Local"),
        ("llevar", "Para llevar"),
        ("delivery", "Delivery"),
    ]
    ESTADOS = [
        ("pendiente", "Pendiente"),
        ("en_preparacion", "En preparación"),
        ("listo", "Listo"),
        ("entregado", "Entregado"),
        ("pagado", "Pagado"),
        ("cancelado", "Cancelado"),
    ]
    mesa = models.ForeignKey(VGMesa, on_delete=models.SET_NULL, null=True, blank=True, related_name="pedidos")
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="pedidos_atendidos",
    )
    cliente = models.ForeignKey(VGCliente, on_delete=models.SET_NULL, null=True, blank=True, related_name="pedidos")
    grupo_pedido = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="rondas",
        help_text="Vincula las rondas de delivery o para llevar al pedido original.",
    )
    nota_credito_origen = models.ForeignKey(
        "sevens.VGNotaCredito", on_delete=models.SET_NULL, null=True, blank=True, related_name="pedidos_reabiertos",
        help_text="Si no es None, este pedido nació de una devolución (ver devoluciones_views.revertir_y_reabrir_pedido): no debe pedir mesa y Cobro debe mostrarlo con una insignia de devolución en vez de un número de mesa.",
    )
    tipo_pedido = models.CharField(max_length=10, choices=TIPOS, default="local")
    estado = models.CharField(max_length=20, choices=ESTADOS, default="pendiente")
    fecha_inicio_preparacion = models.DateTimeField(
        null=True, blank=True,
        help_text="Momento en que el pedido pasó a 'en_preparacion' (manual o al volver desde 'listo'). Base para el avance automático a 'listo' pasados los minutos configurados — ver _avanzar_pedidos_en_preparacion_vencidos en api_views.py.",
    )
    fecha_listo = models.DateTimeField(
        null=True, blank=True,
        help_text="Momento en que el pedido pasó a 'listo' (manual o automático). Base para el avance automático a 'entregado' pasados los minutos configurados — ver _avanzar_pedidos_listos_vencidos en api_views.py.",
    )
    subtotal = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    impuesto = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    descuento = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    propina = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    cargo_servicios = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        help_text="Suma de los servicios adicionales del pedido (ver VGPedidoServicio). Ya esta sumado en `total`; no son productos, asi que no salen en cocina ni descuentan inventario ni llevan IVA.",
    )
    cargo_delivery = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        help_text="Lo que se cobra por el envio (ingreso del restaurante). Ya esta sumado en `total`; NO es un producto ni un ingrediente, asi que no sale en cocina ni en los reportes de productos y margen. Solo se cobra una vez por delivery: las rondas no lo repiten.",
    )
    zona_delivery = models.ForeignKey(
        VGZonaDelivery, on_delete=models.SET_NULL, null=True, blank=True, related_name="pedidos",
    )
    zona_delivery_nombre = models.CharField(
        max_length=80, blank=True,
        help_text="Nombre de la zona al momento de registrar el pedido (queda aunque despues se renombre o se borre la zona).",
    )
    tarifa_delivery = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Tarifa de la zona cuando se registro el pedido. Si cargo_delivery es distinto, la cajera lo cambio a mano.",
    )
    total = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    notas = models.TextField(blank=True)

    class Meta:
        db_table = "vg_pedidos"

    def __str__(self):
        return f"Pedido #{self.pk}"


class VGPedidoServicio(models.Model):
    """
    Un servicio adicional agregado a un pedido (ver VGServicioAdicional). Un pedido puede llevar varios, y el mismo
    servicio puede agregarse más de una vez (cantidad). Guarda el nombre y el precio del catálogo del momento en que
    se agregó, para que cambiar o desactivar el servicio después no altere lo ya cobrado.
    """
    pedido = models.ForeignKey(VGPedido, on_delete=models.CASCADE, related_name="servicios")
    servicio = models.ForeignKey(
        VGServicioAdicional, on_delete=models.PROTECT, null=True, blank=True, related_name="pedidos_servicio",
    )
    nombre = models.CharField(max_length=120)
    cantidad = models.PositiveSmallIntegerField(default=1)
    precio_unitario = models.DecimalField(max_digits=10, decimal_places=2)
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    class Meta:
        db_table = "vg_pedido_servicios"
        ordering = ["id"]

    def __str__(self):
        return f"{self.cantidad}x {self.nombre} — Pedido #{self.pedido_id}"


class VGEnvioPedido(VGAuditoria):
    pedido = models.ForeignKey(VGPedido, on_delete=models.CASCADE, related_name="envios_adicionales")
    solicitud = models.UUIDField()
    notas = models.TextField(blank=True)

    class Meta:
        db_table = "vg_envios_pedido"
        constraints = [
            models.UniqueConstraint(fields=["pedido", "solicitud"], name="vg_envio_pedido_solicitud_unica"),
        ]


class VGDetallePedido(models.Model):
    ESTADOS = [
        ("pendiente", "Pendiente"),
        ("en_preparacion", "En preparación"),
        ("listo", "Listo"),
        ("entregado", "Entregado"),
    ]
    pedido = models.ForeignKey(VGPedido, on_delete=models.CASCADE, related_name="detalles")
    envio = models.ForeignKey(VGEnvioPedido, on_delete=models.SET_NULL, null=True, blank=True, related_name="detalles")
    producto = models.ForeignKey(VGProducto, on_delete=models.PROTECT, related_name="detalles_pedido")
    cantidad = models.PositiveSmallIntegerField(default=1)
    precio_unitario = models.DecimalField(
        max_digits=10, decimal_places=2,
        help_text="Precio por unidad, o precio por kilogramo si producto.venta_por_peso.",
    )
    peso_gramos = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Gramos vendidos cuando producto.venta_por_peso está activo (ej: 250.00). Vacío para productos por unidad.",
    )
    grupo_armado = models.PositiveSmallIntegerField(
        null=True, blank=True,
        help_text="Agrupa varias líneas de este mismo pedido en un 'plato armado' (ej: carne + guarniciones). Sin agrupar si está vacío.",
    )
    costo_unitario_venta = models.DecimalField(
        max_digits=12, decimal_places=4, null=True, blank=True,
        help_text="Costo de receta por unidad (o por kg si venta_por_peso), congelado en el momento del cobro con los costos de ingredientes vigentes ese día. Vacío para pedidos cobrados antes de que este campo existiera — el reporte de margen cae al costo actual para esos casos.",
    )
    margen_produccion_pct_venta = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True,
        help_text="Margen de producción (VGConfiguracionCosteo.rendimiento_receta_pct) vigente en el momento del cobro, congelado junto a costo_unitario_venta. Permite separar el costo puro de receta del margen y sumarlo sin contarlo dos veces. Vacío para ventas cobradas antes de que existiera.",
    )
    estado = models.CharField(max_length=20, choices=ESTADOS, default="pendiente")
    notas = models.CharField(max_length=255, blank=True)

    class Meta:
        db_table = "vg_detalle_pedidos"

    @property
    def subtotal(self):
        # Redondeado a centavos por linea (no solo el total del pedido): es el mismo importe que lleva la
        # linea de la cuenta del cliente y de la nota de entrega, asi todas suman exactamente lo mismo.
        peso_factor = (self.peso_gramos / Decimal("1000")) if self.peso_gramos else Decimal("1")
        return (self.cantidad * self.precio_unitario * peso_factor).quantize(Decimal("0.01"))

    def __str__(self):
        return f"{self.producto} x {self.cantidad}"


class VGAjustePedido(VGAuditoria):
    """
    Auditoría de un ajuste manual a un pedido ya en curso: quitar un item
    (completo o solo parte de la cantidad) o moverlo a otra mesa — para
    cuando el mesero se equivocó y ya es tarde para que él mismo lo corrija
    desde su propio flujo (ver pedido_detalle_eliminar_view/
    pedido_detalle_mover_view en api_views.py). El motivo es obligatorio a
    propósito, igual que VGCorreccionMetodoPago: es lo que deja un rastro
    auditable de por qué se tocó el pedido de otra persona, no solo que se
    tocó.

    El VGDetallePedido ajustado puede terminar borrado (eliminacion) o con
    otro pedido dueño (movido), así que acá se guarda una foto de sus datos
    al momento del ajuste — producto_nombre, cantidad_ajustada, mesa_origen/
    destino — en vez de una FK viva a algo que puede dejar de existir o de
    tener sentido después.
    """
    TIPOS = [
        ("eliminacion", "Item eliminado"),
        ("reduccion", "Cantidad reducida"),
        ("movido", "Movido a otra mesa"),
        ("cambio_cuenta", "Movido a otra cuenta"),
    ]
    pedido = models.ForeignKey(
        VGPedido, on_delete=models.SET_NULL, null=True, blank=True, related_name="ajustes",
    )
    tipo = models.CharField(max_length=20, choices=TIPOS)
    producto_nombre = models.CharField(max_length=150)
    cantidad_ajustada = models.PositiveSmallIntegerField()
    mesa_origen = models.PositiveIntegerField(null=True, blank=True)
    mesa_destino = models.PositiveIntegerField(null=True, blank=True)
    cuenta_origen = models.PositiveBigIntegerField(null=True, blank=True)
    cuenta_destino = models.PositiveBigIntegerField(null=True, blank=True)
    motivo = models.CharField(max_length=255)

    class Meta:
        db_table = "vg_ajustes_pedido"
        verbose_name = "Ajuste de pedido"
        verbose_name_plural = "Ajustes de pedido"
        ordering = ["-fecha_creacion"]

    def __str__(self):
        return f"{self.get_tipo_display()} — {self.producto_nombre} x{self.cantidad_ajustada}"


class VGDetallePedidoAdicional(models.Model):
    """
    Un adicional (VGPreparacion con es_adicional=True) que el mesero agregó a una
    línea de pedido, ej. "2 porciones de queso extra" sobre un plato — cantidad cuenta
    lotes/porciones del adicional, no gramos (ver _compute_addon_sale_price, que precia
    el lote completo de la receta, no por gramo). El precio_unitario se guarda como
    snapshot del precio de venta calculado al momento del pedido, para que un cambio
    posterior de costo/margen no altere pedidos ya facturados.
    """
    detalle_pedido = models.ForeignKey(VGDetallePedido, on_delete=models.CASCADE, related_name="adicionales")
    preparacion = models.ForeignKey(VGPreparacion, on_delete=models.PROTECT, related_name="usado_en_pedidos")
    cantidad = models.PositiveSmallIntegerField(default=1)
    precio_unitario = models.DecimalField(max_digits=10, decimal_places=2)

    class Meta:
        db_table = "vg_detalle_pedido_adicional"
        verbose_name = "Adicional de pedido"
        verbose_name_plural = "Adicionales de pedido"

    @property
    def subtotal(self):
        return self.cantidad * self.precio_unitario

    def __str__(self):
        return f"{self.preparacion} x {self.cantidad}"


class VGDetallePedidoOpcion(models.Model):
    """
    La opción elegida (de un VGGrupoOpcionProducto) para una línea de pedido,
    ej. "Acompañante: Arepas" sobre una sopa de costilla. grupo_nombre se
    guarda como snapshot (por si el grupo se renombra/borra después) igual
    que precio_unitario, que ya viene multiplicado por la cantidad/peso de la
    línea (el total que corresponde a esta elección en este pedido, no un
    precio unitario suelto que haya que volver a escalar al mostrarlo).

    Exactamente uno de preparacion/producto está definido: preparacion para el
    modo curado de siempre (grupo ligado a una subreceta específica, ej.
    arepas/casabe); producto cuando la elección viene de un grupo dinámico
    (categoria_opciones en VGGrupoOpcionProducto, ej. "elige 2 guarniciones de
    lo que haya disponible"). Guardar el producto elegido, y no solo su
    subreceta, deja que la impresión de comandas ruquee esa línea a la
    impresora de SU categoría (ej. Cocina) en vez de la del plato principal
    (ej. Parrilla) — ver impresion_termica.py.
    """
    detalle_pedido = models.ForeignKey(VGDetallePedido, on_delete=models.CASCADE, related_name="opciones")
    grupo_nombre = models.CharField(max_length=100)
    grupo = models.ForeignKey(
        VGGrupoOpcionProducto, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="detalles_elegidos",
        help_text="Referencia viva al grupo (además del snapshot grupo_nombre) para poder leer su configuración vigente, ej. gramos_base_racion, al momento de descontar inventario.",
    )
    preparacion = models.ForeignKey(
        VGPreparacion, on_delete=models.PROTECT, null=True, blank=True, related_name="usado_en_pedidos_opcion",
    )
    producto = models.ForeignKey(
        VGProducto, on_delete=models.PROTECT, null=True, blank=True, related_name="usado_en_pedidos_opcion",
    )
    precio_unitario = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    class Meta:
        db_table = "vg_detalle_pedido_opcion"
        verbose_name = "Opción elegida de pedido"
        verbose_name_plural = "Opciones elegidas de pedido"
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(preparacion__isnull=False, producto__isnull=True)
                    | models.Q(preparacion__isnull=True, producto__isnull=False)
                ),
                name="detalle_pedido_opcion_un_solo_origen",
            ),
        ]

    @property
    def subtotal(self):
        return self.precio_unitario

    @property
    def nombre(self):
        return self.producto.nombre if self.producto_id else self.preparacion.nombre

    def __str__(self):
        return f"{self.grupo_nombre}: {self.nombre}"


# ---------------------------------------------------------------------------
# Promociones y recomendaciones del chef
# ---------------------------------------------------------------------------
class VGPromocion(VGAuditoria):
    TIPOS_DESCUENTO = [
        ("porcentaje", "Porcentaje"),
        ("monto_fijo", "Monto fijo"),
    ]
    titulo = models.CharField(max_length=150)
    descripcion = models.TextField(blank=True)
    producto = models.ForeignKey(
        VGProducto, on_delete=models.SET_NULL, null=True, blank=True, related_name="promociones",
    )
    imagen_url = models.URLField(blank=True)
    tipo_descuento = models.CharField(max_length=20, choices=TIPOS_DESCUENTO, default="porcentaje")
    valor_descuento = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)])
    duracion_dias = models.PositiveIntegerField(
        default=1, validators=[MinValueValidator(1)],
        help_text="Cantidad de días que el analista definió para la promoción, contados desde fecha_inicio.",
    )
    fecha_inicio = models.DateField()
    fecha_fin = models.DateField(
        null=True, blank=True,
        help_text="Calculada como fecha_inicio + duracion_dias.",
    )
    activo = models.BooleanField(default=True)

    class Meta:
        db_table = "vg_promociones"
        verbose_name = "Promoción"
        verbose_name_plural = "Promociones"

    def __str__(self):
        return self.titulo


class VGRecomendacionChef(VGAuditoria):
    producto = models.ForeignKey(
        VGProducto, on_delete=models.CASCADE, related_name="recomendaciones_chef",
    )
    comentario_chef = models.TextField(blank=True)
    imagen_url = models.URLField(blank=True)
    fecha = models.DateField(help_text="Día para el que aplica esta recomendación.")
    activo = models.BooleanField(default=True)

    class Meta:
        db_table = "vg_recomendaciones_chef"
        verbose_name = "Recomendación del chef"
        verbose_name_plural = "Recomendaciones del chef"
        constraints = [
            models.UniqueConstraint(
                fields=["producto", "fecha"], name="uniq_recomendacion_producto_fecha",
            ),
        ]

    def __str__(self):
        return f"{self.producto} — {self.fecha}"


# ---------------------------------------------------------------------------
# Tasa de cambio (BCV)
# ---------------------------------------------------------------------------
class VGTasaCambio(models.Model):
    """
    Cache de la tasa oficial BCV (Bs. por USD). Se guarda una fila por día;
    tasa_cambio.obtener_tasa_actual() la refresca sola contra un proveedor
    externo cuando la última fila queda vieja, así no hay que consultar la
    fuente externa en cada request.
    """
    fecha = models.DateField(unique=True)
    tasa = models.DecimalField(max_digits=10, decimal_places=4, validators=[MinValueValidator(0)])
    fuente = models.CharField(max_length=50, default="BCV")
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "vg_tasas_cambio"
        verbose_name = "Tasa de cambio"
        verbose_name_plural = "Tasas de cambio"
        ordering = ["-fecha"]

    def __str__(self):
        return f"{self.fecha} — Bs. {self.tasa}/USD"


class VGPago(models.Model):
    """
    Un pago está ligado a UNO de estos tres orígenes — nunca a más de uno:
    un VGPedido (cobro directo antiguo, ya no se genera para pedidos nuevos
    pero se conserva para el histórico), una VGFactura (abono de cuentas por
    cobrar) o una VGNotaEntrega (abono de una nota de entrega — mismo
    mecanismo de abonos que una factura, ver nota_entrega_abono_view). Así
    el mismo modelo sirve de abono para los tres flujos sin duplicar lógica,
    y el cuadre de caja diario (sevens/reportes.py) sigue sumando por
    fecha/método sin importar el origen del pago.

    monto usa 6 decimales (no 2), igual que VGIngresoExtra.monto: con la
    tasa BCV actual (por encima de Bs 800/$), redondear a centavos de dolar
    equivale a redondear en saltos de varios bolivares al convertir un pago
    en bolivares — ver nota_entrega_abono_view/factura_abono_view, que
    redondean la conversion a este mismo nivel de precision. saldo_pendiente
    en VGNotaEntrega/VGFactura se queda en 2 decimales a proposito (el
    monto de una venta es siempre un dolar "limpio", nunca tiene sentido en
    fracciones de centavo) — esas vistas redondean el saldo resultante a 2
    decimales despues de restar, para que un pago con precision de 6
    decimales nunca deje un residuo de centavos de centavo pendiente.
    """
    ESTADOS = [
        ("completado", "Completado"),
        ("anulado", "Anulado"),
    ]
    pedido = models.ForeignKey(
        VGPedido, on_delete=models.PROTECT, null=True, blank=True, related_name="pagos",
    )
    factura = models.ForeignKey(
        "sevens.VGFactura", on_delete=models.PROTECT, null=True, blank=True, related_name="pagos",
    )
    nota_entrega = models.ForeignKey(
        "sevens.VGNotaEntrega", on_delete=models.PROTECT, null=True, blank=True, related_name="pagos",
    )
    monto = models.DecimalField(max_digits=14, decimal_places=6)
    metodo_pago = models.ForeignKey(
        VGMetodoPago, on_delete=models.PROTECT, related_name="pagos",
    )
    fecha_pago = models.DateTimeField(auto_now_add=True)
    referencia = models.CharField(max_length=100, blank=True)
    estado = models.CharField(max_length=20, choices=ESTADOS, default="completado")
    creado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
    )
    tasa_cambio_referencia = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    monto_bs_original = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    numero_cobro = models.PositiveIntegerField(
        null=True, blank=True, unique=True,
        help_text="Correlativo de la 'nota de cobro' (serie NOTA_COBRO). Visible como COB-000001.",
    )
    saldo_posterior = models.DecimalField(
        max_digits=14, decimal_places=6, null=True, blank=True,
        help_text="Saldo pendiente de la nota (USD) justo después de este abono.",
    )
    lote_pos = models.ForeignKey(
        "sevens.VGLotePOS", on_delete=models.PROTECT, null=True, blank=True, related_name="pagos",
        help_text="Lote de punto de venta al que pertenece este cobro (solo si su metodo_pago es_punto_venta) — ver lotes_pos.asignar_pago_a_lote.",
    )
    liquidacion_cashea = models.ForeignKey(
        "sevens.VGLiquidacionCashea", on_delete=models.PROTECT, null=True, blank=True, related_name="pagos",
        help_text="Liquidación semanal de Cashea que cobró este pago (solo si su metodo_pago es_cashea). Null = Cashea aún nos lo debe.",
    )
    inicial_cashea = models.OneToOneField(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="financiamiento_cashea",
    )
    nota_correccion = models.TextField(
        blank=True, default="",
        help_text="Historial de correcciones de un cobro con Cashea (orden cambiada, cobro anulado y vuelto a registrar): quién, cuándo y por qué.",
    )
    cierre_turno = models.ForeignKey(
        "sevens.VGCierreTurno", on_delete=models.PROTECT, null=True, blank=True, related_name="pagos",
        help_text="Cierre de turno que confirmó este cobro. Null = pendiente de cierre (ver cierre_turno.py); los cobros POS no se cierran aquí sino por su lote.",
    )
    anulado_por_nota_credito = models.ForeignKey(
        "sevens.VGNotaCredito", on_delete=models.SET_NULL, null=True, blank=True, related_name="pagos_revertidos",
        help_text="Si no es None, este pago quedó en estado 'anulado' porque una devolución revirtió el documento al que pertenecía — así el cuadre de caja (reportes.py) deja de contarlo automáticamente al filtrar estado='completado', sin perder de qué cuenta/método salió originalmente.",
    )

    class Meta:
        db_table = "vg_pagos"
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(pedido__isnull=False)
                    | models.Q(factura__isnull=False)
                    | models.Q(nota_entrega__isnull=False)
                ),
                name="pago_tiene_pedido_o_factura_o_nota",
            ),
        ]

    def __str__(self):
        if self.pedido_id:
            return f"Pago {self.monto} — Pedido #{self.pedido_id}"
        return f"Pago {self.monto} — Factura #{self.factura_id}"


class VGImpresoraCaja(VGAuditoria):
    """
    Configuración de la impresora térmica de caja (recibo con detalle y montos que se le
    entrega al cliente al cobrar). A diferencia de las impresoras de cocina —una por
    categoría, ESC/POS crudo por socket directo al puerto 9100, ver
    VGCategoriaProducto.ip_impresora/impresion_termica.py—, esta es una impresora USB
    conectada a la PC de caja y compartida en red vía el "LPD Print Service" de Windows,
    que habla el protocolo LPD/RFC 1179 (ver impresion_lpd.py) en vez de aceptar bytes
    crudos en el socket.

    Se modela como fila única (singleton): la vista de administración siempre lee/edita
    la primera fila (ver obtener_config()), no hace falta elegir "cuál" impresora de caja
    porque solo puede haber una.
    """
    ip = models.CharField(
        max_length=45, blank=True,
        help_text="IP de la PC de caja donde está compartida la impresora.",
    )
    puerto = models.PositiveIntegerField(
        default=515,
        help_text="Puerto del LPD Print Service de Windows (estándar LPD: 515).",
    )
    cola = models.CharField(
        max_length=100, blank=True,
        help_text="Nombre exacto de la cola/impresora tal como quedó compartida en Windows.",
    )
    activo = models.BooleanField(
        default=False,
        help_text="Si está apagado, cobrar un pedido no intenta imprimir el recibo de caja.",
    )

    class Meta:
        db_table = "vg_impresora_caja"
        verbose_name = "Impresora de caja"
        verbose_name_plural = "Impresora de caja"

    def __str__(self):
        return f"Impresora de caja ({self.ip}:{self.puerto})" if self.ip else "Impresora de caja (sin configurar)"

    @classmethod
    def obtener_config(cls):
        return cls.objects.first()


class VGConfiguracionCosteo(VGAuditoria):
    """
    Configuración global de costeo de recetas: fila única (singleton, mismo
    criterio que VGImpresoraCaja.obtener_config()), no una por receta.

    rendimiento_receta_pct es un porcentaje que se le suma al costo bruto
    (suma de ingredientes/subrecetas) de CADA receta de producto (VGRecetaProducto
    — NO de cada subreceta/VGPreparacion, ver _compute_product_recipe_cost y
    _compute_product_unit_cost) para compensar mermas de cocina (ej. una carne
    que pierde peso al cocinarse): costo_con_rendimiento = costo_bruto x
    (1 + rendimiento_receta_pct/100).

    margen_ganancia_defecto_pct es el porcentaje de ganancia que se sugiere por
    defecto al crear un producto nuevo (precio sugerido = costo_con_rendimiento
    x (1 + margen/100)) cuando ese producto no define su propio
    VGProducto.margen_ganancia_pct.
    """
    rendimiento_receta_pct = models.DecimalField(
        max_digits=6, decimal_places=2, default=Decimal('0'),
        help_text="Porcentaje que se suma al costo de CADA receta de producto para compensar mermas de cocina. No aplica a subrecetas.",
    )
    margen_ganancia_defecto_pct = models.DecimalField(
        max_digits=6, decimal_places=2, default=Decimal('50'),
        help_text="Porcentaje de ganancia sugerido por defecto para productos nuevos que no definen su propio margen.",
    )
    alerta_variacion_costo_pct = models.DecimalField(
        max_digits=6, decimal_places=2, default=Decimal('30'),
        help_text=(
            "Si el costo de un ingrediente sube o baja mas que este porcentaje respecto al anterior, el cambio se "
            "marca como alerta de precio para que alguien lo revise (ver VGHistorialCostoIngrediente)."
        ),
    )

    class Meta:
        db_table = "vg_configuracion_costeo"
        verbose_name = "Configuración de costeo"
        verbose_name_plural = "Configuración de costeo"

    def __str__(self):
        return f"Rendimiento {self.rendimiento_receta_pct}% / Margen defecto {self.margen_ganancia_defecto_pct}%"

    @classmethod
    def obtener_config(cls):
        config = cls.objects.first()
        if config is None:
            config = cls.objects.create()
        return config


class VGMovimientoAdelantoCompra(VGAuditoria):
    metodo_pago = models.ForeignKey(VGMetodoPago, on_delete=models.PROTECT)
    fecha_pago = models.DateField(default=hoy_local)
    moneda = models.CharField(max_length=3, choices=VGMetodoPago.MONEDAS)
    importe = models.DecimalField(max_digits=14, decimal_places=2)
    monto = models.DecimalField(max_digits=14, decimal_places=6)
    tasa_cambio_referencia = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    referencia = models.CharField(max_length=100, blank=True)

    class Meta:
        abstract = True


class VGAdelantoCompra(VGMovimientoAdelantoCompra):
    ESTADOS = [
        ('pendiente', 'Pendiente'), ('aplicado', 'Aplicado'),
        ('anulado', 'Anulado por error'), ('reintegrado', 'Reintegrado'),
    ]
    proveedor_nombre = models.CharField(max_length=150)
    proveedor_clave = models.CharField(max_length=450, db_index=True, editable=False)
    observacion = models.CharField(max_length=255, blank=True)
    estado = models.CharField(max_length=15, choices=ESTADOS, default='pendiente')
    compra = models.OneToOneField(
        VGCompra, on_delete=models.PROTECT, related_name='adelanto_aplicado', null=True, blank=True,
    )
    tasa_aplicacion = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    importe_aplicado = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    monto_aplicado_usd = models.DecimalField(max_digits=14, decimal_places=6, null=True, blank=True)
    historial = models.JSONField(default=list, blank=True)

    class Meta:
        db_table = 'vg_adelantos_compra'
        ordering = ['-fecha_pago', '-id']
        indexes = [models.Index(fields=['metodo_pago', 'fecha_pago'], name='idx_adelanto_cuenta_fecha')]


class VGReintegroAdelantoCompra(VGMovimientoAdelantoCompra):
    adelanto = models.OneToOneField(VGAdelantoCompra, on_delete=models.PROTECT, related_name='reintegro')

    class Meta:
        db_table = 'vg_reintegros_adelanto_compra'
        indexes = [models.Index(fields=['metodo_pago', 'fecha_pago'], name='idx_reintegro_cuenta_fecha')]

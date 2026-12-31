import uuid
from django.conf import settings
from django.db import models

class VGSolicitudWeb(models.Model):
    """Una solicitud pública no es un pedido de cocina ni una venta hasta que caja la aprueba."""
    solicitud = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    huella = models.CharField(max_length=64, editable=False)
    cliente_nombre = models.CharField(max_length=80)
    cliente_apellido = models.CharField(max_length=80)
    cliente_cedula = models.CharField(max_length=18)
    cliente_telefono = models.CharField(max_length=25)
    tipo_pedido = models.CharField(max_length=10, choices=[('local','En restaurante'),('llevar','Retiro'),('delivery','Delivery')])
    direccion = models.CharField(max_length=250, blank=True)
    notas = models.CharField(max_length=500, blank=True)
    items = models.JSONField(default=list)
    detalle = models.JSONField(default=list)
    subtotal = models.DecimalField(max_digits=12, decimal_places=2)
    estado = models.CharField(max_length=15, choices=[('pendiente','Pendiente'),('cotizada','Cotizada'),('aceptada','Aceptada'),('rechazada','Rechazada')], default='pendiente', db_index=True)
    cotizacion = models.JSONField(default=dict, blank=True)
    pedido = models.OneToOneField('sevens.VGPedido', null=True, blank=True, on_delete=models.PROTECT, related_name='solicitud_web')
    gestionado_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='solicitudes_web_gestionadas')
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'vg_solicitudes_web'
        ordering = ['-fecha_creacion', '-id']

    @property
    def referencia(self):
        return f'SEV-W{self.pk:06d}'


class VGMetodoPagoWeb(models.Model):
    """Datos de cobro que el negocio autoriza compartir con clientes de la carta digital.

    No es un método contable ni contiene credenciales de acceso a bancos.
    """
    TIPOS = [
        ('pago_movil', 'Pago móvil'), ('transferencia', 'Transferencia bancaria'),
        ('zelle', 'Zelle'), ('efectivo', 'Efectivo'), ('otro', 'Otro'),
    ]
    MONEDAS = [('VES', 'Bolívares'), ('USD', 'Dólares')]
    nombre = models.CharField(max_length=100)
    tipo = models.CharField(max_length=20, choices=TIPOS)
    moneda = models.CharField(max_length=3, choices=MONEDAS)
    titular = models.CharField(max_length=150, blank=True)
    banco = models.CharField(max_length=120, blank=True)
    documento = models.CharField(max_length=25, blank=True)
    telefono = models.CharField(max_length=25, blank=True)
    cuenta = models.CharField(max_length=60, blank=True)
    tipo_cuenta = models.CharField(max_length=50, blank=True)
    correo = models.EmailField(max_length=150, blank=True)
    instrucciones = models.CharField(max_length=400, blank=True)
    activo = models.BooleanField(default=True)
    actualizado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='metodos_pago_web_actualizados',
    )
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'vg_metodos_pago_web'
        ordering = ['nombre', 'id']

    def __str__(self):
        return self.nombre

"""Anulación auditable de ingresos parciales, con autorización independiente."""
import json

from django.contrib.auth import authenticate
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables

from .auth_helpers import _auth_response, _is_admin_user, _is_cajera_user
from .conciliacion_bancaria import _refrescar_estado
from .cuentas_manuales_views import MovimientoBloqueado, _verificar_cierre
from .models import VGConciliacionMovimiento, VGIngresoExtra


@sensitive_post_parameters('password')
@sensitive_variables('data', 'password', 'autorizador')
def anular_ingreso_parcial_view(request, ingreso_id):
    if not request.user.is_authenticated:
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesión.'}, status=401)
    if not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para gestionar ingresos.'}, status=403)
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Método no permitido.'}, status=405)
    try:
        data = json.loads(request.body)
        if not isinstance(data, dict):
            raise ValueError()
        motivo = data.get('motivo', '')
        username = data.get('username', '')
        password = data.get('password', '')
        if not isinstance(motivo, str) or not 1 <= len(motivo.strip()) <= 500 or '\0' in motivo:
            raise ValueError()
        if not isinstance(username, str) or not isinstance(password, str) or not username.strip() or not password:
            raise ValueError()
    except (ValueError, UnicodeError):
        return _auth_response({'ok': False, 'message': 'Indica el motivo (hasta 500 caracteres), usuario y contraseña del superusuario.'}, status=400)

    # Limita intentos por sesión autenticada; cambiar el nombre no reinicia el límite.
    clave = f'anular-ingreso:intentos:{request.user.pk}'
    if cache.get(clave, 0) >= 5:
        return _auth_response({'ok': False, 'message': 'Demasiados intentos. Espera cinco minutos.'}, status=429)
    autorizador = authenticate(request, username=username.strip(), password=password)
    if autorizador is None or not autorizador.is_active or not autorizador.is_superuser:
        cache.add(clave, 0, 300)
        try:
            cache.incr(clave)
        except ValueError:
            cache.set(clave, 1, 300)
        return _auth_response({'ok': False, 'message': 'Se requieren credenciales válidas de un superusuario activo.'}, status=403)
    cache.delete(clave)

    try:
        with transaction.atomic():
            ingreso = VGIngresoExtra.objects.select_for_update().get(pk=ingreso_id, tipo='ingreso_no_facturado')
            if not ingreso.fecha_anulacion:
                _verificar_cierre(ingreso.metodo_pago, timezone.localtime(ingreso.fecha_creacion).date())
                vinculos = VGConciliacionMovimiento.objects.filter(origen_tipo='ingreso_extra', origen_id=ingreso.pk)
                if vinculos.filter(estado='confirmado').exists():
                    raise MovimientoBloqueado('El ingreso está conciliado. Reabre su conciliación antes de anularlo.')
                if ingreso.lote_pos_id:
                    raise MovimientoBloqueado('Este ingreso pertenece a un lote POS; revisa primero ese lote.')
                ingreso.fecha_anulacion = timezone.now()
                ingreso.anulado_por = autorizador
                ingreso.anulacion_solicitada_por = request.user
                ingreso.motivo_anulacion = motivo.strip()
                ingreso.actualizado_por = autorizador
                ingreso.save(update_fields=['fecha_anulacion', 'anulado_por', 'anulacion_solicitada_por', 'motivo_anulacion', 'actualizado_por', 'fecha_actualizacion'])
                for vinculo in vinculos.filter(estado='sugerido').select_related('movimiento'):
                    vinculo.estado = 'rechazado'
                    vinculo.nota = 'Ingreso parcial anulado.'
                    vinculo.actualizado_por = autorizador
                    vinculo.save(update_fields=['estado', 'nota', 'actualizado_por', 'fecha_actualizacion'])
                    _refrescar_estado(vinculo.movimiento)
    except VGIngresoExtra.DoesNotExist:
        return _auth_response({'ok': False, 'message': 'No existe ese ingreso parcial.'}, status=404)
    except MovimientoBloqueado as exc:
        return _auth_response({'ok': False, 'message': str(exc)}, status=409)
    return _auth_response({'ok': True, 'message': 'Ingreso anulado. La autorización quedó auditada.'})

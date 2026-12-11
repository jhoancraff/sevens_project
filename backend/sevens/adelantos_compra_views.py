import json

from django.db import transaction
from django.db.models import Q
from django.views.decorators.csrf import csrf_exempt

from . import adelantos_compra as servicio, fechas_registro
from .auth_helpers import _auth_response, _is_admin_user
from .models import VGAdelantoCompra


@csrf_exempt
def adelantos_compra_view(request, adelanto_id=None):
    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesión como administrador.'}, status=401)
    if request.method == 'GET' and adelanto_id is None:
        pendientes = request.GET.get('pendientes') == '1'
        adelantos = VGAdelantoCompra.objects.select_related('compra', 'metodo_pago', 'reintegro__metodo_pago')
        if pendientes:
            proveedor = servicio.clave_proveedor(request.GET.get('proveedor', ''))
            adelantos = adelantos.filter(estado='pendiente', compra__isnull=True, proveedor_clave=proveedor)
        buscar = request.GET.get('q', '').strip()
        if buscar:
            adelantos = adelantos.filter(
                Q(proveedor_clave__icontains=servicio.clave_proveedor(buscar)) | Q(referencia__icontains=buscar)
            )
        return _auth_response({
            'ok': True, 'adelantos': [servicio.serializar(a, historial=not pendientes) for a in adelantos],
        })
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Método no permitido.'}, status=405)
    try:
        data = json.loads(request.body)
        if not isinstance(data, dict):
            raise ValueError
    except (ValueError, UnicodeError):
        return _auth_response({'ok': False, 'message': 'Formato JSON inválido.'}, status=400)
    accion = data.get('accion')
    if adelanto_id is not None and accion not in ('editar', 'anular', 'reintegrar'):
        return _auth_response({'ok': False, 'message': 'Acción inválida.'}, status=400)
    try:
        with transaction.atomic():
            if adelanto_id is None:
                adelanto = servicio.crear(data, request.user)
            else:
                adelanto = VGAdelantoCompra.objects.select_for_update().get(pk=adelanto_id)
                servicio.cambiar(adelanto, accion, data, request.user)
    except VGAdelantoCompra.DoesNotExist:
        return _auth_response({'ok': False, 'message': 'El adelanto no existe.'}, status=404)
    except servicio.AdelantoBloqueado as exc:
        return _auth_response({'ok': False, 'message': str(exc)}, status=409)
    except (servicio.AdelantoInvalido, fechas_registro.FechaInvalida) as exc:
        return _auth_response({'ok': False, 'message': str(exc)}, status=400)
    return _auth_response({
        'ok': True, 'adelanto': servicio.serializar(adelanto, historial=True),
    }, status=201 if adelanto_id is None else 200)

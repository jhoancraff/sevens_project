"""Configuración privada de instrucciones de pago para solicitudes web."""
import json
import re

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_http_methods

from .auth_helpers import _auth_response, _is_admin_user, _is_cajera_user
from .models import VGMetodoPagoWeb

TEXT_FIELDS = {
    'nombre': 100, 'titular': 150, 'banco': 120, 'documento': 25,
    'telefono': 25, 'cuenta': 60, 'tipo_cuenta': 50, 'correo': 150,
    'instrucciones': 400,
}

def serialize_method(method):
    return {
        'id': method.pk, 'tipo': method.tipo, 'tipo_nombre': method.get_tipo_display(),
        'moneda': method.moneda, 'activo': method.activo,
        **{field: getattr(method, field) for field in TEXT_FIELDS},
    }

def payment_methods_for(user):
    can_manage = _is_admin_user(user)
    rows = VGMetodoPagoWeb.objects.all()
    if not can_manage:
        rows = rows.filter(activo=True)
    return {
        'metodos_pago': [serialize_method(m) for m in rows],
        'puede_gestionar_metodos_pago': can_manage,
    }

def validate_method(request):
    if request.content_type != 'application/json' or len(request.body) > 8192:
        raise ValueError('Envía los datos del método como JSON.')
    data = json.loads(request.body)
    if not isinstance(data, dict):
        raise ValueError('Datos de pago inválidos.')
    values = {}
    for field, limit in TEXT_FIELDS.items():
        value = data.get(field, '')
        if not isinstance(value, str) or len(value.strip()) > limit:
            raise ValueError(f'Revisa el campo {field}.')
        values[field] = value.strip()
    # No se acepta información de acceso a la banca; solo datos que se comparten al cliente.
    if not values['nombre']:
        raise ValueError('Indica un nombre para identificar el método.')
    tipo, moneda = data.get('tipo'), data.get('moneda')
    if tipo not in dict(VGMetodoPagoWeb.TIPOS) or moneda not in dict(VGMetodoPagoWeb.MONEDAS):
        raise ValueError('Selecciona un tipo de pago y una moneda válidos.')
    if tipo == 'pago_movil':
        if moneda != 'VES':
            raise ValueError('Pago móvil debe estar en bolívares.')
        if not all(values[f] for f in ('titular', 'banco', 'documento', 'telefono')):
            raise ValueError('Pago móvil requiere titular, banco, cédula/RIF y teléfono.')
    elif tipo == 'transferencia':
        if not all(values[f] for f in ('titular', 'banco', 'cuenta')):
            raise ValueError('La transferencia requiere titular, banco y número de cuenta.')
    elif tipo == 'zelle':
        if moneda != 'USD':
            raise ValueError('Zelle debe estar en dólares.')
        if not values['titular'] or not (values['correo'] or values['telefono']):
            raise ValueError('Zelle requiere titular y correo o teléfono.')
    elif tipo == 'otro' and not values['instrucciones']:
        raise ValueError('Indica las instrucciones para este método.')
    if values['telefono'] and (not re.fullmatch(r'[+0-9 ()-]+', values['telefono']) or
            not 7 <= len(re.sub(r'\D', '', values['telefono'])) <= 15):
        raise ValueError('Revisa el número de teléfono.')
    if values['correo']:
        try:
            validate_email(values['correo'])
        except ValidationError:
            raise ValueError('Revisa el correo electrónico.')
    activo = data.get('activo', True)
    if not isinstance(activo, bool):
        raise ValueError('Estado inválido.')
    return {**values, 'tipo': tipo, 'moneda': moneda, 'activo': activo}

def bad(message, status=400):
    return _auth_response({'ok': False, 'message': message}, status=status)

@ensure_csrf_cookie
@require_http_methods(['GET', 'POST'])
def web_payment_methods_view(request):
    if not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
        return bad('No tienes permiso.', 403)
    if request.method == 'GET':
        return _auth_response({'ok': True, **payment_methods_for(request.user)})
    if not _is_admin_user(request.user):
        return bad('Solo administración puede modificar los datos de pago.', 403)
    try:
        values = validate_method(request)
    except (ValueError, TypeError) as exc:
        return bad(str(exc) if not isinstance(exc, json.JSONDecodeError) else 'JSON inválido.')
    method = VGMetodoPagoWeb.objects.create(**values, actualizado_por=request.user)
    return _auth_response({'ok': True, 'metodo': serialize_method(method)}, status=201)

@require_http_methods(['PUT', 'DELETE'])
def web_payment_method_detail_view(request, method_id):
    if not _is_admin_user(request.user):
        return bad('Solo administración puede modificar los datos de pago.', 403)
    with transaction.atomic():
        method = VGMetodoPagoWeb.objects.select_for_update().filter(pk=method_id).first()
        if not method:
            return bad('Método de pago no encontrado.', 404)
        if request.method == 'DELETE':
            method.delete()
            return _auth_response({'ok': True})
        try:
            values = validate_method(request)
        except (ValueError, TypeError) as exc:
            return bad(str(exc) if not isinstance(exc, json.JSONDecodeError) else 'JSON inválido.')
        for field, value in values.items():
            setattr(method, field, value)
        method.actualizado_por = request.user
        method.save()
        return _auth_response({'ok': True, 'metodo': serialize_method(method)})

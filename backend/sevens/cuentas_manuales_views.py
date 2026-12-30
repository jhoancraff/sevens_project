import json
from decimal import Decimal, ROUND_HALF_UP
from uuid import UUID

from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Prefetch, Q, Sum, Value
from django.db.models.functions import Lower
from django.views.decorators.csrf import ensure_csrf_cookie
from django.utils import timezone

from . import fechas_registro
from .adelantos_compra import CENTAVO, PRECISION_TASA, PRECISION_USD, decimal_positivo
from .auth_helpers import _auth_response, _is_admin_user
from .conciliacion_bancaria import _refrescar_estado
from .cuentas_manuales import cuentas_con_saldo
from .models import VGConciliacionMovimiento, VGCuentaManual, VGMetodoPago, VGMovimientoCuentaManual
from .reportes import tasa_para_fecha
from .tasa_cambio import tasa_cambio_para_registro


class MovimientoBloqueado(ValueError):
    pass


def _saldo(cuenta):
    if cuenta.anulado_en:
        return Decimal('0.00')
    return cuenta.monto - sum(
        (m.importe_aplicado for m in cuenta.movimientos.all() if m.tipo in VGMovimientoCuentaManual.TIPOS_APLICADOS and not m.anulado_en),
        Decimal('0'),
    )


def _auditoria_anulacion(registro):
    return {
        'anulado_en': registro.anulado_en.isoformat() if registro.anulado_en else None,
        'anulado_por': registro.anulado_por.get_username() if registro.anulado_por_id else None,
        'motivo_anulacion': registro.motivo_anulacion,
    }


def _serializar(cuenta):
    saldo = _saldo(cuenta)
    return {
        'id': cuenta.pk,
        **_auditoria_anulacion(cuenta),
        'tipo': cuenta.tipo,
        'nombre': cuenta.nombre,
        'motivo': cuenta.motivo,
        'referencia': cuenta.referencia,
        'fecha': cuenta.fecha.isoformat(),
        'moneda': cuenta.moneda,
        'monto': str(cuenta.monto),
        'saldo_pendiente': str(saldo),
        'estado': 'anulado' if cuenta.anulado_en else 'pagado' if saldo == 0 else 'pendiente',
        'movimientos': [{
            **_auditoria_anulacion(m),
            'id': m.pk, 'tipo': m.tipo, 'fecha': m.fecha_pago.isoformat(), 'referencia': m.referencia,
            'metodo_pago': m.metodo_pago.nombre if m.metodo_pago_id else None,
            'moneda': m.moneda, 'importe': str(m.importe),
            'importe_aplicado': str(m.importe_aplicado),
            'tasa': str(m.tasa_cambio_referencia) if m.tasa_cambio_referencia is not None else None,
        } for m in cuenta.movimientos.all()],
    }


def _texto(data, campo, etiqueta, limite):
    valor = data.get(campo)
    if not isinstance(valor, str) or not valor.strip() or len(valor.strip()) > limite or '\0' in valor:
        raise ValueError(f'Indica {etiqueta} con hasta {limite} caracteres.')
    return valor.strip()


def _datos_json(request):
    try:
        data = json.loads(request.body)
        if isinstance(data, dict):
            return data
    except (ValueError, UnicodeError):
        pass
    raise ValueError('Formato JSON inválido.')


def _metodo(data):
    try:
        metodo_id = int(str(data.get('metodo_pago_id')))
        if 0 < metodo_id <= 2**63 - 1:
            return VGMetodoPago.objects.get(pk=metodo_id, activo=True, es_cashea=False)
    except (ValueError, VGMetodoPago.DoesNotExist):
        pass
    raise ValueError('Selecciona una cuenta de caja o banco activa.')


def _campos_movimiento(metodo, fecha, importe, moneda_deuda, referencia, tasa_raw=None):
    cruza_moneda = metodo.moneda != moneda_deuda
    tasa = None
    if metodo.moneda == 'VES' or cruza_moneda:
        tasa = tasa_raw if tasa_raw not in (None, '') else tasa_para_fecha(fecha) or tasa_cambio_para_registro()
        tasa = decimal_positivo(tasa, 'La tasa en Bs por dólar', PRECISION_TASA, Decimal('1e8'))
    aplicado = importe
    if cruza_moneda:
        aplicado = ((importe / tasa) if metodo.moneda == 'VES' else (importe * tasa)).quantize(
            CENTAVO, rounding=ROUND_HALF_UP,
        )
    monto = (importe / tasa).quantize(PRECISION_USD, rounding=ROUND_HALF_UP) if metodo.moneda == 'VES' else importe
    if not 0 < aplicado < Decimal('1e12') or not 0 < monto < Decimal('1e14'):
        raise ValueError('El importe convertido queda fuera del rango permitido.')
    return {
        'metodo_pago': metodo, 'fecha_pago': fecha, 'moneda': metodo.moneda, 'referencia': referencia,
        'importe': importe, 'monto': monto, 'importe_aplicado': aplicado, 'tasa_cambio_referencia': tasa,
    }


def _campos_desembolso(cuenta, metodo, data):
    if metodo.moneda == cuenta.moneda:
        return _campos_movimiento(
            metodo, cuenta.fecha, cuenta.monto, cuenta.moneda, cuenta.referencia, data.get('tasa'),
        )
    if cuenta.moneda != 'USD' or metodo.moneda != 'VES':
        raise ValueError('Elige una cuenta en la moneda del préstamo o desembolsa en Bs un préstamo en dólares.')

    desembolso_bs = decimal_positivo(data.get('desembolso_bs'), 'El desembolso en Bs', CENTAVO, Decimal('1e12'))
    tasa = (desembolso_bs / cuenta.monto).quantize(PRECISION_TASA, rounding=ROUND_HALF_UP)
    tasa = decimal_positivo(tasa, 'La tasa resultante en Bs por dólar', PRECISION_TASA, Decimal('1e8'))
    return {
        'metodo_pago': metodo, 'fecha_pago': cuenta.fecha, 'moneda': 'VES', 'referencia': cuenta.referencia,
        'importe': desembolso_bs, 'monto': cuenta.monto, 'importe_aplicado': cuenta.monto,
        'tasa_cambio_referencia': tasa,
    }


def _verificar_cierre(metodo, fecha):
    avisos = fechas_registro.advertencias_dias_cerrados([fecha], metodo)
    if avisos:
        raise MovimientoBloqueado(avisos[0]['mensaje'])


@ensure_csrf_cookie
def cuentas_manuales_view(request, direccion):
    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para gestionar estas cuentas.'}, status=401)

    cuentas = VGCuentaManual.objects.filter(direccion=direccion).select_related('anulado_por')
    if request.method == 'GET':
        cuentas = cuentas.prefetch_related(Prefetch(
            'movimientos', queryset=VGMovimientoCuentaManual.objects.select_related('metodo_pago', 'anulado_por'),
        ))
        buscar = request.GET.get('q', '').strip().replace('\0', '')[:150]
        if buscar:
            cuentas = cuentas.filter(
                Q(nombre__icontains=buscar) | Q(referencia__icontains=buscar) | Q(motivo__icontains=buscar),
            )
        cuenta_id = request.GET.get('cuenta_id')
        if cuenta_id is not None:
            if not cuenta_id.isdecimal() or len(cuenta_id) > 19 or not 0 < int(cuenta_id) <= 2**63 - 1:
                return _auth_response({'ok': False, 'message': 'Identificador de cuenta inválido.'}, status=400)
            cuentas = cuentas.filter(pk=int(cuenta_id))
        resumen = {}
        if direccion in VGCuentaManual.Direccion.values:
            cuentas = cuentas_con_saldo(cuentas)
            activos = cuentas.filter(saldo_actual__gt=0, anulado_en__isnull=True)
            filas = list(activos.order_by().values('moneda').annotate(
                total=Sum('monto'), pendiente=Sum('saldo_actual'), activas=Count('id'),
            ))
            resumen = {
                'monedas': {fila['moneda']: {
                    'total': str(fila['total']), 'pendiente': str(fila['pendiente']),
                } for fila in filas},
                'activas': sum(fila['activas'] for fila in filas),
            }
            estado = request.GET.get('estado')
            if estado == 'pagado':
                cuentas = cuentas.filter(saldo_actual__lte=0, anulado_en__isnull=True)
            elif estado == 'pendiente':
                cuentas = activos
            elif estado == 'anulado':
                cuentas = cuentas.filter(anulado_en__isnull=False)
        pagina = Paginator(cuentas.order_by('-fecha', '-id'), 20).get_page(request.GET.get('pagina', 1))
        return _auth_response({
            'ok': True,
            'cuentas': [_serializar(cuenta) for cuenta in pagina],
            'pagina': pagina.number,
            'paginas': pagina.paginator.num_pages,
            'cantidad': pagina.paginator.count,
            **({'resumen': resumen} if resumen else {}),
        })
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Método no permitido.'}, status=405)

    try:
        data = _datos_json(request)
        tipo = data.get('tipo', VGCuentaManual.Tipo.GENERAL)
        if tipo != VGCuentaManual.Tipo.GENERAL and (
            tipo != VGCuentaManual.Tipo.PRESTAMO_EMPLEADO or direccion != VGCuentaManual.Direccion.COBRAR
        ):
            raise ValueError('Selecciona un tipo de cuenta válido.')
        moneda = data.get('moneda')
        if moneda not in ('USD', 'VES'):
            raise ValueError('Selecciona dólares o bolívares.')
        nombre = ' '.join(_texto(data, 'nombre', 'el nombre', 150).split())
        referencia = _texto(data, 'referencia', 'el número de referencia', 100)
        motivo = _texto(data, 'motivo', 'el motivo', 500)
        fecha = fechas_registro.parse_fecha_real(_texto(data, 'fecha', 'la fecha', 10), 'fecha de la deuda')
        monto = decimal_positivo(data.get('monto'), 'El monto', CENTAVO, Decimal('1e12'))
    except (ValueError, fechas_registro.FechaInvalida) as exc:
        return _auth_response({'ok': False, 'message': str(exc)}, status=400)

    campos = {'tipo': tipo, 'motivo': motivo, 'fecha': fecha, 'moneda': moneda, 'monto': monto}
    try:
        with transaction.atomic():
            cuenta, creada = cuentas.alias(
                nombre_normalizado=Lower('nombre'), referencia_normalizada=Lower('referencia'),
            ).filter(
                nombre_normalizado=Lower(Value(nombre)), referencia_normalizada=Lower(Value(referencia)),
            ).get_or_create(
                defaults={
                    **campos, 'nombre': nombre, 'referencia': referencia,
                    'creado_por': request.user, 'actualizado_por': request.user,
                },
                direccion=direccion,
            )
            if cuenta.anulado_en:
                raise MovimientoBloqueado('Esta cuenta fue anulada. Crea otra cuenta con una referencia nueva.')
            if not creada and any(getattr(cuenta, campo) != valor for campo, valor in campos.items()):
                raise MovimientoBloqueado('Ya existe una cuenta con ese nombre y referencia.')
            if creada and tipo == VGCuentaManual.Tipo.PRESTAMO_EMPLEADO:
                metodo = _metodo(data)
                _verificar_cierre(metodo, fecha)
                movimiento = _campos_desembolso(cuenta, metodo, data)
                VGMovimientoCuentaManual.objects.create(
                    cuenta=cuenta, tipo=VGMovimientoCuentaManual.DESEMBOLSO,
                    creado_por=request.user, actualizado_por=request.user, **movimiento,
                )
            elif tipo == VGCuentaManual.Tipo.PRESTAMO_EMPLEADO:
                desembolso = cuenta.movimientos.filter(tipo=VGMovimientoCuentaManual.DESEMBOLSO).first()
                if desembolso is not None:
                    if str(desembolso.metodo_pago_id) != str(data.get('metodo_pago_id')):
                        raise MovimientoBloqueado('La cuenta ya tiene un desembolso registrado.')
                    if desembolso.moneda != cuenta.moneda:
                        importe = decimal_positivo(
                            data.get('desembolso_bs'), 'El desembolso en Bs', CENTAVO, Decimal('1e12'),
                        )
                        if desembolso.importe != importe:
                            raise MovimientoBloqueado('La cuenta ya tiene un desembolso registrado por otro monto en Bs.')
    except MovimientoBloqueado as exc:
        return _auth_response({'ok': False, 'message': str(exc)}, status=409)
    except ValueError as exc:
        return _auth_response({'ok': False, 'message': str(exc)}, status=400)
    return _auth_response({'ok': True, 'cuenta': _serializar(cuenta)}, status=201 if creada else 200)


def cuenta_manual_abono_view(request, cuenta_id, direccion='cobrar'):
    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para registrar abonos.'}, status=401)
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Método no permitido.'}, status=405)

    try:
        data = _datos_json(request)
        tipo = data.get('tipo', VGMovimientoCuentaManual.ABONO)
        if tipo not in VGMovimientoCuentaManual.TIPOS_APLICADOS:
            raise ValueError('Selecciona una forma de aplicar el abono.')
        es_nomina = tipo == VGMovimientoCuentaManual.DESCUENTO_NOMINA
        try:
            operacion_id = UUID(str(data.get('operacion_id')))
        except ValueError:
            raise ValueError('Identificador de abono inválido.') from None
        fecha = fechas_registro.parse_fecha_real(_texto(data, 'fecha', 'la fecha', 10), 'fecha del abono')
        importe = decimal_positivo(data.get('monto'), 'El monto', CENTAVO, Decimal('1e12'))
        if es_nomina:
            referencia = _texto(data, 'referencia', 'la referencia del recibo de nómina', 100)
        else:
            referencia = _texto(data, 'referencia', 'la referencia del abono', 100) if data.get('referencia') else ''

        with transaction.atomic():
            cuenta = VGCuentaManual.objects.select_for_update().get(pk=cuenta_id, direccion=direccion)
            if cuenta.anulado_en:
                raise MovimientoBloqueado('No puedes abonar a una cuenta anulada.')
            previo = cuenta.movimientos.filter(operacion_id=operacion_id).first()
            if previo:
                if previo.anulado_en:
                    raise MovimientoBloqueado('Este abono fue anulado. Registra un abono nuevo.')
                tasa_explicita = data.get('tasa')
                if not es_nomina and tasa_explicita not in (None, ''):
                    tasa_explicita = decimal_positivo(
                        tasa_explicita, 'La tasa en Bs por dólar', PRECISION_TASA, Decimal('1e8'),
                    )
                    if previo.tasa_cambio_referencia != tasa_explicita:
                        raise MovimientoBloqueado('Ya existe un abono con ese identificador y otra tasa.')
                if (
                    previo.tipo != tipo or previo.importe != importe
                    or previo.fecha_pago != fecha or previo.referencia != referencia
                    or (not es_nomina and str(previo.metodo_pago_id) != str(data.get('metodo_pago_id')))
                ):
                    raise MovimientoBloqueado('Ya existe un abono con ese identificador.')
                return _auth_response({'ok': True, 'cuenta': _serializar(cuenta)})

            permite_abono_anterior = cuenta.direccion == 'pagar' and cuenta.tipo == VGCuentaManual.Tipo.GENERAL
            if fecha < cuenta.fecha and not permite_abono_anterior:
                raise ValueError('La fecha del abono no puede ser anterior a la deuda.')
            if es_nomina:
                if cuenta.direccion != 'cobrar' or cuenta.tipo != VGCuentaManual.Tipo.PRESTAMO_EMPLEADO:
                    raise ValueError('El descuento de nómina se aplica a préstamos a empleados.')
                if cuenta.movimientos.filter(tipo=tipo, referencia__iexact=referencia).exists():
                    raise MovimientoBloqueado('Ya registraste un descuento de esta cuenta con esa referencia de nómina.')
                campos = {
                    'fecha_pago': fecha, 'referencia': referencia, 'moneda': cuenta.moneda,
                    'importe': importe, 'importe_aplicado': importe,
                }
            else:
                metodo = _metodo(data)
                _verificar_cierre(metodo, fecha)
                campos = _campos_movimiento(metodo, fecha, importe, cuenta.moneda, referencia, data.get('tasa'))
            if campos['importe_aplicado'] > _saldo(cuenta):
                raise ValueError('El abono excede el saldo pendiente.')
            VGMovimientoCuentaManual.objects.create(
                cuenta=cuenta, tipo=tipo, operacion_id=operacion_id,
                creado_por=request.user, actualizado_por=request.user, **campos,
            )
    except VGCuentaManual.DoesNotExist:
        return _auth_response({'ok': False, 'message': f'No existe esa cuenta por {direccion}.'}, status=404)
    except MovimientoBloqueado as exc:
        return _auth_response({'ok': False, 'message': str(exc)}, status=409)
    except (ValueError, fechas_registro.FechaInvalida) as exc:
        return _auth_response({'ok': False, 'message': str(exc)}, status=400)
    return _auth_response({'ok': True, 'cuenta': _serializar(cuenta)}, status=201)


def cuenta_manual_anular_view(request, cuenta_id, direccion, movimiento_id=None):
    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para anular estas cuentas.'}, status=401)
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Método no permitido.'}, status=405)
    try:
        motivo = _texto(_datos_json(request), 'motivo', 'el motivo de anulación', 500)
        with transaction.atomic():
            cuenta = VGCuentaManual.objects.select_for_update().get(pk=cuenta_id, direccion=direccion)
            if cuenta.tipo != VGCuentaManual.Tipo.GENERAL:
                raise MovimientoBloqueado('Esta opción solo permite anular cuentas generales y sus abonos.')
            if movimiento_id is None:
                registro = cuenta
                if cuenta.movimientos.filter(anulado_en__isnull=True).exists():
                    raise MovimientoBloqueado('Primero anula los abonos vigentes de esta cuenta desde su historial.')
            else:
                registro = cuenta.movimientos.select_related('metodo_pago').get(pk=movimiento_id)
                if registro.tipo != VGMovimientoCuentaManual.ABONO:
                    raise MovimientoBloqueado('Solo puedes anular abonos de cuentas generales.')
            if not registro.anulado_en:
                if movimiento_id is not None:
                    _verificar_cierre(registro.metodo_pago, registro.fecha_pago)
                    if VGConciliacionMovimiento.objects.filter(
                        origen_tipo='cuenta_manual', origen_id=registro.pk, estado='confirmado',
                    ).exists():
                        raise MovimientoBloqueado('El abono está conciliado. Reabre su conciliación antes de anularlo.')
                registro.anulado_en = timezone.now()
                registro.anulado_por = request.user
                registro.motivo_anulacion = motivo
                registro.actualizado_por = request.user
                registro.save(update_fields=[
                    'anulado_en', 'anulado_por', 'motivo_anulacion', 'actualizado_por', 'fecha_actualizacion',
                ])
                if movimiento_id is not None:
                    for vinculo in VGConciliacionMovimiento.objects.filter(
                        origen_tipo='cuenta_manual', origen_id=registro.pk, estado='sugerido',
                    ).select_related('movimiento'):
                        vinculo.estado = 'rechazado'
                        vinculo.nota = 'Abono anulado por corrección de registro.'
                        vinculo.actualizado_por = request.user
                        vinculo.save(update_fields=['estado', 'nota', 'actualizado_por', 'fecha_actualizacion'])
                        _refrescar_estado(vinculo.movimiento)
    except (VGCuentaManual.DoesNotExist, VGMovimientoCuentaManual.DoesNotExist):
        return _auth_response({'ok': False, 'message': 'No existe esa cuenta o abono.'}, status=404)
    except MovimientoBloqueado as exc:
        return _auth_response({'ok': False, 'message': str(exc)}, status=409)
    except ValueError as exc:
        return _auth_response({'ok': False, 'message': str(exc)}, status=400)
    return _auth_response({'ok': True, 'cuenta': _serializar(cuenta)})

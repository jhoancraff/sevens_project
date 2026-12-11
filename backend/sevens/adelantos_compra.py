from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.db.models import Q
from django.utils import timezone

from . import conciliacion_bancaria as conciliacion, fechas_registro
from .models import VGAdelantoCompra, VGConciliacionMovimiento, VGMetodoPago, VGReintegroAdelantoCompra
from .tasa_cambio import tasa_cambio_para_registro

CENTAVO = Decimal('0.01')
PRECISION_USD = Decimal('0.000001')
PRECISION_TASA = Decimal('0.0001')
CERO = Decimal('0')


class AdelantoInvalido(ValueError):
    pass


class AdelantoBloqueado(AdelantoInvalido):
    pass


def clave_proveedor(nombre):
    return ' '.join(nombre.split()).casefold()


def decimal_positivo(valor, nombre, precision, limite):
    try:
        monto = Decimal(str(valor))
        if not monto.is_finite() or not CERO < monto < limite or monto != monto.quantize(precision):
            raise InvalidOperation
    except InvalidOperation:
        decimales = -precision.as_tuple().exponent
        raise AdelantoInvalido(f'{nombre} debe ser mayor a cero y tener hasta {decimales} decimales.') from None
    return monto.quantize(precision)


def _texto(data, campo, nombre, limite, obligatorio=False):
    valor = str(data.get(campo) or '').strip()
    if (obligatorio and not valor) or len(valor) > limite:
        raise AdelantoInvalido(f'Indica {nombre} con un máximo de {limite} caracteres.')
    return valor


def _movimiento(data, anterior=None):
    try:
        cuenta_id = int(str(data.get('metodo_pago_id')))
        if not 0 < cuenta_id <= 2**63 - 1:
            raise ValueError
        cuenta = VGMetodoPago.objects.get(pk=cuenta_id, es_cashea=False)
        if not cuenta.activo and (anterior is None or anterior.metodo_pago_id != cuenta_id):
            raise VGMetodoPago.DoesNotExist
    except (ValueError, VGMetodoPago.DoesNotExist):
        raise AdelantoInvalido('Selecciona una cuenta o método de pago disponible.') from None

    misma_cuenta = anterior is not None and anterior.metodo_pago_id == cuenta_id
    moneda = anterior.moneda if misma_cuenta else cuenta.moneda
    if data.get('moneda') not in (None, '', moneda):
        raise AdelantoInvalido('La moneda del importe debe coincidir con la moneda de la cuenta.')
    importe = decimal_positivo(data.get('importe'), 'El importe', CENTAVO, Decimal('1e12'))
    tasa = data.get('tasa_cambio_referencia')
    if tasa in (None, ''):
        tasa = anterior.tasa_cambio_referencia if misma_cuenta else tasa_cambio_para_registro()
    if tasa is not None:
        tasa = decimal_positivo(tasa, 'La tasa del movimiento', PRECISION_TASA, Decimal('1e8'))
    if moneda == 'VES' and tasa is None:
        raise AdelantoInvalido('Indica la tasa del movimiento en Bs por dólar.')
    monto = (importe / tasa).quantize(PRECISION_USD, rounding=ROUND_HALF_UP) if moneda == 'VES' else importe
    if not CERO < monto < Decimal('1e8'):
        raise AdelantoInvalido('El equivalente en dólares queda fuera del rango permitido.')
    return {
        'metodo_pago': cuenta, 'moneda': moneda, 'importe': importe, 'monto': monto,
        'fecha_pago': fechas_registro.parse_fecha_real(data.get('fecha_pago'), 'fecha del movimiento'),
        'referencia': _texto(data, 'referencia', 'la referencia', 100),
        'tasa_cambio_referencia': tasa,
    }


def _verificar_cierre(fecha, cuenta):
    if fechas_registro.advertencias_dias_cerrados([fecha], cuenta):
        dia = fechas_registro.fecha_texto(fecha)
        raise AdelantoBloqueado(f'El día {dia} está cerrado para {cuenta.nombre}. Reabre el cierre antes de continuar.')


def _datos_movimiento(mov):
    return {
        'id': mov.pk, 'metodo_pago_id': mov.metodo_pago_id, 'metodo_pago': mov.metodo_pago.nombre,
        'fecha_pago': mov.fecha_pago.isoformat(), 'referencia': mov.referencia,
        'moneda': mov.moneda, 'importe': str(mov.importe),
        'tasa_cambio_referencia': str(mov.tasa_cambio_referencia) if mov.tasa_cambio_referencia else None,
    }


def serializar(adelanto, historial=False):
    reintegro = getattr(adelanto, 'reintegro', None)
    resultado = {
        **_datos_movimiento(adelanto), 'proveedor_nombre': adelanto.proveedor_nombre,
        'observacion': adelanto.observacion, 'estado': adelanto.estado, 'compra_id': adelanto.compra_id,
        'moneda_factura': adelanto.compra.moneda_origen if adelanto.compra_id else None,
        'importe_aplicado': str(adelanto.importe_aplicado) if adelanto.importe_aplicado is not None else None,
        'tasa_aplicacion': str(adelanto.tasa_aplicacion) if adelanto.tasa_aplicacion else None,
        'reintegro': _datos_movimiento(reintegro) if reintegro else None,
    }
    if historial:
        resultado['historial'] = adelanto.historial
    return resultado


def _auditar(adelanto, usuario, accion, **datos):
    adelanto.actualizado_por = usuario
    adelanto.historial.append({
        'accion': accion, 'usuario_id': usuario.pk, 'usuario': usuario.get_full_name() or usuario.get_username(),
        'fecha': timezone.now().isoformat(), **datos,
    })
    adelanto.save()


def crear(data, usuario):
    campos = _movimiento(data)
    _verificar_cierre(campos['fecha_pago'], campos['metodo_pago'])
    proveedor = _texto(data, 'proveedor_nombre', 'el proveedor', 150, obligatorio=True)
    adelanto = VGAdelantoCompra(
        **campos, proveedor_nombre=proveedor, proveedor_clave=clave_proveedor(proveedor),
        observacion=_texto(data, 'observacion', 'la observación', 255), creado_por=usuario,
    )
    _auditar(adelanto, usuario, 'registrado')
    return adelanto


def _deshacer_cruces(adelanto):
    vinculos = list(VGConciliacionMovimiento.objects.select_for_update().filter(
        origen_tipo='adelanto_compra', origen_id=adelanto.id,
    ).exclude(estado='rechazado').select_related('movimiento').order_by('pk'))
    movimientos = {v.movimiento_id: v.movimiento for v in vinculos}
    for movimiento in movimientos.values():
        dia = conciliacion._fecha_local(movimiento.fecha)
        if dia in conciliacion.fechas_cerradas(movimiento.cuenta_bancaria, dia, dia):
            raise AdelantoBloqueado('Reabre la conciliación del movimiento bancario asociado antes de corregirlo.')
    confirmados = {v.movimiento_id for v in vinculos if v.estado == 'confirmado'}
    VGConciliacionMovimiento.objects.filter(
        Q(pk__in=[v.pk for v in vinculos]) | Q(movimiento_id__in=confirmados),
    ).exclude(estado='rechazado').delete()
    for movimiento in movimientos.values():
        conciliacion._refrescar_estado(movimiento)
    return list(movimientos)


def cambiar(adelanto, accion, data, usuario):
    if adelanto.compra_id or adelanto.estado != 'pendiente':
        raise AdelantoBloqueado('Solo se pueden modificar o anular adelantos pendientes sin compra asociada.')
    auditoria = {
        'anterior': serializar(adelanto),
        'motivo': _texto(data, 'motivo', 'el motivo', 500, obligatorio=True),
    }
    if accion == 'reintegrar':
        campos = _movimiento(data)
        if campos['fecha_pago'] < adelanto.fecha_pago:
            raise AdelantoInvalido('El reintegro debe tener fecha igual o posterior al adelanto.')
        _verificar_cierre(campos['fecha_pago'], campos['metodo_pago'])
        reintegro = VGReintegroAdelantoCompra.objects.create(
            **campos, adelanto=adelanto, creado_por=usuario, actualizado_por=usuario,
        )
        adelanto.estado = 'reintegrado'
        _auditar(adelanto, usuario, 'reintegrado', reintegro=_datos_movimiento(reintegro), **auditoria)
        return
    if accion == 'anular':
        _verificar_cierre(adelanto.fecha_pago, adelanto.metodo_pago)
        auditoria['cruces_desvinculados'] = _deshacer_cruces(adelanto)
        adelanto.estado = 'anulado'
        _auditar(adelanto, usuario, 'anulado', **auditoria)
        return
    campos = _movimiento(data, anterior=adelanto)
    if any(getattr(adelanto, campo) != valor for campo, valor in campos.items()):
        _verificar_cierre(adelanto.fecha_pago, adelanto.metodo_pago)
        _verificar_cierre(campos['fecha_pago'], campos['metodo_pago'])
        auditoria['cruces_desvinculados'] = _deshacer_cruces(adelanto)
    for campo, valor in campos.items():
        setattr(adelanto, campo, valor)
    adelanto.proveedor_nombre = _texto(data, 'proveedor_nombre', 'el proveedor', 150, obligatorio=True)
    adelanto.proveedor_clave = clave_proveedor(adelanto.proveedor_nombre)
    adelanto.observacion = _texto(data, 'observacion', 'la observación', 255)
    _auditar(adelanto, usuario, 'editado', **auditoria)


def seleccion(data):
    tiene = data.get('tiene_adelanto', False)
    adelanto_id, tasa = data.get('adelanto_id'), data.get('tasa_adelanto')
    if not isinstance(tiene, bool) or (not tiene and (adelanto_id or tasa)):
        raise AdelantoInvalido('Indica si la compra tiene un adelanto del proveedor.')
    if not tiene:
        return None
    try:
        adelanto_id = int(str(adelanto_id))
        if not 0 < adelanto_id <= 2**63 - 1:
            raise ValueError
    except ValueError:
        raise AdelantoInvalido('Selecciona un adelanto pendiente del proveedor.') from None
    return adelanto_id, tasa


def aplicar(compra, elegido, usuario):
    if elegido is None:
        return
    adelanto_id, tasa = elegido
    adelanto = VGAdelantoCompra.objects.select_for_update().filter(pk=adelanto_id, estado='pendiente', compra__isnull=True).first()
    if adelanto is None:
        raise AdelantoBloqueado('El adelanto seleccionado ya no está pendiente.')
    if adelanto.proveedor_clave != clave_proveedor(compra.proveedor_nombre):
        raise AdelantoInvalido('El adelanto debe pertenecer al proveedor de la factura.')
    moneda = compra.moneda_origen
    if moneda not in {'USD', 'VES'}:
        raise AdelantoInvalido('Registra el total y la moneda de la factura para aplicar el adelanto.')
    importe = adelanto.importe
    pactada = None
    if moneda != adelanto.moneda:
        pactada = decimal_positivo(tasa, 'La tasa pactada con el proveedor', PRECISION_TASA, Decimal('1e8'))
        importe = (importe * pactada if moneda == 'VES' else importe / pactada).quantize(CENTAVO, rounding=ROUND_HALF_UP)
    total_factura = compra.total_bs_factura if moneda == 'VES' else compra.total
    if not CERO < importe <= total_factura:
        raise AdelantoInvalido('El adelanto debe ser mayor a cero y no puede exceder el total de la factura.')
    saldo = total_factura - importe
    saldo_usd = (saldo / compra.tasa_cambio_referencia).quantize(PRECISION_USD) if moneda == 'VES' else saldo
    if saldo > 0 and saldo_usd == 0:
        saldo_usd = PRECISION_USD
    compra.saldo_pendiente = saldo_usd
    compra.estado_pago = 'abonada_parcial' if saldo else 'pagada'
    compra.save(update_fields=['saldo_pendiente', 'estado_pago'])
    adelanto.compra = compra
    adelanto.estado = 'aplicado'
    adelanto.tasa_aplicacion = pactada
    adelanto.importe_aplicado = importe
    adelanto.monto_aplicado_usd = compra.total - saldo_usd
    _auditar(adelanto, usuario, 'aplicado', compra_id=compra.pk, moneda_factura=moneda,
             importe_aplicado=str(importe), tasa_aplicacion=str(pactada) if pactada else None)


def liberar(compra, usuario):
    adelanto = VGAdelantoCompra.objects.select_for_update().filter(compra=compra, estado='aplicado').first()
    if adelanto is None:
        return
    anterior = serializar(adelanto)
    adelanto.compra = None
    adelanto.estado = 'pendiente'
    adelanto.tasa_aplicacion = None
    adelanto.importe_aplicado = None
    adelanto.monto_aplicado_usd = None
    _auditar(adelanto, usuario, 'liberado', anterior=anterior, compra_id=compra.pk)
    compra.adelanto_aplicado = None


def abonado_bs(compra, tasa_alternativa=None):
    adelanto = getattr(compra, 'adelanto_aplicado', None)
    if adelanto is None:
        return CERO
    if compra.moneda_origen == 'VES':
        return adelanto.importe_aplicado
    if adelanto.moneda == 'VES':
        return adelanto.importe
    tasa = adelanto.tasa_cambio_referencia or tasa_alternativa
    return (adelanto.importe * tasa).quantize(CENTAVO) if tasa else None


def abonado_usd(compra):
    adelanto = getattr(compra, 'adelanto_aplicado', None)
    return adelanto.monto_aplicado_usd if adelanto else CERO

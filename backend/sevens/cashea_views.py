"""
Cashea: cuenta "Por cobrar a Cashea" y liquidaciones semanales.

Una venta con Cashea se cobra en dos partes sobre la MISMA nota de entrega:
la inicial en caja con la cuenta real (efectivo, pago movil...) y el financiado
con el metodo es_cashea (referencia = numero de orden de Cashea). La nota queda
pagada, pero el financiado queda por cobrar en la cuenta Cashea. Cada depósito
directo del cliente reduce el saldo de su orden y acredita lo recibido al banco.
La liquidación semanal aplica al saldo de las órdenes incluidas.

Registrar esa liquidacion (liquidaciones_cashea_view) mueve el dinero asi, todo
en una transaccion:
  - VGTransferenciaCuenta Cashea (USD) -> cuenta destino (VES) por el neto:
    baja "Por cobrar a Cashea" y sube el banco con los Bs reales depositados,
  - VGGasto "Comision Cashea" pagado con la cuenta Cashea por la diferencia
    (servicios tecnologicos + IVA - retencion + descuento por adelanto - lo que
    Cashea devuelve por cancelaciones): la comision es un gasto aparte, nunca
    una venta menor.
La cuenta Cashea queda en cero para lo liquidado. Ver reportes.disponibilidad_por_cuenta
(excluida de los totales de disponibilidad) y models.VGLiquidacionCashea.
"""
import json
from datetime import date
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from .auth_helpers import _auth_response, _is_admin_user
from .cashea_saldos import con_abonos_cashea, pagos_pendientes_cashea
from .gastos_views import _registrar_abono_gasto
from .models import (
    VGAbonoCashea,
    VGCategoriaGasto,
    VGConciliacionMovimiento,
    VGCorrelativoFiscal,
    VGGasto,
    VGLiquidacionCashea,
    VGMetodoPago,
    VGPago,
    VGTransferenciaCuenta,
)
from .reportes import tasa_para_fecha
from .tasa_cambio import obtener_tasa_actual

SERIE_LIQUIDACION = 'CASHEA_LIQ'
CATEGORIA_COMISION = 'Comisión Cashea'
CENTIMOS = Decimal('0.01')
SEIS_DECIMALES = Decimal('0.000001')


def _cuenta_cashea():
    return VGMetodoPago.objects.filter(es_cashea=True).first()


def _nombre_persona(usuario):
    return (usuario.get_full_name() or usuario.username) if usuario else ''


def _tasa_de_registro(pago, fecha):
    """Tasa con la que quedo registrado el cobro de Cashea (la del dia del cobro)."""
    nota = pago.nota_entrega
    return (
        pago.tasa_cambio_referencia
        or (nota.tasa_cambio_referencia if nota is not None else None)
        or tasa_para_fecha(fecha)
    )


def _serialize_pendiente(pago, hoy, tasa_actual=None):
    nota = pago.nota_entrega
    cliente = nota.cliente if nota is not None else None
    fecha = timezone.localtime(pago.fecha_pago).date()
    tasa_registro = _tasa_de_registro(pago, fecha)
    abonado = getattr(pago, 'cashea_abonado_usd', Decimal('0'))
    saldo = pago.monto - abonado
    return {
        # Lo que nos debe Cashea esta fijo en dolares; en bolivares cambia con la
        # tasa: a la que se registro el cobro y a la tasa actual del sistema.
        'tasa_registro': str(tasa_registro) if tasa_registro else None,
        'monto_bs_registro': str((saldo * tasa_registro).quantize(CENTIMOS)) if tasa_registro else None,
        'tasa_actual': str(tasa_actual) if tasa_actual else None,
        'monto_bs_actual': str((saldo * tasa_actual).quantize(CENTIMOS)) if tasa_actual else None,
        'pago_id': pago.id,
        'orden_cashea': pago.referencia,
        'fecha': fecha.isoformat(),
        'dias': (hoy - fecha).days,
        'monto_usd': str(saldo.quantize(CENTIMOS)),
        'monto_usd_exacto': str(saldo),
        'financiado_usd': str(pago.monto.quantize(CENTIMOS)),
        'abonado_usd': str(abonado.quantize(CENTIMOS)),
        'nota_id': nota.id if nota is not None else None,
        'nota_codigo': nota.codigo if nota is not None else '',
        'nota_estado': nota.estado if nota is not None else '',
        'cliente': cliente.nombre_completo if cliente is not None else '',
        'cliente_cedula': cliente.numero_documento if cliente is not None else '',
        'cobrado_por': _nombre_persona(pago.creado_por),
    }


def _serialize_abono(abono):
    return {
        'id': abono.id,
        'orden_cashea': abono.pago.referencia,
        'fecha_abono': abono.fecha_abono.isoformat(),
        'cuenta_destino': abono.cuenta_destino.nombre,
        'referencia': abono.referencia,
        'monto_usd': str(abono.monto_usd.quantize(CENTIMOS)),
        'monto_bs': str(abono.monto_bs),
        'anulado': abono.transferencia_id is None,
        'motivo_anulacion': abono.motivo_anulacion,
    }


def _serialize_liquidacion(liquidacion):
    return {
        'id': liquidacion.id,
        'codigo': liquidacion.codigo,
        'estado': liquidacion.estado,
        'fecha_deposito': liquidacion.fecha_deposito.isoformat(),
        'periodo_desde': liquidacion.periodo_desde.isoformat() if liquidacion.periodo_desde else None,
        'periodo_hasta': liquidacion.periodo_hasta.isoformat() if liquidacion.periodo_hasta else None,
        'cuenta_destino': liquidacion.cuenta_destino.nombre,
        'tasa_cambio': str(liquidacion.tasa_cambio),
        'deposito_bs': str(liquidacion.deposito_bs),
        'monto_financiado_usd': str(liquidacion.monto_financiado_usd.quantize(CENTIMOS)),
        'ajuste_cancelaciones_usd': str(liquidacion.ajuste_cancelaciones_usd.quantize(CENTIMOS)),
        'neto_usd': str(liquidacion.neto_usd.quantize(CENTIMOS)),
        'comision_usd': str(liquidacion.comision_usd.quantize(CENTIMOS)),
        'comision_pct_financiado': (
            str((liquidacion.comision_usd / liquidacion.monto_financiado_usd * 100).quantize(CENTIMOS))
            if liquidacion.monto_financiado_usd else None
        ),
        'referencia': liquidacion.referencia,
        'notas': liquidacion.notas,
        'registrado_por': _nombre_persona(liquidacion.creado_por),
        'fecha_creacion': liquidacion.fecha_creacion.isoformat(),
    }


def _decimal(valor, defecto=None):
    if valor in (None, ''):
        return defecto
    try:
        numero = Decimal(str(valor))
        return numero if numero.is_finite() else None
    except InvalidOperation:
        return None


def _fecha(valor, defecto=None):
    if valor in (None, ''):
        return defecto
    try:
        return date.fromisoformat(str(valor))
    except ValueError:
        return None


def cashea_pendientes_view(request):
    """Cobros con Cashea que Cashea aun no ha pagado, mas la cuenta y lo que nos debe."""
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)
    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    cuenta = _cuenta_cashea()
    pagos = []
    if cuenta is not None:
        pagos = list(
            pagos_pendientes_cashea().filter(metodo_pago=cuenta)
            .select_related('nota_entrega__cliente', 'creado_por')
            .order_by('fecha_pago', 'id')
        )
    hoy = timezone.localdate()
    total = sum((pago.monto - pago.cashea_abonado_usd for pago in pagos), Decimal('0'))
    tasa_obj = obtener_tasa_actual()
    tasa_actual = tasa_obj.tasa if tasa_obj else None
    pendientes = [_serialize_pendiente(pago, hoy, tasa_actual) for pago in pagos]
    return _auth_response({
        'ok': True,
        'cuenta_cashea': {'id': cuenta.id, 'nombre': cuenta.nombre, 'activo': cuenta.activo} if cuenta else None,
        'por_cobrar_usd': str(total.quantize(CENTIMOS)),
        'tasa_actual': str(tasa_actual) if tasa_actual else None,
        'por_cobrar_bs_registro': str(sum(
            (Decimal(item['monto_bs_registro']) for item in pendientes if item['monto_bs_registro']), Decimal('0'),
        ).quantize(CENTIMOS)),
        'por_cobrar_bs_actual': (
            str((total * tasa_actual).quantize(CENTIMOS)) if tasa_actual else None
        ),
        'cantidad': len(pagos),
        'pendientes': pendientes,
    })


@csrf_exempt
def liquidaciones_cashea_view(request):
    """Historial y registro o anulación de liquidaciones y depósitos directos."""
    if request.method not in ('GET', 'POST'):
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)
    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    if request.method == 'GET':
        liquidaciones = (
            VGLiquidacionCashea.objects.select_related('cuenta_destino', 'creado_por').order_by('-fecha_deposito', '-numero')
        )
        vigentes = [item for item in liquidaciones if item.estado == 'registrada']
        return _auth_response({
            'ok': True,
            'liquidaciones': [_serialize_liquidacion(item) for item in liquidaciones],
            'abonos_directos': [
                _serialize_abono(abono)
                for abono in VGAbonoCashea.objects.select_related('pago', 'cuenta_destino')
            ],
            'totales': {
                'financiado_usd': str(sum((item.monto_financiado_usd for item in vigentes), Decimal('0')).quantize(CENTIMOS)),
                'comision_usd': str(sum((item.comision_usd for item in vigentes), Decimal('0')).quantize(CENTIMOS)),
                'neto_usd': str(sum((item.neto_usd for item in vigentes), Decimal('0')).quantize(CENTIMOS)),
                'deposito_bs': str(sum((item.deposito_bs for item in vigentes), Decimal('0')).quantize(CENTIMOS)),
            },
        })

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        data = None
    if not isinstance(data, dict):
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    action = str(data.get('action', 'registrar')).strip().lower()
    if action == 'anular':
        return _anular_liquidacion(request, data)
    if action == 'registrar_abono':
        return _registrar_abono_directo(request, data)
    if action == 'anular_abono':
        return _anular_abono_directo(request, data)
    if action != 'registrar':
        return _auth_response({'ok': False, 'message': 'Accion invalida.'}, status=400)
    return _registrar_liquidacion(request, data)


def _registrar_abono_directo(request, data):
    pago_id = data.get('pago_id')
    fecha = _fecha(data.get('fecha_abono'))
    referencia = str(data.get('referencia') or '').strip().upper()
    if fecha is None or fecha > timezone.localdate() or not referencia or len(referencia) > 100:
        return _auth_response({'ok': False, 'message': 'Indica la fecha real y una referencia bancaria válida.'}, status=400)

    monto_usd = _decimal(data.get('monto_usd'))
    monto_bs = _decimal(data.get('monto_bs'))
    for monto in (monto_usd, monto_bs):
        if monto is None or not CENTIMOS <= monto < Decimal('1000000000000') or monto != monto.quantize(CENTIMOS):
            return _auth_response({'ok': False, 'message': 'Indica montos positivos de hasta dos decimales.'}, status=400)
    tasa = (monto_bs / monto_usd).quantize(Decimal('0.0001'))
    if not Decimal('0.0001') <= tasa < Decimal('100000000'):
        return _auth_response({'ok': False, 'message': 'La tasa que resulta de esos montos no es válida.'}, status=400)

    try:
        pago_id = int(pago_id)
        cuenta = VGMetodoPago.objects.get(
            pk=int(data.get('cuenta_destino_id')), activo=True, moneda='VES', es_efectivo=False, es_cashea=False,
        )
    except (TypeError, ValueError, OverflowError, VGMetodoPago.DoesNotExist):
        return _auth_response({'ok': False, 'message': 'Selecciona una orden y una cuenta bancaria en bolívares.'}, status=400)

    deposito = VGAbonoCashea.objects.filter(
        cuenta_destino=cuenta, fecha_abono=fecha, referencia=referencia, transferencia__isnull=False,
    )

    try:
        with transaction.atomic():
            pago = VGPago.objects.select_for_update().filter(pk=pago_id).first()
            if pago is None or not pago.metodo_pago.es_cashea:
                return _auth_response({'ok': False, 'message': 'La orden de Cashea no existe.'}, status=404)
            anterior = deposito.select_related('pago', 'cuenta_destino').first()
            if anterior is not None:
                return _respuesta_abono_duplicado(anterior, pago_id, monto_usd, monto_bs)
            nota_anulada = pago.nota_entrega_id and pago.nota_entrega.estado == 'anulada'
            if pago.estado != 'completado' or pago.liquidacion_cashea_id or nota_anulada:
                return _auth_response({'ok': False, 'message': 'La orden está anulada o ya fue liquidada.'}, status=409)
            saldo = pagos_pendientes_cashea().filter(pk=pago_id).first()
            pendiente = (saldo.monto - saldo.cashea_abonado_usd) if saldo else Decimal('0')
            if monto_usd > pendiente.quantize(CENTIMOS):
                return _auth_response({'ok': False, 'message': f'El abono supera el saldo de la orden (${pendiente:.2f}).'}, status=400)
            # Si cubre el saldo mostrado, absorbe el residuo de redondeo del financiamiento original.
            aplicado = pendiente if monto_usd == pendiente.quantize(CENTIMOS) else monto_usd
            transferencia = VGTransferenciaCuenta.objects.create(
                fecha=fecha, cuenta_origen_id=pago.metodo_pago_id, cuenta_destino=cuenta,
                moneda_origen='USD', moneda_destino='VES', monto_origen=monto_usd, monto_destino=monto_bs,
                monto_usd=monto_usd, tasa_cambio=tasa, referencia=referencia,
                concepto=f'Abono directo Cashea · Orden {pago.referencia}',
                creado_por=request.user, actualizado_por=request.user,
            )
            abono = VGAbonoCashea.objects.create(
                pago=pago, cuenta_destino=cuenta, transferencia=transferencia, fecha_abono=fecha,
                referencia=referencia, monto_usd=aplicado, monto_bs=monto_bs,
                creado_por=request.user, actualizado_por=request.user,
            )
    except IntegrityError:
        anterior = deposito.select_related('pago', 'cuenta_destino').first()
        if anterior is None:
            raise
        return _respuesta_abono_duplicado(anterior, pago_id, monto_usd, monto_bs)

    return _auth_response({
        'ok': True, 'message': f'Abono registrado para la orden {pago.referencia}.',
        'abono': _serialize_abono(abono),
    }, status=201)


def _respuesta_abono_duplicado(abono, pago_id, monto_usd, monto_bs):
    if abono.pago_id == pago_id and abono.monto_usd.quantize(CENTIMOS) == monto_usd and abono.monto_bs == monto_bs:
        return _auth_response({'ok': True, 'message': 'El abono ya estaba registrado.', 'abono': _serialize_abono(abono)})
    return _auth_response({'ok': False, 'message': 'Ese depósito ya está registrado como abono de Cashea.'}, status=409)


def _anular_abono_directo(request, data):
    motivo = str(data.get('motivo') or '').strip()
    if len(motivo) < 3:
        return _auth_response({'ok': False, 'message': 'Indica el motivo de la anulación.'}, status=400)

    with transaction.atomic():
        try:
            abono = VGAbonoCashea.objects.get(pk=int(data.get('id')))
            pago = VGPago.objects.select_for_update().get(pk=abono.pago_id)
            abono = VGAbonoCashea.objects.select_for_update().get(pk=abono.pk)
        except (TypeError, ValueError, OverflowError, VGAbonoCashea.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'El abono no existe.'}, status=404)
        if abono.transferencia_id is None:
            return _auth_response({'ok': False, 'message': 'El abono ya está anulado.'}, status=409)
        if pago.liquidacion_cashea_id:
            return _auth_response({'ok': False, 'message': 'Primero anula la liquidación del saldo de esta orden.'}, status=409)
        if VGConciliacionMovimiento.objects.filter(
            origen_tipo='transferencia', origen_id=abono.transferencia_id,
        ).exclude(estado='rechazado').exists():
            return _auth_response({'ok': False, 'message': 'Primero desvincula el depósito desde Conciliación bancaria.'}, status=409)

        transferencia = abono.transferencia
        abono.transferencia = None
        abono.motivo_anulacion = motivo
        abono.actualizado_por = request.user
        abono.save(update_fields=['transferencia', 'motivo_anulacion', 'actualizado_por', 'fecha_actualizacion'])
        transferencia.delete()

    return _auth_response({'ok': True, 'message': 'Abono anulado y saldo de la orden actualizado.'})


def _registrar_liquidacion(request, data):
    cuenta_cashea = _cuenta_cashea()
    if cuenta_cashea is None:
        return _auth_response({
            'ok': False,
            'message': 'No hay una cuenta de Cashea configurada. Márcala en Métodos de pago.',
        }, status=400)

    # La liquidacion cubre UNA semana de ventas (el reporte de Cashea es
    # semanal, de lunes a domingo): se paga cualquier dia de la semana siguiente,
    # por eso el periodo y la fecha del deposito son datos distintos.
    desde = _fecha(data.get('periodo_desde'))
    hasta = _fecha(data.get('periodo_hasta'))
    if desde is None or hasta is None:
        return _auth_response({
            'ok': False,
            'message': 'Indica la semana (desde y hasta) que cubre el reporte de Cashea.',
        }, status=400)
    if desde > hasta:
        return _auth_response({'ok': False, 'message': '"Desde" no puede ser posterior a "Hasta".'}, status=400)

    pago_ids = None
    if 'pago_ids' in data:
        if not isinstance(data['pago_ids'], list) or not data['pago_ids']:
            return _auth_response({'ok': False, 'message': 'Marca las órdenes que vas a liquidar.'}, status=400)
        try:
            pago_ids = {int(valor) for valor in data['pago_ids']}
        except (TypeError, ValueError, OverflowError):
            return _auth_response({'ok': False, 'message': 'La lista de cobros no es valida.'}, status=400)

    try:
        cuenta_destino = VGMetodoPago.objects.get(pk=int(data.get('cuenta_destino_id')), activo=True)
    except (TypeError, ValueError, VGMetodoPago.DoesNotExist):
        return _auth_response({'ok': False, 'message': 'La cuenta donde cayó el depósito no es valida.'}, status=400)
    if cuenta_destino.moneda != 'VES' or cuenta_destino.es_cashea:
        return _auth_response({
            'ok': False,
            'message': 'Cashea deposita en bolívares: elige una cuenta en Bs que no sea la de Cashea.',
        }, status=400)

    deposito_bs = _decimal(data.get('deposito_bs'))
    if deposito_bs is None or deposito_bs <= 0:
        return _auth_response({'ok': False, 'message': 'Indica los bolívares que depositó Cashea.'}, status=400)
    deposito_bs = deposito_bs.quantize(CENTIMOS)

    # Los dos totales del reporte de Cashea: lo que financio en la semana y lo
    # que paga (ya sin comisiones). Con ellos la comision sale del reporte, no
    # de una tasa, y la tasa que uso Cashea queda implicita: Bs / total en USD.
    financiado_reporte = _decimal(data.get('monto_financiado_reporte'))
    if financiado_reporte is None or financiado_reporte <= 0:
        return _auth_response({
            'ok': False,
            'message': 'Indica el saldo financiado que cubre el reporte de Cashea.',
        }, status=400)
    financiado_reporte = financiado_reporte.quantize(CENTIMOS)
    total_pagar = _decimal(data.get('total_pagar_usd'))
    if total_pagar is None or total_pagar <= 0:
        return _auth_response({
            'ok': False,
            'message': 'Indica el «Total a pagar» en dólares que dice el reporte de Cashea.',
        }, status=400)
    total_pagar = total_pagar.quantize(CENTIMOS)
    tasa = (deposito_bs / total_pagar).quantize(Decimal('0.0001'))

    ajuste = _decimal(data.get('ajuste_cancelaciones_usd'), Decimal('0'))
    if ajuste is None or ajuste < 0:
        return _auth_response({'ok': False, 'message': 'El ajuste por cancelaciones no es valido.'}, status=400)
    ajuste = ajuste.quantize(SEIS_DECIMALES)

    hoy = timezone.localdate()
    fecha_deposito = _fecha(data.get('fecha_deposito'), hoy)
    if fecha_deposito is None:
        return _auth_response({'ok': False, 'message': 'La fecha del depósito no es valida.'}, status=400)

    referencia = str(data.get('referencia', '') or '').strip()[:100]
    notas = str(data.get('notas', '') or '').strip()

    with transaction.atomic():
        candidatos = (
            VGPago.objects.select_for_update()
            .filter(metodo_pago=cuenta_cashea, estado='completado', liquidacion_cashea__isnull=True,
                    fecha_pago__date__range=(desde, hasta)).order_by('pk')
        )
        if pago_ids is not None:
            candidatos = candidatos.filter(pk__in=pago_ids)
        ids_bloqueados = list(candidatos.values_list('pk', flat=True))
        pagos = list(pagos_pendientes_cashea().filter(pk__in=ids_bloqueados))
        if pago_ids is not None:
            if len(pagos) != len(pago_ids):
                return _auth_response({
                    'ok': False,
                    'message': (
                        'Alguno de los cobros ya fue liquidado, fue anulado, no es de Cashea '
                        'o no cae dentro de la semana indicada. Recarga la lista.'
                    ),
                }, status=409)
        if not pagos:
            return _auth_response({
                'ok': False,
                'message': f'No hay cobros de Cashea pendientes entre {desde:%d/%m/%Y} y {hasta:%d/%m/%Y}.',
            }, status=400)

        financiado = sum((pago.monto - pago.cashea_abonado_usd for pago in pagos), Decimal('0')).quantize(SEIS_DECIMALES)
        # El total de Sevens debe coincidir con el del reporte de Cashea: si no,
        # falta o sobra una orden y hay que revisarla ANTES de mover dinero.
        diferencia = (financiado_reporte - financiado.quantize(CENTIMOS)).quantize(CENTIMOS)
        if abs(diferencia) > CENTIMOS:
            return _auth_response({
                'ok': False,
                'message': (
                    f'No cuadra con el reporte de Cashea: Sevens suma ${financiado.quantize(CENTIMOS)} en '
                    f'{len(pagos)} cobro(s) de la semana y el reporte indica ${financiado_reporte} '
                    f'(diferencia ${diferencia}). Revisa las órdenes antes de registrar el pago.'
                ),
                'diferencia_usd': str(diferencia),
            }, status=400)
        # El neto es el «Total a pagar» del reporte; VGTransferenciaCuenta.monto_usd
        # va en 2 decimales y la comision absorbe cualquier resto para que la
        # cuenta Cashea quede exactamente en cero.
        neto_usd = total_pagar
        financiado_neto = financiado - ajuste
        financiado_neto_centimos = financiado_neto.quantize(CENTIMOS)
        if neto_usd > financiado_neto_centimos:
            return _auth_response({
                'ok': False,
                'message': (
                    f'El depósito (${neto_usd}) es mayor a lo que se financió (${financiado.quantize(CENTIMOS)}). '
                    'Revisa el «Total a pagar» del reporte y los cobros incluidos.'
                ),
            }, status=400)
        if neto_usd < CENTIMOS:
            return _auth_response({'ok': False, 'message': 'El depósito es demasiado pequeño.'}, status=400)
        comision = Decimal('0') if neto_usd == financiado_neto_centimos else financiado_neto - neto_usd

        numero = VGCorrelativoFiscal.siguiente(SERIE_LIQUIDACION)
        codigo = f'CAS-{numero:06d}'
        concepto = f'Liquidación Cashea {codigo}'

        transferencia = VGTransferenciaCuenta.objects.create(
            fecha=fecha_deposito,
            cuenta_origen=cuenta_cashea,
            cuenta_destino=cuenta_destino,
            moneda_origen='USD',
            moneda_destino='VES',
            monto_origen=neto_usd,
            monto_destino=deposito_bs,
            tasa_cambio=tasa,
            monto_usd=neto_usd,
            referencia=referencia,
            concepto=concepto,
            creado_por=request.user,
            actualizado_por=request.user,
        )

        gasto = None
        if comision > 0:
            categoria, _ = VGCategoriaGasto.objects.get_or_create(
                nombre=CATEGORIA_COMISION, defaults={'creado_por': request.user, 'actualizado_por': request.user},
            )
            gasto = VGGasto.objects.create(
                categoria=categoria,
                descripcion=concepto,
                proveedor_nombre='Cashea',
                numero_comprobante=referencia,
                monto=comision,
                saldo_pendiente=comision,
                estado_pago='pendiente',
                fecha_gasto=fecha_deposito,
                notas=notas,
                tasa_cambio_referencia=tasa,
                moneda_origen='USD',
                creado_por=request.user,
                actualizado_por=request.user,
            )
            _registrar_abono_gasto(
                gasto, comision, cuenta_cashea, referencia or codigo, request.user, tasa_cambio_referencia=tasa,
                fecha_abono=fecha_deposito,
            )

        liquidacion = VGLiquidacionCashea.objects.create(
            numero=numero,
            fecha_deposito=fecha_deposito,
            periodo_desde=desde,
            periodo_hasta=hasta,
            cuenta_cashea=cuenta_cashea,
            cuenta_destino=cuenta_destino,
            tasa_cambio=tasa,
            deposito_bs=deposito_bs,
            monto_financiado_usd=financiado,
            ajuste_cancelaciones_usd=ajuste,
            neto_usd=neto_usd,
            comision_usd=comision,
            referencia=referencia,
            notas=notas,
            transferencia=transferencia,
            gasto=gasto,
            creado_por=request.user,
            actualizado_por=request.user,
        )
        VGPago.objects.filter(pk__in=[pago.id for pago in pagos]).update(liquidacion_cashea=liquidacion)

    liquidacion = VGLiquidacionCashea.objects.select_related('cuenta_destino', 'creado_por').get(pk=liquidacion.pk)
    return _auth_response({
        'ok': True,
        'message': f'Liquidación {liquidacion.codigo} registrada: {len(pagos)} cobros.',
        'liquidacion': _serialize_liquidacion(liquidacion),
    }, status=201)


def _anular_liquidacion(request, data):
    motivo = str(data.get('motivo', '') or '').strip()
    if not motivo:
        return _auth_response({'ok': False, 'message': 'Indica el motivo de la anulación.'}, status=400)

    with transaction.atomic():
        try:
            liquidacion = VGLiquidacionCashea.objects.select_for_update().get(pk=int(data.get('id')))
        except (TypeError, ValueError, VGLiquidacionCashea.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'La liquidación no existe.'}, status=404)
        if liquidacion.estado == 'anulada':
            return _auth_response({'ok': False, 'message': 'La liquidación ya está anulada.'}, status=409)

        transferencia = liquidacion.transferencia
        gasto = liquidacion.gasto
        VGPago.objects.filter(liquidacion_cashea=liquidacion).update(liquidacion_cashea=None)
        liquidacion.estado = 'anulada'
        liquidacion.notas = f'{liquidacion.notas}\nANULADA: {motivo}'.strip()
        liquidacion.transferencia = None
        liquidacion.gasto = None
        liquidacion.actualizado_por = request.user
        liquidacion.save(update_fields=['estado', 'notas', 'transferencia', 'gasto', 'actualizado_por', 'fecha_actualizacion'])
        # Estos dos registros existen solo por esta liquidacion: al anularla se
        # retiran para que la cuenta Cashea y el banco vuelvan a su saldo previo.
        if transferencia is not None:
            transferencia.delete()
        if gasto is not None:
            gasto.abonos.all().delete()
            gasto.delete()

    return _auth_response({
        'ok': True,
        'message': f'Liquidación {liquidacion.codigo} anulada: sus cobros vuelven a estar por cobrar.',
    })

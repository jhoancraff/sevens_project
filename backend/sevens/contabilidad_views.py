"""
Vistas del modulo de Contabilidad: metodos de pago configurables y el
cuadre de caja diario (totales por metodo, consignaciones y cierre).
Separado de api_views.py (que cubre todo lo propio del restaurante:
menu, inventario, pedidos, cocina, checkout...) para que ninguno de los
dos archivos seguiera creciendo junto por cosas sin relacion.
"""
import json
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie

from .api_views import (
    _costo_con_margen_detalle,
    _product_recipe_components,
    _costo_unitario_efectivo,
    _load_preparation_cost_map,
    _serialize_detalle_adicionales,
    _serialize_detalle_opciones,
)
from .impresion_lpd import imprimir_cierre_lote_pos
from .lotes_pos import (
    LoteError,
    acreditar_lote,
    anular_lote,
    aplicar_cambio_metodo_pago,
    asignar_ingreso_extra_a_lote,
    autoclausurar_lotes_abiertos,
    backfill_historico_metodo,
    cerrar_lote,
    confirmar_traslado,
    destinos_traslado,
    previsualizar_traslado,
    mover_pago_de_lote,
    monto_bs_ingreso_extra,
    monto_bs_pago,
    recalcular_lote,
    reubicar_ingreso_extra,
    reabrir_lote,
    revertir_acreditacion,
    validar_cambio_metodo_pago,
)
from .auth_helpers import _auth_response, _get_role_name, _is_admin_user, _is_cajera_user, _is_owner_user
from .cierre_turno import mensaje_pendientes_cierre_de_caja, pendientes_para_cierre_de_caja
from .models import (
    VGAbonoCompra,
    VGCierreCaja,
    VGConciliacionBancaria,
    VGConciliacionMovimiento,
    VGConsignacionCaja,
    VGCorreccionMetodoPago,
    VGDetallePedido,
    VGComidaEmpleados,
    VGConfiguracionCosteo,
    VGGasto,
    VGIngrediente,
    VGIngresoExtra,
    VGLotePOS,
    VGTrasladoLotePOS,
    VGMetodoPago,
    VGNotaEntrega,
    VGPago,
    VGTransferenciaCuenta,
)
from .tasa_cambio import tasa_cambio_para_registro
from .reportes import (
    cashea_por_cobrar_total,
    desglose_caja_por_moneda,
    detalle_cuentas_cobradas_rango,
    detalle_cuentas_por_cobrar_rango,
    detalle_flujo_banco_dia,
    detalle_ventas_rango,
    disponibilidad_por_cuenta,
    efectivo_esperado_dia,
    efectivo_esperado_por_moneda,
    gastos_efectivo_dia,
    pos_por_cobrar_transitorio,
    resumen_cuadre_caja_rango,
    resumen_flujo_banco_mes,
    resumen_ventas_rango,
    tasa_para_fecha,
    total_consignado,
    totales_pagos_por_metodo,
)


def _serialize_metodo_pago(metodo):
    return {
        'id': metodo.id,
        'nombre': metodo.nombre,
        'moneda': metodo.moneda,
        'es_efectivo': metodo.es_efectivo,
        'cuenta_bancaria': metodo.cuenta_bancaria,
        'activo': metodo.activo,
        'es_punto_venta': metodo.es_punto_venta,
        'es_cashea': metodo.es_cashea,
    }


def metodos_pago_activos_view(request):
    """Metodos de pago activos, para el selector de cobro. Cualquier usuario autenticado."""
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not request.user.is_authenticated:
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion.'}, status=401)

    metodos = VGMetodoPago.objects.filter(activo=True).order_by('nombre')
    return _auth_response({
        'ok': True,
        'metodos_pago': [_serialize_metodo_pago(metodo) for metodo in metodos],
        # Largo habitual del número de orden de Cashea (0 = sin comprobación).
        'cashea_orden_digitos': settings.CASHEA_ORDEN_DIGITOS,
        # Solo una administradora puede cambiar la inicial de un cobro con Cashea; la cajera solo la orden.
        'puede_corregir_cashea_dinero': bool(_is_admin_user(request.user)),
    })


def _serialize_ingreso_extra(ingreso):
    return {
        'id': ingreso.id,
        'tipo': ingreso.tipo,
        'tipo_label': ingreso.get_tipo_display(),
        'monto': str(ingreso.monto),
        'moneda': ingreso.metodo_pago.moneda,
        'tasa_cambio_referencia': str(ingreso.tasa_cambio_referencia) if ingreso.tasa_cambio_referencia is not None else None,
        'descripcion': ingreso.descripcion,
        'metodo_pago_id': ingreso.metodo_pago_id,
        'metodo_pago_nombre': ingreso.metodo_pago.nombre,
        'lote_pos_id': ingreso.lote_pos_id,
        'lote_pos_estado': ingreso.lote_pos.estado if ingreso.lote_pos_id else None,
        'lote_pos_codigo': f'LOTE-{ingreso.lote_pos.numero:06d}' if ingreso.lote_pos_id else None,
        'registrado_por': ingreso.creado_por.get_full_name() or ingreso.creado_por.username if ingreso.creado_por else '',
        'fecha_creacion': ingreso.fecha_creacion.isoformat(),
        'anulado_en': ingreso.fecha_anulacion.isoformat() if ingreso.fecha_anulacion else None,
        'anulado_por': ingreso.anulado_por.get_username() if ingreso.anulado_por_id else None,
        'anulacion_solicitada_por': ingreso.anulacion_solicitada_por.get_username() if ingreso.anulacion_solicitada_por_id else None,
        'motivo_anulacion': ingreso.motivo_anulacion,
    }


@csrf_exempt
def ingresos_extra_view(request):
    """
    Propinas y "pagos extra" (el redondeo que el cliente no pidio de vuelta) que
    la cajera cobra junto con la nota de entrega pero que no son parte de la
    venta — ver VGIngresoExtra. Reservado a cajera/admin/contador, igual que el
    resto de Cobro.
    """
    if request.method not in ['GET', 'POST']:
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not (_is_cajera_user(request.user) or _is_admin_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para registrar esto.'}, status=401)

    if request.method == 'GET':
        # Solo las de HOY: esta lista vive en Cobro, donde la cajera registra y
        # revisa las propinas/pagos extra de su turno actual — el historial
        # completo por fecha ya se ve en el cuadre de caja (diario o por rango).
        ingresos = (
            VGIngresoExtra.objects.vigentes()
            .filter(fecha_creacion__date=timezone.localdate())
            .exclude(tipo='ingreso_no_facturado')
            .select_related('metodo_pago', 'creado_por', 'lote_pos')
            .order_by('-fecha_creacion')
        )
        return _auth_response({'ok': True, 'ingresos': [_serialize_ingreso_extra(ingreso) for ingreso in ingresos]})

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    tipo = str(data.get('tipo', '')).strip().lower()
    if tipo not in {clave for clave, _ in VGIngresoExtra.TIPOS}:
        return _auth_response({'ok': False, 'message': 'Tipo invalido.'}, status=400)

    descripcion = str(data.get('descripcion', '') or '').strip()
    # Unica diferencia de validacion entre tipos: un ingreso no facturado (sin
    # cobro de venta detras) solo se puede documentar con su descripcion — sin
    # eso no hay forma de saber despues de donde salio ese dinero. Propina/
    # pago_extra siguen con descripcion opcional, sin cambios.
    if tipo == 'ingreso_no_facturado' and not descripcion:
        return _auth_response({
            'ok': False,
            'message': 'La descripción es obligatoria para un ingreso no facturado.',
        }, status=400)

    try:
        monto_input = Decimal(str(data.get('monto', '')))
    except InvalidOperation:
        return _auth_response({'ok': False, 'message': 'El monto no es valido.'}, status=400)
    if monto_input <= 0:
        return _auth_response({'ok': False, 'message': 'El monto debe ser mayor a cero.'}, status=400)

    try:
        metodo_pago = VGMetodoPago.objects.get(pk=int(data.get('metodo_pago_id')), activo=True)
    except (TypeError, ValueError, VGMetodoPago.DoesNotExist):
        return _auth_response({'ok': False, 'message': 'Selecciona una cuenta valida.'}, status=400)

    # Igual que nota_entrega_abono_view/factura_abono_view: monto_input llega en
    # la moneda de la cuenta elegida (lo que la cajera cuenta y escribe), pero
    # VGIngresoExtra.monto se guarda siempre en USD. Si la cuenta es en
    # bolivares, se congela la tasa BCV de este momento — de lo contrario un
    # monto en bolivares se guardaria tal cual como si fueran dolares, inflando
    # el registro (1.000 Bs pasarian a contarse como $1.000). Se redondea a 6
    # decimales, no 2: con la tasa BCV actual, redondear a centavos de dolar
    # perdia varios bolivares al reconvertir para mostrarlo (ver
    # VGIngresoExtra.monto).
    if metodo_pago.moneda == 'VES':
        tasa_conversion = tasa_cambio_para_registro()
        if not tasa_conversion or tasa_conversion <= 0:
            return _auth_response({
                'ok': False,
                'message': 'No hay tasa de cambio disponible para convertir el monto a dolares.',
            }, status=400)
        monto = (monto_input / tasa_conversion).quantize(Decimal('0.000001'))
    else:
        tasa_conversion = None
        monto = monto_input.quantize(Decimal('0.000001'))

    try:
        with transaction.atomic():
            metodo_pago = VGMetodoPago.objects.select_for_update().get(pk=metodo_pago.pk, activo=True)
            ingreso = VGIngresoExtra.objects.create(
                tipo=tipo, monto=monto, tasa_cambio_referencia=tasa_conversion,
                descripcion=descripcion, metodo_pago=metodo_pago, creado_por=request.user,
            )
            lote = asignar_ingreso_extra_a_lote(ingreso, request.user)
    except VGMetodoPago.DoesNotExist:
        return _auth_response({'ok': False, 'message': 'La cuenta elegida ya no está activa.'}, status=400)
    except LoteError as error:
        return _auth_response({'ok': False, 'message': str(error)}, status=400)
    # 'Propina' es femenino, 'Pago extra'/'Ingreso no facturado' son
    # masculinos — un solo f-string con "registrada" fijo quedaba mal
    # concordado para estos dos ultimos.
    participio = 'registrada' if tipo == 'propina' else 'registrado'
    mensaje = f'{ingreso.get_tipo_display()} {participio} correctamente.'
    if lote:
        mensaje += f' Lote #{lote.numero}, pendiente de acreditación.'
    return _auth_response({
        'ok': True,
        'message': mensaje,
        'ingreso': _serialize_ingreso_extra(ingreso),
    }, status=201)


@ensure_csrf_cookie
def admin_ingresos_no_facturados_view(request):
    """
    Historial administrativo de ingresos no facturados (VGIngresoExtra,
    tipo='ingreso_no_facturado') — a diferencia de ingresos_extra_view (que
    solo trae los de HOY, pensado para que la cajera revise su turno en
    Cobro), este es el historial completo por rango de fechas y cuenta, solo
    para administradores. Nunca mezcla con propina/pago_extra.
    """
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    desde_raw = request.GET.get('desde')
    hasta_raw = request.GET.get('hasta')
    try:
        desde = date.fromisoformat(desde_raw) if desde_raw else timezone.localdate().replace(day=1)
        hasta = date.fromisoformat(hasta_raw) if hasta_raw else timezone.localdate()
    except ValueError:
        return _auth_response({'ok': False, 'message': 'Las fechas no son validas.'}, status=400)
    if desde > hasta:
        return _auth_response({'ok': False, 'message': '"Desde" no puede ser posterior a "Hasta".'}, status=400)

    ingresos_qs = (
        VGIngresoExtra.objects
        .filter(tipo='ingreso_no_facturado', fecha_creacion__date__gte=desde, fecha_creacion__date__lte=hasta)
        .select_related('metodo_pago', 'creado_por', 'lote_pos', 'anulado_por', 'anulacion_solicitada_por')
    )

    metodo_pago_id_raw = request.GET.get('metodo_pago_id')
    if metodo_pago_id_raw not in (None, ''):
        try:
            ingresos_qs = ingresos_qs.filter(metodo_pago_id=int(metodo_pago_id_raw))
        except ValueError:
            return _auth_response({'ok': False, 'message': 'La cuenta indicada no es valida.'}, status=400)

    ingresos = list(ingresos_qs.order_by('-fecha_creacion'))

    return _auth_response({
        'ok': True,
        'desde': desde.isoformat(),
        'hasta': hasta.isoformat(),
        'ingresos': [_serialize_ingreso_extra(ingreso) for ingreso in ingresos],
        'total': str(sum((ingreso.monto for ingreso in ingresos if not ingreso.fecha_anulacion), Decimal('0')).quantize(Decimal('0.01'))),
    })


@csrf_exempt
def admin_metodos_pago_view(request):
    """Gestion de los tipos de metodo de pago disponibles al cobrar. Solo administrador."""
    if request.method not in ['GET', 'POST']:
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    if request.method == 'GET':
        metodos = VGMetodoPago.objects.order_by('nombre')
        return _auth_response({'ok': True, 'metodos_pago': [_serialize_metodo_pago(metodo) for metodo in metodos]})

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    action = str(data.get('action', '')).strip().lower()

    if action == 'marcar_cashea':
        try:
            metodo = VGMetodoPago.objects.get(pk=int(data.get('id')))
        except (TypeError, ValueError, VGMetodoPago.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'El metodo de pago no existe.'}, status=400)

        es_cashea = bool(data.get('es_cashea'))
        if es_cashea:
            if metodo.moneda != 'USD':
                return _auth_response({
                    'ok': False,
                    'message': 'La cuenta de Cashea debe estar en dólares (Cashea financia en USD).',
                }, status=400)
            if metodo.es_efectivo or metodo.es_punto_venta:
                return _auth_response({
                    'ok': False,
                    'message': 'Un método de efectivo o de punto de venta no puede ser la cuenta de Cashea.',
                }, status=400)
            otra = VGMetodoPago.objects.filter(es_cashea=True).exclude(pk=metodo.pk).first()
            if otra is not None:
                return _auth_response({
                    'ok': False,
                    'message': f'Ya existe una cuenta de Cashea ("{otra.nombre}"). Solo puede haber una.',
                }, status=400)
        metodo.es_cashea = es_cashea
        metodo.actualizado_por = request.user
        metodo.save(update_fields=['es_cashea', 'actualizado_por', 'fecha_actualizacion'])
        return _auth_response({
            'ok': True,
            'message': 'Método actualizado.',
            'metodo_pago': _serialize_metodo_pago(metodo),
        })

    if action == 'create':
        nombre = str(data.get('nombre', '')).strip()
        if not nombre:
            return _auth_response({'ok': False, 'message': 'El nombre es obligatorio.'}, status=400)
        if VGMetodoPago.objects.filter(nombre__iexact=nombre).exists():
            return _auth_response({'ok': False, 'message': 'Ya existe un metodo de pago con ese nombre.'}, status=400)

        moneda = str(data.get('moneda', 'USD')).strip().upper()
        if moneda not in {clave for clave, _ in VGMetodoPago.MONEDAS}:
            return _auth_response({'ok': False, 'message': 'La moneda debe ser USD o VES.'}, status=400)

        metodo = VGMetodoPago.objects.create(
            nombre=nombre,
            moneda=moneda,
            es_efectivo=bool(data.get('es_efectivo')),
            cuenta_bancaria=str(data.get('cuenta_bancaria', '') or '').strip(),
            creado_por=request.user,
        )
        return _auth_response({
            'ok': True,
            'message': 'Metodo de pago creado correctamente.',
            'metodo_pago': _serialize_metodo_pago(metodo),
        }, status=201)

    if action == 'toggle_activo':
        try:
            metodo = VGMetodoPago.objects.get(pk=int(data.get('id')))
        except (TypeError, ValueError, VGMetodoPago.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'El metodo de pago no existe.'}, status=400)

        metodo.activo = not metodo.activo
        metodo.actualizado_por = request.user
        metodo.save(update_fields=['activo', 'actualizado_por', 'fecha_actualizacion'])
        return _auth_response({
            'ok': True,
            'message': 'Metodo de pago actualizado correctamente.',
            'metodo_pago': _serialize_metodo_pago(metodo),
        })

    if action == 'actualizar_cuenta_bancaria':
        try:
            metodo = VGMetodoPago.objects.get(pk=int(data.get('id')))
        except (TypeError, ValueError, VGMetodoPago.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'El metodo de pago no existe.'}, status=400)

        metodo.cuenta_bancaria = str(data.get('cuenta_bancaria', '') or '').strip()
        metodo.actualizado_por = request.user
        metodo.save(update_fields=['cuenta_bancaria', 'actualizado_por', 'fecha_actualizacion'])
        return _auth_response({
            'ok': True,
            'message': 'Banco actualizado correctamente.',
            'metodo_pago': _serialize_metodo_pago(metodo),
        })

    if action == 'marcar_punto_venta':
        try:
            metodo = VGMetodoPago.objects.get(pk=int(data.get('id')))
        except (TypeError, ValueError, VGMetodoPago.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'El metodo de pago no existe.'}, status=400)

        es_punto_venta = bool(data.get('es_punto_venta'))
        if es_punto_venta and metodo.moneda != 'VES':
            return _auth_response({
                'ok': False,
                'message': 'Solo un metodo en bolivares puede ser punto de venta.',
            }, status=400)
        with transaction.atomic():
            metodo = VGMetodoPago.objects.select_for_update().get(pk=metodo.id)
            if not es_punto_venta and VGLotePOS.objects.filter(metodo_pago=metodo, estado__in=('abierto', 'cerrado')).exists():
                return _auth_response({
                    'ok': False,
                    'message': 'Este metodo tiene lotes abiertos o cerrados sin acreditar: acreditalos antes de quitarle punto de venta.',
                }, status=400)

            activando = es_punto_venta and not metodo.es_punto_venta
            metodo.es_punto_venta = es_punto_venta
            metodo.actualizado_por = request.user
            metodo.save(update_fields=['es_punto_venta', 'actualizado_por', 'fecha_actualizacion'])
            # Al marcar el metodo como POS por primera vez, sus cobros anteriores se agrupan
            # en lotes historicos ya acreditados para no alterar los saldos que el usuario ya conoce.
            lotes_historicos = backfill_historico_metodo(metodo, request.user) if activando else 0
        return _auth_response({
            'ok': True,
            'message': 'Metodo actualizado.' + (
                f' Se agruparon {lotes_historicos} dias de cobros anteriores en lotes historicos ya acreditados.' if lotes_historicos else ''
            ),
            'lotes_historicos_creados': lotes_historicos,
            'metodo_pago': _serialize_metodo_pago(metodo),
        })

    return _auth_response({'ok': False, 'message': 'Accion invalida.'}, status=400)


def _parse_fecha_reporte(raw_value):
    if not raw_value:
        return timezone.localdate()
    try:
        return date.fromisoformat(str(raw_value))
    except ValueError:
        return None


def _parse_rango_o_fecha_reporte(request):
    """
    Los reportes de detalle del cuadre de caja (ventas, cuentas por cobrar,
    cuentas cobradas) se piden con un solo `fecha` desde el cuadre diario, o
    con `desde`/`hasta` cuando se entra desde el cuadre por rango — mismo
    endpoint para los dos casos, reusando toda la logica de reportes.py
    (que ya trabaja en terminos de un rango, siendo un dia solo el caso
    desde == hasta). Devuelve (desde, hasta) o (None, None) si algo es
    invalido.
    """
    desde_raw = request.GET.get('desde')
    hasta_raw = request.GET.get('hasta')
    if desde_raw or hasta_raw:
        try:
            desde = date.fromisoformat(str(desde_raw))
            hasta = date.fromisoformat(str(hasta_raw))
        except (TypeError, ValueError):
            return None, None
        if desde > hasta or (hasta - desde).days + 1 > MAX_DIAS_RANGO_CUADRE_CAJA:
            return None, None
        return desde, hasta

    fecha = _parse_fecha_reporte(request.GET.get('fecha'))
    if fecha is None:
        return None, None
    return fecha, fecha


def _serialize_consignacion(consignacion):
    return {
        'id': consignacion.id,
        'monto': str(consignacion.monto),
        'notas': consignacion.notas,
        'creado_por': consignacion.creado_por.get_full_name() or consignacion.creado_por.username if consignacion.creado_por else '',
        'fecha_creacion': consignacion.fecha_creacion.isoformat(),
    }


def _serialize_cashea_por_cobrar():
    """Lo que Cashea nos debe hoy (cobros sin liquidar), para los reportes de «por cobrar»."""
    datos = cashea_por_cobrar_total()
    return {'total_usd': str(datos['total_usd']), 'cantidad': datos['cantidad']}


def _serialize_desglose_caja(desglose):
    def _serialize_balde(balde):
        data = {'total_usd': str(balde['total_usd'])}
        if 'total_bs' in balde:
            data['total_bs'] = str(balde['total_bs']) if balde['total_bs'] is not None else None
        return data

    return {clave: _serialize_balde(balde) for clave, balde in desglose.items()}


def _mensaje_cierre_de_turno_cerrado(registro):
    """Rechazo a un cambio de cuenta de un cobro/propina que ya quedo en un acta de cierre de turno."""
    return (
        f'Este movimiento ya está en el cierre de turno CT-{registro.cierre_turno.numero:06d}: '
        'solo un administrador puede cambiar su cuenta (el cambio queda marcado como modificado después del cierre).'
    )


def _serialize_cierre_caja(cierre):
    if cierre is None:
        return None
    return {
        'efectivo_esperado': str(cierre.efectivo_esperado),
        'total_consignado': str(cierre.total_consignado),
        'efectivo_contado_final': str(cierre.efectivo_contado_final),
        'diferencia': str(cierre.diferencia),
        'conteo_efectivo_realizado': cierre.conteo_efectivo_realizado,
        'pos_por_acreditar_usd': str(cierre.pos_por_acreditar_usd),
        'notas': cierre.notas,
        'cerrado_por': cierre.creado_por.get_full_name() or cierre.creado_por.username if cierre.creado_por else '',
        'fecha_creacion': cierre.fecha_creacion.isoformat(),
    }


def _serialize_pago_dia(pago):
    tasa_documento_origen = None
    if pago.nota_entrega_id:
        origen = f'Nota {pago.nota_entrega.codigo}'
        tasa_documento_origen = pago.nota_entrega.tasa_cambio_referencia
    elif pago.factura_id:
        origen = f'Factura Nº {pago.factura.numero_factura}' if pago.factura.numero_factura else f'Factura #{pago.factura_id}'
        tasa_documento_origen = pago.factura.tasa_cambio_referencia
    elif pago.pedido_id:
        origen = f'Pedido #{pago.pedido_id}'
    else:
        origen = '—'
    return {
        'id': pago.id,
        'monto': str(pago.monto),
        'metodo_pago_id': pago.metodo_pago_id,
        'metodo_pago_nombre': pago.metodo_pago.nombre,
        'moneda': pago.metodo_pago.moneda,
        'origen': origen,
        'referencia': pago.referencia,
        'registrado_por': (pago.creado_por.get_full_name() or pago.creado_por.username) if pago.creado_por else '',
        'fecha_pago': pago.fecha_pago.isoformat(),
        # tasa_cambio_referencia: la tasa BCV congelada con la que se calculo
        # ESTE pago (ver nota_entrega_abono_view/factura_abono_view). Cuando
        # difiere de tasa_documento_origen es porque el fiado se cobro en un
        # dia distinto al de la nota/factura y se recalculo al BCV del dia
        # del cobro (ver totales_pagos_por_metodo en reportes.py) — el
        # frontend usa esta diferencia para mostrar el aviso de recalculo.
        'tasa_cambio_referencia': str(pago.tasa_cambio_referencia) if pago.tasa_cambio_referencia is not None else None,
        'tasa_documento_origen': str(tasa_documento_origen) if tasa_documento_origen is not None else None,
    }


def _serialize_correccion_metodo(correccion):
    return {
        'motivo': correccion.motivo,
        'metodo_anterior': correccion.metodo_anterior.nombre,
        'metodo_nuevo': correccion.metodo_nuevo.nombre,
        'corregido_por': (correccion.creado_por.get_full_name() or correccion.creado_por.username) if correccion.creado_por else '',
        'fecha_creacion': correccion.fecha_creacion.isoformat(),
    }


def _ultimas_correcciones_por_registro(tipo, registro_ids):
    """
    Ultima VGCorreccionMetodoPago de cada registro (tipo, id) — para mostrar el
    motivo del ultimo cambio de cuenta junto al pago/ingreso extra en el cuadre
    de caja (ver reporte_cuadre_caja_view).
    """
    if not registro_ids:
        return {}
    correcciones = (
        VGCorreccionMetodoPago.objects
        .filter(tipo=tipo, registro_id__in=registro_ids)
        .select_related('metodo_anterior', 'metodo_nuevo', 'creado_por')
        .order_by('registro_id', '-fecha_creacion')
    )
    resultado = {}
    for correccion in correcciones:
        # order_by ya deja la mas reciente primero dentro de cada registro_id —
        # la primera que se ve por id es la ultima corregida.
        if correccion.registro_id not in resultado:
            resultado[correccion.registro_id] = _serialize_correccion_metodo(correccion)
    return resultado


def _puede_anular_extra(usuario):
    return _is_owner_user(usuario) or _get_role_name(usuario).lower() == 'administrador'


def _bloqueo_extra(ingreso, caja_cerrada, vinculos):
    if ingreso.cierre_turno_id:
        return 'El movimiento ya está en un cierre de turno.'
    if caja_cerrada:
        return 'La caja de ese día ya está cerrada.'
    if ingreso.lote_pos_id and ingreso.lote_pos.estado != 'abierto':
        return f'El lote POS #{ingreso.lote_pos.numero} está {ingreso.lote_pos.estado}.'
    if ingreso.pk in vinculos:
        return 'Revisa la conciliación bancaria. Desvincula el movimiento o rechaza la sugerencia antes de anular.'
    return ''


def _vinculos_extra(ids):
    return VGConciliacionMovimiento.objects.filter(
        origen_tipo='ingreso_extra', origen_id__in=ids, estado__in=['sugerido', 'confirmado'],
    ).values_list('origen_id', flat=True)


def _historial_anulaciones(desde, hasta):
    anulados = VGIngresoExtra.objects.filter(
        fecha_creacion__date__range=(desde, hasta), fecha_anulacion__isnull=False,
        tipo__in=['propina', 'pago_extra'],
    ).select_related('metodo_pago', 'creado_por', 'lote_pos', 'anulado_por').order_by('-fecha_anulacion')
    return [{
        **_serialize_ingreso_extra(item),
        'anulado_por': item.anulado_por.get_full_name() or item.anulado_por.username,
        'fecha_anulacion': item.fecha_anulacion.isoformat(),
        'motivo_anulacion': item.motivo_anulacion,
    } for item in anulados]


@transaction.atomic
def _anular_ingreso_extra(request, data, fecha):
    if not _puede_anular_extra(request.user):
        return _auth_response({'ok': False, 'message': 'Solo administración puede anular.'}, status=403)
    motivo = data.get('motivo')
    if not isinstance(motivo, str) or not 1 <= len(motivo.strip()) <= 500:
        return _auth_response({'ok': False, 'message': 'Escribe un motivo de hasta 500 caracteres.'}, status=400)
    registro_id = data.get('id')
    if isinstance(registro_id, str) and registro_id.isdecimal() and len(registro_id) <= 19:
        registro_id = int(registro_id)
    if type(registro_id) is not int or not 0 < registro_id < 2**63:
        return _auth_response({'ok': False, 'message': 'Registro inválido.'}, status=400)

    # El lote se bloquea antes del ingreso, igual que al cambiar de cuenta.
    consulta = VGIngresoExtra.objects.filter(
        pk=registro_id, fecha_creacion__date=fecha, tipo__in=['propina', 'pago_extra'],
    )
    lote_id = consulta.values_list('lote_pos_id', flat=True).first()
    lote = VGLotePOS.objects.select_for_update().get(pk=lote_id) if lote_id else None
    # Un traslado POS puede tener bloqueado el ingreso y esperar por el lote.
    ingreso = consulta.select_for_update(skip_locked=True).first()
    if not ingreso and consulta.exists():
        return _auth_response({'ok': False, 'message': 'Movimiento en uso. Intenta de nuevo.'}, status=409)
    if not ingreso:
        return _auth_response({'ok': False, 'message': 'No existe ese pago extra o propina en la fecha.'}, status=404)
    if ingreso.fecha_anulacion:
        return _auth_response({'ok': False, 'message': 'El movimiento ya fue anulado.'}, status=409)
    if ingreso.lote_pos_id != lote_id or data.get('metodo_pago_id', ingreso.metodo_pago_id) != ingreso.metodo_pago_id:
        return _auth_response({'ok': False, 'message': 'Cambió la cuenta o el lote. Actualiza el reporte.'}, status=409)

    bloqueo = _bloqueo_extra(ingreso, VGCierreCaja.objects.filter(fecha=fecha).exists(), _vinculos_extra([ingreso.pk]))
    if bloqueo:
        return _auth_response({'ok': False, 'message': bloqueo}, status=409)
    ingreso.fecha_anulacion = timezone.now()
    ingreso.anulado_por = ingreso.actualizado_por = request.user
    ingreso.motivo_anulacion = motivo.strip()
    ingreso.save(update_fields=['fecha_anulacion', 'anulado_por', 'motivo_anulacion', 'actualizado_por', 'fecha_actualizacion'])
    if lote:
        recalcular_lote(lote)
    return _auth_response({'ok': True, 'message': 'Anulación registrada.'})


@csrf_exempt
def reporte_cuadre_caja_view(request):
    """
    Cuadre de caja diario: totales cobrados por metodo de pago (VGPago, mas
    propinas/pagos extra de VGIngresoExtra sumadas ahi mismo — ver
    totales_pagos_por_metodo), consignaciones parciales del turno y el cierre
    final del dia (unico por fecha, lo hace la ultima persona del turno).

    Tambien permite corregir la cuenta (metodo_pago) de un pago o un ingreso
    extra de ese dia — ver la accion 'cambiar_metodo_pago' — para cuando la
    cajera se equivoca de cuenta al cobrar y el dinero necesita "moverse" a la
    cuenta correcta para que el cuadre coincida con lo que de verdad hay en el
    banco.
    """
    if request.method not in ['GET', 'POST']:
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para ver este reporte.'}, status=401)

    if request.method == 'GET':
        fecha = _parse_fecha_reporte(request.GET.get('fecha'))
        if fecha is None:
            return _auth_response({'ok': False, 'message': 'Fecha invalida.'}, status=400)

        totales = totales_pagos_por_metodo(fecha)
        consignaciones = VGConsignacionCaja.objects.filter(fecha=fecha).select_related('creado_por')
        ingresos_extra_dia = (
            VGIngresoExtra.objects.vigentes()
            .filter(fecha_creacion__date=fecha)
            .exclude(tipo='ingreso_no_facturado')
            .select_related('metodo_pago', 'creado_por', 'lote_pos')
            .order_by('-fecha_creacion')
        )
        pagos_dia = (
            VGPago.objects
            .filter(fecha_pago__date=fecha, estado='completado')
            .select_related('metodo_pago', 'nota_entrega', 'factura', 'creado_por')
            .order_by('-fecha_pago')
        )
        cierre = VGCierreCaja.objects.filter(fecha=fecha).select_related('creado_por').first()
        tasa = tasa_para_fecha(fecha)

        correcciones_pago = _ultimas_correcciones_por_registro('pago', [item.id for item in pagos_dia])
        puede_anular = _puede_anular_extra(request.user)
        vinculados = set(_vinculos_extra([i.pk for i in ingresos_extra_dia])) if puede_anular else set()
        correcciones_ingreso = _ultimas_correcciones_por_registro('ingreso_extra', [item.id for item in ingresos_extra_dia])
        cuentas_disp, _bancos_disp = disponibilidad_por_cuenta(fecha)
        # La cuenta "Por cobrar a Cashea" no es dinero disponible.
        disponibilidad_real = sum(
            (cuenta['saldo_usd_tasa_actual'] for cuenta in cuentas_disp if not cuenta['es_cashea']), Decimal('0'),
        )

        return _auth_response({
            'ok': True,
            'fecha': fecha.isoformat(),
            'tasa_bcv': str(tasa) if tasa is not None else None,
            'totales_por_metodo': [
                {
                    **item,
                    'ventas': str(item['ventas']),
                    'ingresos_extra': str(item['ingresos_extra']),
                    'total': str(item['total']),
                    'total_bs': str(item['total_bs']) if item['total_bs'] is not None else None,
                }
                for item in totales
            ],
            'total_general': str(sum(item['total'] for item in totales)),
            'resumen_ventas': {
                key: str(value) for key, value in resumen_ventas_rango(fecha, fecha).items()
            },
            'desglose_caja': _serialize_desglose_caja(desglose_caja_por_moneda(fecha)),
            'cashea_por_cobrar': _serialize_cashea_por_cobrar(),
            'consignaciones': [_serialize_consignacion(item) for item in consignaciones],
            'total_consignado': str(total_consignado(fecha)),
            'puede_anular_extra': puede_anular,
            'anulaciones_extra': _historial_anulaciones(fecha, fecha) if puede_anular else [],
            'ingresos_extra_dia': [
                {
                    **_serialize_ingreso_extra(item), 'ultima_correccion': correcciones_ingreso.get(item.id),
                    'bloqueo_anulacion': _bloqueo_extra(item, cierre is not None, vinculados) if puede_anular else '',
                }
                for item in ingresos_extra_dia
            ],
            'total_ingresos_extra_dia': str(sum((item.monto for item in ingresos_extra_dia), Decimal('0'))),
            'pagos_dia': [
                {**_serialize_pago_dia(item), 'ultima_correccion': correcciones_pago.get(item.id)}
                for item in pagos_dia
            ],
            'metodos_pago': [_serialize_metodo_pago(metodo) for metodo in VGMetodoPago.objects.filter(activo=True).order_by('nombre')],
            'gastos_efectivo_dia': str(gastos_efectivo_dia(fecha)),
            'efectivo_esperado_preview': str(efectivo_esperado_dia(fecha)),
            'efectivo_por_moneda': {
                clave: (str(valor) if valor is not None else None)
                for clave, valor in efectivo_esperado_por_moneda(fecha).items()
            },
            'cierre': _serialize_cierre_caja(cierre),
            'pos': _bloque_pos_cuadre(fecha, disponibilidad_real),
            # Cierres de turno que faltan para poder cerrar la caja de este dia.
            'cierre_turno_pendiente': pendientes_para_cierre_de_caja(fecha) if cierre is None else None,
        })

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    action = str(data.get('action', '')).strip().lower()
    fecha = _parse_fecha_reporte(data.get('fecha'))
    if fecha is None:
        return _auth_response({'ok': False, 'message': 'Fecha invalida.'}, status=400)

    if action == 'anular_ingreso_extra':
        if request.content_type != 'application/json':
            return _auth_response({'ok': False, 'message': 'Se requiere JSON.'}, status=415)
        return _anular_ingreso_extra(request, data, fecha)

    if action == 'cambiar_metodo_pago':
        tipo = str(data.get('tipo', '')).strip().lower()
        if tipo not in ('pago', 'ingreso_extra'):
            return _auth_response({'ok': False, 'message': 'Tipo invalido.'}, status=400)

        # Obligatorio a propósito — ver el docstring de VGCorreccionMetodoPago:
        # es lo que deja un rastro auditable de POR QUÉ se movió cada plata
        # entre cuentas, no solo que se movió.
        motivo = str(data.get('motivo', '') or '').strip()
        if not motivo:
            return _auth_response({'ok': False, 'message': 'El motivo del cambio es obligatorio.'}, status=400)

        try:
            registro_id = int(data.get('id'))
        except (TypeError, ValueError):
            return _auth_response({'ok': False, 'message': 'Registro invalido.'}, status=400)

        try:
            metodo_nuevo = VGMetodoPago.objects.get(pk=int(data.get('metodo_pago_id')), activo=True)
        except (TypeError, ValueError, VGMetodoPago.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'Selecciona una cuenta valida.'}, status=400)

        if tipo == 'pago':
            with transaction.atomic():
                try:
                    pago = VGPago.objects.select_for_update(of=('self',)).select_related('metodo_pago').get(
                        pk=registro_id, fecha_pago__date=fecha, estado='completado',
                    )
                except VGPago.DoesNotExist:
                    return _auth_response({'ok': False, 'message': 'El pago no existe en esta fecha.'}, status=404)

                metodo_anterior = pago.metodo_pago
                if metodo_nuevo.id == pago.metodo_pago_id:
                    return _auth_response({'ok': False, 'message': 'Ya está en esa cuenta.'}, status=400)
                if pago.cierre_turno_id and not _is_admin_user(request.user):
                    return _auth_response({'ok': False, 'message': _mensaje_cierre_de_turno_cerrado(pago)}, status=400)

                # Un cobro que ya esta en un lote POS cerrado/acreditado no se mueve de
                # cuenta sin reabrir el lote antes (su dinero ya esta en una maquina y un banco).
                bloqueo_lote = validar_cambio_metodo_pago(pago)
                if bloqueo_lote:
                    return _auth_response({'ok': False, 'message': bloqueo_lote}, status=400)
                if metodo_nuevo.es_punto_venta and metodo_nuevo.moneda != 'VES':
                    return _auth_response({'ok': False, 'message': 'Un metodo de punto de venta debe ser en bolivares.'}, status=400)

                pago.metodo_pago = metodo_nuevo
                pago.save(update_fields=['metodo_pago'])
                aplicar_cambio_metodo_pago(pago, request.user)
                VGCorreccionMetodoPago.objects.create(
                    tipo='pago', registro_id=pago.id, metodo_anterior=metodo_anterior, metodo_nuevo=metodo_nuevo,
                    motivo=motivo, creado_por=request.user, actualizado_por=request.user,
                )
                return _auth_response({
                    'ok': True,
                    'message': f'Se movió el pago de {metodo_anterior.nombre} a {metodo_nuevo.nombre}.',
                })

        # tipo == 'ingreso_extra'
        try:
            ingreso = VGIngresoExtra.objects.vigentes().select_related('metodo_pago').get(
                pk=registro_id, fecha_creacion__date=fecha,
            )
        except VGIngresoExtra.DoesNotExist:
            return _auth_response({'ok': False, 'message': 'El registro no existe en esta fecha.'}, status=404)

        metodo_anterior = ingreso.metodo_pago
        if metodo_nuevo.id == ingreso.metodo_pago_id:
            return _auth_response({'ok': False, 'message': 'Ya está en esa cuenta.'}, status=400)
        if ingreso.cierre_turno_id and not _is_admin_user(request.user):
            return _auth_response({'ok': False, 'message': _mensaje_cierre_de_turno_cerrado(ingreso)}, status=400)

        try:
            reubicar_ingreso_extra(ingreso, request.user, motivo, metodo_nuevo)
        except LoteError as error:
            return _auth_response({'ok': False, 'message': str(error)}, status=400)
        return _auth_response({
            'ok': True,
            'message': f'Se movió de {metodo_anterior.nombre} a {metodo_nuevo.nombre}.',
        })

    if action == 'agregar_consignacion':
        try:
            monto = Decimal(str(data.get('monto', '')))
        except InvalidOperation:
            return _auth_response({'ok': False, 'message': 'El monto no es valido.'}, status=400)
        if monto <= 0:
            return _auth_response({'ok': False, 'message': 'El monto debe ser mayor a cero.'}, status=400)

        if VGCierreCaja.objects.filter(fecha=fecha).exists():
            return _auth_response({'ok': False, 'message': 'La caja de ese dia ya esta cerrada.'}, status=400)

        consignacion = VGConsignacionCaja.objects.create(
            fecha=fecha,
            monto=monto,
            notas=str(data.get('notas', '') or '').strip(),
            creado_por=request.user,
        )
        return _auth_response({
            'ok': True,
            'message': 'Consignacion registrada correctamente.',
            'consignacion': _serialize_consignacion(consignacion),
        }, status=201)

    if action == 'cerrar_caja':
        # Ya NO se cuenta el efectivo a mano (esa seccion se quito del cuadre):
        # cerrar la caja registra el efectivo esperado, lo consignado, autoclausura
        # los lotes POS que sigan abiertos (decision cerrada: lotes automaticos) y
        # congela cuanto queda por acreditar. `efectivo_contado_final` solo se
        # acepta si alguien lo manda explicitamente (clientes viejos).
        if VGCierreCaja.objects.filter(fecha=fecha).exists():
            return _auth_response({'ok': False, 'message': 'La caja de ese dia ya esta cerrada.'}, status=400)

        # Con el cierre de turno activado, la caja del dia no se cierra mientras quede
        # algo sin cerrar por turno: es lo que garantiza que nada queda sin revisar.
        pendientes_turno = pendientes_para_cierre_de_caja(fecha)
        if pendientes_turno['total']:
            return _auth_response({
                'ok': False,
                'message': mensaje_pendientes_cierre_de_caja(pendientes_turno),
                'cierre_turno_pendiente': pendientes_turno,
            }, status=400)

        efectivo_contado_raw = data.get('efectivo_contado_final')
        contado_explicito = efectivo_contado_raw not in (None, '')
        if contado_explicito:
            try:
                efectivo_contado_final = Decimal(str(efectivo_contado_raw))
            except InvalidOperation:
                return _auth_response({'ok': False, 'message': 'El monto contado no es valido.'}, status=400)
            if efectivo_contado_final < 0:
                return _auth_response({'ok': False, 'message': 'El monto contado no puede ser negativo.'}, status=400)

        with transaction.atomic():
            # Solo se autoclausura al cerrar el dia de HOY: los lotes se cierran "ahora"
            # (hora de corte real), no con la hora de un dia pasado.
            lotes_autocerrados = []
            if fecha == timezone.localdate():
                lotes_autocerrados = autoclausurar_lotes_abiertos(request.user)

            # Serializar el cálculo del cierre con las anulaciones de ese día.
            list(VGIngresoExtra.objects.vigentes().select_for_update().filter(
                fecha_creacion__date=fecha, tipo__in=['propina', 'pago_extra'],
            ).order_by('pk').values_list('pk', flat=True))
            efectivo_esperado = efectivo_esperado_dia(fecha)
            consignado = total_consignado(fecha)
            if not contado_explicito:
                efectivo_contado_final = efectivo_esperado - consignado
            diferencia = (consignado + efectivo_contado_final) - efectivo_esperado

            cierre = VGCierreCaja.objects.create(
                fecha=fecha,
                efectivo_esperado=efectivo_esperado,
                total_consignado=consignado,
                efectivo_contado_final=efectivo_contado_final,
                diferencia=diferencia,
                conteo_efectivo_realizado=contado_explicito,
                pos_por_acreditar_usd=pos_por_cobrar_transitorio(fecha)['total_usd'],
                notas=str(data.get('notas', '') or '').strip(),
                creado_por=request.user,
            )
        # Los lotes que se cerraron solos tambien se imprimen (cobro por cobro) para compararlos
        # con el cierre del punto fisico; ya con la caja cerrada, un fallo de impresora no la tumba.
        mensaje = 'Caja cerrada correctamente.'
        fallos_impresion = [
            lote.numero for lote in lotes_autocerrados if not _imprimir_cierre_lote(lote)['ok']
        ]
        if lotes_autocerrados:
            if fallos_impresion:
                mensaje += f' No se pudo imprimir el detalle de los lotes {", ".join(f"#{n}" for n in fallos_impresion)}: reimprímelos desde Lotes de punto de venta.'
            else:
                mensaje += f' Se imprimió el detalle de {len(lotes_autocerrados)} lote(s) de punto de venta.'
        return _auth_response({
            'ok': True,
            'message': mensaje,
            'cierre': _serialize_cierre_caja(cierre),
        }, status=201)

    return _auth_response({'ok': False, 'message': 'Accion invalida.'}, status=400)


MAX_DIAS_RANGO_CUADRE_CAJA = 92


def reporte_cuadre_caja_rango_view(request):
    """
    Cuadre de caja para un rango de fechas — de solo lectura (no permite
    agregar consignaciones ni cerrar caja, eso sigue siendo por dia
    individual desde reporte_cuadre_caja_view, atado a un conteo fisico de
    efectivo de ese dia). Pensado para que un dueno/administrador revise
    varios dias o una semana completa de una vez, con el desglose dia por
    dia debajo para ver cuales de esos dias ya se cerraron.
    """
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para ver este reporte.'}, status=401)

    desde_raw = request.GET.get('desde')
    hasta_raw = request.GET.get('hasta')
    try:
        desde = date.fromisoformat(desde_raw) if desde_raw else timezone.localdate().replace(day=1)
        hasta = date.fromisoformat(hasta_raw) if hasta_raw else timezone.localdate()
    except ValueError:
        return _auth_response({'ok': False, 'message': 'Las fechas no son validas.'}, status=400)
    if desde > hasta:
        return _auth_response({'ok': False, 'message': '"Desde" no puede ser posterior a "Hasta".'}, status=400)
    if (hasta - desde).days + 1 > MAX_DIAS_RANGO_CUADRE_CAJA:
        return _auth_response({
            'ok': False,
            'message': f'El rango no puede superar {MAX_DIAS_RANGO_CUADRE_CAJA} dias.',
        }, status=400)

    resumen = resumen_cuadre_caja_rango(desde, hasta)

    ingresos_extra_rango = (
        VGIngresoExtra.objects.vigentes()
        .filter(fecha_creacion__date__gte=desde, fecha_creacion__date__lte=hasta)
        .exclude(tipo='ingreso_no_facturado')
        .select_related('metodo_pago', 'creado_por', 'lote_pos')
        .order_by('-fecha_creacion')
    )

    return _auth_response({
        'ok': True,
        'desde': desde.isoformat(),
        'hasta': hasta.isoformat(),
        'resumen_ventas': {
            key: str(value) for key, value in resumen_ventas_rango(desde, hasta).items()
        },
        'anulaciones_extra': _historial_anulaciones(desde, hasta) if _puede_anular_extra(request.user) else [],
        'ingresos_extra_rango': [_serialize_ingreso_extra(item) for item in ingresos_extra_rango],
        'total_ingresos_extra_rango': str(sum((item.monto for item in ingresos_extra_rango), Decimal('0'))),
        'cashea_por_cobrar': _serialize_cashea_por_cobrar(),
        'dias': [
            {
                'fecha': dia['fecha'].isoformat(),
                'tasa_bcv': str(dia['tasa_bcv']) if dia['tasa_bcv'] is not None else None,
                'total_general': str(dia['total_general']),
                'total_consignado': str(dia['total_consignado']),
                'gastos_efectivo': str(dia['gastos_efectivo']),
                'efectivo_esperado': str(dia['efectivo_esperado']),
                'cierre': _serialize_cierre_caja(dia['cierre']),
            }
            for dia in resumen['dias']
        ],
        'totales_por_metodo': [
            {
                **item,
                'total': str(item['total']),
                'total_bs': str(item['total_bs']) if item['total_bs'] is not None else None,
            }
            for item in resumen['totales_por_metodo']
        ],
        'total_general': str(resumen['total_general']),
        'desglose_caja': _serialize_desglose_caja(resumen['desglose_caja']),
        'total_consignado': str(resumen['total_consignado']),
        'gastos_efectivo': str(resumen['gastos_efectivo']),
        'efectivo_esperado': str(resumen['efectivo_esperado']),
    })


def _serialize_pago_venta(pago):
    return {
        'id': pago['id'],
        'monto': str(pago['monto']),
        'monto_bs': str(pago['monto_bs']) if pago['monto_bs'] is not None else None,
        'metodo_pago_id': pago['metodo_pago_id'],
        'metodo_pago_nombre': pago['metodo_pago_nombre'],
        'metodo_pago_moneda': pago['metodo_pago_moneda'],
        'cuenta_bancaria': pago['cuenta_bancaria'],
        'referencia': pago['referencia'],
        'fecha_pago': pago['fecha_pago'].isoformat(),
    }


def _agrupar_items_nota(nota):
    """
    Todas las lineas de pedido (VGDetallePedido) de los VGPedido de esta nota,
    agrupadas por producto + adicionales + opciones exactamente iguales — asi
    "10 cervezas" queda en una sola fila del resumen en vez de una fila por
    cada vez que el mesero la agrego al pedido. Dos lineas del mismo producto
    pero con adicionales/opciones distintas NO se mezclan entre si (son
    platos distintos, aunque compartan producto base).
    """
    grupos = {}
    orden = []
    for pedido in nota.pedidos.all():
        for detalle in pedido.detalles.all():
            adicionales = _serialize_detalle_adicionales(detalle)
            opciones = _serialize_detalle_opciones(detalle)
            clave = (
                detalle.producto_id,
                tuple(sorted((a['nombre'], a['cantidad']) for a in adicionales)),
                tuple(sorted((o['grupo_nombre'], o['nombre']) for o in opciones)),
            )
            if clave not in grupos:
                grupos[clave] = {
                    'producto': detalle.producto.nombre,
                    'venta_por_peso': detalle.producto.venta_por_peso,
                    'cantidad': 0,
                    'peso_gramos': Decimal('0'),
                    'subtotal': Decimal('0'),
                    'adicionales': adicionales,
                    'opciones': opciones,
                }
                orden.append(clave)
            grupo = grupos[clave]
            grupo['cantidad'] += detalle.cantidad
            if detalle.peso_gramos:
                grupo['peso_gramos'] += detalle.peso_gramos
            grupo['subtotal'] += detalle.subtotal
    return [grupos[clave] for clave in orden]


def reporte_venta_nota_detalle_view(request, nota_id):
    """
    Detalle completo de una Nota de Entrega para el reporte de ventas del dia
    (ver reporte_ventas_dia_view): mesa(s), mesero(s) y el resumen de lo
    pedido (sumado por producto — ver _agrupar_items_nota), para saber
    exactamente que se vendio en esa nota sin ir a buscarlo en Pedidos.
    """
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para ver este reporte.'}, status=401)

    try:
        nota = (
            VGNotaEntrega.objects
            .select_related('cliente')
            .prefetch_related(
                'pedidos__mesa', 'pedidos__usuario',
                'pedidos__detalles__producto',
                'pedidos__detalles__adicionales__preparacion',
                'pedidos__detalles__opciones',
            )
            .get(pk=nota_id)
        )
    except VGNotaEntrega.DoesNotExist:
        return _auth_response({'ok': False, 'message': 'La nota de entrega no existe.'}, status=404)

    pedidos = list(nota.pedidos.all())
    mesas = sorted({pedido.mesa.numero for pedido in pedidos if pedido.mesa_id})
    meseros = sorted({
        (pedido.usuario.get_full_name() or pedido.usuario.username)
        for pedido in pedidos if pedido.usuario_id
    })

    return _auth_response({
        'ok': True,
        'nota': {
            'id': nota.id,
            'codigo': nota.codigo,
            'cliente': nota.cliente.nombre if nota.cliente_id else '',
            'total': str(nota.total),
            'moneda': nota.moneda,
            'estado': nota.estado,
            'fecha_emision': nota.fecha_emision.isoformat(),
        },
        'mesas': mesas,
        'meseros': meseros,
        # El delivery cobrado va aparte de los productos (no es un item de cocina).
        'delivery': {
            'monto': str(sum((pedido.cargo_delivery for pedido in pedidos), Decimal('0'))),
            'zona': ', '.join(sorted({
                pedido.zona_delivery_nombre for pedido in pedidos
                if pedido.cargo_delivery > 0 and pedido.zona_delivery_nombre
            })),
        },
        'items': [
            {
                'producto': item['producto'],
                'cantidad': item['cantidad'],
                'venta_por_peso': item['venta_por_peso'],
                'peso_gramos': str(item['peso_gramos']) if item['venta_por_peso'] else None,
                'subtotal': str(item['subtotal']),
                'adicionales': [a['nombre'] for a in item['adicionales']],
                'opciones': [f"{o['grupo_nombre']}: {o['nombre']}" for o in item['opciones']],
            }
            for item in _agrupar_items_nota(nota)
        ],
    })


def reporte_ventas_dia_view(request):
    """
    Detalle fila por fila de cada Nota de Entrega emitida en un dia o en un
    rango — el desglose de "Total vendido" del cuadre de caja (ver
    detalle_ventas_rango en reportes.py). De solo lectura. Acepta `fecha`
    (un dia, uso normal desde el cuadre diario) o `desde`/`hasta` (uso desde
    el cuadre por rango) — ver _parse_rango_o_fecha_reporte.
    """
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para ver este reporte.'}, status=401)

    desde, hasta = _parse_rango_o_fecha_reporte(request)
    if desde is None:
        return _auth_response({'ok': False, 'message': 'Fecha invalida.'}, status=400)

    notas = detalle_ventas_rango(desde, hasta)

    todos_los_pago_ids = [pago['id'] for nota in notas for pago in nota['pagos']]
    correcciones_pago = _ultimas_correcciones_por_registro('pago', todos_los_pago_ids)

    return _auth_response({
        'ok': True,
        'fecha': hasta.isoformat(),
        'desde': desde.isoformat(),
        'hasta': hasta.isoformat(),
        'notas': [
            {
                'id': nota['id'],
                'codigo': nota['codigo'],
                'cliente': nota['cliente'],
                'total': str(nota['total']),
                'moneda': nota['moneda'],
                'estado': nota['estado'],
                'saldo_pendiente': str(nota['saldo_pendiente']),
                'fecha_emision': nota['fecha_emision'].isoformat(),
                'pagos': [
                    {**_serialize_pago_venta(pago), 'ultima_correccion': correcciones_pago.get(pago['id'])}
                    for pago in nota['pagos']
                ],
            }
            for nota in notas
        ],
        'total_vendido': str(sum((nota['total'] for nota in notas), Decimal('0'))),
        'metodos_pago': [_serialize_metodo_pago(metodo) for metodo in VGMetodoPago.objects.filter(activo=True).order_by('nombre')],
    })


def reporte_cuentas_por_cobrar_view(request):
    """
    Detalle fila por fila de "Pendiente por cobrar" del cuadre de caja (ver
    detalle_cuentas_por_cobrar_rango en reportes.py): las notas de entrega
    emitidas en `fecha`, o en un rango `desde`/`hasta`, que todavia tienen
    saldo pendiente. De solo lectura — cobrar de verdad se sigue haciendo
    desde Cuentas por Cobrar.

    Este es un reporte HISTORICO de lo que se generó en el periodo:
    `saldo_pendiente_bs` se calcula con la tasa que se congeló al EMITIR
    cada nota (nota.tasa_cambio_referencia), no con la tasa BCV de hoy —
    reportado 2026-09: mostrar esto "a valor de hoy" hacía que el mismo
    período pasado se viera distinto cada vez que se refrescaba el cache
    del BCV, aunque nada hubiera cambiado de verdad. El recálculo a la tasa
    vigente (para saber cuánto cobrarle de verdad a un fiado viejo) sólo
    corresponde en el momento de cobrar, no acá — ver nota_entrega_abono_view.
    """
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para ver este reporte.'}, status=401)

    desde, hasta = _parse_rango_o_fecha_reporte(request)
    if desde is None:
        return _auth_response({'ok': False, 'message': 'Fecha invalida.'}, status=400)

    notas = detalle_cuentas_por_cobrar_rango(desde, hasta)

    return _auth_response({
        'ok': True,
        'fecha': hasta.isoformat(),
        'desde': desde.isoformat(),
        'hasta': hasta.isoformat(),
        'notas': [
            {
                'id': nota['id'],
                'codigo': nota['codigo'],
                'cliente': nota['cliente'],
                'total': str(nota['total']),
                'saldo_pendiente': str(nota['saldo_pendiente']),
                'tasa_cambio_referencia': (
                    str(nota['tasa_cambio_referencia']) if nota['tasa_cambio_referencia'] is not None else None
                ),
                'saldo_pendiente_bs': (
                    str((nota['saldo_pendiente'] * nota['tasa_cambio_referencia']).quantize(Decimal('0.01')))
                    if nota['moneda'] == 'VES' and nota['tasa_cambio_referencia'] else None
                ),
                'moneda': nota['moneda'],
                'estado': nota['estado'],
                'fecha_emision': nota['fecha_emision'].isoformat(),
            }
            for nota in notas
        ],
        'total_pendiente': str(sum((nota['saldo_pendiente'] for nota in notas), Decimal('0'))),
        'cashea_por_cobrar': _serialize_cashea_por_cobrar(),
    })


def reporte_cuentas_cobradas_dia_view(request):
    """
    Detalle fila por fila de "Cuentas cobradas" del cuadre de caja (ver
    detalle_cuentas_cobradas_rango en reportes.py): pagos de `fecha` (o del
    rango `desde`/`hasta`) contra un fiado de una fecha anterior, con la
    diferencia en bolivares entre la tasa del dia de emision y la tasa de
    cobro. De solo lectura.
    """
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para ver este reporte.'}, status=401)

    desde, hasta = _parse_rango_o_fecha_reporte(request)
    if desde is None:
        return _auth_response({'ok': False, 'message': 'Fecha invalida.'}, status=400)

    filas = detalle_cuentas_cobradas_rango(desde, hasta)

    def _str_or_none(value):
        return str(value) if value is not None else None

    return _auth_response({
        'ok': True,
        'fecha': hasta.isoformat(),
        'desde': desde.isoformat(),
        'hasta': hasta.isoformat(),
        'pagos': [
            {
                'pago_id': fila['pago_id'],
                'nota_id': fila['nota_id'],
                'nota_codigo': fila['nota_codigo'],
                'cliente': fila['cliente'],
                'monto': str(fila['monto']),
                'moneda': fila['moneda'],
                'fecha_emision_nota': fila['fecha_emision_nota'].isoformat(),
                'fecha_pago': fila['fecha_pago'].isoformat(),
                'tasa_emision': _str_or_none(fila['tasa_emision']),
                'tasa_cobro': _str_or_none(fila['tasa_cobro']),
                'bs_a_tasa_emision': _str_or_none(fila['bs_a_tasa_emision']),
                'bs_a_tasa_cobro': _str_or_none(fila['bs_a_tasa_cobro']),
                'diferencia_bs': _str_or_none(fila['diferencia_bs']),
                'metodo_pago_nombre': fila['metodo_pago_nombre'],
                'cuenta_bancaria': fila['cuenta_bancaria'],
                'referencia': fila['referencia'],
            }
            for fila in filas
        ],
        'total_cobrado': str(sum((fila['monto'] for fila in filas), Decimal('0'))),
        'total_diferencia_bs': str(sum(
            (fila['diferencia_bs'] for fila in filas if fila['diferencia_bs'] is not None), Decimal('0'),
        )),
    })


def reporte_disponibilidad_cuentas_view(request):
    """
    Saldo acumulado disponible en cada cuenta/metodo de pago hasta una
    fecha elegida (por defecto, hoy) — cuanto dinero neto tiene cada cuenta
    contando todo lo cobrado y pagado con ella desde que existe el sistema.
    De solo lectura; no modifica nada (a diferencia del cuadre de caja, aqui
    no hay cierre ni consignacion que registrar).
    """
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    fecha = _parse_fecha_reporte(request.GET.get('fecha'))
    if fecha is None:
        return _auth_response({'ok': False, 'message': 'Fecha invalida.'}, status=400)

    cuentas, bancos = disponibilidad_por_cuenta(fecha)
    tasa = tasa_para_fecha(fecha)

    def _saldo_bs(saldo, moneda):
        return (
            str((saldo * tasa).quantize(Decimal('0.01')))
            if moneda == 'VES' and tasa is not None else None
        )

    def _serialize_cuenta(cuenta):
        return {
            'id': cuenta['id'],
            'nombre': cuenta['nombre'],
            'moneda': cuenta['moneda'],
            'es_efectivo': cuenta['es_efectivo'],
            'es_cashea': cuenta['es_cashea'],
            'cuenta_bancaria': cuenta['cuenta_bancaria'],
            'activo': cuenta['activo'],
            'ingresos_acumulados': str(cuenta['ingresos_acumulados']),
            'ingresos_extra_acumulados': str(cuenta['ingresos_extra_acumulados']),
            'gastos_acumulados': str(cuenta['gastos_acumulados']),
            'compras_acumuladas': str(cuenta['compras_acumuladas']),
            'consignado_acumulado': str(cuenta['consignado_acumulado']),
            'transferencias_salientes_acumuladas': str(cuenta['transferencias_salientes_acumuladas']),
            'transferencias_entrantes_acumuladas': str(cuenta['transferencias_entrantes_acumuladas']),
            'saldo_disponible': str(cuenta['saldo_disponible']),
            'saldo_usd_tasa_actual': str(cuenta['saldo_usd_tasa_actual']),
            'diferencia_cambiaria_usd': str(cuenta['diferencia_cambiaria_usd']),
            'saldo_disponible_bs': str(cuenta['saldo_disponible_bs'].quantize(Decimal('0.01'))) if cuenta['saldo_disponible_bs'] is not None else None,
            **_serialize_campos_pos(cuenta),
        }

    return _auth_response({
        'ok': True,
        'fecha': fecha.isoformat(),
        'tasa_bcv': str(tasa) if tasa is not None else None,
        'cuentas': [_serialize_cuenta(cuenta) for cuenta in cuentas],
        'bancos': [
            {
                'nombre': banco['nombre'],
                'agrupado': banco['agrupado'],
                'moneda': banco['moneda'],
                'moneda_mixta': banco.get('moneda_mixta', False),
                'saldo_disponible': str(banco['saldo_disponible']),
                'saldo_usd_tasa_actual': str(banco['saldo_usd_tasa_actual']),
                'diferencia_cambiaria_usd': str(banco['diferencia_cambiaria_usd']),
                'saldo_disponible_bs': str(banco['saldo_disponible_bs'].quantize(Decimal('0.01'))) if banco['saldo_disponible_bs'] is not None else None,
                'tiene_punto_venta': banco['tiene_punto_venta'],
                'es_cashea': banco['es_cashea'],
                **_serialize_campos_pos(banco),
                'metodos': [_serialize_cuenta(cuenta) for cuenta in banco['metodos']],
            }
            for banco in bancos
        ],
        # El saldo de la cuenta Cashea es lo que Cashea nos debe: va aparte y
        # nunca suma a la disponibilidad.
        'total_disponible': str(sum(
            (cuenta['saldo_usd_tasa_actual'] for cuenta in cuentas if not cuenta['es_cashea']), Decimal('0'),
        )),
        'por_cobrar_cashea': str(sum(
            (cuenta['saldo_disponible'] for cuenta in cuentas if cuenta['es_cashea']), Decimal('0'),
        )),
        'total_por_acreditar': str(sum((cuenta['por_acreditar_usd'] for cuenta in cuentas), Decimal('0'))),
        'pos_por_cobrar': _serialize_transitorio(pos_por_cobrar_transitorio(fecha)),
    })


def _serialize_transferencia(transferencia):
    return {
        'id': transferencia.id,
        'fecha': transferencia.fecha.isoformat(),
        'cuenta_origen_id': transferencia.cuenta_origen_id,
        'cuenta_origen_nombre': transferencia.cuenta_origen.nombre,
        'cuenta_destino_id': transferencia.cuenta_destino_id,
        'cuenta_destino_nombre': transferencia.cuenta_destino.nombre,
        'moneda_origen': transferencia.moneda_origen,
        'moneda_destino': transferencia.moneda_destino,
        'monto_origen': str(transferencia.monto_origen),
        'monto_destino': str(transferencia.monto_destino),
        'tasa_cambio': str(transferencia.tasa_cambio) if transferencia.tasa_cambio is not None else None,
        'monto_usd': str(transferencia.monto_usd),
        'referencia': transferencia.referencia,
        'concepto': transferencia.concepto,
        'creado_por': getattr(transferencia.creado_por, 'username', None),
        'fecha_creacion': transferencia.fecha_creacion.isoformat(),
    }


@csrf_exempt
def transferencias_cuentas_view(request):
    """
    Transferencias manuales de dinero real entre dos cuentas/metodos de pago
    propios (ver VGTransferenciaCuenta) — GET devuelve el historial filtrado
    (rango de fechas, ID puntual y/o cuenta) para el reporte de historial
    (ver frontend HistorialTransferenciasPage.jsx), POST registra una nueva
    y la integra de inmediato en disponibilidad_por_cuenta (reportes.py).
    """
    if request.method not in ['GET', 'POST']:
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    if request.method == 'GET':
        # Mismo criterio por defecto que cuentas_por_pagar_view (estado=pagadas):
        # sin filtro de fechas, el mes en curso — evita traer TODO el historico
        # de una vez cuando el analista solo abre el reporte a mirar.
        desde_raw = request.GET.get('desde')
        hasta_raw = request.GET.get('hasta')
        try:
            desde = date.fromisoformat(desde_raw) if desde_raw else timezone.localdate().replace(day=1)
            hasta = date.fromisoformat(hasta_raw) if hasta_raw else timezone.localdate()
        except ValueError:
            return _auth_response({'ok': False, 'message': 'Las fechas no son validas.'}, status=400)
        if desde > hasta:
            return _auth_response({'ok': False, 'message': '"Desde" no puede ser posterior a "Hasta".'}, status=400)

        transferencias_qs = VGTransferenciaCuenta.objects.filter(fecha__gte=desde, fecha__lte=hasta)

        id_raw = request.GET.get('id')
        if id_raw not in (None, ''):
            try:
                transferencias_qs = transferencias_qs.filter(pk=int(id_raw))
            except ValueError:
                return _auth_response({'ok': False, 'message': 'El ID no es valido.'}, status=400)

        cuenta_id_raw = request.GET.get('cuenta_id')
        if cuenta_id_raw not in (None, ''):
            try:
                cuenta_id = int(cuenta_id_raw)
            except ValueError:
                return _auth_response({'ok': False, 'message': 'La cuenta no es valida.'}, status=400)
            transferencias_qs = transferencias_qs.filter(
                Q(cuenta_origen_id=cuenta_id) | Q(cuenta_destino_id=cuenta_id)
            )

        transferencias = list(
            transferencias_qs.select_related('cuenta_origen', 'cuenta_destino').order_by('-fecha', '-id')
        )

        return _auth_response({
            'ok': True,
            'desde': desde.isoformat(),
            'hasta': hasta.isoformat(),
            'transferencias': [_serialize_transferencia(transferencia) for transferencia in transferencias],
            'total_transferencias': len(transferencias),
            'total_usd': str(sum((transferencia.monto_usd for transferencia in transferencias), Decimal('0'))),
        })

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    try:
        fecha = date.fromisoformat(str(data.get('fecha')))
    except (TypeError, ValueError):
        return _auth_response({'ok': False, 'message': 'La fecha es invalida.'}, status=400)

    try:
        cuenta_origen = VGMetodoPago.objects.get(pk=int(data.get('cuenta_origen_id')), activo=True)
    except (TypeError, ValueError, VGMetodoPago.DoesNotExist):
        return _auth_response({'ok': False, 'message': 'La cuenta origen no existe o esta inactiva.'}, status=400)

    try:
        cuenta_destino = VGMetodoPago.objects.get(pk=int(data.get('cuenta_destino_id')), activo=True)
    except (TypeError, ValueError, VGMetodoPago.DoesNotExist):
        return _auth_response({'ok': False, 'message': 'La cuenta destino no existe o esta inactiva.'}, status=400)

    if cuenta_origen.id == cuenta_destino.id:
        return _auth_response({'ok': False, 'message': 'La cuenta origen y la cuenta destino no pueden ser la misma.'}, status=400)

    if cuenta_origen.es_cashea or cuenta_destino.es_cashea:
        return _auth_response({
            'ok': False,
            'message': 'La cuenta de Cashea no admite transferencias manuales: registra el pago de Cashea desde Liquidaciones de Cashea.',
        }, status=400)

    try:
        monto_origen = Decimal(str(data.get('monto_origen', '')))
    except InvalidOperation:
        return _auth_response({'ok': False, 'message': 'El monto a debitar no es valido.'}, status=400)
    if monto_origen <= 0:
        return _auth_response({'ok': False, 'message': 'El monto a debitar debe ser mayor a cero.'}, status=400)

    concepto = str(data.get('concepto', '') or '').strip()
    if not concepto:
        return _auth_response({'ok': False, 'message': 'El concepto/motivo es obligatorio.'}, status=400)
    referencia = str(data.get('referencia', '') or '').strip()

    # El cruce de monedas registra los montos reales y la tasa acordada por
    # el usuario. En la misma moneda ambos lados mueven exactamente lo mismo.
    misma_moneda = cuenta_origen.moneda == cuenta_destino.moneda
    tasa_cambio = None
    monto_destino_raw = data.get('monto_destino')

    if misma_moneda:
        if monto_destino_raw in (None, ''):
            monto_destino = monto_origen
        else:
            try:
                monto_destino = Decimal(str(monto_destino_raw))
            except InvalidOperation:
                return _auth_response({'ok': False, 'message': 'El monto a recibir no es valido.'}, status=400)
        if monto_destino != monto_origen:
            return _auth_response({
                'ok': False,
                'message': 'Entre cuentas de la misma moneda, el monto a debitar y el monto a recibir deben ser iguales.',
            }, status=400)
    else:
        try:
            tasa_cambio = Decimal(str(data.get('tasa_cambio', '')))
        except InvalidOperation:
            return _auth_response({
                'ok': False,
                'message': 'La tasa acordada es obligatoria entre cuentas de distinta moneda.',
            }, status=400)
        if tasa_cambio <= 0:
            return _auth_response({'ok': False, 'message': 'La tasa acordada debe ser mayor a cero.'}, status=400)

        if monto_destino_raw in (None, ''):
            return _auth_response({'ok': False, 'message': 'El monto a recibir es obligatorio.'}, status=400)
        try:
            monto_destino = Decimal(str(monto_destino_raw))
        except InvalidOperation:
            return _auth_response({'ok': False, 'message': 'El monto a recibir no es valido.'}, status=400)

    if monto_destino <= 0:
        return _auth_response({'ok': False, 'message': 'El monto a recibir debe ser mayor a cero.'}, status=400)

    # El balance general guarda un equivalente en USD. Si ambos montos
    # están en Bs, se valora con la tasa contable de la fecha elegida.
    if cuenta_origen.moneda == 'USD':
        monto_usd = monto_origen
    elif cuenta_destino.moneda == 'USD':
        monto_usd = monto_destino
    else:
        tasa_referencia = tasa_para_fecha(fecha)
        if tasa_referencia is None or tasa_referencia <= 0:
            return _auth_response({
                'ok': False,
                'message': 'No hay una tasa de referencia registrada para la fecha de la transferencia.',
            }, status=400)
        monto_usd = (monto_origen / tasa_referencia).quantize(Decimal('0.01'))

    with transaction.atomic():
        # Dos transferencias sobre la misma cuenta deben consultar el saldo en serie.
        list(VGMetodoPago.objects.select_for_update().filter(
            pk__in=(cuenta_origen.id, cuenta_destino.id),
        ).order_by('pk').values_list('pk', flat=True))
        cuentas, _bancos = disponibilidad_por_cuenta(fecha)
        cuenta_origen_saldo = next((cuenta for cuenta in cuentas if cuenta['id'] == cuenta_origen.id), None)
        if cuenta_origen_saldo is None:
            return _auth_response({'ok': False, 'message': 'La cuenta origen no existe.'}, status=400)

        if cuenta_origen.moneda == 'VES':
            saldo_disponible_origen = cuenta_origen_saldo['saldo_disponible_bs'] or Decimal('0')
        else:
            saldo_disponible_origen = cuenta_origen_saldo['saldo_disponible']

        if monto_origen > saldo_disponible_origen:
            return _auth_response({
                'ok': False,
                'message': f'La cuenta origen no tiene saldo disponible suficiente (disponible: {saldo_disponible_origen}).',
            }, status=400)

        transferencia = VGTransferenciaCuenta.objects.create(
            fecha=fecha,
            cuenta_origen=cuenta_origen,
            cuenta_destino=cuenta_destino,
            moneda_origen=cuenta_origen.moneda,
            moneda_destino=cuenta_destino.moneda,
            monto_origen=monto_origen,
            monto_destino=monto_destino,
            tasa_cambio=tasa_cambio,
            monto_usd=monto_usd,
            referencia=referencia,
            concepto=concepto,
            creado_por=request.user,
            actualizado_por=request.user,
        )

    return _auth_response({
        'ok': True,
        'message': 'Transferencia registrada correctamente.',
        'transferencia': _serialize_transferencia(transferencia),
    }, status=201)


def _parse_metodo_pago_ids(request):
    """
    Parsea y valida el parametro `metodo_pago_ids` (lista separada por comas)
    compartido por reporte_flujo_banco_view/reporte_flujo_banco_detalle_view
    — devuelve (ids, moneda, error_response). `moneda` es None si las cuentas
    elegidas no comparten la misma moneda (este reporte nunca mezcla monedas
    en un mismo total, ver _movimientos_banco_mes).
    """
    ids_raw = request.GET.get('metodo_pago_ids', '')
    try:
        metodo_pago_ids = [int(valor) for valor in ids_raw.split(',') if valor.strip()]
    except ValueError:
        return None, None, _auth_response({'ok': False, 'message': 'Las cuentas indicadas no son validas.'}, status=400)
    if not metodo_pago_ids:
        return None, None, _auth_response({'ok': False, 'message': 'Selecciona al menos una cuenta.'}, status=400)

    metodos = list(VGMetodoPago.objects.filter(id__in=metodo_pago_ids))
    if len(metodos) != len(set(metodo_pago_ids)):
        return None, None, _auth_response({'ok': False, 'message': 'Alguna de las cuentas indicadas no existe.'}, status=400)

    monedas = {metodo.moneda for metodo in metodos}
    if len(monedas) > 1:
        return None, None, _auth_response({
            'ok': False,
            'message': 'Selecciona cuentas de la misma moneda — este reporte no mezcla monedas distintas en un mismo total.',
        }, status=400)

    return metodo_pago_ids, monedas.pop(), None


def reporte_flujo_banco_view(request):
    """
    Entradas y salidas dia por dia de un mes completo, para una cuenta/banco
    elegido — pensado para cuadrar contra el estado de cuenta real del
    banco (a diferencia de reporte_disponibilidad_cuentas_view, que muestra
    el saldo ACUMULADO hasta una fecha, no el detalle dia por dia). Solo
    cuentas/bancos digitales: no incluye consignaciones de caja fisica, eso
    ya lo cubre el cuadre de caja.
    """
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    try:
        anio = int(request.GET.get('anio'))
        mes = int(request.GET.get('mes'))
    except (TypeError, ValueError):
        return _auth_response({'ok': False, 'message': 'Indica un año y un mes validos.'}, status=400)
    if mes < 1 or mes > 12:
        return _auth_response({'ok': False, 'message': 'El mes debe estar entre 1 y 12.'}, status=400)

    metodo_pago_ids, moneda, error = _parse_metodo_pago_ids(request)
    if error:
        return error

    def _fmt(valor):
        return str(valor.quantize(Decimal('0.01')))

    dias = resumen_flujo_banco_mes(anio, mes, metodo_pago_ids)
    total_entrada = sum((dia['entrada'] for dia in dias), Decimal('0'))
    total_salida = sum((dia['salida'] for dia in dias), Decimal('0'))

    return _auth_response({
        'ok': True,
        'anio': anio,
        'mes': mes,
        'moneda': moneda,
        'dias': [
            {
                'fecha': dia['fecha'].isoformat(),
                'entrada': _fmt(dia['entrada']),
                'salida': _fmt(dia['salida']),
                'entrada_local': _fmt(dia['entrada_local']) if moneda == 'VES' and dia['entrada_local_completa'] else None,
                'salida_local': _fmt(dia['salida_local']) if moneda == 'VES' and dia['salida_local_completa'] else None,
            }
            for dia in dias
        ],
        'totales': {
            'entrada': _fmt(total_entrada),
            'salida': _fmt(total_salida),
            'neto': _fmt(total_entrada - total_salida),
        },
    })


def reporte_flujo_banco_detalle_view(request):
    """
    Movimientos individuales de un dia puntual y un tipo ('entrada' o
    'salida') para una cuenta/banco elegido — el detalle detras de una
    celda de reporte_flujo_banco_view. Reusa la MISMA funcion de datos
    (detalle_flujo_banco_dia -> _movimientos_banco_mes en reportes.py) que
    arma el resumen mensual, para que el total de una celda y la suma de
    este detalle NUNCA se desalineen entre si.
    """
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    try:
        fecha = date.fromisoformat(str(request.GET.get('fecha')))
    except (TypeError, ValueError):
        return _auth_response({'ok': False, 'message': 'Fecha invalida.'}, status=400)

    tipo = request.GET.get('tipo')
    if tipo not in ('entrada', 'salida'):
        return _auth_response({'ok': False, 'message': 'El tipo debe ser "entrada" o "salida".'}, status=400)

    metodo_pago_ids, moneda, error = _parse_metodo_pago_ids(request)
    if error:
        return error

    filas = detalle_flujo_banco_dia(fecha.year, fecha.month, fecha.day, tipo, metodo_pago_ids)

    return _auth_response({
        'ok': True,
        'fecha': fecha.isoformat(),
        'tipo': tipo,
        'moneda': moneda,
        'movimientos': [
            {
                'hora': movimiento['hora'].strftime('%H:%M') if movimiento['hora'] else None,
                'metodo_pago': movimiento['metodo_pago'],
                'documento_codigo': movimiento.get('documento_codigo'),
                'origen': movimiento['origen'],
                'referencia': movimiento['referencia'],
                'monto_usd': str(movimiento['monto_usd'].quantize(Decimal('0.01'))),
                'monto_local': (
                    str(movimiento['monto_local'].quantize(Decimal('0.01')))
                    if movimiento['monto_local'] is not None and moneda == 'VES' else None
                ),
            }
            for movimiento in filas
        ],
    })


def _serialize_conciliacion(conciliacion):
    if conciliacion is None:
        return None
    saldo_banco_bs = None
    diferencia_bs = None
    if conciliacion.moneda == 'VES' and conciliacion.tasa_cambio_referencia:
        saldo_banco_bs = (conciliacion.saldo_banco * conciliacion.tasa_cambio_referencia).quantize(Decimal('0.01'))
        diferencia_bs = (conciliacion.diferencia * conciliacion.tasa_cambio_referencia).quantize(Decimal('0.01'))
    return {
        'id': conciliacion.id,
        'saldo_sistema': str(conciliacion.saldo_sistema),
        'saldo_banco': str(conciliacion.saldo_banco),
        'saldo_banco_bs': str(saldo_banco_bs) if saldo_banco_bs is not None else None,
        'diferencia': str(conciliacion.diferencia),
        'diferencia_bs': str(diferencia_bs) if diferencia_bs is not None else None,
        'notas': conciliacion.notas,
        'conciliado_por': (conciliacion.creado_por.get_full_name() or conciliacion.creado_por.username) if conciliacion.creado_por else '',
        'fecha_creacion': conciliacion.fecha_creacion.isoformat(),
    }


@csrf_exempt
def reporte_conciliacion_bancaria_view(request):
    """
    Conciliación bancaria por cuenta: compara, para cada banco real (ver
    disponibilidad_por_cuenta), el saldo que calcula el sistema contra el
    saldo que de verdad muestra el estado de cuenta o la app del banco en
    `fecha` — el equivalente de reporte_cuadre_caja_view pero para las
    cuentas que caen en un banco, no en la gaveta física. Las cuentas 100%
    efectivo (es_efectivo en todos sus métodos) no aparecen aquí: esas ya se
    cuadran en el cuadre de caja diario, no en este reporte.

    Solo administrador: es una revisión de fondo del negocio completo, igual
    que reporte_disponibilidad_cuentas_view (del que este reporte depende
    directamente), no una tarea operativa diaria de cajera.

    Una vez conciliada una cuenta para una fecha, esa fila queda fija (no se
    permite volver a conciliar la misma cuenta/fecha) — mismo criterio que
    VGCierreCaja: si hubo un error, se corrige con una fila nueva en la
    fecha en que se detecta, dejando rastro de ambas, en vez de reescribir
    la historia.
    """
    if request.method not in ['GET', 'POST']:
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    if request.method == 'GET':
        fecha = _parse_fecha_reporte(request.GET.get('fecha'))
        if fecha is None:
            return _auth_response({'ok': False, 'message': 'Fecha invalida.'}, status=400)

        _cuentas, bancos = disponibilidad_por_cuenta(fecha)
        bancos = [
            banco for banco in bancos
            if not all(metodo['es_efectivo'] for metodo in banco['metodos']) and not banco['es_cashea']
        ]
        tasa = tasa_para_fecha(fecha)

        conciliaciones = {
            item.banco_nombre: item
            for item in VGConciliacionBancaria.objects.filter(
                fecha=fecha, banco_nombre__in=[banco['nombre'] for banco in bancos],
            ).select_related('creado_por')
        }

        def _saldo_bs(saldo, moneda):
            return (
                str((saldo * tasa).quantize(Decimal('0.01')))
                if moneda == 'VES' and tasa is not None else None
            )

        bancos_payload = [
            {
                'nombre': banco['nombre'],
                'agrupado': banco['agrupado'],
                'moneda': banco['moneda'],
                'moneda_mixta': banco.get('moneda_mixta', False),
                'num_metodos': len(banco['metodos']),
                'saldo_sistema': str(banco['saldo_disponible']),
                'saldo_sistema_bs': _saldo_bs(banco['saldo_disponible'], banco['moneda']),
                'conciliacion': _serialize_conciliacion(conciliaciones.get(banco['nombre'])),
            }
            for banco in bancos
        ]

        pendientes = sum(1 for item in bancos_payload if item['conciliacion'] is None)

        return _auth_response({
            'ok': True,
            'fecha': fecha.isoformat(),
            'tasa_bcv': str(tasa) if tasa is not None else None,
            'bancos': bancos_payload,
            'resumen': {
                'total_bancos': len(bancos_payload),
                'conciliados': len(bancos_payload) - pendientes,
                'pendientes': pendientes,
                'suma_diferencias': str(sum(
                    (Decimal(item['conciliacion']['diferencia']) for item in bancos_payload if item['conciliacion']),
                    Decimal('0'),
                )),
            },
        })

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    action = str(data.get('action', '')).strip().lower()
    if action != 'conciliar':
        return _auth_response({'ok': False, 'message': 'Accion invalida.'}, status=400)

    fecha = _parse_fecha_reporte(data.get('fecha'))
    if fecha is None:
        return _auth_response({'ok': False, 'message': 'Fecha invalida.'}, status=400)

    banco_nombre = str(data.get('banco_nombre', '') or '').strip()
    if not banco_nombre:
        return _auth_response({'ok': False, 'message': 'Falta indicar la cuenta a conciliar.'}, status=400)

    try:
        saldo_banco_input = Decimal(str(data.get('saldo_banco', '')))
    except InvalidOperation:
        return _auth_response({'ok': False, 'message': 'El saldo del banco no es valido.'}, status=400)

    if VGConciliacionBancaria.objects.filter(fecha=fecha, banco_nombre=banco_nombre).exists():
        return _auth_response({'ok': False, 'message': 'Esta cuenta ya fue conciliada para esta fecha.'}, status=400)

    _cuentas, bancos = disponibilidad_por_cuenta(fecha)
    banco = next((item for item in bancos if item['nombre'] == banco_nombre), None)
    if banco is None:
        return _auth_response({'ok': False, 'message': 'Esa cuenta no existe.'}, status=404)
    if all(metodo['es_efectivo'] for metodo in banco['metodos']):
        return _auth_response({
            'ok': False,
            'message': 'Esta cuenta es efectivo fisico; se cuadra desde el Cuadre de Caja, no aqui.',
        }, status=400)

    tasa_conversion = None
    if banco['moneda'] == 'VES':
        tasa_conversion = tasa_para_fecha(fecha)
        if not tasa_conversion or tasa_conversion <= 0:
            return _auth_response({
                'ok': False,
                'message': 'No hay tasa BCV registrada para esta fecha; no se puede convertir el saldo a dolares.',
            }, status=400)
        saldo_banco_usd = (saldo_banco_input / tasa_conversion).quantize(Decimal('0.000001'))
    else:
        saldo_banco_usd = saldo_banco_input.quantize(Decimal('0.000001'))

    saldo_sistema = banco['saldo_disponible']
    diferencia = saldo_banco_usd - saldo_sistema

    conciliacion = VGConciliacionBancaria.objects.create(
        fecha=fecha,
        banco_nombre=banco_nombre,
        moneda=banco['moneda'],
        saldo_sistema=saldo_sistema,
        saldo_banco=saldo_banco_usd,
        tasa_cambio_referencia=tasa_conversion,
        diferencia=diferencia,
        notas=str(data.get('notas', '') or '').strip(),
        creado_por=request.user,
        actualizado_por=request.user,
    )
    return _auth_response({
        'ok': True,
        'message': 'Conciliacion registrada correctamente.',
        'conciliacion': _serialize_conciliacion(conciliacion),
    }, status=201)


# ---------------------------------------------------------------------------
# Estado de resultados
# ---------------------------------------------------------------------------
def reporte_estado_resultados_view(request):
    """
    Ventas − costo de ventas = utilidad bruta; utilidad bruta − gastos operativos = utilidad neta,
    para un rango de fechas.

    - Ventas: el total cobrado de las notas de entrega pagadas o abonadas parcialmente, por fecha de
      emision; las pendientes y anuladas no se incluyen.
    - Costo de ventas: el costo de cada producto que se vendio en esas notas, con el mismo criterio
      del reporte de margen por plato (costo de receta congelado al cobrar, con el margen de
      produccion; ver _costo_con_margen_detalle). En una nota abonada a medias cuenta la misma
      fraccion del costo que de la venta cobrada.
    - Gastos operativos: VGGasto por fecha_gasto (no por fecha de pago: un gasto cuenta para el
      periodo en que se incurrio, se haya pagado ya o no).
    - Alimentacion del personal: el costo de las comidas de empleados registradas (VGComidaEmpleados, no
      anuladas) por su fecha; no es venta ni gasto pagado, pero si inventario consumido, y sin esta linea la
      utilidad saldria inflada. Se resta de la utilidad neta junto con los gastos.

    Las compras a proveedores (lotes, por Excel o manuales) NO suman: su costo ya entra por el
    costo de lo vendido, asi que sumarlas aqui contaria el mismo ingrediente dos veces. Ver el
    detalle de lo que se les pago en Cuentas por pagar.

    `ventas_sin_costo` avisa de los productos vendidos cuyo costo salio en 0 (no tienen receta,
    subreceta ni ingredientes anclados, o el costo de sus ingredientes es 0): sus ventas cuentan
    completas como utilidad y por eso inflan la utilidad bruta.
    """
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    desde_raw = request.GET.get('desde')
    hasta_raw = request.GET.get('hasta')
    try:
        desde = date.fromisoformat(desde_raw) if desde_raw else timezone.localdate().replace(day=1)
        hasta = date.fromisoformat(hasta_raw) if hasta_raw else timezone.localdate()
    except ValueError:
        return _auth_response({'ok': False, 'message': 'Las fechas no son validas.'}, status=400)
    if desde > hasta:
        return _auth_response({'ok': False, 'message': '"Desde" no puede ser posterior a "Hasta".'}, status=400)

    notas_cobradas = (
        VGNotaEntrega.objects.filter(
            fecha_emision__date__gte=desde,
            fecha_emision__date__lte=hasta,
            estado__in=['pagada', 'abonada_parcial'],
        )
        .prefetch_related('pedidos__detalles__producto', 'pedidos__servicios')
    )
    # Costos actuales de ingredientes/preparaciones: solo como ultimo recurso para lineas viejas sin costo
    # congelado (ver _costo_con_margen_detalle). Se cargan una sola vez.
    ingredient_costs = {
        row['id']: _costo_unitario_efectivo(row['costo_unitario'], row['precio_compra'], row['peso_real'])
        for row in VGIngrediente.objects.values('id', 'costo_unitario', 'precio_compra', 'peso_real')
    }
    preparation_cost_map = _load_preparation_cost_map()
    costo_puro_cache = {}
    config_sin_rendimiento = SimpleNamespace(rendimiento_receta_pct=Decimal('0'))
    margen_produccion_actual = VGConfiguracionCosteo.obtener_config().rendimiento_receta_pct or Decimal('0')

    ventas_total = Decimal('0')
    ventas_total_bs = Decimal('0')
    costo_ventas = Decimal('0')
    costo_ventas_bs = Decimal('0')
    lineas_costo_estimado = 0
    # Servicios adicionales (ver servicios_adicionales.py): entrada neta, sin costo de ventas. nombre -> {cantidad, total, total_bs}.
    servicios_por_nombre = {}
    servicios_total = Decimal('0')
    servicios_total_bs = Decimal('0')
    # producto_id -> {nombre, motivo, unidades, ventas}: lo vendido cuyo costo salio en 0.
    productos_sin_costo = {}
    motivo_por_producto = {}
    for nota in notas_cobradas:
        monto_cobrado = nota.total - nota.saldo_pendiente
        ventas_total += monto_cobrado
        tasa = nota.tasa_cambio_referencia or tasa_para_fecha(timezone.localdate(nota.fecha_emision))
        if tasa:
            ventas_total_bs += monto_cobrado * tasa

        # Una nota abonada a medias cuenta solo la parte cobrada de la venta: el costo, la misma parte.
        fraccion_cobrada = min(Decimal('1'), monto_cobrado / nota.total) if nota.total > 0 else Decimal('1')

        # Un descuento rebaja la nota completa, servicios incluidos: cada servicio cuenta en la misma proporcion que se cobro.
        bruto_nota = sum(
            (p.subtotal + p.cargo_servicios + p.cargo_delivery + p.impuesto + p.propina for p in nota.pedidos.all()), Decimal('0'),
        )
        factor_descuento = min(Decimal('1'), nota.total / bruto_nota) if bruto_nota > 0 else Decimal('1')
        for pedido in nota.pedidos.all():
            for servicio in pedido.servicios.all():
                venta_servicio = servicio.subtotal * factor_descuento * fraccion_cobrada
                fila_servicio = servicios_por_nombre.setdefault(
                    servicio.nombre, {'nombre': servicio.nombre, 'cantidad': 0, 'total': Decimal('0'), 'total_bs': Decimal('0')},
                )
                fila_servicio['cantidad'] += servicio.cantidad
                fila_servicio['total'] += venta_servicio
                servicios_total += venta_servicio
                if tasa:
                    fila_servicio['total_bs'] += venta_servicio * tasa
                    servicios_total_bs += venta_servicio * tasa

        costo_nota = Decimal('0')
        for pedido in nota.pedidos.all():
            for detalle in pedido.detalles.all():
                peso_factor = (detalle.peso_gramos / Decimal('1000')) if detalle.peso_gramos else Decimal('1')
                costo_unitario, estimado = _costo_con_margen_detalle(
                    detalle, costo_puro_cache, ingredient_costs, preparation_cost_map,
                    config_sin_rendimiento, margen_produccion_actual,
                )
                costo_nota += costo_unitario * Decimal(detalle.cantidad) * peso_factor
                if estimado:
                    lineas_costo_estimado += 1
                venta_linea = detalle.precio_unitario * Decimal(detalle.cantidad) * peso_factor
                if costo_unitario <= 0 and venta_linea > 0:
                    producto = detalle.producto
                    if producto.id not in motivo_por_producto:
                        # Sin componentes: nada anclado que costear. Con componentes: costean 0.
                        motivo_por_producto[producto.id] = (
                            'costo_cero' if _product_recipe_components(producto) else 'sin_receta'
                        )
                    fila = productos_sin_costo.setdefault(producto.id, {
                        'producto_id': producto.id,
                        'nombre': producto.nombre,
                        'motivo': motivo_por_producto[producto.id],
                        'unidades': Decimal('0'),
                        'ventas': Decimal('0'),
                    })
                    fila['unidades'] += Decimal(detalle.cantidad) * peso_factor
                    fila['ventas'] += venta_linea * fraccion_cobrada
        costo_nota *= fraccion_cobrada
        costo_ventas += costo_nota
        if tasa:
            # A la tasa de esa misma venta, igual que sus bolivares de venta (el costo no tiene tasa propia).
            costo_ventas_bs += costo_nota * tasa

    gastos = VGGasto.objects.filter(
        fecha_gasto__gte=desde, fecha_gasto__lte=hasta, inhabilitado=False,
    ).select_related('categoria')

    # gastos_total_bs suma monto x SU PROPIA tasa_cambio_referencia por cada gasto
    # (congelada al crearlo, ver gastos_views.py) — no el total en USD del período
    # multiplicado por la tasa vigente al pedir el reporte. Así el mismo período
    # muestra siempre el mismo total en bolívares sin importar cuándo se consulte.
    gastos_total = Decimal('0')
    gastos_total_bs = Decimal('0')
    totales_por_categoria = {}
    for gasto in gastos:
        gastos_total += gasto.monto
        entry = totales_por_categoria.setdefault(
            gasto.categoria_id, {'categoria_nombre': gasto.categoria.nombre, 'total': Decimal('0'), 'total_bs': Decimal('0')},
        )
        entry['total'] += gasto.monto
        if gasto.tasa_cambio_referencia:
            monto_bs = gasto.monto * gasto.tasa_cambio_referencia
            gastos_total_bs += monto_bs
            entry['total_bs'] += monto_bs
    gastos_por_categoria = sorted(
        [
            {
                **entry,
                'total': str(entry['total'].quantize(Decimal('0.01'))),
                'total_bs': str(entry['total_bs'].quantize(Decimal('0.01'))),
            }
            for entry in totales_por_categoria.values()
        ],
        key=lambda item: Decimal(item['total']), reverse=True,
    )

    ventas_sin_costo_lista = sorted(
        (
            {
                'producto_id': fila['producto_id'],
                'nombre': fila['nombre'],
                'motivo': fila['motivo'],
                'unidades': str(fila['unidades'].quantize(Decimal('0.01'))),
                'ventas': str(fila['ventas'].quantize(Decimal('0.01'))),
            }
            for fila in productos_sin_costo.values()
        ),
        key=lambda fila: Decimal(fila['ventas']), reverse=True,
    )
    ventas_sin_costo_total = sum((fila['ventas'] for fila in productos_sin_costo.values()), Decimal('0'))
    ventas_sin_costo_pct = (ventas_sin_costo_total / ventas_total * Decimal('100')) if ventas_total > 0 else Decimal('0')

    utilidad_bruta = ventas_total - costo_ventas
    utilidad_bruta_bs = ventas_total_bs - costo_ventas_bs
    utilidad_bruta_pct = (utilidad_bruta / ventas_total * Decimal('100')) if ventas_total > 0 else Decimal('0')
    comidas = VGComidaEmpleados.objects.filter(fecha__gte=desde, fecha__lte=hasta, estado='registrada')
    comida_total = Decimal('0')
    comida_total_bs = Decimal('0')
    comida_cantidad = 0
    for comida in comidas:
        comida_cantidad += 1
        comida_total += comida.costo_total
        if comida.tasa_cambio_referencia:
            comida_total_bs += comida.costo_total * comida.tasa_cambio_referencia

    utilidad_neta_bs = utilidad_bruta_bs - gastos_total_bs - comida_total_bs
    utilidad_neta = utilidad_bruta - gastos_total - comida_total
    utilidad_neta_pct = (utilidad_neta / ventas_total * Decimal('100')) if ventas_total > 0 else Decimal('0')

    return _auth_response({
        'ok': True,
        'desde': desde.isoformat(),
        'hasta': hasta.isoformat(),
        'ventas_total': str(ventas_total.quantize(Decimal('0.01'))),
        'ventas_total_bs': str(ventas_total_bs.quantize(Decimal('0.01'))),
        'costo_ventas': str(costo_ventas.quantize(Decimal('0.01'))),
        'costo_ventas_bs': str(costo_ventas_bs.quantize(Decimal('0.01'))),
        # Servicios adicionales cobrados (ya estan dentro de `ventas_total`): sin costo, pasan completos a la utilidad bruta.
        'servicios_adicionales': {
            'total': str(servicios_total.quantize(Decimal('0.01'))),
            'total_bs': str(servicios_total_bs.quantize(Decimal('0.01'))),
            'items': [
                {
                    'nombre': fila['nombre'], 'cantidad': fila['cantidad'], 'total': str(fila['total'].quantize(Decimal('0.01'))),
                    'total_bs': str(fila['total_bs'].quantize(Decimal('0.01'))),
                }
                for fila in sorted(servicios_por_nombre.values(), key=lambda f: -f['total'])
            ],
        },
        # Lineas vendidas sin costo congelado al cobrar (ventas viejas): su costo es el actual, estimado.
        'costo_lineas_estimadas': lineas_costo_estimado,
        # Productos vendidos cuyo costo salio en 0: sus ventas cuentan enteras como utilidad.
        'ventas_sin_costo': {
            'total': str(ventas_sin_costo_total.quantize(Decimal('0.01'))),
            'pct_de_ventas': str(ventas_sin_costo_pct.quantize(Decimal('0.01'))),
            'productos': ventas_sin_costo_lista,
        },
        'utilidad_bruta': str(utilidad_bruta.quantize(Decimal('0.01'))),
        'utilidad_bruta_bs': str(utilidad_bruta_bs.quantize(Decimal('0.01'))),
        'utilidad_bruta_pct': str(utilidad_bruta_pct.quantize(Decimal('0.01'))),
        'gastos_total': str(gastos_total.quantize(Decimal('0.01'))),
        'gastos_total_bs': str(gastos_total_bs.quantize(Decimal('0.01'))),
        'gastos_por_categoria': gastos_por_categoria,
        # Comida de empleados (inventario consumido, no vendido): se resta de la utilidad neta.
        'comida_empleados': {
            'total': str(comida_total.quantize(Decimal('0.01'))),
            'total_bs': str(comida_total_bs.quantize(Decimal('0.01'))),
            'cantidad': comida_cantidad,
        },
        'utilidad_neta': str(utilidad_neta.quantize(Decimal('0.01'))),
        'utilidad_neta_bs': str(utilidad_neta_bs.quantize(Decimal('0.01'))),
        'utilidad_neta_pct': str(utilidad_neta_pct.quantize(Decimal('0.01'))),
    })

    return _auth_response({'ok': False, 'message': 'Accion invalida.'}, status=400)


def reporte_movimiento_productos_view(request):
    """
    Detalle de cada venta individual (una fila por VGDetallePedido) de un
    rango de fechas, agrupado por producto — a proposito NO es un resumen
    agregado ("Tequeños: 5 unidades"): cada vez que se vendio un producto es
    su propia fila, en orden cronologico, con el pedido y la nota de entrega
    de origen para poder rastrearla. Solo se agrega UN total por seccion al
    cierre (unidades o kg segun venta_por_peso).

    Solo incluye pedidos pagados (mismo criterio de "venta real" que el
    resto de los reportes de contabilidad) y solo productos con al menos
    una venta en el rango. El rango por defecto es el DIA DE HOY (no "este
    mes"): un reporte con filas individuales puede crecer mucho rapido si el
    rango por defecto fuera amplio.
    """
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    desde_raw = request.GET.get('desde')
    hasta_raw = request.GET.get('hasta')
    try:
        desde = date.fromisoformat(desde_raw) if desde_raw else timezone.localdate()
        hasta = date.fromisoformat(hasta_raw) if hasta_raw else timezone.localdate()
    except ValueError:
        return _auth_response({'ok': False, 'message': 'Las fechas no son validas.'}, status=400)
    if desde > hasta:
        return _auth_response({'ok': False, 'message': '"Desde" no puede ser posterior a "Hasta".'}, status=400)

    # select_related trae producto/categoria/pedido en el mismo JOIN;
    # prefetch_related trae TODAS las notas de entrega de TODOS los pedidos
    # involucrados en una sola consulta aparte (por el IN de sus ids) — sin
    # esto, pedir detalle.pedido.notas_entrega.all() por cada fila dispararia
    # una consulta nueva por fila (N+1), inaceptable para un reporte que
    # puede traer cientos de filas individuales.
    detalles = (
        VGDetallePedido.objects
        .filter(
            pedido__estado='pagado',
            pedido__fecha_creacion__date__gte=desde,
            pedido__fecha_creacion__date__lte=hasta,
        )
        .select_related('producto__categoria', 'pedido')
        .prefetch_related('pedido__notas_entrega')
        .order_by('pedido__fecha_creacion')
    )

    grupos_por_producto = {}
    for detalle in detalles:
        producto = detalle.producto
        grupo = grupos_por_producto.setdefault(producto.id, {
            'producto_id': producto.id,
            'nombre': producto.nombre,
            'categoria': producto.categoria.nombre if producto.categoria_id else 'Sin categoría',
            'venta_por_peso': producto.venta_por_peso,
            'filas': [],
            'total_cantidad': Decimal('0'),
        })

        nota = next(
            (n for n in sorted(detalle.pedido.notas_entrega.all(), key=lambda n: n.fecha_emision, reverse=True)
             if n.estado != 'anulada'),
            None,
        )

        if producto.venta_por_peso:
            grupo['total_cantidad'] += (detalle.peso_gramos or Decimal('0')) / Decimal('1000')
        else:
            grupo['total_cantidad'] += Decimal(detalle.cantidad)

        grupo['filas'].append({
            'detalle_id': detalle.id,
            'pedido_id': detalle.pedido_id,
            'fecha_hora': detalle.pedido.fecha_creacion.isoformat(),
            'cantidad': str(detalle.cantidad),
            'peso_gramos': str(detalle.peso_gramos) if detalle.peso_gramos is not None else None,
            'nota_entrega_codigo': nota.codigo if nota else None,
        })

    productos = []
    total_lineas = 0
    total_unidades = Decimal('0')
    total_kg = Decimal('0')
    for grupo in grupos_por_producto.values():
        total_lineas += len(grupo['filas'])
        if grupo['venta_por_peso']:
            total_kg += grupo['total_cantidad']
        else:
            total_unidades += grupo['total_cantidad']

        productos.append({
            'producto_id': grupo['producto_id'],
            'nombre': grupo['nombre'],
            'categoria': grupo['categoria'],
            'unidad': 'kg' if grupo['venta_por_peso'] else 'unidad',
            'total_cantidad': str(grupo['total_cantidad'].quantize(Decimal('0.01'))),
            'num_ventas': len(grupo['filas']),
            'filas': grupo['filas'],
        })

    # De mayor a menor movimiento — para eso se necesita comparar todo en la
    # misma unidad; como cada producto ya es 100% unidades O 100% kg (nunca
    # mezclado), alcanza con el total crudo de cada uno para el orden relativo
    # dentro de su propio tipo, aunque compare kg contra unidades entre sí.
    productos.sort(key=lambda item: Decimal(item['total_cantidad']), reverse=True)

    return _auth_response({
        'ok': True,
        'desde': desde.isoformat(),
        'hasta': hasta.isoformat(),
        'productos': productos,
        'total_productos_distintos': len(productos),
        'total_lineas': total_lineas,
        'total_unidades_vendidas': str(total_unidades.quantize(Decimal('0.01'))),
        'total_kg_vendidos': str(total_kg.quantize(Decimal('0.01'))),
    })


# ---------------------------------------------------------------------------
# Lotes de punto de venta (POS)
# ---------------------------------------------------------------------------
def _fecha_iso(valor):
    return valor.isoformat() if valor is not None else None


def _str_o_none(valor):
    return str(valor) if valor is not None else None


def _historial_traslados(lote):
    traslados = VGTrasladoLotePOS.objects.filter(
        Q(origen=lote) | Q(destino=lote)
    ).select_related('origen', 'destino')
    return [{
        'id': t.pk, 'fecha': t.fecha, 'usuario_id': t.usuario_id, 'nombre_usuario': t.nombre_usuario,
        'tipo': t.tipo, 'tipo_label': t.get_tipo_display(), 'registro_id': t.registro_id,
        'origen': f'LOTE-{t.origen.numero:06d}', 'destino': f'LOTE-{t.destino.numero:06d}',
        'monto_bs': t.monto_bs, 'monto_usd': t.monto_usd, 'motivo': t.motivo,
        'origen_antes_bs': t.origen_antes_bs, 'origen_antes_usd': t.origen_antes_usd,
        'origen_despues_bs': t.origen_despues_bs, 'origen_despues_usd': t.origen_despues_usd,
        'destino_antes_bs': t.destino_antes_bs, 'destino_antes_usd': t.destino_antes_usd,
        'destino_despues_bs': t.destino_despues_bs, 'destino_despues_usd': t.destino_despues_usd,
    } for t in traslados]


def _serialize_lote(lote, incluir_pagos=False, es_admin=False):
    data = {
        'id': lote.id,
        'numero': lote.numero,
        'codigo': f'LOTE-{lote.numero:06d}',
        'metodo_pago_id': lote.metodo_pago_id,
        'metodo_pago_nombre': lote.metodo_pago.nombre,
        'cuenta_bancaria': lote.cuenta_bancaria,
        'estado': lote.estado,
        'estado_label': lote.get_estado_display(),
        'fecha_operacion': _fecha_iso(lote.fecha_operacion),
        'fecha_cierre': lote.fecha_cierre.isoformat() if lote.fecha_cierre else None,
        'cerrado_por': (lote.cerrado_por.get_full_name() or lote.cerrado_por.username) if lote.cerrado_por else '',
        'fecha_abono': _fecha_iso(lote.fecha_abono_real),
        'fecha_acreditacion': lote.fecha_acreditacion.isoformat() if lote.fecha_acreditacion else None,
        'acreditado_por': (lote.acreditado_por.get_full_name() or lote.acreditado_por.username) if lote.acreditado_por else '',
        'notas': lote.notas,
        'num_pagos': lote.pagos.filter(estado='completado').count() + lote.ingresos_extra.vigentes().count(),
        'monto_usd': str(lote.monto_bruto_usd),
        'monto_bs': str(lote.monto_bruto_sistema_bs),
    }
    if incluir_pagos:
        data['historial_traslados'] = _historial_traslados(lote)
        if es_admin:
            data['destinos'] = destinos_traslado(lote)
        pagos = []
        for pago in lote.pagos.select_related('nota_entrega__cliente', 'factura').order_by('fecha_pago'):
            monto_bs = monto_bs_pago(pago)
            pagos.append({
                'id': pago.id,
                'tipo_registro': 'pago', 'tipo_label': 'Cobro',
                'numero_cobro': f'COB-{pago.numero_cobro:06d}' if pago.numero_cobro else None,
                'monto_usd': str(pago.monto),
                'monto_bs': str(monto_bs) if monto_bs is not None else None,
                'cliente': (
                    f'{pago.nota_entrega.cliente.nombre} {pago.nota_entrega.cliente.apellido}'.strip()
                    if pago.nota_entrega_id and pago.nota_entrega.cliente_id else ''
                ),
                'origen': (
                    f'Nota {pago.nota_entrega.codigo}' if pago.nota_entrega_id
                    else (f'Factura #{pago.factura.numero_factura}' if pago.factura_id else f'Pedido #{pago.pedido_id}')
                ),
                'referencia': pago.referencia,
                'fecha_pago': pago.fecha_pago.isoformat(),
                'estado': pago.estado,
            })
        for ingreso in lote.ingresos_extra.vigentes():
            monto_bs = monto_bs_ingreso_extra(ingreso)
            pagos.append({
                'id': ingreso.id, 'tipo_registro': 'ingreso_extra', 'tipo_label': ingreso.get_tipo_display(),
                'monto_usd': str(ingreso.monto),
                'monto_bs': str(monto_bs) if monto_bs is not None else None,
                'cliente': '', 'origen': ingreso.get_tipo_display(), 'referencia': ingreso.descripcion,
                'fecha_pago': ingreso.fecha_creacion.isoformat(), 'estado': 'completado',
            })
        data['pagos'] = sorted(pagos, key=lambda pago: pago['fecha_pago'])
    return data


def _bloque_pos_cuadre(fecha, disponibilidad_total):
    """
    Bloque de punto de venta del cuadre de caja de `fecha`: lotes del dia, lo que
    sigue por acreditar (transitorio), lo acreditado ese dia y la disponibilidad
    REAL (que excluye los lotes sin acreditar). None si no hay metodos POS ni lotes.
    """
    hay_metodos = VGMetodoPago.objects.filter(activo=True, es_punto_venta=True).exists()
    lotes_dia = list(
        VGLotePOS.objects.filter(fecha_operacion=fecha).exclude(estado='anulado')
        .select_related('metodo_pago', 'cerrado_por', 'acreditado_por').order_by('numero')
    )
    abiertos = list(
        VGLotePOS.objects.filter(estado='abierto', fecha_operacion__lte=fecha)
        .select_related('metodo_pago', 'cerrado_por', 'acreditado_por').order_by('numero')
    )
    if not (hay_metodos or lotes_dia or abiertos):
        return None
    transitorio = pos_por_cobrar_transitorio(fecha)
    lotes_acreditados_hoy = list(VGLotePOS.objects.filter(estado='acreditado', fecha_abono_real=fecha))
    acreditado_hoy_usd = sum((lote.monto_bruto_usd for lote in lotes_acreditados_hoy), Decimal('0'))
    acreditado_hoy_bs = sum((lote.monto_bruto_sistema_bs for lote in lotes_acreditados_hoy), Decimal('0.00'))
    ids_dia = {lote.id for lote in lotes_dia}
    return {
        'hay_metodos_pos': hay_metodos,
        'lotes_dia': [_serialize_lote(lote) for lote in lotes_dia],
        'lotes_abiertos_anteriores': [_serialize_lote(lote) for lote in abiertos if lote.id not in ids_dia],
        'cobrado_dia_usd': str(sum((lote.monto_bruto_usd for lote in lotes_dia), Decimal('0'))),
        # En bolivares (lo que de verdad cobra el punto): suma exacta de lo que cada cobro valia en Bs.
        'cobrado_dia_bs': str(sum((lote.monto_bruto_sistema_bs for lote in lotes_dia), Decimal('0.00'))),
        'acreditado_hoy_usd': str(acreditado_hoy_usd),
        'acreditado_hoy_bs': str(acreditado_hoy_bs),
        'por_acreditar_usd': str(transitorio['total_usd']),
        'por_acreditar_bs': str(transitorio['total_bs']),
        'disponibilidad_real_usd': str(disponibilidad_total),
    }


def _serialize_campos_pos(fila):
    """Campos POS (por acreditar y sus lotes) de una cuenta o banco."""
    return {
        'por_acreditar_usd': str(fila['por_acreditar_usd']),
        'por_acreditar_bs': str(fila['por_acreditar_bs'].quantize(Decimal('0.01'))),
        'lotes_por_acreditar': [
            {
                **lote,
                'fecha_operacion': _fecha_iso(lote['fecha_operacion']),
                'monto_bruto_usd': str(lote['monto_bruto_usd']),
                'monto_bruto_bs': str(lote['monto_bruto_bs']),
            }
            for lote in fila['lotes_por_acreditar']
        ],
    }


def _serialize_transitorio(transitorio):
    return {
        'total_usd': str(transitorio['total_usd']),
        'total_bs': str(transitorio['total_bs']),
        'por_banco': [
            {
                'banco': item['banco'],
                'lotes_abiertos': item['lotes_abiertos'],
                'lotes_cerrados': item['lotes_cerrados'],
                'monto_usd': str(item['monto_usd']),
                'monto_bs': str(item['monto_bs']),
            }
            for item in transitorio['por_banco']
        ],
    }


def _imprimir_cierre_lote(lote, es_reimpresion=False):
    lote = VGLotePOS.objects.select_related('metodo_pago', 'cerrado_por').get(pk=lote.pk)
    exito, motivo = imprimir_cierre_lote_pos(lote, es_reimpresion=es_reimpresion)
    return {'ok': exito, 'message': motivo or 'Impreso.'}


@csrf_exempt
def admin_lotes_pos_view(request):
    """
    Lotes de punto de venta (ver VGLotePOS y lotes_pos.py).

    GET: lista por rango de fecha de operacion / estado / metodo — SIEMPRE incluye
    los lotes abiertos o cerrados sin acreditar, sin importar la fecha, porque son
    los que requieren accion. Con `lote_id` devuelve el detalle con sus cobros.
    POST (patron `action`): cerrar_lote y acreditar_lote (cajera/admin);
    reabrir_lote, anular_lote, revertir_acreditacion, mover_pago (cambio de cuenta),
    previsualizar_traslado y confirmar_traslado (admin/contador).
    """
    if request.method not in ['GET', 'POST']:
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    es_admin = _is_admin_user(request.user)
    es_cajera = _is_cajera_user(request.user)
    if not (es_admin or es_cajera):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para ver los lotes POS.'}, status=401)

    if request.method == 'GET':
        base = VGLotePOS.objects.select_related('metodo_pago', 'cerrado_por', 'acreditado_por')

        lote_id = request.GET.get('lote_id')
        if lote_id:
            try:
                lote = base.get(pk=int(lote_id))
            except (TypeError, ValueError, VGLotePOS.DoesNotExist):
                return _auth_response({'ok': False, 'message': 'El lote no existe.'}, status=404)
            return _auth_response({'ok': True, 'lote': _serialize_lote(lote, incluir_pagos=True, es_admin=es_admin)})

        hoy = timezone.localdate()
        desde = _parse_fecha_reporte(request.GET.get('desde')) if request.GET.get('desde') else hoy - timedelta(days=30)
        hasta = _parse_fecha_reporte(request.GET.get('hasta')) if request.GET.get('hasta') else hoy
        if desde is None or hasta is None or desde > hasta:
            return _auth_response({'ok': False, 'message': 'Rango de fechas invalido.'}, status=400)

        lotes = base.filter(Q(fecha_operacion__gte=desde, fecha_operacion__lte=hasta) | Q(estado__in=('abierto', 'cerrado')))
        estado = request.GET.get('estado')
        if estado:
            if estado not in {clave for clave, _ in VGLotePOS.ESTADOS}:
                return _auth_response({'ok': False, 'message': 'Estado invalido.'}, status=400)
            lotes = lotes.filter(estado=estado)
        metodo_id = request.GET.get('metodo_pago_id')
        if metodo_id:
            try:
                lotes = lotes.filter(metodo_pago_id=int(metodo_id))
            except (TypeError, ValueError):
                return _auth_response({'ok': False, 'message': 'Metodo invalido.'}, status=400)

        lotes = list(lotes.order_by('-numero'))
        metodos_pos = VGMetodoPago.objects.filter(es_punto_venta=True).order_by('nombre')
        return _auth_response({
            'ok': True,
            'desde': desde.isoformat(),
            'hasta': hasta.isoformat(),
            'metodos_pos': [_serialize_metodo_pago(metodo) for metodo in metodos_pos],
            'es_admin': es_admin,
            'lotes': [_serialize_lote(lote) for lote in lotes],
        })

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    action = str(data.get('action', '')).strip().lower()
    if action not in ('cerrar_lote', 'acreditar_lote', 'imprimir_lote', 'reabrir_lote', 'anular_lote', 'revertir_acreditacion', 'mover_pago',
                      'previsualizar_traslado', 'confirmar_traslado'):
        return _auth_response({'ok': False, 'message': 'Accion invalida.'}, status=400)
    if action not in ('cerrar_lote', 'acreditar_lote', 'imprimir_lote') and not es_admin:
        return _auth_response({'ok': False, 'message': 'Solo administrador o contador puede hacer esto.'}, status=401)

    try:
        lote = VGLotePOS.objects.select_related('metodo_pago').get(pk=int(data.get('lote_id')))
    except (TypeError, ValueError, VGLotePOS.DoesNotExist):
        return _auth_response({'ok': False, 'message': 'El lote no existe.'}, status=404)

    impresion = None
    try:
        if action == 'cerrar_lote':
            lote = cerrar_lote(lote, request.user)
            mensaje = f'Lote #{lote.numero} cerrado. Cuando caiga en el banco, acredítalo.'
            # Al cerrar se imprime el detalle (cobro por cobro, con su nota de entrega) para
            # compararlo con el cierre del punto fisico. Un fallo de impresora no tumba el cierre.
            impresion = _imprimir_cierre_lote(lote)
            mensaje += ' Detalle enviado a la impresora.' if impresion['ok'] else f' No se pudo imprimir el cierre: {impresion["message"]}'
        elif action == 'imprimir_lote':
            if lote.estado == 'anulado':
                raise LoteError('Un lote anulado no se imprime.')
            impresion = _imprimir_cierre_lote(lote, es_reimpresion=lote.estado != 'abierto')
            if not impresion['ok']:
                return _auth_response({'ok': False, 'message': impresion['message']}, status=502)
            mensaje = f'Detalle del lote #{lote.numero} enviado a la impresora.'
        elif action == 'acreditar_lote':
            lote = acreditar_lote(lote, request.user)
            mensaje = f'Lote #{lote.numero} acreditado: ${lote.monto_bruto_usd:.2f} sumados a {lote.metodo_pago.nombre}.'
        elif action == 'reabrir_lote':
            lote = reabrir_lote(lote, request.user, data.get('motivo'))
            mensaje = f'Lote #{lote.numero} reabierto.'
        elif action in ('previsualizar_traslado', 'confirmar_traslado'):
            destino = data.get('destino_id')
            try:
                registro_id = int(str(data.get('pago_id')))
                destino_id = 'nuevo' if destino == 'nuevo' else int(str(destino))
            except (TypeError, ValueError):
                raise LoteError('Selecciona un movimiento y un lote de destino válidos.')
            args = (request.user, lote.pk, data.get('tipo_registro'), registro_id, destino_id)
            if action == 'previsualizar_traslado':
                return _auth_response({'ok': True, 'previa': previsualizar_traslado(*args)})
            traslado = confirmar_traslado(*args, motivo=data.get('motivo'), firma=data.get('firma'))
            mensaje = f'Movimiento trasladado a LOTE-{traslado.destino.numero:06d}.'
            if traslado.origen.estado == 'anulado':
                mensaje += ' Se anuló el lote de origen al quedar vacío.'
        elif action == 'mover_pago':
            tipo_registro = data.get('tipo_registro', 'pago')
            if tipo_registro not in ('pago', 'ingreso_extra'):
                raise LoteError('Tipo de registro inválido.')
            registros = lote.ingresos_extra.vigentes() if tipo_registro == 'ingreso_extra' else lote.pagos
            try:
                pago = registros.get(pk=int(data.get('pago_id')))
            except (TypeError, ValueError, VGPago.DoesNotExist, VGIngresoExtra.DoesNotExist):
                raise LoteError('Ese cobro no pertenece a este lote.')
            metodo_destino = None
            if data.get('metodo_pago_id'):
                try:
                    metodo_destino = VGMetodoPago.objects.get(pk=int(data.get('metodo_pago_id')))
                except (TypeError, ValueError, VGMetodoPago.DoesNotExist):
                    raise LoteError('La cuenta elegida no existe.')
            if not metodo_destino or metodo_destino.pk == pago.metodo_pago_id:
                raise LoteError('Para mover al mismo punto, elige un lote y confirma la vista previa.')
            motivo = str(data.get('motivo') or '').strip()
            if not motivo:
                raise LoteError('El motivo es obligatorio.')
            if tipo_registro == 'ingreso_extra':
                reubicar_ingreso_extra(pago, request.user, motivo, metodo_destino, lote_origen=lote)
                lote.refresh_from_db()
            else:
                lote = mover_pago_de_lote(pago, request.user, motivo, metodo_destino)
            mensaje = f'Cobro movido fuera del lote #{lote.numero}.' + (' El lote quedo sin cobros y se anulo.' if lote.estado == 'anulado' else '')
        elif action == 'revertir_acreditacion':
            lote = revertir_acreditacion(lote, request.user, data.get('motivo'))
            mensaje = f'Acreditación del lote #{lote.numero} revertida.'
        else:
            lote = anular_lote(lote, request.user, data.get('motivo'))
            mensaje = f'Lote #{lote.numero} anulado.'
    except LoteError as error:
        return _auth_response({'ok': False, 'message': str(error)}, status=400)

    lote = VGLotePOS.objects.select_related('metodo_pago', 'cerrado_por', 'acreditado_por').get(pk=lote.pk)
    return _auth_response({'ok': True, 'message': mensaje, 'impresion': impresion, 'lote': _serialize_lote(lote, incluir_pagos=True, es_admin=es_admin)})

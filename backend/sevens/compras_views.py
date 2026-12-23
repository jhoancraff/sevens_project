"""
Vistas de compras a proveedores: el borrador compartido donde el analista arma una
factura de proveedor ingrediente por ingrediente antes de confirmarla (ver
VGCompraBorrador/VGDetalleCompraBorrador en models/restaurant.py), y las cuentas por
pagar (abonos contra VGCompra con saldo pendiente) — espejo de facturacion_views.py
pero para el lado de los egresos a proveedores en vez de los ingresos de clientes.

Reutiliza _serialize_compra/_finalizar_estado_pago_compra de api_views.py para no
duplicar esa lógica entre el alta manual, la importación por Excel y este borrador.
"""
import json
from datetime import date
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from .api_views import (
    _costo_unitario_por_compra,
    _finalizar_estado_pago_compra,
    _serialize_abono_compra,
    _serialize_compra,
    _serialize_nota_credito_compra,
)
from . import adelantos_compra, compras_anulacion, fechas_registro
from .costos_historial import costo_efectivo, origen_costo, supera_umbral, umbral_alerta, variacion_pct
from .auth_helpers import _auth_response, _is_admin_user
from .gastos_views import _serialize_gasto
from .cuentas_manuales import cuentas_con_saldo
from .models import (
    VGAbonoCompra,
    VGCompra,
    VGCompraBorrador,
    VGCorrelativoFiscal,
    VGCuentaManual,
    VGDetalleCompra,
    VGDetalleCompraBorrador,
    VGGasto,
    VGIngrediente,
    VGMetodoPago,
    VGMovimientoInventario,
    VGNotaCreditoCompra,
)
from .tasa_cambio import obtener_tasa_actual, tasa_cambio_para_registro

# Mismos valores y mismo motivo que en facturacion_views.py: TOLERANCIA_REDONDEO_ABONO
# absorbe el redondeo de convertir un pago en bolivares a dolares (muchisimo mas chico
# que un centavo real, nunca un sobrepago genuino); TOLERANCIA_CIERRE_ABONO decide
# cuando un saldo restante minusculo (polvo de redondeo entre tasas distintas) se
# perdona del todo en vez de dejar la cuenta "abonada_parcial" por unos centimos.
TOLERANCIA_REDONDEO_ABONO = Decimal('0.00001')
TOLERANCIA_CIERRE_ABONO = Decimal('0.01')


def _get_borrador_abierto():
    return VGCompraBorrador.objects.filter(estado='abierto').order_by('-fecha_creacion').first()


def _serialize_detalle_borrador(detalle, umbral=None):
    # Vista previa del costo que quedara al confirmar (mismo calculo que la confirmacion, con la merma si el
    # ingrediente tiene envase y peso real) frente al costo que tiene hoy: si cambia mas que el umbral de
    # alertas, la linea sale marcada para revisarla ANTES de confirmar (ver costos_historial.py).
    ingrediente = detalle.ingrediente
    costo_actual = costo_efectivo(ingrediente.costo_unitario, ingrediente.precio_compra, ingrediente.peso_real)
    costo_final = _costo_unitario_por_compra(detalle.precio_total, detalle.cantidad, ingrediente)
    variacion = variacion_pct(costo_actual, costo_final) if detalle.cantidad else None
    return {
        'costo_actual': str(costo_actual.quantize(Decimal('0.000001'))),
        'costo_final': str(costo_final),
        'variacion_pct': str(variacion) if variacion is not None else None,
        'alerta_variacion': bool(detalle.cantidad) and supera_umbral(variacion, umbral),
        'id': detalle.id,
        'ingrediente_id': detalle.ingrediente_id,
        'ingrediente_nombre': detalle.ingrediente.nombre,
        'unidad_medida': detalle.ingrediente.unidad_medida,
        'cantidad': str(detalle.cantidad),
        'precio_total': str(detalle.precio_total),
        'costo_unitario': str(detalle.costo_unitario.quantize(Decimal('0.000001'))) if detalle.cantidad else '0',
        'tasa_cambio_referencia': str(detalle.tasa_cambio_referencia) if detalle.tasa_cambio_referencia is not None else None,
        'precio_total_bs': (
            str((detalle.precio_total * detalle.tasa_cambio_referencia).quantize(Decimal('0.01')))
            if detalle.tasa_cambio_referencia else None
        ),
    }


def _serialize_borrador(borrador):
    if borrador is None:
        return {'id': None, 'detalles': [], 'total': '0'}
    detalles = list(borrador.detalles.select_related('ingrediente').order_by('fecha_creacion'))
    total = sum((detalle.precio_total for detalle in detalles), Decimal('0'))
    umbral = umbral_alerta()
    return {
        'id': borrador.id,
        'umbral_alerta_pct': str(umbral),
        'detalles': [_serialize_detalle_borrador(detalle, umbral) for detalle in detalles],
        'total': str(total),
    }


@csrf_exempt
def admin_compra_borrador_view(request):
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    return _auth_response({'ok': True, 'borrador': _serialize_borrador(_get_borrador_abierto())})


@csrf_exempt
def admin_compra_borrador_agregar_view(request):
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    try:
        cantidad = Decimal(str(data.get('cantidad', '')))
    except InvalidOperation:
        return _auth_response({'ok': False, 'message': 'La cantidad debe ser numerica.'}, status=400)
    if cantidad <= 0:
        return _auth_response({'ok': False, 'message': 'La cantidad debe ser mayor a cero.'}, status=400)

    # El precio de esta linea se puede cargar en UNA sola moneda — en dolares
    # (`precio_total`) o en bolivares (`precio_total_bs`), nunca las dos a la
    # vez (mismo criterio que admin_gastos_view/compra_abono_view). Si se
    # carga en bolivares, ese es el monto EXACTO que se congela con la tasa
    # BCV de hoy y nunca se recalcula después, aunque el lote se termine de
    # armar o confirmar días más tarde con el BCV ya distinto.
    precio_total_raw = data.get('precio_total')
    precio_total_bs_raw = data.get('precio_total_bs')
    tiene_precio = precio_total_raw not in (None, '')
    tiene_precio_bs = precio_total_bs_raw not in (None, '')
    if tiene_precio and tiene_precio_bs:
        return _auth_response({
            'ok': False,
            'message': 'Ingresa el precio solo en dólares o solo en bolívares, no en los dos.',
        }, status=400)

    tasa_linea = None
    if tiene_precio_bs:
        try:
            precio_total_bs = Decimal(str(precio_total_bs_raw))
        except InvalidOperation:
            return _auth_response({'ok': False, 'message': 'El precio en bolívares no es válido.'}, status=400)
        if precio_total_bs < 0:
            return _auth_response({'ok': False, 'message': 'El precio en bolívares no puede ser negativo.'}, status=400)

        if precio_total_bs == 0:
            precio_total = Decimal('0')
        else:
            tasa_actual = obtener_tasa_actual()
            tasa_linea = tasa_actual.tasa if tasa_actual else None
            if not tasa_linea or tasa_linea <= 0:
                return _auth_response({
                    'ok': False,
                    'message': 'No hay tasa de cambio disponible para convertir el precio a dólares.',
                }, status=400)
            precio_total = (precio_total_bs / tasa_linea).quantize(Decimal('0.000001'))
    else:
        try:
            precio_total = Decimal(str(precio_total_raw)) if tiene_precio else Decimal('0')
        except InvalidOperation:
            return _auth_response({'ok': False, 'message': 'El precio total no es válido.'}, status=400)
        # Precio en 0 SI se permite a propósito (ej. mercancía de cortesía/donada
        # que igual debe sumar al stock, sin generar deuda con el proveedor) —
        # solo se bloquea un precio negativo, que no tiene sentido.
        if precio_total < 0:
            return _auth_response({'ok': False, 'message': 'El precio total pagado no puede ser negativo.'}, status=400)
        if precio_total > 0:
            tasa_linea = tasa_cambio_para_registro()

    ingrediente_id = data.get('ingrediente_id')
    with transaction.atomic():
        if ingrediente_id not in (None, ''):
            try:
                ingrediente = VGIngrediente.objects.get(pk=int(ingrediente_id))
            except (ValueError, TypeError, VGIngrediente.DoesNotExist):
                return _auth_response({'ok': False, 'message': 'El ingrediente seleccionado no existe.'}, status=400)
        else:
            nombre = str(data.get('nombre', '') or '').strip()
            if not nombre:
                return _auth_response({'ok': False, 'message': 'El nombre del ingrediente es obligatorio.'}, status=400)
            unidad = str(data.get('unidad', '') or '').strip()
            if unidad not in dict(VGIngrediente.UNIDADES):
                return _auth_response({'ok': False, 'message': 'Indica una unidad valida (g, ml o unidad) para crear el ingrediente.'}, status=400)

            existente = VGIngrediente.objects.filter(nombre__iexact=nombre).first()
            if existente is not None:
                ingrediente = existente
            else:
                ingrediente = VGIngrediente.objects.create(
                    nombre=nombre,
                    unidad_medida=unidad,
                    stock_actual=Decimal('0'),
                    stock_minimo=Decimal('0'),
                    costo_unitario=Decimal('0'),
                    creado_por=request.user,
                    actualizado_por=request.user,
                )

        borrador = _get_borrador_abierto()
        if borrador is None:
            borrador = VGCompraBorrador.objects.create(creado_por=request.user, actualizado_por=request.user)

        VGDetalleCompraBorrador.objects.create(
            borrador=borrador,
            ingrediente=ingrediente,
            cantidad=cantidad,
            precio_total=precio_total,
            tasa_cambio_referencia=tasa_linea,
            creado_por=request.user,
        )

    return _auth_response({'ok': True, 'borrador': _serialize_borrador(borrador)}, status=201)


@csrf_exempt
def admin_compra_borrador_editar_view(request):
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    borrador = _get_borrador_abierto()
    if borrador is None:
        return _auth_response({'ok': False, 'message': 'No hay ningun borrador abierto.'}, status=400)

    try:
        detalle = borrador.detalles.get(pk=int(data.get('detalle_id')))
    except (ValueError, TypeError, VGDetalleCompraBorrador.DoesNotExist):
        return _auth_response({'ok': False, 'message': 'Esa fila del borrador no existe.'}, status=400)

    # Solo se permite corregir el monto en bolívares de una línea ya cargada
    # en bolívares, y siempre con la MISMA tasa que quedó congelada al
    # agregarla — así toda la factura mantiene una sola tasa, sin importar
    # cuánto tiempo pase entre agregar y confirmar.
    if not detalle.tasa_cambio_referencia:
        return _auth_response({
            'ok': False,
            'message': 'Esta línea no se cargó en bolívares, no se puede editar el monto en Bs.',
        }, status=400)

    precio_total_bs_raw = data.get('precio_total_bs')
    if precio_total_bs_raw in (None, ''):
        return _auth_response({'ok': False, 'message': 'Indica el nuevo monto en bolívares.'}, status=400)
    try:
        precio_total_bs = Decimal(str(precio_total_bs_raw))
    except InvalidOperation:
        return _auth_response({'ok': False, 'message': 'El precio en bolívares no es válido.'}, status=400)
    if precio_total_bs < 0:
        return _auth_response({'ok': False, 'message': 'El precio en bolívares no puede ser negativo.'}, status=400)

    tasa_linea = detalle.tasa_cambio_referencia
    precio_total = (precio_total_bs / tasa_linea).quantize(Decimal('0.000001'))

    detalle.precio_total = precio_total
    detalle.save(update_fields=['precio_total'])

    return _auth_response({'ok': True, 'borrador': _serialize_borrador(borrador)})


@csrf_exempt
def admin_compra_borrador_quitar_view(request):
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    borrador = _get_borrador_abierto()
    if borrador is None:
        return _auth_response({'ok': False, 'message': 'No hay ningun borrador abierto.'}, status=400)

    try:
        detalle = borrador.detalles.get(pk=int(data.get('detalle_id')))
    except (ValueError, TypeError, VGDetalleCompraBorrador.DoesNotExist):
        return _auth_response({'ok': False, 'message': 'Esa fila del borrador no existe.'}, status=400)

    detalle.delete()
    if not borrador.detalles.exists():
        borrador.delete()
        return _auth_response({'ok': True, 'borrador': _serialize_borrador(None)})

    return _auth_response({'ok': True, 'borrador': _serialize_borrador(borrador)})


@csrf_exempt
def admin_compra_borrador_descartar_view(request):
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    borrador = _get_borrador_abierto()
    if borrador is not None:
        borrador.delete()

    return _auth_response({'ok': True, 'borrador': _serialize_borrador(None)})


@csrf_exempt
def admin_compra_borrador_confirmar_view(request):
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    proveedor_nombre = str(data.get('proveedor_nombre', '') or '').strip()
    if not proveedor_nombre:
        return _auth_response({'ok': False, 'message': 'El proveedor es obligatorio para confirmar la carga.'}, status=400)
    numero_factura_proveedor = str(data.get('numero_factura_proveedor', '') or '').strip()
    # Dia en que de verdad se hizo la compra (hoy por defecto, nunca futuro); el momento exacto del
    # registro queda aparte en fecha_compra/fecha_creacion.
    try:
        fecha_factura = fechas_registro.parse_fecha_real(data.get('fecha_factura'), 'fecha de la factura')
    except fechas_registro.FechaInvalida as exc:
        return _auth_response({'ok': False, 'message': str(exc)}, status=400)

    # El total a pagar YA NO se calcula solo (nunca se asume la suma de las
    # líneas): el analista tiene que escribirlo a mano, en dólares o en
    # bolívares (nunca los dos) — obligatorio, incluso 0 (mercancía de
    # cortesía/obsequio del proveedor, que igual entra al inventario con su
    # costo real, ver el costeo por línea más abajo, sin generar deuda). Esto
    # es lo mismo que ya exige admin_ingredientes_import_view para la
    # importación por Excel.
    total_a_pagar_raw = data.get('total_a_pagar')
    total_a_pagar_bs_raw = data.get('total_a_pagar_bs')
    tiene_override_usd = total_a_pagar_raw not in (None, '')
    tiene_override_bs = total_a_pagar_bs_raw not in (None, '')
    if tiene_override_usd and tiene_override_bs:
        return _auth_response({
            'ok': False,
            'message': 'Ingresa el total a pagar solo en dólares o solo en bolívares, no en los dos.',
        }, status=400)
    if not tiene_override_usd and not tiene_override_bs:
        return _auth_response({
            'ok': False,
            'message': 'Escribe el total a pagar (en $ o en Bs) para poder confirmar la carga — usa 0 si es una cortesía sin costo.',
        }, status=400)

    total_a_pagar_override = None
    total_a_pagar_bs_override = None
    if tiene_override_usd:
        try:
            total_a_pagar_override = Decimal(str(total_a_pagar_raw))
        except InvalidOperation:
            return _auth_response({'ok': False, 'message': 'El total a pagar no es válido.'}, status=400)
        if total_a_pagar_override < 0:
            return _auth_response({'ok': False, 'message': 'El total a pagar no puede ser negativo.'}, status=400)
    elif tiene_override_bs:
        try:
            total_a_pagar_bs_override = Decimal(str(total_a_pagar_bs_raw))
        except InvalidOperation:
            return _auth_response({'ok': False, 'message': 'El total a pagar en bolívares no es válido.'}, status=400)
        if total_a_pagar_bs_override < 0:
            return _auth_response({'ok': False, 'message': 'El total a pagar en bolívares no puede ser negativo.'}, status=400)

    borrador = _get_borrador_abierto()
    if borrador is None or not borrador.detalles.exists():
        return _auth_response({'ok': False, 'message': 'El borrador esta vacio, agrega al menos un ingrediente.'}, status=400)

    try:
        elegido = adelantos_compra.seleccion(data)
        with transaction.atomic():
            borrador = VGCompraBorrador.objects.select_for_update().filter(pk=borrador.pk).first()
            if borrador is None or not borrador.detalles.exists():
                raise adelantos_compra.AdelantoBloqueado('El borrador ya fue procesado o está vacío.')
            compra = VGCompra.objects.create(
                proveedor_nombre=proveedor_nombre,
                numero_factura_proveedor=numero_factura_proveedor,
                fecha_factura=fecha_factura,
                estado='recibido',
                tasa_cambio_referencia=tasa_cambio_para_registro(data.get('tasa_cambio_referencia')),
                creado_por=request.user,
                actualizado_por=request.user,
            )

            for detalle in borrador.detalles.all():
                # Se relee y bloquea el ingrediente en cada linea: si el mismo ingrediente viene en dos lineas del
                # lote, la segunda parte del stock y del costo que dejo la primera (no de una copia vieja).
                ingrediente = VGIngrediente.objects.select_for_update().get(pk=detalle.ingrediente_id)
                costo_unitario = _costo_unitario_por_compra(detalle.precio_total, detalle.cantidad, ingrediente)
                ingrediente.stock_actual = Decimal(str(ingrediente.stock_actual)) + detalle.cantidad
                ingrediente.costo_unitario = costo_unitario
                ingrediente.ultimo_proveedor = proveedor_nombre
                ingrediente.actualizado_por = request.user
                campos = ['stock_actual', 'costo_unitario', 'ultimo_proveedor', 'actualizado_por', 'fecha_actualizacion']
                if ingrediente.contenido_envase and ingrediente.peso_real:
                    # Los reportes de costos y las recetas toman precio_compra / peso_real cuando el ingrediente los
                    # tiene cargados (ver _costo_unitario_efectivo) e ignoran costo_unitario. Para que esta compra
                    # cambie de verdad el costo, el precio del envase se deja en lo que esta factura implica:
                    # costo por unidad util x peso real (= precio pagado por cada envase de contenido_envase).
                    ingrediente.precio_compra = (costo_unitario * ingrediente.peso_real).quantize(Decimal('0.01'))
                    campos.append('precio_compra')
                with origen_costo('Carga de lote manual', compra=compra):
                    ingrediente.save(update_fields=campos)

                VGDetalleCompra.objects.create(
                    compra=compra, ingrediente=ingrediente, cantidad=detalle.cantidad, costo_unitario=costo_unitario,
                )
                VGMovimientoInventario.objects.create(
                    ingrediente=ingrediente,
                    tipo_movimiento='entrada',
                    cantidad=detalle.cantidad,
                    motivo=f'Carga manual por lote — Compra #{compra.id}',
                    compra=compra,
                    creado_por=request.user,
                )

            if total_a_pagar_bs_override is not None:
                if not compra.tasa_cambio_referencia or compra.tasa_cambio_referencia <= 0:
                    raise adelantos_compra.AdelantoInvalido(
                        'No hay tasa de cambio disponible para convertir el total a dólares.'
                    )
                # 6 decimales, no 2 (ver el comentario en VGCompra.total): redondear
                # a centavos aquí desalineaba saldo_pendiente de total_bs_factura y
                # dejaba un residuo al pagar exactamente ese monto en bolívares.
                compra.total = (total_a_pagar_bs_override / compra.tasa_cambio_referencia).quantize(Decimal('0.000001'))
                compra.total_bs_factura = total_a_pagar_bs_override.quantize(Decimal('0.01'))
                compra.moneda_origen = 'VES'
                compra.save(update_fields=['total', 'total_bs_factura', 'moneda_origen'])
            else:
                # 6 decimales, no 2 (ver el comentario en VGCompra.total).
                compra.total = total_a_pagar_override.quantize(Decimal('0.000001'))
                # La deuda real de este lote es en dólares (lo que el analista
                # escribió) — el equivalente en bolívares que se le muestre
                # después se recalcula con la tasa BCV vigente en cada momento, no
                # con la tasa del día en que se cargó (ver moneda_origen en el
                # modelo y _serialize_compra/compra_abono_view), igual que ya se
                # hace para la importación por Excel.
                compra.moneda_origen = 'USD'
                compra.save(update_fields=['total', 'moneda_origen'])
            _finalizar_estado_pago_compra(compra)
            adelantos_compra.aplicar(compra, elegido, request.user)

            borrador.delete()
    except adelantos_compra.AdelantoBloqueado as exc:
        return _auth_response({'ok': False, 'message': str(exc)}, status=409)
    except adelantos_compra.AdelantoInvalido as exc:
        return _auth_response({'ok': False, 'message': str(exc)}, status=400)

    return _auth_response({
        'ok': True,
        'message': 'Compra registrada y cuenta por pagar generada.',
        'compra': _serialize_compra(compra, incluir_detalle=True),
    }, status=201)


# ---------------------------------------------------------------------------
# Cuentas por pagar
# ---------------------------------------------------------------------------
def cuentas_por_pagar_view(request):
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para ver cuentas por pagar.'}, status=401)

    # `estado=pagadas` es el historial de facturas ya saldadas (compras y
    # gastos), filtrado por cuándo se terminaron de pagar (fecha_actualizacion,
    # que se actualiza junto con estado_pago) — para responder "qué facturas
    # pagué en tal período". Por defecto (sin el parámetro) sigue siendo el
    # comportamiento de siempre: solo lo pendiente/abonado parcial.
    estado_filtro = str(request.GET.get('estado', '') or '').strip().lower()
    if estado_filtro == 'pagadas':
        desde_raw = request.GET.get('desde')
        hasta_raw = request.GET.get('hasta')
        try:
            desde = date.fromisoformat(desde_raw) if desde_raw else timezone.localdate().replace(day=1)
            hasta = date.fromisoformat(hasta_raw) if hasta_raw else timezone.localdate()
        except ValueError:
            return _auth_response({'ok': False, 'message': 'Las fechas no son validas.'}, status=400)
        if desde > hasta:
            return _auth_response({'ok': False, 'message': '"Desde" no puede ser posterior a "Hasta".'}, status=400)

        compras = (
            VGCompra.objects.exclude(estado='cancelado').filter(
                estado_pago='pagada', fecha_actualizacion__date__gte=desde, fecha_actualizacion__date__lte=hasta,
            )
            .order_by('-fecha_actualizacion')
        )
        gastos = (
            VGGasto.objects.filter(
                estado_pago='pagado', fecha_actualizacion__date__gte=desde, fecha_actualizacion__date__lte=hasta,
                inhabilitado=False,
            )
            .select_related('categoria', 'creado_por')
            .order_by('-fecha_actualizacion')
        )
    else:
        compras = (
            VGCompra.objects.exclude(estado='cancelado').filter(estado_pago__in=['pendiente', 'abonada_parcial'])
            .order_by('fecha_creacion')
        )
        gastos = (
            VGGasto.objects.filter(estado_pago__in=['pendiente', 'abonada_parcial'], inhabilitado=False)
            .select_related('categoria', 'creado_por')
            .order_by('fecha_creacion')
        )

    cuentas = [
        {**_serialize_compra(compra), 'tipo': 'compra'} for compra in compras
    ] + [
        {**_serialize_gasto(gasto), 'tipo': 'gasto'} for gasto in gastos
    ]
    generales = []
    if estado_filtro != 'pagadas':
        pendientes = cuentas_con_saldo(VGCuentaManual.objects.filter(
            direccion='pagar', tipo='general', anulado_en__isnull=True,
        )).filter(saldo_actual__gt=0)
        generales = [{
            'id': cuenta.pk, 'tipo': 'general', 'nombre': cuenta.nombre, 'motivo': cuenta.motivo,
            'referencia': cuenta.referencia, 'fecha': cuenta.fecha.isoformat(), 'moneda': cuenta.moneda,
            'monto': str(cuenta.monto), 'saldo_pendiente': str(cuenta.saldo_actual),
            'estado_pago': 'abonada_parcial' if cuenta.saldo_actual < cuenta.monto else 'pendiente',
        } for cuenta in pendientes]
    return _auth_response({'ok': True, 'compras': cuentas, 'cuentas_generales': generales})


@csrf_exempt
def compra_abono_view(request, compra_id):
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    # El abono se puede pagar en UNA sola moneda — en dolares (`monto`) o en
    # bolivares (`monto_bs`), nunca las dos a la vez (mismo criterio que
    # admin_gastos_view). Si se paga en dolares, el monto en bolivares que se
    # muestre despues se deriva de la tasa congelada de la compra.
    monto_raw = data.get('monto')
    monto_bs_raw = data.get('monto_bs')
    tiene_monto = monto_raw not in (None, '')
    tiene_monto_bs = monto_bs_raw not in (None, '')
    if tiene_monto and tiene_monto_bs:
        return _auth_response({
            'ok': False,
            'message': 'Ingresa el monto solo en dólares o solo en bolívares, no en los dos.',
        }, status=400)
    if not tiene_monto and not tiene_monto_bs:
        return _auth_response({'ok': False, 'message': 'Indica el monto del abono.'}, status=400)

    try:
        metodo_pago = VGMetodoPago.objects.get(pk=int(data.get('metodo_pago_id')), activo=True)
    except (TypeError, ValueError, VGMetodoPago.DoesNotExist):
        return _auth_response({'ok': False, 'message': 'El metodo de pago es invalido.'}, status=400)

    # Dia en que de verdad se pago (hoy por defecto); el momento exacto del registro queda aparte.
    try:
        fecha_abono = fechas_registro.parse_fecha_real(data.get('fecha_abono'), 'fecha del pago')
        fechas_registro.exigir_aceptadas(
            fechas_registro.advertencias_dias_cerrados([fecha_abono], metodo_pago), data.get('aceptadas'),
        )
    except fechas_registro.FechaInvalida as exc:
        return _auth_response({'ok': False, 'message': str(exc)}, status=400)
    except fechas_registro.RequiereConfirmacion as exc:
        return fechas_registro.respuesta_confirmacion(exc)

    # Tasa propia de quien paga (opcional): los proveedores cobran a tasas distintas a la
    # de la factura/BCV y lo que importa es que los Bs registrados sean los que de verdad
    # salieron del banco. Con ella, los Bs del abono son monto * esta tasa y la deuda en
    # dolares baja solo por el monto en dolares.
    tasa_manual = None
    if data.get('tasa_cambio') not in (None, ''):
        try:
            tasa_manual = Decimal(str(data.get('tasa_cambio'))).quantize(Decimal('0.0001'))
        except InvalidOperation:
            return _auth_response({'ok': False, 'message': 'La tasa no es valida.'}, status=400)
        if tasa_manual <= 0:
            return _auth_response({'ok': False, 'message': 'La tasa debe ser mayor a cero.'}, status=400)

    with transaction.atomic():
        try:
            compra = VGCompra.objects.select_for_update().get(pk=compra_id)
        except VGCompra.DoesNotExist:
            return _auth_response({'ok': False, 'message': 'La compra no existe.'}, status=404)

        if compra.estado == 'cancelado':
            return _auth_response({'ok': False, 'message': 'Esta factura esta anulada: no admite abonos.'}, status=409)

        if compra.estado_pago == 'pagada':
            return _auth_response({'ok': False, 'message': 'Esta cuenta ya esta saldada.'}, status=409)

        tasa_abono = None
        if tiene_monto_bs:
            try:
                monto_bs = Decimal(str(monto_bs_raw))
            except InvalidOperation:
                return _auth_response({'ok': False, 'message': 'El monto en bolívares no es válido.'}, status=400)
            if monto_bs <= 0:
                return _auth_response({'ok': False, 'message': 'El monto en bolívares debe ser mayor a cero.'}, status=400)

            # La MISMA tasa que usa _serialize_compra para mostrarle al
            # analista "debes Bs. X" — para que pagar exactamente ese monto en
            # bolívares salde la deuda completa. Una compra en bolívares (o
            # sin moneda_origen registrada, el comportamiento de siempre) usa
            # la tasa que quedó CONGELADA al cargarla — NUNCA la de hoy, para
            # que el BCV moviéndose entre que se cargó y se pagó no deje
            # residuo (reportado 2026-09, lote #26). Una compra cargada en
            # DÓLARES (por ahora solo desde la importación por Excel, ver
            # VGCompra.moneda_origen) es distinta: la deuda real está en
            # dólares, así que un pago en bolívares se convierte con la tasa
            # BCV VIGENTE (la de HOY), igual que ya hace gasto_abono_view para
            # un gasto en dólares — mezclar las dos tasas es justo lo que
            # dejaba residuos o rechazaba el pago final.
            if tasa_manual is not None:
                tasa_abono = tasa_manual
            elif compra.moneda_origen == 'USD':
                tasa_actual = obtener_tasa_actual()
                tasa_abono = tasa_actual.tasa if tasa_actual else compra.tasa_cambio_referencia
            else:
                tasa_abono = compra.tasa_cambio_referencia
                if not tasa_abono or tasa_abono <= 0:
                    tasa_actual = obtener_tasa_actual()
                    tasa_abono = tasa_actual.tasa if tasa_actual else None
            if not tasa_abono or tasa_abono <= 0:
                return _auth_response({
                    'ok': False,
                    'message': 'No hay tasa de cambio disponible para convertir el monto a dólares.',
                }, status=400)
            # 6 decimales, no 2 — con la tasa BCV actual, redondear a centavos de
            # dolar aca perdia varios bolivares al reconvertir el monto despues.
            monto = (monto_bs / tasa_abono).quantize(Decimal('0.000001'))
        else:
            try:
                monto = Decimal(str(monto_raw))
            except InvalidOperation:
                return _auth_response({'ok': False, 'message': 'El monto no es valido.'}, status=400)
            if monto <= 0:
                return _auth_response({'ok': False, 'message': 'El monto debe ser mayor a cero.'}, status=400)
            tasa_abono = tasa_manual if tasa_manual is not None else tasa_cambio_para_registro()

        if monto > compra.saldo_pendiente + TOLERANCIA_REDONDEO_ABONO:
            return _auth_response({
                'ok': False,
                'message': f'El monto excede el saldo pendiente (${compra.saldo_pendiente}).',
            }, status=400)

        referencia = str(data.get('referencia', '') or '').strip()

        abono = VGAbonoCompra.objects.create(
            compra=compra,
            monto=monto,
            metodo_pago=metodo_pago,
            referencia=referencia,
            tasa_cambio_referencia=tasa_abono,
            tasa_manual=tasa_manual is not None,
            fecha_abono=fecha_abono,
            creado_por=request.user,
        )

        # 6 decimales, no 2 (mismo motivo que VGFactura.saldo_pendiente, ver
        # el comentario en el modelo) — nunca negativo. TOLERANCIA_CIERRE_ABONO
        # perdona un residuo minusculo (polvo de redondeo) en vez de dejar la
        # cuenta "abonada_parcial" por unos pocos centavos.
        saldo_restante = max(
            (compra.saldo_pendiente - monto).quantize(Decimal('0.000001')),
            Decimal('0'),
        )
        compra.saldo_pendiente = (
            Decimal('0') if saldo_restante <= TOLERANCIA_CIERRE_ABONO else saldo_restante
        )
        # Red de seguridad adicional para compras de ANTES de este arreglo, y
        # solo para las que NO están en dólares: para una compra en dólares
        # (moneda_origen='USD') cada abono en bolívares ya se convierte con la
        # tasa vigente del día en que se pagó (ver arriba), así que sumarlos
        # y compararlos contra el total valorado con la tasa VIEJA congelada
        # de cuando se cargó mezclaría dos tasas distintas — la tolerancia en
        # dólares de más arriba ya alcanza para esas. Para el resto (en
        # bolívares, o sin moneda_origen registrada): la deuda "real" en
        # bolívares es `total_bs_factura` si se cargó así, o si no, el total
        # en dólares valorado con la tasa que quedó congelada en la compra —
        # la MISMA cuenta que ve el analista como "debes Bs. X". Si abonos
        # VIEJOS quedaron convertidos con la tasa del día de cada pago en vez
        # de la tasa de la compra (antes de que compra_abono_view empezara a
        # usar siempre la tasa de la compra), esto perdona el residuo de esa
        # inconsistencia histórica.
        # Tampoco aplica si algun abono se pago a una tasa propia: sus Bs ya no son
        # comparables con los de la factura (uno pagado a una tasa mas alta pasaria de
        # la deuda en Bs y perdonaria dolares que de verdad se deben).
        hay_tasa_manual = any(registro.tasa_manual for registro in compra.abonos.all())
        deuda_bs = (
            None
            if compra.moneda_origen == 'USD' or hay_tasa_manual
            else compra.total_bs_factura
            if compra.total_bs_factura is not None
            else (compra.total * compra.tasa_cambio_referencia).quantize(Decimal('0.01'))
            if compra.tasa_cambio_referencia
            else None
        )
        if deuda_bs is not None and compra.tasa_cambio_referencia:
            abonado_bs = sum(
                (
                    registro.monto * registro.tasa_cambio_referencia
                    for registro in compra.abonos.all()
                    if registro.tasa_cambio_referencia is not None
                ),
                Decimal('0'),
            )
            # El residuo se compara en DÓLARES (no en bolívares) para decidir
            # si se perdona.
            saldo_bs = deuda_bs - abonado_bs - adelantos_compra.abonado_bs(compra)
            saldo_equivalente_usd = saldo_bs / compra.tasa_cambio_referencia
            if saldo_equivalente_usd <= TOLERANCIA_CIERRE_ABONO:
                compra.saldo_pendiente = Decimal('0.00')
        compra.estado_pago = 'pagada' if compra.saldo_pendiente <= 0 else 'abonada_parcial'
        compra.actualizado_por = request.user
        compra.save(update_fields=['saldo_pendiente', 'estado_pago', 'actualizado_por', 'fecha_actualizacion'])

    return _auth_response({
        'ok': True,
        'message': 'Abono registrado correctamente.',
        'compra': _serialize_compra(compra, incluir_detalle=True),
        'abono': _serialize_abono_compra(abono),
    }, status=201)


# ---------------------------------------------------------------------------
# Anular una factura de compra (el stock vuelve a como estaba)
# ---------------------------------------------------------------------------
@csrf_exempt
def compra_anular_view(request, compra_id):
    """
    GET: vista previa — como queda el stock de cada ingrediente, el efecto en las cuentas por lo ya pagado, las
    advertencias que hay que aceptar y lo que bloquea. No toca nada.
    POST {motivo, aceptadas: [codigos]}: anula la factura (ver compras_anulacion.py). El motivo es obligatorio y
    queda guardado en VGAnulacionCompra junto con lo que se aceptó.
    """
    if request.method not in ('GET', 'POST'):
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    try:
        compra = VGCompra.objects.get(pk=compra_id)
    except VGCompra.DoesNotExist:
        return _auth_response({'ok': False, 'message': 'La compra no existe.'}, status=404)

    if request.method == 'GET':
        vista = compras_anulacion.vista_previa(compra)
        vista['motivo_minimo'] = compras_anulacion.MOTIVO_MINIMO
        return _auth_response({'ok': True, **vista})

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    try:
        registro = compras_anulacion.aplicar(compra_id, data.get('motivo'), data.get('aceptadas'), request.user)
    except compras_anulacion.AnulacionInvalida as exc:
        return _auth_response({'ok': False, 'message': str(exc)}, status=400)
    except compras_anulacion.AnulacionBloqueada as exc:
        return _auth_response({'ok': False, 'message': str(exc), 'bloqueos': exc.bloqueos}, status=409)
    except compras_anulacion.RequiereConfirmacion as exc:
        return _auth_response({
            'ok': False, 'requiere_confirmacion': True, 'advertencias': exc.advertencias,
            'message': 'Acepta las advertencias para continuar.',
        }, status=409)

    compra = VGCompra.objects.prefetch_related('detalles__ingrediente', 'notas_credito__creado_por').get(pk=compra_id)
    return _auth_response({
        'ok': True,
        'message': 'Factura anulada: el stock volvio a como estaba.',
        'compra': _serialize_compra(compra, incluir_detalle=True),
        'auditoria': compras_anulacion.serializar_auditoria(registro),
    })


# ---------------------------------------------------------------------------
# Notas de credito de proveedor sobre una factura de compra
# ---------------------------------------------------------------------------
def _estado_pago_de_compra(compra):
    """pagada / abonada_parcial / pendiente segun el saldo y lo ya abonado."""
    if compra.saldo_pendiente <= 0:
        return 'pagada'
    if getattr(compra, 'adelanto_aplicado', None) or compra.abonos.exists():
        return 'abonada_parcial'
    return 'pendiente'


def _abonado_bs_de_compra(compra):
    """Bolivares ya pagados a esta compra, cada abono con SU tasa congelada (None si algun abono no la tiene)."""
    total = adelantos_compra.abonado_bs(compra)
    if total is None:
        return None
    for abono in compra.abonos.all():
        if abono.tasa_cambio_referencia is None:
            return None
        total += abono.monto * abono.tasa_cambio_referencia
    return total.quantize(Decimal('0.01'))


@csrf_exempt
def compra_nota_credito_view(request, compra_id):
    """
    GET: notas de credito del proveedor de una factura de compra.
    POST: registra una — baja el total y el saldo pendiente de la factura por el monto
    (en $ o en Bs, nunca los dos), con motivo obligatorio. Nunca puede superar lo que
    aun se debe: una factura ya saldada no admite nota de credito. Ver VGNotaCreditoCompra.
    """
    if request.method not in ['GET', 'POST']:
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)
    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    if request.method == 'GET':
        try:
            compra = VGCompra.objects.get(pk=compra_id)
        except VGCompra.DoesNotExist:
            return _auth_response({'ok': False, 'message': 'La compra no existe.'}, status=404)
        notas = compra.notas_credito.select_related('creado_por')
        return _auth_response({'ok': True, 'notas_credito': [_serialize_nota_credito_compra(nota) for nota in notas]})

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    motivo = str(data.get('motivo', '') or '').strip()
    if not motivo:
        return _auth_response({'ok': False, 'message': 'El motivo de la nota de credito es obligatorio.'}, status=400)

    monto_raw = data.get('monto')
    monto_bs_raw = data.get('monto_bs')
    tiene_monto = monto_raw not in (None, '')
    tiene_monto_bs = monto_bs_raw not in (None, '')
    if tiene_monto and tiene_monto_bs:
        return _auth_response({'ok': False, 'message': 'Ingresa el monto solo en dólares o solo en bolívares, no en los dos.'}, status=400)
    if not tiene_monto and not tiene_monto_bs:
        return _auth_response({'ok': False, 'message': 'Indica el monto de la nota de crédito.'}, status=400)

    fecha_raw = data.get('fecha')
    try:
        fecha = date.fromisoformat(str(fecha_raw)) if fecha_raw else timezone.localdate()
    except ValueError:
        return _auth_response({'ok': False, 'message': 'La fecha no es valida.'}, status=400)
    if fecha > timezone.localdate():
        return _auth_response({'ok': False, 'message': 'La fecha de la nota de crédito no puede ser futura.'}, status=400)

    with transaction.atomic():
        try:
            compra = VGCompra.objects.select_for_update().get(pk=compra_id)
        except VGCompra.DoesNotExist:
            return _auth_response({'ok': False, 'message': 'La compra no existe.'}, status=404)

        if compra.estado == 'cancelado':
            return _auth_response({'ok': False, 'message': 'Esta factura está anulada: no admite notas de crédito.'}, status=409)

        if compra.estado_pago == 'pagada' or compra.saldo_pendiente <= 0:
            return _auth_response({
                'ok': False,
                'message': 'Esta factura ya está saldada: no queda deuda que rebajar con una nota de crédito.',
            }, status=409)

        monto_bs_ingresado = None
        tasa_nota = compra.tasa_cambio_referencia
        if tiene_monto_bs:
            try:
                monto_bs_ingresado = Decimal(str(monto_bs_raw))
            except InvalidOperation:
                return _auth_response({'ok': False, 'message': 'El monto en bolívares no es válido.'}, status=400)
            if monto_bs_ingresado <= 0:
                return _auth_response({'ok': False, 'message': 'El monto en bolívares debe ser mayor a cero.'}, status=400)
            # Misma regla de tasa que compra_abono_view: una factura en dolares se convierte con el
            # BCV vigente; el resto con la tasa que quedo congelada en la compra.
            if compra.moneda_origen == 'USD':
                actual = obtener_tasa_actual()
                tasa_nota = actual.tasa if actual else compra.tasa_cambio_referencia
            elif not tasa_nota or tasa_nota <= 0:
                actual = obtener_tasa_actual()
                tasa_nota = actual.tasa if actual else None
            if not tasa_nota or tasa_nota <= 0:
                return _auth_response({'ok': False, 'message': 'No hay tasa de cambio disponible para convertir el monto a dólares.'}, status=400)
            monto = (monto_bs_ingresado / tasa_nota).quantize(Decimal('0.000001'))
        else:
            try:
                monto = Decimal(str(monto_raw)).quantize(Decimal('0.000001'))
            except InvalidOperation:
                return _auth_response({'ok': False, 'message': 'El monto no es válido.'}, status=400)
            if monto <= 0:
                return _auth_response({'ok': False, 'message': 'El monto debe ser mayor a cero.'}, status=400)

        saldo_actual = compra.saldo_pendiente
        if monto > saldo_actual + TOLERANCIA_REDONDEO_ABONO:
            return _auth_response({
                'ok': False,
                'message': (
                    f'La nota de crédito (${monto:.2f}) no puede ser mayor que lo que aún se debe (${saldo_actual:.2f}). '
                    'Si la factura ya se pagó, la diferencia no se puede rebajar aquí.'
                ),
            }, status=400)
        monto = min(monto, saldo_actual)

        total_anterior = compra.total
        total_bs_anterior = compra.total_bs_factura
        saldo_restante = max((saldo_actual - monto).quantize(Decimal('0.000001')), Decimal('0'))
        if saldo_restante <= TOLERANCIA_CIERRE_ABONO:
            # La nota salda la deuda: el total queda exactamente en lo ya abonado.
            saldo_restante = Decimal('0')
            total_nuevo = sum(
                (abono.monto for abono in compra.abonos.all()), adelantos_compra.abonado_usd(compra),
            ).quantize(Decimal('0.000001'))
        else:
            total_nuevo = max((total_anterior - monto).quantize(Decimal('0.000001')), Decimal('0'))
        monto_efectivo = (total_anterior - total_nuevo).quantize(Decimal('0.000001'))

        monto_bs_aplicado = None
        if total_bs_anterior is not None:
            if saldo_restante == 0:
                abonado_bs = _abonado_bs_de_compra(compra)
                total_bs_nuevo = abonado_bs if abonado_bs is not None else Decimal('0.00')
            else:
                rebaja_bs = monto_bs_ingresado if monto_bs_ingresado is not None else (
                    (monto_efectivo * compra.tasa_cambio_referencia).quantize(Decimal('0.01'))
                    if compra.tasa_cambio_referencia else Decimal('0.00')
                )
                total_bs_nuevo = max((total_bs_anterior - rebaja_bs).quantize(Decimal('0.01')), Decimal('0.00'))
            monto_bs_aplicado = (total_bs_anterior - total_bs_nuevo).quantize(Decimal('0.01'))
            compra.total_bs_factura = total_bs_nuevo

        compra.total = total_nuevo
        compra.saldo_pendiente = saldo_restante
        compra.estado_pago = _estado_pago_de_compra(compra)
        compra.actualizado_por = request.user
        compra.save(update_fields=['total', 'total_bs_factura', 'saldo_pendiente', 'estado_pago', 'actualizado_por', 'fecha_actualizacion'])

        nota = VGNotaCreditoCompra.objects.create(
            compra=compra,
            numero=VGCorrelativoFiscal.siguiente('NC_COMPRA'),
            numero_documento_proveedor=str(data.get('numero_documento_proveedor', '') or '').strip()[:100],
            fecha=fecha,
            monto=monto_efectivo,
            monto_bs=monto_bs_aplicado,
            tasa_cambio_referencia=tasa_nota,
            motivo=motivo[:255],
            creado_por=request.user,
            actualizado_por=request.user,
        )

    compra = VGCompra.objects.prefetch_related('detalles__ingrediente', 'notas_credito__creado_por').get(pk=compra.pk)
    return _auth_response({
        'ok': True,
        'message': f'Nota de crédito NCC-{nota.numero:06d} registrada: la deuda bajó ${monto_efectivo:.2f}.',
        'nota_credito': _serialize_nota_credito_compra(nota),
        'compra': _serialize_compra(compra, incluir_detalle=True),
    }, status=201)


@csrf_exempt
def compra_nota_credito_anular_view(request, nota_id):
    """Anula una nota de credito de compra (motivo obligatorio): el monto vuelve al total y al saldo de la factura."""
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)
    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)
    motivo = str(data.get('motivo', '') or '').strip()
    if not motivo:
        return _auth_response({'ok': False, 'message': 'El motivo de la anulación es obligatorio.'}, status=400)

    with transaction.atomic():
        try:
            nota = VGNotaCreditoCompra.objects.select_for_update().get(pk=nota_id)
        except VGNotaCreditoCompra.DoesNotExist:
            return _auth_response({'ok': False, 'message': 'La nota de crédito no existe.'}, status=404)
        if nota.estado != 'vigente':
            return _auth_response({'ok': False, 'message': 'Esta nota de crédito ya está anulada.'}, status=409)

        compra = VGCompra.objects.select_for_update().get(pk=nota.compra_id)
        compra.total = (compra.total + nota.monto).quantize(Decimal('0.000001'))
        compra.saldo_pendiente = (compra.saldo_pendiente + nota.monto).quantize(Decimal('0.000001'))
        if nota.monto_bs is not None and compra.total_bs_factura is not None:
            compra.total_bs_factura = (compra.total_bs_factura + nota.monto_bs).quantize(Decimal('0.01'))
        compra.estado_pago = _estado_pago_de_compra(compra)
        compra.actualizado_por = request.user
        compra.save(update_fields=['total', 'total_bs_factura', 'saldo_pendiente', 'estado_pago', 'actualizado_por', 'fecha_actualizacion'])

        nota.estado = 'anulada'
        nota.motivo_anulacion = motivo[:255]
        nota.fecha_anulacion = timezone.now()
        nota.actualizado_por = request.user
        nota.save(update_fields=['estado', 'motivo_anulacion', 'fecha_anulacion', 'actualizado_por', 'fecha_actualizacion'])

    compra = VGCompra.objects.prefetch_related('detalles__ingrediente', 'notas_credito__creado_por').get(pk=nota.compra_id)
    return _auth_response({
        'ok': True,
        'message': f'Nota de crédito NCC-{nota.numero:06d} anulada: la deuda volvió a subir ${nota.monto:.2f}.',
        'nota_credito': _serialize_nota_credito_compra(nota),
        'compra': _serialize_compra(compra, incluir_detalle=True),
    })


def reporte_notas_credito_compra_view(request):
    """
    Reporte de notas de credito de proveedor (VGNotaCreditoCompra) en un rango de
    fechas de la NOTA (no de la factura): una fila por nota con su factura, proveedor,
    motivo y monto, mas totales de las vigentes y un resumen por proveedor. `estado`
    = vigente | anulada | (vacio = todas). Las anuladas se listan pero no suman.
    """
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)
    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    hoy = timezone.localdate()
    try:
        desde = date.fromisoformat(request.GET['desde']) if request.GET.get('desde') else hoy.replace(day=1)
        hasta = date.fromisoformat(request.GET['hasta']) if request.GET.get('hasta') else hoy
    except ValueError:
        return _auth_response({'ok': False, 'message': 'Las fechas no son validas.'}, status=400)
    if desde > hasta:
        return _auth_response({'ok': False, 'message': '"Desde" no puede ser posterior a "Hasta".'}, status=400)

    notas = (
        VGNotaCreditoCompra.objects
        .filter(fecha__gte=desde, fecha__lte=hasta)
        .select_related('compra', 'creado_por')
        .order_by('-fecha', '-numero')
    )
    estado = str(request.GET.get('estado', '') or '').strip().lower()
    if estado in ('vigente', 'anulada'):
        notas = notas.filter(estado=estado)

    total_usd = Decimal('0')
    total_bs = Decimal('0')
    por_proveedor = {}
    filas = []
    for nota in notas:
        compra = nota.compra
        # Bolivares de la nota: los que se restaron de la factura si los hubo; si no, el
        # monto en dolares con la tasa con la que se registro (nunca la de hoy).
        monto_bs = nota.monto_bs
        if monto_bs is None and nota.tasa_cambio_referencia:
            monto_bs = (nota.monto * nota.tasa_cambio_referencia).quantize(Decimal('0.01'))
        if nota.estado == 'vigente':
            total_usd += nota.monto
            if monto_bs is not None:
                total_bs += monto_bs
            resumen = por_proveedor.setdefault(compra.proveedor_nombre, {'proveedor': compra.proveedor_nombre, 'cantidad': 0, 'monto_usd': Decimal('0')})
            resumen['cantidad'] += 1
            resumen['monto_usd'] += nota.monto
        filas.append({
            **_serialize_nota_credito_compra(nota),
            'monto_bs': str(monto_bs) if monto_bs is not None else None,
            'compra_id': compra.id,
            'proveedor_nombre': compra.proveedor_nombre,
            'numero_factura_proveedor': compra.numero_factura_proveedor,
            'estado_pago_factura': compra.estado_pago,
            'total_factura_actual': str(compra.total),
        })

    return _auth_response({
        'ok': True,
        'desde': desde.isoformat(),
        'hasta': hasta.isoformat(),
        'cantidad_vigentes': sum(1 for fila in filas if fila['estado'] == 'vigente'),
        'total_usd': str(total_usd),
        'total_bs': str(total_bs),
        'por_proveedor': [
            {**item, 'monto_usd': str(item['monto_usd'])}
            for item in sorted(por_proveedor.values(), key=lambda item: -item['monto_usd'])
        ],
        'notas': filas,
    })

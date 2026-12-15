"""
Vistas del flujo de facturacion: pre-factura (vista previa de cuenta sin
efecto fiscal), factura (documento fiscal con IVA desglosado) y cuentas por
cobrar (abonos contra facturas con saldo pendiente).

Reutiliza la logica de descuento de inventario de api_views.py
(_load_preparation_structure / _compute_pedido_ingredient_needs) para no
duplicar el arbol de recetas/subrecetas, y VGPago (ya extendido con un FK
opcional a factura) para los abonos, asi el cuadre de caja diario en
reportes.py sigue funcionando sin cambios.
"""
import json
import logging
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.conf import settings
from django.contrib.auth import authenticate
from django.db import models, transaction
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from .api_views import (
    BILLABLE_ORDER_STATES,
    _aplicar_merma_a_necesidades,
    _compute_pedido_ingredient_needs,
    _compute_preparation_cost_map,
    _load_preparation_structure,
    _snapshot_costo_venta_detalles,
    _texto_merma,
)
from .auth_helpers import _auth_response, _is_admin_user, _is_cajera_user, _is_gerente_user, _is_owner_or_contador_user
from .cashea_saldos import con_abonos_cashea
from .delivery import texto_cargo
from .impresion_lpd import (
    codigo_cobro,
    imprimir_factura_caja,
    imprimir_nota_cobro,
    imprimir_nota_entrega_caja,
    imprimir_prefactura_caja,
)
from .models import (
    VGAbonoCashea,
    VGCliente,
    VGCorrelativoFiscal,
    VGDatosFiscalesEmisor,
    VGFactura,
    VGFacturaLinea,
    VGIngrediente,
    VGMetodoPago,
    VGMovimientoInventario,
    VGNotaEntrega,
    VGOrdenCobro,
    VGPago,
    VGPedido,
    VGPreFactura,
    VGPreFacturaLinea,
)
from .lotes_pos import ajustar_lote_por_anulacion, asignar_pago_a_lote, monto_bs_pago, validar_cambio_metodo_pago
from .reportes import cashea_por_cobrar_total
from .tasa_cambio import obtener_tasa_actual
from .cuenta_cliente import aviso_cuenta, cuenta_desactualizada, respuesta_cuenta_desactualizada
from .tasa_cuenta import minutos_restantes, prefactura_que_cubre, resolver_tasa_cuenta

logger = logging.getLogger(__name__)

# Margen para diferencias de precisión al convertir bolívares a dólares.
TOLERANCIA_REDONDEO_ABONO = Decimal('0.00001')
TOLERANCIA_CIERRE_ABONO = Decimal('0.01')


def _tasa_conversion_vigente(moneda, fecha_emision, tasa_cambio_referencia, tasa_pago_actual):
    """
    Tasa BCV que corresponde usar AHORA para convertir un pago en bolivares de
    una nota de entrega o factura — la misma logica para calcularla al mostrar
    el saldo pendiente (ver nota_entrega_detail_view/factura_detail_view) y al
    registrar de verdad el abono (ver nota_entrega_abono_view/
    factura_abono_view), para que lo que se le muestra a la cajera ANTES de
    cobrar sea exactamente lo que el sistema va a registrar.

    Si el documento es de HOY: se usa la tasa que se congelo al emitirlo (la
    que se le cotizo al cliente) — un pago del mismo dia no debe moverse ni un
    centimo aunque el cache de la tasa BCV se haya refrescado mientras tanto
    (ver TASA_TTL en tasa_cambio.py, se refresca solo varias veces al dia).

    Si el documento es de un dia anterior (fiado de verdad, no cobrado el
    mismo dia): se usa la tasa BCV de HOY a proposito, para que el negocio no
    pierda valor por la devaluacion del bolivar mientras la deuda sigue sin
    cobrarse — el excedente (o la diferencia) por el cambio de tasa se le
    cobra al cliente en ese momento.

    Devuelve None si el documento no es en bolivares, o si no hay ninguna tasa
    disponible en ningun lado (documento sin congelar y sin tasa BCV vigente).
    """
    if moneda != 'VES':
        return None
    tasa_actual = tasa_pago_actual.tasa if tasa_pago_actual else None
    es_de_hoy = timezone.localdate(fecha_emision) == timezone.localdate()
    if es_de_hoy:
        return tasa_cambio_referencia or tasa_actual
    return tasa_actual or tasa_cambio_referencia


# ---------------------------------------------------------------------------
# Helpers internos
# ---------------------------------------------------------------------------
def _porcentaje_iva_default():
    emisor = VGDatosFiscalesEmisor.objects.first()
    return emisor.porcentaje_iva_default if emisor else Decimal('16.00')


def _resolve_cliente(data):
    """
    Devuelve (cliente, error_message). Si viene cliente_id, debe existir ya.
    Si no, usa/crea uno por nombre (o "Consumidor Final" si no se indica
    ninguno), igual que pedido_create_view hace para pedidos rapidos.
    """
    cliente_id = data.get('cliente_id')
    if cliente_id not in [None, '']:
        try:
            return VGCliente.objects.get(pk=int(cliente_id)), None
        except (TypeError, ValueError, VGCliente.DoesNotExist):
            return None, 'El cliente indicado no existe.'

    nombre = str(data.get('cliente_nombre', '') or '').strip() or 'Consumidor Final'
    tipo_documento = str(data.get('cliente_tipo_documento', '') or '').strip().upper()
    numero_documento = str(data.get('cliente_numero_documento', '') or '').strip()
    if tipo_documento and tipo_documento not in {clave for clave, _ in VGCliente.TIPOS_DOCUMENTO}:
        return None, 'El tipo de documento del cliente no es valido.'

    cliente, created = VGCliente.objects.get_or_create(
        nombre__iexact=nombre,
        defaults={'nombre': nombre, 'tipo_documento': tipo_documento, 'numero_documento': numero_documento},
    )
    if not created and numero_documento and not cliente.numero_documento:
        cliente.tipo_documento = tipo_documento
        cliente.numero_documento = numero_documento
        cliente.save(update_fields=['tipo_documento', 'numero_documento'])
    return cliente, None


def _resolve_moneda(data):
    """
    Devuelve (moneda, error_message). La moneda de la cuenta no se elige
    aparte: se toma directo del método de pago seleccionado en Cobro
    (VGMetodoPago.moneda) — así una cuenta que se va a pagar con un método
    en bolívares se muestra/imprime solo en bolívares, y una en dólares solo
    en dólares, sin mezclar las dos. Si no viene metodo_pago_id (ej. una
    pre-factura generada sin tener aún el método decidido), queda en USD.
    """
    metodo_pago_id = data.get('metodo_pago_id')
    if metodo_pago_id in [None, '']:
        return 'USD', None
    try:
        metodo = VGMetodoPago.objects.get(pk=int(metodo_pago_id))
    except (TypeError, ValueError, VGMetodoPago.DoesNotExist):
        return None, 'El metodo de pago es invalido.'
    return metodo.moneda, None


def _pedidos_facturables_por_ids(pedido_ids):
    """
    Bloquea (select_for_update) y valida los pedidos: deben existir, estar
    en un estado facturable (ver BILLABLE_ORDER_STATES en api_views.py) y no
    tener ya una factura no anulada. Debe llamarse dentro de una
    transaction.atomic().
    Devuelve (pedidos, error_message).
    """
    pedidos = list(
        VGPedido.objects.select_for_update()
        .filter(pk__in=pedido_ids).order_by('pk')
        .prefetch_related(
            'detalles__producto__receta__ingrediente',
            'detalles__producto__receta__preparacion',
            'detalles__producto__receta_vinculada__receta__ingrediente',
            'detalles__producto__receta_vinculada__receta__preparacion',
            'detalles__producto__subreceta_vinculada__componentes__ingrediente',
            'detalles__producto__subreceta_vinculada__componentes__sub_preparacion',
            'detalles__adicionales__preparacion',
            'detalles__opciones__preparacion',
            'detalles__opciones__producto',
            'servicios',
        )
    )
    found_ids = {pedido.id for pedido in pedidos}
    missing_ids = sorted(set(pedido_ids) - found_ids)
    if missing_ids:
        return None, f'Los pedidos {missing_ids} no existen.'

    not_billable = sorted(pedido.id for pedido in pedidos if pedido.estado not in BILLABLE_ORDER_STATES)
    if not_billable:
        return None, f'Los pedidos {not_billable} ya no están listos para facturar (revisa su estado actual).'

    ya_facturados = sorted(
        pedido.id for pedido in pedidos if pedido.facturas.exclude(estado='anulada').exists()
    )
    if ya_facturados:
        return None, f'Los pedidos {ya_facturados} ya tienen una factura emitida.'

    return pedidos, None


def _lineas_data_desde_pedidos(pedidos, porcentaje_iva):
    lineas = []
    for pedido in pedidos:
        for detalle in pedido.detalles.all():
            peso_factor = (detalle.peso_gramos / Decimal('1000')) if detalle.peso_gramos else Decimal('1')
            lineas.append({
                'descripcion': detalle.producto.nombre,
                'producto_id': detalle.producto_id,
                'cantidad': Decimal(detalle.cantidad) * peso_factor,
                'precio_unitario': detalle.precio_unitario,
                'porcentaje_iva': porcentaje_iva,
            })
            for adicional in detalle.adicionales.all():
                lineas.append({
                    'descripcion': f'Adicional — {adicional.preparacion.nombre}',
                    'producto_id': None,
                    'cantidad': Decimal(adicional.cantidad),
                    'precio_unitario': adicional.precio_unitario,
                    'porcentaje_iva': porcentaje_iva,
                })
            for opcion in detalle.opciones.all():
                lineas.append({
                    'descripcion': f'{opcion.grupo_nombre}: {opcion.nombre}',
                    'producto_id': None,
                    'cantidad': Decimal('1'),
                    'precio_unitario': opcion.precio_unitario,
                    'porcentaje_iva': porcentaje_iva,
                })
        # El cargo de delivery no es un producto: va como su propia linea para que la cuenta del cliente
        # y la factura sumen lo mismo que el total del pedido (ver delivery.py).
        if pedido.cargo_delivery and pedido.cargo_delivery > 0:
            lineas.append({
                'descripcion': texto_cargo(pedido),
                'producto_id': None,
                'cantidad': Decimal('1'),
                'precio_unitario': pedido.cargo_delivery,
                'porcentaje_iva': porcentaje_iva,
            })
        # Los servicios adicionales tampoco son productos y no llevan IVA (ver servicios_adicionales.py).
        for servicio in pedido.servicios.all():
            lineas.append({
                'descripcion': servicio.nombre,
                'producto_id': None,
                'cantidad': Decimal(servicio.cantidad),
                'precio_unitario': servicio.precio_unitario,
                'porcentaje_iva': Decimal('0'),
            })
    return lineas


def _emitir_factura(pedidos, cliente, request_user, pre_factura=None, porcentaje_iva=None, moneda='USD', usar_tasa_actual=False):
    """
    Crea la VGFactura + lineas + VGOrdenCobro a partir de pedidos ya
    validados y bloqueados (ver _pedidos_facturables_por_ids). Descuenta
    inventario y marca los pedidos como 'pagado' (operativamente cerrados),
    igual que pedidos_cobro_view — la diferencia es que aqui NO se crea un
    VGPago de una vez: el cobro real queda pendiente como una VGOrdenCobro
    hasta que se registren los abonos. Debe llamarse dentro de la misma
    transaction.atomic() que bloqueo los pedidos.
    """
    if porcentaje_iva is None:
        porcentaje_iva = _porcentaje_iva_default()

    numero_factura = VGCorrelativoFiscal.siguiente('FACTURA')
    numero_control = VGCorrelativoFiscal.siguiente('CONTROL')
    # Misma tasa que se le dijo al cliente en la pre-factura mientras siga vigente (ver tasa_cuenta.py).
    tasa_emision = resolver_tasa_cuenta([pedido.id for pedido in pedidos], usar_tasa_actual, prefactura=pre_factura)['tasa']

    factura = VGFactura.objects.create(
        numero_factura=numero_factura,
        numero_control=numero_control,
        cliente=cliente,
        pre_factura=pre_factura,
        moneda=moneda,
        tasa_cambio_referencia=tasa_emision,
        creado_por=request_user,
        actualizado_por=request_user,
    )
    factura.pedidos.set(pedidos)

    for linea_data in _lineas_data_desde_pedidos(pedidos, porcentaje_iva):
        linea = VGFacturaLinea(
            factura=factura,
            descripcion=linea_data['descripcion'],
            producto_id=linea_data['producto_id'],
            cantidad=linea_data['cantidad'],
            precio_unitario=linea_data['precio_unitario'],
            porcentaje_iva=linea_data['porcentaje_iva'],
        )
        linea.calcular_montos()
        linea.save()

    factura.recalcular_totales()
    factura.saldo_pendiente = factura.total
    factura.save(update_fields=['subtotal', 'total_iva', 'total', 'saldo_pendiente'])

    VGOrdenCobro.objects.create(
        factura=factura,
        monto_total=factura.total,
        saldo_pendiente=factura.total,
        estado='pendiente',
        responsable=request_user,
        creado_por=request_user,
        actualizado_por=request_user,
    )

    components_by_preparation, yields_by_preparation = _load_preparation_structure()
    ingredient_costs = dict(VGIngrediente.objects.values_list('id', 'costo_unitario'))
    preparation_cost_map = _compute_preparation_cost_map(components_by_preparation, ingredient_costs, yields_by_preparation)
    unit_cost_cache = {}

    for pedido in pedidos:
        pedido.estado = 'pagado'
        pedido.actualizado_por = request_user
        pedido.save(update_fields=['estado', 'actualizado_por', 'fecha_actualizacion'])

        _snapshot_costo_venta_detalles(pedido, ingredient_costs, preparation_cost_map, unit_cost_cache)

        needs = _compute_pedido_ingredient_needs(pedido, components_by_preparation, yields_by_preparation)
        needs, merma_por_ingrediente = _aplicar_merma_a_necesidades(needs)
        if needs:
            ingredients_by_id = {
                ingredient.id: ingredient
                for ingredient in VGIngrediente.objects.select_for_update().filter(id__in=needs.keys())
            }
            for ingrediente_id, cantidad in needs.items():
                ingredient = ingredients_by_id.get(ingrediente_id)
                if ingredient is None or cantidad <= 0:
                    continue
                ingredient.stock_actual = ingredient.stock_actual - cantidad
                ingredient.save(update_fields=['stock_actual'])
                VGMovimientoInventario.objects.create(
                    ingrediente=ingredient,
                    tipo_movimiento='salida',
                    cantidad=cantidad,
                    motivo=(
                        f'Venta — Factura #{factura.numero_factura} (Pedido #{pedido.id})'
                        f'{_texto_merma(merma_por_ingrediente.get(ingrediente_id), ingredient.unidad_medida)}'
                    ),
                    id_referencia=pedido.id,
                    creado_por=request_user,
                )

    return factura


# ---------------------------------------------------------------------------
# Serializadores
# ---------------------------------------------------------------------------
def _serialize_cliente(cliente):
    if cliente is None:
        return None
    return {
        'id': cliente.id,
        'nombre': cliente.nombre,
        'apellido': cliente.apellido,
        'nombre_completo': cliente.nombre_completo,
        'tipo_documento': cliente.tipo_documento,
        'numero_documento': cliente.numero_documento,
        'direccion_fiscal': cliente.direccion_fiscal,
    }


def _serialize_linea(linea):
    return {
        'id': linea.id,
        'descripcion': linea.descripcion,
        'producto_id': linea.producto_id,
        'cantidad': str(linea.cantidad),
        'precio_unitario': str(linea.precio_unitario),
        'porcentaje_iva': str(linea.porcentaje_iva),
        'base_imponible': str(linea.base_imponible),
        'monto_iva': str(linea.monto_iva),
        'subtotal': str(linea.subtotal),
    }


def _serialize_prefactura(prefactura):
    return {
        'id': prefactura.id,
        'numero': prefactura.numero,
        'codigo': f'PF-{prefactura.numero:06d}',
        'cliente': _serialize_cliente(prefactura.cliente),
        'pedidos': [pedido.id for pedido in prefactura.pedidos.all()],
        'fecha_emision': prefactura.fecha_emision.isoformat(),
        'subtotal': str(prefactura.subtotal),
        'total_iva': str(prefactura.total_iva),
        'total': str(prefactura.total),
        'moneda': prefactura.moneda,
        'tasa_cambio_referencia': str(prefactura.tasa_cambio_referencia) if prefactura.tasa_cambio_referencia is not None else None,
        'tasa_minutos_restantes': minutos_restantes(prefactura) if prefactura.tasa_cambio_referencia is not None else 0,
        'estado': prefactura.estado,
        'notas': prefactura.notas,
        'lineas': [_serialize_linea(linea) for linea in prefactura.lineas.all()],
    }


def _serialize_pago(pago):
    monto_bs = monto_bs_pago(pago) if pago.metodo_pago.moneda == 'VES' else None
    return {
        'id': pago.id,
        'monto': str(pago.monto),
        'monto_bs': str(monto_bs) if monto_bs is not None else None,
        'metodo_pago': pago.metodo_pago.nombre,
        'metodo_pago_id': pago.metodo_pago_id,
        # Moneda del metodo CON EL QUE SE HIZO ESTE PAGO — no necesariamente la
        # misma que nota.moneda/factura.moneda si distintos abonos de un mismo
        # documento se hicieron con cuentas de distinta moneda (ver
        # cambia_metodo en nota_entrega_abono_view). El frontend debe usar
        # esto (junto con tasa_cambio_referencia, de abajo) para mostrar CADA
        # pago en su propia moneda, no en la del documento.
        'moneda': pago.metodo_pago.moneda,
        'referencia': pago.referencia,
        'fecha_pago': pago.fecha_pago.isoformat(),
        'tasa_cambio_referencia': str(pago.tasa_cambio_referencia) if pago.tasa_cambio_referencia is not None else None,
        'creado_por': (pago.creado_por.get_full_name() or pago.creado_por.username) if pago.creado_por else '',
        'numero_cobro': pago.numero_cobro,
        'codigo_cobro': codigo_cobro(pago.numero_cobro),
        'saldo_posterior': str(pago.saldo_posterior) if pago.saldo_posterior is not None else None,
        'es_cashea': pago.metodo_pago.es_cashea,
        'nota_correccion': pago.nota_correccion,
        # Solo un cobro con la cuenta Cashea: None = Cashea aún no lo ha pagado.
        'liquidacion_cashea': (
            pago.liquidacion_cashea.codigo if pago.liquidacion_cashea_id else None
        ) if pago.metodo_pago.es_cashea else None,
    }


def _pago_inicial_de_cashea(pagos, pago_cashea):
    return next((pago for pago in pagos if pago.pk == pago_cashea.inicial_cashea_id), None)


def pagos_vigentes_nota_bloqueados(nota):
    return list(
        nota.pagos.filter(estado='completado')
        .select_related('metodo_pago', 'liquidacion_cashea')
        .select_for_update(of=('self',)).order_by('pk')
    )


def anular_pago_nota(pago, usuario, autorizador, nota_credito=None):
    cuando = timezone.localtime().strftime('%d/%m/%Y %H:%M')
    anotacion = f'Anulado por {usuario.username} el {cuando}, con autorización de {autorizador.username}.'
    pago.estado = 'anulado'
    pago.nota_correccion = f'{pago.nota_correccion}\n{anotacion}'.strip()
    pago.anulado_por_nota_credito = nota_credito
    pago.save(update_fields=['estado', 'nota_correccion', 'anulado_por_nota_credito'])
    ajustar_lote_por_anulacion(pago, usuario)


def _serialize_factura(factura, incluir_detalle=True):
    data = {
        'id': factura.id,
        'numero_factura': factura.numero_factura,
        'numero_control': factura.numero_control,
        'codigo': f'{factura.numero_factura:08d}',
        'cliente': _serialize_cliente(factura.cliente),
        'pedidos': [pedido.id for pedido in factura.pedidos.all()],
        'fecha_emision': factura.fecha_emision.isoformat(),
        'subtotal': str(factura.subtotal),
        'total_iva': str(factura.total_iva),
        'descuento': str(factura.descuento),
        'total': str(factura.total),
        'saldo_pendiente': str(factura.saldo_pendiente),
        'moneda': factura.moneda,
        'tasa_cambio_referencia': str(factura.tasa_cambio_referencia) if factura.tasa_cambio_referencia is not None else None,
        'estado': factura.estado,
        'motivo_anulacion': factura.motivo_anulacion,
        'notas': factura.notas,
    }
    if incluir_detalle:
        data['lineas'] = [_serialize_linea(linea) for linea in factura.lineas.all()]
        data['pagos'] = [
            _serialize_pago(pago) for pago in factura.pagos.filter(estado='completado').order_by('fecha_pago')
        ]
    return data


def _serialize_orden_cobro(orden):
    return {
        'id': orden.id,
        'factura': _serialize_factura(orden.factura, incluir_detalle=False),
        'monto_total': str(orden.monto_total),
        'saldo_pendiente': str(orden.saldo_pendiente),
        'estado': orden.estado,
        'fecha_limite': orden.fecha_limite.isoformat() if orden.fecha_limite else None,
        'responsable': (orden.responsable.get_full_name() or orden.responsable.username) if orden.responsable else '',
        'notas': orden.notas,
        'fecha_creacion': orden.fecha_creacion.isoformat(),
    }


def _serialize_datos_fiscales(emisor):
    if emisor is None:
        return None
    return {
        'rif': emisor.rif,
        'razon_social': emisor.razon_social,
        'nombre_comercial': emisor.nombre_comercial,
        'domicilio_fiscal': emisor.domicilio_fiscal,
        'telefono': emisor.telefono,
        'porcentaje_iva_default': str(emisor.porcentaje_iva_default),
    }


# ---------------------------------------------------------------------------
# Clientes (busqueda liviana para el formulario de facturacion)
# ---------------------------------------------------------------------------
def clientes_buscar_view(request):
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not request.user.is_authenticated:
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion.'}, status=401)

    query = str(request.GET.get('q', '') or '').strip()
    clientes = VGCliente.objects.all().order_by('nombre')
    if query:
        clientes = clientes.filter(
            models.Q(nombre__icontains=query)
            | models.Q(apellido__icontains=query)
            | models.Q(numero_documento__icontains=query)
        )

    return _auth_response({'ok': True, 'clientes': [_serialize_cliente(cliente) for cliente in clientes[:20]]})


# ---------------------------------------------------------------------------
# Datos fiscales del emisor (una sola fila, la configura el administrador)
# ---------------------------------------------------------------------------
@csrf_exempt
def datos_fiscales_view(request):
    if request.method not in ['GET', 'POST']:
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_owner_or_contador_user(request.user):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para ver los datos fiscales.'}, status=401)

    emisor = VGDatosFiscalesEmisor.objects.first()

    if request.method == 'GET':
        return _auth_response({'ok': True, 'datos_fiscales': _serialize_datos_fiscales(emisor)})

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    rif = str(data.get('rif', '') or '').strip()
    razon_social = str(data.get('razon_social', '') or '').strip()
    if not rif or not razon_social:
        return _auth_response({'ok': False, 'message': 'El RIF y la razon social son obligatorios.'}, status=400)

    try:
        porcentaje_iva_default = Decimal(str(data.get('porcentaje_iva_default', '16.00')))
    except InvalidOperation:
        return _auth_response({'ok': False, 'message': 'El porcentaje de IVA no es valido.'}, status=400)

    valores = {
        'rif': rif,
        'razon_social': razon_social,
        'nombre_comercial': str(data.get('nombre_comercial', '') or '').strip(),
        'domicilio_fiscal': str(data.get('domicilio_fiscal', '') or '').strip(),
        'telefono': str(data.get('telefono', '') or '').strip(),
        'porcentaje_iva_default': porcentaje_iva_default,
    }

    if emisor is None:
        emisor = VGDatosFiscalesEmisor.objects.create(**valores)
    else:
        for campo, valor in valores.items():
            setattr(emisor, campo, valor)
        emisor.save()

    return _auth_response({
        'ok': True,
        'message': 'Datos fiscales guardados correctamente.',
        'datos_fiscales': _serialize_datos_fiscales(emisor),
    })


# ---------------------------------------------------------------------------
# Pre-facturas
# ---------------------------------------------------------------------------
@csrf_exempt
def prefacturas_view(request):
    if request.method not in ['GET', 'POST']:
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para gestionar pre-facturas.'}, status=401)

    if request.method == 'GET':
        prefacturas = (
            VGPreFactura.objects.filter(estado='vigente')
            .select_related('cliente')
            .prefetch_related('lineas', 'pedidos')
            .order_by('-fecha_emision')
        )
        return _auth_response({'ok': True, 'prefacturas': [_serialize_prefactura(p) for p in prefacturas]})

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    raw_ids = data.get('pedido_ids')
    if not isinstance(raw_ids, list) or len(raw_ids) == 0:
        return _auth_response({'ok': False, 'message': 'Debes seleccionar al menos un pedido.'}, status=400)
    try:
        pedido_ids = sorted({int(raw_id) for raw_id in raw_ids})
    except (TypeError, ValueError):
        return _auth_response({'ok': False, 'message': 'Hay un pedido invalido en la seleccion.'}, status=400)

    # La pre-factura es solo la cuenta que se le muestra al cliente: no lleva
    # datos de cliente (se ignoran si el frontend los manda).
    cliente = None

    moneda, error = _resolve_moneda(data)
    if error:
        return _auth_response({'ok': False, 'message': error}, status=400)

    with transaction.atomic():
        pedidos, error = _pedidos_facturables_por_ids(pedido_ids)
        if error:
            return _auth_response({'ok': False, 'message': error}, status=409)

        porcentaje_iva = _porcentaje_iva_default()
        numero = VGCorrelativoFiscal.siguiente('PREFACTURA')
        # Generar la cuenta otra vez (doble clic, reimpresion) NO cambia lo que se le dijo al cliente: si ya hay
        # una pre-factura vigente de estos pedidos con la tasa dentro de la ventana, se hereda su tasa y su hora
        # de congelado. Solo 'renovar_tasa' congela la tasa de hoy y reinicia la ventana (ver tasa_cuenta.py).
        renovar_tasa = bool(data.get('renovar_tasa'))
        previa = None if renovar_tasa else prefactura_que_cubre(pedido_ids)
        if previa is not None:
            tasa_cuenta, tasa_fijada_en = previa.tasa_cambio_referencia, (previa.tasa_fijada_en or previa.fecha_emision)
        else:
            tasa_actual = obtener_tasa_actual()
            tasa_cuenta, tasa_fijada_en = (tasa_actual.tasa if tasa_actual else None), timezone.now()
        prefactura = VGPreFactura.objects.create(
            numero=numero,
            cliente=cliente,
            moneda=moneda,
            tasa_cambio_referencia=tasa_cuenta,
            tasa_fijada_en=tasa_fijada_en,
            notas=str(data.get('notas', '') or '').strip(),
            creado_por=request.user,
            actualizado_por=request.user,
        )
        prefactura.pedidos.set(pedidos)

        for linea_data in _lineas_data_desde_pedidos(pedidos, porcentaje_iva):
            linea = VGPreFacturaLinea(
                prefactura=prefactura,
                descripcion=linea_data['descripcion'],
                producto_id=linea_data['producto_id'],
                cantidad=linea_data['cantidad'],
                precio_unitario=linea_data['precio_unitario'],
                porcentaje_iva=linea_data['porcentaje_iva'],
            )
            linea.calcular_montos()
            linea.save()

        prefactura.recalcular_totales()
        prefactura.save(update_fields=['subtotal', 'total_iva', 'total'])

    try:
        imprimir_prefactura_caja(prefactura)
    except Exception:
        logger.exception('Fallo al imprimir la pre-factura %s', prefactura.numero)

    return _auth_response({
        'ok': True,
        'message': 'Pre-factura generada correctamente.',
        'prefactura': _serialize_prefactura(prefactura),
        'tasa_reutilizada': previa is not None,
    }, status=201)


@csrf_exempt
def prefactura_convertir_view(request, prefactura_id):
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para emitir facturas.'}, status=401)

    try:
        cuerpo = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        cuerpo = {}
    usar_tasa_actual = bool(cuerpo.get('usar_tasa_actual'))

    with transaction.atomic():
        try:
            # No select_related('cliente') aqui: cliente es nullable (SET_NULL) y
            # PostgreSQL no permite FOR UPDATE sobre el lado nulable de un outer
            # join. Se accede a prefactura.cliente despues, con una query aparte.
            prefactura = VGPreFactura.objects.select_for_update().get(pk=prefactura_id)
        except VGPreFactura.DoesNotExist:
            return _auth_response({'ok': False, 'message': 'La pre-factura no existe.'}, status=404)

        if prefactura.estado != 'vigente':
            return _auth_response({'ok': False, 'message': 'Esta pre-factura ya no esta vigente.'}, status=409)

        pedido_ids = sorted(prefactura.pedidos.values_list('id', flat=True))
        if not pedido_ids:
            return _auth_response({'ok': False, 'message': 'La pre-factura no tiene pedidos asociados.'}, status=409)

        pedidos, error = _pedidos_facturables_por_ids(pedido_ids)
        if error:
            return _auth_response({'ok': False, 'message': error}, status=409)

        # La factura se arma con lo que suman los pedidos hoy; si ya no coincide con la cuenta que el cliente
        # tiene, se pide confirmacion antes de emitir un documento fiscal por otro monto.
        aviso = aviso_cuenta(prefactura, pedido_ids, pedidos)
        if aviso and (aviso['requiere_regenerar'] or not cuerpo.get('confirmar_monto_cuenta')):
            return _auth_response(respuesta_cuenta_desactualizada(aviso, documento='la factura'), status=409)

        primera_linea = prefactura.lineas.first()
        porcentaje_iva = primera_linea.porcentaje_iva if primera_linea else None
        cliente = prefactura.cliente
        if cliente is None:
            cliente, error = _resolve_cliente({})
            if error:
                return _auth_response({'ok': False, 'message': error}, status=400)

        factura = _emitir_factura(
            pedidos, cliente, request.user, pre_factura=prefactura, porcentaje_iva=porcentaje_iva,
            moneda=prefactura.moneda, usar_tasa_actual=usar_tasa_actual,
        )

        prefactura.estado = 'convertida'
        prefactura.actualizado_por = request.user
        prefactura.save(update_fields=['estado', 'actualizado_por', 'fecha_actualizacion'])

    try:
        imprimir_factura_caja(factura)
    except Exception:
        logger.exception('Fallo al imprimir la factura %s', factura.numero_factura)

    return _auth_response({
        'ok': True,
        'message': 'Factura emitida correctamente.',
        'factura': _serialize_factura(factura),
    }, status=201)


@csrf_exempt
def prefactura_anular_view(request, prefactura_id):
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para anular pre-facturas.'}, status=401)

    try:
        prefactura = VGPreFactura.objects.get(pk=prefactura_id)
    except VGPreFactura.DoesNotExist:
        return _auth_response({'ok': False, 'message': 'La pre-factura no existe.'}, status=404)

    if prefactura.estado != 'vigente':
        return _auth_response({'ok': False, 'message': 'Esta pre-factura ya no esta vigente.'}, status=409)

    prefactura.estado = 'anulada'
    prefactura.actualizado_por = request.user
    prefactura.save(update_fields=['estado', 'actualizado_por', 'fecha_actualizacion'])

    return _auth_response({'ok': True, 'message': 'Pre-factura anulada correctamente.'})


# ---------------------------------------------------------------------------
# Facturas
# ---------------------------------------------------------------------------
@csrf_exempt
def facturas_view(request):
    if request.method not in ['GET', 'POST']:
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para gestionar facturas.'}, status=401)

    if request.method == 'GET':
        estado = str(request.GET.get('estado', '') or '').strip().lower()
        desde_raw = request.GET.get('desde')
        hasta_raw = request.GET.get('hasta')
        try:
            desde = date.fromisoformat(desde_raw) if desde_raw else None
            hasta = date.fromisoformat(hasta_raw) if hasta_raw else None
        except ValueError:
            return _auth_response({'ok': False, 'message': 'Las fechas no son validas.'}, status=400)
        if desde and hasta and desde > hasta:
            return _auth_response({'ok': False, 'message': '"Desde" no puede ser posterior a "Hasta".'}, status=400)

        facturas = (
            VGFactura.objects.select_related('cliente')
            .prefetch_related('lineas', 'pedidos')
            .order_by('-fecha_emision')
        )
        if estado:
            facturas = facturas.filter(estado=estado)
        if desde:
            facturas = facturas.filter(fecha_emision__date__gte=desde)
        if hasta:
            facturas = facturas.filter(fecha_emision__date__lte=hasta)
        return _auth_response({
            'ok': True,
            'facturas': [_serialize_factura(factura, incluir_detalle=False) for factura in facturas[:200]],
        })

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    raw_ids = data.get('pedido_ids')
    if not isinstance(raw_ids, list) or len(raw_ids) == 0:
        return _auth_response({'ok': False, 'message': 'Debes seleccionar al menos un pedido.'}, status=400)
    try:
        pedido_ids = sorted({int(raw_id) for raw_id in raw_ids})
    except (TypeError, ValueError):
        return _auth_response({'ok': False, 'message': 'Hay un pedido invalido en la seleccion.'}, status=400)

    cliente, error = _resolve_cliente(data)
    if error:
        return _auth_response({'ok': False, 'message': error}, status=400)

    moneda, error = _resolve_moneda(data)
    if error:
        return _auth_response({'ok': False, 'message': error}, status=400)

    with transaction.atomic():
        pedidos, error = _pedidos_facturables_por_ids(pedido_ids)
        if error:
            return _auth_response({'ok': False, 'message': error}, status=409)

        aviso = cuenta_desactualizada(pedido_ids, pedidos)
        if aviso is not None and aviso['requiere_regenerar']:
            return _auth_response(respuesta_cuenta_desactualizada(aviso, documento='la factura'), status=409)
        factura = _emitir_factura(pedidos, cliente, request.user, moneda=moneda, usar_tasa_actual=bool(data.get('usar_tasa_actual')))

    try:
        imprimir_factura_caja(factura)
    except Exception:
        logger.exception('Fallo al imprimir la factura %s', factura.numero_factura)

    return _auth_response({
        'ok': True,
        'message': 'Factura emitida correctamente.',
        'factura': _serialize_factura(factura),
    }, status=201)


def factura_detail_view(request, factura_id):
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para ver esta factura.'}, status=401)

    try:
        factura = (
            VGFactura.objects.select_related('cliente')
            .prefetch_related('lineas', 'pedidos', 'pagos__metodo_pago', 'pagos__creado_por')
            .get(pk=factura_id)
        )
    except VGFactura.DoesNotExist:
        return _auth_response({'ok': False, 'message': 'La factura no existe.'}, status=404)

    return _auth_response({'ok': True, 'factura': _serialize_factura(factura)})


@csrf_exempt
def factura_abono_view(request, factura_id):
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para registrar cobros.'}, status=401)

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    try:
        monto_input = Decimal(str(data.get('monto', '')))
    except InvalidOperation:
        return _auth_response({'ok': False, 'message': 'El monto no es valido.'}, status=400)
    if monto_input <= 0:
        return _auth_response({'ok': False, 'message': 'El monto debe ser mayor a cero.'}, status=400)

    try:
        metodo_pago = VGMetodoPago.objects.get(pk=int(data.get('metodo_pago_id')), activo=True)
    except (TypeError, ValueError, VGMetodoPago.DoesNotExist):
        return _auth_response({'ok': False, 'message': 'El metodo de pago es invalido.'}, status=400)

    # Igual que en pedidos_cobro_view/nota_entrega_abono_view: obligatorio para
    # cualquier metodo que no sea efectivo.
    referencia_usuario = str(data.get('referencia', '') or '').strip()
    if not referencia_usuario and not metodo_pago.es_efectivo:
        return _auth_response({
            'ok': False,
            'message': f'Indica el número de referencia del pago por {metodo_pago.nombre}.',
        }, status=400)

    with transaction.atomic():
        try:
            factura = VGFactura.objects.select_for_update().select_related('cliente').get(pk=factura_id)
        except VGFactura.DoesNotExist:
            return _auth_response({'ok': False, 'message': 'La factura no existe.'}, status=404)

        if factura.estado in ('pagada', 'anulada'):
            return _auth_response({'ok': False, 'message': 'Esta factura ya no admite cobros.'}, status=409)

        tasa_pago_actual = obtener_tasa_actual()

        # monto_input viene en la moneda de la factura (lo que el cajero ve en
        # pantalla y le cobra al cliente) — VGPago.monto y saldo_pendiente
        # siempre se guardan en USD (ver VGMetodoPago.moneda), asi que si la
        # factura es en bolivares hay que convertir a USD antes de comparar o
        # descontar. Ver _tasa_conversion_vigente: si el pago es del mismo dia
        # en que se emitio la factura se usa la tasa que se le cotizo al
        # cliente entonces (no debe moverse ni un centimo aunque el cache de
        # la tasa BCV se haya refrescado mientras tanto — reportado 2026-09);
        # si es fiado de un dia anterior se usa la tasa de HOY a proposito,
        # para no perder valor por la devaluacion del bolivar.
        tasa_conversion = _tasa_conversion_vigente(
            factura.moneda, factura.fecha_emision, factura.tasa_cambio_referencia, tasa_pago_actual,
        )
        if factura.moneda == 'VES':
            if not tasa_conversion or tasa_conversion <= 0:
                return _auth_response({
                    'ok': False,
                    'message': 'No hay tasa de cambio disponible para convertir el monto a dolares.',
                }, status=400)
            monto = (monto_input / tasa_conversion).quantize(Decimal('0.000001'))
        else:
            monto = monto_input.quantize(Decimal('0.000001'))

        if monto > factura.saldo_pendiente + TOLERANCIA_REDONDEO_ABONO:
            saldo_en_moneda_factura = (
                factura.saldo_pendiente * tasa_conversion if tasa_conversion else factura.saldo_pendiente
            )
            unidad = 'Bs' if factura.moneda == 'VES' else '$'
            return _auth_response({
                'ok': False,
                'message': f'El monto excede el saldo pendiente ({unidad} {saldo_en_moneda_factura:.2f}).',
            }, status=400)

        referencia = referencia_usuario or f'ABONO-{timezone.now().strftime("%Y%m%d%H%M%S")}-{factura.id}'

        pago = VGPago.objects.create(
            factura=factura,
            monto=monto,
            metodo_pago=metodo_pago,
            referencia=referencia,
            estado='completado',
            # Ver el comentario equivalente en nota_entrega_abono_view: la tasa
            # que de verdad se uso para convertir este pago, no siempre la de hoy.
            tasa_cambio_referencia=(
                tasa_conversion if factura.moneda == 'VES'
                else (tasa_pago_actual.tasa if tasa_pago_actual else None)
            ),
            creado_por=request.user,
        )
        # Metodo de punto de venta: el cobro entra al lote POS abierto del metodo.
        asignar_pago_a_lote(pago, request.user)

        # Se redondea a 6 decimales (mismos que VGPago.monto), no a 2 — con 2
        # decimales, un abono exacto por Bs dejaba un residuo de varios
        # bolivares frente a lo que el cliente de verdad pago al reconvertir
        # el saldo para mostrarlo (reportado 2026-09; ver el comentario en
        # VGFactura.total/saldo_pendiente sobre por que esos campos ahora
        # tienen 6 decimales). Nunca se deja negativo.
        saldo_restante = max(
            (factura.saldo_pendiente - monto).quantize(Decimal('0.000001')),
            Decimal('0'),
        )
        factura.saldo_pendiente = (
            Decimal('0') if saldo_restante <= TOLERANCIA_CIERRE_ABONO else saldo_restante
        )
        factura.estado = 'pagada' if factura.saldo_pendiente <= 0 else 'abonada_parcial'
        factura.actualizado_por = request.user
        factura.save(update_fields=['saldo_pendiente', 'estado', 'actualizado_por', 'fecha_actualizacion'])

        orden = getattr(factura, 'orden_cobro', None)
        if orden is not None:
            orden.saldo_pendiente = factura.saldo_pendiente
            orden.estado = 'saldada' if factura.saldo_pendiente <= 0 else 'parcial'
            orden.actualizado_por = request.user
            orden.save(update_fields=['saldo_pendiente', 'estado', 'actualizado_por', 'fecha_actualizacion'])

    return _auth_response({
        'ok': True,
        'message': 'Abono registrado correctamente.',
        'factura': _serialize_factura(factura),
        'pago': _serialize_pago(pago),
    }, status=201)


@csrf_exempt
def factura_reimprimir_view(request, factura_id):
    """
    Reenvia una factura ya emitida a la impresora de caja — para cuando el
    ticket original se traspapelo, no salio bien, o el cliente pide otra
    copia mas tarde el mismo dia. No cambia nada del estado de la factura
    (saldo, pagos, numeracion fiscal): solo repite el trabajo de impresion
    con los datos que ya estan guardados, marcado como reimpresion.
    """
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para reimprimir facturas.'}, status=401)

    try:
        factura = (
            VGFactura.objects.select_related('cliente')
            .prefetch_related('lineas')
            .get(pk=factura_id)
        )
    except VGFactura.DoesNotExist:
        return _auth_response({'ok': False, 'message': 'La factura no existe.'}, status=404)

    exito, motivo = imprimir_factura_caja(factura, es_reimpresion=True)
    if not exito:
        return _auth_response({
            'ok': False,
            'message': motivo or 'No se pudo reimprimir la factura.',
        }, status=502)

    return _auth_response({
        'ok': True,
        'message': f'Factura {factura.numero_factura:08d} reenviada a la impresora.',
    })


@csrf_exempt
def factura_anular_view(request, factura_id):
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Solo un administrador puede anular facturas.'}, status=401)

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    motivo = str(data.get('motivo', '') or '').strip()
    if not motivo:
        return _auth_response({'ok': False, 'message': 'Debes indicar el motivo de la anulacion.'}, status=400)

    with transaction.atomic():
        try:
            factura = VGFactura.objects.select_for_update().get(pk=factura_id)
        except VGFactura.DoesNotExist:
            return _auth_response({'ok': False, 'message': 'La factura no existe.'}, status=404)

        if factura.estado == 'anulada':
            return _auth_response({'ok': False, 'message': 'Esta factura ya esta anulada.'}, status=409)

        if factura.saldo_pendiente != factura.total:
            return _auth_response({
                'ok': False,
                'message': 'No se puede anular una factura con abonos ya registrados.',
            }, status=409)

        factura.estado = 'anulada'
        factura.motivo_anulacion = motivo
        factura.actualizado_por = request.user
        factura.save(update_fields=['estado', 'motivo_anulacion', 'actualizado_por', 'fecha_actualizacion'])

        orden = getattr(factura, 'orden_cobro', None)
        if orden is not None:
            orden.estado = 'anulada'
            orden.actualizado_por = request.user
            orden.save(update_fields=['estado', 'actualizado_por', 'fecha_actualizacion'])

    return _auth_response({
        'ok': True,
        'message': 'Factura anulada correctamente.',
        'factura': _serialize_factura(factura),
    })


# ---------------------------------------------------------------------------
# Cuentas por cobrar
# ---------------------------------------------------------------------------
def cuentas_por_cobrar_view(request):
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para ver cuentas por cobrar.'}, status=401)

    ordenes = (
        VGOrdenCobro.objects.filter(estado__in=['pendiente', 'parcial'])
        .select_related('factura__cliente', 'responsable')
        .order_by('fecha_creacion')
    )
    cashea = cashea_por_cobrar_total()
    return _auth_response({
        'ok': True,
        'ordenes_cobro': [_serialize_orden_cobro(orden) for orden in ordenes],
        # Notas de entrega a las que no se les ha cobrado nada (las abonadas ya tienen un pago en curso): es lo que
        # cuenta la alerta de la tarjeta "Cuentas por cobrar" de Contabilidad, junto con las ordenes en 'pendiente'.
        # Solo el conteo: la lista completa de notas es pesada y no hace falta para la alerta.
        'notas_entrega_pendientes': VGNotaEntrega.objects.filter(estado='pendiente_pago').count(),
        # Lo que Cashea aún no ha pagado: no es una deuda de un cliente, pero sí dinero por cobrar.
        'cashea_por_cobrar': {'total_usd': str(cashea['total_usd']), 'cantidad': cashea['cantidad']},
    })


# ---------------------------------------------------------------------------
# Notas de entrega — recibo de venta sin efecto fiscal (ver VGNotaEntrega).
# Se generan desde pedidos_cobro_view (api_views.py) al cobrar directo; aca
# solo viven la consulta del historial y la reimpresion.
# ---------------------------------------------------------------------------
def _serialize_nota_entrega(nota, incluir_detalle=True, tasa_pago_actual=None):
    es_de_hoy = timezone.localdate(nota.fecha_emision) == timezone.localdate()
    data = {
        'id': nota.id,
        'codigo': nota.codigo,
        'fecha_emision': nota.fecha_emision.isoformat(),
        'es_de_hoy': es_de_hoy,
        'total': str(nota.total),
        'saldo_pendiente': str(nota.saldo_pendiente),
        'estado': nota.estado,
        'moneda': nota.moneda,
        'tasa_cambio_referencia': str(nota.tasa_cambio_referencia) if nota.tasa_cambio_referencia is not None else None,
        'metodo_pago': nota.metodo_pago.nombre,
        'metodo_pago_id': nota.metodo_pago_id,
        'referencia': nota.referencia,
        'cliente': _serialize_cliente(nota.cliente),
        'descuento_monto': str(nota.descuento_monto),
        'descuento_motivo': nota.descuento_motivo,
        'motivo_anulacion': nota.motivo_anulacion,
        'creado_por': (nota.creado_por.get_full_name() or nota.creado_por.username) if nota.creado_por else '',
        'pedidos': [pedido.id for pedido in nota.pedidos.all()],
        # Lo que se cobro de delivery en esta nota (ya esta dentro de `total`), para mostrarlo como linea aparte.
        'cargo_delivery': str(sum((pedido.cargo_delivery for pedido in nota.pedidos.all()), Decimal('0'))),
        # Servicios adicionales de esta nota (ya estan dentro de `total`), una fila por servicio.
        'servicios': [
            {'nombre': s.nombre, 'cantidad': s.cantidad, 'precio_unitario': str(s.precio_unitario), 'subtotal': str(s.subtotal)}
            for pedido in nota.pedidos.all() for s in pedido.servicios.all()
        ],
        'cargo_servicios': str(sum((pedido.cargo_servicios for pedido in nota.pedidos.all()), Decimal('0'))),
        'zona_delivery': ', '.join(sorted({
            pedido.zona_delivery_nombre for pedido in nota.pedidos.all()
            if pedido.cargo_delivery > 0 and pedido.zona_delivery_nombre
        })),
    }
    if nota.estado != 'pagada':
        # Tasa que se usaria AHORA MISMO si se le registrara un abono a esta
        # nota (ver _tasa_conversion_vigente) — para fiado de dias anteriores
        # es la tasa BCV de hoy, distinta a la congelada al emitir. Se manda
        # aparte de tasa_cambio_referencia para que la cajera vea, ANTES de
        # cobrar, cuanto es el saldo pendiente a valor de hoy (con la
        # diferencia por la devaluacion ya calculada) en vez de enterarse
        # despues de que el abono no le cuadro. En una nota de hoy da lo
        # mismo que tasa_cambio_referencia (es la misma tasa).
        # Siempre se calcula como si se fuera a cobrar en bolívares (aunque la
        # nota sea en USD): la cajera elige el método al cobrar.
        tasa_vigente = _tasa_conversion_vigente(
            'VES', nota.fecha_emision, nota.tasa_cambio_referencia, tasa_pago_actual,
        )
        data['tasa_cobro_vigente'] = str(tasa_vigente) if tasa_vigente else None
        data['saldo_pendiente_bs_vigente'] = (
            str((nota.saldo_pendiente * tasa_vigente).quantize(Decimal('0.01')))
            if tasa_vigente else None
        )
        data['total_bs_vigente'] = (
            str((nota.total * tasa_vigente).quantize(Decimal('0.01'))) if tasa_vigente else None
        )
    if incluir_detalle:
        pagos_completados = list(
            con_abonos_cashea(nota.pagos.filter(estado='completado'))
            .select_related('metodo_pago', 'creado_por', 'liquidacion_cashea')
            .order_by('fecha_pago')
        )
        data['pagos'] = []
        for pago in pagos_completados:
            fila = _serialize_pago(pago)
            fila['inicial_pago_id'] = pago.inicial_cashea_id
            data['pagos'].append(fila)
        # Lo que Cashea aún nos debe de esta nota: la nota ya está pagada por el
        # cliente, pero ese dinero no llega a banco hasta la liquidación semanal.
        data['cashea_pendiente_usd'] = str(sum(
            (pago.monto - pago.cashea_abonado_usd for pago in pagos_completados
             if pago.metodo_pago.es_cashea and pago.liquidacion_cashea_id is None),
            Decimal('0'),
        ).quantize(Decimal('0.01')))
        # Para poder elegir UN item puntual a cambiar sin anular toda la nota
        # (ver aplicar_canje_item en devoluciones_views.py) — cada fila trae
        # el id del VGDetallePedido, no solo del pedido, porque el canje de
        # item apunta exactamente a esa linea.
        data['items'] = [
            {
                'detalle_id': detalle.id,
                'pedido_id': detalle.pedido_id,
                'producto': detalle.producto.nombre,
                'cantidad': detalle.cantidad,
                'subtotal': str(detalle.subtotal),
            }
            for pedido in nota.pedidos.prefetch_related('detalles__producto').all()
            for detalle in pedido.detalles.all()
        ]
    return data


def notas_entrega_view(request):
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para ver las notas de entrega.'}, status=401)

    desde_raw = request.GET.get('desde')
    hasta_raw = request.GET.get('hasta')
    try:
        desde = date.fromisoformat(desde_raw) if desde_raw else None
        hasta = date.fromisoformat(hasta_raw) if hasta_raw else None
    except ValueError:
        return _auth_response({'ok': False, 'message': 'Las fechas no son validas.'}, status=400)
    if desde and hasta and desde > hasta:
        return _auth_response({'ok': False, 'message': '"Desde" no puede ser posterior a "Hasta".'}, status=400)

    notas = (
        VGNotaEntrega.objects.select_related('metodo_pago', 'cliente')
        .prefetch_related('pedidos')
        .order_by('-fecha_emision')
    )
    if desde:
        notas = notas.filter(fecha_emision__date__gte=desde)
    if hasta:
        notas = notas.filter(fecha_emision__date__lte=hasta)

    tasa_pago_actual = obtener_tasa_actual()
    return _auth_response({
        'ok': True,
        'notas_entrega': [
            _serialize_nota_entrega(nota, incluir_detalle=False, tasa_pago_actual=tasa_pago_actual)
            for nota in notas
        ],
    })


def nota_entrega_detail_view(request, nota_id):
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para ver esta nota de entrega.'}, status=401)

    try:
        nota = (
            VGNotaEntrega.objects.select_related('metodo_pago', 'cliente')
            .prefetch_related('pedidos', 'pagos__metodo_pago', 'pagos__creado_por')
            .get(pk=nota_id)
        )
    except VGNotaEntrega.DoesNotExist:
        return _auth_response({'ok': False, 'message': 'La nota de entrega no existe.'}, status=404)

    tasa_pago_actual = obtener_tasa_actual()
    return _auth_response({
        'ok': True,
        'nota_entrega': _serialize_nota_entrega(nota, tasa_pago_actual=tasa_pago_actual),
    })


@csrf_exempt
def nota_entrega_abono_view(request, nota_id):
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para registrar cobros.'}, status=401)

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    return _procesar_abono(request, nota_id, data)


@csrf_exempt
def nota_entrega_abono_anular_view(request, nota_id, pago_id):
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Método no permitido.'}, status=405)
    if not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para anular cobros.'}, status=401)

    try:
        data = json.loads(request.body)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return _auth_response({'ok': False, 'message': 'Formato JSON inválido.'}, status=400)
    autorizador = authenticate(
        request,
        username=str(data.get('autorizador_username') or '').strip(),
        password=str(data.get('autorizador_password') or ''),
    )
    if not _is_gerente_user(autorizador):
        return _auth_response({'ok': False, 'message': 'Se requiere autorización de un Gerente/Supervisor.'}, status=403)

    with transaction.atomic():
        try:
            nota = VGNotaEntrega.objects.select_for_update().get(pk=nota_id)
        except VGNotaEntrega.DoesNotExist:
            return _auth_response({'ok': False, 'message': 'La nota de entrega no existe.'}, status=404)
        if nota.estado == 'anulada':
            return _auth_response({'ok': False, 'message': 'Esta nota de entrega está anulada.'}, status=409)

        vigentes = {pago.pk: pago for pago in pagos_vigentes_nota_bloqueados(nota)}
        seleccionado = vigentes.get(pago_id)
        if seleccionado is None:
            existe = nota.pagos.filter(pk=pago_id).exists()
            return _auth_response(
                {'ok': False, 'message': 'Este cobro ya fue anulado.' if existe else 'El cobro no existe en esta nota.'},
                status=409 if existe else 404,
            )
        ids_anulados = {pago_id}
        if seleccionado.inicial_cashea_id in vigentes:
            ids_anulados.add(seleccionado.inicial_cashea_id)
        ids_anulados.update(pago.pk for pago in vigentes.values() if pago.inicial_cashea_id == pago_id)
        pagos_anulados = [vigentes.pop(pk) for pk in ids_anulados]
        if VGAbonoCashea.objects.filter(pago_id__in=ids_anulados, transferencia__isnull=False).exists():
            return _auth_response({'ok': False, 'message': 'Primero anula los abonos directos en Cashea.'}, status=409)
        for pago in sorted(pagos_anulados, key=lambda item: (item.lote_pos_id or 0, item.pk)):
            anular_pago_nota(pago, request.user, autorizador)

        abonado = sum((pago.monto for pago in vigentes.values()), Decimal('0'))
        nota.saldo_pendiente = max(nota.total - abonado, Decimal('0'))
        if nota.saldo_pendiente == 0:
            nota.estado = 'pagada'
        else:
            nota.estado = 'abonada_parcial' if abonado else 'pendiente_pago'
        nota.actualizado_por = request.user
        nota.save(update_fields=['estado', 'saldo_pendiente', 'actualizado_por', 'fecha_actualizacion'])

        return _auth_response({
            'ok': True,
            'message': 'Cobro anulado correctamente.',
            'pagos_anulados': sorted(ids_anulados),
            'nota_entrega': _serialize_nota_entrega(nota, tasa_pago_actual=obtener_tasa_actual()),
        })


def _procesar_abono(request, nota_id, data):
    """
    Registra un cobro (o un cobro con Cashea: inicial + resto financiado) sobre una
    nota de entrega. Lo usan nota_entrega_abono_view y la corrección de cobros con
    Cashea (nota_entrega_cashea_corregir_view), que anula el cobro viejo y lo vuelve
    a registrar con estas mismas reglas.
    """
    # Venta con Cashea: la cajera elige el método donde cayó la inicial del
    # cliente (en Bs o en $, según ese método) y lo que falte de la nota se
    # registra solo contra la cuenta Cashea, con el número de orden que escribió.
    # Sin inicial (monto vacío o 0) todo el saldo va a Cashea (promociones de 0%
    # de inicial).
    cashea_orden = str(data.get('cashea_orden', '') or '').strip()
    con_cashea = bool(cashea_orden)
    cuenta_cashea = None
    if con_cashea:
        cuenta_cashea = VGMetodoPago.objects.filter(es_cashea=True, activo=True).first()
        if cuenta_cashea is None:
            return _auth_response({
                'ok': False,
                'message': 'No hay una cuenta de Cashea activa configurada.',
            }, status=400)

    monto_raw = str(data.get('monto', '') or '').strip()
    try:
        monto_input = Decimal(monto_raw) if monto_raw else Decimal('0')
    except InvalidOperation:
        return _auth_response({'ok': False, 'message': 'El monto no es valido.'}, status=400)
    if monto_input < 0 or (monto_input == 0 and not con_cashea):
        return _auth_response({'ok': False, 'message': 'El monto debe ser mayor a cero.'}, status=400)
    hay_inicial = monto_input > 0

    metodo_pago = None
    referencia_usuario = str(data.get('referencia', '') or '').strip()
    if hay_inicial:
        try:
            metodo_pago = VGMetodoPago.objects.get(pk=int(data.get('metodo_pago_id')), activo=True)
        except (TypeError, ValueError, VGMetodoPago.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'El metodo de pago es invalido.'}, status=400)
        if con_cashea and metodo_pago.es_cashea:
            return _auth_response({
                'ok': False,
                'message': 'La inicial no se cobra con Cashea: elige el método donde cayó el dinero del cliente.',
            }, status=400)

        # Igual que en pedidos_cobro_view: obligatorio para cualquier metodo que no
        # sea efectivo, para poder cruzarlo despues contra el estado de cuenta.
        if not referencia_usuario and not metodo_pago.es_efectivo:
            return _auth_response({
                'ok': False,
                'message': f'Indica el número de referencia del pago por {metodo_pago.nombre}.',
            }, status=400)

    confirma_cambio_metodo = bool(data.get('confirmar_cambio_metodo'))

    with transaction.atomic():
        try:
            nota = VGNotaEntrega.objects.select_related('metodo_pago').select_for_update().get(pk=nota_id)
        except VGNotaEntrega.DoesNotExist:
            return _auth_response({'ok': False, 'message': 'La nota de entrega no existe.'}, status=404)

        if nota.estado in ('pagada', 'anulada'):
            return _auth_response({'ok': False, 'message': 'Esta nota de entrega ya no admite cobros.'}, status=409)

        # La nota nace sin método de pago real. Solo se pide confirmación cuando
        # ya hay cobros completados con OTRA cuenta (el primer cobro nunca
        # pregunta): mover el resto de la plata a otra cuenta bancaria debe ser
        # una decisión explícita de la cajera.
        # Cashea es la excepción: una venta con Cashea se cobra SIEMPRE en dos
        # partes (inicial en caja con la cuenta real + financiado con la cuenta
        # Cashea), así que mezclar Cashea con otra cuenta no es un cambio de
        # cuenta y nunca pide confirmación.
        pago_otra_cuenta = (
            nota.pagos.filter(estado='completado', metodo_pago__es_cashea=False)
            .exclude(metodo_pago_id=metodo_pago.id)
            .select_related('metodo_pago')
            .order_by('-fecha_pago', '-id')
            .first()
        ) if (hay_inicial and not metodo_pago.es_cashea) else None
        if pago_otra_cuenta is not None and not confirma_cambio_metodo:
            return _auth_response({
                'ok': False,
                'requiere_confirmacion': True,
                'metodo_anterior': pago_otra_cuenta.metodo_pago.nombre,
                'metodo_nuevo': metodo_pago.nombre,
                'message': (
                    f'Esta nota se cobró con «{pago_otra_cuenta.metodo_pago.nombre}» y ahora '
                    f'usas «{metodo_pago.nombre}». ¿Confirmas el cambio de cuenta?'
                ),
            }, status=409)

        # La referencia de un cobro Cashea ES el número de orden de Cashea: es
        # la llave para conciliar después contra el reporte semanal de Cashea,
        # por eso es numérica y no puede repetirse entre cobros vigentes.
        orden_cashea, cuenta_de_la_orden = None, None
        if con_cashea:
            orden_cashea, cuenta_de_la_orden = cashea_orden, cuenta_cashea
        elif hay_inicial and metodo_pago.es_cashea:
            orden_cashea, cuenta_de_la_orden = referencia_usuario, metodo_pago
        if orden_cashea is not None:
            if not orden_cashea.isdigit():
                return _auth_response({
                    'ok': False,
                    'message': 'El número de orden de Cashea debe contener solo números.',
                }, status=400)
            # Un dígito de más o de menos es el error de tecleo típico: se pide
            # confirmación explícita en vez de guardarlo en silencio.
            largo_habitual = settings.CASHEA_ORDEN_DIGITOS
            if largo_habitual and len(orden_cashea) != largo_habitual and not data.get('confirmar_orden_atipica'):
                return _auth_response({
                    'ok': False,
                    'requiere_confirmacion_orden': True,
                    'message': (
                        f'La orden de Cashea {orden_cashea} tiene {len(orden_cashea)} dígitos y lo habitual son '
                        f'{largo_habitual}. Revisa que esté bien escrita.'
                    ),
                }, status=409)
            if VGPago.objects.filter(
                metodo_pago=cuenta_de_la_orden, referencia=orden_cashea, estado='completado',
            ).exists():
                return _auth_response({
                    'ok': False,
                    'message': f'Ya hay un cobro registrado con la orden de Cashea {orden_cashea}.',
                }, status=400)

        tasa_pago_actual = obtener_tasa_actual()

        # monto_input llega en la moneda del metodo de pago que se esta usando
        # PARA ESTE abono (no necesariamente la moneda declarada en la nota —
        # ver cambia_metodo arriba), VGPago.monto y saldo_pendiente se guardan
        # siempre en USD. Ver _tasa_conversion_vigente: si el pago es del
        # mismo dia en que se emitio la nota se usa la tasa que se le cotizo
        # al cliente entonces (no debe moverse ni un centimo aunque el cache
        # de la tasa BCV se haya refrescado mientras tanto — reportado
        # 2026-09); si es fiado de un dia anterior se usa la tasa de HOY a
        # proposito, para no perder valor por la devaluacion del bolivar.
        monto = Decimal('0')
        tasa_conversion = None
        if hay_inicial:
            tasa_conversion = _tasa_conversion_vigente(
                metodo_pago.moneda, nota.fecha_emision, nota.tasa_cambio_referencia, tasa_pago_actual,
            )
            if metodo_pago.moneda == 'VES':
                if not tasa_conversion or tasa_conversion <= 0:
                    return _auth_response({
                        'ok': False,
                        'message': 'No hay tasa de cambio disponible para convertir el monto a dolares.',
                    }, status=400)
                monto = (monto_input / tasa_conversion).quantize(Decimal('0.000001'))
            else:
                monto = monto_input.quantize(Decimal('0.000001'))

            # Tras abonos en Bs pueden quedar fracciones de centavo. En USD
            # aceptar también el saldo completo que caja muestra a dos decimales.
            saldo_centavos = nota.saldo_pendiente.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            cubre_saldo_usd = metodo_pago.moneda == 'USD' and monto_input == saldo_centavos
            if not cubre_saldo_usd and monto > nota.saldo_pendiente + TOLERANCIA_REDONDEO_ABONO:
                saldo_en_moneda_metodo = (
                    nota.saldo_pendiente * tasa_conversion if tasa_conversion else saldo_centavos
                )
                unidad = 'Bs' if metodo_pago.moneda == 'VES' else '$'
                return _auth_response({
                    'ok': False,
                    'message': f'El monto excede el saldo pendiente ({unidad} {saldo_en_moneda_metodo:.2f}).',
                }, status=400)

        # Lo que Cashea financia: todo lo que la inicial no cubre, en dólares
        # (la deuda con Cashea siempre es en $).
        financiado = Decimal('0')
        if con_cashea:
            financiado = (nota.saldo_pendiente - monto).quantize(Decimal('0.000001'))
            if financiado <= TOLERANCIA_CIERRE_ABONO:
                return _auth_response({
                    'ok': False,
                    'message': 'La inicial cubre todo el saldo de la nota: cóbrala sin Cashea.',
                }, status=400)

        pagos_registrados = []
        pago = None
        if hay_inicial:
            referencia = referencia_usuario or f'ABONO-{timezone.now().strftime("%Y%m%d%H%M%S")}-{nota.id}'
            pago = VGPago.objects.create(
                nota_entrega=nota,
                monto=monto,
                monto_bs_original=monto_input.quantize(Decimal('0.01')) if metodo_pago.moneda == 'VES' else None,
                metodo_pago=metodo_pago,
                referencia=referencia,
                estado='completado',
                # La tasa que de verdad se uso para convertir este pago (ver
                # arriba) — no siempre la de hoy: asi el monto en bolivares que se
                # muestre despues (cuadre de caja, historial de notas) siempre
                # reconstruye exactamente lo que la cajera cobro, sin importar que
                # el BCV cambie despues. Si el metodo es en dolares no hubo
                # conversion, pero se congela la tasa de hoy igual por si mas
                # adelante se corrige la cuenta de este pago hacia una cuenta en
                # bolivares (ver cambiar_metodo_pago).
                tasa_cambio_referencia=(
                    tasa_conversion if metodo_pago.moneda == 'VES'
                    else (tasa_pago_actual.tasa if tasa_pago_actual else None)
                ),
                creado_por=request.user,
                numero_cobro=VGCorrelativoFiscal.siguiente('NOTA_COBRO'),
            )
            # Metodo de punto de venta: el cobro entra al lote POS abierto del metodo.
            asignar_pago_a_lote(pago, request.user)
            pagos_registrados.append(pago)

        pago_cashea = None
        if con_cashea:
            # El resto de la nota queda por cobrar a Cashea (en dólares, sin
            # tocar la disponibilidad hasta que Cashea liquide la semana).
            pago_cashea = VGPago.objects.create(
                nota_entrega=nota,
                monto=financiado,
                inicial_cashea=pago,
                metodo_pago=cuenta_cashea,
                referencia=cashea_orden,
                estado='completado',
                tasa_cambio_referencia=tasa_pago_actual.tasa if tasa_pago_actual else None,
                creado_por=request.user,
                numero_cobro=VGCorrelativoFiscal.siguiente('NOTA_COBRO'),
            )
            pagos_registrados.append(pago_cashea)

        # Ver el comentario equivalente en factura_abono_view: se redondea a 6
        # decimales (mismos que VGPago.monto), no a 2, para no perder
        # fracciones de centavo frente a lo que el cliente de verdad pago en
        # bolivares. Un residuo de hasta un centavo se absorbe como redondeo
        # para que el total mostrado no quede como abonado parcial.
        if con_cashea:
            saldo_tras_inicial = max(
                (nota.saldo_pendiente - monto).quantize(Decimal('0.000001')), Decimal('0'),
            )
            if pago is not None:
                pago.saldo_posterior = saldo_tras_inicial
                pago.save(update_fields=['saldo_posterior'])
            pago_cashea.saldo_posterior = Decimal('0')
            pago_cashea.save(update_fields=['saldo_posterior'])
            nota.saldo_pendiente = Decimal('0')
            nota.estado = 'pagada'
        else:
            saldo_restante = max(
                (nota.saldo_pendiente - monto).quantize(Decimal('0.000001')),
                Decimal('0'),
            )
            nota.saldo_pendiente = (
                Decimal('0') if saldo_restante <= TOLERANCIA_CIERRE_ABONO else saldo_restante
            )
            nota.estado = 'pagada' if nota.saldo_pendiente <= 0 else 'abonada_parcial'
            pago.saldo_posterior = nota.saldo_pendiente
            pago.save(update_fields=['saldo_posterior'])
        nota.actualizado_por = request.user
        update_fields = ['saldo_pendiente', 'estado', 'actualizado_por', 'fecha_actualizacion']
        nota.save(update_fields=update_fields)

    # Fuera de la transacción: un fallo de impresora nunca deshace el cobro.
    # Cada cobro lleva su propia nota de cobro (la inicial y la de Cashea).
    impreso, motivo_no_impreso = True, ''
    for pago_a_imprimir in pagos_registrados:
        try:
            ok_impresion, motivo = imprimir_nota_cobro(pago_a_imprimir)
        except Exception as exc:
            logger.exception('Fallo al imprimir la nota de cobro %s', pago_a_imprimir.id)
            ok_impresion, motivo = False, f'No se pudo imprimir: {exc}'
        if not ok_impresion:
            impreso = False
            motivo_no_impreso = motivo_no_impreso or (motivo or '')

    principal = pago if pago is not None else pago_cashea
    respuesta = {
        'ok': True,
        'message': 'Abono registrado correctamente.',
        'nota_entrega': _serialize_nota_entrega(nota, tasa_pago_actual=tasa_pago_actual),
        'pago': _serialize_pago(principal),
        'pago_cashea': _serialize_pago(pago_cashea) if pago_cashea is not None else None,
        'impreso': bool(impreso),
        'motivo_no_impreso': motivo_no_impreso or '',
    }
    return _auth_response(respuesta, status=201)


@csrf_exempt
def nota_entrega_cashea_corregir_view(request, nota_id):
    """
    Corrige un cobro con Cashea que todavía no se ha liquidado. Recibe lo mismo que al
    cobrar (cashea_orden, monto + metodo_pago_id + referencia de la inicial) más el
    `motivo`, que es obligatorio y queda anotado en el cobro.

    - Solo cambia el número de orden: lo pueden hacer la cajera o la administradora; se
      corrige en el mismo cobro.
    - Cambia el dinero de la inicial (monto, método o referencia, o se agrega/quita la
      inicial): solo una administradora. Los dos cobros viejos se anulan y se registran de
      nuevo (con sus notas de cobro nuevas), así el cuadre y la disponibilidad quedan al día.

    Si Cashea ya liquidó el cobro, primero hay que anular esa liquidación.
    """
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para corregir cobros.'}, status=401)

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    motivo = str(data.get('motivo', '') or '').strip()
    if len(motivo) < 3:
        return _auth_response({'ok': False, 'message': 'Indica el motivo de la corrección.'}, status=400)
    orden_nueva = str(data.get('cashea_orden', '') or '').strip()
    if not orden_nueva:
        return _auth_response({'ok': False, 'message': 'Indica el número de orden de Cashea.'}, status=400)
    if not orden_nueva.isdigit():
        return _auth_response({'ok': False, 'message': 'El número de orden de Cashea debe contener solo números.'}, status=400)
    monto_raw = str(data.get('monto', '') or '').strip()
    try:
        monto_nuevo = Decimal(monto_raw) if monto_raw else Decimal('0')
    except InvalidOperation:
        return _auth_response({'ok': False, 'message': 'El monto no es valido.'}, status=400)
    if monto_nuevo < 0:
        return _auth_response({'ok': False, 'message': 'El monto no puede ser negativo.'}, status=400)
    referencia_nueva = str(data.get('referencia', '') or '').strip()

    quien = request.user.get_full_name() or request.user.username
    cuando = timezone.localtime().strftime('%d/%m/%Y %H:%M')

    with transaction.atomic():
        try:
            nota = VGNotaEntrega.objects.select_for_update().get(pk=nota_id)
        except VGNotaEntrega.DoesNotExist:
            return _auth_response({'ok': False, 'message': 'La nota de entrega no existe.'}, status=404)
        if nota.estado == 'anulada':
            return _auth_response({'ok': False, 'message': 'Esta nota de entrega está anulada.'}, status=409)

        pagos = pagos_vigentes_nota_bloqueados(nota)
        pago_cashea = max(
            (pago for pago in pagos if pago.metodo_pago.es_cashea), key=lambda pago: pago.id, default=None,
        )
        if pago_cashea is None:
            return _auth_response({'ok': False, 'message': 'Esta nota no tiene un cobro con Cashea.'}, status=404)
        if pago_cashea.liquidacion_cashea_id:
            return _auth_response({
                'ok': False,
                'message': (
                    f'Este cobro ya lo liquidó Cashea ({pago_cashea.liquidacion_cashea.codigo}). '
                    'Para corregirlo, primero anula esa liquidación.'
                ),
            }, status=409)
        if pago_cashea.abonos_cashea.filter(transferencia__isnull=False).exists():
            return _auth_response({'ok': False, 'message': 'Primero anula los abonos directos en Cashea.'}, status=409)

        inicial = _pago_inicial_de_cashea(pagos, pago_cashea)
        hay_inicial_nueva = monto_nuevo > 0
        if (inicial is not None) != hay_inicial_nueva:
            cambia_dinero = True
        elif inicial is None:
            cambia_dinero = False
        else:
            try:
                metodo_nuevo_id = int(data.get('metodo_pago_id'))
            except (TypeError, ValueError):
                return _auth_response({'ok': False, 'message': 'El metodo de pago es invalido.'}, status=400)
            monto_actual = (
                (monto_bs_pago(inicial) or inicial.monto)
                if inicial.metodo_pago.moneda == 'VES' else inicial.monto
            )
            cambia_dinero = (
                metodo_nuevo_id != inicial.metodo_pago_id
                or abs(monto_nuevo - monto_actual) > Decimal('0.01')
                or bool(referencia_nueva and referencia_nueva != inicial.referencia)
            )

        if not cambia_dinero:
            if orden_nueva == pago_cashea.referencia:
                return _auth_response({'ok': False, 'message': 'No hay nada que corregir: los datos son los mismos.'}, status=400)
            largo_habitual = settings.CASHEA_ORDEN_DIGITOS
            if largo_habitual and len(orden_nueva) != largo_habitual and not data.get('confirmar_orden_atipica'):
                return _auth_response({
                    'ok': False,
                    'requiere_confirmacion_orden': True,
                    'message': (
                        f'La orden de Cashea {orden_nueva} tiene {len(orden_nueva)} dígitos y lo habitual son '
                        f'{largo_habitual}. Revisa que esté bien escrita.'
                    ),
                }, status=409)
            if VGPago.objects.filter(
                metodo_pago=pago_cashea.metodo_pago, referencia=orden_nueva, estado='completado',
            ).exclude(pk=pago_cashea.pk).exists():
                return _auth_response({
                    'ok': False,
                    'message': f'Ya hay un cobro registrado con la orden de Cashea {orden_nueva}.',
                }, status=400)
            anotacion = f'Orden corregida de {pago_cashea.referencia} a {orden_nueva} por {quien} el {cuando}: {motivo}.'
            pago_cashea.nota_correccion = f'{pago_cashea.nota_correccion}\n{anotacion}'.strip()
            pago_cashea.referencia = orden_nueva
            pago_cashea.save(update_fields=['referencia', 'nota_correccion'])
            return _auth_response({
                'ok': True,
                'message': f'Orden de Cashea corregida: ahora es {orden_nueva}.',
                'nota_entrega': _serialize_nota_entrega(nota, tasa_pago_actual=obtener_tasa_actual()),
            })

        if not _is_admin_user(request.user):
            return _auth_response({
                'ok': False,
                'message': 'Cambiar la inicial (monto, método o referencia) solo lo puede hacer una administradora. Tú puedes corregir el número de orden.',
            }, status=403)
        if inicial is not None:
            bloqueo = validar_cambio_metodo_pago(inicial)
            if bloqueo:
                return _auth_response({'ok': False, 'message': bloqueo}, status=409)

        # Los cobros viejos se anulan y el cobro se registra de nuevo con las mismas
        # reglas de siempre; si el nuevo no es válido se deshace todo.
        viejos = [pago_cashea] + ([inicial] if inicial is not None else [])
        codigos_viejos = ' y '.join(
            codigo_cobro(pago.numero_cobro) or f'#{pago.id}' for pago in sorted(viejos, key=lambda pago: pago.id)
        )
        devuelto = sum((pago.monto for pago in viejos), Decimal('0'))
        for pago in viejos:
            pago.estado = 'anulado'
            pago.nota_correccion = f'{pago.nota_correccion}\nAnulado para corregir el cobro, por {quien} el {cuando}: {motivo}.'.strip()
            pago.save(update_fields=['estado', 'nota_correccion'])
            ajustar_lote_por_anulacion(pago, request.user)
        nota.saldo_pendiente = (nota.saldo_pendiente + devuelto).quantize(Decimal('0.01'))
        quedan_pagos = nota.pagos.filter(estado='completado').exists()
        nota.estado = 'abonada_parcial' if quedan_pagos else 'pendiente_pago'
        nota.save(update_fields=['saldo_pendiente', 'estado'])

        respuesta = _procesar_abono(request, nota_id, {
            'monto': monto_raw,
            'metodo_pago_id': data.get('metodo_pago_id'),
            'referencia': referencia_nueva,
            'cashea_orden': orden_nueva,
            'confirmar_cambio_metodo': True,
            'confirmar_orden_atipica': bool(data.get('confirmar_orden_atipica')),
        })
        if respuesta.status_code != 201:
            transaction.set_rollback(True)
            return respuesta

        cuerpo = json.loads(respuesta.content)
        nuevos = [cuerpo['pago']['id']] + ([cuerpo['pago_cashea']['id']] if cuerpo.get('pago_cashea') else [])
        VGPago.objects.filter(pk__in=nuevos).update(
            nota_correccion=f'Reemplaza los cobros {codigos_viejos} por corrección de {quien} el {cuando}: {motivo}.',
        )
        nota.refresh_from_db()
        cuerpo['message'] = f'Cobro corregido: se anularon {codigos_viejos} y se registró de nuevo.'
        cuerpo['nota_entrega'] = _serialize_nota_entrega(nota, tasa_pago_actual=obtener_tasa_actual())
        return _auth_response(cuerpo, status=200)


@csrf_exempt
def nota_entrega_reimprimir_view(request, nota_id):
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para reimprimir notas de entrega.'}, status=401)

    try:
        nota = VGNotaEntrega.objects.get(pk=nota_id)
    except VGNotaEntrega.DoesNotExist:
        return _auth_response({'ok': False, 'message': 'La nota de entrega no existe.'}, status=404)

    exito, motivo = imprimir_nota_entrega_caja(nota, es_reimpresion=True)
    if not exito:
        return _auth_response({
            'ok': False,
            'message': motivo or 'No se pudo reimprimir la nota de entrega.',
        }, status=502)

    return _auth_response({
        'ok': True,
        'message': f'Nota de entrega {nota.codigo} reenviada a la impresora.',
    })


@csrf_exempt
def nota_entrega_abono_reimprimir_view(request, nota_id, pago_id):
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para reimprimir cobros.'}, status=401)

    pago = (
        VGPago.objects.select_related('nota_entrega__cliente', 'metodo_pago', 'creado_por')
        .filter(pk=pago_id, nota_entrega_id=nota_id).first()
    )
    if pago is None:
        return _auth_response({'ok': False, 'message': 'El cobro no existe.'}, status=404)
    if pago.estado == 'anulado':
        return _auth_response({'ok': False, 'message': 'Este cobro está anulado.'}, status=409)

    exito, motivo = imprimir_nota_cobro(pago, es_reimpresion=True)
    if not exito:
        return _auth_response({
            'ok': False,
            'message': motivo or 'No se pudo reimprimir la nota de cobro.',
        }, status=502)

    return _auth_response({
        'ok': True,
        'message': f'Nota de cobro {codigo_cobro(pago.numero_cobro) or pago.id} reenviada a la impresora.',
    })

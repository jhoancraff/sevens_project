"""
Vistas que responden reportes en PDF. La generacion del documento vive en pdf_reportes/.

Un reporte nuevo solo agrega una vista como reporte_inventario_pdf_view: usa
@pdf_solo_admin para el permiso, consulta sus datos, llama a su generar_pdf_* y
entrega el resultado con responder_pdf().
"""
from datetime import date
from functools import wraps

from django.db.models import Q
from django.db.models.functions import Coalesce, TruncDate
from django.http import HttpResponse
from django.utils import timezone
from django.utils.text import slugify

from .api_views import (
    _costo_unitario_efectivo, _serialize_compra, armar_margen_ganancia_detallado,
)
from . import conciliacion_bancaria as conciliacion
from .auth_helpers import _auth_response, _is_admin_user, _is_cajera_user
from .conciliacion_bancaria_views import _cuenta_valida, _etiquetas_origenes, _rango
from .contabilidad_views import MAX_DIAS_RANGO_CUADRE_CAJA, _parse_rango_o_fecha_reporte
from .facturacion_views import _serialize_nota_entrega
from .gastos_views import _parse_fecha, _serialize_gasto
from .activos_views import filas_inventario_general
from .ajustes_inventario_views import _serialize_ajuste
from .inventario_movimientos_views import (
    ParametrosInvalidos, detalle_movimientos, leer_parametros, resumen_por_articulo, valor_ajustes_periodo,
)
from .models import (
    VGAjusteInventario, VGCierreInventario, VGCategoriaActivo, VGCategoriaIngrediente, VGCompra, VGConciliacionMovimiento, VGGasto, VGIngrediente,
    VGMetodoPago, VGMovimientoActivo, VGMovimientoBancario, VGNotaEntrega, VGPago,
)
from .cashea_views import _cuenta_cashea, _serialize_pendiente
from .cashea_saldos import pagos_pendientes_cashea
from .pdf_reportes import (
    generar_pdf_conciliacion_bancaria, generar_pdf_cashea_por_cobrar, generar_pdf_comprobante_entrega, generar_pdf_cuentas_por_cobrar,
    generar_pdf_inventario_general, generar_pdf_inventario_movimientos, generar_pdf_cuentas_por_pagar, generar_pdf_facturado, generar_pdf_gastos,
    generar_pdf_inventario, generar_pdf_margen_por_plato, generar_pdf_ajustes_inventario,
    generar_pdf_flujo_banco,
)
from .reportes import detalle_ventas_rango, flujo_banco_rango
from .tasa_cambio import obtener_tasa_actual


def _pdf_get_con_permiso(tiene_permiso, mensaje_sin_permiso):
    """Solo GET y solo a quien cumpla tiene_permiso(usuario); con la misma respuesta de error que el resto de la API."""
    def decorador(vista):
        @wraps(vista)
        def envuelta(request, *args, **kwargs):
            if request.method != 'GET':
                return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)
            if not tiene_permiso(request.user):
                return _auth_response({'ok': False, 'message': mensaje_sin_permiso}, status=401)
            return vista(request, *args, **kwargs)
        return envuelta
    return decorador


# Administradores/contadores.
pdf_solo_admin = _pdf_get_con_permiso(_is_admin_user, 'Debes iniciar sesion como administrador.')
# Quien puede ver el cuadre de caja: administradores y cajeras.
pdf_admin_o_cajera = _pdf_get_con_permiso(
    lambda usuario: _is_admin_user(usuario) or _is_cajera_user(usuario),
    'Debes iniciar sesion como administrador o cajera.',
)


def responder_pdf(pdf, nombre_base, fecha=None, con_fecha=True):
    """
    Respuesta de descarga, sin cache (son datos en vivo): 'nombre_base-AAAA-MM-DD.pdf' con la fecha de
    hoy, o 'nombre_base.pdf' si con_fecha=False (cuando el nombre ya dice de que fechas es).
    """
    fecha = fecha or timezone.localtime()
    nombre = f'{nombre_base}-{fecha:%Y-%m-%d}' if con_fecha else nombre_base
    respuesta = HttpResponse(pdf, content_type='application/pdf')
    respuesta['Content-Disposition'] = f'attachment; filename="{nombre}.pdf"'
    respuesta['Cache-Control'] = 'no-store'
    return respuesta


@pdf_solo_admin
def reporte_flujo_banco_pdf_view(request):
    try:
        desde = date.fromisoformat(request.GET.get('desde', ''))
        hasta = date.fromisoformat(request.GET.get('hasta', ''))
        metodo_id = int(request.GET.get('metodo_pago_id', ''))
    except ValueError:
        return _auth_response({'ok': False, 'message': 'Selecciona un banco y un rango de fechas válido.'}, status=400)
    if desde > hasta:
        return _auth_response({'ok': False, 'message': 'La fecha Desde no puede ser posterior a Hasta.'}, status=400)

    cuentas = VGMetodoPago.objects.filter(activo=True, moneda='VES', es_efectivo=False, es_cashea=False)
    metodo = cuentas.filter(pk=metodo_id).first()
    if metodo is None:
        return _auth_response({'ok': False, 'message': 'Selecciona una cuenta bancaria activa en bolívares.'}, status=400)
    if metodo.cuenta_bancaria:
        ids = list(cuentas.filter(cuenta_bancaria=metodo.cuenta_bancaria).values_list('id', flat=True))
    else:
        ids = [metodo.id]
    nombre = metodo.cuenta_bancaria or metodo.nombre
    generado_en = timezone.localtime()
    flujo = flujo_banco_rango(desde, hasta, ids)
    pdf = generar_pdf_flujo_banco(nombre, desde, hasta, flujo, generado_en, timezone.get_current_timezone_name())
    base = slugify(nombre) or str(metodo.id)
    return responder_pdf(pdf, f'flujo-bancario-{base}-{desde:%Y-%m-%d}-al-{hasta:%Y-%m-%d}', con_fecha=False)


@pdf_solo_admin
def reporte_ajustes_inventario_pdf_view(request):
    """Todas las hojas del rango, con los mismos costos historicos del detalle."""
    hoy = timezone.localdate()
    try:
        desde = date.fromisoformat(request.GET.get('desde') or hoy.replace(day=1).isoformat())
        hasta = date.fromisoformat(request.GET.get('hasta') or hoy.isoformat())
    except ValueError:
        return _auth_response({'ok': False, 'message': 'Las fechas no son validas.'}, status=400)
    if desde > hasta:
        return _auth_response({'ok': False, 'message': 'La fecha inicial no puede ser mayor a la final.'}, status=400)

    hojas = VGAjusteInventario.objects.filter(
        fecha_creacion__date__gte=desde, fecha_creacion__date__lte=hasta,
    ).order_by('fecha_creacion', 'pk')
    meses_cerrados = set(VGCierreInventario.objects.values_list('anio', 'mes'))
    datos = []
    for hoja in hojas:
        serializada = _serialize_ajuste(hoja, meses_cerrados=meses_cerrados)
        serializada['fecha_creacion'] = timezone.localtime(hoja.fecha_creacion)
        datos.append(serializada)
    pdf = generar_pdf_ajustes_inventario(datos, desde, hasta, generado_en=timezone.localtime())
    return responder_pdf(pdf, f'ajustes-inventario-{desde:%Y-%m-%d}-al-{hasta:%Y-%m-%d}', con_fecha=False)


@pdf_solo_admin
def reporte_inventario_pdf_view(request):
    """
    PDF del stock actual de ingredientes: nombre, unidad, costo unitario, valor total
    (stock x costo) y stock actual. Usa el mismo costo "efectivo" y la misma lista (sin
    los ingredientes ocultos) que "Ver inventario actual", asi el PDF coincide con la pantalla.
    """
    consulta = VGIngrediente.objects.filter(categoria__isnull=False)

    # Las descargas sin parámetros también excluyen los ingredientes sin clasificar.
    categoria_raw = str(request.GET.get('categoria_id') or '').strip().lower()
    categoria_nombre = None
    nombre_archivo = 'inventario-actual'
    if categoria_raw == 'con':
        nombre_archivo = 'inventario-con-categoria'
    elif categoria_raw:
        try:
            categoria = VGCategoriaIngrediente.objects.get(pk=int(categoria_raw))
        except (TypeError, ValueError, VGCategoriaIngrediente.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'La categoría de inventario no existe.'}, status=400)
        consulta = consulta.filter(categoria=categoria)
        categoria_nombre = categoria.nombre
        nombre_archivo = f'inventario-{slugify(categoria.nombre) or categoria.pk}'

    ingredientes = list(
        consulta.values(
            'nombre', 'unidad_medida', 'stock_actual', 'costo_unitario', 'peso_real', 'precio_compra',
            'categoria__nombre',
        )
    )
    for ingrediente in ingredientes:
        ingrediente['costo_unitario'] = _costo_unitario_efectivo(
            ingrediente['costo_unitario'], ingrediente['precio_compra'], ingrediente['peso_real'],
        )
        ingrediente['categoria_nombre'] = ingrediente.pop('categoria__nombre') or ''

    ahora = timezone.localtime()
    pdf = generar_pdf_inventario(ingredientes, generado_en=ahora, categoria_nombre=categoria_nombre)
    return responder_pdf(pdf, nombre_archivo, ahora)


@pdf_solo_admin
def reporte_gastos_pdf_view(request):
    """
    PDF de gastos de un rango de fechas (fecha_desde / fecha_hasta, por la fecha del gasto),
    agrupados por categoria. Los montos en Bs y las tasas salen de _serialize_gasto, los mismos
    numeros del reporte de gastos en pantalla. Sin fechas usa el mes en curso, igual que la pantalla.
    """
    hoy = timezone.localdate()
    fecha_desde = _parse_fecha(request.GET.get('fecha_desde'), default=hoy.replace(day=1))
    fecha_hasta = _parse_fecha(request.GET.get('fecha_hasta'), default=hoy)
    if fecha_desde > fecha_hasta:
        return _auth_response({'ok': False, 'message': 'La fecha inicial no puede ser mayor que la final.'}, status=400)

    gastos = list(
        VGGasto.objects.select_related('categoria', 'creado_por').prefetch_related('abonos')
        .filter(fecha_gasto__gte=fecha_desde, fecha_gasto__lte=fecha_hasta, inhabilitado=False)
        .order_by('categoria__nombre', 'fecha_gasto', 'id')
    )
    tasa_actual = obtener_tasa_actual() if any(g.moneda_origen == 'USD' for g in gastos) else None
    serializados = [_serialize_gasto(gasto, tasa_actual=tasa_actual) for gasto in gastos]

    pdf = generar_pdf_gastos(serializados, fecha_desde, fecha_hasta, generado_en=timezone.localtime())
    return responder_pdf(pdf, f'gastos-{fecha_desde:%Y-%m-%d}-al-{fecha_hasta:%Y-%m-%d}', con_fecha=False)


@pdf_admin_o_cajera
def reporte_facturado_pdf_view(request):
    """
    PDF de lo facturado (notas de entrega emitidas) de un dia (`fecha`, hoy por defecto) o de un rango
    (`desde`/`hasta`): el detalle de la tarjeta "Facturado" del cuadre de caja, con las mismas notas y
    montos que "Ventas del dia — detalle". Lo descargan administradores y cajeras, como el cuadre.
    """
    desde, hasta = _parse_rango_o_fecha_reporte(request)
    if desde is None:
        return _auth_response({
            'ok': False,
            'message': (
                'Fechas invalidas: "Desde" no puede ser posterior a "Hasta" '
                f'y el rango no puede superar {MAX_DIAS_RANGO_CUADRE_CAJA} dias.'
            ),
        }, status=400)

    notas = detalle_ventas_rango(desde, hasta)
    for nota in notas:
        nota['fecha_emision'] = timezone.localtime(nota['fecha_emision'])

    pdf = generar_pdf_facturado(notas, desde, hasta, generado_en=timezone.localtime())
    if desde == hasta:
        return responder_pdf(pdf, 'facturado', desde)
    return responder_pdf(pdf, f'facturado-{desde:%Y-%m-%d}-al-{hasta:%Y-%m-%d}', con_fecha=False)


@pdf_solo_admin
def reporte_margen_por_plato_pdf_view(request):
    """
    PDF del margen de ganancia por plato, en detalle, de un dia (`fecha`, hoy por defecto) o de un rango
    (`desde`/`hasta`, hasta 92 dias): el mismo reporte de "Detalles de margen de ganancia por plato" y con
    los mismos numeros (armar_margen_ganancia_detallado), agrupado por plato, con el total de ventas y el
    total del costo del rango. Con `producto_id` solo trae ese plato.
    """
    desde, hasta = _parse_rango_o_fecha_reporte(request)
    if desde is None:
        return _auth_response({
            'ok': False,
            'message': (
                'Fechas invalidas: "Desde" no puede ser posterior a "Hasta" '
                f'y el rango no puede superar {MAX_DIAS_RANGO_CUADRE_CAJA} dias.'
            ),
        }, status=400)

    producto_id = request.GET.get('producto_id')
    if producto_id and not producto_id.isdigit():
        return _auth_response({'ok': False, 'message': 'El plato indicado no es valido.'}, status=400)

    datos = armar_margen_ganancia_detallado(desde, hasta)
    secciones, totales, total_lineas = datos['secciones'], datos['totales'], datos['total_lineas']
    if producto_id:
        secciones = [s for s in secciones if s['producto_id'] == int(producto_id)]
        if not secciones:
            return _auth_response({'ok': False, 'message': 'Ese plato no tiene ventas en el rango.'}, status=404)
        # Los totales del plato: los de su propia seccion (es una sola).
        seccion = secciones[0]
        total_lineas = seccion['total_lineas']
        totales = {
            'ingreso_total': seccion['total_ingreso'],
            'costo_total': seccion['total_costo'],
            'costo_con_margen_total': seccion['total_costo_con_margen'],
            'ganancia_monto': seccion['total_ganancia_monto'],
            'ganancia_pct': seccion['total_ganancia_pct'],
        }

    pdf = generar_pdf_margen_por_plato(
        secciones, totales, total_lineas, desde, hasta, generado_en=timezone.localtime(),
        resumen_ventas=datos['resumen_ventas'] if not producto_id else None,
    )
    if desde == hasta:
        return responder_pdf(pdf, 'margen-por-plato', desde)
    return responder_pdf(pdf, f'margen-por-plato-{desde:%Y-%m-%d}-al-{hasta:%Y-%m-%d}', con_fecha=False)


def _en_rango(consulta, campo, desde, hasta):
    """Aplica el rango (cada extremo es opcional) sobre `campo`, un DateField o `algo__date`."""
    if desde:
        consulta = consulta.filter(**{f'{campo}__gte': desde})
    if hasta:
        consulta = consulta.filter(**{f'{campo}__lte': hasta})
    return consulta


def _cuenta_de_compra(compra):
    """Un lote como lo pide el PDF; los montos son los mismos de la pantalla (_serialize_compra)."""
    datos = _serialize_compra(compra)
    pagada = compra.estado_pago == 'pagada'
    return {
        'tipo': 'compra',
        'id': compra.id,
        'titulo': compra.proveedor_nombre,
        'detalle': f'Factura {compra.numero_factura_proveedor}' if compra.numero_factura_proveedor else '',
        'fecha': compra.fecha_factura or timezone.localtime(compra.fecha_creacion).date(),
        'estado': compra.estado_pago,
        'total': datos['total'],
        'total_bs': datos['total_bs'],
        'saldo': datos['saldo_pendiente'],
        'saldo_bs': datos['saldo_pendiente_bs'],
        'fecha_pago': timezone.localtime(compra.fecha_actualizacion).date() if pagada else None,
    }


def _cuenta_de_gasto(gasto, tasa_actual):
    """Un gasto como lo pide el PDF; los montos son los mismos de la pantalla (_serialize_gasto)."""
    datos = _serialize_gasto(gasto, tasa_actual=tasa_actual)
    pagado = gasto.estado_pago == 'pagado'
    detalle = gasto.descripcion
    if gasto.proveedor_nombre:
        detalle += f' · {gasto.proveedor_nombre}'
    if gasto.numero_comprobante:
        detalle += f' · Comp. {gasto.numero_comprobante}'
    return {
        'tipo': 'gasto',
        'id': gasto.id,
        'titulo': gasto.categoria.nombre,
        'detalle': detalle,
        'fecha': gasto.fecha_gasto,
        'estado': 'pagada' if pagado else gasto.estado_pago,
        'total': datos['monto'],
        'total_bs': datos['total_bs'],
        'saldo': datos['saldo_pendiente'],
        'saldo_bs': datos['saldo_pendiente_bs'],
        'fecha_pago': timezone.localtime(gasto.fecha_actualizacion).date() if pagado else None,
    }


@pdf_solo_admin
def reporte_cuentas_por_pagar_pdf_view(request):
    """
    PDF de cuentas por pagar (lotes de compra y gastos) con los filtros de la pantalla:

      tipo    todos | compra (lotes) | gasto
      estado  pendientes (por defecto: pendientes y abonadas) | pagadas | todos
      desde / hasta   opcionales, cada uno por separado

    El rango se aplica como en la pantalla de Cuentas por pagar: a las pendientes por la fecha de
    la cuenta (la de la factura en un lote, la del gasto) y a las pagadas por la fecha en que se
    terminaron de pagar (la pestana "Facturas pagadas").
    """
    tipo = str(request.GET.get('tipo') or 'todos').strip().lower()
    estado = str(request.GET.get('estado') or 'pendientes').strip().lower()
    if tipo not in ('todos', 'compra', 'gasto'):
        return _auth_response({'ok': False, 'message': 'El tipo debe ser todos, compra o gasto.'}, status=400)
    if estado not in ('pendientes', 'pagadas', 'todos'):
        return _auth_response({'ok': False, 'message': 'El estado debe ser pendientes, pagadas o todos.'}, status=400)
    try:
        desde = date.fromisoformat(request.GET['desde']) if request.GET.get('desde') else None
        hasta = date.fromisoformat(request.GET['hasta']) if request.GET.get('hasta') else None
    except ValueError:
        return _auth_response({'ok': False, 'message': 'Las fechas no son validas.'}, status=400)
    if desde and hasta and desde > hasta:
        return _auth_response({'ok': False, 'message': '"Desde" no puede ser posterior a "Hasta".'}, status=400)

    cuentas = []
    if tipo in ('todos', 'compra'):
        base = VGCompra.objects.exclude(estado='cancelado').select_related('creado_por').prefetch_related('abonos', 'notas_credito')
        if estado in ('pendientes', 'todos'):
            pendientes = base.filter(estado_pago__in=['pendiente', 'abonada_parcial']).annotate(
                fecha_cuenta=Coalesce('fecha_factura', TruncDate('fecha_creacion')),
            )
            cuentas += [_cuenta_de_compra(c) for c in _en_rango(pendientes, 'fecha_cuenta', desde, hasta)]
        if estado in ('pagadas', 'todos'):
            pagadas = base.filter(estado_pago='pagada')
            cuentas += [_cuenta_de_compra(c) for c in _en_rango(pagadas, 'fecha_actualizacion__date', desde, hasta)]
    if tipo in ('todos', 'gasto'):
        base = VGGasto.objects.select_related('categoria', 'creado_por').prefetch_related('abonos').filter(inhabilitado=False)
        gastos = []
        if estado in ('pendientes', 'todos'):
            pendientes = base.filter(estado_pago__in=['pendiente', 'abonada_parcial'])
            gastos += list(_en_rango(pendientes, 'fecha_gasto', desde, hasta))
        if estado in ('pagadas', 'todos'):
            pagadas = base.filter(estado_pago='pagado')
            gastos += list(_en_rango(pagadas, 'fecha_actualizacion__date', desde, hasta))
        # La tasa de hoy se consulta una sola vez para todos los gastos en dolares.
        tasa_actual = obtener_tasa_actual() if any(g.moneda_origen == 'USD' for g in gastos) else None
        cuentas += [_cuenta_de_gasto(g, tasa_actual) for g in gastos]

    ahora = timezone.localtime()
    pdf = generar_pdf_cuentas_por_pagar(cuentas, tipo, estado, desde, hasta, generado_en=ahora)

    nombre = ['cuentas-por-pagar', {'pendientes': 'pendientes', 'pagadas': 'pagadas', 'todos': 'todas'}[estado]]
    if tipo != 'todos':
        nombre.append('lotes' if tipo == 'compra' else 'gastos')
    if desde and hasta:
        nombre.append(f'{desde:%Y-%m-%d}-al-{hasta:%Y-%m-%d}')
    elif desde:
        nombre.append(f'desde-{desde:%Y-%m-%d}')
    elif hasta:
        nombre.append(f'hasta-{hasta:%Y-%m-%d}')
    else:
        nombre.append(f'{ahora:%Y-%m-%d}')
    return responder_pdf(pdf, '-'.join(nombre), con_fecha=False)


@pdf_admin_o_cajera
def reporte_cuentas_por_cobrar_pdf_view(request):
    """
    PDF de cuentas por cobrar: las notas de entrega que los clientes deben (o ya pagaron), por cliente.

      estado   pendientes (por defecto: pendientes y abonadas) | pagadas | todas
      desde / hasta   opcionales, cada uno por separado; por la fecha de emision de la nota
      cliente  texto opcional: nombre y/o apellido del cliente

    Las notas anuladas nunca se incluyen (no son una cuenta por cobrar). Los montos y la tasa son
    los de la pantalla de Notas de entrega (_serialize_nota_entrega): el saldo en Bs usa la tasa con
    la que se cobraria hoy, que para el fiado de dias anteriores es la del BCV de hoy.
    """
    estado = str(request.GET.get('estado') or 'pendientes').strip().lower()
    if estado not in ('pendientes', 'pagadas', 'todas'):
        return _auth_response({'ok': False, 'message': 'El estado debe ser pendientes, pagadas o todas.'}, status=400)
    try:
        desde = date.fromisoformat(request.GET['desde']) if request.GET.get('desde') else None
        hasta = date.fromisoformat(request.GET['hasta']) if request.GET.get('hasta') else None
    except ValueError:
        return _auth_response({'ok': False, 'message': 'Las fechas no son validas.'}, status=400)
    if desde and hasta and desde > hasta:
        return _auth_response({'ok': False, 'message': '"Desde" no puede ser posterior a "Hasta".'}, status=400)
    texto_cliente = ' '.join(str(request.GET.get('cliente') or '').split())

    notas = (
        VGNotaEntrega.objects.exclude(estado='anulada')
        .select_related('cliente', 'metodo_pago', 'creado_por')
        .prefetch_related('pedidos', 'pagos')
        .order_by('fecha_emision', 'id')
    )
    if estado == 'pendientes':
        notas = notas.filter(estado__in=['pendiente_pago', 'abonada_parcial'])
    elif estado == 'pagadas':
        notas = notas.filter(estado='pagada')
    notas = _en_rango(notas, 'fecha_emision__date', desde, hasta)
    for palabra in texto_cliente.split():
        notas = notas.filter(Q(cliente__nombre__icontains=palabra) | Q(cliente__apellido__icontains=palabra))

    tasa_actual = obtener_tasa_actual()
    hoy = timezone.localdate()
    filas = []
    for nota in notas:
        datos = _serialize_nota_entrega(nota, incluir_detalle=False, tasa_pago_actual=tasa_actual)
        fecha = timezone.localtime(nota.fecha_emision).date()
        pagos = [pago for pago in nota.pagos.all() if pago.estado == 'completado']
        filas.append({
            'id': nota.id,
            'codigo': nota.codigo,
            'cliente_id': nota.cliente_id,
            'cliente': f'{nota.cliente.nombre} {nota.cliente.apellido}'.strip() if nota.cliente_id else '',
            'fecha': fecha,
            'estado': nota.estado,
            'total': datos['total'],
            'saldo': datos['saldo_pendiente'],
            'tasa': datos.get('tasa_cobro_vigente'),
            'saldo_bs': datos.get('saldo_pendiente_bs_vigente'),
            'fecha_pago': (
                timezone.localtime(max(pago.fecha_pago for pago in pagos)).date()
                if nota.estado == 'pagada' and pagos else None
            ),
            'dias': (hoy - fecha).days if nota.saldo_pendiente > 0 else None,
        })

    ahora = timezone.localtime()
    pdf = generar_pdf_cuentas_por_cobrar(filas, estado, desde, hasta, cliente=texto_cliente, generado_en=ahora)

    nombre = ['cuentas-por-cobrar', estado]
    if desde and hasta:
        nombre.append(f'{desde:%Y-%m-%d}-al-{hasta:%Y-%m-%d}')
    elif desde:
        nombre.append(f'desde-{desde:%Y-%m-%d}')
    elif hasta:
        nombre.append(f'hasta-{hasta:%Y-%m-%d}')
    else:
        nombre.append(f'{ahora:%Y-%m-%d}')
    return responder_pdf(pdf, '-'.join(nombre), con_fecha=False)


@pdf_solo_admin
def reporte_cashea_por_cobrar_pdf_view(request):
    """
    PDF de lo que Cashea nos debe: los cobros con la cuenta Cashea que todavia no estan en una
    liquidacion, con las mismas columnas que la pantalla de Cashea (tasa de registro, Bs a esa tasa,
    tasa actual y cuanto deberia pagar en Bs a la tasa actual).

      desde / hasta   opcionales, cada uno por separado; por la fecha del cobro (hora de Caracas)
    """
    try:
        desde = date.fromisoformat(request.GET['desde']) if request.GET.get('desde') else None
        hasta = date.fromisoformat(request.GET['hasta']) if request.GET.get('hasta') else None
    except ValueError:
        return _auth_response({'ok': False, 'message': 'Las fechas no son validas.'}, status=400)
    if desde and hasta and desde > hasta:
        return _auth_response({'ok': False, 'message': '"Desde" no puede ser posterior a "Hasta".'}, status=400)

    cuenta = _cuenta_cashea()
    pagos = VGPago.objects.none()
    if cuenta is not None:
        pagos = (
            pagos_pendientes_cashea().filter(metodo_pago=cuenta)
            .select_related('nota_entrega__cliente', 'creado_por')
            .order_by('fecha_pago', 'id')
        )
        pagos = _en_rango(pagos, 'fecha_pago__date', desde, hasta)

    ahora = timezone.localtime()
    tasa_obj = obtener_tasa_actual()
    tasa_actual = tasa_obj.tasa if tasa_obj else None
    filas = [_serialize_pendiente(pago, ahora.date(), tasa_actual) for pago in pagos]

    pdf = generar_pdf_cashea_por_cobrar(filas, desde, hasta, tasa_actual=tasa_actual, generado_en=ahora)
    nombre = ['cashea-por-cobrar']
    if desde and hasta:
        nombre.append(f'{desde:%Y-%m-%d}-al-{hasta:%Y-%m-%d}')
    elif desde:
        nombre.append(f'desde-{desde:%Y-%m-%d}')
    elif hasta:
        nombre.append(f'hasta-{hasta:%Y-%m-%d}')
    else:
        nombre.append(f'{ahora:%Y-%m-%d}')
    return responder_pdf(pdf, '-'.join(nombre), con_fecha=False)


@pdf_solo_admin
def reporte_inventario_general_pdf_view(request):
    """
    PDF del inventario general: ingredientes y/o utensilios y equipos, con el mismo filtro que la
    pantalla «Todo el inventario» (tipo, categoria y texto; ver activos_views.filas_inventario_general).
    Cada tipo va en su bloque con su subtotal; los valores no se mezclan en un solo total.
    """
    tipo = (request.GET.get('tipo') or 'todo').strip().lower()
    if tipo not in ('todo', 'ingredientes', 'utensilios'):
        return _auth_response({'ok': False, 'message': 'El tipo debe ser todo, ingredientes o utensilios.'}, status=400)
    ingredientes, utensilios = filas_inventario_general(request.GET)

    partes = []
    categoria = (request.GET.get('categoria') or '').strip().lower()
    if categoria == 'sin':
        partes.append('Sin categoría')
    elif categoria[:2] in ('i:', 'a:'):
        modelo = VGCategoriaIngrediente if categoria.startswith('i:') else VGCategoriaActivo
        try:
            partes.append(f'Categoría: {modelo.objects.get(pk=int(categoria[2:])).nombre}')
        except (ValueError, modelo.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'La categoría no existe.'}, status=400)
    texto = ' '.join((request.GET.get('q') or '').split())
    if texto:
        partes.append(f'Búsqueda: {texto}')

    ahora = timezone.localtime()
    pdf = generar_pdf_inventario_general(
        ingredientes, utensilios, tipo=tipo, subtitulo=' · '.join(partes) or None, generado_en=ahora,
    )
    nombre = {'todo': 'inventario-general', 'ingredientes': 'inventario-ingredientes', 'utensilios': 'utensilios-y-equipos'}[tipo]
    return responder_pdf(pdf, nombre, ahora)


@pdf_solo_admin
def comprobante_entrega_activo_pdf_view(request, movimiento_id):
    """Comprobante imprimible de una entrega de dotacion a un empleado (VGMovimientoActivo tipo 'entrega')."""
    try:
        movimiento = VGMovimientoActivo.objects.select_related('activo_ref__categoria', 'creado_por').get(
            pk=movimiento_id, tipo='entrega',
        )
    except VGMovimientoActivo.DoesNotExist:
        return _auth_response({'ok': False, 'message': 'La entrega no existe.'}, status=404)

    activo = movimiento.activo_ref
    entregador = movimiento.creado_por
    pdf = generar_pdf_comprobante_entrega({
        'codigo': movimiento.codigo_comprobante,
        'fecha': timezone.localtime(movimiento.fecha_creacion),
        'receptor': movimiento.receptor,
        'articulo': activo.nombre,
        'categoria': activo.categoria.nombre if activo.categoria_id else '',
        'cantidad': abs(movimiento.delta),
        'motivo': movimiento.motivo,
        'entregado_por': (entregador.get_full_name() or entregador.username) if entregador else '',
    }, generado_en=timezone.localtime())
    return responder_pdf(pdf, f'comprobante-{movimiento.codigo_comprobante}', con_fecha=False)


@pdf_solo_admin
def reporte_inventario_movimientos_pdf_view(request):
    """
    PDF de los movimientos del inventario (ingredientes y utensilios) de un rango de fechas, con el mismo
    filtro que la pantalla «Movimientos del inventario» (origen, tipo, texto y receptor): el resumen por
    articulo y el detalle de cada movimiento. Ver inventario_movimientos_views.
    """
    try:
        p = leer_parametros(request.GET)
    except ParametrosInvalidos as error:
        return _auth_response({'ok': False, 'message': str(error)}, status=400)

    resumen = resumen_por_articulo(p)
    detalle, total = detalle_movimientos(p, limite=1500)
    for fila in detalle:
        fila['fecha'] = timezone.localtime(fila['fecha'])

    partes = []
    if p['origen'] != 'todo':
        partes.append({'utensilios': 'Solo utensilios y equipos', 'ingredientes': 'Solo ingredientes'}[p['origen']])
    if p['tipo']:
        partes.append(f"Movimiento: {p['tipo']}")
    if p['q']:
        partes.append(f"Artículo: {p['q']}")
    if p['receptor']:
        partes.append(f"Recibió: {p['receptor']}")

    ahora = timezone.localtime()
    pdf = generar_pdf_inventario_movimientos(
        resumen, detalle, total, p['desde'], p['hasta'], totales_ajustes=valor_ajustes_periodo(p), filtros=' · '.join(partes), generado_en=ahora,
    )
    return responder_pdf(
        pdf, f"movimientos-inventario-{p['desde']:%Y-%m-%d}-al-{p['hasta']:%Y-%m-%d}", con_fecha=False,
    )


@pdf_solo_admin
def reporte_conciliacion_bancaria_pdf_view(request):
    """
    PDF de la conciliacion de movimientos del banco de UNA cuenta en un rango (un dia, varios o un mes):
    resumen por estado, lo que no coincide, lo que falta por revisar, lo registrado en el sistema que no
    aparece en el banco, comisiones por dia, POS por dia y (conciliados=1, por defecto) el detalle de lo
    conciliado. Mismos datos que la pantalla de Conciliacion de movimientos.
    """
    cuenta, rango = _cuenta_valida(request.GET.get('cuenta')), _rango(request.GET)
    if cuenta is None or rango is None:
        return _auth_response({'ok': False, 'message': 'Indica la cuenta y un rango de fechas válido.'}, status=400)
    desde, hasta = rango

    movs = list(
        VGMovimientoBancario.objects.filter(cuenta_bancaria=cuenta, fecha__date__gte=desde, fecha__date__lte=hasta)
        .order_by('fecha', 'id')
    )
    vinculos = list(VGConciliacionMovimiento.objects.filter(movimiento__in=movs).exclude(estado='rechazado'))
    etiquetas = _etiquetas_origenes(vinculos)
    por_mov = {}
    for v in sorted(vinculos, key=lambda v: -v.puntaje):
        por_mov.setdefault(v.movimiento_id, []).append(v)

    def _etiqueta(v):
        return etiquetas.get((v.origen_tipo, v.origen_id), f'{v.get_origen_tipo_display()} #{v.origen_id}')

    sin_coincidencia, por_revisar, conciliados, dias_comision = [], [], [], {}
    for m in movs:
        fecha = timezone.localtime(m.fecha).replace(tzinfo=None)
        lista = por_mov.get(m.id, [])
        if m.clase == 'comision' and m.estado != 'ignorado':
            dia = dias_comision.setdefault(fecha.date(), {'banco': 0, 'sistema': None, 'diferencia': None, 'estados': set()})
            dia['banco'] += m.monto
            dia['estados'].add(m.estado)
            if lista:
                dia['sistema'], dia['diferencia'] = lista[0].monto_sistema, lista[0].diferencia
        if m.estado == 'sin_coincidencia':
            sin_coincidencia.append({
                'fecha': fecha, 'referencia': m.referencia, 'descripcion': m.descripcion, 'tipo': m.tipo,
                'monto': m.monto, 'observacion': m.observacion,
            })
        elif m.estado == 'por_revisar' and lista:
            sugerido = lista[0]
            por_revisar.append({
                'fecha': fecha, 'referencia': m.referencia, 'descripcion': m.descripcion, 'monto': m.monto,
                'sugerido': _etiqueta(sugerido), 'diferencia': sugerido.diferencia, 'nota': sugerido.nota,
            })
        elif m.estado == 'conciliado':
            confirmados = [v for v in lista if v.estado == 'confirmado']
            conciliados.append({
                'fecha': fecha, 'referencia': m.referencia, 'descripcion': m.descripcion, 'tipo': m.tipo,
                'monto': m.monto,
                'con': (
                    ' + '.join(_etiqueta(v) for v in confirmados)
                    + (' (suma del día)' if confirmados[0].metodo == 'comision_dia' else '')
                ) if confirmados else '',
            })

    no_banco = [
        {'fecha': f['candidato'].fecha, 'sentido': f['sentido'], 'etiqueta': f['candidato'].etiqueta,
         'referencia': f['candidato'].extra.get('referencia_original', ''), 'monto': f['candidato'].monto}
        for f in conciliacion.registros_sin_movimiento(cuenta, desde, hasta)
    ]
    comisiones = [
        {
            'dia': dia, 'banco': d['banco'], 'sistema': d['sistema'], 'diferencia': d['diferencia'],
            'estado': 'Conciliado' if d['estados'] == {'conciliado'} else ('Sin gasto' if d['sistema'] is None else 'Por revisar'),
        }
        for dia, d in sorted(dias_comision.items())
    ]

    ESTADOS_DIA = {'cerrado': 'Cerrado', 'pendiente': 'Pendiente', 'listo': 'Listo para cerrar', 'sin_movimientos': 'Sin movimientos'}
    dias_cierre, _resumen_cierres = conciliacion.listar_cierres(cuenta, desde, hasta)
    cierres = [
        {
            'fecha': d['fecha'], 'estado': ESTADOS_DIA[d['estado']], 'total': d['total'], 'conciliados': d['conciliados'],
            'creditos': d['creditos'], 'debitos': d['debitos'], 'saldo_final': d['saldo_final'],
            'continuidad': {True: 'Cuadra', False: 'No cuadra'}.get(d['continuidad'], '—'),
            'cerrado_por': (d['cierre'].creado_por.get_full_name() or d['cierre'].creado_por.username)
            if d['cierre'] and d['cierre'].creado_por else '',
        }
        for d in dias_cierre
    ]

    ahora = timezone.localtime()
    pdf = generar_pdf_conciliacion_bancaria(
        cuenta, desde, hasta, conciliacion.resumen_movimientos(cuenta, desde, hasta), sin_coincidencia, por_revisar,
        conciliados, no_banco, comisiones, conciliacion.resumen_pos(cuenta, desde, hasta),
        generado_en=ahora, incluir_conciliados=request.GET.get('conciliados', '1') != '0', cierres=cierres,
    )
    nombre_cuenta = cuenta.lower().replace(' ', '-')
    return responder_pdf(pdf, f'conciliacion-{nombre_cuenta}-{desde:%Y-%m-%d}-al-{hasta:%Y-%m-%d}', con_fecha=False)

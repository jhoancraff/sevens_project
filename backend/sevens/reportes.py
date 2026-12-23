"""
Agregaciones de solo lectura para el modulo de Contabilidad. Cada reporte nuevo
agrega una funcion aqui que lee de las tablas operativas existentes (VGPago,
VGPedido, VGCompra, ...) sin duplicar datos en tablas de reporte aparte.
"""
import calendar
from datetime import date, time, timedelta
from decimal import Decimal

from django.db.models import F, OuterRef, Q, Subquery, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from .cashea_saldos import pagos_pendientes_cashea
from .lotes_pos import monto_bs_pago
from .models import (
    VGLotePOS,
    VGAbonoCompra,
    VGAdelantoCompra,
    VGReintegroAdelantoCompra,
    VGAbonoGasto,
    VGCierreCaja,
    VGConsignacionCaja,
    VGIngresoExtra,
    VGLiquidacionCashea,
    VGMetodoPago,
    VGMovimientoCuentaManual,
    VGNotaCredito,
    VGNotaEntrega,
    VGPago,
    VGTasaCambio,
    VGTransferenciaCuenta,
)


def tasa_para_fecha(fecha):
    """Tasa BCV vigente en `fecha`: la ultima conocida en o antes de ese dia (o None si no hay ninguna)."""
    fila = VGTasaCambio.objects.filter(fecha__lte=fecha).order_by('-fecha').first()
    return fila.tasa if fila else None


def totales_pagos_por_metodo(fecha):
    """
    Lista de {id, nombre, es_efectivo, moneda, ventas, ingresos_extra, total,
    total_bs} por cada metodo de pago activo, con lo cobrado (VGPago
    completados) en `fecha`. Un metodo desactivado que igual tuvo movimiento
    ese dia se incluye tambien, para no ocultar historico.

    `total` = `ventas` + `ingresos_extra`: las propinas y "pagos extra"
    (VGIngresoExtra) de ese metodo ese dia se suman al total de la cuenta
    igual que una venta — es la misma plata que entro por ahi, solo que no
    vino de un VGPago. `ventas` e `ingresos_extra` quedan aparte para poder
    mostrar el detalle (ver reporte_cuadre_caja_view). Todo siempre en USD
    (asi se guardan los montos).

    Para un metodo en bolivares (moneda='VES'), `total_bs` NO es `total *
    tasa_de_fecha` — cada VGPago se convierte con SU PROPIA tasa congelada
    (pago.tasa_cambio_referencia), que nota_entrega_abono_view/
    factura_abono_view sellan con el BCV del dia en que ese pago en concreto
    se registro (ver esas vistas: para una nota/factura pendiente en
    bolivares, se cobra al valor del dolar del dia del cobro, no al del dia
    en que se emitio, para que el fiado no pierda valor mientras esta
    pendiente). Si el documento (nota_entrega/factura) no tiene tasa propia
    en el pago (dato viejo previo a este cambio), se cae a la tasa congelada
    del documento, y en ultimo caso a la de `fecha`. Los ingresos extra usan
    su propia tasa (o la de `fecha`) igual que siempre: por diseño siempre se
    registran el mismo dia que aparecen aca (ver VGIngresoExtra), asi que no
    hay tasa vieja de la que arrastrar un desfase. `total_bs` es None solo si
    algun pago en bolivares de ese metodo ese dia no tiene ninguna tasa
    resoluble (ni la propia, ni la del documento, ni la de `fecha`).
    """
    tasa_fecha = tasa_para_fecha(fecha)

    metodos_por_id = {
        metodo.id: {
            'id': metodo.id,
            'nombre': metodo.nombre,
            'es_efectivo': metodo.es_efectivo,
            'moneda': metodo.moneda,
            'cuenta_bancaria': metodo.cuenta_bancaria,
            'es_cashea': metodo.es_cashea,
            'ventas': Decimal('0'),
            'ingresos_extra': Decimal('0'),
            'ventas_bs': Decimal('0'),
            '_bs_incompleto': False,
        }
        for metodo in VGMetodoPago.objects.filter(activo=True)
    }

    def _metodo_entry(metodo_id, nombre, es_efectivo, moneda, cuenta_bancaria='', es_cashea=False):
        if metodo_id not in metodos_por_id:
            metodos_por_id[metodo_id] = {
                'id': metodo_id,
                'nombre': nombre,
                'es_efectivo': es_efectivo,
                'moneda': moneda,
                'cuenta_bancaria': cuenta_bancaria,
                # Cashea no es dinero recibido: es lo que Cashea financió y todavía debe.
                'es_cashea': es_cashea,
                'ventas': Decimal('0'),
                'ingresos_extra': Decimal('0'),
                'ventas_bs': Decimal('0'),
                '_bs_incompleto': False,
            }
        return metodos_por_id[metodo_id]

    pagos = (
        VGPago.objects
        .filter(fecha_pago__date=fecha, estado='completado')
        .select_related('metodo_pago', 'nota_entrega', 'factura')
    )
    for pago in pagos:
        metodo = pago.metodo_pago
        entry = _metodo_entry(
            metodo.id, metodo.nombre, metodo.es_efectivo, metodo.moneda, metodo.cuenta_bancaria, metodo.es_cashea,
        )
        entry['ventas'] += pago.monto
        if metodo.moneda == 'VES':
            monto_bs = monto_bs_pago(pago)
            if monto_bs is not None:
                entry['ventas_bs'] += monto_bs
            else:
                entry['_bs_incompleto'] = True

    # El cuadre de caja es lo que se vendio / entro por ventas: un "ingreso no
    # facturado" (deposito directo a una cuenta, ver VGIngresoExtra.TIPOS) no es
    # venta, solo cuenta en disponibilidad por cuenta y flujo bancario.
    ingresos_extra_dia = (
        VGIngresoExtra.objects.vigentes().filter(fecha_creacion__date=fecha)
        .exclude(tipo='ingreso_no_facturado')
        .select_related('metodo_pago')
    )
    for ingreso in ingresos_extra_dia:
        metodo = ingreso.metodo_pago
        entry = _metodo_entry(
            metodo.id, metodo.nombre, metodo.es_efectivo, metodo.moneda, metodo.cuenta_bancaria, metodo.es_cashea,
        )
        entry['ingresos_extra'] += ingreso.monto
        if metodo.moneda == 'VES':
            # Igual que con los VGPago de arriba: cada ingreso extra congela su
            # propia tasa al registrarse (ver ingresos_extra_view) — se usa esa,
            # no la de `fecha`, para que el monto en bolivares coincida con lo
            # que la cajera de verdad contó, incluso si el BCV se refrescó otra
            # vez mas tarde ese mismo dia.
            tasa_ingreso = ingreso.tasa_cambio_referencia or tasa_fecha
            if tasa_ingreso:
                entry['ventas_bs'] += (ingreso.monto * tasa_ingreso).quantize(Decimal('0.01'))
            else:
                entry['_bs_incompleto'] = True

    for metodo in metodos_por_id.values():
        metodo['total'] = metodo['ventas'] + metodo['ingresos_extra']
        metodo['total_bs'] = metodo['ventas_bs'] if (metodo['moneda'] == 'VES' and not metodo['_bs_incompleto']) else None
        del metodo['ventas_bs']
        del metodo['_bs_incompleto']

    return sorted(metodos_por_id.values(), key=lambda item: item['nombre'])


def resumen_ventas_rango(desde, hasta):
    """
    Total vendido del rango (Notas de Entrega emitidas entre `desde` y
    `hasta` inclusive, pendientes y pagadas por igual) frente a lo que de
    verdad entro al banco (ver totales_pagos_por_metodo) — para poder
    explicar la diferencia. Generaliza lo que antes era resumen_ventas_dia
    (un dia es sencillamente el caso desde == hasta) para que el cuadre de
    caja diario y el cuadre por rango compartan la misma logica.

    - `total_pendiente` es el fiado generado DENTRO del rango nomás: notas
      emitidas en [desde, hasta] que todavia no se terminan de cobrar (no
      arrastra el pendiente de fechas anteriores al rango — ver
      detalle_cuentas_por_cobrar_rango). Si el banco subio MENOS que
      `total_vendido`, la explicacion mas probable es que parte de esa venta
      quedo fiada.
    - `cuentas_cobradas_hoy` es el recaudo DENTRO del rango de notas emitidas
      en una fecha ANTERIOR al rango (el pendiente de antes que se cobro
      ahora) — ese monto sale del acumulado de `total_pendiente` de su propio
      periodo (porque su saldo_pendiente ya bajo) y se reporta aca en vez de
      sumarse a `total_vendido`: esa venta ya se conto el dia que se emitio
      la nota, contarla otra vez aca la duplicaria.
    - `total_propinas_excedentes` es dinero que SI entro al banco en el rango
      (via VGIngresoExtra) pero que NO es venta — si el banco subio MAS que
      `total_vendido`, esta es la explicacion mas probable. Nunca se suma a
      `total_vendido` a proposito, para no inflar la venta real.
    - `total_devuelto` suma el `monto` de toda VGNotaCredito emitida en el
      rango, sin importar tipo_resolucion — es informativo (cuanto se
      devolvio/ajusto en total), no se resta de `total_vendido` ni de ningun
      otro campo de aqui: cada tipo_resolucion ya decide por su cuenta si
      afecta el banco/caja (ver VGPago.anulado_por_nota_credito en
      devoluciones_views.py) o el propio total_vendido (ajuste_parcial baja
      el total de la VGNotaEntrega directamente, asi que ya se refleja solo).
    """
    total_vendido = (
        VGNotaEntrega.objects
        .filter(fecha_emision__date__gte=desde, fecha_emision__date__lte=hasta)
        .aggregate(total=Sum('total'))
        .get('total')
    ) or Decimal('0')

    total_pendiente = (
        VGNotaEntrega.objects
        .filter(fecha_emision__date__gte=desde, fecha_emision__date__lte=hasta)
        .aggregate(total=Sum('saldo_pendiente'))
        .get('total')
    ) or Decimal('0')

    total_propinas_excedentes = (
        VGIngresoExtra.objects.vigentes()
        .filter(fecha_creacion__date__gte=desde, fecha_creacion__date__lte=hasta)
        .exclude(tipo='ingreso_no_facturado')
        .aggregate(total=Sum('monto'))
        .get('total')
    ) or Decimal('0')

    cuentas_cobradas_hoy = (
        VGPago.objects
        .filter(fecha_pago__date__gte=desde, fecha_pago__date__lte=hasta, estado='completado', nota_entrega__isnull=False)
        .exclude(nota_entrega__fecha_emision__date__gte=desde, nota_entrega__fecha_emision__date__lte=hasta)
        .aggregate(total=Sum('monto'))
        .get('total')
    ) or Decimal('0')

    total_devuelto = (
        VGNotaCredito.objects
        .filter(fecha_emision__date__gte=desde, fecha_emision__date__lte=hasta)
        .aggregate(total=Sum('monto'))
        .get('total')
    ) or Decimal('0')

    return {
        'total_vendido': total_vendido,
        'total_pendiente': total_pendiente,
        'total_propinas_excedentes': total_propinas_excedentes,
        'cuentas_cobradas_hoy': cuentas_cobradas_hoy,
        'total_devuelto': total_devuelto,
    }


def detalle_ventas_rango(desde, hasta):
    """
    Detalle fila por fila de cada Nota de Entrega emitida entre `desde` y
    `hasta` inclusive — el desglose de "Total vendido" (ver
    resumen_ventas_rango): para saber exactamente que notas se hicieron,
    cuanto es en dolares, cuanto se pago en bolivares (si aplica), con que
    metodo, en que banco (VGMetodoPago.cuenta_bancaria) y con que
    referencia. Un dia individual es sencillamente el caso desde == hasta.

    Una nota puede tener varios pagos (abonos parciales) o ninguno todavia
    (pendiente); se listan todos los pagos completados de esa nota, sin
    importar el dia en que se cobraron (una nota del rango solo puede tener
    pagos de esa fecha en adelante, nunca de antes).
    """
    notas = (
        VGNotaEntrega.objects
        .filter(fecha_emision__date__gte=desde, fecha_emision__date__lte=hasta)
        .select_related('cliente')
        .prefetch_related('pagos__metodo_pago')
        .order_by('fecha_emision')
    )

    resultado = []
    for nota in notas:
        pagos = []
        for pago in nota.pagos.all():
            if pago.estado != 'completado':
                continue
            metodo = pago.metodo_pago
            monto_bs = None
            tasa = None
            if metodo.moneda == 'VES':
                tasa = pago.tasa_cambio_referencia or nota.tasa_cambio_referencia
                if tasa:
                    monto_bs = (pago.monto * tasa).quantize(Decimal('0.01'))
            pagos.append({
                'id': pago.id,
                'monto': pago.monto,
                'monto_bs': monto_bs,
                # Tasa (Bs/$) con la que se convirtio este pago: solo en metodos en bolivares.
                'tasa': tasa,
                'metodo_pago_id': metodo.id,
                'metodo_pago_nombre': metodo.nombre,
                'metodo_pago_moneda': metodo.moneda,
                'cuenta_bancaria': metodo.cuenta_bancaria,
                'referencia': pago.referencia,
                'fecha_pago': pago.fecha_pago,
            })
        resultado.append({
            'id': nota.id,
            'codigo': nota.codigo,
            'cliente': nota.cliente.nombre if nota.cliente_id else '',
            'total': nota.total,
            'moneda': nota.moneda,
            'estado': nota.estado,
            'saldo_pendiente': nota.saldo_pendiente,
            'fecha_emision': nota.fecha_emision,
            'pagos': pagos,
        })
    return resultado


def detalle_cuentas_por_cobrar_rango(desde, hasta):
    """
    Detalle fila por fila de "Pendiente por cobrar" (ver
    resumen_ventas_rango): las Notas de Entrega emitidas entre `desde` y
    `hasta` inclusive que todavia tienen saldo pendiente — solo el fiado
    generado dentro del rango, no lo arrastrado de fechas anteriores. Un dia
    individual es sencillamente el caso desde == hasta.

    Este reporte es un registro HISTORICO de lo que se generó en el periodo,
    no una proyección de cuánto habría que cobrar hoy — `tasa_cambio_referencia`
    es la tasa BCV que se congeló al EMITIR cada nota (la misma que se le
    cotizó al cliente ese día), no la de hoy. El recálculo a la tasa vigente
    (para saber cuánto cobrar de verdad si el fiado sigue pendiente) sólo
    corresponde en el momento de cobrar — ver
    nota_entrega_abono_view/_tasa_conversion_vigente en facturacion_views.py.
    """
    notas = (
        VGNotaEntrega.objects
        .filter(fecha_emision__date__gte=desde, fecha_emision__date__lte=hasta, saldo_pendiente__gt=0)
        .select_related('cliente')
        .order_by('fecha_emision')
    )
    return [
        {
            'id': nota.id,
            'codigo': nota.codigo,
            'cliente': nota.cliente.nombre if nota.cliente_id else '',
            'total': nota.total,
            'saldo_pendiente': nota.saldo_pendiente,
            'moneda': nota.moneda,
            'tasa_cambio_referencia': nota.tasa_cambio_referencia,
            'estado': nota.estado,
            'fecha_emision': nota.fecha_emision,
        }
        for nota in notas
    ]


def detalle_cuentas_cobradas_rango(desde, hasta):
    """
    Detalle fila por fila de "Cuentas cobradas" (ver resumen_ventas_rango):
    pagos entre `desde` y `hasta` inclusive contra una Nota de Entrega
    emitida en una fecha ANTERIOR al rango — el pendiente de antes que se
    cobro ahora. Un dia individual es sencillamente el caso desde == hasta.

    Para una nota en bolivares, muestra la diferencia entre lo que hubiera
    sido en bolivares a la tasa del dia en que se emitio (`bs_a_tasa_emision`)
    y lo que realmente se cobro a la tasa vigente al momento del pago
    (`bs_a_tasa_cobro`) — la plata sigue siendo el mismo monto en dolares (la
    deuda nunca cambia), pero como el bolivar se devalua mientras el fiado
    esta pendiente, el monto en bolivares que hay que cobrar sube (ver
    nota_entrega_abono_view). Para una nota pagada directo en dolares no
    aplica ninguna tasa (las claves `*_bs`/`tasa_*`/`diferencia_bs` quedan en
    None).
    """
    pagos = (
        VGPago.objects
        .filter(fecha_pago__date__gte=desde, fecha_pago__date__lte=hasta, estado='completado', nota_entrega__isnull=False)
        .exclude(nota_entrega__fecha_emision__date__gte=desde, nota_entrega__fecha_emision__date__lte=hasta)
        .select_related('nota_entrega__cliente', 'metodo_pago')
        .order_by('fecha_pago')
    )

    resultado = []
    for pago in pagos:
        nota = pago.nota_entrega
        metodo = pago.metodo_pago

        tasa_emision = None
        tasa_cobro = None
        bs_a_tasa_emision = None
        bs_a_tasa_cobro = None
        diferencia_bs = None
        if nota.moneda == 'VES':
            tasa_emision = nota.tasa_cambio_referencia
            tasa_cobro = pago.tasa_cambio_referencia
            if tasa_emision:
                bs_a_tasa_emision = (pago.monto * tasa_emision).quantize(Decimal('0.01'))
            if tasa_cobro:
                bs_a_tasa_cobro = (pago.monto * tasa_cobro).quantize(Decimal('0.01'))
            if bs_a_tasa_emision is not None and bs_a_tasa_cobro is not None:
                diferencia_bs = bs_a_tasa_cobro - bs_a_tasa_emision

        resultado.append({
            'pago_id': pago.id,
            'nota_id': nota.id,
            'nota_codigo': nota.codigo,
            'cliente': nota.cliente.nombre if nota.cliente_id else '',
            'monto': pago.monto,
            'moneda': nota.moneda,
            'fecha_emision_nota': nota.fecha_emision,
            'fecha_pago': pago.fecha_pago,
            'tasa_emision': tasa_emision,
            'tasa_cobro': tasa_cobro,
            'bs_a_tasa_emision': bs_a_tasa_emision,
            'bs_a_tasa_cobro': bs_a_tasa_cobro,
            'diferencia_bs': diferencia_bs,
            'metodo_pago_nombre': metodo.nombre,
            'cuenta_bancaria': metodo.cuenta_bancaria,
            'referencia': pago.referencia,
        })
    return resultado


def desglose_caja_por_moneda(fecha):
    """
    Agrupa lo cobrado en `fecha` (mismo criterio que totales_pagos_por_metodo)
    en las 4 combinaciones que le interesan a un cierre de caja: moneda
    (USD/VES) x tipo (fisico/digital, segun VGMetodoPago.es_efectivo) — para
    poder darle a alguien un desglose tipo "cuanto entro en bolivares en
    digital, cuanto en bolivares en fisico, cuanto en dolares en fisico y
    cuanto en dolares en digital", igual que se clasifica cada cuenta
    (nota de entrega/pre-factura/factura) por su metodo de pago.

    Los baldes en bolivares llevan total_usd (el monto tal cual se guarda en
    VGPago) y total_bs (la suma de cada pago ya convertido con SU tasa
    congelada — ver totales_pagos_por_metodo — no con la de `fecha`; None si
    algun metodo de ese balde no tiene ninguna tasa resoluble ese dia). Los
    baldes en dolares no necesitan conversion.
    """
    buckets = {
        'bs_fisico': {'total_usd': Decimal('0'), 'total_bs': Decimal('0'), '_falta_tasa': False},
        'bs_digital': {'total_usd': Decimal('0'), 'total_bs': Decimal('0'), '_falta_tasa': False},
        'usd_fisico': {'total_usd': Decimal('0')},
        'usd_digital': {'total_usd': Decimal('0')},
        # Lo que Cashea financió ese día: se vendió, pero NO es dinero recibido todavía.
        'cashea': {'total_usd': Decimal('0')},
    }

    for metodo in totales_pagos_por_metodo(fecha):
        if metodo.get('es_cashea'):
            buckets['cashea']['total_usd'] += metodo['total']
            continue
        if metodo['moneda'] == 'VES':
            clave = 'bs_fisico' if metodo['es_efectivo'] else 'bs_digital'
            buckets[clave]['total_usd'] += metodo['total']
            if metodo['total_bs'] is not None:
                buckets[clave]['total_bs'] += metodo['total_bs']
            else:
                buckets[clave]['_falta_tasa'] = True
        else:
            clave = 'usd_fisico' if metodo['es_efectivo'] else 'usd_digital'
            buckets[clave]['total_usd'] += metodo['total']

    for clave in ('bs_fisico', 'bs_digital'):
        if buckets[clave].pop('_falta_tasa'):
            buckets[clave]['total_bs'] = None

    return buckets


def cashea_por_cobrar_total():
    """
    Lo que Cashea nos debe HOY: los cobros con Cashea todavía sin liquidar, de cualquier
    fecha. No es dinero disponible; los reportes de «por cobrar» lo muestran aparte de
    las deudas de los clientes para que no parezca que no se debe nada.
    """
    pendientes = pagos_pendientes_cashea()
    total = pendientes.aggregate(total=Sum(F('monto') - F('cashea_abonado_usd')))['total'] or Decimal('0')
    return {'total_usd': total.quantize(Decimal('0.01')), 'cantidad': pendientes.count()}


def _movimientos_adelantos(fecha_inicio=None, fecha_fin=None):
    adelantos = VGAdelantoCompra.objects.exclude(estado='anulado')
    reintegros = VGReintegroAdelantoCompra.objects.all()
    if fecha_inicio is not None:
        adelantos = adelantos.filter(fecha_pago__gte=fecha_inicio)
        reintegros = reintegros.filter(fecha_pago__gte=fecha_inicio)
    if fecha_fin is not None:
        adelantos = adelantos.filter(fecha_pago__lte=fecha_fin)
        reintegros = reintegros.filter(fecha_pago__lte=fecha_fin)
    return (('salida', adelantos), ('entrada', reintegros))


def gastos_efectivo_dia(fecha):
    """Suma de VGAbonoGasto pagados en `fecha` (fecha_abono, el dia real del pago) con un metodo que cuenta como efectivo fisico."""
    total = (
        VGAbonoGasto.objects
        .filter(fecha_abono=fecha, metodo_pago__es_efectivo=True, gasto__inhabilitado=False)
        .aggregate(total=Sum('monto'))
        .get('total')
    )
    return total or Decimal('0')


def _movimientos_cuentas_manuales(fecha_inicio=None, fecha_fin=None):
    movimientos = VGMovimientoCuentaManual.objects.filter(anulado_en__isnull=True, cuenta__anulado_en__isnull=True)
    if fecha_inicio is not None:
        movimientos = movimientos.filter(fecha_pago__gte=fecha_inicio)
    if fecha_fin is not None:
        movimientos = movimientos.filter(fecha_pago__lte=fecha_fin)
    return (
        ('salida', movimientos.filter(
            Q(tipo=VGMovimientoCuentaManual.DESEMBOLSO)
            | Q(tipo=VGMovimientoCuentaManual.ABONO, cuenta__direccion='pagar'),
        )),
        ('entrada', movimientos.filter(tipo=VGMovimientoCuentaManual.ABONO, cuenta__direccion='cobrar')),
    )


def efectivo_esperado_dia(fecha):
    """
    Efectivo fisico que deberia haber en caja al final de `fecha`: lo cobrado en efectivo
    (VGPago) mas las propinas/pagos extra (VGIngresoExtra) cobrados en efectivo, menos lo
    pagado en efectivo por gastos operativos (VGAbonoGasto) — si una propina en efectivo no
    se suma aqui (o un gasto no se resta), el cierre marcaria una diferencia fantasma con lo
    que en verdad hay contado en la caja fisica.
    """
    ingresos = (
        VGPago.objects
        .filter(fecha_pago__date=fecha, estado='completado', metodo_pago__es_efectivo=True)
        .aggregate(total=Sum('monto'))
        .get('total')
    ) or Decimal('0')
    ingresos_extra = (
        VGIngresoExtra.objects.vigentes()
        .filter(fecha_creacion__date=fecha, metodo_pago__es_efectivo=True)
        .exclude(tipo='ingreso_no_facturado')
        .aggregate(total=Sum('monto'))
        .get('total')
    ) or Decimal('0')
    efecto_movimientos = sum(
        (1 if tipo == 'entrada' else -1) * (
            movimientos.filter(metodo_pago__es_efectivo=True).aggregate(total=Sum('monto'))['total'] or Decimal('0')
        )
        for tipo, movimientos in (*_movimientos_adelantos(fecha, fecha), *_movimientos_cuentas_manuales(fecha, fecha))
    )
    return ingresos + ingresos_extra - gastos_efectivo_dia(fecha) + efecto_movimientos


def efectivo_esperado_por_moneda(fecha):
    """
    El efectivo esperado de `fecha` (mismo criterio que efectivo_esperado_dia: cobros
    y propinas/extra en efectivo menos gastos pagados en efectivo) separado por
    moneda — lo que debe haber fisicamente en la gaveta en dolares y en bolivares.

      - usd: efectivo de metodos en dolares (cobros + extras − gastos pagados con ellos).
      - bs: efectivo de metodos en bolivares, en bolivares REALES: cada cobro a su
        tasa congelada (nunca la de hoy) y cada gasto pagado en bs por el mismo monto
        de bolivares con que se registro. None si algun movimiento no tiene tasa.
      - bs_en_usd: lo mismo que `bs` pero en dolares (la parte del efectivo esperado
        que viene de metodos en bolivares), para que usd + bs_en_usd == efectivo_esperado_dia.
    """
    usd = Decimal('0')
    bs = Decimal('0')
    bs_en_usd = Decimal('0')
    falta_tasa = False
    gastos_usd = Decimal('0')
    gastos_bs = Decimal('0')

    for metodo in totales_pagos_por_metodo(fecha):
        if not metodo['es_efectivo']:
            continue
        if metodo['moneda'] == 'VES':
            bs_en_usd += metodo['total']
            if metodo['total_bs'] is None:
                falta_tasa = True
            else:
                bs += metodo['total_bs']
        else:
            usd += metodo['total']

    for abono in (
        VGAbonoGasto.objects
        .filter(fecha_abono=fecha, metodo_pago__es_efectivo=True, gasto__inhabilitado=False)
        .select_related('metodo_pago')
    ):
        if abono.metodo_pago.moneda == 'VES':
            tasa = abono.tasa_cambio_referencia or tasa_para_fecha(fecha)
            bs_en_usd -= abono.monto
            gastos_usd += abono.monto
            if tasa:
                monto_bs = (abono.monto * tasa).quantize(Decimal('0.01'))
                bs -= monto_bs
                gastos_bs += monto_bs
            else:
                falta_tasa = True
        else:
            usd -= abono.monto
            gastos_usd += abono.monto

    for tipo, movimientos in (*_movimientos_adelantos(fecha, fecha), *_movimientos_cuentas_manuales(fecha, fecha)):
        signo = 1 if tipo == 'entrada' else -1
        for movimiento in movimientos.filter(metodo_pago__es_efectivo=True):
            if movimiento.moneda == 'VES':
                bs += signo * movimiento.importe
                bs_en_usd += signo * movimiento.monto
            else:
                usd += signo * movimiento.monto

    return {
        'usd': usd,
        'bs': None if falta_tasa else bs,
        'bs_en_usd': bs_en_usd,
        'gastos_usd': gastos_usd,
        'gastos_bs': None if falta_tasa else gastos_bs,
    }


def total_consignado(fecha):
    total = (
        VGConsignacionCaja.objects
        .filter(fecha=fecha)
        .aggregate(total=Sum('monto'))
        .get('total')
    )
    return total or Decimal('0')


def _rango_fechas(desde, hasta):
    fecha = desde
    while fecha <= hasta:
        yield fecha
        fecha += timedelta(days=1)


def resumen_cuadre_caja_rango(desde, hasta):
    """
    Cuadre de caja para un rango de fechas (`desde`/`hasta` inclusive):
    recorre cada dia reusando exactamente la misma logica del cuadre diario
    (totales_pagos_por_metodo, total_consignado, gastos_efectivo_dia,
    efectivo_esperado_dia) y devuelve tanto el desglose dia por dia — cada
    uno con su cierre si ya lo tiene, para que se vea cuales dias del rango
    faltan por cerrar — como los totales acumulados de todo el rango.

    La conversion a bolivares se hace dia por dia con la tasa BCV vigente
    ESE dia (nunca una tasa unica para todo el rango), asi el total en Bs
    del rango completo sigue siendo exacto aunque la tasa haya cambiado a
    mitad de camino. Este reporte es de solo lectura — cerrar caja sigue
    siendo una accion por dia individual, atada a un conteo fisico de
    efectivo de ese dia especifico.
    """
    dias = []
    metodos_acumulados = {}
    bs_fisico = {'total_usd': Decimal('0'), 'total_bs': Decimal('0'), '_falta_tasa': False}
    bs_digital = {'total_usd': Decimal('0'), 'total_bs': Decimal('0'), '_falta_tasa': False}
    usd_fisico = Decimal('0')
    usd_digital = Decimal('0')
    cashea_financiado = Decimal('0')
    total_consignado_acum = Decimal('0')
    gastos_efectivo_acum = Decimal('0')
    efectivo_esperado_acum = Decimal('0')

    cierres_por_fecha = {
        cierre.fecha: cierre
        for cierre in VGCierreCaja.objects.filter(fecha__gte=desde, fecha__lte=hasta).select_related('creado_por')
    }

    for fecha in _rango_fechas(desde, hasta):
        totales_dia = totales_pagos_por_metodo(fecha)
        total_general_dia = sum((item['total'] for item in totales_dia), Decimal('0'))
        consignado_dia = total_consignado(fecha)
        gastos_dia = gastos_efectivo_dia(fecha)
        efectivo_esperado_dia_valor = efectivo_esperado_dia(fecha)

        for item in totales_dia:
            entry = metodos_acumulados.setdefault(item['id'], {
                'id': item['id'],
                'nombre': item['nombre'],
                'es_efectivo': item['es_efectivo'],
                'moneda': item['moneda'],
                'es_cashea': item.get('es_cashea', False),
                'total': Decimal('0'),
                'total_bs': Decimal('0') if item['moneda'] == 'VES' else None,
                '_falta_tasa': False,
            })
            entry['total'] += item['total']
            if item.get('es_cashea'):
                cashea_financiado += item['total']
            elif item['moneda'] == 'VES':
                if item['total_bs'] is not None:
                    entry['total_bs'] += item['total_bs']
                else:
                    entry['_falta_tasa'] = True

                bucket = bs_fisico if item['es_efectivo'] else bs_digital
                bucket['total_usd'] += item['total']
                if item['total_bs'] is not None:
                    bucket['total_bs'] += item['total_bs']
                else:
                    bucket['_falta_tasa'] = True
            else:
                if item['es_efectivo']:
                    usd_fisico += item['total']
                else:
                    usd_digital += item['total']

        total_consignado_acum += consignado_dia
        gastos_efectivo_acum += gastos_dia
        efectivo_esperado_acum += efectivo_esperado_dia_valor

        dias.append({
            'fecha': fecha,
            'tasa_bcv': tasa_para_fecha(fecha),
            'total_general': total_general_dia,
            'total_consignado': consignado_dia,
            'gastos_efectivo': gastos_dia,
            'efectivo_esperado': efectivo_esperado_dia_valor,
            'cierre': cierres_por_fecha.get(fecha),
        })

    for entry in metodos_acumulados.values():
        if entry['moneda'] == 'VES' and entry['_falta_tasa']:
            entry['total_bs'] = None
        entry.pop('_falta_tasa', None)

    for bucket in (bs_fisico, bs_digital):
        if bucket.pop('_falta_tasa'):
            bucket['total_bs'] = None

    return {
        'dias': dias,
        'totales_por_metodo': sorted(metodos_acumulados.values(), key=lambda item: item['nombre']),
        'desglose_caja': {
            'bs_fisico': bs_fisico,
            'bs_digital': bs_digital,
            'usd_fisico': {'total_usd': usd_fisico},
            'usd_digital': {'total_usd': usd_digital},
            'cashea': {'total_usd': cashea_financiado},
        },
        'total_general': sum((item['total'] for item in metodos_acumulados.values()), Decimal('0')),
        'total_consignado': total_consignado_acum,
        'gastos_efectivo': gastos_efectivo_acum,
        'efectivo_esperado': efectivo_esperado_acum,
    }


def _lote_acreditado_a_fecha(lote, fecha):
    return lote.estado == 'acreditado' and lote.fecha_abono_real is not None and lote.fecha_abono_real <= fecha


def lotes_pos_por_acreditar(fecha, metodo_ids=None):
    """
    Lotes POS que a `fecha` todavia NO estan acreditados: abiertos, cerrados, y
    los acreditados despues de `fecha` (al mirar una fecha pasada). Es la cuenta
    transitoria "POS por cobrar" — un saldo calculado, no una tabla.
    """
    lotes = VGLotePOS.objects.filter(fecha_operacion__lte=fecha).exclude(estado='anulado').select_related('metodo_pago')
    if metodo_ids is not None:
        lotes = lotes.filter(metodo_pago_id__in=metodo_ids)
    return [lote for lote in lotes.order_by('fecha_operacion', 'numero') if not _lote_acreditado_a_fecha(lote, fecha)]


def _serialize_lote_resumen(lote):
    return {
        'id': lote.id,
        'numero': lote.numero,
        'estado': lote.estado,
        'fecha_operacion': lote.fecha_operacion,
        'monto_bruto_usd': lote.monto_bruto_usd,
        'monto_bruto_bs': lote.monto_bruto_sistema_bs,
    }


def pos_por_cobrar_transitorio(fecha):
    """
    Cuenta transitoria "POS por cobrar" a `fecha` (CALCULADA, sin asientos): por
    banco, cuantos lotes siguen abiertos o cerrados sin acreditar y cuanto suman
    (USD). Es la plata cobrada por punto de venta que todavia no esta disponible.
    """
    items = {}
    total = Decimal('0')
    total_bs = Decimal('0.00')
    for lote in lotes_pos_por_acreditar(fecha):
        metodo = lote.metodo_pago
        clave = metodo.cuenta_bancaria or f'__metodo_{metodo.id}'
        item = items.setdefault(clave, {
            'banco': metodo.cuenta_bancaria or metodo.nombre,
            'lotes_abiertos': 0, 'lotes_cerrados': 0, 'monto_usd': Decimal('0'), 'monto_bs': Decimal('0.00'),
        })
        if lote.estado == 'abierto':
            item['lotes_abiertos'] += 1
        else:
            item['lotes_cerrados'] += 1
        item['monto_usd'] += lote.monto_bruto_usd
        item['monto_bs'] += lote.monto_bruto_sistema_bs
        total += lote.monto_bruto_usd
        total_bs += lote.monto_bruto_sistema_bs
    return {
        'fecha': fecha,
        'total_usd': total,
        'total_bs': total_bs,
        'por_banco': sorted(items.values(), key=lambda item: item['banco']),
    }


def _resumen_lotes_pos(fecha, metodo_ids):
    """
    Agrega, por metodo POS, lo ya acreditado (lo unico que cuenta como DISPONIBLE,
    ver disponibilidad_por_cuenta) y lo que sigue por acreditar con su desglose.
    """
    resumen = {
        metodo_id: {
            'acreditado_usd': Decimal('0'), 'acreditado_extra_usd': Decimal('0'), 'acreditado_bs': Decimal('0'),
            'por_acreditar_usd': Decimal('0'), 'por_acreditar_bs': Decimal('0'),
            'lotes_por_acreditar': [],
        }
        for metodo_id in metodo_ids
    }
    if not metodo_ids:
        return resumen

    lotes = (
        VGLotePOS.objects.filter(metodo_pago_id__in=metodo_ids, fecha_operacion__lte=fecha)
        .exclude(estado='anulado')
        .annotate(total_extra_usd=Sum('ingresos_extra__monto', filter=Q(ingresos_extra__fecha_anulacion__isnull=True)))
        .order_by('fecha_operacion', 'numero')
    )
    for lote in lotes:
        fila = resumen[lote.metodo_pago_id]
        if _lote_acreditado_a_fecha(lote, fecha):
            fila['acreditado_usd'] += lote.monto_bruto_usd
            fila['acreditado_extra_usd'] += lote.total_extra_usd or Decimal('0')
            fila['acreditado_bs'] += lote.monto_bruto_sistema_bs
        else:
            fila['por_acreditar_usd'] += lote.monto_bruto_usd
            fila['por_acreditar_bs'] += lote.monto_bruto_sistema_bs
            fila['lotes_por_acreditar'].append(_serialize_lote_resumen(lote))
    return resumen


CAMPOS_POS_SUMABLES = ('por_acreditar_usd', 'por_acreditar_bs')


def fila_pos_a_cuenta(fila_pos):
    """Campos POS de una fila de disponibilidad (todo en cero/vacio para un metodo que no es POS)."""
    fila_pos = fila_pos or {}
    datos = {campo: fila_pos.get(campo, Decimal('0')) for campo in CAMPOS_POS_SUMABLES}
    datos['lotes_por_acreditar'] = fila_pos.get('lotes_por_acreditar', [])
    return datos


def disponibilidad_por_cuenta(fecha):
    """
    Saldo acumulado disponible en cada metodo de pago ("cuenta") hasta
    `fecha` inclusive — como un estado de cuenta: todo lo cobrado con ese
    metodo (VGPago completados) menos todo lo pagado con ese metodo a
    gastos operativos (VGAbonoGasto) y a proveedores (VGAbonoCompra),
    acumulado desde que existe el sistema (no solo el movimiento de un dia).

    El metodo marcado como efectivo fisico ademas resta lo consignado
    (VGConsignacionCaja) hasta esa fecha, porque ese dinero ya salio
    fisicamente de la caja. VGConsignacionCaja no distingue de cual metodo
    salio (en la practica el negocio solo tiene una caja fisica), asi que el
    total consignado se resta completo del primer metodo marcado como
    efectivo que exista — si algun dia hubiera mas de uno, habria que sumar
    aqui un criterio para repartirlo.

    Tambien suma las propinas y "pagos extra" (VGIngresoExtra) cobrados con ese
    metodo — no pasan por VGPago (no son parte de ninguna venta) pero son
    dinero real que entro por esa cuenta igual.

    Las VGTransferenciaCuenta (dinero movido entre cuentas propias, ej. sacar
    de Zelle para depositar en Banesco) se suman a la cuenta destino y se
    restan de la cuenta origen — en USD via monto_usd, y en bolivares (si esa
    cuenta puntual es VES) via monto_origen/monto_destino DIRECTO, sin pasar
    por ninguna tasa: esos montos ya estan en la moneda real de cada cuenta,
    tal como el analista los escribio, asi que convertirlos de nuevo con una
    tasa (BCV o la manual de la transferencia) los desviaria del monto real
    movido. Nunca se cuentan como ingreso ni como gasto (ver
    VGTransferenciaCuenta) — son un movimiento aparte, con su propio total
    acumulado por cuenta.

    Metodos de PUNTO DE VENTA (VGMetodoPago.es_punto_venta): su saldo es
    "lote-driven" — solo cuentan los VGLotePOS acreditados con fecha_abono_real <=
    `fecha` (el monto que el sistema registro, tal cual), y NO cada cobro el dia
    de la venta. Lo que sigue en lotes abiertos/cerrados va aparte en
    `por_acreditar_usd`, con el desglose de lotes. Un cobro de metodo POS sin lote
    (historico previo a marcar el metodo como POS) sigue contando como siempre
    hasta que se agrupe en lotes.

    `saldo_disponible` es el saldo en dolares con el valor historico de cada
    movimiento (cada uno a su propia tasa). Para las cuentas en bolivares eso no
    es "cuantos dolares hay hoy": los Bs reales se devalúan o revalúan con la
    tasa. Por eso cada fila trae ademas `saldo_usd_tasa_actual` (los Bs reales
    de la cuenta entre la tasa de `fecha`) y `diferencia_cambiaria_usd` (cuanto
    cambia respecto al valor historico). Las cuentas en USD no cambian, y una
    cuenta en Bs sin tasa o con movimientos sin tasa conserva el valor historico.

    Devuelve (cuentas, bancos): `cuentas` es la lista de siempre, una fila por
    metodo de pago; `bancos` agrupa esas mismas filas por VGMetodoPago.cuenta_bancaria
    (varios metodos pueden caer en el mismo banco real, ej. Pago Movil y Punto
    de Venta ambos en Banesco) sumando sus saldos, con el detalle de cada
    metodo debajo. Un metodo sin cuenta_bancaria se agrupa solo, bajo su
    propio nombre.
    """
    # Los metodos desactivados no deben aparecer en la disponibilidad de
    # cuentas: si un banco/metodo esta deshabilitado, el usuario no quiere
    # verlo en este reporte (aunque tenga movimientos historicos).
    metodos = list(VGMetodoPago.objects.filter(activo=True).order_by('nombre'))

    def _totales_por_metodo(queryset):
        filas = queryset.values('metodo_pago_id').annotate(total=Sum('monto'))
        return {fila['metodo_pago_id']: fila['total'] for fila in filas}

    def _monto_bs(monto, tasa):
        return monto * tasa if tasa is not None else None

    saldo_bs_por_metodo = {}
    saldo_bs_incompleto = set()
    movimientos_bs = (
        VGPago.objects.filter(fecha_pago__date__lte=fecha, estado='completado')
        .select_related('metodo_pago', 'nota_entrega', 'factura')
    )
    for pago in movimientos_bs:
        if pago.metodo_pago.moneda != 'VES':
            continue
        if pago.lote_pos_id:
            continue  # lote-driven: se suma abajo, por lote acreditado
        monto_bs = monto_bs_pago(pago)
        if monto_bs is not None:
            saldo_bs_por_metodo[pago.metodo_pago_id] = saldo_bs_por_metodo.get(pago.metodo_pago_id, Decimal('0')) + monto_bs
        else:
            saldo_bs_incompleto.add(pago.metodo_pago_id)

    pos_ids = [metodo.id for metodo in metodos]
    resumen_pos = _resumen_lotes_pos(fecha, pos_ids)
    for metodo_id, fila_pos in resumen_pos.items():
        if fila_pos['acreditado_bs']:
            saldo_bs_por_metodo[metodo_id] = saldo_bs_por_metodo.get(metodo_id, Decimal('0')) + fila_pos['acreditado_bs']

    ingresos_extra_directos = VGIngresoExtra.objects.vigentes().filter(fecha_creacion__date__lte=fecha, lote_pos__isnull=True)
    for ingreso in ingresos_extra_directos.select_related('metodo_pago'):
        if ingreso.metodo_pago.moneda != 'VES':
            continue
        tasa = ingreso.tasa_cambio_referencia or tasa_para_fecha(timezone.localtime(ingreso.fecha_creacion).date())
        if tasa is not None:
            saldo_bs_por_metodo[ingreso.metodo_pago_id] = saldo_bs_por_metodo.get(ingreso.metodo_pago_id, Decimal('0')) + _monto_bs(ingreso.monto, tasa)
        else:
            saldo_bs_incompleto.add(ingreso.metodo_pago_id)

    for abono in VGAbonoGasto.objects.filter(fecha_abono__lte=fecha, gasto__inhabilitado=False).select_related('metodo_pago'):
        if abono.metodo_pago.moneda != 'VES':
            continue
        tasa = abono.tasa_cambio_referencia or tasa_para_fecha(abono.fecha_abono)
        if tasa is not None:
            saldo_bs_por_metodo[abono.metodo_pago_id] = saldo_bs_por_metodo.get(abono.metodo_pago_id, Decimal('0')) - _monto_bs(abono.monto, tasa)
        else:
            saldo_bs_incompleto.add(abono.metodo_pago_id)

    for abono in VGAbonoCompra.objects.filter(fecha_abono__lte=fecha).exclude(compra__estado='cancelado').select_related('metodo_pago'):
        if abono.metodo_pago.moneda != 'VES':
            continue
        tasa = abono.tasa_cambio_referencia or tasa_para_fecha(abono.fecha_abono)
        if tasa is not None:
            saldo_bs_por_metodo[abono.metodo_pago_id] = saldo_bs_por_metodo.get(abono.metodo_pago_id, Decimal('0')) - _monto_bs(abono.monto, tasa)
        else:
            saldo_bs_incompleto.add(abono.metodo_pago_id)

    primer_efectivo = next((metodo for metodo in metodos if metodo.es_efectivo), None)
    primer_efectivo_id = primer_efectivo.id if primer_efectivo else None
    for consignacion in VGConsignacionCaja.objects.filter(fecha__lte=fecha):
        if primer_efectivo is None:
            break
        tasa = tasa_para_fecha(consignacion.fecha)
        if tasa is not None:
            saldo_bs_por_metodo[primer_efectivo.id] = saldo_bs_por_metodo.get(primer_efectivo.id, Decimal('0')) - _monto_bs(consignacion.monto, tasa)
        elif primer_efectivo.moneda == 'VES':
            saldo_bs_incompleto.add(primer_efectivo.id)

    for transferencia in (
        VGTransferenciaCuenta.objects.filter(fecha__lte=fecha)
        .select_related('cuenta_origen', 'cuenta_destino')
    ):
        if transferencia.moneda_origen == 'VES':
            saldo_bs_por_metodo[transferencia.cuenta_origen_id] = (
                saldo_bs_por_metodo.get(transferencia.cuenta_origen_id, Decimal('0')) - transferencia.monto_origen
            )
        if transferencia.moneda_destino == 'VES':
            saldo_bs_por_metodo[transferencia.cuenta_destino_id] = (
                saldo_bs_por_metodo.get(transferencia.cuenta_destino_id, Decimal('0')) + transferencia.monto_destino
            )

    ingresos_por_metodo = _totales_por_metodo(
        VGPago.objects
        .filter(fecha_pago__date__lte=fecha, estado='completado')
        .filter(lote_pos__isnull=True)
    )
    ingresos_extra_por_metodo = _totales_por_metodo(ingresos_extra_directos)
    gastos_por_metodo = _totales_por_metodo(
        VGAbonoGasto.objects.filter(fecha_abono__lte=fecha, gasto__inhabilitado=False)
    )
    compras_por_metodo = _totales_por_metodo(
        VGAbonoCompra.objects.filter(fecha_abono__lte=fecha).exclude(compra__estado='cancelado')
    )
    for tipo, movimientos in _movimientos_adelantos(fecha_fin=fecha):
        signo = 1 if tipo == 'entrada' else -1
        totales = ingresos_extra_por_metodo if tipo == 'entrada' else compras_por_metodo
        por_metodo = movimientos.values('metodo_pago_id').annotate(
            total_usd=Sum('monto'), total_bs=Sum('importe', filter=Q(moneda='VES')),
        )
        for fila in por_metodo:
            metodo_id = fila['metodo_pago_id']
            totales[metodo_id] = totales.get(metodo_id, Decimal('0')) + fila['total_usd']
            if fila['total_bs'] is not None:
                saldo_bs_por_metodo[metodo_id] = saldo_bs_por_metodo.get(metodo_id, Decimal('0')) + signo * fila['total_bs']

    neto_cuentas_manuales = {}
    for tipo, movimientos in _movimientos_cuentas_manuales(fecha_fin=fecha):
        signo = 1 if tipo == 'entrada' else -1
        totales = movimientos.values('metodo_pago_id').annotate(
            usd=Sum('monto'), bs=Sum('importe', filter=Q(moneda='VES')),
        )
        for fila in totales:
            metodo_id = fila['metodo_pago_id']
            neto_cuentas_manuales[metodo_id] = neto_cuentas_manuales.get(metodo_id, Decimal('0')) + signo * fila['usd']
            if fila['bs'] is not None:
                saldo_bs_por_metodo[metodo_id] = saldo_bs_por_metodo.get(metodo_id, Decimal('0')) + signo * fila['bs']

    consignado_acumulado = (
        VGConsignacionCaja.objects
        .filter(fecha__lte=fecha)
        .aggregate(total=Sum('monto'))
        .get('total')
    ) or Decimal('0')
    # VGTransferenciaCuenta tiene dos FK a VGMetodoPago (origen/destino), no
    # una sola `metodo_pago` — no encaja en _totales_por_metodo, se agrupa
    # aparte por cada lado.
    transferencias_entrantes_por_metodo = {
        fila['cuenta_destino_id']: fila['total']
        for fila in (
            VGTransferenciaCuenta.objects.filter(fecha__lte=fecha)
            .values('cuenta_destino_id').annotate(total=Sum('monto_usd'))
        )
    }
    # La transferencia conserva el importe del reporte y los Bs depositados.
    # Si la liquidación quedó sin comisión, el débito al saldo de Cashea usa
    # lo financiado exacto, descontando el ajuste por cancelaciones.
    redondeo_cashea = (
        VGLiquidacionCashea.objects.filter(
            transferencia_id=OuterRef('pk'), estado='registrada', comision_usd=0,
        )
        .order_by()
        .values('transferencia_id')
        .annotate(ajuste=Sum(F('monto_financiado_usd') - F('ajuste_cancelaciones_usd') - F('neto_usd')))
        .values('ajuste')
    )
    transferencias_salientes_por_metodo = {
        fila['cuenta_origen_id']: (
            fila['total'] + fila['ajuste'].quantize(Decimal('0.000001')) if fila['ajuste'] else fila['total']
        )
        for fila in (
            VGTransferenciaCuenta.objects.filter(fecha__lte=fecha)
            .values('cuenta_origen_id').annotate(
                total=Sum(Coalesce('abono_cashea__monto_usd', 'monto_usd')),
                ajuste=Sum(Subquery(redondeo_cashea)),
            )
        )
    }

    tasa_actual = tasa_para_fecha(fecha)

    resultado = []
    for metodo in metodos:
        ingresos = ingresos_por_metodo.get(metodo.id) or Decimal('0')
        ingresos_extra = ingresos_extra_por_metodo.get(metodo.id) or Decimal('0')
        gastos = gastos_por_metodo.get(metodo.id) or Decimal('0')
        compras = compras_por_metodo.get(metodo.id) or Decimal('0')
        consignado = consignado_acumulado if metodo.id == primer_efectivo_id else Decimal('0')
        transferencias_entrantes = transferencias_entrantes_por_metodo.get(metodo.id) or Decimal('0')
        transferencias_salientes = transferencias_salientes_por_metodo.get(metodo.id) or Decimal('0')
        fila_pos = resumen_pos.get(metodo.id)
        if fila_pos is not None:
            # Metodo POS: los cobros con lote ya se excluyeron arriba; lo disponible
            # es el neto de los lotes que el banco ya acredito.
            ingresos += fila_pos['acreditado_usd'] - fila_pos['acreditado_extra_usd']
            ingresos_extra += fila_pos['acreditado_extra_usd']
        saldo_historico = (
            ingresos + ingresos_extra + transferencias_entrantes
            - gastos - compras - transferencias_salientes - consignado
            + neto_cuentas_manuales.get(metodo.id, Decimal('0'))
        )
        saldo_bs = (
            None if metodo.id in saldo_bs_incompleto
            else saldo_bs_por_metodo.get(metodo.id, Decimal('0'))
        ) if metodo.moneda == 'VES' else None
        saldo_actual = (
            saldo_bs / tasa_actual if saldo_bs is not None and tasa_actual else saldo_historico
        )
        resultado.append({
            'id': metodo.id,
            'nombre': metodo.nombre,
            'moneda': metodo.moneda,
            'es_efectivo': metodo.es_efectivo,
            'cuenta_bancaria': metodo.cuenta_bancaria,
            'activo': metodo.activo,
            'ingresos_acumulados': ingresos,
            'ingresos_extra_acumulados': ingresos_extra,
            'transferencias_entrantes_acumuladas': transferencias_entrantes,
            'gastos_acumulados': gastos,
            'compras_acumuladas': compras,
            'transferencias_salientes_acumuladas': transferencias_salientes,
            'consignado_acumulado': consignado,
            'saldo_disponible': saldo_historico,
            'saldo_disponible_bs': saldo_bs,
            'saldo_usd_tasa_actual': saldo_actual,
            'diferencia_cambiaria_usd': saldo_actual - saldo_historico,
            'es_punto_venta': metodo.es_punto_venta,
            # Cuenta "Por cobrar a Cashea": su saldo es lo que Cashea nos debe,
            # NO dinero disponible — los totales de disponibilidad la excluyen.
            'es_cashea': metodo.es_cashea,
            **(fila_pos_a_cuenta(fila_pos) if fila_pos is not None else fila_pos_a_cuenta(None)),
        })

    # Agrupa por cuenta_bancaria — varias filas de `resultado` con el mismo
    # texto (ej. "Banesco") son en la vida real un solo banco recibiendo por
    # metodos distintos (Pago Movil, Punto de Venta...). Sin cuenta_bancaria,
    # cada metodo forma su propio grupo de un solo elemento, bajo su nombre.
    bancos_por_clave = {}
    orden_claves = []
    for cuenta in resultado:
        clave = cuenta['cuenta_bancaria'] or f"__metodo_{cuenta['id']}"
        if clave not in bancos_por_clave:
            bancos_por_clave[clave] = {
                'nombre': cuenta['cuenta_bancaria'] or cuenta['nombre'],
                'agrupado': bool(cuenta['cuenta_bancaria']),
                'metodos': [],
                'ingresos_acumulados': Decimal('0'),
                'ingresos_extra_acumulados': Decimal('0'),
                'transferencias_entrantes_acumuladas': Decimal('0'),
                'gastos_acumulados': Decimal('0'),
                'compras_acumuladas': Decimal('0'),
                'transferencias_salientes_acumuladas': Decimal('0'),
                'consignado_acumulado': Decimal('0'),
                'saldo_disponible': Decimal('0'),
                'saldo_usd_tasa_actual': Decimal('0'),
                'diferencia_cambiaria_usd': Decimal('0'),
                'saldo_disponible_bs': Decimal('0') if cuenta['moneda'] == 'VES' else None,
                **{campo: Decimal('0') for campo in CAMPOS_POS_SUMABLES},
                'lotes_por_acreditar': [],
                'tiene_punto_venta': False,
                'es_cashea': False,
            }
            orden_claves.append(clave)
        banco = bancos_por_clave[clave]
        banco['metodos'].append(cuenta)
        banco['ingresos_acumulados'] += cuenta['ingresos_acumulados']
        banco['ingresos_extra_acumulados'] += cuenta['ingresos_extra_acumulados']
        banco['transferencias_entrantes_acumuladas'] += cuenta['transferencias_entrantes_acumuladas']
        banco['gastos_acumulados'] += cuenta['gastos_acumulados']
        banco['compras_acumuladas'] += cuenta['compras_acumuladas']
        banco['transferencias_salientes_acumuladas'] += cuenta['transferencias_salientes_acumuladas']
        banco['consignado_acumulado'] += cuenta['consignado_acumulado']
        banco['saldo_disponible'] += cuenta['saldo_disponible']
        banco['saldo_usd_tasa_actual'] += cuenta['saldo_usd_tasa_actual']
        banco['diferencia_cambiaria_usd'] += cuenta['diferencia_cambiaria_usd']
        for campo in CAMPOS_POS_SUMABLES:
            banco[campo] += cuenta[campo]
        banco['lotes_por_acreditar'].extend(cuenta['lotes_por_acreditar'])
        banco['tiene_punto_venta'] = banco['tiene_punto_venta'] or cuenta['es_punto_venta']
        banco['es_cashea'] = banco['es_cashea'] or cuenta['es_cashea']
        if banco['saldo_disponible_bs'] is not None and cuenta['saldo_disponible_bs'] is not None:
            banco['saldo_disponible_bs'] += cuenta['saldo_disponible_bs']
        elif banco['saldo_disponible_bs'] is not None:
            banco['saldo_disponible_bs'] = None
        # Un banco agrupado con monedas mixtas no deberia pasar en la
        # practica (una cuenta bancaria real tiene una sola moneda) — se dej
        # a la del primer metodo, y se marca la inconsistencia si aparece.
        banco.setdefault('moneda', cuenta['moneda'])
        if banco['moneda'] != cuenta['moneda']:
            banco['moneda_mixta'] = True

    bancos = [bancos_por_clave[clave] for clave in orden_claves]
    return resultado, bancos


# ---------------------------------------------------------------------------
# Flujo de banco diario — entradas/salidas dia por dia para una cuenta/banco
# elegido, pensado para cuadrar contra el estado de cuenta real del banco.
# Distinto de disponibilidad_por_cuenta (saldo ACUMULADO hasta una fecha) y
# de resumen_cuadre_caja_rango (solo efectivo fisico) — este es el detalle
# dia a dia de cuentas digitales.
# ---------------------------------------------------------------------------
def _movimientos_banco_rango(desde, hasta, metodo_pago_ids):
    """
    Devuelve CADA movimiento individual (entrada o salida) que afecto a
    alguna de `metodo_pago_ids` dentro del rango, con su fecha REAL resuelta
    segun el criterio propio de cada tipo de movimiento:

    - Cobros e ingresos extra: se usa la fecha local del registro.
    - Salidas por gasto operativo (VGAbonoGasto) y por compra (VGAbonoCompra):
      un pago se puede cargar al sistema dias despues de haber pasado de
      verdad — su timestamp automatico (fecha_pago) NO sirve. Se usa
      fecha_abono (el dia real que elige quien lo registra, ver
      fechas_registro.py). Traen 'hora' real solo si se registraron ese
      mismo dia.
    - Lotes POS y transferencias: la fecha de acreditación y la fecha contable,
      respectivamente. `registrado_en` conserva el momento exacto del registro.

    Es la UNICA fuente de datos tanto para el resumen mes-por-dia como para
    el detalle de un dia puntual (ver resumen_flujo_banco_mes/
    detalle_flujo_banco_dia) — asi las dos vistas NUNCA pueden desalinearse
    entre si, porque nunca hay dos caminos de calculo distintos para el
    mismo dato.
    """
    ids = list(metodo_pago_ids)

    movimientos = []

    for pago in (
        VGPago.objects
        .filter(metodo_pago_id__in=ids, estado='completado', fecha_pago__date__gte=desde, fecha_pago__date__lte=hasta)
        .filter(lote_pos__isnull=True)
        .select_related('metodo_pago', 'nota_entrega', 'factura')
    ):
        fecha_local = timezone.localtime(pago.fecha_pago)
        if pago.nota_entrega_id:
            origen = f'Nota de entrega {pago.nota_entrega.codigo}'
        elif pago.factura_id:
            origen = f'Factura #{pago.factura.numero_factura}'
        else:
            origen = f'Pedido #{pago.pedido_id}'
        movimientos.append({
            'fecha': fecha_local.date(),
            'tipo': 'entrada',
            'hora': fecha_local.time(),
            'registrado_en': fecha_local,
            'monto_usd': pago.monto,
            'monto_local': monto_bs_pago(pago),
            'metodo_pago': pago.metodo_pago.nombre,
            'origen': origen,
            'referencia': pago.referencia,
        })

    # Un metodo POS no entra al banco el dia de la venta sino cuando se acredita el
    # lote: se muestra el dia de la ACREDITACION, no el del cobro.
    for lote in (
        VGLotePOS.objects
        .filter(estado='acreditado', fecha_abono_real__gte=desde, fecha_abono_real__lte=hasta,
                metodo_pago_id__in=ids)
        .select_related('metodo_pago')
    ):
        movimientos.append({
            'fecha': lote.fecha_abono_real,
            'tipo': 'entrada',
            'hora': None,
            'registrado_en': timezone.localtime(lote.fecha_acreditacion) if lote.fecha_acreditacion else None,
            'monto_usd': lote.monto_bruto_usd,
            'monto_local': lote.monto_bruto_sistema_bs,
            'metodo_pago': lote.metodo_pago.nombre,
            'origen': f'Lote POS #{lote.numero} acreditado',
            'referencia': f'LOTE-{lote.numero:06d}',
        })

    for ingreso in (
        VGIngresoExtra.objects.vigentes()
        .filter(metodo_pago_id__in=ids, fecha_creacion__date__gte=desde, fecha_creacion__date__lte=hasta,
                lote_pos__isnull=True)
        .select_related('metodo_pago')
    ):
        fecha_local = timezone.localtime(ingreso.fecha_creacion)
        tasa = ingreso.tasa_cambio_referencia or tasa_para_fecha(fecha_local.date())
        movimientos.append({
            'fecha': fecha_local.date(),
            'tipo': 'entrada',
            'hora': fecha_local.time(),
            'registrado_en': fecha_local,
            'monto_usd': ingreso.monto,
            'monto_local': (ingreso.monto * tasa) if tasa else None,
            'metodo_pago': ingreso.metodo_pago.nombre,
            'origen': ingreso.get_tipo_display(),
            'referencia': ingreso.descripcion,
        })

    for abono in (
        VGAbonoGasto.objects
        .filter(
            metodo_pago_id__in=ids, fecha_abono__gte=desde, fecha_abono__lte=hasta,
            gasto__inhabilitado=False,
        )
        .select_related('gasto', 'metodo_pago')
    ):
        tasa = abono.tasa_cambio_referencia or tasa_para_fecha(abono.fecha_abono)
        registrado = timezone.localtime(abono.fecha_pago)
        movimientos.append({
            'fecha': abono.fecha_abono,
            'tipo': 'salida',
            'hora': registrado.time() if registrado.date() == abono.fecha_abono else None,
            'registrado_en': registrado,
            'monto_usd': abono.monto,
            'monto_local': (abono.monto * tasa) if tasa else None,
            'metodo_pago': abono.metodo_pago.nombre,
            'origen': f'Gasto: {abono.gasto.descripcion}',
            'documento_codigo': f'Gasto #{abono.gasto_id}',
            'referencia': abono.referencia,
        })

    for abono in (
        VGAbonoCompra.objects
        .filter(metodo_pago_id__in=ids, fecha_abono__gte=desde, fecha_abono__lte=hasta)
        .exclude(compra__estado='cancelado')
        .select_related('compra', 'metodo_pago')
    ):
        tasa = abono.tasa_cambio_referencia or tasa_para_fecha(abono.fecha_abono)
        registrado = timezone.localtime(abono.fecha_pago)
        movimientos.append({
            'fecha': abono.fecha_abono,
            'tipo': 'salida',
            'hora': registrado.time() if registrado.date() == abono.fecha_abono else None,
            'registrado_en': registrado,
            'monto_usd': abono.monto,
            'monto_local': (abono.monto * tasa) if tasa else None,
            'metodo_pago': abono.metodo_pago.nombre,
            'origen': f'Compra: {abono.compra.proveedor_nombre}',
            'documento_codigo': f'Lote #{abono.compra_id}',
            'referencia': abono.referencia,
        })

    for tipo, registros in _movimientos_cuentas_manuales(desde, hasta):
        for registro in registros.filter(metodo_pago_id__in=ids).select_related('cuenta', 'metodo_pago'):
            registrado = timezone.localtime(registro.fecha_creacion)
            tasa = registro.tasa_cambio_referencia
            movimientos.append({
                'fecha': registro.fecha_pago, 'tipo': tipo,
                'registrado_en': registrado,
                'hora': registrado.time() if registrado.date() == registro.fecha_pago else None,
                'monto_usd': registro.monto,
                'monto_local': registro.importe if registro.moneda == 'VES' else (registro.monto * tasa if tasa else None),
                'metodo_pago': registro.metodo_pago.nombre,
                'origen': f'{registro.get_tipo_display()}: {registro.cuenta.nombre}',
                'documento_codigo': f'Cuenta #{registro.cuenta_id}', 'referencia': registro.referencia,
            })

    for tipo, registros in _movimientos_adelantos(desde, hasta):
        registros = registros.filter(metodo_pago_id__in=ids).select_related('metodo_pago')
        if tipo == 'entrada':
            registros = registros.select_related('adelanto')
        for registro in registros:
            adelanto = registro.adelanto if tipo == 'entrada' else registro
            etiqueta = 'Reintegro de adelanto' if tipo == 'entrada' else 'Adelanto a proveedor'
            registrado = timezone.localtime(registro.fecha_creacion)
            tasa = registro.tasa_cambio_referencia
            local = registro.importe if registro.moneda == 'VES' else (registro.monto * tasa if tasa else None)
            movimientos.append({
                'fecha': registro.fecha_pago, 'tipo': tipo,
                'registrado_en': registrado,
                'hora': registrado.time() if registrado.date() == registro.fecha_pago else None,
                'monto_usd': registro.monto, 'monto_local': local, 'metodo_pago': registro.metodo_pago.nombre,
                'origen': f'{etiqueta}: {adelanto.proveedor_nombre}',
                'documento_codigo': f'Adelanto #{adelanto.pk}', 'referencia': registro.referencia,
            })

    for transferencia in (
        VGTransferenciaCuenta.objects
        .filter(cuenta_destino_id__in=ids, fecha__gte=desde, fecha__lte=hasta)
        .select_related('cuenta_origen', 'cuenta_destino')
    ):
        movimientos.append({
            'fecha': transferencia.fecha,
            'tipo': 'entrada',
            'hora': None,
            'registrado_en': timezone.localtime(transferencia.fecha_creacion),
            'monto_usd': transferencia.monto_usd,
            'monto_local': transferencia.monto_destino if transferencia.moneda_destino == 'VES' else None,
            'metodo_pago': transferencia.cuenta_destino.nombre,
            'origen': f'Transferencia desde {transferencia.cuenta_origen.nombre}',
            'referencia': transferencia.referencia or transferencia.concepto,
        })

    for transferencia in (
        VGTransferenciaCuenta.objects
        .filter(cuenta_origen_id__in=ids, fecha__gte=desde, fecha__lte=hasta)
        .select_related('cuenta_origen', 'cuenta_destino')
    ):
        movimientos.append({
            'fecha': transferencia.fecha,
            'tipo': 'salida',
            'hora': None,
            'registrado_en': timezone.localtime(transferencia.fecha_creacion),
            'monto_usd': transferencia.monto_usd,
            'monto_local': transferencia.monto_origen if transferencia.moneda_origen == 'VES' else None,
            'metodo_pago': transferencia.cuenta_origen.nombre,
            'origen': f'Transferencia hacia {transferencia.cuenta_destino.nombre}',
            'referencia': transferencia.referencia or transferencia.concepto,
        })

    return movimientos


def _movimientos_banco_mes(anio, mes, metodo_pago_ids):
    desde = date(anio, mes, 1)
    hasta = date(anio, mes, calendar.monthrange(anio, mes)[1])
    return _movimientos_banco_rango(desde, hasta, metodo_pago_ids)


def flujo_banco_rango(desde, hasta, metodo_pago_ids):
    """Movimientos del período y disponibilidad acumulada de la cuenta en Bs."""
    ids = set(metodo_pago_ids)
    movimientos = _movimientos_banco_rango(desde, hasta, ids)
    movimientos.sort(key=lambda mov: (
        mov['fecha'], mov['registrado_en'] is None, mov['registrado_en'],
    ))

    def saldo_en(fecha):
        cuentas, _ = disponibilidad_por_cuenta(fecha)
        saldos = [cuenta['saldo_disponible_bs'] for cuenta in cuentas if cuenta['id'] in ids]
        return sum(saldos, Decimal('0')) if len(saldos) == len(ids) and None not in saldos else None

    totales = {}
    for tipo in ('entrada', 'salida'):
        montos = [mov['monto_local'] for mov in movimientos if mov['tipo'] == tipo]
        totales[tipo] = sum(montos, Decimal('0')) if None not in montos else None
    entrada, salida = totales['entrada'], totales['salida']
    return {
        'movimientos': movimientos,
        'entrada': entrada,
        'salida': salida,
        'neto': entrada - salida if entrada is not None and salida is not None else None,
        'saldo_inicial': saldo_en(desde - timedelta(days=1)) if desde > date.min else Decimal('0'),
        'saldo_final': saldo_en(hasta),
    }


def resumen_flujo_banco_mes(anio, mes, metodo_pago_ids):
    """
    Una fila por cada dia del mes completo (aunque no haya movimiento ese
    dia, para que el calendario se vea completo), con el total de entrada y
    de salida de ese dia. `*_local_completa` queda en False si algun
    movimiento de ese dia/tipo no tenia tasa disponible para convertir a
    moneda local — el serializador (contabilidad_views.py) usa esa bandera
    para no mostrar un total en bolivares incompleto como si fuera exacto.
    """
    ultimo_dia = calendar.monthrange(anio, mes)[1]
    dias = {}
    for dia_num in range(1, ultimo_dia + 1):
        fecha = date(anio, mes, dia_num)
        dias[fecha] = {
            'fecha': fecha,
            'entrada': Decimal('0'), 'salida': Decimal('0'),
            'entrada_local': Decimal('0'), 'salida_local': Decimal('0'),
            'entrada_local_completa': True, 'salida_local_completa': True,
        }

    for movimiento in _movimientos_banco_mes(anio, mes, metodo_pago_ids):
        bucket = dias[movimiento['fecha']]
        tipo = movimiento['tipo']
        bucket[tipo] += movimiento['monto_usd']
        if movimiento['monto_local'] is not None:
            bucket[f'{tipo}_local'] += movimiento['monto_local']
        else:
            bucket[f'{tipo}_local_completa'] = False

    return sorted(dias.values(), key=lambda item: item['fecha'])


def detalle_flujo_banco_dia(anio, mes, dia, tipo, metodo_pago_ids):
    """
    Cada movimiento individual de un dia puntual y un tipo ('entrada' o
    'salida') — reusa _movimientos_banco_mes (la MISMA funcion que arma el
    resumen mensual) filtrando por fecha/tipo, para que el total del resumen
    y la suma de este detalle SIEMPRE cuadren exacto entre si.
    """
    fecha = date(anio, mes, dia)
    filas = [
        movimiento for movimiento in _movimientos_banco_mes(anio, mes, metodo_pago_ids)
        if movimiento['fecha'] == fecha and movimiento['tipo'] == tipo
    ]
    filas.sort(key=lambda movimiento: movimiento['hora'] or time.min)
    return filas

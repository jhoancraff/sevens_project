"""Desglose de una nota cobrada, conservando sus importes históricos."""
from decimal import Decimal


def desglosar_venta_nota(nota):
    """Prorratea descuentos monetarios; el cobro parcial no rebaja el costo unitario.

    Cada descuento de pedido afecta solo a ese pedido. El descuento de la nota
    se reparte después entre productos y cargos, proporcionalmente a su valor.
    Las diferencias históricas entre nota y pedidos quedan como ajustes explícitos.
    No se infieren descuentos a partir de esas diferencias ni se modifican datos.
    """
    cero, uno = Decimal('0'), Decimal('1')
    cobrado = nota.total - nota.saldo_pendiente
    fraccion = min(uno, cobrado / nota.total) if nota.total > 0 else uno
    pedidos = list(nota.pedidos.all())
    bases = {}
    factores = {}
    for pedido in pedidos:
        componentes = {
            'productos_neto': sum((d.subtotal for d in pedido.detalles.all()), cero),
            'servicios_total': pedido.cargo_servicios,
            'delivery_total': pedido.cargo_delivery,
            'impuestos_total': pedido.impuesto,
            'propinas_total': pedido.propina,
        }
        bruto = sum(componentes.values(), cero)
        factor = max(cero, min(uno, (bruto - pedido.descuento) / bruto)) if bruto > 0 else uno
        bases[pedido.pk] = componentes
        factores[pedido.pk] = factor

    base_nota = sum((sum(bases[p.pk].values(), cero) * factores[p.pk] for p in pedidos), cero)
    factor_nota = (
        max(cero, min(uno, (base_nota - nota.descuento_monto) / base_nota))
        if base_nota > 0 else uno
    )
    totales = {campo: cero for campo in (
        'productos_bruto', 'productos_neto', 'descuentos_productos',
        'servicios_total', 'delivery_total', 'impuestos_total', 'propinas_total',
    )}
    for pedido in pedidos:
        factores[pedido.pk] *= factor_nota
        componentes = bases[pedido.pk]
        totales['productos_bruto'] += componentes['productos_neto'] * fraccion
        for campo, importe in componentes.items():
            totales[campo] += importe * factores[pedido.pk] * fraccion
    totales['descuentos_productos'] = totales['productos_bruto'] - totales['productos_neto']
    explicado = sum((totales[campo] for campo in (
        'productos_neto', 'servicios_total', 'delivery_total', 'impuestos_total', 'propinas_total',
    )), cero)
    totales['ajustes_notas_total'] = cobrado - explicado
    totales['ingreso_total'] = cobrado
    return {'fraccion_cobrada': fraccion, 'factores_pedido': factores, 'totales': totales}

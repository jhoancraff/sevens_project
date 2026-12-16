"""Valor en USD de las correcciones de inventario de ingredientes."""
from decimal import Decimal, ROUND_HALF_UP

from django.db.models import OuterRef, Subquery

from .costos_historial import costo_efectivo
from .models import VGHistorialCostoIngrediente


def con_costo_historico(consulta, campo_fecha):
    # El costo anterior del primer cambio posterior también cubre ajustes
    # previos al inicio del historial. Sin cambios posteriores rige el actual.
    cambio = VGHistorialCostoIngrediente.objects.filter(
        ingrediente_id=OuterRef('ingrediente_id'), fecha_creacion__gt=OuterRef(campo_fecha),
    ).order_by('fecha_creacion', 'pk')
    return consulta.annotate(costo_historico=Subquery(cambio.values('costo_anterior')[:1]))


def valor_ajuste(linea, cantidad):
    costo = linea.costo_historico
    if costo is None:
        ing = linea.ingrediente
        costo = costo_efectivo(ing.costo_unitario, ing.precio_compra, ing.peso_real)
    importe = (costo * cantidad).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    return {'costo_unitario_usd': f'{costo:.6f}', 'importe_usd': f'{importe:.2f}'}


def totales_ajustes(importes):
    suma = resta = Decimal('0.00')
    for importe in importes:
        valor = Decimal(importe)
        if valor < 0:
            resta -= valor
        else:
            suma += valor
    return {'sumado_usd': str(suma), 'restado_usd': str(resta)}

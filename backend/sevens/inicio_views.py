"""Resumen de Inicio. Las fechas de operación siguen los reportes de Contabilidad."""
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.db.models import Count, F, Sum
from django.db.models.functions import TruncDate, TruncHour
from django.utils import timezone
from django.views.decorators.http import require_GET

from .api_views import MESA_ABIERTA_ORDER_STATES
from .auth_helpers import _auth_response, _is_admin_user
from .models import VGDetallePedido, VGIngrediente, VGMesa, VGNotaEntrega, VGPago, VGPedido


def _medianoche(fecha):
    return timezone.make_aware(datetime.combine(fecha, time.min))


def _ventas(desde, hasta, por_hora, solo_serie=False):
    inicio = _medianoche(desde)
    fin = _medianoche(hasta + timedelta(days=1))
    notas = VGNotaEntrega.objects.filter(fecha_emision__gte=inicio, fecha_emision__lt=fin)
    truncar = TruncHour if por_hora else TruncDate
    filas = notas.order_by().values(tramo=truncar('fecha_emision')).annotate(
        ventas=Sum('total'), tickets=Count('pk'),
    )
    serie = [{'ventas': Decimal(0), 'tickets': 0} for _ in range(24 if por_hora else (hasta - desde).days + 1)]
    for fila in filas:
        tramo = fila.pop('tramo')
        serie[tramo.hour if por_hora else (tramo - desde).days] = fila
    if solo_serie:
        return serie
    # Una nota puede reunir varias rondas. No multiplicar su importe al unir pedidos.
    pedidos = set()
    for fila in serie:
        fila['pedidos'] = 0
    rondas = notas.order_by('fecha_emision').values_list('fecha_emision', 'pedidos')
    for fecha, pedido in rondas.iterator():
        if pedido and pedido not in pedidos:
            pedidos.add(pedido)
            local = timezone.localtime(fecha)
            serie[local.hour if por_hora else (local.date() - desde).days]['pedidos'] += 1
    return {
        'ventas': sum((f['ventas'] for f in serie), Decimal(0)),
        'tickets': sum(f['tickets'] for f in serie),
        'pedidos': len(pedidos),
        'serie': serie,
    }


@require_GET
def resumen_inicio_view(request):
    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Sin acceso al resumen.'}, status=403)

    periodo = request.GET.get('periodo', 'hoy')
    if periodo not in ('hoy', 'ayer', 'semana', 'mes'):
        return _auth_response({'ok': False, 'message': 'Período inválido.'}, status=400)
    return _auth_response(resumen_inicio(periodo))


def resumen_inicio(periodo):
    ahora = timezone.localtime()
    hoy = ahora.date()
    dia = timedelta(days=1)
    periodos = {
        'hoy': (hoy, hoy), 'ayer': (hoy - dia, hoy - dia),
        'semana': (hoy - 6 * dia, hoy), 'mes': (hoy.replace(day=1), hoy),
    }
    desde, hasta = periodos[periodo]
    inicio, fin = _medianoche(desde), _medianoche(hasta + dia)
    duracion = hasta - desde + dia
    por_hora = desde == hasta
    actual = _ventas(desde, hasta, por_hora)
    anterior = _ventas(desde - duracion, desde - dia, por_hora)
    referencia = _ventas(desde - 7 * dia, hasta - 7 * dia, True, solo_serie=True) if por_hora else anterior['serie']

    # Igual que el cuadre: pagos completados en USD, incluso abonos de ventas anteriores.
    pagos = list(VGPago.objects.filter(
        fecha_pago__gte=inicio, fecha_pago__lt=fin, estado='completado',
    ).values(nombre=F('metodo_pago__nombre'), financiado=F('metodo_pago__es_cashea'))
        .annotate(monto=Sum('monto')).filter(monto__gt=0).order_by('-monto', 'nombre'))

    # Ranking por unidades pedidas (porciones en los productos vendidos por peso).
    productos = list(VGDetallePedido.objects.filter(
        pedido__estado='pagado', pedido__fecha_creacion__gte=inicio, pedido__fecha_creacion__lt=fin,
    ).values('producto_id', nombre=F('producto__nombre'))
        .annotate(unidades=Sum('cantidad')).order_by('-unidades', 'nombre', 'producto_id')[:5])

    ocupadas = VGPedido.objects.filter(
        mesa__isnull=False, fecha_creacion__date=hoy, estado__in=MESA_ABIERTA_ORDER_STATES,
    ).order_by().values('mesa_id').distinct().count()
    alertas = list(VGIngrediente.objects.filter(
        stock_minimo__gt=0, stock_actual__lte=F('stock_minimo'),
    ).order_by('stock_actual', 'nombre').values('id', 'nombre', 'stock_actual', 'unidad_medida')[:4])
    return {
        'ok': True, 'desde': desde, 'hasta': hasta, 'actualizado': ahora.isoformat(),
        'actual': actual, 'anterior': anterior, 'referencia': referencia,
        'pagos': pagos, 'productos': productos, 'alertas': alertas,
        'mesas': {'ocupadas': ocupadas, 'total': VGMesa.objects.count()},
    }

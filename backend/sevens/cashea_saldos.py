from decimal import Decimal

from django.db.models import F, OuterRef, Subquery, Sum
from django.db.models.functions import Coalesce

from .models import VGAbonoCashea, VGPago


def con_abonos_cashea(pagos):
    abonos = (
        VGAbonoCashea.objects.filter(pago_id=OuterRef('pk'), transferencia__isnull=False)
        .order_by().values('pago_id').annotate(total=Sum('monto_usd')).values('total')
    )
    return pagos.annotate(cashea_abonado_usd=Coalesce(Subquery(abonos), Decimal('0')))


def pagos_pendientes_cashea():
    pagos = VGPago.objects.filter(
        metodo_pago__es_cashea=True, estado='completado', liquidacion_cashea__isnull=True,
    )
    return con_abonos_cashea(pagos).filter(monto__gt=F('cashea_abonado_usd'))

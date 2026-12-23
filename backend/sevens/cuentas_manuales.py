from decimal import Decimal

from django.db.models import DecimalField, F, OuterRef, Subquery, Sum, Value
from django.db.models.functions import Coalesce

from .models import VGMovimientoCuentaManual


def cuentas_con_saldo(cuentas):
    """Saldo en la moneda de la deuda, descontando únicamente abonos vigentes."""
    aplicado = VGMovimientoCuentaManual.objects.filter(
        cuenta_id=OuterRef('pk'), tipo__in=VGMovimientoCuentaManual.TIPOS_APLICADOS,
        anulado_en__isnull=True,
    ).order_by().values('cuenta_id').annotate(total=Sum('importe_aplicado')).values('total')
    return cuentas.annotate(saldo_actual=F('monto') - Coalesce(
        Subquery(aplicado), Value(Decimal('0')), output_field=DecimalField(),
    ))

from datetime import timedelta

from django.db import migrations, models
from django.db.models import OuterRef, Subquery
import django.db.models.deletion


def vincular_iniciales_cashea(apps, schema_editor):
    Pago = apps.get_model('sevens', 'VGPago')
    pagos = Pago.objects.using(schema_editor.connection.alias)
    # El cobro unificado reservaba dos correlativos seguidos en la misma
    # transacción. El saldo posterior de la inicial debe coincidir con lo financiado.
    iniciales = pagos.filter(
        nota_entrega_id=OuterRef('nota_entrega_id'),
        numero_cobro=OuterRef('numero_cobro') - 1,
        creado_por_id=OuterRef('creado_por_id'),
        metodo_pago__es_cashea=False,
        estado=OuterRef('estado'),
        saldo_posterior=OuterRef('monto'),
        fecha_pago__lte=OuterRef('fecha_pago'),
        fecha_pago__gte=OuterRef('fecha_pago') - timedelta(seconds=5),
    ).values('pk')[:1]
    pagos.filter(
        nota_entrega__isnull=False, metodo_pago__es_cashea=True, numero_cobro__isnull=False,
    ).update(inicial_cashea_id=Subquery(iniciales))


class Migration(migrations.Migration):
    dependencies = [('sevens', '0095_ingresos_extra_en_lote_pos')]

    operations = [
        migrations.AddField(
            model_name='vgpago',
            name='monto_bs_original',
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=18, null=True),
        ),
        migrations.AddField(
            model_name='vgpago',
            name='inicial_cashea',
            field=models.OneToOneField(
                blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                related_name='financiamiento_cashea', to='sevens.vgpago',
            ),
        ),
        migrations.RunPython(vincular_iniciales_cashea, migrations.RunPython.noop),
    ]

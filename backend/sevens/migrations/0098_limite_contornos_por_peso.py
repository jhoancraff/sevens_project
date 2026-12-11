from django.db import migrations, models
from django.db.models import Q


def habilitar_contornos_por_peso(apps, schema_editor):
    Grupo = apps.get_model('sevens', 'VGGrupoOpcionProducto')
    Grupo.objects.using(schema_editor.connection.alias).filter(
        Q(categoria_opciones__nombre__iexact='Guarniciones') | Q(categoria_opciones__nombre__iexact='Contornos'),
        producto__venta_por_peso=True,
        maximo_selecciones__gt=0,
        maximo_selecciones__lt=4,
    ).update(peso_minimo_selecciones_gramos=750, maximo_selecciones_desde_peso=4)


class Migration(migrations.Migration):
    dependencies = [
        ('sevens', '0097_adelantos_proveedores'),
    ]

    operations = [
        migrations.AddField(
            model_name='vggrupoopcionproducto',
            name='peso_minimo_selecciones_gramos',
            field=models.PositiveIntegerField(
                blank=True, null=True, help_text="Peso de la porción desde el cual cambia el máximo de opciones.",
            ),
        ),
        migrations.AddField(
            model_name='vggrupoopcionproducto',
            name='maximo_selecciones_desde_peso',
            field=models.PositiveSmallIntegerField(
                blank=True, null=True, help_text="Máximo de opciones desde el peso mínimo configurado.",
            ),
        ),
        migrations.RunPython(habilitar_contornos_por_peso, migrations.RunPython.noop),
    ]

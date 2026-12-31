import ipaddress
import json
import mimetypes
import logging
from collections import Counter
from copy import copy
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from types import SimpleNamespace
from pathlib import Path
from uuid import UUID
from django.conf import settings
from django.core.files.storage import default_storage
from django.utils.text import get_valid_filename
from django.contrib.auth import authenticate, login, logout
from django.http import FileResponse, Http404
from django.db import transaction
from django.db.models import Count, Max, Q
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator
from rest_framework import generics

from .models import (
    VGAbonoCompra,
    VGAjustePedido,
    VGCategoriaIngrediente,
    VGCategoriaProducto,
    VGCliente,
    VGCompra,
    VGConfiguracionCosteo,
    VGDetalleCompra,
    VGDetallePedido,
    VGDetallePedidoAdicional,
    VGDetallePedidoOpcion,
    VGEnvioPedido,
    VGFactura,
    VGGrupoOpcionProducto,
    VGGrupoOpcionRacionPorTamano,
    VGImpresoraCaja,
    VGIngrediente,
    VGMesa,
    VGMetodoPago,
    VGMovimientoInventario,
    VGNotaCredito,
    VGNotaEntrega,
    VGOpcionProducto,
    VGPedido,
    VGPedidoServicio,
    VGPago,
    VGPreparacion,
    VGPromocion,
    VGProducto,
    VGRecetaProducto,
    VGRecetaPreparacion,
    VGRecomendacionChef,
    VGRol,
    VGUsuario,
)
from .auth_helpers import (
    _auth_response,
    _get_role_name,
    _is_admin_user,
    _is_analista_user,
    _is_cajera_user,
    _is_mesero_user,
    _is_owner_or_contador_user,
    _is_owner_user,
)
from . import adelantos_compra, compras_anulacion, fechas_registro
from .costos_historial import con_origen, costo_efectivo, supera_umbral, umbral_alerta, variacion_pct
from .delivery import CargoDeliveryInvalido, aplicar_cargo, resolver_cargo_delivery
from .servicios_adicionales import ServiciosInvalidos, aplicar_servicios, resolver_servicios, serializar_lineas
from .impresion_lpd import imprimir_nota_entrega_caja
from .impresion_termica import imprimir_comandas_pedido, mensaje_fallos_impresion, resumir_resultados_impresion
from .ingredientes_excel import (
    InvalidExcelError,
    normalize_unidad,
    parse_cantidad,
    parse_decimal_opcional,
    parse_ingredientes_workbook,
    parse_precio_total,
)
from .notifications import send_whatsapp_new_order_alert
from .reportes import tasa_para_fecha
from .serializers import MesaSerializer, ProductoSerializer
from .tasa_cambio import obtener_tasa_actual, tasa_cambio_para_registro
from .cuenta_cliente import cuenta_desactualizada, respuesta_cuenta_desactualizada
from .subrecetas_bloqueadas import MENSAJE_SOLO_ADMIN, ids_bloqueadas
from .tasa_cuenta import prefacturas_con_tasa_vigente, resolver_tasa_cuenta

logger = logging.getLogger(__name__)


def _serialize_role(role):
    return {
        'id': role.id,
        'nombre_role': role.nombre_role,
        'descripcion': role.descripcion,
    }


def _serialize_user(user):
    birth_date = user.fecha_nacimiento
    return {
        'id': user.id,
        'username': user.username,
        'first_name': user.first_name,
        'last_name': user.last_name,
        'email': user.email,
        'cedula': user.cedula,
        'telefono': user.telefono,
        'fecha_nacimiento': birth_date.isoformat() if hasattr(birth_date, 'isoformat') else str(birth_date or ''),
        'is_active': user.is_active,
        'is_staff': user.is_staff,
        'role': _serialize_role(user.id_role) if user.id_role else None,
    }


def _serialize_recipe_component(component):
    ingredient = component.ingrediente
    preparation = component.preparacion
    if ingredient is not None:
        return {
            'id': component.id,
            'tipo': 'ingrediente',
            'referencia_id': ingredient.id,
            'nombre': ingredient.nombre,
            'unidad': ingredient.unidad_medida,
            'cantidad': str(component.cantidad_requerida),
        }
    return {
        'id': component.id,
        'tipo': 'sub_preparacion',
        'referencia_id': preparation.id if preparation else None,
        'nombre': preparation.nombre if preparation else '',
        'unidad': preparation.rendimiento_unidad if preparation else 'unidad',
        'cantidad': str(component.cantidad_requerida),
    }


def _serialize_recipe_product(product):
    components = [
        _serialize_recipe_component(component)
        for component in product.receta.select_related('ingrediente', 'preparacion').order_by('id')
    ]
    return {
        'id': product.id,
        'nombre': product.nombre,
        'descripcion': product.descripcion,
        'categoria': product.categoria.nombre if product.categoria else '',
        'disponible': product.disponible,
        'apta_comida_empleados': product.apta_comida_empleados,
        'componentes': components,
        'componentes_total': len(components),
    }


# Solo g/ml/unidad (el negocio ya no maneja kg/l — ver migración
# 0025_solo_gramos_ml_unidad). Cada familia queda con un único miembro, así
# que _convertir_cantidad_a_unidad_ingrediente ahora siempre es un factor 1
# que no cambia nada; se deja la tabla (en vez de eliminar la función) porque
# sigue siendo el único punto de validación de "familia compatible" — evita
# mezclar, por ejemplo, una cantidad en 'unidad' contra un ingrediente en 'g'.
_UNIDAD_FAMILIA = {
    'g': ('masa', Decimal('1')),
    'ml': ('volumen', Decimal('1')),
    'unidad': ('conteo', Decimal('1')),
}


def _convertir_cantidad_a_unidad_ingrediente(cantidad, unidad_ingresada, unidad_ingrediente):
    """
    Convierte `cantidad` desde `unidad_ingresada` (la unidad que tecleó el analista al
    armar la receta, ej. 'g') a `unidad_ingrediente` (la unidad en la que vive el stock
    del ingrediente, ej. 'kg'), para que `cantidad_requerida` siempre quede guardada en
    la unidad del inventario y el descuento al cobrar (_compute_pedido_ingredient_needs)
    no necesite saber nada de conversión. Sin unidad_ingresada (caso de /api/admin/recetas/,
    que no la envía) se asume que la cantidad ya viene en la unidad del ingrediente.

    Devuelve None si las unidades son de familias incompatibles (ej. kg vs unidad).
    """
    unidad_ingresada = unidad_ingresada or unidad_ingrediente
    if unidad_ingresada == unidad_ingrediente:
        return cantidad
    origen = _UNIDAD_FAMILIA.get(unidad_ingresada)
    destino = _UNIDAD_FAMILIA.get(unidad_ingrediente)
    if not origen or not destino or origen[0] != destino[0]:
        return None
    return (cantidad * origen[1]) / destino[1]


def _parse_recipe_components(componentes, *, require_at_least_one):
    """
    Valida y normaliza la lista `componentes` que manda el buscador de ingredientes/
    subrecetas del frontend a [{tipo, referencia_id, cantidad, unidad}, ...]. Compartido
    entre /api/admin/recetas/ (recetas del catálogo) y /api/admin/productos/ (ingredientes
    propios de un producto vendible). `unidad` es opcional: la unidad en la que el analista
    tecleó la cantidad (ver _convertir_cantidad_a_unidad_ingrediente).

    Devuelve (lista_de_componentes, None) o (None, mensaje_error).
    """
    if not isinstance(componentes, list):
        return None, 'Formato inválido de ingredientes/subrecetas.'
    if require_at_least_one and len(componentes) == 0:
        return None, 'Debes agregar al menos un ingrediente o subreceta.'

    parsed_components = []
    duplicate_guard = set()
    for raw_component in componentes:
        if not isinstance(raw_component, dict):
            continue

        component_type = str(raw_component.get('tipo', '')).strip().lower()
        reference_id = raw_component.get('referencia_id')
        try:
            amount = Decimal(str(raw_component.get('cantidad', '0') or '0'))
        except InvalidOperation:
            return None, 'Hay una cantidad inválida en los componentes de la receta.'

        if amount <= 0:
            return None, 'Todas las cantidades de la receta deben ser mayores a cero.'

        if component_type not in {'ingrediente', 'sub_preparacion'}:
            return None, 'Tipo de componente inválido en la receta.'

        if reference_id in [None, '']:
            return None, 'Falta seleccionar un ingrediente o subreceta.'

        try:
            reference_id = int(reference_id)
        except (TypeError, ValueError):
            return None, 'Referencia inválida en los componentes de la receta.'

        duplicate_key = f'{component_type}:{reference_id}'
        if duplicate_key in duplicate_guard:
            return None, 'No puedes repetir el mismo componente en la receta.'
        duplicate_guard.add(duplicate_key)

        parsed_components.append({
            'tipo': component_type,
            'referencia_id': reference_id,
            'cantidad': amount,
            'unidad': str(raw_component.get('unidad') or '').strip().lower() or None,
        })

    if require_at_least_one and len(parsed_components) == 0:
        return None, 'No se encontraron componentes válidos para la receta.'

    return parsed_components, None


def _resolve_recipe_components_for_save(parsed_components):
    """
    Resuelve cada componente ya validado por _parse_recipe_components contra la base de
    datos (VGIngrediente/VGPreparacion) y convierte la cantidad de ingredientes a la
    unidad base del ingrediente. Se resuelve todo ANTES de que el caller borre/reescriba
    las filas de VGRecetaProducto, para no dejar una receta a medio borrar si algún
    componente ya no existe o su unidad es incompatible.

    Devuelve (filas_listas, None) — cada fila es {'ingrediente', 'preparacion',
    'cantidad_requerida'} lista para instanciar VGRecetaProducto — o (None, mensaje_error).
    """
    resolved = []
    for component in parsed_components:
        if component['tipo'] == 'ingrediente':
            try:
                ingredient = VGIngrediente.objects.get(pk=component['referencia_id'])
            except VGIngrediente.DoesNotExist:
                return None, 'Uno de los ingredientes seleccionados no existe.'
            cantidad = _convertir_cantidad_a_unidad_ingrediente(
                component['cantidad'], component['unidad'], ingredient.unidad_medida,
            )
            if cantidad is None:
                return None, (
                    f'La unidad seleccionada para "{ingredient.nombre}" no es compatible con su '
                    f'unidad de inventario ({ingredient.unidad_medida}).'
                )
            resolved.append({'ingrediente': ingredient, 'preparacion': None, 'cantidad_requerida': cantidad})
        else:
            try:
                preparation = VGPreparacion.objects.get(pk=component['referencia_id'])
            except VGPreparacion.DoesNotExist:
                return None, 'Una de las subrecetas seleccionadas no existe.'
            resolved.append({
                'ingrediente': None, 'preparacion': preparation, 'cantidad_requerida': component['cantidad'],
            })
    return resolved, None


def _notify_cocina_event(event_name, pedido, actor_user, previous_estado=None, *, imprimir=True, detalles=None):
    # Avisa a cocina por los dos canales que le quedan: la comanda fisica y
    # (si esta habilitado) WhatsApp. La app ya no manda nada por WebSocket.
    #
    # La comanda se imprime solo al pasar el pedido a "en preparacion" (cocina
    # confirma que arranca a cocinarlo), no al registrarlo.
    # Excepcion: si viene de "listo" (el mesero le dio "Volver a preparar" por
    # un error), no se reimprime la comanda - ya se imprimio la primera vez y
    # no se quiere duplicar el ticket en cocina por una correccion de estado.
    #
    # Devuelve {'ok', 'fallidas'} (ver resumir_resultados_impresion) si se intento imprimir,
    # o None si este evento no imprime: asi la vista puede decirle al mesero que la
    # comanda fisica NO salio aunque el pedido ya quedo registrado y visible en Caja.
    impresion = None
    if imprimir and event_name == 'PEDIDO_ACTUALIZADO' and pedido.estado == 'en_preparacion' and previous_estado != 'listo':
        try:
            if detalles is None:
                impresion = resumir_resultados_impresion(imprimir_comandas_pedido(pedido))
            else:
                impresion = resumir_resultados_impresion(imprimir_comandas_pedido(pedido, detalles=detalles))
        except Exception:
            logger.exception('Fallo al imprimir comandas para pedido %s', pedido.id)
            impresion = {
                'ok': False,
                'fallidas': [{'nombre': 'Comanda', 'destino': '', 'motivo': 'no se pudo armar el ticket'}],
            }

    # Alertas opcionales por WhatsApp para nuevos pedidos.
    if event_name == 'NUEVA_COMANDAS':
        try:
            send_whatsapp_new_order_alert(pedido, actor_user)
        except Exception:
            logger.exception('Fallo al enviar alerta WhatsApp para pedido %s', pedido.id)

    return impresion


def _active_promotions_by_product(product_ids=None):
    today = timezone.localdate()
    queryset = VGPromocion.objects.filter(activo=True, fecha_inicio__lte=today, fecha_fin__gte=today)
    if product_ids is not None:
        queryset = queryset.filter(producto_id__in=product_ids)
    return {promotion.producto_id: promotion for promotion in queryset}


def _compute_discounted_price(precio_original, promotion):
    if promotion.tipo_descuento == 'porcentaje':
        descuento = precio_original * promotion.valor_descuento / Decimal('100')
    else:
        descuento = promotion.valor_descuento
    precio_final = precio_original - descuento
    return precio_final if precio_final > 0 else Decimal('0')


def _compute_addon_sale_price(costo_total, margen_ganancia):
    """
    Precio de venta de UN LOTE completo de un adicional: costo_total del lote (todo lo que
    rinde su receta, ver VGPreparacion.rendimiento_cantidad) + margen_ganancia% de ganancia
    sobre ese costo — nunca sobre el costo por gramo/ml/unidad. La cantidad que el mesero
    agrega en el pedido (VGDetallePedidoAdicional.cantidad) cuenta lotes, no gramos, así que
    mezclar un precio por gramo con esa cantidad daba precios absurdamente bajos.
    """
    margen = margen_ganancia if margen_ganancia is not None else Decimal('0')
    precio = costo_total * (Decimal('1') + margen / Decimal('100'))
    return precio.quantize(Decimal('0.01'))


def _aplicar_rendimiento_receta(costo, config=None):
    """
    Suma el porcentaje de rendimiento global (VGConfiguracionCosteo.rendimiento_receta_pct)
    a un costo de RECETA ya calculado — nunca a un costo de subreceta, ver el docstring
    del modelo. `config` es opcional para evitar N+1 queries cuando se llama en un loop
    (ver admin_products_view/admin_recipes_view, que lo cargan una sola vez).
    """
    config = config or VGConfiguracionCosteo.obtener_config()
    pct = config.rendimiento_receta_pct or Decimal('0')
    return costo * (Decimal('1') + pct / Decimal('100'))


def _resolver_margen_ganancia_producto(product, config=None):
    """Margen de ganancia efectivo de un producto: el propio si lo definio, si no el defecto global."""
    if product.margen_ganancia_pct is not None:
        return product.margen_ganancia_pct
    config = config or VGConfiguracionCosteo.obtener_config()
    return config.margen_ganancia_defecto_pct or Decimal('0')


def _compute_preparation_cost_map(components_by_preparation, ingredient_costs, yields_by_preparation):
    """
    Costea cada VGPreparacion sumando (cantidad_requerida x costo) de sus ingredientes y
    sub-preparaciones, resolviendo el árbol de forma recursiva y memoizada. Si una
    sub-preparación se referencia a sí misma indirectamente (ciclo), esa rama se costea en 0
    en vez de recursar infinitamente.

    components_by_preparation: {prep_id: [{'tipo': 'ingrediente'|'sub_preparacion', 'referencia_id': int, 'cantidad': Decimal}, ...]}
    ingredient_costs: {ingrediente_id: Decimal costo_unitario}
    yields_by_preparation: {prep_id: Decimal rendimiento_cantidad}

    Devuelve {prep_id: {'costo_total': Decimal, 'costo_unitario': Decimal}} para cada preparación conocida.
    """
    results = {}
    resolving = set()

    def resolve(prep_id):
        if prep_id in results:
            return results[prep_id]
        if prep_id in resolving:
            return {'costo_total': Decimal('0'), 'costo_unitario': Decimal('0')}
        resolving.add(prep_id)

        total = Decimal('0')
        for component in components_by_preparation.get(prep_id, []):
            if component['tipo'] == 'ingrediente':
                total += component['cantidad'] * ingredient_costs.get(component['referencia_id'], Decimal('0'))
            else:
                total += component['cantidad'] * resolve(component['referencia_id'])['costo_unitario']

        rendimiento = yields_by_preparation.get(prep_id) or Decimal('1')
        unit_cost = (total / rendimiento) if rendimiento > 0 else Decimal('0')
        result = {'costo_total': total, 'costo_unitario': unit_cost}
        results[prep_id] = result
        resolving.discard(prep_id)
        return result

    for prep_id in set(components_by_preparation.keys()) | set(yields_by_preparation.keys()):
        resolve(prep_id)

    return results


def _load_preparation_structure():
    """
    Consulta VGRecetaPreparacion/VGPreparacion y arma la estructura del árbol de subrecetas,
    compartida por el costeo (_load_preparation_cost_map) y el descuento de inventario al cobrar
    (_compute_pedido_ingredient_needs).

    Devuelve (components_by_preparation, yields_by_preparation).
    """
    components_by_preparation = {}
    for component in VGRecetaPreparacion.objects.all():
        preparation_id = component.preparacion_id
        components_by_preparation.setdefault(preparation_id, [])
        if component.ingrediente_id:
            components_by_preparation[preparation_id].append({
                'tipo': 'ingrediente',
                'referencia_id': component.ingrediente_id,
                'cantidad': component.cantidad_requerida,
            })
        elif component.sub_preparacion_id:
            components_by_preparation[preparation_id].append({
                'tipo': 'sub_preparacion',
                'referencia_id': component.sub_preparacion_id,
                'cantidad': component.cantidad_requerida,
            })

    yields_by_preparation = dict(VGPreparacion.objects.values_list('id', 'rendimiento_cantidad'))
    return components_by_preparation, yields_by_preparation


def _load_preparation_cost_map():
    """Consulta VGRecetaPreparacion/VGIngrediente/VGPreparacion y devuelve el costo calculado de cada subreceta."""
    components_by_preparation, yields_by_preparation = _load_preparation_structure()
    ingredient_costs = {
        row['id']: _costo_unitario_efectivo(row['costo_unitario'], row['precio_compra'], row['peso_real'])
        for row in VGIngrediente.objects.values('id', 'costo_unitario', 'precio_compra', 'peso_real')
    }
    return _compute_preparation_cost_map(components_by_preparation, ingredient_costs, yields_by_preparation)


def _product_recipe_components(product):
    """
    Componentes (ingrediente o subreceta) que se descuentan al vender 1 unidad de `product`.
    Si el producto está vinculado a una receta o a una subreceta (receta_vinculada /
    subreceta_vinculada), usa los componentes de esa receta/subreceta en vez de su propia tabla
    `receta`, que para productos vinculados está vacía — así una misma receta maestra puede
    venderse bajo varios productos (ej. distintas presentaciones o precios) sin duplicarla.
    """
    if product.receta_vinculada_id:
        source = product.receta_vinculada.receta.all()
        return [
            {
                'tipo': 'ingrediente' if component.ingrediente_id else 'preparacion',
                'referencia_id': component.ingrediente_id or component.preparacion_id,
                'cantidad': component.cantidad_requerida,
            }
            for component in source
        ]
    if product.subreceta_vinculada_id:
        source = product.subreceta_vinculada.componentes.all()
        return [
            {
                'tipo': 'ingrediente' if component.ingrediente_id else 'preparacion',
                'referencia_id': component.ingrediente_id or component.sub_preparacion_id,
                'cantidad': component.cantidad_requerida,
            }
            for component in source
        ]
    return [
        {
            'tipo': 'ingrediente' if component.ingrediente_id else 'preparacion',
            'referencia_id': component.ingrediente_id or component.preparacion_id,
            'cantidad': component.cantidad_requerida,
        }
        for component in product.receta.all()
    ]


def _add_preparation_needs(prep_id, quantity_needed, components_by_preparation, yields_by_preparation, needs, resolving):
    """
    Descompone `quantity_needed` unidades de la subreceta `prep_id` en ingredientes crudos,
    prorrateando cada componente por rendimiento_cantidad (ej: si el plato lleva 200g de una
    salsa cuyo lote rinde 1000g, se descuenta 1/5 de cada ingrediente de esa salsa), y
    recursando en sub-subrecetas anidadas. Acumula el resultado en `needs`
    ({ingrediente_id: Decimal}). Si hay un ciclo, esa rama se ignora en vez de recursar infinito.
    """
    if prep_id in resolving:
        return
    resolving.add(prep_id)

    rendimiento = yields_by_preparation.get(prep_id) or Decimal('1')
    factor = (quantity_needed / rendimiento) if rendimiento > 0 else Decimal('0')
    for component in components_by_preparation.get(prep_id, []):
        amount = factor * component['cantidad']
        if component['tipo'] == 'ingrediente':
            needs[component['referencia_id']] = needs.get(component['referencia_id'], Decimal('0')) + amount
        else:
            _add_preparation_needs(
                component['referencia_id'], amount, components_by_preparation, yields_by_preparation, needs, resolving,
            )

    resolving.discard(prep_id)


def _porcion_tabla_racion(grupo_id, producto, peso_gramos):
    """
    La celda de la tabla de raciones del tramo más cercano a `peso_gramos`, TAL COMO está escrita:
    gramos del acompañante si es de peso, unidades si no. None si no hay ninguna fila para este
    grupo+producto. La usan el descuento de inventario (que la convierte a multiplicador de receta, ver
    _resolver_cantidad_tabla_racion_por_tamano) y la comanda (que la imprime tal cual).
    """
    if not grupo_id:
        return None
    consulta = VGGrupoOpcionRacionPorTamano.objects.filter(grupo_id=grupo_id, producto_id=producto.id)
    if peso_gramos is None:
        # El tramo 1 con unidad explícita representa una porción fija por plato.
        consulta = consulta.filter(tramo_peso_gramos=1, unidad_porcion__in=('g', 'u'))
        peso_gramos = 1
    filas = list(consulta.values_list('tramo_peso_gramos', 'cantidad', 'unidad_porcion'))
    if not filas:
        return None

    def _distancia(fila):
        tramo = fila[0]
        return (abs(Decimal(tramo) - Decimal(peso_gramos)), -tramo)

    _, cantidad, unidad = min(filas, key=_distancia)
    return cantidad, unidad or ('g' if producto.venta_por_peso else 'u')


def racion_acompanante_para_comanda(opcion, detalle):
    """
    Cuánto lleva de `opcion.producto` (una guarnición de grupo dinámico) el plato `detalle`, para escribirlo en
    la comanda. Sigue las mismas reglas que el descuento de inventario (_resolver_multiplicador_acompanante):

      1. Tabla de raciones por tamaño: la celda del tramo más cercano, en gramos si la guarnición es de peso o en
         unidades si no, por la cantidad de platos.
      2. Sin tabla pero con gramos_base_racion: raciones completas (mínimo 1) por la cantidad de platos.
      3. Sin ninguna: a la par del plato (gramos del plato si la guarnición es de peso; si no, una por plato).

    Devuelve {'valor': Decimal, 'unidad': 'g' | 'u' | 'rac'}.
    """
    producto = opcion.producto
    cantidad_platos = Decimal(detalle.cantidad)
    porcion = _porcion_tabla_racion(opcion.grupo_id, producto, detalle.peso_gramos)
    if porcion is not None:
        cantidad, unidad = porcion
        return {'valor': cantidad * cantidad_platos, 'unidad': unidad}

    gramos_base = opcion.grupo.gramos_base_racion if opcion.grupo_id else None
    if gramos_base and detalle.peso_gramos:
        raciones = (detalle.peso_gramos / Decimal(gramos_base)).quantize(Decimal('1'), rounding=ROUND_HALF_UP)
        return {'valor': cantidad_platos * max(raciones, Decimal('1')), 'unidad': 'rac'}

    if detalle.peso_gramos and producto.venta_por_peso:
        return {'valor': detalle.peso_gramos * cantidad_platos, 'unidad': 'g'}
    return {'valor': cantidad_platos, 'unidad': 'u'}


def _resolver_cantidad_tabla_racion_por_tamano(grupo_id, producto, peso_gramos):
    """
    Busca en VGGrupoOpcionRacionPorTamano las filas configuradas para
    (grupo, producto) y devuelve la cantidad de la fila cuyo tramo_peso_gramos
    esté MÁS CERCA (valor absoluto) de `peso_gramos`, ya convertida al
    multiplicador que hay que aplicarle a la receta propia de `producto`.

    Esto cubre automáticamente pesos intermedios (sin fila exacta) y pesos
    fuera de rango (por debajo del tramo más chico o por encima del más
    grande) sin casos especiales: el tramo límite más cercano gana igual. En
    empate exacto entre dos tramos se prefiere el más grande.

    Devuelve None si no hay NINGUNA fila para este grupo+producto — así el
    llamador cae al comportamiento de siempre (gramos_base_racion, o escalar
    a la par del plato). Cuando sí hay filas, la tabla manda sobre
    gramos_base_racion, sin importar qué tenga configurado el grupo.
    """
    porcion = _porcion_tabla_racion(grupo_id, producto, peso_gramos)
    if porcion is None:
        return None
    cantidad, unidad = porcion
    if unidad == 'g':
        # La celda de la tabla está en GRAMOS del acompañante, pero su receta
        # propia (_product_recipe_components) está definida por KILOGRAMO —
        # igual que precio_venta en VGProducto.venta_por_peso — así que hay
        # que convertir antes de que el llamador la use como multiplicador.
        # OJO: si venta_por_peso no coincide con lo que la fila realmente
        # representa (ej. un producto contado en unidades quedó marcado por
        # error como venta_por_peso), esto la divide entre 1000 en silencio y
        # el descuento de inventario sale ~1000 veces más chico, sin ningún
        # error visible — por eso TablaRacionesPorTamanoTests (tests.py)
        # compara contra la tabla física completa vía /api/pedidos/cobro/,
        # no solo prueba el lookup aislado.
        return cantidad / Decimal('1000')
    return cantidad


def _resolver_multiplicador_acompanante(opcion, detalle, cantidad_platos):
    """
    Cuánto multiplicar la receta propia del acompañante elegido (`opcion`, ej. "Yuca al vapor"
    o "Arepas") para saber qué descontar de inventario.

    Si el grupo tiene una tabla de raciones por tamaño configurada para este
    producto específico (VGGrupoOpcionRacionPorTamano), esa tabla MANDA: se
    usa el tramo más cercano al peso pedido (ver
    _resolver_cantidad_tabla_racion_por_tamano) porque estas cantidades vienen
    de una referencia física con valores desiguales por tamaño, no de una
    fórmula.

    Si no hay tabla para este producto y su grupo define gramos_base_racion,
    el acompañante se sirve en RACIONES completas según el peso del plato
    principal (ej: 250g de carne = 1 ración), redondeando a la ración más
    cercana con un mínimo de 1 — así un corte de 490g (casi 2 raciones) no se
    queda corto solo porque le faltaron 10g para el siguiente umbral, ni un
    corte de 1000g se queda en una sola ración de acompañante.

    Sin tabla ni gramos_base_racion, cae al comportamiento de siempre: escalar
    a la par del peso/cantidad del plato principal.
    """
    grupo_id = opcion.grupo_id
    if grupo_id and opcion.producto_id:
        cantidad_tabla = _resolver_cantidad_tabla_racion_por_tamano(
            grupo_id, opcion.producto, detalle.peso_gramos,
        )
        if cantidad_tabla is not None:
            return Decimal(detalle.cantidad) * cantidad_tabla

    gramos_base = opcion.grupo.gramos_base_racion if grupo_id else None
    if not gramos_base or not detalle.peso_gramos:
        return cantidad_platos

    raciones_exactas = detalle.peso_gramos / Decimal(gramos_base)
    raciones = raciones_exactas.quantize(Decimal('1'), rounding=ROUND_HALF_UP)
    if raciones < 1:
        raciones = Decimal('1')
    return Decimal(detalle.cantidad) * raciones


def _factor_merma_de(ingrediente, ignorar_interruptor=False):
    """
    Cuanto hay que descontar del inventario por cada unidad de receta de `ingrediente`: contenido del envase /
    peso real (ej. envase de 1000 g y peso real de 500 g -> 2: una receta de 500 g descuenta 1000 g). Vale 1 si el
    ingrediente no descuenta merma (VGIngrediente.descuenta_merma apagado), se mide por "unidad" o no tiene merma
    (peso real vacio o no menor al envase). `ignorar_interruptor` da el factor teorico aunque este apagado.
    """
    contenido, real = ingrediente.contenido_envase, ingrediente.peso_real
    if not ignorar_interruptor and not ingrediente.descuenta_merma:
        return Decimal('1')
    if ingrediente.unidad_medida == 'unidad' or not contenido or not real or not (0 < real < contenido):
        return Decimal('1')
    return Decimal(contenido) / Decimal(real)


def _aplicar_merma_a_necesidades(needs):
    """
    Ajusta lo que hay que descontar al vender (`needs`, en la cantidad de la receta = gramos aprovechables) a lo que
    de verdad se consume del inventario, para los ingredientes con VGIngrediente.descuenta_merma encendido.
    Devuelve (necesidades_ajustadas, merma_por_ingrediente), donde merma es la parte extra que se descuenta
    (ej. receta de 500 g con factor 2 -> se descuentan 1000 g, merma 500 g). Los costos NO se tocan: el costo por
    gramo aprovechable ya incluye la merma, asi que cantidad de receta x costo sigue siendo el costo del plato.
    """
    if not needs:
        return needs, {}
    ajustadas = dict(needs)
    merma = {}
    candidatos = VGIngrediente.objects.filter(id__in=list(needs), descuenta_merma=True).exclude(unidad_medida='unidad')
    for ingrediente in candidatos:
        factor = _factor_merma_de(ingrediente)
        base = needs[ingrediente.id]
        if factor <= 1 or base <= 0:
            continue
        ajustadas[ingrediente.id] = base * factor
        merma[ingrediente.id] = base * factor - base
    return ajustadas, merma


def _texto_merma(merma, unidad):
    """' (incluye 500 g de merma)' para el motivo del movimiento de inventario, o '' si no hubo merma."""
    if not merma or merma <= 0:
        return ''
    cantidad = merma.quantize(Decimal('0.01')).normalize()
    return f' (incluye {cantidad:f} {unidad} de merma)'


def _compute_pedido_ingredient_needs(pedido, components_by_preparation, yields_by_preparation):
    """
    Cuánto de cada VGIngrediente hay que descontar del inventario al cobrar `pedido`: recorre
    cada línea (VGDetallePedido), sus adicionales (VGDetallePedidoAdicional) y sus opciones
    elegidas (VGDetallePedidoOpcion, ej. "Acompañante: Arepas"), expandiendo recetas/subrecetas
    hasta llegar a ingredientes crudos.

    Devuelve {ingrediente_id: Decimal cantidad}.
    """
    needs = {}
    for detalle in pedido.detalles.all():
        peso_factor = (detalle.peso_gramos / Decimal('1000')) if detalle.peso_gramos else Decimal('1')
        cantidad_platos = Decimal(detalle.cantidad) * peso_factor
        for component in _product_recipe_components(detalle.producto):
            amount = component['cantidad'] * cantidad_platos
            if component['tipo'] == 'ingrediente':
                needs[component['referencia_id']] = needs.get(component['referencia_id'], Decimal('0')) + amount
            else:
                _add_preparation_needs(
                    component['referencia_id'], amount, components_by_preparation, yields_by_preparation, needs, set(),
                )

        for addon in detalle.adicionales.all():
            _add_preparation_needs(
                addon.preparacion_id, Decimal(addon.cantidad),
                components_by_preparation, yields_by_preparation, needs, set(),
            )

        for opcion in detalle.opciones.all():
            multiplicador = _resolver_multiplicador_acompanante(opcion, detalle, cantidad_platos)
            if opcion.producto_id:
                # Acompañante de un grupo dinámico (ej. "Yuca al vapor" elegida de
                # Guarniciones): descuenta según SU PROPIA receta, escalada por raciones
                # (ver _resolver_multiplicador_acompanante) si el grupo las define.
                for component in _product_recipe_components(opcion.producto):
                    amount = component['cantidad'] * multiplicador
                    if component['tipo'] == 'ingrediente':
                        needs[component['referencia_id']] = needs.get(component['referencia_id'], Decimal('0')) + amount
                    else:
                        _add_preparation_needs(
                            component['referencia_id'], amount,
                            components_by_preparation, yields_by_preparation, needs, set(),
                        )
                continue
            _add_preparation_needs(
                opcion.preparacion_id, multiplicador,
                components_by_preparation, yields_by_preparation, needs, set(),
            )

    return needs


def _compute_product_recipe_cost(product, preparation_cost_map, config=None):
    """
    Costea un VGProducto (receta) sumando (cantidad_requerida x costo) de sus
    ingredientes y subrecetas, y le suma el % de rendimiento global — esta
    función solo se usa para costear RECETAS (VGProducto de categoría
    'Recetas' o el `receta` propio de cualquier producto), nunca subrecetas,
    así que el buffer siempre aplica aquí (ver _aplicar_rendimiento_receta).
    """
    total = Decimal('0')
    for component in product.receta.all():
        if component.ingrediente_id:
            ingredient_cost = _costo_unitario_efectivo(
                component.ingrediente.costo_unitario,
                component.ingrediente.precio_compra,
                component.ingrediente.peso_real,
            ) if component.ingrediente else Decimal('0')
            total += component.cantidad_requerida * ingredient_cost
        elif component.preparacion_id:
            costs = preparation_cost_map.get(component.preparacion_id, {'costo_unitario': Decimal('0')})
            total += component.cantidad_requerida * costs['costo_unitario']
    return _aplicar_rendimiento_receta(total, config)


def _compute_product_unit_cost(product, ingredient_costs, preparation_cost_map, config=None):
    """
    Costea 1 unidad vendible de `product` (o 1 kg si es venta_por_peso, mismo
    criterio que _compute_pedido_ingredient_needs) usando _product_recipe_components
    — a diferencia de _compute_product_recipe_cost, sí resuelve productos vinculados
    a una receta/subreceta (receta_vinculada/subreceta_vinculada), cuya tabla propia
    `receta` está vacía.

    El % de rendimiento global se suma SIEMPRE QUE el costo represente una
    receta (`receta_vinculada` o la tabla `receta` propia del producto) — pero
    NO cuando el producto está vinculado directamente a una subreceta
    (`subreceta_vinculada`), porque ahí el costo es el de la subreceta en sí,
    no el de una receta de plato. Ver el docstring de VGConfiguracionCosteo.
    """
    total = Decimal('0')
    for component in _product_recipe_components(product):
        if component['tipo'] == 'ingrediente':
            total += component['cantidad'] * ingredient_costs.get(component['referencia_id'], Decimal('0'))
        else:
            costs = preparation_cost_map.get(component['referencia_id'], {'costo_unitario': Decimal('0')})
            total += component['cantidad'] * costs['costo_unitario']
    if product.subreceta_vinculada_id:
        return total
    return _aplicar_rendimiento_receta(total, config)


def _snapshot_costo_venta_detalles(pedido, ingredient_costs, preparation_cost_map, unit_cost_cache=None):
    """
    Congela en cada VGDetallePedido de `pedido` el costo de receta por unidad
    (VGDetallePedido.costo_unitario_venta) usando los costos de ingredientes
    VIGENTES en este momento. Se llama justo en el momento del cobro —el mismo
    punto donde ya se descuenta inventario en pedidos_cobro_view / _emitir_factura—
    para que el margen de ganancia de una venta ya cobrada no cambie después si
    sube o baja el costo de un ingrediente. `unit_cost_cache` es opcional, para
    reusar costos ya calculados entre pedidos de un mismo cobro combinado.
    """
    if unit_cost_cache is None:
        unit_cost_cache = {}
    # El margen de produccion vigente se congela junto al costo (ya viene sumado dentro de
    # costo_unitario_venta para las recetas): asi el reporte detallado puede separar el costo
    # puro del margen sin recalcular nada con valores de hoy.
    config = VGConfiguracionCosteo.obtener_config()
    margen_produccion = config.rendimiento_receta_pct or Decimal('0')
    detalles = list(pedido.detalles.all())
    for detalle in detalles:
        if detalle.producto_id not in unit_cost_cache:
            unit_cost_cache[detalle.producto_id] = _compute_product_unit_cost(
                detalle.producto, ingredient_costs, preparation_cost_map, config,
            )
        detalle.costo_unitario_venta = unit_cost_cache[detalle.producto_id]
        detalle.margen_produccion_pct_venta = margen_produccion
    if detalles:
        VGDetallePedido.objects.bulk_update(detalles, ['costo_unitario_venta', 'margen_produccion_pct_venta'])


def _tasas_venta_por_pedido(pedido_ids):
    """
    Resuelve, para cada pedido en `pedido_ids`, la tasa de cambio a la que se
    congeló su venta — para poder sumar ventas históricas en bolívares sin que
    el total dependa de la tasa vigente en el momento en que alguien mira el
    reporte (ver _calcular_margen_periodo). Prioridad:
      1. El VGPago directo del pedido (flujo "mesero cobra directo", ya no se
         genera para pedidos nuevos pero se conserva para el histórico) — su
         propia tasa_cambio_referencia, congelada al cobrar.
      2. Si el pedido quedó facturado, la tasa_cambio_referencia de esa
         VGFactura, congelada al emitirla.
      3. Si el pedido se cobró con nota de entrega, la tasa_cambio_referencia
         de esa VGNotaEntrega, congelada al emitirla — mismo criterio que la
         factura: la tasa de LA VENTA es la de emisión, no la de los abonos
         que se cobren después.
      4. Si ninguno de los anteriores tiene tasa (dato viejo sin backfill, o
         pedido marcado pagado sin pasar por ninguno de esos flujos), la
         última VGTasaCambio conocida en o antes de la fecha del pedido —
         mismo criterio que usa migrations.0031 para rellenar historicos.
    Devuelve {pedido_id: Decimal|None} — None solo si tampoco hay ninguna
    VGTasaCambio anterior a la fecha del pedido (instalación sin historial).
    """
    pedido_ids = set(pedido_ids)
    if not pedido_ids:
        return {}

    tasa_por_pedido = {}
    for pedido_id, tasa in (
        VGPago.objects
        .filter(pedido_id__in=pedido_ids, estado='completado', tasa_cambio_referencia__isnull=False)
        .order_by('fecha_pago')
        .values_list('pedido_id', 'tasa_cambio_referencia')
    ):
        tasa_por_pedido.setdefault(pedido_id, tasa)

    faltantes = pedido_ids - tasa_por_pedido.keys()
    if faltantes:
        for factura_id, tasa, pedido_id in (
            VGFactura.objects
            .filter(pedidos__id__in=faltantes, tasa_cambio_referencia__isnull=False)
            .order_by('fecha_emision')
            .values_list('id', 'tasa_cambio_referencia', 'pedidos__id')
        ):
            tasa_por_pedido.setdefault(pedido_id, tasa)

    faltantes = pedido_ids - tasa_por_pedido.keys()
    if faltantes:
        for nota_id, tasa, pedido_id in (
            VGNotaEntrega.objects
            .filter(pedidos__id__in=faltantes, tasa_cambio_referencia__isnull=False)
            .order_by('fecha_emision')
            .values_list('id', 'tasa_cambio_referencia', 'pedidos__id')
        ):
            tasa_por_pedido.setdefault(pedido_id, tasa)

    faltantes = pedido_ids - tasa_por_pedido.keys()
    if faltantes:
        fechas_por_pedido = dict(VGPedido.objects.filter(id__in=faltantes).values_list('id', 'fecha_creacion'))
        for pedido_id in faltantes:
            fecha = fechas_por_pedido.get(pedido_id)
            tasa_por_pedido[pedido_id] = tasa_para_fecha(fecha.date()) if fecha else None

    return tasa_por_pedido


def _calcular_margen_periodo(desde, hasta):
    """
    Ventas, costo de ingredientes y ganancia por producto vendido (pedidos
    pagados) entre `desde` y `hasta`, ambos inclusive. Extraido de
    reporte_margen_ganancia_view para que reporte_estado_resultados_view
    (contabilidad_views.py) pueda reusar el mismo calculo de "ventas totales"
    y "costo de ingredientes" sin duplicar la logica de costeo — ver el
    docstring de esa vista para el criterio de costo historico vs. estimado.

    total_ingreso_bs suma, registro por registro, ingreso_del_detalle x
    tasa_de_SU_pedido (ver _tasas_venta_por_pedido) — nunca ingreso_total (en
    USD) x una tasa única del momento en que se pide el reporte, que es lo
    que hacía que el mismo período mostrara un total en bolívares distinto
    según cuándo se consultara. costo_ingredientes_total NO tiene un
    equivalente per-record: el costeo de ingredientes es un costo unitario
    corriente (VGIngrediente.costo_unitario, promedio móvil), no una
    transacción con su propia tasa congelada, así que no hay de dónde sacar
    "la tasa de esta porción de costo" — su versión en bolívares se calcula
    aparte en reporte_estado_resultados_view con la tasa del cierre del
    período, no aquí.

    Devuelve (filas, total_ingreso, total_costo, total_ingreso_bs).
    """
    detalles = list(
        VGDetallePedido.objects
        .filter(
            pedido__estado='pagado',
            pedido__fecha_creacion__date__gte=desde,
            pedido__fecha_creacion__date__lte=hasta,
        )
        .select_related('producto__categoria')
    )

    tasas_por_pedido = _tasas_venta_por_pedido({detalle.pedido_id for detalle in detalles})

    ingredient_costs = {
        row['id']: _costo_unitario_efectivo(row['costo_unitario'], row['precio_compra'], row['peso_real'])
        for row in VGIngrediente.objects.values('id', 'costo_unitario', 'precio_compra', 'peso_real')
    }
    preparation_cost_map = _load_preparation_cost_map()
    config_costeo = VGConfiguracionCosteo.obtener_config()
    unit_cost_cache = {}

    total_ingreso_bs = Decimal('0')
    filas_por_producto = {}
    for detalle in detalles:
        tasa_pedido = tasas_por_pedido.get(detalle.pedido_id)
        if tasa_pedido:
            total_ingreso_bs += detalle.subtotal * tasa_pedido
        producto = detalle.producto
        peso_factor = (detalle.peso_gramos / Decimal('1000')) if detalle.peso_gramos else Decimal('1')
        cantidad_equivalente = Decimal(detalle.cantidad) * peso_factor

        if detalle.costo_unitario_venta is not None:
            costo_unitario = detalle.costo_unitario_venta
            es_estimado = False
        else:
            if producto.id not in unit_cost_cache:
                unit_cost_cache[producto.id] = _compute_product_unit_cost(
                    producto, ingredient_costs, preparation_cost_map, config_costeo,
                )
            costo_unitario = unit_cost_cache[producto.id]
            es_estimado = True

        fila = filas_por_producto.setdefault(producto.id, {
            'producto_id': producto.id,
            'nombre': producto.nombre,
            'categoria': producto.categoria.nombre if producto.categoria_id else '',
            'venta_por_peso': producto.venta_por_peso,
            'cantidad_vendida': Decimal('0'),
            'ingreso_total': Decimal('0'),
            'costo_total': Decimal('0'),
            'costo_estimado': False,
        })
        fila['cantidad_vendida'] += cantidad_equivalente
        fila['ingreso_total'] += detalle.subtotal
        fila['costo_total'] += costo_unitario * cantidad_equivalente
        if es_estimado:
            fila['costo_estimado'] = True

    filas = []
    total_ingreso = Decimal('0')
    total_costo = Decimal('0')
    for fila in filas_por_producto.values():
        ganancia_monto = fila['ingreso_total'] - fila['costo_total']
        ganancia_pct = (ganancia_monto / fila['ingreso_total'] * Decimal('100')) if fila['ingreso_total'] > 0 else Decimal('0')
        total_ingreso += fila['ingreso_total']
        total_costo += fila['costo_total']
        filas.append({
            'producto_id': fila['producto_id'],
            'nombre': fila['nombre'],
            'categoria': fila['categoria'],
            'cantidad_vendida': str(fila['cantidad_vendida'].quantize(Decimal('0.01'))),
            'unidad': 'kg' if fila['venta_por_peso'] else 'unidad',
            'ingreso_total': str(fila['ingreso_total'].quantize(Decimal('0.01'))),
            'costo_total': str(fila['costo_total'].quantize(Decimal('0.01'))),
            'ganancia_monto': str(ganancia_monto.quantize(Decimal('0.01'))),
            'ganancia_pct': str(ganancia_pct.quantize(Decimal('0.01'))),
            'costo_estimado': fila['costo_estimado'],
        })

    filas.sort(key=lambda item: Decimal(item['ingreso_total']), reverse=True)

    return filas, total_ingreso, total_costo, total_ingreso_bs


def _costo_con_margen_detalle(
    detalle, costo_puro_cache, ingredient_costs, preparation_cost_map, config_sin_rendimiento, margen_produccion_actual,
):
    """
    Costo (con margen de produccion) de UNA unidad vendible de la linea `detalle` — el mismo
    criterio historico de reporte_margen_ganancia_view, para que el estado de resultados y el
    reporte de margen por plato den el mismo costo (ver su docstring):
      - con costo congelado al cobrar (costo_unitario_venta): se usa ese; si tambien se congelo el
        margen de produccion de ese dia, el costo ya lo trae sumado para las recetas (no para un
        producto ligado a una subreceta), asi que se separa y se vuelve a sumar una sola vez;
      - sin costo congelado (ventas de antes de que existiera): el costo actual de la receta
        (estimado), con el margen de hoy.
    Devuelve (costo_con_margen_unitario, costo_estimado).
    """
    producto = detalle.producto
    cien = Decimal('100')
    if detalle.costo_unitario_venta is not None:
        if detalle.margen_produccion_pct_venta is not None:
            margen_pct = detalle.margen_produccion_pct_venta
            costo_unitario = (
                detalle.costo_unitario_venta if producto.subreceta_vinculada_id
                else detalle.costo_unitario_venta / (Decimal('1') + margen_pct / cien)
            )
        else:
            margen_pct = margen_produccion_actual
            costo_unitario = detalle.costo_unitario_venta
        costo_estimado = False
    else:
        if producto.id not in costo_puro_cache:
            costo_puro_cache[producto.id] = _compute_product_unit_cost(
                producto, ingredient_costs, preparation_cost_map, config_sin_rendimiento,
            )
        costo_unitario = costo_puro_cache[producto.id]
        margen_pct = margen_produccion_actual
        costo_estimado = True
    return costo_unitario * (Decimal('1') + margen_pct / cien), costo_estimado


def reporte_margen_ganancia_view(request):
    """
    Margen de ganancia DETALLADO, fila por fila (una por cada VGDetallePedido,
    sin sumar entre pedidos distintos) agrupado por seccion = PRODUCTO — mismo
    patron que reporte_movimiento_productos_view (contabilidad_views.py), pero
    con ingreso/costo/ganancia por fila en vez de solo cantidad. Cada seccion
    lleva un total al final (suma de todas sus filas).

    ESTRICTAMENTE historico, a proposito — este reporte NUNCA recalcula con
    valores de HOY una venta que ya paso:
      - `ingreso` de cada fila sale de VGDetallePedido.precio_unitario/subtotal,
        que se congela en la LINEA del pedido al crearla (ver pedido_create_view)
        y nunca se vuelve a sincronizar contra producto.precio_venta despues —
        si el precio del plato cambia hoy, las ventas de ayer (o del año
        pasado) siguen mostrando el precio al que se vendieron en su momento.
        Se resta la parte proporcional de los descuentos registrados en el pedido
        y en la nota. El descuento reduce el ingreso, no el costo del plato.
      - `costo` de cada fila sale de VGDetallePedido.costo_unitario_venta,
        congelado en el momento del COBRO (ver _snapshot_costo_venta_detalles)
        con los costos de ingredientes vigentes ESE dia — si el costo de un
        ingrediente de la receta cambia hoy, las ventas ya cobradas no se
        recalculan con el costo nuevo.
      - El costo actual de la receta (_compute_product_unit_cost) SOLO se usa
        como ultimo recurso, fila por fila, para ventas de antes de que
        costo_unitario_venta existiera (o cualquier fila vieja sin snapshot) —
        y esa fila puntual (no toda la seccion) queda marcada con
        'costo_estimado': true para que quede clarisimo que esa fila en
        particular no es costo historico real. Nunca extiendas esa estimacion
        a filas que SI tienen su propio costo_unitario_venta congelado.
      - `costo` es el costo PURO de la receta/sub-receta anclada al producto
        (ingredientes), sin margen de produccion ni de ganancia. El margen de
        produccion vigente el dia del cobro se congela en
        VGDetallePedido.margen_produccion_pct_venta; con el se separa el costo
        puro (el costo congelado ya trae ese margen sumado para las recetas, no
        para un producto ligado a una subreceta) y se calcula `costo_con_margen`
        = costo puro x (1 + margen). La ganancia se calcula contra
        `costo_con_margen`, igual que el reporte por producto
        (reporte_margen_productos_view). Una fila vieja sin margen congelado usa
        el margen de HOY y queda marcada con 'margen_estimado': true.

    Cada fila trae ademas pedido_id y, si existe, la nota de entrega asociada
    a ese pedido (nota_entrega_id/nota_entrega_codigo), igual que en
    reporte_movimiento_productos_view, para poder rastrear cualquier fila
    hasta el documento de venta real.

    Solo incluye ventas COBRADAS, con la misma base que el estado de resultados para que los dos den el
    mismo costo de ventas: las lineas de las notas de entrega pagadas o abonadas parcialmente, por la fecha
    de emision de la nota. Una nota pendiente de pago no entra hasta que se abona; una nota abonada a
    medias cuenta solo la parte cobrada (ingreso, costo y cantidades en la misma proporcion; la fila lo
    indica en `fraccion_cobrada`).
    `totales` conserva los totales de productos. `resumen_ventas` agrega servicios,
    delivery y otros cargos, con ajustes históricos explícitos y redondeo, para
    conciliar el ingreso general y la utilidad bruta con el estado de resultados.
    """
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    desde_raw = request.GET.get('desde')
    hasta_raw = request.GET.get('hasta')
    try:
        desde = date.fromisoformat(desde_raw) if desde_raw else timezone.localdate()
        hasta = date.fromisoformat(hasta_raw) if hasta_raw else timezone.localdate()
    except ValueError:
        return _auth_response({'ok': False, 'message': 'Las fechas no son validas.'}, status=400)
    if desde > hasta:
        return _auth_response({'ok': False, 'message': '"Desde" no puede ser posterior a "Hasta".'}, status=400)

    return _auth_response({
        'ok': True,
        'desde': desde.isoformat(),
        'hasta': hasta.isoformat(),
        **armar_margen_ganancia_detallado(desde, hasta),
    })


def armar_margen_ganancia_detallado(desde, hasta):
    """
    Los datos de reporte_margen_ganancia_view para el rango [desde, hasta] (fechas): una seccion por
    producto con sus ventas linea por linea y los totales del periodo. Lo usan la pantalla (JSON) y el
    PDF del reporte, para que los dos muestren exactamente los mismos numeros. Ver el docstring de la
    vista para el criterio de costo (historico, congelado al cobrar) y de que ventas entran (las cobradas,
    igual que el estado de resultados).
    """
    # Misma base que reporte_estado_resultados_view: notas pagadas o abonadas parcialmente, por fecha de
    # emision. Un pedido queda "pagado" apenas se cobra en caja aunque el dinero de la nota aun no se haya
    # abonado; contar esos pedidos hacia que este reporte diera mas costo que el estado de resultados.
    notas_cobradas = (
        VGNotaEntrega.objects
        .filter(
            fecha_emision__date__gte=desde,
            fecha_emision__date__lte=hasta,
            estado__in=['pagada', 'abonada_parcial'],
        )
        .order_by('fecha_emision', 'id')
        .prefetch_related('pedidos__detalles__producto__categoria')
    )

    # Costos de ingredientes/preparaciones ACTUALES — solo se usan como ultimo
    # recurso para filas viejas sin costo_unitario_venta congelado (ver
    # docstring). Cargarlos una sola vez, no por fila.
    ingredient_costs = {
        row['id']: _costo_unitario_efectivo(row['costo_unitario'], row['precio_compra'], row['peso_real'])
        for row in VGIngrediente.objects.values('id', 'costo_unitario', 'precio_compra', 'peso_real')
    }
    preparation_cost_map = _load_preparation_cost_map()
    # Solo para filas sin costo congelado: costo puro actual (sin margen de produccion).
    costo_puro_cache = {}
    config_sin_rendimiento = SimpleNamespace(rendimiento_receta_pct=Decimal('0'))
    margen_produccion_actual = VGConfiguracionCosteo.obtener_config().rendimiento_receta_pct or Decimal('0')
    cien = Decimal('100')

    from .margen_ventas import desglosar_venta_nota

    resumen_ventas = {campo: Decimal('0') for campo in (
        'productos_bruto', 'descuentos_productos', 'productos_neto', 'servicios_total',
        'delivery_total', 'impuestos_total', 'propinas_total', 'ajustes_notas_total', 'ingreso_total',
    )}
    ajustes_notas = []
    secciones_por_producto = {}
    lineas_cobradas = []
    for nota in notas_cobradas:
        desglose = desglosar_venta_nota(nota)
        fraccion_cobrada = desglose['fraccion_cobrada']
        for campo, importe in desglose['totales'].items():
            resumen_ventas[campo] += importe
        ajuste = desglose['totales']['ajustes_notas_total'].quantize(Decimal('0.000001'))
        if ajuste:
            ajustes_notas.append({
                'nota_entrega_id': nota.id, 'nota_entrega_codigo': nota.codigo,
                'fecha_hora': timezone.localtime(nota.fecha_emision).isoformat(),
                'monto': str(ajuste),
            })
        for pedido in nota.pedidos.all():
            for detalle in pedido.detalles.all():
                lineas_cobradas.append((
                    nota, fraccion_cobrada, desglose['factores_pedido'][pedido.pk], pedido, detalle,
                ))

    for nota, fraccion_cobrada, factor_descuento, pedido, detalle in lineas_cobradas:
        producto = detalle.producto
        seccion = secciones_por_producto.setdefault(producto.id, {
            'producto_id': producto.id,
            'nombre': producto.nombre,
            'categoria_id': producto.categoria_id,
            'categoria': producto.categoria.nombre if producto.categoria_id else 'Sin categoría',
            'filas': [],
            'total_unidades': Decimal('0'),
            'total_kg': Decimal('0'),
            'total_ingreso_bruto': Decimal('0'),
            'total_descuento': Decimal('0'),
            'total_ingreso': Decimal('0'),
            'total_costo': Decimal('0'),
            'total_costo_con_margen': Decimal('0'),
        })

        peso_factor = (detalle.peso_gramos / Decimal('1000')) if detalle.peso_gramos else Decimal('1')
        cantidad_equivalente = Decimal(detalle.cantidad) * peso_factor * fraccion_cobrada

        if detalle.costo_unitario_venta is not None:
            costo_estimado = False
            if detalle.margen_produccion_pct_venta is not None:
                # Venta con foto completa: el costo congelado ya trae el margen de ESE dia sumado
                # para las recetas (no para un producto ligado a una subreceta). Se separa para
                # mostrar el costo puro y sumar el margen una sola vez.
                margen_pct = detalle.margen_produccion_pct_venta
                costo_unitario = (
                    detalle.costo_unitario_venta if producto.subreceta_vinculada_id
                    else detalle.costo_unitario_venta / (Decimal('1') + margen_pct / cien)
                )
                margen_estimado = False
            else:
                # Venta vieja: se congelo el costo pero no el margen. Se toma el costo guardado
                # como costo puro y se le suma el margen de HOY (estimado).
                margen_pct = margen_produccion_actual
                costo_unitario = detalle.costo_unitario_venta
                margen_estimado = True
        else:
            if producto.id not in costo_puro_cache:
                costo_puro_cache[producto.id] = _compute_product_unit_cost(
                    producto, ingredient_costs, preparation_cost_map, config_sin_rendimiento,
                )
            costo_unitario = costo_puro_cache[producto.id]
            margen_pct = margen_produccion_actual
            costo_estimado = True
            margen_estimado = True

        costo_con_margen_unitario = costo_unitario * (Decimal('1') + margen_pct / cien)

        ingreso_bruto_linea = detalle.subtotal * fraccion_cobrada
        ingreso_linea = ingreso_bruto_linea * factor_descuento
        descuento_linea = ingreso_bruto_linea - ingreso_linea
        costo_linea = costo_unitario * cantidad_equivalente
        costo_con_margen_linea = costo_con_margen_unitario * cantidad_equivalente
        ganancia_linea = ingreso_linea - costo_con_margen_linea
        ganancia_linea_pct = (ganancia_linea / ingreso_linea * Decimal('100')) if ingreso_linea > 0 else Decimal('0')

        if producto.venta_por_peso:
            seccion['total_kg'] += cantidad_equivalente
        else:
            seccion['total_unidades'] += cantidad_equivalente
        seccion['total_ingreso_bruto'] += ingreso_bruto_linea
        seccion['total_descuento'] += descuento_linea
        seccion['total_ingreso'] += ingreso_linea
        seccion['total_costo'] += costo_linea
        seccion['total_costo_con_margen'] += costo_con_margen_linea

        seccion['filas'].append({
            'detalle_id': detalle.id,
            'pedido_id': detalle.pedido_id,
            'nota_entrega_id': nota.id,
            'nota_entrega_codigo': nota.codigo,
            # Cuando se cobro: la fecha de emision de la nota, la misma por la que se filtra el rango.
            'fecha_hora': timezone.localtime(nota.fecha_emision).isoformat(),
            'cobro_parcial': fraccion_cobrada < 1,
            'fraccion_cobrada': str(fraccion_cobrada.quantize(Decimal('0.0001'))),
            'cantidad': str(detalle.cantidad),
            'peso_gramos': str(detalle.peso_gramos) if detalle.peso_gramos is not None else None,
            'unidad': 'kg' if producto.venta_por_peso else 'unidad',
            'costo_unitario': str(costo_unitario.quantize(Decimal('0.0001'))),
            'ingreso_bruto': str(ingreso_bruto_linea.quantize(Decimal('0.01'))),
            'descuento': str(descuento_linea.quantize(Decimal('0.01'))),
            'ingreso': str(ingreso_linea.quantize(Decimal('0.01'))),
            'costo': str(costo_linea.quantize(Decimal('0.01'))),
            'margen_produccion_pct': str(margen_pct),
            'costo_con_margen': str(costo_con_margen_linea.quantize(Decimal('0.01'))),
            'margen_estimado': margen_estimado,
            'ganancia_monto': str(ganancia_linea.quantize(Decimal('0.01'))),
            'ganancia_pct': str(ganancia_linea_pct.quantize(Decimal('0.01'))),
            'costo_estimado': costo_estimado,
        })

    total_ingreso_general = Decimal('0')
    total_costo_general = Decimal('0')
    total_costo_con_margen_general = Decimal('0')
    total_lineas_general = 0
    secciones = []
    for seccion in secciones_por_producto.values():
        filas_ordenadas = sorted(seccion['filas'], key=lambda fila: fila['fecha_hora'])
        total_ganancia = seccion['total_ingreso'] - seccion['total_costo_con_margen']
        total_ganancia_pct = (total_ganancia / seccion['total_ingreso'] * Decimal('100')) if seccion['total_ingreso'] > 0 else Decimal('0')
        secciones.append({
            'producto_id': seccion['producto_id'],
            'nombre': seccion['nombre'],
            'categoria_id': seccion['categoria_id'],
            'categoria': seccion['categoria'],
            'filas': filas_ordenadas,
            'total_unidades': str(seccion['total_unidades'].quantize(Decimal('0.01'))),
            'total_kg': str(seccion['total_kg'].quantize(Decimal('0.01'))),
            'total_ingreso_bruto': str(seccion['total_ingreso_bruto'].quantize(Decimal('0.01'))),
            'total_descuento': str(seccion['total_descuento'].quantize(Decimal('0.01'))),
            'total_ingreso': str(seccion['total_ingreso'].quantize(Decimal('0.01'))),
            'total_costo': str(seccion['total_costo'].quantize(Decimal('0.01'))),
            'total_costo_con_margen': str(seccion['total_costo_con_margen'].quantize(Decimal('0.01'))),
            'total_ganancia_monto': str(total_ganancia.quantize(Decimal('0.01'))),
            'total_ganancia_pct': str(total_ganancia_pct.quantize(Decimal('0.01'))),
            'total_lineas': len(filas_ordenadas),
            'tiene_costo_estimado': any(fila['costo_estimado'] for fila in filas_ordenadas),
            'tiene_margen_estimado': any(fila['margen_estimado'] for fila in filas_ordenadas),
        })
        total_ingreso_general += seccion['total_ingreso']
        total_costo_general += seccion['total_costo']
        total_costo_con_margen_general += seccion['total_costo_con_margen']
        total_lineas_general += len(filas_ordenadas)

    secciones.sort(key=lambda item: Decimal(item['total_ingreso']), reverse=True)

    # Totales de TODAS las ventas del periodo, sumadas linea por linea: un plato que se repite
    # (varias ventas del mismo producto) cuenta cada vez, no una sola.
    total_ganancia_general = total_ingreso_general - total_costo_con_margen_general
    total_ganancia_general_pct = (
        (total_ganancia_general / total_ingreso_general * Decimal('100')) if total_ingreso_general > 0 else Decimal('0')
    )

    # Redondear una sola vez conserva el total de notas del Estado de resultados.
    # El centavo de diferencia al sumar los componentes visibles se muestra aparte.
    centavo = Decimal('0.01')
    resumen_redondeado = {campo: importe.quantize(centavo) for campo, importe in resumen_ventas.items()}
    resumen_redondeado['redondeo_total'] = resumen_redondeado['ingreso_total'] - sum(
        (resumen_redondeado[campo] for campo in (
            'productos_neto', 'servicios_total', 'delivery_total', 'impuestos_total',
            'propinas_total', 'ajustes_notas_total',
        )), Decimal('0'),
    )
    ganancia_general = resumen_ventas['ingreso_total'] - total_costo_con_margen_general
    resumen_redondeado['ganancia_monto'] = ganancia_general.quantize(centavo)
    resumen_redondeado['ganancia_pct'] = (
        ganancia_general / resumen_ventas['ingreso_total'] * cien
        if resumen_ventas['ingreso_total'] > 0 else Decimal('0')
    ).quantize(centavo)

    return {
        'secciones': secciones,
        'total_lineas': total_lineas_general,
        'resumen_ventas': {
            **{campo: str(importe) for campo, importe in resumen_redondeado.items()},
            'ajustes_notas': ajustes_notas,
        },
        'totales': {
            'ingreso_total': str(total_ingreso_general.quantize(Decimal('0.01'))),
            'costo_total': str(total_costo_general.quantize(Decimal('0.01'))),
            'costo_con_margen_total': str(total_costo_con_margen_general.quantize(Decimal('0.01'))),
            'ganancia_monto': str(total_ganancia_general.quantize(Decimal('0.01'))),
            'ganancia_pct': str(total_ganancia_general_pct.quantize(Decimal('0.01'))),
        },
    }


class MesaListView(generics.ListAPIView):
    queryset = VGMesa.objects.all().order_by('numero')
    serializer_class = MesaSerializer


class ProductoListView(generics.ListAPIView):
    queryset = (
        VGProducto.objects.filter(disponible=True)
        .select_related('categoria')
        .prefetch_related(
            'receta',
            'receta_vinculada__receta__ingrediente',
            'receta_vinculada__receta__preparacion',
            'subreceta_vinculada__componentes__ingrediente',
            'subreceta_vinculada__componentes__sub_preparacion',
            'grupos_opciones__opciones__preparacion',
            'grupos_opciones__categoria_opciones',
            'grupos_opciones__raciones_por_tamano',
        )
        .order_by('nombre')
    )
    serializer_class = ProductoSerializer

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['validar_venta'] = _validador_venta_productos()
        return context


def _motivo_bloqueo_venta(producto, costo_receta, tiene_receta):
    if producto.precio_venta <= 0:
        return 'Precio de venta en cero'
    costo = costo_receta if tiene_receta else producto.costo_estimado
    if costo is None or costo <= 0:
        return 'Sin costo registrado'
    return None


def _validador_venta_productos():
    componentes, rendimientos = _load_preparation_structure()
    costos_insumos = {
        fila['id']: _costo_unitario_efectivo(fila['costo_unitario'], fila['precio_compra'], fila['peso_real'])
        for fila in VGIngrediente.objects.values('id', 'costo_unitario', 'precio_compra', 'peso_real')
    }
    costos_subrecetas = _compute_preparation_cost_map(componentes, costos_insumos, rendimientos)
    sin_margen = SimpleNamespace(rendimiento_receta_pct=Decimal('0'))
    motivos = {}

    def validar(producto):
        if producto.pk not in motivos:
            tiene_receta = bool(_product_recipe_components(producto))
            costo_receta = _compute_product_unit_cost(producto, costos_insumos, costos_subrecetas, sin_margen)
            motivos[producto.pk] = _motivo_bloqueo_venta(producto, costo_receta, tiene_receta)
        return motivos[producto.pk]

    return validar


def _ingredientes_sin_costo_de_producto(producto, ingredient_costs, components_by_preparation, nombres_ingredientes):
    """
    Nombres de los ingredientes de la receta de `producto` (directos, o dentro de sus subrecetas
    y sub-subrecetas) cuyo costo es 0. Un ingrediente sin precio de compra aporta $0 al costo del
    producto sin dar ningun aviso, y el costo mostrado queda incompleto: esta lista permite
    senalarlo en las tablas de costo.
    """
    faltan = set()
    # Las subrecetas bloqueadas no se recorren: nombrar un ingrediente sin precio delataría su contenido.
    visitadas = ids_bloqueadas()
    if producto.subreceta_vinculada_id in visitadas:
        return []  # el producto ES la subreceta secreta: sus componentes directos son los de ella

    def revisar(ingrediente_id):
        if not ingredient_costs.get(ingrediente_id):
            faltan.add(ingrediente_id)

    def visitar(preparacion_id):
        if preparacion_id in visitadas:
            return
        visitadas.add(preparacion_id)
        for componente in components_by_preparation.get(preparacion_id, []):
            if componente['tipo'] == 'ingrediente':
                revisar(componente['referencia_id'])
            else:
                visitar(componente['referencia_id'])

    for componente in _product_recipe_components(producto):
        if componente['tipo'] == 'ingrediente':
            revisar(componente['referencia_id'])
        else:
            visitar(componente['referencia_id'])
    return sorted(nombres_ingredientes.get(ingrediente_id, '?') for ingrediente_id in faltan)


def reporte_margen_productos_view(request):
    """
    Margen de ganancia POR PRODUCTO, en vivo — una fila por producto con su costo de
    receta, el margen de produccion, el costo que se toma para el margen, el margen de
    ganancia, el precio sugerido, el precio real de venta y la ganancia ($ y %).

    A diferencia de reporte_margen_ganancia_view (historico, venta por venta, con el
    costo congelado al cobrar), este reporte NO mira ventas: se recalcula con los
    costos de HOY, asi que si cambia el costo de un ingrediente, de una subreceta o de
    la receta, la fila cambia sola.

      costo_receta       = costo de la receta / subreceta / ingrediente anclado al
                           producto, SIN margen de produccion.
      margen_produccion  = rendimiento_receta_pct de VGConfiguracionCosteo (compensa
                           mermas). Aplica a TODOS los productos de este reporte, tambien
                           a los vinculados directamente a una subreceta — a diferencia de
                           _compute_product_unit_cost (inventario/costo congelado al cobrar),
                           que a esos no les suma el margen. Subir o bajar el margen mueve
                           el costo_a_tomar de toda la tabla.
      costo_a_tomar      = costo_receta x (1 + margen_produccion/100).
      margen_ganancia    = el propio del producto si lo definio, si no el defecto global.
      precio_sugerido    = costo_a_tomar x (1 + margen_ganancia/100).
      precio_real        = VGProducto.precio_venta (por kg si es venta_por_peso).
      ganancia           = precio_real - costo_a_tomar;  ganancia_pct = ganancia / costo_a_tomar.
    """
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    config = VGConfiguracionCosteo.obtener_config()
    # Costo "puro" de receta (sin margen de produccion); el margen se suma aparte, abajo.
    config_sin_rendimiento = SimpleNamespace(rendimiento_receta_pct=Decimal('0'))
    margen_produccion = config.rendimiento_receta_pct or Decimal('0')
    ingredient_costs = {
        row['id']: _costo_unitario_efectivo(row['costo_unitario'], row['precio_compra'], row['peso_real'])
        for row in VGIngrediente.objects.values('id', 'costo_unitario', 'precio_compra', 'peso_real')
    }
    preparation_cost_map = _load_preparation_cost_map()
    components_by_preparation, _rendimientos = _load_preparation_structure()
    nombres_ingredientes = dict(VGIngrediente.objects.values_list('id', 'nombre'))

    # Solo productos vendibles: la categoria 'Recetas' agrupa las recetas maestras (que otros productos
    # enlazan), no platos a la venta — igual que la lista de Productos (admin_products_view).
    productos = (
        VGProducto.objects
        .exclude(categoria__nombre__iexact='Recetas')
        .select_related('categoria', 'receta_vinculada', 'subreceta_vinculada')
        .prefetch_related('receta', 'receta_vinculada__receta', 'subreceta_vinculada__componentes')
        .order_by('categoria__nombre', 'nombre')
    )

    cien = Decimal('100')
    filas = []
    for producto in productos:
        tiene_receta = bool(_product_recipe_components(producto))
        costo_receta = _compute_product_unit_cost(producto, ingredient_costs, preparation_cost_map, config_sin_rendimiento)
        costo_a_tomar = costo_receta * (Decimal('1') + margen_produccion / cien)
        margen_ganancia = _resolver_margen_ganancia_producto(producto, config)
        precio_sugerido = (costo_a_tomar * (Decimal('1') + margen_ganancia / cien)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        precio_real = producto.precio_venta
        ganancia = precio_real - costo_a_tomar
        ganancia_pct = (ganancia / costo_a_tomar * cien) if costo_a_tomar > 0 else None

        filas.append({
            'producto_id': producto.id,
            'nombre': producto.nombre,
            'categoria_id': producto.categoria_id,
            'categoria': producto.categoria.nombre if producto.categoria_id else 'Sin categoría',
            'disponible': producto.disponible,
            'venta_por_peso': producto.venta_por_peso,
            'tiene_receta': tiene_receta,
            'ingredientes_sin_costo': _ingredientes_sin_costo_de_producto(
                producto, ingredient_costs, components_by_preparation, nombres_ingredientes,
            ),
            'costo_receta': str(costo_receta.quantize(Decimal('0.0001'))),
            'margen_produccion_pct': str(margen_produccion),
            'costo_a_tomar': str(costo_a_tomar.quantize(Decimal('0.0001'))),
            'margen_ganancia_pct': str(margen_ganancia),
            'margen_ganancia_propio': producto.margen_ganancia_pct is not None,
            'precio_sugerido': str(precio_sugerido),
            'precio_real': str(precio_real),
            'ganancia': str(ganancia.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
            'ganancia_pct': str(ganancia_pct.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)) if ganancia_pct is not None else None,
        })

    return _auth_response({
        'ok': True,
        'config': {
            'rendimiento_receta_pct': str(config.rendimiento_receta_pct),
            'margen_ganancia_defecto_pct': str(config.margen_ganancia_defecto_pct),
        },
        'productos': filas,
    })


def adicionales_disponibles_view(request):
    """Catálogo de subrecetas marcadas como adicional, con su precio de venta ya calculado, para que el mesero las ofrezca en cualquier plato."""
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    preparation_cost_map = _load_preparation_cost_map()
    adicionales = []
    for preparation in VGPreparacion.objects.filter(es_adicional=True).order_by('nombre'):
        costo_total = preparation_cost_map.get(preparation.id, {'costo_total': Decimal('0')})['costo_total']
        adicionales.append({
            'id': preparation.id,
            'nombre': preparation.nombre,
            'unidad': preparation.rendimiento_unidad,
            'precio': str(_compute_addon_sale_price(costo_total, preparation.margen_ganancia)),
        })

    return _auth_response({'ok': True, 'adicionales': adicionales})


def _resolve_opciones_linea(
    product, grupos, opciones_seleccionadas, dynamic_products_map, *, cantidad, peso_gramos, opciones_anteriores,
):
    """
    Valida las opciones elegidas para una línea de pedido de `product` contra
    sus VGGrupoOpcionProducto (grupos propios de ESE producto) — distinto de los
    adicionales globales (es_adicional=True). Cada grupo es de uno de dos tipos
    (ver VGGrupoOpcionProducto.categoria_opciones):

    - Curado: la selección trae preparacion_id, validado contra las VGOpcionProducto
      del grupo (ej. "Acompañante" con Arepas/Casabe). Revisa obligatorio/seleccion_multiple
      igual que siempre.
    - Dinámico (categoria_opciones definida, ej. Guarniciones): la selección trae
      producto_id, validado contra `dynamic_products_map` (VGProducto disponibles,
      ya filtrados por _parse_order_payload), la categoría y la tabla de porciones,
      si está configurada. Las opciones previas fuera de la tabla pueden conservarse
      al editar sus pedidos. Se respeta el máximo de opciones para el peso de la porción.

    Devuelve (opciones_resueltas, error_message); cada fila resuelta es
    {'grupo_nombre': str, 'opcion': VGOpcionProducto} (curado) o
    {'grupo_nombre': str, 'producto': VGProducto} (dinámico).
    """
    grupos_by_id = {grupo.id: grupo for grupo in grupos}
    opciones_validas_por_grupo = {
        grupo.id: {opcion.preparacion_id: opcion for opcion in grupo.opciones.all()}
        for grupo in grupos if grupo.categoria_opciones_id is None
    }
    productos_configurados_por_grupo = {
        grupo.id: grupo.ids_productos_configurados()
        for grupo in grupos if grupo.categoria_opciones_id is not None
    }

    seleccion_por_grupo = {}
    for seleccion in opciones_seleccionadas:
        grupo_id = seleccion['grupo_id']
        grupo = grupos_by_id.get(grupo_id)
        if grupo is None:
            return None, f'"{product.nombre}" no tiene ese grupo de opciones.'

        if grupo.categoria_opciones_id is not None:
            producto_id = seleccion.get('producto_id')
            elegido = dynamic_products_map.get(producto_id) if producto_id else None
            if elegido is None or elegido.categoria_id != grupo.categoria_opciones_id:
                return None, f'Esa opción ya no está disponible en "{grupo.nombre}" para "{product.nombre}".'
            configurados = productos_configurados_por_grupo[grupo_id]
            if configurados and producto_id not in configurados:
                clave = (product.id, grupo.nombre, producto_id)
                if opciones_anteriores[clave] < cantidad:
                    return None, f'"{elegido.nombre}" no está configurado en "{grupo.nombre}" para "{product.nombre}".'
                opciones_anteriores[clave] -= cantidad
            seleccion_por_grupo.setdefault(grupo_id, []).append(elegido)
        else:
            opciones_del_grupo = opciones_validas_por_grupo.get(grupo_id, {})
            preparacion_id = seleccion.get('preparacion_id')
            if preparacion_id not in opciones_del_grupo:
                return None, f'Esa opción no pertenece al grupo indicado para "{product.nombre}".'
            seleccion_por_grupo.setdefault(grupo_id, []).append(opciones_del_grupo[preparacion_id])

    resueltas = []
    for grupo in grupos:
        elegidas = seleccion_por_grupo.get(grupo.id, [])

        if grupo.categoria_opciones_id is not None:
            maximo = grupo.limite_selecciones(peso_gramos)
            if maximo and len(elegidas) > maximo:
                return None, (
                    f'Solo puedes elegir hasta {maximo} opciones '
                    f'de "{grupo.nombre}" para "{product.nombre}".'
                )
            for producto_elegido in elegidas:
                resueltas.append({'grupo_nombre': grupo.nombre, 'grupo': grupo, 'producto': producto_elegido})
            continue

        if grupo.obligatorio and not elegidas:
            return None, f'Debes elegir una opción de "{grupo.nombre}" para "{product.nombre}".'
        if not grupo.seleccion_multiple and len(elegidas) > 1:
            return None, f'Solo puedes elegir una opción de "{grupo.nombre}" para "{product.nombre}".'
        for opcion in elegidas:
            resueltas.append({'grupo_nombre': grupo.nombre, 'grupo': grupo, 'opcion': opcion})

    return resueltas, None


def _parse_order_payload(data, *, pedido_actual=None):
    """Valida cabecera + items de un pedido. Compartido entre alta y edición."""
    items = data.get('items', [])
    if not isinstance(items, list) or len(items) == 0:
        return None, 'Debes enviar al menos un item en el pedido.'

    tipo_pedido = str(data.get('tipo_pedido', 'local')).strip().lower()
    tipo_keys = {tipo for tipo, _ in VGPedido.TIPOS}
    if tipo_pedido not in tipo_keys:
        return None, 'Tipo de pedido invalido.'

    mesa = None
    mesa_id = data.get('mesa_id')
    if mesa_id not in [None, '']:
        try:
            mesa = VGMesa.objects.get(pk=int(mesa_id))
        except (ValueError, TypeError, VGMesa.DoesNotExist):
            return None, 'La mesa seleccionada no existe.'

    try:
        impuesto = Decimal(str(data.get('impuesto', '0') or '0'))
        descuento = Decimal(str(data.get('descuento', '0') or '0'))
        propina = Decimal(str(data.get('propina', '0') or '0'))
    except InvalidOperation:
        return None, 'Hay montos invalidos en impuesto, descuento o propina.'

    parsed_lines = []
    product_ids = []
    preparacion_ids = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            return None, f'El item #{index} tiene formato invalido.'

        raw_product_id = item.get('product_id')
        try:
            product_id = int(raw_product_id)
        except (TypeError, ValueError):
            return None, f'El item #{index} no tiene producto valido.'

        raw_quantity = item.get('cantidad', 1)
        try:
            quantity = int(raw_quantity)
        except (TypeError, ValueError):
            return None, f'La cantidad del item #{index} es invalida.'

        if quantity <= 0:
            return None, f'La cantidad del item #{index} debe ser mayor a cero.'

        peso_gramos = None
        raw_peso_gramos = item.get('peso_gramos')
        if raw_peso_gramos not in [None, '']:
            try:
                peso_gramos = Decimal(str(raw_peso_gramos))
            except InvalidOperation:
                return None, f'El peso del item #{index} es invalido.'
            if peso_gramos <= 0:
                return None, f'El peso del item #{index} debe ser mayor a cero.'

        grupo_armado = None
        raw_grupo_armado = item.get('grupo_armado')
        if raw_grupo_armado not in [None, '']:
            try:
                grupo_armado = int(raw_grupo_armado)
            except (TypeError, ValueError):
                return None, f'El grupo del item #{index} es invalido.'
            if grupo_armado <= 0:
                return None, f'El grupo del item #{index} debe ser mayor a cero.'

        notes = str(item.get('notas', '') or '').strip()

        raw_addons = item.get('adicionales') or []
        if not isinstance(raw_addons, list):
            return None, f'Los adicionales del item #{index} tienen formato invalido.'

        parsed_addons = []
        for addon_index, addon in enumerate(raw_addons, start=1):
            if not isinstance(addon, dict):
                return None, f'Un adicional del item #{index} tiene formato invalido.'
            try:
                addon_preparacion_id = int(addon.get('preparacion_id'))
            except (TypeError, ValueError):
                return None, f'El adicional #{addon_index} del item #{index} no tiene subreceta valida.'
            try:
                addon_quantity = int(addon.get('cantidad', 1))
            except (TypeError, ValueError):
                return None, f'La cantidad del adicional #{addon_index} del item #{index} es invalida.'
            if addon_quantity <= 0:
                return None, f'La cantidad del adicional #{addon_index} del item #{index} debe ser mayor a cero.'
            parsed_addons.append({'preparacion_id': addon_preparacion_id, 'cantidad': addon_quantity})
            preparacion_ids.append(addon_preparacion_id)

        raw_opciones = item.get('opciones') or []
        if not isinstance(raw_opciones, list):
            return None, f'Las opciones del item #{index} tienen formato invalido.'
        parsed_opciones = []
        for opcion_index, opcion in enumerate(raw_opciones, start=1):
            if not isinstance(opcion, dict):
                return None, f'Una opción del item #{index} tiene formato invalido.'
            try:
                opcion_grupo_id = int(opcion.get('grupo_id'))
            except (TypeError, ValueError):
                return None, f'Una opción del item #{index} no es valida.'
            # Una opción curada trae preparacion_id (subreceta fija del grupo); una opción de
            # un grupo dinámico (categoria_opciones) trae producto_id (elegido entre lo
            # disponible de esa categoría en ese momento) — exactamente uno de los dos.
            opcion_preparacion_id = opcion.get('preparacion_id')
            opcion_producto_id = opcion.get('producto_id')
            try:
                opcion_preparacion_id = int(opcion_preparacion_id) if opcion_preparacion_id not in [None, ''] else None
                opcion_producto_id = int(opcion_producto_id) if opcion_producto_id not in [None, ''] else None
            except (TypeError, ValueError):
                return None, f'Una opción del item #{index} no es valida.'
            if (opcion_preparacion_id is None) == (opcion_producto_id is None):
                return None, f'Una opción del item #{index} no es valida.'
            parsed_opciones.append({
                'grupo_id': opcion_grupo_id,
                'preparacion_id': opcion_preparacion_id,
                'producto_id': opcion_producto_id,
            })
            if opcion_producto_id is not None:
                product_ids.append(opcion_producto_id)

        parsed_lines.append({
            'product_id': product_id,
            'cantidad': quantity,
            'peso_gramos': peso_gramos,
            'grupo_armado': grupo_armado,
            'notas': notes,
            'adicionales': parsed_addons,
            'opciones': parsed_opciones,
        })
        product_ids.append(product_id)

    products_map = {
        product.id: product
        # select_related('categoria'): pedido_create_view/pedido_update_view necesitan
        # producto.categoria.no_requiere_cocina para decidir si el pedido salta cocina.
        for product in VGProducto.objects.filter(id__in=product_ids, disponible=True)
        .select_related('categoria')
        .prefetch_related('receta', 'receta_vinculada__receta', 'subreceta_vinculada__componentes')
    }
    preparaciones_map = {
        preparacion.id: preparacion
        for preparacion in VGPreparacion.objects.filter(id__in=preparacion_ids, es_adicional=True)
    }

    validar_venta = _validador_venta_productos()
    grupos_opciones_by_producto = {}
    opciones_anteriores = Counter()
    if pedido_actual is not None:
        opciones_guardadas = VGDetallePedidoOpcion.objects.filter(
            detalle_pedido__pedido=pedido_actual, producto_id__isnull=False,
        ).values_list('detalle_pedido__producto_id', 'grupo_nombre', 'producto_id', 'detalle_pedido__cantidad')
        # El nombre guardado sigue identificando el grupo después de editar la tabla.
        for plato_id, grupo_nombre, producto_id, cantidad in opciones_guardadas:
            opciones_anteriores[plato_id, grupo_nombre, producto_id] += cantidad
    for index, line in enumerate(parsed_lines, start=1):
        if line['product_id'] not in products_map:
            return None, f'El producto del item #{index} no existe o no esta disponible.'
        product = products_map[line['product_id']]
        motivo = validar_venta(product)
        if motivo:
            return None, f'No se puede comandar "{product.nombre}": {motivo.lower()}.'
        if product.venta_por_peso and not line['peso_gramos']:
            return None, f'Debes indicar el peso (gramos) del item #{index}, "{product.nombre}" se vende por peso.'
        if not product.venta_por_peso:
            line['peso_gramos'] = None
        for addon in line['adicionales']:
            if addon['preparacion_id'] not in preparaciones_map:
                return None, f'Un adicional del item #{index} no existe o ya no esta disponible como adicional.'

        if product.id not in grupos_opciones_by_producto:
            grupos_opciones_by_producto[product.id] = list(
                VGGrupoOpcionProducto.objects.filter(producto=product).prefetch_related(
                    'opciones__preparacion', 'raciones_por_tamano',
                )
            )
        grupos = grupos_opciones_by_producto[product.id]
        opciones_resueltas, error = _resolve_opciones_linea(
            product, grupos, line['opciones'], products_map,
            cantidad=line['cantidad'], peso_gramos=line['peso_gramos'], opciones_anteriores=opciones_anteriores,
        )
        if error:
            return None, f'Item #{index}: {error}'
        line['opciones_resueltas'] = opciones_resueltas

    return {
        'parsed_lines': parsed_lines,
        'products_map': products_map,
        'preparaciones_map': preparaciones_map,
        'tipo_pedido': tipo_pedido,
        'mesa': mesa,
        'impuesto': impuesto,
        'descuento': descuento,
        'propina': propina,
    }, None


def _build_order_lines(parsed_lines, products_map, preparaciones_map):
    """
    Aplica promociones activas y calcula el precio de cada adicional (server-side, nunca
    confiando en lo que mande el cliente) para armar las lineas listas para guardar.
    Devuelve (lineas, subtotal).
    """
    active_promotions = _active_promotions_by_product(list(products_map.keys()))
    preparation_cost_map = _load_preparation_cost_map()
    subtotal = Decimal('0')
    built_lines = []
    for line in parsed_lines:
        product = products_map[line['product_id']]
        promotion = active_promotions.get(product.id)
        # Cada importe se redondea a centavos AQUI, uno por uno, igual que lo muestran la cuenta del cliente
        # y la nota de entrega (VGDetallePedido.subtotal, VGLineaVentaBase.calcular_montos): si se sumara sin
        # redondear y se redondeara solo el total, un producto por peso (350 g a $6.50/kg = 2.275) hacia que
        # el pedido diera un centavo menos que la cuenta que se le entrego al cliente.
        unit_price = _compute_discounted_price(product.precio_venta, promotion) if promotion else product.precio_venta
        unit_price = unit_price.quantize(Decimal('0.01'))  # = lo que se guarda en precio_unitario (2 decimales)
        peso_factor = (line['peso_gramos'] / Decimal('1000')) if product.venta_por_peso and line['peso_gramos'] else Decimal('1')
        line_subtotal = (unit_price * peso_factor * line['cantidad']).quantize(Decimal('0.01'))

        built_addons = []
        for addon in line['adicionales']:
            preparation = preparaciones_map[addon['preparacion_id']]
            costo_total = preparation_cost_map.get(preparation.id, {'costo_total': Decimal('0')})['costo_total']
            addon_price = _compute_addon_sale_price(costo_total, preparation.margen_ganancia)
            line_subtotal += addon_price * addon['cantidad']
            built_addons.append({
                'preparacion': preparation,
                'cantidad': addon['cantidad'],
                'precio_unitario': addon_price,
            })

        built_opciones = []
        for resuelta in line.get('opciones_resueltas', []):
            if 'producto' in resuelta:
                # Acompañante de un grupo dinámico (categoria_opciones, ej. Guarniciones):
                # viene incluido en el precio del corte, sin cargo adicional — ver acuerdo
                # con el usuario ("puedes acompañar tus cortes con 2 de las siguientes
                # opciones", sin mencionar recargo.
                built_opciones.append({
                    'grupo_nombre': resuelta['grupo_nombre'],
                    'grupo': resuelta['grupo'],
                    'producto': resuelta['producto'],
                    'preparacion': None,
                    'precio_unitario': Decimal('0.00'),
                })
                continue
            opcion = resuelta['opcion']
            precio_opcion_total = (opcion.precio_adicional * peso_factor * line['cantidad']).quantize(Decimal('0.01'))
            line_subtotal += precio_opcion_total
            built_opciones.append({
                'grupo_nombre': resuelta['grupo_nombre'],
                'grupo': resuelta['grupo'],
                'preparacion': opcion.preparacion,
                'producto': None,
                'precio_unitario': precio_opcion_total,
            })

        subtotal += line_subtotal
        built_lines.append({
            'producto': product,
            'cantidad': line['cantidad'],
            'precio_unitario': unit_price,
            'peso_gramos': line['peso_gramos'],
            'grupo_armado': line['grupo_armado'],
            'notas': line['notas'],
            'adicionales': built_addons,
            'opciones': built_opciones,
        })
    return built_lines, subtotal


def _serialize_detalle_adicionales(detalle):
    return [
        {
            'id': adicional.id,
            'preparacion_id': adicional.preparacion_id,
            'nombre': adicional.preparacion.nombre,
            'cantidad': adicional.cantidad,
            'precio_unitario': str(adicional.precio_unitario),
            'subtotal': str(adicional.subtotal),
        }
        for adicional in detalle.adicionales.all()
    ]


def _serialize_detalle_opciones(detalle):
    return [
        {
            'id': opcion.id,
            'grupo_nombre': opcion.grupo_nombre,
            'preparacion_id': opcion.preparacion_id,
            'producto_id': opcion.producto_id,
            'nombre': opcion.nombre,
            'precio_unitario': str(opcion.precio_unitario),
            'subtotal': str(opcion.subtotal),
        }
        for opcion in detalle.opciones.all()
    ]


def _serialize_order_items(pedido):
    return [
        {
            'id': detalle.id,
            'product_id': detalle.producto_id,
            'producto_nombre': detalle.producto.nombre,
            'cantidad': detalle.cantidad,
            'precio_unitario': str(detalle.precio_unitario),
            'peso_gramos': str(detalle.peso_gramos) if detalle.peso_gramos is not None else None,
            'grupo_armado': detalle.grupo_armado,
            'venta_por_peso': detalle.producto.venta_por_peso,
            'subtotal': str(detalle.subtotal),
            'notas': detalle.notas,
            'estado': detalle.estado,
            'adicionales': _serialize_detalle_adicionales(detalle),
            'opciones': _serialize_detalle_opciones(detalle),
        }
        for detalle in pedido.detalles.all()
    ]


def _serialize_order_detail(pedido):
    return {
        'id': pedido.id,
        'estado': pedido.estado,
        'tipo_pedido': pedido.tipo_pedido,
        'mesa_id': pedido.mesa_id,
        'mesa': pedido.mesa.numero if pedido.mesa else None,
        'cliente_nombre': pedido.cliente.nombre if pedido.cliente else '',
        'cliente_cedula': pedido.cliente.numero_documento if pedido.cliente else '',
        'cliente_telefono': pedido.cliente.telefono if pedido.cliente else '',
        'notas': pedido.notas,
        'impuesto': str(pedido.impuesto),
        'descuento': str(pedido.descuento),
        'propina': str(pedido.propina),
        'cargo_delivery': str(pedido.cargo_delivery),
        'zona_delivery_id': pedido.zona_delivery_id,
        'zona_delivery_nombre': pedido.zona_delivery_nombre,
        'tarifa_delivery': str(pedido.tarifa_delivery) if pedido.tarifa_delivery is not None else None,
        'cargo_servicios': str(pedido.cargo_servicios),
        'servicios': serializar_lineas(pedido),
        'subtotal': str(pedido.subtotal),
        'total': str(pedido.total),
        'items': _serialize_order_items(pedido),
    }


def _resolve_or_create_cliente(nombre, cedula, telefono):
    """
    Resuelve el cliente por cédula cuando se da (identificador confiable para
    historial de movimientos y futuros sorteos): si ya existe un VGCliente con
    esa cédula SE REUTILIZA — nunca se crea otro — y si el nombre (o el
    teléfono) que llega ahora es distinto al guardado, se ACTUALIZA el
    registro existente (el mesero corrigió o completó el nombre; antes esto
    chocaba y obligaba a cambiar una letra para poder registrar la ronda).
    Un dato vacío nunca borra uno ya guardado. Sin cédula, se reutiliza el
    cliente de ese mismo nombre (sin distinguir mayúsculas) o se crea uno; ya
    no puede fallar si hay varios con el mismo nombre (se toma el más
    antiguo), que es lo que tumbaba el registro con `get_or_create(nombre=...)`
    (MultipleObjectsReturned).
    """
    nombre = nombre.strip()
    cedula = cedula.strip()
    telefono = telefono.strip()
    if cedula:
        cliente, creado = VGCliente.objects.get_or_create(
            tipo_documento='V',
            numero_documento=cedula,
            defaults={'nombre': nombre, 'telefono': telefono},
        )
        if not creado:
            cambios = []
            if nombre and cliente.nombre != nombre:
                cliente.nombre = nombre
                cambios.append('nombre')
            if telefono and cliente.telefono != telefono:
                cliente.telefono = telefono
                cambios.append('telefono')
            if cambios:
                cliente.save(update_fields=cambios)
        return cliente
    cliente = VGCliente.objects.filter(nombre__iexact=nombre).order_by('id').first()
    if cliente is None:
        cliente = VGCliente.objects.create(nombre=nombre, telefono=telefono)
    return cliente


def _pedidos_visibles_para(usuario, pedidos):
    if _is_mesero_user(usuario):
        return pedidos.filter(Q(usuario=usuario) | ~Q(tipo_pedido__in=('llevar', 'delivery')))
    return pedidos


@csrf_exempt
def pedido_create_view(request):
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not request.user.is_authenticated:
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion para registrar pedidos.'}, status=401)

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    return crear_pedido_desde_datos(request, data)


def crear_pedido_desde_datos(request, data, *, notificar_al_confirmar=False):
    parsed, error = _parse_order_payload(data)
    if error:
        return _auth_response({'ok': False, 'message': error}, status=400)

    # Cajera/admin/contador nunca quedan bloqueados por esta regla: son justo
    # quienes entran a la mesa de un mesero desbordado (ver mesas_atendidas_view)
    # para registrarle una ronda cuando pide ayuda. Y sus propios pedidos de
    # ayuda tampoco cuentan como "mesa ocupada" para el mesero dueño — ver
    # _otro_mesero_en_mesa.
    if parsed['mesa'] is not None and not (_is_cajera_user(request.user) or _is_admin_user(request.user)):
        otro_mesero_pedido = _otro_mesero_en_mesa(parsed['mesa'], request.user)
        if otro_mesero_pedido:
            mesero_nombre = otro_mesero_pedido.usuario.get_full_name() or otro_mesero_pedido.usuario.username
            return _auth_response({
                'ok': False,
                'message': f'La Mesa {parsed["mesa"].numero} ya la está atendiendo {mesero_nombre}.',
            }, status=409)

    cliente_nombre = str(data.get('cliente_nombre', '') or '').strip()
    if not cliente_nombre:
        return _auth_response({'ok': False, 'message': 'El nombre del cliente es obligatorio.'}, status=400)
    cliente_cedula = str(data.get('cliente_cedula', '') or '').strip()
    cliente_telefono = str(data.get('cliente_telefono', '') or '').strip()
    # Ancla esta ronda al pedido original del mismo delivery/para-llevar (ver
    # DeliveryPage "Agregar ronda"), en vez de agrupar por cliente (nombre/cédula
    # pueden repetirse entre clientes distintos). Si el pedido enviado como ancla
    # ya era a su vez una ronda, se apunta directo a SU ancla para no encadenar
    # rondas de rondas.
    grupo_pedido = None
    grupo_pedido_id_raw = data.get('grupo_pedido_id')
    if grupo_pedido_id_raw not in (None, ''):
        try:
            pedido_ancla = _pedidos_visibles_para(request.user, VGPedido.objects).get(
                pk=int(grupo_pedido_id_raw),
            )
        except (TypeError, ValueError, VGPedido.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'El pedido original de esta ronda ya no existe.'}, status=400)
        grupo_pedido = pedido_ancla.grupo_pedido or pedido_ancla

    if grupo_pedido is not None and (parsed['tipo_pedido'] == 'local' or grupo_pedido.tipo_pedido == 'local'):
        return _auth_response({'ok': False, 'message': 'Para agregar productos de salón, abre el pedido existente.'}, status=400)

    # Pedido de reemplazo de un canje (ver VGNotaCredito.TIPOS_RESOLUCION en
    # devoluciones_views.py): la cajera lo arma acá como un pedido normal en
    # vez de que el sistema adivine qué plato nuevo quiere el cliente. Nunca
    # ocupa mesa (el original ya se devolvió) y pedidos_cobro_view/
    # pedidos_delivery_view lo excluyen de la lista de cobro porque ya está
    # pagado con el dinero del documento que esta NC anuló.
    nota_credito = None
    nota_credito_id_raw = data.get('nota_credito_id')
    if nota_credito_id_raw not in (None, ''):
        try:
            nota_credito = VGNotaCredito.objects.get(pk=int(nota_credito_id_raw))
        except (TypeError, ValueError, VGNotaCredito.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'La nota de crédito de este canje ya no existe.'}, status=400)
        if nota_credito.tipo_resolucion not in ('canje', 'canje_item'):
            return _auth_response({'ok': False, 'message': 'Esta nota de crédito no admite un pedido de reemplazo.'}, status=400)
        if VGPedido.objects.filter(nota_credito_origen_id=nota_credito.id).exists():
            return _auth_response({'ok': False, 'message': 'Este canje ya tiene un pedido de reemplazo armado.'}, status=409)

    notas = str(data.get('notas', '') or '').strip()

    # Cargo de delivery (ver delivery.py): solo el pedido delivery original lo cobra; una ronda agregada
    # a un delivery o un pedido de canje no lo repiten.
    try:
        cargo = resolver_cargo_delivery(
            data, parsed['tipo_pedido'], request.user, es_ronda=grupo_pedido is not None or nota_credito is not None,
        )
    except CargoDeliveryInvalido as error:
        return _auth_response({'ok': False, 'message': str(error)}, status=400)

    # Servicios adicionales (ver servicios_adicionales.py): cualquier rol puede agregar uno o varios, y el mismo más de una vez.
    try:
        servicios = resolver_servicios(data.get('servicios'))
    except ServiciosInvalidos as error:
        return _auth_response({'ok': False, 'message': str(error)}, status=400)

    with transaction.atomic():
        cliente = _resolve_or_create_cliente(cliente_nombre, cliente_cedula, cliente_telefono)
        built_lines, subtotal = _build_order_lines(parsed['parsed_lines'], parsed['products_map'], parsed['preparaciones_map'])
        # Si TODOS los productos del pedido son de categorías "no_requiere_cocina" (ej.
        # empacados para llevar), el pedido nace 'entregado': nunca pasa por el panel de
        # cocina (kitchen_orders_view solo lista pendiente/en_preparacion/listo) ni imprime
        # comanda (imprimir_comandas_pedido solo se dispara al pasar a en_preparacion), y
        # aparece de inmediato en Cobro (BILLABLE_ORDER_STATES). Si se mezcla con un plato
        # normal, todo el pedido sigue el flujo de cocina de siempre.
        requiere_cocina = any(not line['producto'].categoria.no_requiere_cocina for line in built_lines)
        estado_inicial = 'pendiente' if requiere_cocina else 'entregado'

        pedido = VGPedido.objects.create(
            mesa=parsed['mesa'] if nota_credito is None else None,
            usuario=request.user,
            cliente=cliente,
            grupo_pedido=grupo_pedido,
            nota_credito_origen=nota_credito,
            tipo_pedido=parsed['tipo_pedido'],
            estado=estado_inicial,
            notas=notas,
            impuesto=parsed['impuesto'],
            descuento=parsed['descuento'],
            propina=parsed['propina'],
            cargo_delivery=cargo['cargo_delivery'],
            zona_delivery=cargo['zona_delivery'],
            zona_delivery_nombre=cargo['zona_delivery_nombre'],
            tarifa_delivery=cargo['tarifa_delivery'],
            creado_por=request.user,
            actualizado_por=request.user,
        )

        _guardar_detalles_pedido(pedido, built_lines, estado_inicial)

        aplicar_servicios(pedido, servicios)
        total = subtotal + parsed['impuesto'] + parsed['propina'] - parsed['descuento'] + cargo['cargo_delivery'] + pedido.cargo_servicios
        pedido.subtotal = subtotal.quantize(Decimal('0.01'))
        pedido.total = total.quantize(Decimal('0.01'))
        pedido.actualizado_por = request.user
        pedido.save(update_fields=['subtotal', 'total', 'cargo_servicios', 'actualizado_por'])

        if nota_credito is not None:
            nota_credito.pedido_nuevo = pedido
            nota_credito.save(update_fields=['pedido_nuevo'])

    if notificar_al_confirmar:
        transaction.on_commit(lambda: _notify_cocina_event('NUEVA_COMANDAS', pedido, request.user), robust=True)
    else:
        _notify_cocina_event('NUEVA_COMANDAS', pedido, request.user)

    return _auth_response(
        {
            'ok': True,
            'message': 'Pedido registrado correctamente.',
            'pedido': _respuesta_pedido_creado(pedido, len(parsed['parsed_lines'])),
        },
        status=201,
    )


def _guardar_detalles_pedido(pedido, built_lines, estado_inicial, *, envio=None, grupos=None):
    grupos = grupos or {}
    detalles = []
    for line in built_lines:
        detalle = VGDetallePedido.objects.create(
            pedido=pedido,
            envio=envio,
            producto=line['producto'],
            cantidad=line['cantidad'],
            precio_unitario=line['precio_unitario'],
            peso_gramos=line['peso_gramos'],
            grupo_armado=grupos.get(line['grupo_armado'], line['grupo_armado']),
            estado=estado_inicial,
            notas=line['notas'],
        )
        detalles.append(detalle)
        for addon in line['adicionales']:
            VGDetallePedidoAdicional.objects.create(
                detalle_pedido=detalle,
                preparacion=addon['preparacion'],
                cantidad=addon['cantidad'],
                precio_unitario=addon['precio_unitario'],
            )
        for opcion in line['opciones']:
            VGDetallePedidoOpcion.objects.create(
                detalle_pedido=detalle,
                grupo_nombre=opcion['grupo_nombre'],
                grupo=opcion['grupo'],
                preparacion=opcion['preparacion'],
                producto=opcion['producto'],
                precio_unitario=opcion['precio_unitario'],
            )
    return detalles


def _respuesta_pedido_creado(pedido, cantidad_items):
    return {
        'id': pedido.id,
        'estado': pedido.estado,
        'tipo_pedido': pedido.tipo_pedido,
        'subtotal': str(pedido.subtotal),
        'cargo_delivery': str(pedido.cargo_delivery),
        'cargo_servicios': str(pedido.cargo_servicios),
        'total': str(pedido.total),
        'items': cantidad_items,
    }


@csrf_exempt
def pedido_agregar_productos_view(request, pedido_id):
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Método no permitido.'}, status=405)
    if not request.user.is_authenticated:
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesión.'}, status=401)
    try:
        data = json.loads(request.body)
        solicitud = UUID(str(data['solicitud_ronda']))
    except (ValueError, KeyError, TypeError):
        return _auth_response({'ok': False, 'message': 'El envío no tiene un identificador válido.'}, status=400)

    with transaction.atomic():
        pedido = VGPedido.objects.select_for_update().filter(pk=pedido_id, tipo_pedido='local').first()
        if pedido is None:
            return _auth_response({'ok': False, 'message': 'El pedido de salón no existe.'}, status=404)
        if pedido.usuario_id != request.user.id and not (_is_cajera_user(request.user) or _is_admin_user(request.user)):
            return _auth_response({'ok': False, 'message': 'No tienes permiso para agregar a este pedido.'}, status=403)
        if pedido.envios_adicionales.filter(solicitud=solicitud).exists():
            return _auth_response({'ok': True, 'ya_registrada': True, 'pedido': _respuesta_pedido_creado(pedido, 0)})
        if (
            pedido.estado not in MESA_ABIERTA_ORDER_STATES or pedido.mesa_id is None
            or str(pedido.mesa_id) != str(data.get('mesa_id')) or pedido.nota_credito_origen_id
        ):
            return _auth_response({'ok': False, 'message': 'El pedido se cerró o cambió de mesa. Vuelve a Mesas atendidas.'}, status=409)

        parsed, error = _parse_order_payload({**data, 'tipo_pedido': 'local'})
        if error:
            return _auth_response({'ok': False, 'message': error}, status=400)
        try:
            servicios = resolver_servicios(data.get('servicios'))
        except ServiciosInvalidos as error:
            return _auth_response({'ok': False, 'message': str(error)}, status=400)

        lineas, _ = _build_order_lines(parsed['parsed_lines'], parsed['products_map'], parsed['preparaciones_map'])
        grupos = _grupos_para_agregar_al_pedido(pedido, [linea['grupo_armado'] for linea in lineas])
        if grupos and max(grupos.values()) > 32767:
            return _auth_response({'ok': False, 'message': 'Este pedido alcanzó el límite de platos armados.'}, status=400)
        envio = VGEnvioPedido.objects.create(
            pedido=pedido, solicitud=solicitud, notas=str(data.get('notas', '') or '').strip(),
            creado_por=request.user, actualizado_por=request.user,
        )
        requiere_cocina = any(not linea['producto'].categoria.no_requiere_cocina for linea in lineas)
        imprimir = pedido.estado != 'pendiente' and requiere_cocina
        estado_lineas = 'en_preparacion' if imprimir else 'pendiente' if requiere_cocina else 'entregado'
        detalles = _guardar_detalles_pedido(pedido, lineas, estado_lineas, envio=envio, grupos=grupos)
        for servicio in servicios:
            VGPedidoServicio.objects.create(
                pedido=pedido, servicio=servicio['servicio'], nombre=servicio['nombre'],
                cantidad=servicio['cantidad'], precio_unitario=servicio['precio_unitario'],
            )
        if servicios:
            pedido.cargo_servicios += sum((servicio['subtotal'] for servicio in servicios), Decimal('0'))
            pedido.save(update_fields=['cargo_servicios'])
        if imprimir:
            pedido.estado = 'en_preparacion'
            pedido.fecha_inicio_preparacion = timezone.now()
            pedido.save(update_fields=['estado', 'fecha_inicio_preparacion'])
        _recalcular_totales_pedido(pedido, request.user)

    impresion = None
    if imprimir:
        comanda = copy(pedido)
        comanda.notas = envio.notas
        comanda.es_ronda_comanda = True
        impresion = _notify_cocina_event('PEDIDO_ACTUALIZADO', comanda, request.user, detalles=detalles)
    return _auth_response({
        'ok': True, 'pedido': _respuesta_pedido_creado(pedido, len(detalles)),
        'impresion': impresion, 'detalle_ids': [detalle.pk for detalle in detalles],
    })


def _grupos_para_agregar_al_pedido(pedido, grupos):
    grupos_nuevos = dict.fromkeys(grupo for grupo in grupos if grupo is not None)
    if not grupos_nuevos:
        return {}
    ultimo = pedido.detalles.aggregate(ultimo=Max('grupo_armado'))['ultimo'] or 0
    return {grupo: numero for numero, grupo in enumerate(grupos_nuevos, start=ultimo + 1)}


def _notas_de_comanda(pedido, detalles):
    notas = (
        detalle.envio.notas if detalle.envio_id else pedido.notas
        for detalle in detalles
    )
    return '\n'.join(dict.fromkeys(nota for nota in notas if nota))


def pedido_detail_view(request, pedido_id):
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not request.user.is_authenticated:
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion.'}, status=401)

    try:
        pedido = (
            _pedidos_visibles_para(request.user, VGPedido.objects)
            .select_related('mesa', 'cliente')
            .prefetch_related('detalles__producto', 'detalles__adicionales__preparacion', 'detalles__opciones__preparacion', 'detalles__opciones__producto', 'detalles__opciones__grupo')
            .get(pk=pedido_id)
        )
    except VGPedido.DoesNotExist:
        return _auth_response({'ok': False, 'message': 'El pedido no existe.'}, status=404)

    return _auth_response({'ok': True, 'pedido': _serialize_order_detail(pedido)})


@csrf_exempt
def pedido_update_view(request, pedido_id):
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not request.user.is_authenticated:
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion para editar pedidos.'}, status=401)

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    cliente_nombre = str(data.get('cliente_nombre', '') or '').strip()
    if not cliente_nombre:
        return _auth_response({'ok': False, 'message': 'El nombre del cliente es obligatorio.'}, status=400)
    cliente_cedula = str(data.get('cliente_cedula', '') or '').strip()
    cliente_telefono = str(data.get('cliente_telefono', '') or '').strip()
    notas = str(data.get('notas', '') or '').strip()

    with transaction.atomic():
        try:
            pedido = _pedidos_visibles_para(request.user, VGPedido.objects.select_for_update()).get(pk=pedido_id)
        except VGPedido.DoesNotExist:
            return _auth_response({'ok': False, 'message': 'El pedido no existe.'}, status=404)

        if pedido.estado != 'pendiente':
            return _auth_response(
                {'ok': False, 'message': 'Solo se pueden editar pedidos en estado pendiente. Este pedido ya avanzó a cocina.'},
                status=409,
            )

        if pedido.fecha_inicio_preparacion is not None:
            return _auth_response({'ok': False, 'message': 'El pedido tiene productos enviados. Solo puedes agregar productos o corregirlos desde caja.'}, status=409)
        parsed, error = _parse_order_payload(data, pedido_actual=pedido)
        if error:
            return _auth_response({'ok': False, 'message': error}, status=400)
        cliente = _resolve_or_create_cliente(cliente_nombre, cliente_cedula, cliente_telefono)

        # Misma regla que pedido_create_view (ver _otro_mesero_en_mesa): cajera/
        # admin/contador nunca quedan bloqueados, y sus pedidos de ayuda no
        # cuentan como "mesa ocupada" para el mesero dueño del pedido.
        if parsed['mesa'] is not None and not (_is_cajera_user(request.user) or _is_admin_user(request.user)):
            otro_mesero_pedido = _otro_mesero_en_mesa(parsed['mesa'], pedido.usuario, excluir_pedido_pk=pedido.pk)
            if otro_mesero_pedido:
                mesero_nombre = otro_mesero_pedido.usuario.get_full_name() or otro_mesero_pedido.usuario.username
                return _auth_response({
                    'ok': False,
                    'message': f'La Mesa {parsed["mesa"].numero} ya la está atendiendo {mesero_nombre}.',
                }, status=409)

        try:
            cargo = resolver_cargo_delivery(
                data, parsed['tipo_pedido'], request.user, es_ronda=pedido.grupo_pedido_id is not None,
                pedido_actual=pedido,
            )
        except CargoDeliveryInvalido as error:
            return _auth_response({'ok': False, 'message': str(error)}, status=400)

        # Si la pantalla manda los servicios se reemplazan; si no, el pedido conserva los que ya tenía.
        servicios = None
        if 'servicios' in data:
            try:
                servicios = resolver_servicios(data.get('servicios'), pedido_actual=pedido)
            except ServiciosInvalidos as error:
                return _auth_response({'ok': False, 'message': str(error)}, status=400)

        built_lines, subtotal = _build_order_lines(parsed['parsed_lines'], parsed['products_map'], parsed['preparaciones_map'])
        # Mismo criterio que pedido_create_view: si el pedido editado queda compuesto
        # solo por categorías "no_requiere_cocina", pasa a 'entregado' de una vez.
        requiere_cocina = any(not line['producto'].categoria.no_requiere_cocina for line in built_lines)
        estado_inicial = 'pendiente' if requiere_cocina else 'entregado'

        pedido.mesa = parsed['mesa']
        pedido.tipo_pedido = parsed['tipo_pedido']
        pedido.cliente = cliente
        pedido.notas = notas
        pedido.impuesto = parsed['impuesto']
        pedido.descuento = parsed['descuento']
        pedido.propina = parsed['propina']
        aplicar_cargo(pedido, cargo)
        pedido.estado = estado_inicial

        pedido.detalles.all().delete()

        for line in built_lines:
            detalle = VGDetallePedido.objects.create(
                pedido=pedido,
                producto=line['producto'],
                cantidad=line['cantidad'],
                precio_unitario=line['precio_unitario'],
                peso_gramos=line['peso_gramos'],
                grupo_armado=line['grupo_armado'],
                estado=estado_inicial,
                notas=line['notas'],
            )
            for addon in line['adicionales']:
                VGDetallePedidoAdicional.objects.create(
                    detalle_pedido=detalle,
                    preparacion=addon['preparacion'],
                    cantidad=addon['cantidad'],
                    precio_unitario=addon['precio_unitario'],
                )
            for opcion in line['opciones']:
                VGDetallePedidoOpcion.objects.create(
                    detalle_pedido=detalle,
                    grupo_nombre=opcion['grupo_nombre'],
                    grupo=opcion['grupo'],
                    preparacion=opcion['preparacion'],
                    producto=opcion['producto'],
                    precio_unitario=opcion['precio_unitario'],
                )

        if servicios is not None:
            aplicar_servicios(pedido, servicios)
        total = subtotal + parsed['impuesto'] + parsed['propina'] - parsed['descuento'] + cargo['cargo_delivery'] + pedido.cargo_servicios
        pedido.subtotal = subtotal.quantize(Decimal('0.01'))
        pedido.total = total.quantize(Decimal('0.01'))
        pedido.actualizado_por = request.user
        pedido.save()

    pedido = VGPedido.objects.select_related('mesa', 'cliente').prefetch_related('detalles__producto', 'detalles__adicionales__preparacion', 'detalles__opciones__preparacion', 'detalles__opciones__producto', 'detalles__opciones__grupo').get(pk=pedido.id)
    impresion = _notify_cocina_event('PEDIDO_ACTUALIZADO', pedido, request.user)

    return _auth_response({
        'ok': True,
        'message': 'Pedido actualizado correctamente.',
        'pedido': _serialize_order_detail(pedido),
        'impresion': impresion,
    })


def _recalcular_totales_pedido(pedido, usuario):
    """
    Recalcula subtotal/total de `pedido` sumando lo que de verdad quedo en sus
    detalles (cada uno + sus adicionales + sus opciones — ver VGDetallePedido.
    subtotal) y guarda. Compartido por pedido_detalle_eliminar_view y
    pedido_detalle_mover_view, que ambos dejan un pedido con menos (o mas)
    detalles de los que tenia.
    """
    subtotales = (
        (
            d.subtotal
            + sum((a.subtotal for a in d.adicionales.all()), Decimal('0'))
            + sum((o.subtotal for o in d.opciones.all()), Decimal('0'))
        )
        for d in pedido.detalles.all()
    )
    subtotal = sum(subtotales, Decimal('0'))
    total = subtotal + pedido.impuesto + pedido.propina - pedido.descuento + pedido.cargo_delivery + pedido.cargo_servicios
    pedido.subtotal = subtotal.quantize(Decimal('0.01'))
    pedido.total = total.quantize(Decimal('0.01'))
    pedido.actualizado_por = usuario
    pedido.save(update_fields=['subtotal', 'total', 'actualizado_por', 'fecha_actualizacion'])


@csrf_exempt
def pedido_detalle_eliminar_view(request, pedido_id, detalle_id):
    """
    Quita un item de un pedido ya en curso, completo o solo una parte de la
    cantidad (ej. de "2x Pepsi" bajar a "1x Pepsi" sin tener que borrar las
    dos y volver a comandar una) — para cuando el mesero eligio mal y ya es
    tarde para que el mismo lo reordene desde cero (pedido_update_view exige
    'pendiente'; esto no). Reservado a cajera/admin/contador — el mismo
    criterio que la excepcion de mesa en pedido_create_view: son quienes
    atienden la mesa desde caja, no el mesero dueño del pedido.

    El motivo es obligatorio (ver VGAjustePedido): deja un rastro auditable
    de por que se toco el pedido de otra persona, no solo que se toco. La
    reduccion parcial (`cantidad` en el body, menor a la cantidad actual del
    detalle) solo aplica a productos por unidad — un producto por peso
    (venta_por_peso) no tiene un "1 de 2" que restar, asi que ahi solo cabe
    quitarlo completo.
    """
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not request.user.is_authenticated:
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion.'}, status=401)

    if not (_is_cajera_user(request.user) or _is_admin_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para quitar items de un pedido.'}, status=401)

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    # Obligatorio a proposito — ver el docstring de VGAjustePedido: es lo que
    # deja un rastro auditable de POR QUE se ajusto el pedido de otra
    # persona, no solo que se ajusto.
    motivo = str(data.get('motivo', '') or '').strip()
    if not motivo:
        return _auth_response({'ok': False, 'message': 'El motivo es obligatorio.'}, status=400)

    with transaction.atomic():
        try:
            pedido = VGPedido.objects.select_for_update().get(pk=pedido_id)
        except VGPedido.DoesNotExist:
            return _auth_response({'ok': False, 'message': 'El pedido no existe.'}, status=404)

        if pedido.estado not in MESA_ABIERTA_ORDER_STATES:
            return _auth_response(
                {'ok': False, 'message': 'Solo se pueden quitar items de un pedido todavía abierto (ni pagado ni cancelado).'},
                status=409,
            )

        try:
            detalle = pedido.detalles.select_related('producto').get(pk=detalle_id)
        except VGDetallePedido.DoesNotExist:
            return _auth_response({'ok': False, 'message': 'Ese item no pertenece a este pedido.'}, status=404)

        cantidad_actual = detalle.cantidad
        cantidad_solicitada = data.get('cantidad')
        if cantidad_solicitada is not None:
            try:
                cantidad_a_quitar = int(cantidad_solicitada)
            except (TypeError, ValueError):
                return _auth_response({'ok': False, 'message': 'La cantidad no es valida.'}, status=400)
            if cantidad_a_quitar <= 0:
                return _auth_response({'ok': False, 'message': 'La cantidad debe ser mayor a cero.'}, status=400)
            if cantidad_a_quitar > cantidad_actual:
                return _auth_response({'ok': False, 'message': 'No puedes quitar mas de lo que hay en el pedido.'}, status=400)
        else:
            cantidad_a_quitar = cantidad_actual

        es_eliminacion_total = cantidad_a_quitar >= cantidad_actual
        if not es_eliminacion_total and detalle.producto.venta_por_peso:
            return _auth_response({
                'ok': False,
                'message': 'Un producto por peso no se puede reducir en partes — quitalo completo.',
            }, status=400)

        if es_eliminacion_total and pedido.detalles.count() <= 1:
            return _auth_response(
                {'ok': False, 'message': 'No puedes quitar el único item del pedido — cancela el pedido completo en su lugar.'},
                status=409,
            )

        producto_nombre = detalle.producto.nombre
        VGAjustePedido.objects.create(
            pedido=pedido,
            tipo='eliminacion' if es_eliminacion_total else 'reduccion',
            producto_nombre=producto_nombre,
            cantidad_ajustada=cantidad_a_quitar,
            mesa_origen=pedido.mesa.numero if pedido.mesa_id else None,
            motivo=motivo,
            creado_por=request.user,
            actualizado_por=request.user,
        )

        if es_eliminacion_total:
            detalle.delete()
        else:
            detalle.cantidad = cantidad_actual - cantidad_a_quitar
            detalle.save(update_fields=['cantidad'])

        _recalcular_totales_pedido(pedido, request.user)

    pedido = (
        VGPedido.objects
        .select_related('mesa', 'cliente')
        .prefetch_related(
            'detalles__producto', 'detalles__adicionales__preparacion',
            'detalles__opciones__preparacion', 'detalles__opciones__producto', 'detalles__opciones__grupo',
        )
        .get(pk=pedido.id)
    )
    _notify_cocina_event('PEDIDO_ACTUALIZADO', pedido, request.user, imprimir=False)

    mensaje = (
        f'Se quitó "{producto_nombre}" del pedido #{pedido.id}.' if es_eliminacion_total
        else f'Se quitaron {cantidad_a_quitar} de "{producto_nombre}" del pedido #{pedido.id}.'
    )
    return _auth_response({
        'ok': True,
        'message': mensaje,
        'pedido': _serialize_order_detail(pedido),
    })


@csrf_exempt
def pedido_detalle_mover_view(request, pedido_id, detalle_id):
    """
    Mueve un item completo (con sus adicionales/opciones, que viajan solos
    porque son CASCADE de VGDetallePedido) de este pedido a el pedido
    abierto de otra mesa — para cuando el mesero cargo un producto a la mesa
    equivocada. No mezcla cantidades con lineas ya existentes en el destino
    (aunque sea el mismo producto): queda como su propia linea, para no
    perder de vista que se movio. Mismos permisos, mismo motivo obligatorio
    y misma proteccion de "no dejar el pedido origen en cero" que
    pedido_detalle_eliminar_view — ver ese docstring y VGAjustePedido.

    Si la mesa destino no tiene ningun pedido abierto, esto NO es un error:
    se abre uno nuevo ahi mismo, con el mismo estado que traia el pedido
    origen (para no hacerlo retroceder a cocina ni bloquear su cobro). Como
    VGPedido.usuario es obligatorio y define de quien es "la mesa" para
    mesas_atendidas_view, hace falta que quien mueve el item (cajera/admin)
    elija a que mesero se le abre — si `usuario_id` no viene en el body, se
    responde `requiere_usuario: true` en vez de fallar, para que el frontend
    pida el mesero y reintente, sin que el mesero dueño de la mesa destino
    pierda visibilidad de su propia mesa por una correccion que el no hizo.
    """
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not request.user.is_authenticated:
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion.'}, status=401)

    if not (_is_cajera_user(request.user) or _is_admin_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para mover items de un pedido.'}, status=401)

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    motivo = str(data.get('motivo', '') or '').strip()
    if not motivo:
        return _auth_response({'ok': False, 'message': 'El motivo es obligatorio.'}, status=400)
    if len(motivo) > 255:
        return _auth_response({'ok': False, 'message': 'El motivo admite hasta 255 caracteres.'}, status=400)

    if 'pedido_destino_id' in data:
        return _mover_detalle_a_pedido(pedido_id, detalle_id, data['pedido_destino_id'], motivo, request.user)

    try:
        mesa_destino_id = int(data.get('mesa_destino_id'))
    except (TypeError, ValueError):
        return _auth_response({'ok': False, 'message': 'Selecciona una mesa destino valida.'}, status=400)

    with transaction.atomic():
        try:
            # Sin select_related('mesa') a proposito: Postgres no permite FOR
            # UPDATE del lado nulable de un outer join, y mesa es nullable.
            pedido_origen = VGPedido.objects.select_for_update().get(pk=pedido_id)
        except VGPedido.DoesNotExist:
            return _auth_response({'ok': False, 'message': 'El pedido no existe.'}, status=404)

        if pedido_origen.estado not in MESA_ABIERTA_ORDER_STATES:
            return _auth_response(
                {'ok': False, 'message': 'Solo se pueden mover items de un pedido todavía abierto (ni pagado ni cancelado).'},
                status=409,
            )

        try:
            detalle = pedido_origen.detalles.select_related('producto').get(pk=detalle_id)
        except VGDetallePedido.DoesNotExist:
            return _auth_response({'ok': False, 'message': 'Ese item no pertenece a este pedido.'}, status=404)

        if pedido_origen.detalles.count() <= 1:
            return _auth_response({
                'ok': False,
                'message': 'No puedes mover el único item del pedido — usa "Mover mesa" para mover la mesa completa.',
            }, status=409)

        try:
            mesa_destino = VGMesa.objects.get(pk=mesa_destino_id)
        except VGMesa.DoesNotExist:
            return _auth_response({'ok': False, 'message': 'La mesa destino no existe.'}, status=404)

        if mesa_destino.id == pedido_origen.mesa_id:
            return _auth_response({'ok': False, 'message': 'Ese item ya está en esa mesa.'}, status=400)

        pedido_destino = (
            VGPedido.objects
            .select_for_update()
            .filter(mesa_id=mesa_destino.id, estado__in=MESA_ABIERTA_ORDER_STATES)
            .order_by('-fecha_creacion')
            .first()
        )
        if pedido_destino is None:
            usuario_id = data.get('usuario_id')
            if usuario_id in (None, ''):
                return _auth_response({
                    'ok': False,
                    'requiere_usuario': True,
                    'message': f'La mesa {mesa_destino.numero} no tiene ningún pedido abierto — elige a quién se le abre para que la siga atendiendo.',
                }, status=409)
            try:
                mesero_destino = VGUsuario.objects.get(pk=int(usuario_id), is_active=True)
            except (TypeError, ValueError, VGUsuario.DoesNotExist):
                return _auth_response({'ok': False, 'message': 'Selecciona un usuario válido.'}, status=400)

            pedido_destino = VGPedido.objects.create(
                mesa=mesa_destino,
                usuario=mesero_destino,
                estado=pedido_origen.estado,
                creado_por=request.user,
                actualizado_por=request.user,
            )

        producto_nombre = detalle.producto.nombre
        cantidad = detalle.cantidad
        mesa_origen_numero = pedido_origen.mesa.numero if pedido_origen.mesa_id else None

        VGAjustePedido.objects.create(
            pedido=pedido_origen,
            tipo='movido',
            producto_nombre=producto_nombre,
            cantidad_ajustada=cantidad,
            mesa_origen=mesa_origen_numero,
            mesa_destino=mesa_destino.numero,
            motivo=motivo,
            creado_por=request.user,
            actualizado_por=request.user,
        )

        detalle.pedido = pedido_destino
        detalle.save(update_fields=['pedido'])

        _recalcular_totales_pedido(pedido_origen, request.user)
        _recalcular_totales_pedido(pedido_destino, request.user)

    pedido_origen.refresh_from_db()
    _notify_cocina_event('PEDIDO_ACTUALIZADO', pedido_origen, request.user, imprimir=False)
    _notify_cocina_event('PEDIDO_ACTUALIZADO', pedido_destino, request.user, imprimir=False)

    return _auth_response({
        'ok': True,
        'message': f'Se movió "{producto_nombre}" a la mesa {mesa_destino.numero}.',
    })


def _mover_detalle_a_pedido(pedido_id, detalle_id, pedido_destino_id, motivo, usuario):
    try:
        pedido_destino_id = int(pedido_destino_id)
    except (ValueError, TypeError):
        return _auth_response({'ok': False, 'message': 'Selecciona un pedido válido.'}, status=400)
    if pedido_id == pedido_destino_id:
        return _auth_response({'ok': False, 'message': 'El producto ya pertenece a ese pedido.'}, status=400)

    with transaction.atomic():
        pedidos = {
            pedido.id: pedido for pedido in VGPedido.objects.select_for_update()
            .filter(pk__in=[pedido_id, pedido_destino_id], tipo_pedido='local').order_by('pk')
        }
        origen, destino = pedidos.get(pedido_id), pedidos.get(pedido_destino_id)
        if origen is None or destino is None:
            return _auth_response({'ok': False, 'message': 'Alguno de los pedidos ya no existe.'}, status=404)
        if (
            origen.mesa_id is None or origen.mesa_id != destino.mesa_id
            or origen.estado not in MESA_ABIERTA_ORDER_STATES or destino.estado not in MESA_ABIERTA_ORDER_STATES
        ):
            return _auth_response({'ok': False, 'message': 'Los dos pedidos deben seguir abiertos en la misma mesa.'}, status=409)
        detalle = origen.detalles.select_related('producto').filter(pk=detalle_id).first()
        if detalle is None:
            return _auth_response({'ok': False, 'message': 'El producto ya no pertenece a este pedido.'}, status=404)

        detalle.pedido = destino
        # Un renglón movido no pertenece a un plato armado preexistente en destino.
        detalle.grupo_armado = None
        detalle.save(update_fields=['pedido', 'grupo_armado'])
        VGAjustePedido.objects.create(
            pedido=origen, tipo='cambio_cuenta', producto_nombre=detalle.producto.nombre,
            cantidad_ajustada=detalle.cantidad, mesa_origen=origen.mesa.numero,
            mesa_destino=origen.mesa.numero, cuenta_origen=origen.id, cuenta_destino=destino.id,
            motivo=motivo, creado_por=usuario, actualizado_por=usuario,
        )

        if destino.fecha_inicio_preparacion is None and detalle.estado != 'pendiente':
            destino.fecha_inicio_preparacion = origen.fecha_inicio_preparacion
        if detalle.estado == 'pendiente':
            destino.estado = 'pendiente'
        elif detalle.estado == 'en_preparacion' and destino.estado not in ('pendiente', 'en_preparacion'):
            destino.estado = 'en_preparacion'
            destino.fecha_inicio_preparacion = origen.fecha_inicio_preparacion or timezone.now()
        elif detalle.estado == 'listo' and destino.estado == 'entregado':
            destino.estado = 'listo'
            destino.fecha_listo = origen.fecha_listo or timezone.now()
        destino.save(update_fields=['estado', 'fecha_inicio_preparacion', 'fecha_listo'])

        _recalcular_totales_pedido(origen, usuario)
        _recalcular_totales_pedido(destino, usuario)
        if not origen.detalles.exists():
            origen.estado = 'cancelado' if origen.total == 0 else 'entregado'
            origen.save(update_fields=['estado', 'fecha_actualizacion'])

    return _auth_response({'ok': True, 'message': f'Se movió "{detalle.producto.nombre}" al pedido #{destino.id}.'})


@csrf_exempt
def pedido_detalle_reimprimir_view(request, pedido_id, detalle_id):
    """
    Reimprime la comanda de UN SOLO producto de un pedido que ya se mandó a
    cocina — no el pedido completo — para cuando el ticket de ese renglón en
    particular se dañó o se perdió, sin repetir lo que ya llegó bien. Abierta
    a cualquier mesero autenticado, igual que kitchen_order_status_update_view:
    es quien ahora dispara "Iniciar preparación" desde su propia mesa (ver
    MesasAtendidasPage.jsx), así que también necesita poder reimprimir su
    propio ticket sin depender de cajera/admin.
    """
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not request.user.is_authenticated:
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion.'}, status=401)

    try:
        pedido = _pedidos_visibles_para(request.user, VGPedido.objects).select_related(
            'mesa', 'cliente',
        ).get(pk=pedido_id)
    except VGPedido.DoesNotExist:
        return _auth_response({'ok': False, 'message': 'El pedido no existe.'}, status=404)

    if pedido.tipo_pedido == 'local' and pedido.mesa_id:
        if pedido.usuario_id != request.user.id and not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
            return _auth_response({'ok': False, 'message': 'No tienes permiso para reimprimir esta ronda.'}, status=403)
        if pedido.estado not in MESA_ABIERTA_ORDER_STATES:
            return _auth_response({'ok': False, 'message': 'La ronda ya no está abierta.'}, status=409)

    try:
        detalle = (
            pedido.detalles
            .select_related('producto__categoria', 'envio')
            .prefetch_related('adicionales__preparacion', 'opciones__preparacion', 'opciones__producto__categoria')
            .get(pk=detalle_id)
        )
    except VGDetallePedido.DoesNotExist:
        return _auth_response({'ok': False, 'message': 'Ese item no pertenece a este pedido.'}, status=404)

    # fecha_inicio_preparacion (no `estado != 'pendiente'`) porque es el
    # marcador exacto de "esto ya se mandó a imprimir" — un pedido sin cocina
    # (categoria.no_requiere_cocina) puede llegar a 'entregado' sin pasar
    # nunca por aquí, y ahí no hay comanda que reimprimir.
    if pedido.fecha_inicio_preparacion is None or (pedido.tipo_pedido == 'local' and pedido.mesa_id and detalle.estado == 'pendiente'):
        return _auth_response({
            'ok': False,
            'message': 'Este pedido todavía no se ha mandado a cocina — no hay nada que reimprimir.',
        }, status=409)

    try:
        pedido.es_reimpresion_comanda = True
        if detalle.envio_id:
            pedido.notas = detalle.envio.notas
        impresion = resumir_resultados_impresion(imprimir_comandas_pedido(pedido, detalles=[detalle]))
    except Exception:
        logger.exception('Fallo al reimprimir item %s del pedido %s', detalle.id, pedido.id)
        return _auth_response({'ok': False, 'message': 'No se pudo reimprimir — revisa la impresora.'}, status=502)
    if not impresion['ok']:
        return _auth_response({
            'ok': False,
            'message': f'No se pudo reimprimir. Falló: {mensaje_fallos_impresion(impresion)}.',
            'impresion': impresion,
        }, status=502)

    return _auth_response({
        'ok': True,
        'message': f'Se reimprimió "{detalle.producto.nombre}" del pedido #{pedido.id}.',
    })


def meseros_disponibles_view(request):
    """
    Lista liviana de meseros activos — para que cajera/admin elijan a quien
    se le abre una mesa nueva al mover un item a una mesa sin pedido abierto
    (ver pedido_detalle_mover_view). Deliberadamente no es admin_users_view
    (esa es solo para administrador y trae de todo — roles, edicion, borrado);
    esto es de solo lectura y accesible tambien a cajera, que es quien de
    verdad usa este selector desde caja.
    """
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not (_is_cajera_user(request.user) or _is_admin_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para ver esta lista.'}, status=401)

    meseros = (
        VGUsuario.objects
        .filter(is_active=True, id_role__nombre_role__iexact='mesero')
        .order_by('first_name', 'username')
    )
    return _auth_response({
        'ok': True,
        'meseros': [
            {'id': mesero.id, 'nombre': mesero.get_full_name() or mesero.username}
            for mesero in meseros
        ],
    })


def _costo_unitario_por_compra(precio_total, cantidad, ingrediente):
    """
    Precio de compra ÷ cantidad REALMENTE utilizable. Si el ingrediente tiene
    contenido_envase y peso_real cargados, la cantidad comprada se ajusta por esa razón
    (peso_real / contenido_envase) antes de dividir — así una compra de 5000g de algo que
    rinde 85% por envase cuesta lo mismo por gramo útil que una de 1000g (ver
    VGIngrediente.contenido_envase/peso_real). Sin esos dos datos, se divide por la
    cantidad comprada tal cual, igual que antes de que existiera este ajuste.

    Un ingrediente medido por "unidad" (una lata, una botella) NUNCA se ajusta por merma: su contenido
    de envase / peso real describen el contenido de UNA unidad (ej. 355 ml, 1 lata), no un rendimiento
    — dividir por peso_real / contenido_envase multiplicaba el costo por ese contenido (20 latas por $25
    daban $443.75 la lata en vez de $1.25). Es el mismo criterio de la importacion por Excel.
    """
    if ingrediente.unidad_medida != 'unidad' and ingrediente.contenido_envase and ingrediente.peso_real:
        cantidad_utilizable = cantidad * (ingrediente.peso_real / ingrediente.contenido_envase)
    else:
        cantidad_utilizable = cantidad
    if not cantidad_utilizable:
        return Decimal('0')
    return (precio_total / cantidad_utilizable).quantize(Decimal('0.000001'))


def _costo_unitario_desde_precio(precio_compra, peso_real):
    """
    precio_compra ÷ peso_real: caso particular de _costo_unitario_por_compra cuando se
    compra un solo envase de referencia (cantidad == contenido_envase). Es la fórmula que
    se usa para mantener VGIngrediente.costo_unitario siempre sincronizado con el trío
    contenido_envase/peso_real/precio_compra cargado directamente en el ingrediente,
    fuera del flujo de compras por lote (VGCompraBorrador).
    """
    if not peso_real:
        return Decimal('0')
    return (precio_compra / peso_real).quantize(Decimal('0.000001'))


def _costo_unitario_efectivo(costo_unitario, precio_compra, peso_real):
    """Usa el costo derivable del envase aunque el campo histórico esté desincronizado."""
    if precio_compra is not None and peso_real is not None and peso_real > 0:
        return _costo_unitario_desde_precio(precio_compra, peso_real)
    return costo_unitario or Decimal('0')


def _validar_envase_peso_precio(contenido_envase, peso_real, precio_compra):
    """
    Valida el trío contenido_envase/peso_real/precio_compra ya parseado a Decimal (no
    None). Devuelve un mensaje de error en español, o None si todo está en regla.
    Comparte esta regla crear_ingrediente, actualizar_ingrediente y la importación por
    Excel para no repetir el mismo chequeo tres veces.
    """
    if contenido_envase <= 0 or peso_real <= 0:
        return 'El contenido del envase y el peso real deben ser mayores a cero.'
    if peso_real > contenido_envase:
        return 'El peso real no puede ser mayor que el contenido del envase.'
    if precio_compra < 0:
        return 'El precio de compra no puede ser negativo.'
    return None


def _resolver_categoria_ingrediente(valor):
    """
    Categoria de inventario a partir del `categoria_id` que manda el formulario:
    vacio/None = sin categoria. Devuelve (categoria|None, mensaje_de_error|None).
    Una categoria desactivada no se puede asignar a ingredientes nuevos.
    """
    if valor in (None, '', 0, '0'):
        return None, None
    try:
        categoria = VGCategoriaIngrediente.objects.get(pk=int(valor))
    except (TypeError, ValueError, VGCategoriaIngrediente.DoesNotExist):
        return None, 'La categoría de inventario no existe.'
    return categoria, None


def _origen_costo_catalogo(request):
    """Texto de origen del cambio de costo segun la accion del catalogo (ver costos_historial.py)."""
    try:
        tipo = str(json.loads(request.body.decode('utf-8')).get('tipo', '')).strip().lower() if request.body else ''
    except (ValueError, AttributeError):
        tipo = ''
    return {
        'actualizar_ingrediente': 'Edición del ingrediente',
        'crear_ingrediente': 'Alta del ingrediente',
        'inventario': 'Ingreso administrativo',
    }.get(tipo, 'Catálogo')


@csrf_exempt
@con_origen(_origen_costo_catalogo)
def admin_catalog_view(request):
    if request.method not in ['GET', 'POST']:
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    if request.method == 'GET':
        recipe_components_by_preparation = {}
        for component in VGRecetaPreparacion.objects.select_related('preparacion', 'ingrediente', 'sub_preparacion').order_by('id'):
            preparation_id = component.preparacion_id
            if preparation_id not in recipe_components_by_preparation:
                recipe_components_by_preparation[preparation_id] = []

            if component.ingrediente_id:
                recipe_components_by_preparation[preparation_id].append({
                    'tipo': 'ingrediente',
                    'referencia_id': component.ingrediente_id,
                    'nombre': component.ingrediente.nombre if component.ingrediente else '',
                    'cantidad': str(component.cantidad_requerida),
                })
            elif component.sub_preparacion_id:
                recipe_components_by_preparation[preparation_id].append({
                    'tipo': 'sub_preparacion',
                    'referencia_id': component.sub_preparacion_id,
                    'nombre': component.sub_preparacion.nombre if component.sub_preparacion else '',
                    'cantidad': str(component.cantidad_requerida),
                })

        inventory = list(
            VGIngrediente.objects.all().order_by('-fecha_creacion', 'nombre').values(
                'id', 'nombre', 'stock_actual', 'unidad_medida', 'ultimo_proveedor', 'costo_unitario',
                'stock_minimo', 'contenido_envase', 'peso_real', 'precio_compra',
                'ingrediente_crudo_equivalente', 'rendimiento_ingrediente_crudo',
                'categoria', 'categoria__nombre',
            )
        )
        for ingredient in inventory:
            ingredient['categoria_nombre'] = ingredient.pop('categoria__nombre') or ''
            ingredient['costo_unitario'] = _costo_unitario_efectivo(
                ingredient['costo_unitario'], ingredient['precio_compra'], ingredient['peso_real'],
            )
        preparation_cost_map = _load_preparation_cost_map()
        recipes = []
        for preparation in VGPreparacion.objects.order_by('-fecha_creacion', 'nombre').values(
            'id', 'nombre', 'rendimiento_cantidad', 'rendimiento_unidad', 'es_adicional', 'margen_ganancia', 'bloqueada',
        ):
            if preparation['bloqueada']:
                # Receta secreta: ni componentes, ni margen, ni costo de la tanda salen del servidor (se abren con el
                # codigo, ver subrecetas_bloqueadas_views). SI sale el costo por unidad de rendimiento: sin el no se
                # puede costear la receta o el producto que la usa. El precio de venta del adicional es publico.
                costos = preparation_cost_map.get(preparation['id'], {'costo_total': Decimal('0'), 'costo_unitario': Decimal('0')})
                precio = None
                if preparation['es_adicional']:
                    precio = str(_compute_addon_sale_price(costos['costo_total'], preparation['margen_ganancia']))
                recipes.append({
                    **preparation, 'margen_ganancia': None, 'componentes': [], 'componentes_total': None,
                    'costo_total': None, 'precio_venta_calculado': precio,
                    'costo_unitario_calculado': str(costos['costo_unitario'].quantize(Decimal('0.000001'))),
                })
                continue
            components = recipe_components_by_preparation.get(preparation['id'], [])
            costs = preparation_cost_map.get(preparation['id'], {'costo_total': Decimal('0'), 'costo_unitario': Decimal('0')})
            costo_unitario = costs['costo_unitario']
            recipes.append({
                **preparation,
                'componentes': components,
                'componentes_total': len(components),
                'costo_total': str(costs['costo_total'].quantize(Decimal('0.01'))),
                # 6 decimales (igual que VGIngrediente.costo_unitario), no 2: una subreceta con
                # rendimiento grande (ej. 900g) puede costar centavos por gramo — redondear a 2
                # decimales acá lo deja en $0.00 y cualquier cantidad de esa subreceta usada en
                # otra receta se calcula como gratis. El total en dólares sí se redondea a 2 para
                # mostrar, pero la TASA por unidad necesita más precisión porque después se
                # multiplica por cantidades potencialmente grandes.
                'costo_unitario_calculado': str(costo_unitario.quantize(Decimal('0.000001'))),
                'precio_venta_calculado': (
                    str(_compute_addon_sale_price(costs['costo_total'], preparation['margen_ganancia']))
                    if preparation['es_adicional'] else None
                ),
            })
        beverages = list(
            VGProducto.objects.filter(disponible=True).select_related('categoria').order_by('-fecha_creacion', 'nombre').values('id', 'nombre', 'precio_venta', 'categoria__nombre')
        )
        return _auth_response({
            'ok': True,
            'inventory': inventory,
            'categorias_inventario': [
                {'id': categoria.id, 'nombre': categoria.nombre, 'activo': categoria.activo}
                for categoria in VGCategoriaIngrediente.objects.order_by('nombre')
            ],
            'recipes': recipes,
            'beverages': beverages,
        })

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    tipo = str(data.get('tipo', '')).strip().lower()

    if tipo == 'eliminar_inventario':
        ingredient_id = data.get('id')
        try:
            ingredient = VGIngrediente.objects.get(pk=int(ingredient_id))
        except (ValueError, TypeError, VGIngrediente.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'El insumo a eliminar no existe.'}, status=400)
        ingredient.delete()
        return _auth_response({'ok': True, 'message': 'Insumo eliminado correctamente.'})

    if tipo == 'asignar_categoria':
        # Lleva varios ingredientes de una vez a una categoria (o los deja sin
        # categoria con categoria_id vacio): clasificar a mano uno por uno un
        # inventario de cientos de insumos no es practico.
        try:
            ids = {int(valor) for valor in (data.get('ids') or [])}
        except (TypeError, ValueError):
            return _auth_response({'ok': False, 'message': 'La lista de ingredientes no es valida.'}, status=400)
        if not ids:
            return _auth_response({'ok': False, 'message': 'Selecciona al menos un ingrediente.'}, status=400)
        categoria, error = _resolver_categoria_ingrediente(data.get('categoria_id'))
        if error:
            return _auth_response({'ok': False, 'message': error}, status=400)
        if categoria is not None and not categoria.activo:
            return _auth_response({'ok': False, 'message': 'La categoría está desactivada.'}, status=400)
        actualizados = VGIngrediente.objects.filter(pk__in=ids).update(
            categoria=categoria, actualizado_por=request.user, fecha_actualizacion=timezone.now(),
        )
        destino = f'«{categoria.nombre}»' if categoria else 'sin categoría'
        return _auth_response({
            'ok': True,
            'message': f'{actualizados} ingrediente(s) pasaron a {destino}.',
            'actualizados': actualizados,
        })

    if tipo == 'eliminar_receta':
        preparation_id = data.get('id')
        try:
            preparation = VGPreparacion.objects.get(pk=int(preparation_id))
        except (ValueError, TypeError, VGPreparacion.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'La receta a eliminar no existe.'}, status=400)
        if preparation.bloqueada:
            return _auth_response({'ok': False, 'message': MENSAJE_SOLO_ADMIN}, status=403)
        preparation.delete()
        return _auth_response({'ok': True, 'message': 'Receta eliminada correctamente.'})

    if tipo == 'eliminar_bebida':
        beverage_id = data.get('id')
        try:
            beverage = VGProducto.objects.get(pk=int(beverage_id))
        except (ValueError, TypeError, VGProducto.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'La bebida a eliminar no existe.'}, status=400)
        beverage.delete()
        return _auth_response({'ok': True, 'message': 'Bebida eliminada correctamente.'})

    if tipo == 'crear_ingrediente':
        nombre = str(data.get('nombre', '')).strip()
        if not nombre:
            return _auth_response({'ok': False, 'message': 'El nombre del ingrediente es obligatorio.'}, status=400)

        unidad = str(data.get('unidad', '')).strip() or 'unidad'
        proveedor = str(data.get('proveedor', '')).strip() or 'Sin proveedor'
        stock_actual = data.get('stock_actual', 0)
        stock_minimo = data.get('stock_minimo', 0)
        contenido_envase = data.get('contenido_envase')
        peso_real = data.get('peso_real')
        precio_compra = data.get('precio_compra')

        try:
            stock_actual_value = Decimal(str(stock_actual or 0))
            stock_minimo_value = Decimal(str(stock_minimo or 0))
        except InvalidOperation:
            return _auth_response({'ok': False, 'message': 'Los valores numéricos del ingrediente son inválidos.'}, status=400)

        if contenido_envase in [None, ''] or peso_real in [None, ''] or precio_compra in [None, '']:
            return _auth_response(
                {
                    'ok': False,
                    'message': (
                        'El contenido del envase, el peso real y el precio de compra son obligatorios '
                        'para calcular el costo correctamente.'
                    ),
                },
                status=400,
            )
        try:
            contenido_envase_value = Decimal(str(contenido_envase))
            peso_real_value = Decimal(str(peso_real))
            precio_compra_value = Decimal(str(precio_compra))
        except InvalidOperation:
            return _auth_response(
                {'ok': False, 'message': 'El contenido del envase, el peso real y el precio de compra deben ser numéricos.'},
                status=400,
            )
        error_trio = _validar_envase_peso_precio(contenido_envase_value, peso_real_value, precio_compra_value)
        if error_trio:
            return _auth_response({'ok': False, 'message': error_trio}, status=400)
        costo_unitario_value = _costo_unitario_desde_precio(precio_compra_value, peso_real_value)

        # Opcional: solo aplica a ingredientes empacados para reventa (ver
        # VGIngrediente.ingrediente_crudo_equivalente). Van juntos igual que envase/peso real.
        ingrediente_crudo_equivalente_id = data.get('ingrediente_crudo_equivalente_id')
        rendimiento_ingrediente_crudo = data.get('rendimiento_ingrediente_crudo')
        ingrediente_crudo_equivalente = None
        rendimiento_ingrediente_crudo_value = None
        if ingrediente_crudo_equivalente_id not in [None, ''] or rendimiento_ingrediente_crudo not in [None, '']:
            if ingrediente_crudo_equivalente_id in [None, ''] or rendimiento_ingrediente_crudo in [None, '']:
                return _auth_response(
                    {'ok': False, 'message': 'El ingrediente crudo equivalente y su rendimiento van juntos: completá los dos o dejá los dos vacíos.'},
                    status=400,
                )
            try:
                ingrediente_crudo_equivalente = VGIngrediente.objects.get(pk=int(ingrediente_crudo_equivalente_id))
            except (ValueError, TypeError, VGIngrediente.DoesNotExist):
                return _auth_response({'ok': False, 'message': 'El ingrediente crudo equivalente no existe.'}, status=400)
            try:
                rendimiento_ingrediente_crudo_value = Decimal(str(rendimiento_ingrediente_crudo))
            except InvalidOperation:
                return _auth_response({'ok': False, 'message': 'El rendimiento del ingrediente crudo debe ser numérico.'}, status=400)
            if rendimiento_ingrediente_crudo_value <= 0:
                return _auth_response({'ok': False, 'message': 'El rendimiento del ingrediente crudo debe ser mayor a cero.'}, status=400)

        existing = VGIngrediente.objects.filter(nombre__iexact=nombre).first()
        if existing is not None:
            return _auth_response({'ok': False, 'message': 'Ya existe un ingrediente con ese nombre.'}, status=400)

        categoria, error_categoria = _resolver_categoria_ingrediente(data.get('categoria_id'))
        if error_categoria:
            return _auth_response({'ok': False, 'message': error_categoria}, status=400)

        with transaction.atomic():
            ingredient = VGIngrediente.objects.create(
                nombre=nombre,
                categoria=categoria,
                unidad_medida=unidad,
                stock_actual=stock_actual_value,
                stock_minimo=stock_minimo_value,
                costo_unitario=costo_unitario_value,
                contenido_envase=contenido_envase_value,
                peso_real=peso_real_value,
                precio_compra=precio_compra_value,
                ingrediente_crudo_equivalente=ingrediente_crudo_equivalente,
                rendimiento_ingrediente_crudo=rendimiento_ingrediente_crudo_value,
                ultimo_proveedor=proveedor,
                creado_por=request.user,
                actualizado_por=request.user,
            )
            if stock_actual_value > 0:
                # El stock con el que nace el ingrediente tambien debe quedar explicado en los movimientos.
                VGMovimientoInventario.objects.create(
                    ingrediente=ingredient,
                    tipo_movimiento='entrada',
                    cantidad=stock_actual_value,
                    motivo='Existencia inicial al crear el ingrediente',
                    creado_por=request.user,
                )

        return _auth_response({'ok': True, 'message': 'Ingrediente creado correctamente.', 'item': {'id': ingredient.id, 'nombre': ingredient.nombre}}, status=201)

    if tipo == 'actualizar_ingrediente':
        ingredient_id = data.get('id')
        try:
            ingredient = VGIngrediente.objects.get(pk=int(ingredient_id))
        except (ValueError, TypeError, VGIngrediente.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'El ingrediente a actualizar no existe.'}, status=400)

        nombre = str(data.get('nombre', '')).strip()
        if not nombre:
            return _auth_response({'ok': False, 'message': 'El nombre del ingrediente es obligatorio.'}, status=400)

        unidad = str(data.get('unidad', '')).strip() or 'unidad'
        proveedor = str(data.get('proveedor', '')).strip() or 'Sin proveedor'
        # El stock NO se cambia a mano: solo se mueve con compras, ventas, ajustes de inventario o cargas,
        # que dejan su movimiento (ver «Movimientos del inventario»). Un cambio directo dejaria el stock
        # sin explicacion; si llega uno distinto al actual, se rechaza (por ejemplo desde una pantalla vieja).
        stock_enviado = data.get('stock_actual')
        if stock_enviado not in [None, '']:
            try:
                cambio_manual = abs(Decimal(str(stock_enviado)) - Decimal(str(ingredient.stock_actual))) > Decimal('0.005')
            except InvalidOperation:
                return _auth_response({'ok': False, 'message': 'El stock enviado no es valido.'}, status=400)
            if cambio_manual:
                return _auth_response({
                    'ok': False,
                    'message': (
                        'El stock no se cambia a mano. Usa «Ajuste de inventario», registra una compra o una carga por lote '
                        'para que el cambio quede registrado en los movimientos del inventario.'
                    ),
                }, status=400)
        stock_actual = ingredient.stock_actual
        stock_minimo = data.get('stock_minimo', ingredient.stock_minimo)
        costo_unitario = data.get('costo_unitario', ingredient.costo_unitario)
        contenido_envase = data.get('contenido_envase', ingredient.contenido_envase)
        peso_real = data.get('peso_real', ingredient.peso_real)
        precio_compra = data.get('precio_compra', ingredient.precio_compra)

        try:
            stock_actual_value = Decimal(str(stock_actual or 0))
            stock_minimo_value = Decimal(str(stock_minimo or 0))
            costo_unitario_value = Decimal(str(costo_unitario or 0))
        except InvalidOperation:
            return _auth_response({'ok': False, 'message': 'Los valores numéricos del ingrediente son inválidos.'}, status=400)

        # A diferencia de crear_ingrediente, acá contenido_envase/peso_real quedan
        # opcionales (pueden venir vacíos si el ingrediente es viejo y todavía no se
        # completó este dato) — solo se validan entre sí si se cargó alguno de los dos.
        # Nota: el frontend siempre manda las tres claves (con null si el campo está
        # vacío), así que NO se puede exigir que precio_compra venga junto con estos dos
        # como un trío obligatorio — eso bloquearía para siempre cualquier edición (ni
        # siquiera cambiar el nombre) de todo ingrediente que ya tenga envase/peso
        # cargados de antes de que existiera este campo. En cambio, precio_compra se
        # valida por su cuenta y solo dispara el cálculo automático cuando los tres
        # datos efectivos (recién editados o ya guardados) están disponibles a la vez;
        # si falta alguno, costo_unitario sigue siendo el valor manual de siempre.
        contenido_envase_value = ingredient.contenido_envase
        peso_real_value = ingredient.peso_real
        if contenido_envase not in [None, ''] or peso_real not in [None, '']:
            if contenido_envase in [None, ''] or peso_real in [None, '']:
                return _auth_response(
                    {'ok': False, 'message': 'El contenido del envase y el peso real van juntos: completá los dos o dejá los dos vacíos.'},
                    status=400,
                )
            try:
                contenido_envase_value = Decimal(str(contenido_envase))
                peso_real_value = Decimal(str(peso_real))
            except InvalidOperation:
                return _auth_response({'ok': False, 'message': 'El contenido del envase y el peso real deben ser numéricos.'}, status=400)
            if contenido_envase_value <= 0 or peso_real_value <= 0:
                return _auth_response({'ok': False, 'message': 'El contenido del envase y el peso real deben ser mayores a cero.'}, status=400)
            if peso_real_value > contenido_envase_value:
                return _auth_response({'ok': False, 'message': 'El peso real no puede ser mayor que el contenido del envase.'}, status=400)

        precio_compra_value = ingredient.precio_compra
        if precio_compra not in [None, '']:
            try:
                precio_compra_value = Decimal(str(precio_compra))
            except InvalidOperation:
                return _auth_response({'ok': False, 'message': 'El precio de compra debe ser numérico.'}, status=400)
            if precio_compra_value < 0:
                return _auth_response({'ok': False, 'message': 'El precio de compra no puede ser negativo.'}, status=400)
        elif precio_compra in ['']:
            precio_compra_value = None

        if contenido_envase_value and peso_real_value and precio_compra_value is not None:
            costo_unitario_value = _costo_unitario_desde_precio(precio_compra_value, peso_real_value)

        # Mismo criterio opcional que envase/peso real — solo aplica a empacados.
        ingrediente_crudo_equivalente_id = data.get('ingrediente_crudo_equivalente_id', ingredient.ingrediente_crudo_equivalente_id)
        rendimiento_ingrediente_crudo = data.get('rendimiento_ingrediente_crudo', ingredient.rendimiento_ingrediente_crudo)
        ingrediente_crudo_equivalente = ingredient.ingrediente_crudo_equivalente
        rendimiento_ingrediente_crudo_value = ingredient.rendimiento_ingrediente_crudo
        if ingrediente_crudo_equivalente_id not in [None, ''] or rendimiento_ingrediente_crudo not in [None, '']:
            if ingrediente_crudo_equivalente_id in [None, ''] or rendimiento_ingrediente_crudo in [None, '']:
                return _auth_response(
                    {'ok': False, 'message': 'El ingrediente crudo equivalente y su rendimiento van juntos: completá los dos o dejá los dos vacíos.'},
                    status=400,
                )
            if str(ingrediente_crudo_equivalente_id) == str(ingredient.pk):
                return _auth_response({'ok': False, 'message': 'Un ingrediente no puede ser su propio equivalente crudo.'}, status=400)
            try:
                ingrediente_crudo_equivalente = VGIngrediente.objects.get(pk=int(ingrediente_crudo_equivalente_id))
            except (ValueError, TypeError, VGIngrediente.DoesNotExist):
                return _auth_response({'ok': False, 'message': 'El ingrediente crudo equivalente no existe.'}, status=400)
            try:
                rendimiento_ingrediente_crudo_value = Decimal(str(rendimiento_ingrediente_crudo))
            except InvalidOperation:
                return _auth_response({'ok': False, 'message': 'El rendimiento del ingrediente crudo debe ser numérico.'}, status=400)
            if rendimiento_ingrediente_crudo_value <= 0:
                return _auth_response({'ok': False, 'message': 'El rendimiento del ingrediente crudo debe ser mayor a cero.'}, status=400)

        duplicate = VGIngrediente.objects.filter(nombre__iexact=nombre).exclude(pk=ingredient.pk).exists()
        if duplicate:
            return _auth_response({'ok': False, 'message': 'Ya existe otro ingrediente con ese nombre.'}, status=400)

        # Si el formulario no manda la clave, la categoria queda como estaba.
        categoria = ingredient.categoria
        if 'categoria_id' in data:
            categoria, error_categoria = _resolver_categoria_ingrediente(data.get('categoria_id'))
            if error_categoria:
                return _auth_response({'ok': False, 'message': error_categoria}, status=400)

        ingredient.categoria = categoria
        ingredient.nombre = nombre
        ingredient.unidad_medida = unidad
        ingredient.ultimo_proveedor = proveedor
        ingredient.stock_minimo = stock_minimo_value
        ingredient.costo_unitario = costo_unitario_value
        ingredient.contenido_envase = contenido_envase_value
        ingredient.peso_real = peso_real_value
        ingredient.precio_compra = precio_compra_value
        ingredient.ingrediente_crudo_equivalente = ingrediente_crudo_equivalente
        ingredient.rendimiento_ingrediente_crudo = rendimiento_ingrediente_crudo_value
        ingredient.actualizado_por = request.user
        ingredient.save(update_fields=[
            'nombre', 'categoria', 'unidad_medida', 'ultimo_proveedor', 'stock_minimo', 'costo_unitario',
            'contenido_envase', 'peso_real', 'precio_compra', 'ingrediente_crudo_equivalente', 'rendimiento_ingrediente_crudo',
            'actualizado_por', 'fecha_actualizacion',
        ])

        return _auth_response({'ok': True, 'message': 'Ingrediente actualizado correctamente.', 'item': {'id': ingredient.id, 'nombre': ingredient.nombre}})

    if tipo == 'reponer_desde_empacado':
        # "Abrir" N paquetes de un ingrediente empacado (ver VGIngrediente.
        # ingrediente_crudo_equivalente/rendimiento_ingrediente_crudo) para sumar su
        # contenido al ingrediente crudo de cocina — independiente de facturar: esto NO
        # crea ninguna VGFactura ni consume numeración fiscal, es un ajuste de inventario
        # interno, trazable via VGMovimientoInventario (misma tabla que compras/ajustes).
        empacado_id = data.get('empacado_id')
        try:
            empacado = VGIngrediente.objects.select_related('ingrediente_crudo_equivalente').get(pk=int(empacado_id))
        except (ValueError, TypeError, VGIngrediente.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'El ingrediente empacado no existe.'}, status=400)

        crudo = empacado.ingrediente_crudo_equivalente
        if crudo is None or not empacado.rendimiento_ingrediente_crudo:
            return _auth_response(
                {
                    'ok': False,
                    'message': f'"{empacado.nombre}" no tiene configurado un ingrediente crudo equivalente. '
                    + 'Completalo desde "Editar ingrediente" antes de reponer.',
                },
                status=400,
            )

        try:
            cantidad_paquetes = Decimal(str(data.get('cantidad_paquetes')))
        except InvalidOperation:
            return _auth_response({'ok': False, 'message': 'La cantidad de paquetes no es válida.'}, status=400)
        if cantidad_paquetes <= 0:
            return _auth_response({'ok': False, 'message': 'La cantidad de paquetes debe ser mayor a cero.'}, status=400)
        if cantidad_paquetes > empacado.stock_actual:
            return _auth_response(
                {'ok': False, 'message': f'Solo hay {empacado.stock_actual} {empacado.unidad_medida} de "{empacado.nombre}" en stock.'},
                status=400,
            )

        cantidad_credito = cantidad_paquetes * empacado.rendimiento_ingrediente_crudo

        with transaction.atomic():
            empacado.stock_actual = empacado.stock_actual - cantidad_paquetes
            empacado.actualizado_por = request.user
            empacado.save(update_fields=['stock_actual', 'actualizado_por', 'fecha_actualizacion'])

            crudo.stock_actual = crudo.stock_actual + cantidad_credito
            crudo.actualizado_por = request.user
            crudo.save(update_fields=['stock_actual', 'actualizado_por', 'fecha_actualizacion'])

            VGMovimientoInventario.objects.create(
                ingrediente=empacado,
                tipo_movimiento='salida',
                cantidad=cantidad_paquetes,
                motivo=f'Reposición de cocina: se abrieron para reponer "{crudo.nombre}".',
                creado_por=request.user,
            )
            VGMovimientoInventario.objects.create(
                ingrediente=crudo,
                tipo_movimiento='entrada',
                cantidad=cantidad_credito,
                motivo=f'Reposición desde empacados: se abrieron {cantidad_paquetes} {empacado.unidad_medida} de "{empacado.nombre}".',
                creado_por=request.user,
            )

        return _auth_response({
            'ok': True,
            'message': f'Se repuso {cantidad_credito} {crudo.unidad_medida} de "{crudo.nombre}" desde {cantidad_paquetes} {empacado.unidad_medida} de "{empacado.nombre}".',
        })

    if tipo == 'crear_preparacion':
        nombre = str(data.get('nombre', '')).strip()
        if not nombre:
            return _auth_response({'ok': False, 'message': 'El nombre de la subreceta es obligatorio.'}, status=400)

        rendimiento_cantidad = data.get('rendimiento_cantidad', '1')
        rendimiento_unidad = str(data.get('rendimiento_unidad', 'unidad')).strip() or 'unidad'
        componentes = data.get('componentes') or []
        es_adicional = bool(data.get('es_adicional', False))

        try:
            rendimiento = Decimal(str(rendimiento_cantidad))
        except InvalidOperation:
            return _auth_response({'ok': False, 'message': 'El rendimiento de la subreceta es inválido.'}, status=400)

        if rendimiento <= 0:
            return _auth_response({'ok': False, 'message': 'El rendimiento debe ser mayor a cero.'}, status=400)

        margen_ganancia = None
        if es_adicional:
            try:
                margen_ganancia = Decimal(str(data.get('margen_ganancia', '0') or '0'))
            except InvalidOperation:
                return _auth_response({'ok': False, 'message': 'El margen de ganancia es inválido.'}, status=400)
            if margen_ganancia < 0:
                return _auth_response({'ok': False, 'message': 'El margen de ganancia no puede ser negativo.'}, status=400)
            if margen_ganancia > Decimal('9999.99'):
                return _auth_response({'ok': False, 'message': 'El margen de ganancia no puede ser mayor a 9999.99%.'}, status=400)

        if VGPreparacion.objects.filter(nombre__iexact=nombre).exists():
            return _auth_response({'ok': False, 'message': 'Ya existe una subreceta con ese nombre.'}, status=400)

        with transaction.atomic():
            preparation = VGPreparacion.objects.create(
                nombre=nombre,
                rendimiento_cantidad=rendimiento,
                rendimiento_unidad=rendimiento_unidad,
                es_adicional=es_adicional,
                margen_ganancia=margen_ganancia,
                creado_por=request.user,
                actualizado_por=request.user,
            )

            for component in componentes:
                if not isinstance(component, dict):
                    continue
                component_type = str(component.get('tipo', '')).strip().lower()
                reference_id = component.get('referencia_id')
                try:
                    amount = Decimal(str(component.get('cantidad', '0') or '0'))
                except InvalidOperation:
                    return _auth_response({'ok': False, 'message': 'Hay una cantidad inválida en la subreceta.'}, status=400)
                if amount <= 0:
                    return _auth_response({'ok': False, 'message': 'Todas las cantidades deben ser mayores a cero.'}, status=400)

                if component_type == 'ingrediente':
                    try:
                        ingredient = VGIngrediente.objects.get(pk=int(reference_id))
                    except (ValueError, TypeError, VGIngrediente.DoesNotExist):
                        return _auth_response({'ok': False, 'message': 'Uno de los ingredientes seleccionados no existe.'}, status=400)
                    VGRecetaPreparacion.objects.create(
                        preparacion=preparation,
                        ingrediente=ingredient,
                        cantidad_requerida=amount,
                    )
                elif component_type == 'sub_preparacion':
                    try:
                        sub_preparation = VGPreparacion.objects.get(pk=int(reference_id))
                    except (ValueError, TypeError, VGPreparacion.DoesNotExist):
                        return _auth_response({'ok': False, 'message': 'Una subreceta seleccionada no existe.'}, status=400)
                    VGRecetaPreparacion.objects.create(
                        preparacion=preparation,
                        sub_preparacion=sub_preparation,
                        cantidad_requerida=amount,
                    )

        return _auth_response({'ok': True, 'message': 'Subreceta creada correctamente.', 'item': {'id': preparation.id, 'nombre': preparation.nombre}}, status=201)

    if tipo == 'actualizar_preparacion':
        preparation_id = data.get('id')
        try:
            preparation = VGPreparacion.objects.get(pk=int(preparation_id))
        except (ValueError, TypeError, VGPreparacion.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'La subreceta a actualizar no existe.'}, status=400)
        if preparation.bloqueada:
            return _auth_response({'ok': False, 'message': MENSAJE_SOLO_ADMIN}, status=403)

        nombre = str(data.get('nombre', '')).strip()
        if not nombre:
            return _auth_response({'ok': False, 'message': 'El nombre de la subreceta es obligatorio.'}, status=400)

        rendimiento_cantidad = data.get('rendimiento_cantidad', preparation.rendimiento_cantidad)
        rendimiento_unidad = str(data.get('rendimiento_unidad', preparation.rendimiento_unidad or 'unidad')).strip() or 'unidad'
        componentes = data.get('componentes') or []
        es_adicional = bool(data.get('es_adicional', preparation.es_adicional))

        try:
            rendimiento = Decimal(str(rendimiento_cantidad))
        except InvalidOperation:
            return _auth_response({'ok': False, 'message': 'El rendimiento de la subreceta es inválido.'}, status=400)

        if rendimiento <= 0:
            return _auth_response({'ok': False, 'message': 'El rendimiento debe ser mayor a cero.'}, status=400)

        margen_ganancia = None
        if es_adicional:
            try:
                margen_ganancia = Decimal(str(data.get('margen_ganancia', preparation.margen_ganancia or '0') or '0'))
            except InvalidOperation:
                return _auth_response({'ok': False, 'message': 'El margen de ganancia es inválido.'}, status=400)
            if margen_ganancia < 0:
                return _auth_response({'ok': False, 'message': 'El margen de ganancia no puede ser negativo.'}, status=400)
            if margen_ganancia > Decimal('9999.99'):
                return _auth_response({'ok': False, 'message': 'El margen de ganancia no puede ser mayor a 9999.99%.'}, status=400)

        if VGPreparacion.objects.filter(nombre__iexact=nombre).exclude(pk=preparation.pk).exists():
            return _auth_response({'ok': False, 'message': 'Ya existe otra subreceta con ese nombre.'}, status=400)

        with transaction.atomic():
            preparation.nombre = nombre
            preparation.rendimiento_cantidad = rendimiento
            preparation.rendimiento_unidad = rendimiento_unidad
            preparation.es_adicional = es_adicional
            preparation.margen_ganancia = margen_ganancia
            preparation.actualizado_por = request.user
            preparation.save(update_fields=['nombre', 'rendimiento_cantidad', 'rendimiento_unidad', 'es_adicional', 'margen_ganancia', 'actualizado_por', 'fecha_actualizacion'])

            preparation.componentes.all().delete()

            for component in componentes:
                if not isinstance(component, dict):
                    continue
                component_type = str(component.get('tipo', '')).strip().lower()
                reference_id = component.get('referencia_id')
                try:
                    amount = Decimal(str(component.get('cantidad', '0') or '0'))
                except InvalidOperation:
                    return _auth_response({'ok': False, 'message': 'Hay una cantidad inválida en la subreceta.'}, status=400)
                if amount <= 0:
                    return _auth_response({'ok': False, 'message': 'Todas las cantidades deben ser mayores a cero.'}, status=400)

                if component_type == 'ingrediente':
                    try:
                        ingredient = VGIngrediente.objects.get(pk=int(reference_id))
                    except (ValueError, TypeError, VGIngrediente.DoesNotExist):
                        return _auth_response({'ok': False, 'message': 'Uno de los ingredientes seleccionados no existe.'}, status=400)
                    VGRecetaPreparacion.objects.create(
                        preparacion=preparation,
                        ingrediente=ingredient,
                        cantidad_requerida=amount,
                    )
                elif component_type == 'sub_preparacion':
                    try:
                        sub_preparation = VGPreparacion.objects.get(pk=int(reference_id))
                    except (ValueError, TypeError, VGPreparacion.DoesNotExist):
                        return _auth_response({'ok': False, 'message': 'Una subreceta seleccionada no existe.'}, status=400)
                    VGRecetaPreparacion.objects.create(
                        preparacion=preparation,
                        sub_preparacion=sub_preparation,
                        cantidad_requerida=amount,
                    )

        return _auth_response({'ok': True, 'message': 'Subreceta actualizada correctamente.', 'item': {'id': preparation.id, 'nombre': preparation.nombre}})

    if tipo == 'inventario':
        ingredient_id = data.get('ingrediente_id') or data.get('id')
        nombre = str(data.get('nombre', '')).strip()
        if not nombre:
            return _auth_response({'ok': False, 'message': 'El nombre del insumo es obligatorio.'}, status=400)

        unidad = str(data.get('unidad', '')).strip() or 'unidad'
        proveedor = str(data.get('proveedor', '')).strip() or 'Sin proveedor'
        numero_factura_proveedor = str(data.get('numero_factura_proveedor', '') or '').strip()
        # Dia en que de verdad se hizo la compra (hoy por defecto, nunca futuro); el momento exacto del
        # registro queda aparte en fecha_compra/fecha_creacion.
        try:
            fecha_factura = fechas_registro.parse_fecha_real(data.get('fecha_factura'), 'fecha de la factura')
        except fechas_registro.FechaInvalida as exc:
            return _auth_response({'ok': False, 'message': str(exc)}, status=400)
        cantidad = data.get('cantidad', 0)
        stock_minimo = data.get('stock_minimo', 0)
        precio_total = data.get('precio_total', 0)
        try:
            cantidad_value = Decimal(str(cantidad))
            stock_minimo_value = Decimal(str(stock_minimo or 0))
            precio_total_value = Decimal(str(precio_total or 0))
        except InvalidOperation:
            return _auth_response({'ok': False, 'message': 'Los datos numéricos del insumo son inválidos.'}, status=400)

        if cantidad_value <= 0:
            return _auth_response({'ok': False, 'message': 'La cantidad del ingreso debe ser mayor a cero.'}, status=400)

        # El costo unitario nunca se recibe precalculado: se deriva siempre del precio
        # total pagado dividido entre la cantidad realmente recibida, para que
        # presentaciones no redondas (ej. potes de 910 g) queden bien costeadas.
        costo_unitario_value = (precio_total_value / cantidad_value).quantize(Decimal('0.000001'))

        ingredient = None
        if ingredient_id not in [None, '']:
            try:
                ingredient = VGIngrediente.objects.get(pk=int(ingredient_id))
            except (ValueError, TypeError, VGIngrediente.DoesNotExist):
                return _auth_response({'ok': False, 'message': 'El insumo a editar no existe.'}, status=400)

        with transaction.atomic():
            if ingredient is None:
                ingredient, created = VGIngrediente.objects.get_or_create(
                    nombre__iexact=nombre,
                    defaults={
                        'nombre': nombre,
                        'unidad_medida': unidad,
                        'stock_actual': 0,
                        'stock_minimo': stock_minimo_value,
                        'costo_unitario': costo_unitario_value,
                        'ultimo_proveedor': proveedor,
                        'creado_por': request.user,
                        'actualizado_por': request.user,
                    },
                )
                if not created:
                    # A diferencia de la creación (arriba), acá el ingrediente ya existe:
                    # si tiene contenido_envase/peso_real cargados hay que respetar esa
                    # merma en vez de la división simple, o se desincroniza el costo_unitario
                    # calculado en "Nuevo/Editar ingrediente" (ver _costo_unitario_por_compra).
                    ingredient.nombre = nombre
                    ingredient.unidad_medida = unidad
                    ingredient.stock_minimo = stock_minimo_value
                    ingredient.costo_unitario = _costo_unitario_por_compra(precio_total_value, cantidad_value, ingredient)
                    ingredient.ultimo_proveedor = proveedor
                    ingredient.actualizado_por = request.user
                    ingredient.save(update_fields=['nombre', 'unidad_medida', 'stock_minimo', 'costo_unitario', 'ultimo_proveedor', 'actualizado_por', 'fecha_actualizacion'])
            else:
                ingredient.nombre = nombre
                ingredient.unidad_medida = unidad
                ingredient.stock_minimo = stock_minimo_value
                ingredient.costo_unitario = _costo_unitario_por_compra(precio_total_value, cantidad_value, ingredient)
                ingredient.ultimo_proveedor = proveedor
                ingredient.actualizado_por = request.user
                ingredient.save(update_fields=['nombre', 'unidad_medida', 'stock_minimo', 'costo_unitario', 'ultimo_proveedor', 'actualizado_por', 'fecha_actualizacion'])

            ingredient.stock_actual = Decimal(str(ingredient.stock_actual)) + cantidad_value
            ingredient.actualizado_por = request.user
            ingredient.save(update_fields=['stock_actual', 'actualizado_por', 'fecha_actualizacion'])

            total_compra = precio_total_value
            compra = VGCompra.objects.create(
                proveedor_nombre=proveedor,
                numero_factura_proveedor=numero_factura_proveedor,
                fecha_factura=fecha_factura,
                total=total_compra,
                estado='recibido',
                tasa_cambio_referencia=tasa_cambio_para_registro(),
                creado_por=request.user,
                actualizado_por=request.user,
            )
            VGDetalleCompra.objects.create(
                compra=compra,
                ingrediente=ingredient,
                cantidad=cantidad_value,
                costo_unitario=costo_unitario_value,
            )
            VGMovimientoInventario.objects.create(
                ingrediente=ingredient,
                tipo_movimiento='entrada',
                cantidad=cantidad_value,
                motivo=f'Compra registrada #{compra.id}',
                id_referencia=compra.id,
                compra=compra,
                creado_por=request.user,
            )
            _finalizar_estado_pago_compra(compra)

        return _auth_response({
            'ok': True,
            'message': 'Ingreso de inventario registrado correctamente.',
            'item': {
                'id': ingredient.id,
                'nombre': ingredient.nombre,
                'stock_actual': str(ingredient.stock_actual),
            },
        })

    if tipo == 'recetas':
        nombre = str(data.get('nombre', '')).strip()
        if not nombre:
            return _auth_response({'ok': False, 'message': 'El nombre de la receta es obligatorio.'}, status=400)

        rendimiento_cantidad = data.get('rendimiento_cantidad', '1')
        rendimiento_unidad = str(data.get('rendimiento_unidad', 'unidad')).strip() or 'unidad'
        try:
            rendimiento = Decimal(str(rendimiento_cantidad))
        except InvalidOperation:
            return _auth_response({'ok': False, 'message': 'El rendimiento de la receta es inválido.'}, status=400)

        preparation_id = data.get('id')
        preparation = None
        if preparation_id not in [None, '']:
            try:
                preparation = VGPreparacion.objects.get(pk=int(preparation_id))
            except (ValueError, TypeError, VGPreparacion.DoesNotExist):
                return _auth_response({'ok': False, 'message': 'La receta a editar no existe.'}, status=400)

        # Guardar por nombre tambien podria pisar una subreceta bloqueada: se mira antes de tocar nada.
        if (preparation is not None and preparation.bloqueada) or (
            preparation is None and VGPreparacion.objects.filter(nombre__iexact=nombre, bloqueada=True).exists()
        ):
            return _auth_response({'ok': False, 'message': MENSAJE_SOLO_ADMIN}, status=403)

        if preparation is None:
            preparation, created = VGPreparacion.objects.get_or_create(
                nombre__iexact=nombre,
                defaults={
                    'nombre': nombre,
                    'rendimiento_cantidad': rendimiento,
                    'rendimiento_unidad': rendimiento_unidad,
                    'creado_por': request.user,
                    'actualizado_por': request.user,
                },
            )
            if not created:
                preparation.rendimiento_cantidad = rendimiento
                preparation.rendimiento_unidad = rendimiento_unidad
                preparation.actualizado_por = request.user
                preparation.save(update_fields=['rendimiento_cantidad', 'rendimiento_unidad', 'actualizado_por', 'fecha_actualizacion'])
        else:
            preparation.nombre = nombre
            preparation.rendimiento_cantidad = rendimiento
            preparation.rendimiento_unidad = rendimiento_unidad
            preparation.actualizado_por = request.user
            preparation.save(update_fields=['nombre', 'rendimiento_cantidad', 'rendimiento_unidad', 'actualizado_por', 'fecha_actualizacion'])

        preparation.componentes.all().delete()
        for component in data.get('componentes', []) or []:
            if not isinstance(component, dict):
                continue
            component_type = str(component.get('tipo', '')).strip().lower()
            component_name = str(component.get('nombre', '')).strip()
            if not component_name:
                continue
            try:
                component_amount = Decimal(str(component.get('cantidad', '0')))
            except InvalidOperation:
                continue

            if component_type == 'ingrediente':
                ingredient = VGIngrediente.objects.filter(nombre__iexact=component_name).first()
                if ingredient is None:
                    ingredient = VGIngrediente.objects.create(
                        nombre=component_name,
                        unidad_medida='unidad',
                        stock_actual=0,
                        stock_minimo=0,
                        costo_unitario=0,
                        creado_por=request.user,
                        actualizado_por=request.user,
                    )
                VGRecetaPreparacion.objects.create(
                    preparacion=preparation,
                    ingrediente=ingredient,
                    cantidad_requerida=component_amount,
                )
            elif component_type == 'sub_preparacion':
                sub_preparation, _ = VGPreparacion.objects.get_or_create(
                    nombre__iexact=component_name,
                    defaults={
                        'nombre': component_name,
                        'rendimiento_cantidad': 1,
                        'rendimiento_unidad': 'unidad',
                        'creado_por': request.user,
                        'actualizado_por': request.user,
                    },
                )
                VGRecetaPreparacion.objects.create(
                    preparacion=preparation,
                    sub_preparacion=sub_preparation,
                    cantidad_requerida=component_amount,
                )

        return _auth_response({'ok': True, 'message': 'Receta guardada correctamente.', 'item': {'id': preparation.id, 'nombre': preparation.nombre}})

    if tipo == 'bebidas':
        nombre = str(data.get('nombre', '')).strip()
        if not nombre:
            return _auth_response({'ok': False, 'message': 'El nombre de la bebida es obligatorio.'}, status=400)

        category_name = str(data.get('categoria', '')).strip() or 'Bebidas'
        precio = data.get('precio', '0')
        try:
            price_value = Decimal(str(precio))
        except InvalidOperation:
            return _auth_response({'ok': False, 'message': 'El precio de la bebida es inválido.'}, status=400)

        beverage_id = data.get('id')
        category, _ = VGCategoriaProducto.objects.get_or_create(nombre=category_name)
        beverage = None
        if beverage_id not in [None, '']:
            try:
                beverage = VGProducto.objects.get(pk=int(beverage_id))
            except (ValueError, TypeError, VGProducto.DoesNotExist):
                return _auth_response({'ok': False, 'message': 'La bebida a editar no existe.'}, status=400)

        if beverage is None:
            beverage, created = VGProducto.objects.get_or_create(
                nombre__iexact=nombre,
                defaults={
                    'nombre': nombre,
                    'descripcion': 'Creado desde el panel administrativo',
                    'categoria': category,
                    'precio_venta': price_value,
                    'costo_estimado': price_value,
                    'disponible': True,
                    'tiempo_preparacion_min': 0,
                    'creado_por': request.user,
                    'actualizado_por': request.user,
                },
            )
            if not created:
                beverage.categoria = category
                beverage.precio_venta = price_value
                beverage.costo_estimado = price_value
                beverage.actualizado_por = request.user
                beverage.save(update_fields=['categoria', 'precio_venta', 'costo_estimado', 'actualizado_por', 'fecha_actualizacion'])
        else:
            beverage.nombre = nombre
            beverage.categoria = category
            beverage.precio_venta = price_value
            beverage.costo_estimado = price_value
            beverage.actualizado_por = request.user
            beverage.save(update_fields=['nombre', 'categoria', 'precio_venta', 'costo_estimado', 'actualizado_por', 'fecha_actualizacion'])

        return _auth_response({'ok': True, 'message': 'Bebida guardada correctamente.', 'item': {'id': beverage.id, 'nombre': beverage.nombre}})

    return _auth_response({'ok': False, 'message': 'Tipo de catálogo inválido.'}, status=400)


MAX_INGREDIENTES_IMPORT_SIZE_BYTES = 5 * 1024 * 1024


def _trio_desde_precio_total(row, cantidad, precio_total, ingrediente=None):
    """
    Arma el trio peso neto / peso real / precio de compra de una fila del Excel. El Excel ya NO trae el precio
    de compra: se calcula a partir de lo que se pago en total (`precio_total`) por la `cantidad` recibida.

    El precio de compra es el precio de UN envase (el de "Peso neto"):
        precio de compra = precio total x peso neto / cantidad       (g y ml)
        precio de compra = precio total / cantidad                   (unidad: ya es el precio de una unidad)
    Ej.: 5000 g por $25 en envases de 1000 g -> 5 envases -> precio de compra $5.

    Los pesos salen de la fila (los dos juntos) o, si la fila no los trae, de los que el ingrediente ya tiene
    guardados. Devuelve (trio, error):
    - ({}, None): esta fila no toca el costeo (sin pesos, sin cantidad positiva o sin precio total).
    - ({'contenido_envase', 'peso_real', 'precio_compra', 'costo_nominal'}, None): `costo_nominal` es el costo
      exacto por unidad comprada (precio total / cantidad), sin el redondeo a centavos del precio de compra.
    - (None, mensaje): peso neto o peso real sueltos, valores fuera de rango, o pesos sin precio total.
    """
    contenido_envase, error = parse_decimal_opcional(row.get('contenido_envase'), 'peso neto')
    if error:
        return None, error
    peso_real, error = parse_decimal_opcional(row.get('peso_real'), 'peso real')
    if error:
        return None, error

    if (contenido_envase is None) != (peso_real is None):
        return None, 'El peso neto y el peso real van juntos: completá los dos o dejá los dos vacíos.'

    pesos_de_la_fila = contenido_envase is not None
    if not pesos_de_la_fila and ingrediente is not None and ingrediente.contenido_envase and ingrediente.peso_real:
        contenido_envase, peso_real = ingrediente.contenido_envase, ingrediente.peso_real
    if contenido_envase is None:
        return {}, None

    if cantidad is None or cantidad <= 0:
        return {}, None
    if precio_total is None:
        if pesos_de_la_fila:
            return None, 'Con el peso neto y el peso real hace falta el precio total pagado para calcular el precio de compra.'
        return {}, None

    unidad = ingrediente.unidad_medida if ingrediente is not None else normalize_unidad(row.get('unidad'))
    costo_nominal = (precio_total / cantidad).quantize(Decimal('0.000001'))
    precio_envase = costo_nominal if unidad == 'unidad' else precio_total * contenido_envase / cantidad
    precio_compra = precio_envase.quantize(Decimal('0.01'))

    error_rango = _validar_envase_peso_precio(contenido_envase, peso_real, precio_compra)
    if error_rango:
        return None, error_rango

    return {
        'contenido_envase': contenido_envase, 'peso_real': peso_real,
        'precio_compra': precio_compra, 'costo_nominal': costo_nominal,
    }, None


def _costo_efectivo_tras_la_carga(ingrediente, trio, cantidad, precio_total, unidad):
    """
    Costo (el EFECTIVO, el que usan reportes y recetas y el que mide la alerta de precio, ver costos_historial.py)
    que tendria el ingrediente despues de aplicar la fila: mismo criterio que _importar_ingredientes. None si la
    fila no cambia el costo (sin precio total, sin cantidad positiva...).
    """
    if trio:
        if unidad == 'unidad':
            costo_unitario = trio['costo_nominal']
        else:
            costo_unitario = _costo_unitario_desde_precio(trio['precio_compra'], trio['peso_real'])
        return costo_efectivo(costo_unitario, trio['precio_compra'], trio['peso_real'])
    if ingrediente is not None and cantidad is not None and cantidad > 0 and precio_total is not None:
        costo_unitario = _costo_unitario_por_compra(precio_total, cantidad, ingrediente)
        return costo_efectivo(costo_unitario, ingrediente.precio_compra, ingrediente.peso_real)
    return None


def _preview_ingrediente_row(row, umbral=None):
    """
    Clasifica una fila ya parseada del Excel (ver ingredientes_excel.parse_ingredientes_workbook)
    contra el inventario actual, sin tocar la base de datos — es lo que ve el analista en la
    pantalla de "mapeo"/revisión antes de confirmar la importación.

    Para un ingrediente EXISTENTE, "Cantidad" es lo que esta carga SUMA al stock actual (una
    entrega/recuento recibido), no el valor final — si el ingrediente tiene -5 y la fila trae
    10, el stock queda en 5, no en 10. `stock_nuevo` en el resultado es justamente ese preview
    (stock_actual + cantidad) para que el analista lo vea antes de confirmar.

    Tambien devuelve el costo unitario que quedaria (`costo_nuevo`), el que tiene hoy (`costo_actual`, solo si el
    ingrediente existe), cuanto cambia (`variacion_pct`) y si ese cambio pasa el umbral de alerta de precio
    configurado en el costeo (`alerta_variacion`): el mismo criterio con el que, al confirmar, el cambio quedaria
    marcado en "Alertas de precios". `umbral` se pasa desde la vista para no consultarlo una vez por fila.
    """
    nombre = row['nombre']
    unidad_normalizada = normalize_unidad(row['unidad'])
    cantidad, error_cantidad = parse_cantidad(row['cantidad'])
    precio_total, error_precio = parse_precio_total(row.get('precio_total'))
    ingrediente = VGIngrediente.objects.filter(nombre__iexact=nombre).first()
    trio, error_trio = _trio_desde_precio_total(row, cantidad, precio_total, ingrediente)

    # El precio de compra no viene del Excel: se calcula con el total pagado (ver _trio_desde_precio_total).
    resultado = {
        'fila': row['fila'],
        'nombre': nombre,
        'unidad': unidad_normalizada or row['unidad'],
        'cantidad': str(cantidad) if cantidad is not None else row['cantidad'],
        'precio_total': str(precio_total) if precio_total is not None else (row.get('precio_total') or ''),
        'contenido_envase': str(trio['contenido_envase']) if trio else (row.get('contenido_envase') or ''),
        'peso_real': str(trio['peso_real']) if trio else (row.get('peso_real') or ''),
        'precio_compra': str(trio['precio_compra']) if trio else '',
        'ingrediente_id': ingrediente.id if ingrediente else None,
        'stock_actual': str(ingrediente.stock_actual) if ingrediente else None,
        'unidad_actual': ingrediente.unidad_medida if ingrediente else None,
        'contenido_envase_actual': str(ingrediente.contenido_envase) if ingrediente and ingrediente.contenido_envase is not None else None,
        'peso_real_actual': str(ingrediente.peso_real) if ingrediente and ingrediente.peso_real is not None else None,
        'precio_compra_actual': str(ingrediente.precio_compra) if ingrediente and ingrediente.precio_compra is not None else None,
    }

    if not (error_precio or error_cantidad or error_trio):
        unidad_final = ingrediente.unidad_medida if ingrediente else unidad_normalizada
        costo_nuevo = _costo_efectivo_tras_la_carga(ingrediente, trio, cantidad, precio_total, unidad_final)
        costo_actual = (
            costo_efectivo(ingrediente.costo_unitario, ingrediente.precio_compra, ingrediente.peso_real)
            if ingrediente else None
        )
        variacion = variacion_pct(costo_actual, costo_nuevo) if costo_nuevo is not None and costo_actual is not None else None
        resultado['costo_nuevo'] = str(costo_nuevo.quantize(Decimal('0.000001'))) if costo_nuevo is not None else None
        resultado['costo_actual'] = str(costo_actual.quantize(Decimal('0.000001'))) if costo_actual is not None else None
        resultado['variacion_pct'] = str(variacion) if variacion is not None else None
        resultado['alerta_variacion'] = supera_umbral(variacion, umbral)

    if error_precio:
        resultado['accion'] = 'error'
        resultado['mensaje'] = error_precio
    elif error_cantidad:
        resultado['accion'] = 'error'
        resultado['mensaje'] = error_cantidad
    elif error_trio:
        resultado['accion'] = 'error'
        resultado['mensaje'] = error_trio
    elif ingrediente is not None:
        cambia_stock = cantidad != 0
        if cambia_stock:
            resultado['stock_nuevo'] = str(ingrediente.stock_actual + cantidad)
        if cambia_stock or trio:
            resultado['accion'] = 'actualizar'
            partes = []
            if cambia_stock:
                partes.append('el stock')
            if trio:
                partes.append('el peso neto, el peso real y el precio de compra (calculado con el precio total)')
            resultado['mensaje'] = 'Va a actualizar ' + ' y '.join(partes) + '.'
        else:
            # cambia_stock y trio son ambos False acá, y cambia_stock=False solo
            # pasa con cantidad==0 (ver arriba) — la única forma de llegar hasta
            # acá es una fila sin cantidad y sin trío, nada que hacer.
            resultado['accion'] = 'ignorado'
            resultado['mensaje'] = 'Cantidad vacía o en 0: no se toca este ingrediente.'
    elif cantidad == 0:
        resultado['accion'] = 'ignorado'
        resultado['mensaje'] = 'Cantidad vacía o en 0: no se toca este ingrediente.'
    elif not unidad_normalizada:
        resultado['accion'] = 'error'
        resultado['mensaje'] = 'Ingrediente nuevo: falta una unidad válida (g, ml o unidad).'
    elif not trio:
        resultado['accion'] = 'error'
        resultado['mensaje'] = 'Ingrediente nuevo: faltan el peso neto, el peso real y el precio total para calcular el costo.'
    else:
        resultado['accion'] = 'nuevo'
        resultado['mensaje'] = ''

    return resultado


def _importar_ingredientes(
    items, operator, proveedor_nombre='', numero_factura_proveedor='', fecha_factura=None,
    factura_total_bs=None, factura_total_usd=None, adelanto_elegido=None,
):
    """
    Aplica la carga de ingredientes ya revisada/editada por el analista (ver
    _preview_ingrediente_row): por cada fila, si el ingrediente existe se SUMA "cantidad"
    a su stock_actual (nunca lo reemplaza) y se registra un movimiento de 'ajuste' con esa
    cantidad como delta; si no existe se crea con ese stock inicial y se registra un
    movimiento de 'entrada'. Cantidad vacía o en 0 se ignora para ingredientes NUEVOS —
    mismo criterio que sync_inventario_pesaje (management command). Para un ingrediente
    EXISTENTE, el costo sale de "precio total" y "cantidad" (ver _trio_desde_precio_total):
    el precio de compra del envase ya no viene del Excel, se calcula.

    "Cantidad" es siempre lo que esta carga SUMA (una entrega recibida), nunca el valor
    final del stock — si el ingrediente tiene -5 y la fila trae 10, el stock queda en 5,
    no en 10 (antes esto se trataba como un reconteo — "poné el stock en 10" — que
    inflaba el resultado cada vez que el stock de partida no era 0; ver la queja del
    negocio que motivó el cambio). El delta que se registra en VGMovimientoInventario y en
    la compra generada es literalmente "cantidad" de la fila.

    Cuando una fila resulta en un aumento de stock (ingrediente nuevo, o cantidad positiva
    en uno existente), esa porción SÍ se registra como una compra real — un único VGCompra
    (el "lote") para todo el archivo, con un VGDetalleCompra por cada fila que aumentó
    stock. El costo de esa línea (VGDetalleCompra.costo_unitario, y por lo tanto el costeo
    del ingrediente y de las recetas que lo usan) SIEMPRE se calcula por unidad NOMINAL
    comprada (precio_total/cantidad, el mismo costo exacto del que sale el precio de compra) — nunca
    con ingrediente.costo_unitario, que cuando hay trío se calcula por unidad ÚTIL
    (precio_compra/peso_real, con la merma descontada) para costear recetas; usar ese costo
    de receta para facturar infla el monto a pagar cada vez que peso_real < contenido_envase.
    Si ninguna fila aumenta stock, no se crea ningún VGCompra. Una cantidad NEGATIVA en un
    ingrediente existente resta del stock (ej. una merma) y se registra como 'ajuste', nunca
    como compra.

    El TOTAL de la factura (compra.total, la deuda real con el proveedor) ya NO se calcula
    sumando lo que costó cada línea — eso solo sirve para el costeo de ingredientes, arriba.
    El total viene siempre de `factura_total_bs` o `factura_total_usd` (mutuamente
    excluyentes; el llamador —admin_ingredientes_import_view— exige exactamente uno de los
    dos, incluso 0, antes de llegar acá): lo que la factura FÍSICA del proveedor dice, tal
    cual, sin recalcularlo — porque la suma de líneas puede no coincidir con lo que el
    proveedor cobra por descuentos, redondeos de precio unitario, o una tasa de cambio
    distinta a la del sistema (ver el análisis de la factura de Distribuidora Abequi,
    2026-09, donde una diferencia de un par de centavos por línea sumó casi $1 de más).
    `factura_total_bs` congela ese monto EXACTO en bolívares (`compra.total_bs_factura`) y
    lo convierte a dólares con la MISMA tasa que ya quedó fija en ese lote
    (`compra.tasa_cambio_referencia`), para que un abono posterior por ese mismo monto en
    bolívares salde la cuenta sin dejar residuo. Ninguno de los dos toca costo_unitario de
    ningún ingrediente ni los VGDetalleCompra ya creados.
    """
    creados, actualizados, ignorados = 0, 0, 0
    errores = []
    compra = None

    def _obtener_compra():
        nonlocal compra
        if compra is None:
            compra = VGCompra.objects.create(
                proveedor_nombre=proveedor_nombre or 'Sin proveedor',
                numero_factura_proveedor=numero_factura_proveedor,
                fecha_factura=fecha_factura or timezone.localdate(),
                estado='recibido',
                tasa_cambio_referencia=tasa_cambio_para_registro(),
                creado_por=operator,
                actualizado_por=operator,
            )
        return compra

    with transaction.atomic():
        for item in items:
            nombre = str(item.get('nombre', '') or '').strip()
            if not nombre:
                continue

            cantidad, error_cantidad = parse_cantidad(item.get('cantidad'))
            if error_cantidad:
                errores.append(f'{nombre}: {error_cantidad}')
                continue

            precio_total, error_precio = parse_precio_total(item.get('precio_total'))
            if error_precio:
                errores.append(f'{nombre}: {error_precio}')
                continue

            ingrediente = VGIngrediente.objects.filter(nombre__iexact=nombre).first()

            # El precio de compra se calcula aqui con el precio total (lo que llegue en `precio_compra` del
            # item se ignora): ver _trio_desde_precio_total.
            trio, error_trio = _trio_desde_precio_total(item, cantidad, precio_total, ingrediente)
            if error_trio:
                errores.append(f'{nombre}: {error_trio}')
                continue

            if ingrediente is not None:
                stock_anterior = ingrediente.stock_actual
                cambia_stock = cantidad != 0
                if not cambia_stock and not trio:
                    ignorados += 1
                    # cantidad vacía/0 y sin trío: nada que hacer en esta fila.
                    continue

                # "cantidad" es lo que esta fila SUMA al stock (una entrega/ajuste),
                # nunca el valor final — ver el docstring de esta función.
                delta = cantidad if cambia_stock else Decimal('0')
                update_fields = ['actualizado_por', 'fecha_actualizacion']

                # costo_linea_factura es el costo por unidad NOMINAL comprada (lo que se
                # suma a stock_actual), para que la factura (VGDetalleCompra) refleje
                # exactamente lo pagado. Es distinto de ingrediente.costo_unitario, que
                # para el trío se calcula por unidad ÚTIL (peso_real, con merma) porque
                # ese es el que se usa para costear recetas — usar ese acá infla la
                # factura cuando peso_real < contenido_envase.
                #
                # Para un ingrediente medido "por unidad" (ej. una botella de agua
                # entera, sin merma posible), el trío peso neto/peso real no aplica —
                # "peso_real" ahí termina siendo el contenido en ml/g de UN envase
                # (ej. 350), una unidad totalmente distinta a "unidad" con la que se
                # mide `cantidad`, y dividir precio_compra entre eso da un costo por
                # unidad absurdamente chico (reportado 2026-09: 24 unidades a $1.08
                # c/u con peso_real=350 daba total $0.07 en vez de $25.92). Para
                # "unidad" el precio de compra YA es el precio por unidad — se usa
                # tal cual, sin dividir entre nada.
                costo_linea_factura = None
                if trio:
                    ingrediente.contenido_envase = trio['contenido_envase']
                    ingrediente.peso_real = trio['peso_real']
                    ingrediente.precio_compra = trio['precio_compra']
                    if ingrediente.unidad_medida == 'unidad':
                        ingrediente.costo_unitario = trio['costo_nominal']
                        costo_linea_factura = trio['costo_nominal']
                    else:
                        ingrediente.costo_unitario = _costo_unitario_desde_precio(trio['precio_compra'], trio['peso_real'])
                        costo_linea_factura = trio['costo_nominal']
                    update_fields += ['contenido_envase', 'peso_real', 'precio_compra', 'costo_unitario']
                elif delta > 0 and precio_total is not None:
                    ingrediente.costo_unitario = _costo_unitario_por_compra(precio_total, delta, ingrediente)
                    update_fields.append('costo_unitario')
                    costo_linea_factura = (precio_total / delta).quantize(Decimal('0.000001'))

                if cambia_stock:
                    ingrediente.stock_actual = stock_anterior + cantidad
                    update_fields.append('stock_actual')

                ingrediente.actualizado_por = operator
                ingrediente.save(update_fields=update_fields)

                movimiento_compra = None
                if delta > 0:
                    lote = _obtener_compra()
                    costo_linea = costo_linea_factura if costo_linea_factura is not None else Decimal('0')
                    VGDetalleCompra.objects.create(
                        compra=lote, ingrediente=ingrediente, cantidad=delta, costo_unitario=costo_linea,
                    )
                    movimiento_compra = lote

                if delta != 0:
                    VGMovimientoInventario.objects.create(
                        ingrediente=ingrediente,
                        tipo_movimiento='entrada' if movimiento_compra else 'ajuste',
                        cantidad=delta,
                        motivo=f'Carga por Excel: {stock_anterior} + {cantidad} -> {ingrediente.stock_actual} {ingrediente.unidad_medida}',
                        compra=movimiento_compra,
                        creado_por=operator,
                    )
                actualizados += 1
            else:
                if cantidad == 0:
                    ignorados += 1
                    continue
                unidad_normalizada = normalize_unidad(item.get('unidad'))
                if not unidad_normalizada:
                    errores.append(f'{nombre}: falta una unidad válida (g, ml o unidad) para crearlo.')
                    continue
                if not trio:
                    errores.append(f'{nombre}: faltan el peso neto, el peso real y el precio total para crearlo.')
                    continue
                # Ver el comentario equivalente arriba (ingrediente existente con trío):
                # para "unidad" el precio de compra ya es por unidad exacta, sin dividir
                # entre el peso neto/peso real (que ahí no representa lo mismo que
                # `cantidad` — ver el caso reportado del agua con envase en ml).
                if unidad_normalizada == 'unidad':
                    costo_inicial = trio['costo_nominal']
                    costo_linea_factura = trio['costo_nominal']
                else:
                    costo_inicial = _costo_unitario_desde_precio(trio['precio_compra'], trio['peso_real'])
                    costo_linea_factura = trio['costo_nominal']
                nuevo = VGIngrediente.objects.create(
                    nombre=nombre,
                    unidad_medida=unidad_normalizada,
                    stock_actual=cantidad,
                    stock_minimo=Decimal('0'),
                    costo_unitario=costo_inicial,
                    contenido_envase=trio['contenido_envase'],
                    peso_real=trio['peso_real'],
                    precio_compra=trio['precio_compra'],
                    creado_por=operator,
                    actualizado_por=operator,
                )
                lote = _obtener_compra()
                VGDetalleCompra.objects.create(
                    compra=lote, ingrediente=nuevo, cantidad=cantidad, costo_unitario=costo_linea_factura,
                )
                VGMovimientoInventario.objects.create(
                    ingrediente=nuevo,
                    tipo_movimiento='entrada',
                    cantidad=cantidad,
                    motivo='Carga inicial por Excel (importación de ingredientes)',
                    compra=lote,
                    creado_por=operator,
                )
                creados += 1

        if compra is not None:
            # El total de la factura (la cuenta por pagar real) SIEMPRE es lo que el
            # analista escribió a mano — nunca la suma de lo que costó cada línea. Esa
            # suma sirve solo para costear cada ingrediente (costo_linea_factura arriba,
            # que sí sigue calculándose), pero no para la deuda con el proveedor: el
            # proveedor cobra lo que dice SU factura, que puede no coincidir con la suma
            # de líneas por descuentos, redondeos o una tasa distinta a la del sistema
            # (ver el análisis de la factura de Distribuidora Abequi, 2026-09). El
            # llamador (admin_ingredientes_import_view) exige que venga exactamente uno
            # de los dos, en dólares o en bolívares — acá solo se aplica el que haya.
            if factura_total_bs is not None:
                if not compra.tasa_cambio_referencia or compra.tasa_cambio_referencia <= 0:
                    mensaje = 'No se pudo registrar el total en bolívares sin una tasa de referencia.'
                    if adelanto_elegido is not None:
                        raise adelantos_compra.AdelantoInvalido(mensaje)
                    errores.append(mensaje)
                else:
                    # 6 decimales, no 2 (ver el comentario en VGCompra.total sobre por
                    # qué total/saldo_pendiente ahora tienen esa precisión) — redondear
                    # a centavos aquí hacía que compra.saldo_pendiente arrancara ya
                    # desalineado de total_bs_factura, y pagar exactamente el monto en
                    # bolívares de la factura podía quedar rechazado o con un residuo
                    # más adelante (reportado 2026-09).
                    compra.total = (factura_total_bs / compra.tasa_cambio_referencia).quantize(Decimal('0.000001'))
                    compra.total_bs_factura = factura_total_bs.quantize(Decimal('0.01'))
                    compra.moneda_origen = 'VES'
                    compra.save(update_fields=['total', 'total_bs_factura', 'moneda_origen'])
            elif factura_total_usd is not None:
                compra.total = factura_total_usd.quantize(Decimal('0.000001'))
                compra.moneda_origen = 'USD'
                compra.save(update_fields=['total', 'moneda_origen'])
            _finalizar_estado_pago_compra(compra)
            adelantos_compra.aplicar(compra, adelanto_elegido, operator)
        elif adelanto_elegido is not None:
            raise adelantos_compra.AdelantoInvalido('El adelanto requiere una compra con mercancía recibida.')

    return {
        'creados': creados, 'actualizados': actualizados, 'ignorados': ignorados, 'errores': errores,
        'compra_id': compra.id if compra else None,
        'compra_total': str(compra.total) if compra else None,
        'compra': _serialize_compra(compra) if compra else None,
    }


@csrf_exempt
@con_origen('Importación por Excel')
def admin_ingredientes_import_view(request):
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    is_multipart = bool(request.content_type) and request.content_type.startswith('multipart/form-data')
    if is_multipart:
        action = str(request.POST.get('action', '')).strip().lower()
        data = {}
    else:
        try:
            data = json.loads(request.body.decode('utf-8')) if request.body else {}
        except json.JSONDecodeError:
            return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)
        action = str(data.get('action', '')).strip().lower()

    if action == 'preview':
        uploaded_file = request.FILES.get('archivo')
        if uploaded_file is None:
            return _auth_response({'ok': False, 'message': 'Debes adjuntar un archivo .xlsx.'}, status=400)
        if uploaded_file.size > MAX_INGREDIENTES_IMPORT_SIZE_BYTES:
            return _auth_response({'ok': False, 'message': 'El archivo no debe superar los 5MB.'}, status=400)

        try:
            filas = parse_ingredientes_workbook(uploaded_file)
        except InvalidExcelError as error:
            return _auth_response({'ok': False, 'message': str(error)}, status=400)

        if not filas:
            return _auth_response({'ok': False, 'message': 'El archivo no tiene filas de ingredientes para importar.'}, status=400)

        umbral = umbral_alerta()
        return _auth_response({
            'ok': True,
            'umbral_alerta_pct': str(umbral),
            'filas': [_preview_ingrediente_row(row, umbral) for row in filas],
        })

    if action == 'confirm':
        items = data.get('items')
        if not isinstance(items, list) or not items:
            return _auth_response({'ok': False, 'message': 'No hay filas para importar.'}, status=400)

        proveedor_nombre = str(data.get('proveedor_nombre', '') or '').strip()
        numero_factura_proveedor = str(data.get('numero_factura_proveedor', '') or '').strip()
        # Dia en que de verdad se hizo la compra (hoy por defecto, nunca futuro); el momento exacto del
        # registro queda aparte en fecha_compra/fecha_creacion.
        try:
            fecha_factura = fechas_registro.parse_fecha_real(data.get('fecha_factura'), 'fecha de la factura')
        except fechas_registro.FechaInvalida as exc:
            return _auth_response({'ok': False, 'message': str(exc)}, status=400)

        # El total ya no se calcula sumando líneas (ver el docstring de
        # _importar_ingredientes): el analista tiene que escribir a mano lo que dice
        # la factura física del proveedor, en dólares O en bolívares (nunca los dos),
        # exigido acá mismo — incluso $0/Bs 0 es válido (ej. mercancía de cortesía),
        # pero el campo vacío no, así que compara contra '' explícitamente en vez de
        # tratar un 0 como "no vino nada".
        factura_total_bs_raw = data.get('factura_total_bs')
        factura_total_usd_raw = data.get('factura_total_usd')
        tiene_bs = factura_total_bs_raw not in (None, '')
        tiene_usd = factura_total_usd_raw not in (None, '')
        if tiene_bs and tiene_usd:
            return _auth_response({
                'ok': False,
                'message': 'Indica el total de la factura solo en dólares o solo en bolívares, no en los dos.',
            }, status=400)
        if not tiene_bs and not tiene_usd:
            return _auth_response({
                'ok': False,
                'message': 'Escribe el total de la factura (en $ o en Bs) para poder importar — usa 0 si es una cortesía sin costo.',
            }, status=400)

        factura_total_bs = None
        factura_total_usd = None
        if tiene_bs:
            try:
                factura_total_bs = Decimal(str(factura_total_bs_raw))
            except InvalidOperation:
                return _auth_response({'ok': False, 'message': 'El monto de la factura en bolívares no es válido.'}, status=400)
            if factura_total_bs < 0:
                return _auth_response({'ok': False, 'message': 'El monto de la factura en bolívares no puede ser negativo.'}, status=400)
        else:
            try:
                factura_total_usd = Decimal(str(factura_total_usd_raw))
            except InvalidOperation:
                return _auth_response({'ok': False, 'message': 'El monto de la factura en dólares no es válido.'}, status=400)
            if factura_total_usd < 0:
                return _auth_response({'ok': False, 'message': 'El monto de la factura en dólares no puede ser negativo.'}, status=400)

        try:
            resumen = _importar_ingredientes(
                items, request.user,
                proveedor_nombre=proveedor_nombre,
                numero_factura_proveedor=numero_factura_proveedor,
                fecha_factura=fecha_factura,
                factura_total_bs=factura_total_bs,
                factura_total_usd=factura_total_usd,
                adelanto_elegido=adelantos_compra.seleccion(data),
            )
        except adelantos_compra.AdelantoBloqueado as exc:
            return _auth_response({'ok': False, 'message': str(exc)}, status=409)
        except adelantos_compra.AdelantoInvalido as exc:
            return _auth_response({'ok': False, 'message': str(exc)}, status=400)
        return _auth_response({'ok': True, **resumen})

    return _auth_response({'ok': False, 'message': 'Accion invalida.'}, status=400)


def _preview_ingrediente_simple_row(row, vistos):
    """
    Clasifica una fila para la carga masiva SIN costo/cantidad (alta inicial de
    ingredientes al montar el restaurante, ver AnalystIngredientsBulkCreatePage.jsx):
    solo importa si el nombre ya existe o no. `vistos` acumula (en minúsculas) los
    nombres ya vistos en filas anteriores del mismo archivo, para detectar duplicados
    dentro del propio Excel.
    """
    nombre = row['nombre']
    clave = nombre.strip().lower()
    ingrediente = VGIngrediente.objects.filter(nombre__iexact=nombre).first()

    resultado = {'fila': row['fila'], 'nombre': nombre, 'ingrediente_id': ingrediente.id if ingrediente else None}

    if ingrediente is not None:
        resultado['accion'] = 'existente'
        resultado['mensaje'] = 'Ya existe en el inventario, no se vuelve a crear.'
    elif clave in vistos:
        resultado['accion'] = 'duplicado'
        resultado['mensaje'] = 'Nombre repetido en el archivo, ya se creará con la primera fila.'
    else:
        resultado['accion'] = 'nuevo'
        resultado['mensaje'] = ''

    vistos.add(clave)
    return resultado


def _crear_ingredientes_simple(nombres, motivo, operator):
    """
    Crea ingredientes nuevos sin stock, costo ni proveedor — solo para dejar
    registrada su existencia en el catálogo (ej: inversión inicial al abrir el
    restaurante, antes de que haya nada que inventariar). Cada alta queda registrada
    como un movimiento de tipo 'ajuste' en cantidad 0 con el motivo dado, para que
    quede el rastro de auditoría de por qué se creó sin pasar por una compra real.
    """
    creados, omitidos = 0, 0
    creados_nombres = set()

    with transaction.atomic():
        for nombre in nombres:
            nombre = str(nombre or '').strip()
            if not nombre or nombre.lower() in creados_nombres:
                continue

            if VGIngrediente.objects.filter(nombre__iexact=nombre).exists():
                omitidos += 1
                continue

            nuevo = VGIngrediente.objects.create(
                nombre=nombre,
                unidad_medida='unidad',
                stock_actual=Decimal('0'),
                stock_minimo=Decimal('0'),
                costo_unitario=Decimal('0'),
                creado_por=operator,
                actualizado_por=operator,
            )
            VGMovimientoInventario.objects.create(
                ingrediente=nuevo,
                tipo_movimiento='ajuste',
                cantidad=Decimal('0'),
                motivo=f'Alta inicial sin inventariar: {motivo}',
                creado_por=operator,
            )
            creados_nombres.add(nombre.lower())
            creados += 1

    return {'creados': creados, 'omitidos': omitidos}


@csrf_exempt
def admin_ingredientes_bulk_create_view(request):
    """
    Carga masiva de ingredientes SIN costo ni cantidad/unidad, pensada para el
    montaje inicial del inventario (apertura de restaurante): solo crea el registro
    del ingrediente si su nombre no existe todavía, con un motivo general obligatorio
    para toda la carga. A diferencia de admin_ingredientes_import_view, esto nunca
    actualiza un ingrediente existente ni genera compras/movimientos de stock real.
    """
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    is_multipart = bool(request.content_type) and request.content_type.startswith('multipart/form-data')
    if is_multipart:
        action = str(request.POST.get('action', '')).strip().lower()
        data = {}
    else:
        try:
            data = json.loads(request.body.decode('utf-8')) if request.body else {}
        except json.JSONDecodeError:
            return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)
        action = str(data.get('action', '')).strip().lower()

    if action == 'preview':
        uploaded_file = request.FILES.get('archivo')
        if uploaded_file is None:
            return _auth_response({'ok': False, 'message': 'Debes adjuntar un archivo .xlsx.'}, status=400)
        if uploaded_file.size > MAX_INGREDIENTES_IMPORT_SIZE_BYTES:
            return _auth_response({'ok': False, 'message': 'El archivo no debe superar los 5MB.'}, status=400)

        try:
            filas = parse_ingredientes_workbook(uploaded_file)
        except InvalidExcelError as error:
            return _auth_response({'ok': False, 'message': str(error)}, status=400)

        if not filas:
            return _auth_response({'ok': False, 'message': 'El archivo no tiene filas de ingredientes para importar.'}, status=400)

        vistos = set()
        return _auth_response({'ok': True, 'filas': [_preview_ingrediente_simple_row(row, vistos) for row in filas]})

    if action == 'confirm':
        items = data.get('items')
        if not isinstance(items, list) or not items:
            return _auth_response({'ok': False, 'message': 'No hay filas para crear.'}, status=400)

        motivo = str(data.get('motivo', '') or '').strip()
        if not motivo:
            return _auth_response({'ok': False, 'message': 'El motivo de la carga es obligatorio.'}, status=400)

        nombres = [str(item.get('nombre', '') or '').strip() for item in items]
        resumen = _crear_ingredientes_simple(nombres, motivo, request.user)
        return _auth_response({'ok': True, **resumen})

    return _auth_response({'ok': False, 'message': 'Accion invalida.'}, status=400)


def _serialize_abono_compra(abono):
    return {
        'id': abono.id,
        'monto': str(abono.monto),
        'metodo_pago': abono.metodo_pago.nombre,
        'metodo_pago_id': abono.metodo_pago_id,
        'referencia': abono.referencia,
        'fecha_pago': abono.fecha_pago.isoformat(),
        'fecha_abono': abono.fecha_abono.isoformat(),
        'tasa_cambio_referencia': str(abono.tasa_cambio_referencia) if abono.tasa_cambio_referencia is not None else None,
        'tasa_manual': abono.tasa_manual,
        'monto_bs': (
            str((abono.monto * abono.tasa_cambio_referencia).quantize(Decimal('0.01')))
            if abono.tasa_cambio_referencia else None
        ),
        'creado_por': (abono.creado_por.get_full_name() or abono.creado_por.username) if abono.creado_por else '',
    }


def _serialize_nota_credito_compra(nota):
    return {
        'id': nota.id,
        'numero': nota.numero,
        'codigo': f'NCC-{nota.numero:06d}',
        'numero_documento_proveedor': nota.numero_documento_proveedor,
        'fecha': nota.fecha.isoformat(),
        'monto': str(nota.monto),
        'monto_bs': str(nota.monto_bs) if nota.monto_bs is not None else None,
        'tasa_cambio_referencia': str(nota.tasa_cambio_referencia) if nota.tasa_cambio_referencia is not None else None,
        'motivo': nota.motivo,
        'estado': nota.estado,
        'motivo_anulacion': nota.motivo_anulacion,
        'registrada_por': (nota.creado_por.get_full_name() or nota.creado_por.username) if nota.creado_por else '',
        'fecha_creacion': nota.fecha_creacion.isoformat(),
    }


def _serialize_compra(compra, incluir_detalle=False):
    # Si esta compra tiene un total_bs_factura (el analista escribió el monto
    # EXACTO de la factura en bolívares al confirmar, ver _importar_ingredientes),
    # ese es el que se muestra tal cual — reconvertir total*tasa perdía varios
    # bolívares por el redondeo de `total` a 2 decimales (mismo bug que
    # _serialize_gasto ya resuelve para VGGasto con saldo_pendiente_bs). El saldo
    # se resta con la precisión completa de cada abono (6 decimales) y SU propia
    # tasa congelada, nunca desde saldo_pendiente ya redondeado.
    if compra.total_bs_factura is not None:
        total_bs = compra.total_bs_factura
        abonado_bs = sum(
            (abono.monto * abono.tasa_cambio_referencia for abono in compra.abonos.all() if abono.tasa_cambio_referencia),
            adelantos_compra.abonado_bs(compra) or Decimal('0'),
        )
        saldo_pendiente_bs = (total_bs - abonado_bs).quantize(Decimal('0.01'))
        if saldo_pendiente_bs <= Decimal('0.00'):
            saldo_pendiente_bs = Decimal('0.00')
    elif compra.moneda_origen == 'USD':
        # La deuda real está en dólares (el analista la escribió así al cargar
        # el Excel, ver factura_total_usd en _importar_ingredientes) — a
        # diferencia de una factura en bolívares, acá SÍ tiene sentido mostrar
        # cuántos bolívares cuesta HOY, con la tasa BCV vigente (la última
        # que haya en caché, sin forzar una consulta nueva al BCV), en vez de
        # quedarse pegado a la tasa del día en que se cargó la factura — igual
        # que ya hace _serialize_gasto para un gasto en dólares.
        #
        # Solo el SALDO PENDIENTE sigue a la tasa de hoy. Lo que ya se pago queda
        # fijo en los bolivares de cada abono (con SU tasa congelada), asi que
        # total_bs = lo abonado (fijo) + lo que falta (a tasa de hoy): una vez
        # saldada la cuenta el total deja de moverse, en vez de seguir subiendo
        # con el BCV semana tras semana (reportado 2026-10).
        tasa_actual = obtener_tasa_actual()
        tasa_para_bs = tasa_actual.tasa if tasa_actual else compra.tasa_cambio_referencia
        if tasa_para_bs:
            abonado_bs = sum(
                (abono.monto * (abono.tasa_cambio_referencia or tasa_para_bs) for abono in compra.abonos.all()),
                adelantos_compra.abonado_bs(compra, tasa_para_bs) or Decimal('0'),
            )
            saldo_pendiente_bs = (
                Decimal('0.00') if compra.estado_pago == 'pagada'
                else (compra.saldo_pendiente * tasa_para_bs).quantize(Decimal('0.01'))
            )
            total_bs = (abonado_bs + saldo_pendiente_bs).quantize(Decimal('0.01'))
        else:
            total_bs = None
            saldo_pendiente_bs = None
    else:
        tasa_para_bs = compra.tasa_cambio_referencia
        total_bs = (compra.total * tasa_para_bs).quantize(Decimal('0.01')) if tasa_para_bs else None
        saldo_pendiente_bs = (compra.saldo_pendiente * tasa_para_bs).quantize(Decimal('0.01')) if tasa_para_bs else None

    # Si algun abono se pago a una tasa propia (ver VGAbonoCompra.tasa_manual), los Bs ya
    # pagados son los que salieron del banco, y lo que falta se valora a la tasa de la
    # factura: restar esos Bs del total en Bs de la factura daria un saldo que no
    # corresponde a los dolares que de verdad se deben. Total en Bs = pagado + lo que falta.
    # (La compra en dolares ya se calcula asi arriba.)
    if compra.moneda_origen != 'USD' and any(abono.tasa_manual for abono in compra.abonos.all()):
        if compra.total_bs_factura is not None and compra.total > 0:
            tasa_saldo = compra.total_bs_factura / compra.total
        else:
            tasa_saldo = compra.tasa_cambio_referencia
        if tasa_saldo:
            abonado_bs = sum(
                (abono.monto * abono.tasa_cambio_referencia for abono in compra.abonos.all() if abono.tasa_cambio_referencia),
                adelantos_compra.abonado_bs(compra, tasa_saldo) or Decimal('0'),
            )
            saldo_pendiente_bs = (
                Decimal('0.00') if compra.estado_pago == 'pagada'
                else (compra.saldo_pendiente * tasa_saldo).quantize(Decimal('0.01'))
            )
            total_bs = (abonado_bs + saldo_pendiente_bs).quantize(Decimal('0.01'))

    adelanto = getattr(compra, 'adelanto_aplicado', None)
    data = {
        'id': compra.id,
        'adelanto': adelantos_compra.serializar(adelanto) if adelanto else None,
        'proveedor_nombre': compra.proveedor_nombre,
        'numero_factura_proveedor': compra.numero_factura_proveedor,
        'fecha_factura': compra.fecha_factura.isoformat() if compra.fecha_factura else None,
        'fecha_creacion': compra.fecha_creacion.isoformat(),
        'total': str(compra.total),
        'total_bs': str(total_bs) if total_bs is not None else None,
        'estado': compra.estado,
        'saldo_pendiente': str(compra.saldo_pendiente),
        'saldo_pendiente_bs': str(saldo_pendiente_bs) if saldo_pendiente_bs is not None else None,
        'estado_pago': compra.estado_pago,
        'tasa_cambio_referencia': str(compra.tasa_cambio_referencia) if compra.tasa_cambio_referencia is not None else None,
        'moneda_origen': compra.moneda_origen or None,
        'creado_por': (compra.creado_por.get_full_name() or compra.creado_por.username) if compra.creado_por else '',
        'cantidad_items': compra.detalles.count() if incluir_detalle else None,
    }
    # Notas de credito del proveedor (vigentes): el total y el saldo ya vienen rebajados;
    # total_original es lo que se cargo antes de ellas.
    notas_vigentes = [nota for nota in compra.notas_credito.all() if nota.estado == 'vigente']
    monto_notas = sum((nota.monto for nota in notas_vigentes), Decimal('0'))
    data['monto_notas_credito'] = str(monto_notas)
    data['total_original'] = str(compra.total + monto_notas)
    # Factura anulada: quien, cuando y por que (ver compras_anulacion.py).
    data['anulacion'] = compras_anulacion.ultima_anulacion(compra)
    if incluir_detalle:
        data['notas_credito'] = [_serialize_nota_credito_compra(nota) for nota in compra.notas_credito.all()]
        data['detalles'] = [
            {
                'id': detalle.id,
                'ingrediente_id': detalle.ingrediente_id,
                'ingrediente_nombre': detalle.ingrediente.nombre,
                'unidad_medida': detalle.ingrediente.unidad_medida,
                'cantidad': str(detalle.cantidad),
                'costo_unitario': str(detalle.costo_unitario),
                'subtotal': str(detalle.subtotal),
            }
            for detalle in compra.detalles.select_related('ingrediente').all()
        ]
        data['abonos'] = [
            _serialize_abono_compra(abono) for abono in compra.abonos.select_related('metodo_pago').order_by('fecha_pago')
        ]
    return data


def _finalizar_estado_pago_compra(compra):
    """
    Deja lista la cuenta por pagar de una VGCompra recien creada: el saldo pendiente
    arranca en el total del lote (nadie ha abonado todavia) y el estado de pago en
    'pendiente' — salvo un lote en cero, que no genera deuda real. Se llama al final de
    cada flujo que crea una VGCompra (alta manual, importacion por Excel, carga por
    lote), una vez que compra.total ya quedo calculado.
    """
    compra.saldo_pendiente = compra.total
    compra.estado_pago = 'pagada' if compra.total <= 0 else 'pendiente'
    compra.save(update_fields=['saldo_pendiente', 'estado_pago'])


def admin_compras_view(request):
    """
    Historial completo de lotes de compra (VGCompra): de qué proveedor/factura vino cada
    carga de inventario. A diferencia de compra_detail_view (que también usa Cuentas por
    Pagar y por eso queda abierto a admin/contador), este historial completo es la
    tarjeta "Historial de compras" del Panel Analista, restringida a dueño/contador.
    """
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_owner_or_contador_user(request.user):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para ver el historial de compras.'}, status=401)

    compras = VGCompra.objects.select_related('creado_por').prefetch_related('detalles').order_by('-fecha_creacion')
    return _auth_response({
        'ok': True,
        'compras': [_serialize_compra(compra, incluir_detalle=True) for compra in compras[:200]],
    })


def compra_detail_view(request, compra_id):
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    try:
        compra = VGCompra.objects.select_related('creado_por').prefetch_related('detalles__ingrediente', 'notas_credito__creado_por').get(pk=compra_id)
    except VGCompra.DoesNotExist:
        return _auth_response({'ok': False, 'message': 'El lote de compra no existe.'}, status=404)

    return _auth_response({'ok': True, 'compra': _serialize_compra(compra, incluir_detalle=True)})


@csrf_exempt
def admin_users_view(request):
    if request.method not in ['GET', 'POST']:
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    if request.method == 'GET':
        roles = VGRol.objects.order_by('nombre_role')
        users = VGUsuario.objects.select_related('id_role').order_by('username')
        return _auth_response({
            'ok': True,
            'roles': [_serialize_role(role) for role in roles],
            'users': [_serialize_user(user) for user in users],
        })

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    action = str(data.get('action', '')).strip().lower()

    if action == 'delete':
        user_id = data.get('id')
        try:
            target_user = VGUsuario.objects.get(pk=int(user_id))
        except (ValueError, TypeError, VGUsuario.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'El usuario a eliminar no existe.'}, status=400)

        if target_user.id == request.user.id:
            return _auth_response({'ok': False, 'message': 'No puedes eliminar tu propio usuario.'}, status=400)

        target_user.delete()
        return _auth_response({'ok': True, 'message': 'Usuario eliminado correctamente.'})

    if action not in {'create', 'update'}:
        return _auth_response({'ok': False, 'message': 'Accion de usuarios inválida.'}, status=400)

    username = str(data.get('username', '')).strip()
    cedula = str(data.get('cedula', '')).strip()
    password = str(data.get('password', '') or '')
    first_name = str(data.get('first_name', '') or '').strip()
    last_name = str(data.get('last_name', '') or '').strip()
    email = str(data.get('email', '') or '').strip()
    telefono = str(data.get('telefono', '') or '').strip()
    fecha_nacimiento = data.get('fecha_nacimiento') or None
    role_id = data.get('role_id')
    is_active = bool(data.get('is_active', True))

    if not username:
        return _auth_response({'ok': False, 'message': 'El nombre de usuario es obligatorio.'}, status=400)
    if not cedula:
        return _auth_response({'ok': False, 'message': 'La cédula es obligatoria.'}, status=400)
    if action == 'create' and not password:
        return _auth_response({'ok': False, 'message': 'La contraseña es obligatoria para crear el usuario.'}, status=400)

    role = None
    if role_id not in [None, '']:
        try:
            role = VGRol.objects.get(pk=int(role_id))
        except (ValueError, TypeError, VGRol.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'El rol seleccionado no existe.'}, status=400)

    target_user = None
    if action == 'update':
        user_id = data.get('id')
        try:
            target_user = VGUsuario.objects.get(pk=int(user_id))
        except (ValueError, TypeError, VGUsuario.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'El usuario a editar no existe.'}, status=400)

    username_query = VGUsuario.objects.filter(username__iexact=username)
    cedula_query = VGUsuario.objects.filter(cedula__iexact=cedula)
    if target_user is not None:
        username_query = username_query.exclude(pk=target_user.pk)
        cedula_query = cedula_query.exclude(pk=target_user.pk)

    if username_query.exists():
        return _auth_response({'ok': False, 'message': 'Ya existe un usuario con ese nombre.'}, status=400)
    if cedula_query.exists():
        return _auth_response({'ok': False, 'message': 'Ya existe un usuario con esa cédula.'}, status=400)

    role_name = str(role.nombre_role if role else '').strip().lower()
    should_be_staff = role_name == 'administrador'

    if action == 'create':
        target_user = VGUsuario.objects.create_user(
            username=username,
            password=password,
            cedula=cedula,
            first_name=first_name,
            last_name=last_name,
            email=email,
            telefono=telefono,
            fecha_nacimiento=fecha_nacimiento or None,
            id_role=role,
            is_active=is_active,
            is_staff=should_be_staff,
        )
        message = 'Usuario creado correctamente.'
    else:
        target_user.username = username
        target_user.cedula = cedula
        target_user.first_name = first_name
        target_user.last_name = last_name
        target_user.email = email
        target_user.telefono = telefono
        target_user.fecha_nacimiento = fecha_nacimiento or None
        target_user.id_role = role
        target_user.is_active = is_active
        target_user.is_staff = should_be_staff or target_user.is_superuser
        if password:
            target_user.set_password(password)
        target_user.save()
        message = 'Usuario actualizado correctamente.'

    return _auth_response({
        'ok': True,
        'message': message,
        'user': _serialize_user(target_user),
    }, status=201 if action == 'create' else 200)


def _serialize_mesa(mesa):
    return MesaSerializer(mesa).data


@csrf_exempt
def admin_mesas_view(request):
    if request.method not in ['GET', 'POST']:
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    if request.method == 'GET':
        mesas = VGMesa.objects.all().order_by('numero')
        return _auth_response({
            'ok': True,
            'mesas': [_serialize_mesa(mesa) for mesa in mesas],
            'estados': [{'value': value, 'label': label} for value, label in VGMesa.ESTADOS],
        })

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    action = str(data.get('action', '')).strip().lower()

    if action == 'delete':
        mesa_id = data.get('id')
        try:
            mesa = VGMesa.objects.get(pk=int(mesa_id))
        except (ValueError, TypeError, VGMesa.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'La mesa a eliminar no existe.'}, status=400)

        mesa.delete()
        return _auth_response({'ok': True, 'message': 'Mesa eliminada correctamente.'})

    if action not in {'create', 'update'}:
        return _auth_response({'ok': False, 'message': 'Accion de mesas invalida.'}, status=400)

    numero = data.get('numero')
    capacidad = data.get('capacidad')
    ubicacion = str(data.get('ubicacion', '') or '').strip()
    estado = str(data.get('estado', '') or 'libre').strip().lower()

    try:
        numero = int(numero)
        if numero <= 0:
            raise ValueError
    except (TypeError, ValueError):
        return _auth_response({'ok': False, 'message': 'El número de mesa debe ser un entero positivo.'}, status=400)

    if capacidad in [None, '']:
        capacidad = 4
    try:
        capacidad = int(capacidad)
        if capacidad <= 0:
            raise ValueError
    except (TypeError, ValueError):
        return _auth_response({'ok': False, 'message': 'La capacidad debe ser un entero positivo.'}, status=400)

    valid_estados = {value for value, _ in VGMesa.ESTADOS}
    if estado not in valid_estados:
        return _auth_response({'ok': False, 'message': 'El estado de la mesa no es válido.'}, status=400)

    mesa = None
    if action == 'update':
        mesa_id = data.get('id')
        try:
            mesa = VGMesa.objects.get(pk=int(mesa_id))
        except (ValueError, TypeError, VGMesa.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'La mesa a editar no existe.'}, status=400)

    numero_query = VGMesa.objects.filter(numero=numero)
    if mesa is not None:
        numero_query = numero_query.exclude(pk=mesa.pk)
    if numero_query.exists():
        return _auth_response({'ok': False, 'message': 'Ya existe una mesa con ese número.'}, status=400)

    if action == 'create':
        mesa = VGMesa.objects.create(
            numero=numero,
            capacidad=capacidad,
            ubicacion=ubicacion,
            estado=estado,
            creado_por=request.user,
        )
        message = 'Mesa creada correctamente.'
    else:
        mesa.numero = numero
        mesa.capacidad = capacidad
        mesa.ubicacion = ubicacion
        mesa.estado = estado
        mesa.actualizado_por = request.user
        mesa.save()
        message = 'Mesa actualizada correctamente.'

    return _auth_response({
        'ok': True,
        'message': message,
        'mesa': _serialize_mesa(mesa),
    }, status=201 if action == 'create' else 200)


def _serialize_categoria_impresora(categoria):
    return {
        'id': categoria.id,
        'nombre': categoria.nombre,
        'ip_impresora': categoria.ip_impresora,
        'puerto_impresora': categoria.puerto_impresora,
        'ip_impresora_secundaria': categoria.ip_impresora_secundaria,
        'puerto_impresora_secundaria': categoria.puerto_impresora_secundaria,
        'arma_plato_automatico': categoria.arma_plato_automatico,
        'prioridad_comanda': categoria.prioridad_comanda,
        'no_requiere_cocina': categoria.no_requiere_cocina,
    }


@csrf_exempt
def admin_categorias_view(request):
    """
    Asigna qué impresora térmica (IP:puerto en la LAN) imprime las comandas de cada
    categoría — la primaria (ticket completo) y, opcionalmente, una secundaria (copia
    reducida, ver impresion_termica._build_ticket_secundario_bytes). También activa
    arma_plato_automatico por categoría (ver NewOrderPage/EditOrderPage).
    """
    if request.method not in ['GET', 'POST']:
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_owner_or_contador_user(request.user):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para configurar las impresoras.'}, status=401)

    if request.method == 'GET':
        categorias = VGCategoriaProducto.objects.order_by('nombre')
        return _auth_response({
            'ok': True,
            'categorias': [_serialize_categoria_impresora(categoria) for categoria in categorias],
        })

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    action = str(data.get('action', '')).strip().lower()
    if action != 'update':
        return _auth_response({'ok': False, 'message': 'Accion de categorias invalida.'}, status=400)

    categoria_id = data.get('id')
    try:
        categoria = VGCategoriaProducto.objects.get(pk=int(categoria_id))
    except (ValueError, TypeError, VGCategoriaProducto.DoesNotExist):
        return _auth_response({'ok': False, 'message': 'La categoría no existe.'}, status=400)

    ip_impresora = str(data.get('ip_impresora', '') or '').strip()
    if ip_impresora:
        try:
            ipaddress.ip_address(ip_impresora)
        except ValueError:
            return _auth_response({'ok': False, 'message': 'La IP de la impresora no es válida.'}, status=400)

    puerto_raw = data.get('puerto_impresora', categoria.puerto_impresora)
    try:
        puerto_impresora = int(puerto_raw)
    except (TypeError, ValueError):
        return _auth_response({'ok': False, 'message': 'El puerto de la impresora no es válido.'}, status=400)
    if not (1 <= puerto_impresora <= 65535):
        return _auth_response({'ok': False, 'message': 'El puerto debe estar entre 1 y 65535.'}, status=400)

    ip_impresora_secundaria = str(data.get('ip_impresora_secundaria', '') or '').strip()
    if ip_impresora_secundaria:
        try:
            ipaddress.ip_address(ip_impresora_secundaria)
        except ValueError:
            return _auth_response({'ok': False, 'message': 'La IP de la impresora secundaria no es válida.'}, status=400)

    puerto_secundario_raw = data.get('puerto_impresora_secundaria', categoria.puerto_impresora_secundaria)
    try:
        puerto_impresora_secundaria = int(puerto_secundario_raw)
    except (TypeError, ValueError):
        return _auth_response({'ok': False, 'message': 'El puerto de la impresora secundaria no es válido.'}, status=400)
    if not (1 <= puerto_impresora_secundaria <= 65535):
        return _auth_response({'ok': False, 'message': 'El puerto secundario debe estar entre 1 y 65535.'}, status=400)

    categoria.ip_impresora = ip_impresora
    categoria.puerto_impresora = puerto_impresora
    categoria.ip_impresora_secundaria = ip_impresora_secundaria
    categoria.puerto_impresora_secundaria = puerto_impresora_secundaria
    categoria.arma_plato_automatico = bool(data.get('arma_plato_automatico', categoria.arma_plato_automatico))
    categoria.prioridad_comanda = bool(data.get('prioridad_comanda', categoria.prioridad_comanda))
    categoria.no_requiere_cocina = bool(data.get('no_requiere_cocina', categoria.no_requiere_cocina))
    categoria.actualizado_por = request.user
    categoria.save(update_fields=[
        'ip_impresora', 'puerto_impresora',
        'ip_impresora_secundaria', 'puerto_impresora_secundaria',
        'arma_plato_automatico', 'prioridad_comanda', 'no_requiere_cocina', 'actualizado_por', 'fecha_actualizacion',
    ])

    return _auth_response({
        'ok': True,
        'message': 'Impresora asignada correctamente.',
        'categoria': _serialize_categoria_impresora(categoria),
    })


def _serialize_impresora_caja(config):
    return {
        'ip': config.ip if config else '',
        'puerto': config.puerto if config else 515,
        'cola': config.cola if config else '',
        'activo': config.activo if config else False,
    }


@csrf_exempt
def admin_impresora_caja_view(request):
    """
    Configura la impresora de caja (recibo del cliente al cobrar) — no es por categoría
    como las de cocina, es una sola impresora USB compartida vía LPD desde la PC de caja
    (ver impresion_lpd.py). Fila única (singleton): siempre se lee/edita la primera.
    """
    if request.method not in ['GET', 'POST']:
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_owner_or_contador_user(request.user):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para configurar las impresoras.'}, status=401)

    if request.method == 'GET':
        return _auth_response({'ok': True, 'impresora_caja': _serialize_impresora_caja(VGImpresoraCaja.obtener_config())})

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    ip = str(data.get('ip', '') or '').strip()
    if ip:
        try:
            ipaddress.ip_address(ip)
        except ValueError:
            return _auth_response({'ok': False, 'message': 'La IP de la impresora no es válida.'}, status=400)

    try:
        puerto = int(data.get('puerto', 515))
    except (TypeError, ValueError):
        return _auth_response({'ok': False, 'message': 'El puerto no es válido.'}, status=400)
    if not (1 <= puerto <= 65535):
        return _auth_response({'ok': False, 'message': 'El puerto debe estar entre 1 y 65535.'}, status=400)

    cola = str(data.get('cola', '') or '').strip()
    activo = bool(data.get('activo'))

    if activo and (not ip or not cola):
        return _auth_response(
            {'ok': False, 'message': 'Para activar la impresora de caja necesitas indicar IP y nombre de cola.'},
            status=400,
        )

    config = VGImpresoraCaja.obtener_config()
    if config is None:
        config = VGImpresoraCaja(creado_por=request.user)
    config.ip = ip
    config.puerto = puerto
    config.cola = cola
    config.activo = activo
    config.actualizado_por = request.user
    config.save()

    return _auth_response({
        'ok': True,
        'message': 'Impresora de caja guardada correctamente.',
        'impresora_caja': _serialize_impresora_caja(config),
    })


ALLOWED_PRODUCT_IMAGE_EXTENSIONS = {'jpg', 'jpeg', 'png', 'webp', 'gif'}
MAX_PRODUCT_IMAGE_SIZE_BYTES = 5 * 1024 * 1024


def _save_product_image(uploaded_file):
    safe_name = get_valid_filename(uploaded_file.name)
    extension = safe_name.rsplit('.', 1)[-1].lower() if '.' in safe_name else ''
    if extension not in ALLOWED_PRODUCT_IMAGE_EXTENSIONS:
        raise ValueError('Formato de imagen no permitido. Usa JPG, PNG, WEBP o GIF.')
    if uploaded_file.size > MAX_PRODUCT_IMAGE_SIZE_BYTES:
        raise ValueError('La imagen no debe superar los 5MB.')

    # default_storage.save agrega un sufijo automaticamente si el nombre ya existe,
    # asi que dos productos nunca pueden pisarse el archivo de imagen entre si.
    saved_path = default_storage.save(f'productos/{safe_name}', uploaded_file)
    return default_storage.url(saved_path)


def _delete_product_image(image_url):
    if not image_url:
        return

    relative_path = image_url
    media_url = settings.MEDIA_URL or '/media/'
    if relative_path.startswith(media_url):
        relative_path = relative_path[len(media_url):]

    try:
        if default_storage.exists(relative_path):
            default_storage.delete(relative_path)
    except Exception:
        pass


def _product_image_url(product):
    """
    URL publica de la imagen del producto, con la fecha de actualizacion como
    query param. El endpoint es siempre /api/productos/<id>/imagen/ sin importar
    el archivo real, asi que sin este "cache-bust" el navegador (y el
    Cache-Control de product_image_view) siguen sirviendo la imagen vieja
    despues de reemplazarla.
    """
    if not product.imagen_url:
        return ''
    version = int(product.fecha_actualizacion.timestamp()) if product.fecha_actualizacion else 0
    return f'/api/productos/{product.id}/imagen/?v={version}'


def _serialize_product_category(category):
    return {
        'id': category.id,
        'nombre': category.nombre,
    }


def _serialize_product(product):
    return {
        'id': product.id,
        'nombre': product.nombre,
        'descripcion': product.descripcion,
        'categoria_id': product.categoria_id,
        'categoria_nombre': product.categoria.nombre if product.categoria else '',
        'precio_venta': str(product.precio_venta),
        'costo_estimado': str(product.costo_estimado) if product.costo_estimado is not None else '',
        'margen_ganancia_pct': str(product.margen_ganancia_pct) if product.margen_ganancia_pct is not None else '',
        'disponible': product.disponible,
        'venta_por_peso': product.venta_por_peso,
        'tiempo_preparacion_min': product.tiempo_preparacion_min,
        'imagen_url': _product_image_url(product),
        'receta_vinculada_id': product.receta_vinculada_id,
        'receta_vinculada_nombre': product.receta_vinculada.nombre if product.receta_vinculada_id else '',
        'subreceta_vinculada_id': product.subreceta_vinculada_id,
        'subreceta_vinculada_nombre': product.subreceta_vinculada.nombre if product.subreceta_vinculada_id else '',
        'ingredientes': [_serialize_recipe_component(component) for component in product.receta.all()],
        'grupos_opciones': [
            {
                'id': grupo.id,
                'nombre': grupo.nombre,
                'obligatorio': grupo.obligatorio,
                'seleccion_multiple': grupo.seleccion_multiple,
                'categoria_opciones_id': grupo.categoria_opciones_id,
                'categoria_opciones_nombre': grupo.categoria_opciones.nombre if grupo.categoria_opciones_id else '',
                'maximo_selecciones': grupo.maximo_selecciones,
                'peso_minimo_selecciones_gramos': grupo.peso_minimo_selecciones_gramos,
                'maximo_selecciones_desde_peso': grupo.maximo_selecciones_desde_peso,
                'gramos_base_racion': grupo.gramos_base_racion,
                'opciones': [
                    {
                        'id': opcion.id,
                        'preparacion_id': opcion.preparacion_id,
                        'preparacion_nombre': opcion.preparacion.nombre,
                        'precio_adicional': str(opcion.precio_adicional),
                    }
                    for opcion in grupo.opciones.all()
                ],
                'raciones_por_tamano': [
                    {
                        'id': fila.id,
                        'tramo_peso': fila.tramo_peso_gramos,
                        'producto_id': fila.producto_id,
                        'producto_nombre': fila.producto.nombre,
                        'cantidad': str(fila.cantidad),
                        'unidad_porcion': fila.unidad_porcion,
                    }
                    for fila in grupo.raciones_por_tamano.all()
                ],
            }
            for grupo in product.grupos_opciones.all()
        ],
    }


def _resolve_media_path_from_url(image_url):
    if not image_url:
        return None

    media_url = settings.MEDIA_URL or '/media/'
    if not image_url.startswith(media_url):
        return None

    relative_path = image_url[len(media_url):].lstrip('/')
    media_root = Path(settings.MEDIA_ROOT).resolve()
    candidate = (media_root / relative_path).resolve()

    if media_root not in candidate.parents and candidate != media_root:
        return None
    return candidate


def product_image_view(request, product_id):
    try:
        product = VGProducto.objects.get(pk=int(product_id))
    except (ValueError, TypeError, VGProducto.DoesNotExist):
        raise Http404('Producto no encontrado.')

    file_path = _resolve_media_path_from_url(product.imagen_url)
    if file_path is None or not file_path.is_file():
        raise Http404('Imagen no disponible.')

    content_type, _ = mimetypes.guess_type(str(file_path))
    response = FileResponse(file_path.open('rb'), content_type=content_type or 'application/octet-stream')
    response['Cache-Control'] = 'public, max-age=3600'
    return response


def _parse_grupos_opciones(raw_grupos, venta_por_peso=True):
    """
    Valida el payload de grupos de opciones de un producto (ver admin_products_view). Cada
    grupo es de uno de dos tipos:

    - Curado (de siempre): {"nombre": str, "obligatorio": bool, "seleccion_multiple": bool,
      "opciones": [{"preparacion_id": int, "precio_adicional": str}, ...]}. Cada opción se
      apoya en una VGPreparacion ya existente, curada a mano por el analista (ej. Arepas o
      Casabe).
    - Dinámico: {"nombre": str, "categoria_opciones_id": int, "maximo_selecciones": int|null,
      "raciones_por_tamano": [{"tramo_peso": int, "producto_id": int, "cantidad": str}, ...]}.
      Con filas en la tabla, se ofrecen los productos configurados que siguen disponibles
      en la categoría. Con la tabla vacía, se ofrece toda la categoría. Estos grupos nunca
      bloquean el pedido (obligatorio se fuerza a False) y siempre permiten varias
      selecciones hasta maximo_selecciones (seleccion_multiple se fuerza a True) — ver el
      acuerdo con el usuario: "el cliente a veces no va a querer el acompañante".
      raciones_por_tamano es opcional: la tabla de referencia física de VGGrupoOpcionRacionPorTamano
      (ver ese modelo) — cuánto de un producto acompañante específico corresponde a cada tramo
      de peso del plato principal. Vacía = el grupo sigue el comportamiento de siempre
      (gramos_base_racion o escalado a la par del plato).

    Ambos tipos aceptan "gramos_base_racion": int|null — ver VGGrupoOpcionProducto.gramos_base_racion.

    Devuelve (grupos_parseados, error_message); cada grupo curado trae sus opciones ya
    resueltas a objetos VGPreparacion, y cada fila de raciones_por_tamano trae su producto ya
    resuelto a un objeto VGProducto, listos para crear en bulk.
    """
    if not isinstance(raw_grupos, list):
        return None, 'Formato inválido de grupos de opciones.'

    preparacion_ids = set()
    categoria_ids = set()
    racion_producto_ids = set()
    parsed_grupos = []
    for grupo_index, grupo in enumerate(raw_grupos, start=1):
        if not isinstance(grupo, dict):
            return None, f'El grupo de opciones #{grupo_index} tiene formato inválido.'
        nombre = str(grupo.get('nombre', '') or '').strip()
        if not nombre:
            return None, f'El grupo de opciones #{grupo_index} necesita un nombre.'

        gramos_base_racion = None
        gramos_base_racion_raw = grupo.get('gramos_base_racion')
        if gramos_base_racion_raw not in [None, '']:
            try:
                gramos_base_racion = int(gramos_base_racion_raw)
            except (TypeError, ValueError):
                return None, f'Los gramos por ración del grupo "{nombre}" no son válidos.'
            if gramos_base_racion <= 0:
                return None, f'Los gramos por ración del grupo "{nombre}" deben ser mayores a cero.'

        categoria_opciones_id = grupo.get('categoria_opciones_id')
        peso_minimo = grupo.get('peso_minimo_selecciones_gramos')
        maximo_desde_peso = grupo.get('maximo_selecciones_desde_peso')
        if peso_minimo not in (None, '') or maximo_desde_peso not in (None, ''):
            if not venta_por_peso or categoria_opciones_id in (None, ''):
                return None, f'El límite por peso de "{nombre}" requiere un grupo dinámico de un producto por peso.'
            try:
                peso_minimo = int(str(peso_minimo))
                maximo_desde_peso = int(str(maximo_desde_peso))
            except ValueError:
                return None, f'Indica el peso mínimo y el máximo de opciones de "{nombre}" con números enteros.'
            if not (1 <= peso_minimo <= 2147483647 and 1 <= maximo_desde_peso <= 32767):
                return None, f'El peso mínimo y el máximo de opciones de "{nombre}" deben ser positivos y válidos.'
        else:
            peso_minimo = maximo_desde_peso = None
        if categoria_opciones_id not in [None, '']:
            try:
                categoria_opciones_id = int(categoria_opciones_id)
            except (TypeError, ValueError):
                return None, f'La categoría de opciones del grupo "{nombre}" no es válida.'

            maximo_selecciones = None
            maximo_raw = grupo.get('maximo_selecciones')
            if maximo_raw not in [None, '']:
                try:
                    maximo_selecciones = int(maximo_raw)
                except (TypeError, ValueError):
                    return None, f'El máximo de selecciones del grupo "{nombre}" no es válido.'
                if maximo_selecciones <= 0:
                    return None, f'El máximo de selecciones del grupo "{nombre}" debe ser mayor a cero.'

            raw_raciones = grupo.get('raciones_por_tamano') or []
            if not isinstance(raw_raciones, list):
                return None, f'La tabla de raciones por tamaño del grupo "{nombre}" tiene formato inválido.'
            parsed_raciones = []
            tramos_vistos = set()
            for racion_index, fila in enumerate(raw_raciones, start=1):
                if not isinstance(fila, dict):
                    return None, f'La fila #{racion_index} de raciones por tamaño de "{nombre}" tiene formato inválido.'
                unidad_porcion = fila.get('unidad_porcion', '')
                if unidad_porcion not in ('', 'g', 'u'):
                    return None, f'La unidad de la fila #{racion_index} de "{nombre}" no es válida.'
                try:
                    tramo_peso_gramos = 1 if not venta_por_peso and unidad_porcion else int(fila.get('tramo_peso'))
                except (TypeError, ValueError):
                    return None, f'El tamaño de la fila #{racion_index} de raciones por tamaño de "{nombre}" no es válido.'
                if tramo_peso_gramos <= 0:
                    return None, f'El tamaño de la fila #{racion_index} de raciones por tamaño de "{nombre}" debe ser mayor a cero.'
                try:
                    fila_producto_id = int(fila.get('producto_id'))
                except (TypeError, ValueError):
                    return None, f'El producto de la fila #{racion_index} de raciones por tamaño de "{nombre}" no es válido.'
                try:
                    cantidad = Decimal(str(fila.get('cantidad', '') or ''))
                except InvalidOperation:
                    return None, f'La cantidad de la fila #{racion_index} de raciones por tamaño de "{nombre}" no es válida.'
                if not cantidad.is_finite() or cantidad <= 0:
                    return None, f'La cantidad de la fila #{racion_index} de raciones por tamaño de "{nombre}" debe ser mayor a cero.'
                par_tramo_producto = (tramo_peso_gramos, fila_producto_id)
                if par_tramo_producto in tramos_vistos:
                    return None, f'El grupo "{nombre}" tiene dos filas de raciones por tamaño repetidas (mismo producto y tamaño).'
                tramos_vistos.add(par_tramo_producto)
                parsed_raciones.append({
                    'tramo_peso_gramos': tramo_peso_gramos,
                    'producto_id': fila_producto_id,
                    'cantidad': cantidad,
                    'unidad_porcion': unidad_porcion,
                })
                racion_producto_ids.add(fila_producto_id)

            categoria_ids.add(categoria_opciones_id)
            parsed_grupos.append({
                'nombre': nombre,
                'obligatorio': False,
                'seleccion_multiple': True,
                'categoria_opciones_id': categoria_opciones_id,
                'maximo_selecciones': maximo_selecciones,
                'peso_minimo_selecciones_gramos': peso_minimo,
                'maximo_selecciones_desde_peso': maximo_desde_peso,
                'gramos_base_racion': gramos_base_racion,
                'opciones': [],
                'raciones_por_tamano': parsed_raciones,
            })
            continue

        obligatorio = bool(grupo.get('obligatorio', True))
        seleccion_multiple = bool(grupo.get('seleccion_multiple', False))
        raw_opciones = grupo.get('opciones') or []
        if not isinstance(raw_opciones, list) or not raw_opciones:
            return None, f'El grupo "{nombre}" necesita al menos una opción.'

        parsed_opciones = []
        for opcion in raw_opciones:
            if not isinstance(opcion, dict):
                return None, f'Una opción del grupo "{nombre}" tiene formato inválido.'
            try:
                preparacion_id = int(opcion.get('preparacion_id'))
            except (TypeError, ValueError):
                return None, f'Una opción del grupo "{nombre}" no tiene una subreceta válida.'
            try:
                precio_adicional = Decimal(str(opcion.get('precio_adicional', '0') or '0'))
            except InvalidOperation:
                return None, f'El precio de una opción del grupo "{nombre}" no es válido.'
            if precio_adicional < 0:
                return None, f'El precio de una opción del grupo "{nombre}" no puede ser negativo.'
            parsed_opciones.append({'preparacion_id': preparacion_id, 'precio_adicional': precio_adicional})
            preparacion_ids.add(preparacion_id)

        parsed_grupos.append({
            'nombre': nombre,
            'obligatorio': obligatorio,
            'seleccion_multiple': seleccion_multiple,
            'categoria_opciones_id': None,
            'maximo_selecciones': None,
            'gramos_base_racion': gramos_base_racion,
            'opciones': parsed_opciones,
            'raciones_por_tamano': [],
        })

    preparaciones_map = {
        preparacion.id: preparacion for preparacion in VGPreparacion.objects.filter(id__in=preparacion_ids)
    }
    for grupo in parsed_grupos:
        for opcion in grupo['opciones']:
            preparacion = preparaciones_map.get(opcion['preparacion_id'])
            if preparacion is None:
                return None, f'Una de las subrecetas elegidas para "{grupo["nombre"]}" no existe.'
            opcion['preparacion'] = preparacion

    if categoria_ids:
        categorias_map = {
            categoria.id: categoria for categoria in VGCategoriaProducto.objects.filter(id__in=categoria_ids)
        }
        for grupo in parsed_grupos:
            if grupo['categoria_opciones_id'] is not None and grupo['categoria_opciones_id'] not in categorias_map:
                return None, f'La categoría de opciones del grupo "{grupo["nombre"]}" no existe.'

    if racion_producto_ids:
        racion_productos_map = {
            producto.id: producto for producto in VGProducto.objects.filter(id__in=racion_producto_ids)
        }
        for grupo in parsed_grupos:
            for fila in grupo['raciones_por_tamano']:
                producto = racion_productos_map.get(fila['producto_id'])
                if producto is None:
                    return None, f'Uno de los productos de la tabla de raciones por tamaño de "{grupo["nombre"]}" no existe.'
                fila['producto'] = producto

    return parsed_grupos, None


@csrf_exempt
def admin_products_view(request):
    if request.method not in ['GET', 'POST']:
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    if request.method == 'GET':
        VGCategoriaProducto.objects.get_or_create(
            nombre='Otros',
            defaults={'descripcion': 'Productos que no encajan en ninguna otra categoría.'},
        )
        categories = VGCategoriaProducto.objects.exclude(nombre__iexact='Recetas').order_by('nombre')
        products = (
            VGProducto.objects.exclude(categoria__nombre__iexact='Recetas')
            .select_related('categoria', 'receta_vinculada', 'subreceta_vinculada')
            .prefetch_related(
                'receta__ingrediente', 'receta__preparacion',
                'receta_vinculada__receta', 'subreceta_vinculada__componentes',
                'grupos_opciones__opciones__preparacion', 'grupos_opciones__categoria_opciones',
                'grupos_opciones__raciones_por_tamano__producto',
            )
            .order_by('nombre')
        )
        preparation_cost_map = _load_preparation_cost_map()
        config_costeo = VGConfiguracionCosteo.obtener_config()
        # Costo de receta de cada producto, EN VIVO y sin margen de produccion (la columna "Costo"
        # de la lista): lo que cuesta la receta, subreceta o ingrediente anclado al producto con los
        # costos de hoy. `tiene_receta` distingue "sin receta" de una receta cuyo costo da cero.
        ingredient_costs_vivos = {
            row['id']: _costo_unitario_efectivo(row['costo_unitario'], row['precio_compra'], row['peso_real'])
            for row in VGIngrediente.objects.values('id', 'costo_unitario', 'precio_compra', 'peso_real')
        }
        config_sin_rendimiento = SimpleNamespace(rendimiento_receta_pct=Decimal('0'))
        components_by_preparation, _rendimientos = _load_preparation_structure()
        nombres_ingredientes = dict(VGIngrediente.objects.values_list('id', 'nombre'))
        # Segunda columna: el mismo costo con el margen de produccion sumado (igual que el "costo a
        # tomar" del reporte de margen, que lo aplica a todos los productos, tambien a los de subreceta).
        factor_produccion = Decimal('1') + (config_costeo.rendimiento_receta_pct or Decimal('0')) / Decimal('100')
        productos_serializados = []
        for product in products:
            data_producto = _serialize_product(product)
            data_producto['tiene_receta'] = bool(_product_recipe_components(product))
            data_producto['ingredientes_sin_costo'] = _ingredientes_sin_costo_de_producto(
                product, ingredient_costs_vivos, components_by_preparation, nombres_ingredientes,
            )
            costo_receta = _compute_product_unit_cost(
                product, ingredient_costs_vivos, preparation_cost_map, config_sin_rendimiento,
            )
            data_producto['costo_receta'] = str(costo_receta.quantize(Decimal('0.0001')))
            data_producto['motivo_bloqueo_venta'] = _motivo_bloqueo_venta(product, costo_receta, data_producto['tiene_receta'])
            data_producto['costo_con_margen_produccion'] = str((costo_receta * factor_produccion).quantize(Decimal('0.0001')))
            productos_serializados.append(data_producto)
        ingredients = list(
            VGIngrediente.objects.all().order_by('nombre').values('id', 'nombre', 'unidad_medida', 'stock_actual', 'costo_unitario')
        )
        recetas = [
            {
                'id': receta.id,
                'nombre': receta.nombre,
                'costo_unitario_calculado': str(
                    _compute_product_recipe_cost(receta, preparation_cost_map, config_costeo).quantize(Decimal('0.01'))
                ),
            }
            for receta in (
                VGProducto.objects.filter(categoria__nombre__iexact='Recetas')
                .prefetch_related('receta__ingrediente', 'receta__preparacion')
                .order_by('nombre')
            )
        ]
        subrecetas = [
            {
                'id': preparation['id'],
                'nombre': preparation['nombre'],
                'bloqueada': preparation['bloqueada'],
                # 6 decimales, no 2 — ver comentario equivalente más arriba (mismo motivo).
                # Tambien las bloqueadas: se ocultan sus ingredientes, no lo que cuesta usarla.
                'costo_unitario_calculado': str(
                    preparation_cost_map.get(preparation['id'], {'costo_unitario': Decimal('0')})['costo_unitario']
                    .quantize(Decimal('0.000001'))
                ),
            }
            for preparation in VGPreparacion.objects.order_by('nombre').values('id', 'nombre', 'bloqueada')
        ]
        return _auth_response({
            'ok': True,
            'products': productos_serializados,
            'categories': [_serialize_product_category(category) for category in categories],
            'recetas': recetas,
            'subrecetas': subrecetas,
            'ingredients': ingredients,
            'configuracion_costeo': {
                'rendimiento_receta_pct': str(config_costeo.rendimiento_receta_pct),
                'margen_ganancia_defecto_pct': str(config_costeo.margen_ganancia_defecto_pct),
            },
        })

    is_multipart = bool(request.content_type) and request.content_type.startswith('multipart/form-data')
    if is_multipart:
        data = request.POST
        uploaded_image = request.FILES.get('imagen')
    else:
        try:
            data = json.loads(request.body.decode('utf-8')) if request.body else {}
        except json.JSONDecodeError:
            return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)
        uploaded_image = None

    action = str(data.get('action', '')).strip().lower()

    if action == 'delete':
        product_id = data.get('id')
        try:
            product = VGProducto.objects.exclude(categoria__nombre__iexact='Recetas').get(pk=int(product_id))
        except (ValueError, TypeError, VGProducto.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'El producto a eliminar no existe.'}, status=400)

        _delete_product_image(product.imagen_url)
        product.delete()
        return _auth_response({'ok': True, 'message': 'Producto eliminado correctamente.'})

    if action not in {'create', 'update'}:
        return _auth_response({'ok': False, 'message': 'Accion de productos invalida.'}, status=400)

    nombre = str(data.get('nombre', '') or '').strip()
    descripcion = str(data.get('descripcion', '') or '').strip()
    categoria_id = data.get('categoria_id')
    precio_venta_raw = data.get('precio_venta')
    costo_estimado_raw = data.get('costo_estimado')
    disponible = str(data.get('disponible', 'true')).strip().lower() not in {'false', '0', ''}
    venta_por_peso = str(data.get('venta_por_peso', 'false')).strip().lower() not in {'false', '0', ''}
    tiempo_preparacion_raw = data.get('tiempo_preparacion_min') or 0

    if not nombre:
        return _auth_response({'ok': False, 'message': 'El nombre del producto es obligatorio.'}, status=400)

    if categoria_id in [None, '']:
        return _auth_response({'ok': False, 'message': 'Debes seleccionar una categoría para el producto.'}, status=400)
    try:
        categoria = VGCategoriaProducto.objects.exclude(nombre__iexact='Recetas').get(pk=int(categoria_id))
    except (ValueError, TypeError, VGCategoriaProducto.DoesNotExist):
        return _auth_response({'ok': False, 'message': 'La categoría seleccionada no existe.'}, status=400)

    try:
        precio_venta = Decimal(str(precio_venta_raw or '0'))
        if precio_venta < 0:
            raise InvalidOperation
    except InvalidOperation:
        return _auth_response({'ok': False, 'message': 'El precio de venta no es válido.'}, status=400)

    costo_estimado = None
    if costo_estimado_raw not in [None, '']:
        try:
            costo_estimado = Decimal(str(costo_estimado_raw))
            if costo_estimado < 0:
                raise InvalidOperation
        except InvalidOperation:
            return _auth_response({'ok': False, 'message': 'El costo estimado no es válido.'}, status=400)

    margen_ganancia_raw = data.get('margen_ganancia_pct')
    margen_ganancia_pct = None
    if margen_ganancia_raw not in [None, '']:
        try:
            margen_ganancia_pct = Decimal(str(margen_ganancia_raw))
            if margen_ganancia_pct < 0 or margen_ganancia_pct > Decimal('9999.99'):
                raise InvalidOperation
        except InvalidOperation:
            return _auth_response({'ok': False, 'message': 'El margen de ganancia debe estar entre 0 y 9999.99.'}, status=400)

    try:
        tiempo_preparacion = int(tiempo_preparacion_raw)
        if tiempo_preparacion < 0:
            raise ValueError
    except (TypeError, ValueError):
        return _auth_response({'ok': False, 'message': 'El tiempo de preparación no es válido.'}, status=400)

    vinculo_tipo = str(data.get('vinculo_tipo', '') or '').strip().lower()
    vinculo_id = data.get('vinculo_id')
    receta_vinculada = None
    subreceta_vinculada = None
    if vinculo_tipo == 'receta':
        try:
            receta_vinculada = VGProducto.objects.filter(categoria__nombre__iexact='Recetas').get(pk=int(vinculo_id))
        except (ValueError, TypeError, VGProducto.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'La receta seleccionada no existe.'}, status=400)
    elif vinculo_tipo == 'subreceta':
        try:
            subreceta_vinculada = VGPreparacion.objects.get(pk=int(vinculo_id))
        except (ValueError, TypeError, VGPreparacion.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'La subreceta seleccionada no existe.'}, status=400)

    componentes_raw = data.get('componentes')
    if is_multipart:
        try:
            componentes = json.loads(componentes_raw) if componentes_raw else []
        except json.JSONDecodeError:
            return _auth_response({'ok': False, 'message': 'Formato inválido de ingredientes del producto.'}, status=400)
    else:
        componentes = componentes_raw or []

    if venta_por_peso:
        # En un producto que se vende por peso, la cantidad real la define el mesero al
        # tomar el pedido (peso_gramos), no el analista de antemano — el descuento ya
        # escala solo con ese peso (ver peso_factor en _compute_pedido_ingredient_needs).
        # Si el analista no especifica cantidad, se asume 1:1 con el peso vendido: el
        # caso típico de un producto que ES el ingrediente crudo (ej. un corte de carne).
        for raw_component in componentes:
            if isinstance(raw_component, dict) and not raw_component.get('cantidad'):
                raw_component['cantidad'] = '1'
                raw_component['unidad'] = None

    parsed_components, error = _parse_recipe_components(componentes, require_at_least_one=False)
    if error:
        return _auth_response({'ok': False, 'message': error}, status=400)

    if parsed_components and (receta_vinculada is not None or subreceta_vinculada is not None):
        return _auth_response({
            'ok': False,
            'message': 'No puedes vincular una receta/subreceta y agregar ingredientes propios al mismo tiempo. Elige una sola opción.',
        }, status=400)

    resolved_components, error = _resolve_recipe_components_for_save(parsed_components)
    if error:
        return _auth_response({'ok': False, 'message': error}, status=400)

    grupos_opciones_raw = data.get('grupos_opciones')
    if is_multipart:
        try:
            grupos_opciones_data = json.loads(grupos_opciones_raw) if grupos_opciones_raw else []
        except json.JSONDecodeError:
            return _auth_response({'ok': False, 'message': 'Formato inválido de las opciones del producto.'}, status=400)
    else:
        grupos_opciones_data = grupos_opciones_raw or []

    parsed_grupos_opciones, error = _parse_grupos_opciones(grupos_opciones_data, venta_por_peso)
    if error:
        return _auth_response({'ok': False, 'message': error}, status=400)

    product = None
    if action == 'update':
        product_id = data.get('id')
        try:
            product = VGProducto.objects.exclude(categoria__nombre__iexact='Recetas').get(pk=int(product_id))
        except (ValueError, TypeError, VGProducto.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'El producto a editar no existe.'}, status=400)

    eliminar_imagen = str(data.get('eliminar_imagen', 'false')).strip().lower() in {'true', '1'}

    imagen_url = product.imagen_url if product else ''
    if uploaded_image is not None:
        try:
            new_imagen_url = _save_product_image(uploaded_image)
        except ValueError as error:
            return _auth_response({'ok': False, 'message': str(error)}, status=400)
        if product is not None:
            _delete_product_image(product.imagen_url)
        imagen_url = new_imagen_url
    elif eliminar_imagen and product is not None and product.imagen_url:
        _delete_product_image(product.imagen_url)
        imagen_url = ''

    with transaction.atomic():
        if action == 'create':
            product = VGProducto.objects.create(
                nombre=nombre,
                descripcion=descripcion,
                categoria=categoria,
                precio_venta=precio_venta,
                costo_estimado=costo_estimado,
                margen_ganancia_pct=margen_ganancia_pct,
                imagen_url=imagen_url,
                disponible=disponible,
                venta_por_peso=venta_por_peso,
                tiempo_preparacion_min=tiempo_preparacion,
                receta_vinculada=receta_vinculada,
                subreceta_vinculada=subreceta_vinculada,
                creado_por=request.user,
                actualizado_por=request.user,
            )
            message = 'Producto creado correctamente.'
        else:
            product.nombre = nombre
            product.descripcion = descripcion
            product.categoria = categoria
            product.precio_venta = precio_venta
            product.costo_estimado = costo_estimado
            product.margen_ganancia_pct = margen_ganancia_pct
            product.imagen_url = imagen_url
            product.disponible = disponible
            product.venta_por_peso = venta_por_peso
            product.tiempo_preparacion_min = tiempo_preparacion
            product.receta_vinculada = receta_vinculada
            product.subreceta_vinculada = subreceta_vinculada
            product.actualizado_por = request.user
            product.save()
            message = 'Producto actualizado correctamente.'

        product.receta.all().delete()
        VGRecetaProducto.objects.bulk_create([
            VGRecetaProducto(
                producto=product,
                ingrediente=row['ingrediente'],
                preparacion=row['preparacion'],
                cantidad_requerida=row['cantidad_requerida'],
            )
            for row in resolved_components
        ])

        product.grupos_opciones.all().delete()
        for orden, grupo_data in enumerate(parsed_grupos_opciones):
            grupo = VGGrupoOpcionProducto.objects.create(
                producto=product,
                nombre=grupo_data['nombre'],
                obligatorio=grupo_data['obligatorio'],
                seleccion_multiple=grupo_data['seleccion_multiple'],
                categoria_opciones_id=grupo_data['categoria_opciones_id'],
                maximo_selecciones=grupo_data['maximo_selecciones'],
                peso_minimo_selecciones_gramos=grupo_data.get('peso_minimo_selecciones_gramos'),
                maximo_selecciones_desde_peso=grupo_data.get('maximo_selecciones_desde_peso'),
                gramos_base_racion=grupo_data['gramos_base_racion'],
                orden=orden,
            )
            if grupo_data['opciones']:
                VGOpcionProducto.objects.bulk_create([
                    VGOpcionProducto(
                        grupo=grupo,
                        preparacion=opcion['preparacion'],
                        precio_adicional=opcion['precio_adicional'],
                        orden=opcion_orden,
                    )
                    for opcion_orden, opcion in enumerate(grupo_data['opciones'])
                ])
            if grupo_data['raciones_por_tamano']:
                VGGrupoOpcionRacionPorTamano.objects.bulk_create([
                    VGGrupoOpcionRacionPorTamano(
                        grupo=grupo,
                        producto=fila['producto'],
                        tramo_peso_gramos=fila['tramo_peso_gramos'],
                        cantidad=fila['cantidad'],
                        unidad_porcion=fila['unidad_porcion'],
                    )
                    for fila in grupo_data['raciones_por_tamano']
                ])

    return _auth_response({
        'ok': True,
        'message': message,
        'product': _serialize_product(product),
    }, status=201 if action == 'create' else 200)


@csrf_exempt
def admin_recipes_view(request):
    if request.method not in ['GET', 'POST']:
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    if request.method == 'GET':
        recipes = VGProducto.objects.filter(categoria__nombre__iexact='Recetas').select_related('categoria').prefetch_related('receta__ingrediente', 'receta__preparacion').order_by('nombre')
        inventory = list(
            VGIngrediente.objects.all().order_by('nombre').values('id', 'nombre', 'unidad_medida', 'stock_actual', 'costo_unitario')
        )
        preparation_cost_map = _load_preparation_cost_map()
        config_costeo = VGConfiguracionCosteo.obtener_config()
        preparations = []
        for preparation in VGPreparacion.objects.order_by('nombre').values('id', 'nombre', 'rendimiento_unidad', 'rendimiento_cantidad', 'bloqueada'):
            costs = preparation_cost_map.get(preparation['id'], {'costo_unitario': Decimal('0')})
            # 6 decimales, no 2 — ver comentario equivalente en admin_catalogo_view (mismo motivo).
            preparations.append({
                **preparation,
                'costo_unitario_calculado': str(costs['costo_unitario'].quantize(Decimal('0.000001'))),
            })

        recipe_payloads = []
        for recipe in recipes:
            payload = _serialize_recipe_product(recipe)
            payload['costo_calculado'] = str(
                _compute_product_recipe_cost(recipe, preparation_cost_map, config_costeo).quantize(Decimal('0.01')),
            )
            recipe_payloads.append(payload)

        return _auth_response({
            'ok': True,
            'recipes': recipe_payloads,
            'ingredients': inventory,
            'preparations': preparations,
            'configuracion_costeo': {
                'rendimiento_receta_pct': str(config_costeo.rendimiento_receta_pct),
                'margen_ganancia_defecto_pct': str(config_costeo.margen_ganancia_defecto_pct),
            },
        })

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    action = str(data.get('action', '')).strip().lower()

    if action == 'delete':
        recipe_id = data.get('id')
        try:
            recipe = VGProducto.objects.filter(categoria__nombre__iexact='Recetas').get(pk=int(recipe_id))
        except (ValueError, TypeError, VGProducto.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'La receta a eliminar no existe.'}, status=400)

        recipe.delete()
        return _auth_response({'ok': True, 'message': 'Receta eliminada correctamente.'})

    if action not in {'create', 'update'}:
        return _auth_response({'ok': False, 'message': 'Accion de receta invalida.'}, status=400)

    nombre = str(data.get('nombre', '') or '').strip()
    descripcion = str(data.get('descripcion', '') or '').strip()
    componentes = data.get('componentes') or []

    if not nombre:
        return _auth_response({'ok': False, 'message': 'El nombre de la receta es obligatorio.'}, status=400)

    parsed_components, error = _parse_recipe_components(componentes, require_at_least_one=True)
    if error:
        return _auth_response({'ok': False, 'message': error}, status=400)

    resolved_components, error = _resolve_recipe_components_for_save(parsed_components)
    if error:
        return _auth_response({'ok': False, 'message': error}, status=400)

    recipe = None
    if action == 'update':
        recipe_id = data.get('id')
        try:
            recipe = VGProducto.objects.filter(categoria__nombre__iexact='Recetas').get(pk=int(recipe_id))
        except (ValueError, TypeError, VGProducto.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'La receta a editar no existe.'}, status=400)

    # Check "para comida de empleados": si el cliente no lo manda al editar, se conserva el valor que tenia.
    apta_comida_empleados = (
        bool(data['apta_comida_empleados']) if 'apta_comida_empleados' in data
        else (recipe.apta_comida_empleados if recipe is not None else False)
    )

    existing_name_query = VGProducto.objects.filter(categoria__nombre__iexact='Recetas', nombre__iexact=nombre)
    if recipe is not None:
        existing_name_query = existing_name_query.exclude(pk=recipe.pk)
    if existing_name_query.exists():
        return _auth_response({'ok': False, 'message': 'Ya existe una receta con ese nombre.'}, status=400)

    category, _ = VGCategoriaProducto.objects.get_or_create(
        nombre='Recetas',
        defaults={'descripcion': 'Recetas administrativas de producción'},
    )

    with transaction.atomic():
        if recipe is None:
            recipe = VGProducto.objects.create(
                nombre=nombre,
                descripcion=descripcion,
                categoria=category,
                precio_venta=Decimal('0'),
                costo_estimado=Decimal('0'),
                disponible=False,
                apta_comida_empleados=apta_comida_empleados,
                tiempo_preparacion_min=0,
                creado_por=request.user,
                actualizado_por=request.user,
            )
            message = 'Receta creada correctamente.'
            status_code = 201
        else:
            recipe.nombre = nombre
            recipe.descripcion = descripcion
            recipe.categoria = category
            recipe.disponible = False
            recipe.apta_comida_empleados = apta_comida_empleados
            recipe.actualizado_por = request.user
            recipe.save(update_fields=[
                'nombre', 'descripcion', 'categoria', 'disponible', 'apta_comida_empleados', 'actualizado_por', 'fecha_actualizacion',
            ])
            message = 'Receta actualizada correctamente.'
            status_code = 200

        recipe.receta.all().delete()
        VGRecetaProducto.objects.bulk_create([
            VGRecetaProducto(
                producto=recipe,
                ingrediente=row['ingrediente'],
                preparacion=row['preparacion'],
                cantidad_requerida=row['cantidad_requerida'],
            )
            for row in resolved_components
        ])

    recipe = VGProducto.objects.filter(pk=recipe.pk).select_related('categoria').prefetch_related('receta__ingrediente', 'receta__preparacion').first()
    return _auth_response({
        'ok': True,
        'message': message,
        'recipe': _serialize_recipe_product(recipe),
    }, status=status_code)


@csrf_exempt
def admin_configuracion_costeo_view(request):
    """
    Configuración global de costeo (fila única, ver VGConfiguracionCosteo.obtener_config):
    el % de rendimiento que se suma al costo de toda receta de producto, y el % de
    margen de ganancia que se sugiere por defecto para productos nuevos que no
    definen el suyo propio (VGProducto.margen_ganancia_pct).
    """
    if request.method not in ['GET', 'POST']:
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    config = VGConfiguracionCosteo.obtener_config()

    if request.method == 'GET':
        return _auth_response({
            'ok': True,
            'rendimiento_receta_pct': str(config.rendimiento_receta_pct),
            'margen_ganancia_defecto_pct': str(config.margen_ganancia_defecto_pct),
            'alerta_variacion_costo_pct': str(config.alerta_variacion_costo_pct),
        })

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    # Umbral de las alertas de precio de ingredientes (opcional: si no viene se conserva el actual).
    alerta_variacion_costo_pct = config.alerta_variacion_costo_pct
    if data.get('alerta_variacion_costo_pct') not in (None, ''):
        try:
            alerta_variacion_costo_pct = Decimal(str(data.get('alerta_variacion_costo_pct')))
            if alerta_variacion_costo_pct < 0:
                raise InvalidOperation
        except InvalidOperation:
            return _auth_response({'ok': False, 'message': 'El porcentaje de la alerta de precios no es válido.'}, status=400)

    try:
        rendimiento_receta_pct = Decimal(str(data.get('rendimiento_receta_pct', '0')))
        if rendimiento_receta_pct < 0:
            raise InvalidOperation
    except InvalidOperation:
        return _auth_response({'ok': False, 'message': 'El porcentaje de rendimiento no es válido.'}, status=400)

    try:
        margen_ganancia_defecto_pct = Decimal(str(data.get('margen_ganancia_defecto_pct', '0')))
        if margen_ganancia_defecto_pct < 0:
            raise InvalidOperation
    except InvalidOperation:
        return _auth_response({'ok': False, 'message': 'El porcentaje de margen por defecto no es válido.'}, status=400)

    config.rendimiento_receta_pct = rendimiento_receta_pct
    config.margen_ganancia_defecto_pct = margen_ganancia_defecto_pct
    config.alerta_variacion_costo_pct = alerta_variacion_costo_pct
    config.actualizado_por = request.user
    config.save()

    return _auth_response({
        'ok': True,
        'message': 'Configuración de costeo actualizada correctamente.',
        'rendimiento_receta_pct': str(config.rendimiento_receta_pct),
        'margen_ganancia_defecto_pct': str(config.margen_ganancia_defecto_pct),
        'alerta_variacion_costo_pct': str(config.alerta_variacion_costo_pct),
    })


def _parse_promotion_discount_fields(data):
    """Valida tipo_descuento/valor_descuento/duracion_dias, compartido entre alta individual y masiva."""
    tipo_descuento = str(data.get('tipo_descuento', '')).strip().lower()
    tipo_keys = {tipo for tipo, _ in VGPromocion.TIPOS_DESCUENTO}
    if tipo_descuento not in tipo_keys:
        return None, 'El tipo de descuento es invalido.'

    try:
        valor_descuento = Decimal(str(data.get('valor_descuento', '')))
    except InvalidOperation:
        return None, 'El valor del descuento es invalido.'

    if valor_descuento <= 0:
        return None, 'El valor del descuento debe ser mayor a cero.'

    if tipo_descuento == 'porcentaje' and valor_descuento > 100:
        return None, 'El porcentaje de descuento no puede superar 100.'

    try:
        duracion_dias = int(data.get('duracion_dias', 0))
    except (TypeError, ValueError):
        return None, 'La duracion de la promocion es invalida.'

    if duracion_dias <= 0:
        return None, 'La duracion de la promocion debe ser de al menos 1 dia.'

    return {
        'tipo_descuento': tipo_descuento,
        'valor_descuento': valor_descuento,
        'duracion_dias': duracion_dias,
    }, None


def _serialize_promotion(promotion):
    return {
        'id': promotion.id,
        'titulo': promotion.titulo,
        'descripcion': promotion.descripcion,
        'tipo_descuento': promotion.tipo_descuento,
        'valor_descuento': str(promotion.valor_descuento),
        'duracion_dias': promotion.duracion_dias,
        'fecha_inicio': promotion.fecha_inicio.isoformat(),
        'fecha_fin': promotion.fecha_fin.isoformat() if promotion.fecha_fin else None,
    }


@csrf_exempt
def admin_promotions_view(request):
    if request.method not in ['GET', 'POST']:
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    if request.method == 'GET':
        today = timezone.localdate()
        products = (
            VGProducto.objects.filter(disponible=True)
            .select_related('categoria')
            .order_by('nombre')
        )
        active_promotions = {
            promotion.producto_id: promotion
            for promotion in VGPromocion.objects.filter(
                activo=True, fecha_inicio__lte=today, fecha_fin__gte=today,
            )
        }
        return _auth_response({
            'ok': True,
            'products': [
                {
                    'id': product.id,
                    'nombre': product.nombre,
                    'categoria': product.categoria.nombre if product.categoria else '',
                    'imagen_url': _product_image_url(product),
                    'precio_venta': str(product.precio_venta),
                    'promocion_activa': product.id in active_promotions,
                    'promocion': (
                        _serialize_promotion(active_promotions[product.id])
                        if product.id in active_promotions else None
                    ),
                }
                for product in products
            ],
        })

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    action = str(data.get('action', '')).strip().lower()
    if action not in {'create', 'create_bulk', 'update', 'delete'}:
        return _auth_response({'ok': False, 'message': 'Accion de promocion invalida.'}, status=400)

    if action == 'delete':
        promotion_id = data.get('id')
        try:
            promotion = VGPromocion.objects.get(pk=int(promotion_id))
        except (ValueError, TypeError, VGPromocion.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'La promoción a eliminar no existe.'}, status=400)

        promotion.delete()
        return _auth_response({'ok': True, 'message': 'Promoción eliminada correctamente.'})

    fields, error = _parse_promotion_discount_fields(data)
    if error:
        return _auth_response({'ok': False, 'message': error}, status=400)

    descripcion = str(data.get('descripcion', '') or '').strip()
    fecha_inicio = timezone.localdate()
    fecha_fin = fecha_inicio + timedelta(days=fields['duracion_dias'])

    if action == 'update':
        promotion_id = data.get('id')
        try:
            promotion = VGPromocion.objects.get(pk=int(promotion_id))
        except (ValueError, TypeError, VGPromocion.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'La promoción a actualizar no existe.'}, status=400)

        titulo = str(data.get('titulo', '') or '').strip() or promotion.titulo

        promotion.titulo = titulo
        promotion.descripcion = descripcion
        promotion.tipo_descuento = fields['tipo_descuento']
        promotion.valor_descuento = fields['valor_descuento']
        promotion.duracion_dias = fields['duracion_dias']
        promotion.fecha_inicio = fecha_inicio
        promotion.fecha_fin = fecha_fin
        promotion.activo = True
        promotion.actualizado_por = request.user
        promotion.save(update_fields=[
            'titulo', 'descripcion', 'tipo_descuento', 'valor_descuento', 'duracion_dias',
            'fecha_inicio', 'fecha_fin', 'activo', 'actualizado_por', 'fecha_actualizacion',
        ])

        return _auth_response({
            'ok': True,
            'message': 'Promoción actualizada correctamente.',
            'item': {
                'id': promotion.id,
                'producto_id': promotion.producto_id,
                'fecha_inicio': promotion.fecha_inicio.isoformat(),
                'fecha_fin': promotion.fecha_fin.isoformat(),
            },
        })

    if action == 'create':
        product_id = data.get('producto_id')
        try:
            product = VGProducto.objects.get(pk=int(product_id), disponible=True)
        except (ValueError, TypeError, VGProducto.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'El producto seleccionado no existe.'}, status=400)

        titulo = str(data.get('titulo', '') or '').strip() or f'Promoción {product.nombre}'

        promotion = VGPromocion.objects.create(
            titulo=titulo,
            descripcion=descripcion,
            producto=product,
            tipo_descuento=fields['tipo_descuento'],
            valor_descuento=fields['valor_descuento'],
            duracion_dias=fields['duracion_dias'],
            fecha_inicio=fecha_inicio,
            fecha_fin=fecha_fin,
            activo=True,
            creado_por=request.user,
            actualizado_por=request.user,
        )

        return _auth_response({
            'ok': True,
            'message': 'Promoción creada correctamente.',
            'item': {
                'id': promotion.id,
                'producto_id': product.id,
                'fecha_inicio': promotion.fecha_inicio.isoformat(),
                'fecha_fin': promotion.fecha_fin.isoformat(),
            },
        }, status=201)

    # action == 'create_bulk'
    raw_ids = data.get('producto_ids')
    if not isinstance(raw_ids, list) or len(raw_ids) == 0:
        return _auth_response({'ok': False, 'message': 'Debes seleccionar al menos un producto.'}, status=400)

    try:
        product_ids = sorted({int(raw_id) for raw_id in raw_ids})
    except (TypeError, ValueError):
        return _auth_response({'ok': False, 'message': 'Hay un producto invalido en la selección.'}, status=400)

    products_by_id = {
        product.id: product
        for product in VGProducto.objects.filter(id__in=product_ids, disponible=True)
    }
    active_product_ids = set(
        VGPromocion.objects.filter(
            producto_id__in=product_ids, activo=True, fecha_inicio__lte=fecha_inicio, fecha_fin__gte=fecha_inicio,
        ).values_list('producto_id', flat=True)
    )

    omitted = []
    to_create = []
    for product_id in product_ids:
        product = products_by_id.get(product_id)
        if product is None:
            omitted.append({'id': product_id, 'nombre': '', 'motivo': 'Producto no encontrado o no disponible.'})
            continue
        if product_id in active_product_ids:
            omitted.append({'id': product_id, 'nombre': product.nombre, 'motivo': 'Ya tiene una promoción activa.'})
            continue
        to_create.append(product)

    if not to_create:
        return _auth_response({
            'ok': False,
            'message': 'Ningún producto seleccionado pudo recibir la promoción.',
            'omitidas': omitted,
        }, status=400)

    created_items = []
    with transaction.atomic():
        for product in to_create:
            promotion = VGPromocion.objects.create(
                titulo=f'Promoción {product.nombre}',
                descripcion=descripcion,
                producto=product,
                tipo_descuento=fields['tipo_descuento'],
                valor_descuento=fields['valor_descuento'],
                duracion_dias=fields['duracion_dias'],
                fecha_inicio=fecha_inicio,
                fecha_fin=fecha_fin,
                activo=True,
                creado_por=request.user,
                actualizado_por=request.user,
            )
            created_items.append({'id': promotion.id, 'producto_id': product.id, 'nombre': product.nombre})

    return _auth_response({
        'ok': True,
        'message': f'{len(created_items)} promoción(es) creada(s) correctamente.',
        'creadas': created_items,
        'omitidas': omitted,
    }, status=201)


def promociones_activas_view(request):
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not request.user.is_authenticated:
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion.'}, status=401)

    today = timezone.localdate()
    promotions = (
        VGPromocion.objects
        .filter(
            activo=True, fecha_inicio__lte=today, fecha_fin__gte=today, producto__isnull=False,
            producto__categoria__activa=True,
        )
        .select_related('producto', 'producto__categoria')
        .order_by('-fecha_creacion')
    )

    payload = []
    for promotion in promotions:
        product = promotion.producto
        precio_original = product.precio_venta
        precio_descuento = _compute_discounted_price(precio_original, promotion)

        if promotion.tipo_descuento == 'porcentaje':
            porcentaje = promotion.valor_descuento
        else:
            porcentaje = (
                (promotion.valor_descuento / precio_original * Decimal('100'))
                if precio_original else Decimal('0')
            )

        payload.append({
            'id': promotion.id,
            'titulo': promotion.titulo,
            'descripcion': promotion.descripcion,
            'producto_id': product.id,
            'producto_nombre': product.nombre,
            'categoria': product.categoria.nombre if product.categoria else '',
            'imagen_url': _product_image_url(product),
            'precio_original': str(precio_original.quantize(Decimal('0.01'))),
            'precio_descuento': str(precio_descuento.quantize(Decimal('0.01'))),
            'porcentaje_descuento': str(porcentaje.quantize(Decimal('0.1'))),
            'fecha_fin': promotion.fecha_fin.isoformat() if promotion.fecha_fin else None,
        })

    return _auth_response({'ok': True, 'promotions': payload})


def tasa_cambio_view(request):
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not request.user.is_authenticated:
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion.'}, status=401)

    tasa_actual = obtener_tasa_actual()
    if tasa_actual is None:
        return _auth_response({'ok': False, 'message': 'La tasa de cambio no esta disponible por ahora.'}, status=503)

    return _auth_response({
        'ok': True,
        'tasa': str(tasa_actual.tasa),
        'fuente': tasa_actual.fuente,
        'fecha': tasa_actual.fecha.isoformat(),
        'fecha_actualizacion': tasa_actual.fecha_actualizacion.isoformat(),
    })


def recomendaciones_chef_activas_view(request):
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not request.user.is_authenticated:
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion.'}, status=401)

    today = timezone.localdate()
    recommendations = (
        VGRecomendacionChef.objects
        .filter(activo=True, fecha=today, producto__isnull=False, producto__categoria__activa=True)
        .select_related('producto', 'producto__categoria')
        .order_by('producto__nombre')
    )

    payload = [
        {
            'id': recommendation.id,
            'producto_id': recommendation.producto.id,
            'producto_nombre': recommendation.producto.nombre,
            'categoria': recommendation.producto.categoria.nombre if recommendation.producto.categoria else '',
            'imagen_url': _product_image_url(recommendation.producto),
            'precio_venta': str(recommendation.producto.precio_venta),
            'comentario_chef': recommendation.comentario_chef,
            'fecha': recommendation.fecha.isoformat(),
        }
        for recommendation in recommendations
    ]

    return _auth_response({'ok': True, 'recommendations': payload})


@csrf_exempt
def admin_chef_recommendations_view(request):
    if request.method not in ['GET', 'POST']:
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not _is_admin_user(request.user):
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion como administrador.'}, status=401)

    if request.method == 'GET':
        recommendations = (
            VGRecomendacionChef.objects
            .select_related('producto', 'producto__categoria')
            .order_by('-fecha', 'producto__nombre')
        )
        products = list(
            VGProducto.objects.filter(disponible=True).order_by('nombre').values('id', 'nombre', 'precio_venta')
        )
        return _auth_response({
            'ok': True,
            'recommendations': [
                {
                    'id': recommendation.id,
                    'producto_id': recommendation.producto_id,
                    'producto_nombre': recommendation.producto.nombre if recommendation.producto else '',
                    'categoria': (
                        recommendation.producto.categoria.nombre
                        if recommendation.producto and recommendation.producto.categoria else ''
                    ),
                    'imagen_url': (
                        _product_image_url(recommendation.producto) if recommendation.producto else ''
                    ),
                    'comentario_chef': recommendation.comentario_chef,
                    'fecha': recommendation.fecha.isoformat(),
                    'activo': recommendation.activo,
                }
                for recommendation in recommendations
            ],
            'products': [
                {**product, 'precio_venta': str(product['precio_venta'])}
                for product in products
            ],
        })

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    action = str(data.get('action', '')).strip().lower()

    if action == 'delete':
        recommendation_id = data.get('id')
        try:
            recommendation = VGRecomendacionChef.objects.get(pk=int(recommendation_id))
        except (ValueError, TypeError, VGRecomendacionChef.DoesNotExist):
            return _auth_response({'ok': False, 'message': 'La recomendación a eliminar no existe.'}, status=400)

        recommendation.delete()
        return _auth_response({'ok': True, 'message': 'Recomendación eliminada correctamente.'})

    if action != 'create':
        return _auth_response({'ok': False, 'message': 'Accion de recomendacion invalida.'}, status=400)

    product_id = data.get('producto_id')
    try:
        product = VGProducto.objects.get(pk=int(product_id), disponible=True)
    except (ValueError, TypeError, VGProducto.DoesNotExist):
        return _auth_response({'ok': False, 'message': 'El producto seleccionado no existe.'}, status=400)

    fecha_raw = str(data.get('fecha', '') or '').strip()
    try:
        fecha = date.fromisoformat(fecha_raw) if fecha_raw else timezone.localdate()
    except ValueError:
        return _auth_response({'ok': False, 'message': 'La fecha indicada es invalida.'}, status=400)

    comentario_chef = str(data.get('comentario_chef', '') or '').strip()

    if VGRecomendacionChef.objects.filter(producto=product, fecha=fecha).exists():
        return _auth_response(
            {'ok': False, 'message': 'Ese producto ya tiene una recomendación registrada para esa fecha.'},
            status=400,
        )

    recommendation = VGRecomendacionChef.objects.create(
        producto=product,
        comentario_chef=comentario_chef,
        fecha=fecha,
        activo=True,
        creado_por=request.user,
        actualizado_por=request.user,
    )

    return _auth_response({
        'ok': True,
        'message': 'Recomendación creada correctamente.',
        'item': {
            'id': recommendation.id,
            'producto_id': product.id,
            'fecha': recommendation.fecha.isoformat(),
        },
    }, status=201)


MINUTOS_AUTO_AVANCE_PREPARACION = 10
MINUTOS_AUTO_AVANCE_LISTO = 10


def _avanzar_pedidos_en_preparacion_vencidos(actor_user):
    """
    Pasa a 'listo' cualquier pedido que lleve más de MINUTOS_AUTO_AVANCE_PREPARACION
    minutos en 'en_preparacion' — para que el mesero (o la cocina) no tenga que estar
    pendiente de marcarlo a mano, pedido por pedido.

    Se dispara desde kitchen_orders_view (GET) en vez de un cron/Celery aparte: el
    tablero de cocina ya hace polling cada 12s mientras está visible (ver
    KitchenOrdersPage.jsx), así que cualquier pedido vencido se detecta y avanza
    dentro de ese mismo margen, sin necesitar infraestructura de tareas en segundo
    plano nueva para este proyecto. select_for_update(skip_locked=True) evita que dos
    pantallas de cocina abiertas a la vez (dos tablets, por ejemplo) procesen el mismo
    pedido dos veces — a la segunda simplemente no le toca ninguna fila.

    `actor_user` queda registrado como autor del cambio en las notificaciones (quien
    tenía el tablero de cocina abierto en ese momento) — no existe un "usuario
    sistema" en la app, y esto es solo informativo, no afecta permisos.
    """
    limite = timezone.now() - timedelta(minutes=MINUTOS_AUTO_AVANCE_PREPARACION)
    with transaction.atomic():
        vencidos = list(
            VGPedido.objects.select_for_update(skip_locked=True)
            .filter(estado='en_preparacion', fecha_inicio_preparacion__lte=limite)
        )
        for pedido in vencidos:
            pedido.estado = 'listo'
            pedido.fecha_listo = timezone.now()
            pedido.actualizado_por = actor_user
            pedido.save(update_fields=['estado', 'fecha_listo', 'actualizado_por', 'fecha_actualizacion'])
            pedido.detalles.filter(estado__in=['pendiente', 'en_preparacion']).update(estado='listo')

    for pedido in vencidos:
        _notify_cocina_event('PEDIDO_ACTUALIZADO', pedido, actor_user, previous_estado='en_preparacion')

    return vencidos


def _avanzar_pedidos_listos_vencidos(actor_user):
    """
    Pasa a 'entregado' cualquier pedido que lleve más de MINUTOS_AUTO_AVANCE_LISTO
    minutos en 'listo' — continúa la misma cadena de avance automático que
    _avanzar_pedidos_en_preparacion_vencidos, para que un pedido llegue solo hasta
    Cobro (BILLABLE_ORDER_STATES incluye 'entregado') sin que nadie tenga que
    presionar "Entregado" a mano.

    OJO: 'entregado' representa que el mesero ya lo llevó físicamente a la mesa —
    automatizar este paso es una decisión explícita del negocio (ver acuerdo con el
    usuario, 2026-09) de que ese tiempo de espera es suficiente para asumirlo
    entregado, no una confirmación real de que el plato ya llegó.

    Misma mecánica que la función hermana: se dispara desde el polling de
    kitchen_orders_view, select_for_update(skip_locked=True) evita procesar el mismo
    pedido dos veces desde dos tableros abiertos a la vez, y `actor_user` es solo
    informativo para las notificaciones.
    """
    limite = timezone.now() - timedelta(minutes=MINUTOS_AUTO_AVANCE_LISTO)
    with transaction.atomic():
        vencidos = list(
            VGPedido.objects.select_for_update(skip_locked=True)
            .filter(estado='listo', fecha_listo__lte=limite)
        )
        for pedido in vencidos:
            pedido.estado = 'entregado'
            pedido.actualizado_por = actor_user
            pedido.save(update_fields=['estado', 'actualizado_por', 'fecha_actualizacion'])
            pedido.detalles.filter(estado='listo').update(estado='entregado')

    for pedido in vencidos:
        _notify_cocina_event('PEDIDO_ACTUALIZADO', pedido, actor_user, previous_estado='listo')

    return vencidos


def _cancelar_pedidos_vacios(actor_user):
    """
    Cancela cualquier pedido "abierto" (pendiente/en_preparacion/listo/entregado)
    que se haya quedado sin ningún item — nunca debería pasar (quitar/mover el
    último item de un pedido ya está bloqueado, ver pedido_detalle_eliminar_view/
    pedido_detalle_mover_view/pedido_update_view), pero esto es una red de
    seguridad extra: un pedido vacío no tiene nada que cobrar, así que si por
    cualquier vía llega a quedar así, no debe seguir apareciendo como una fila
    de "$0.00" en Cobro ni en Mesas atendidas — se cancela solo, igual que si
    alguien lo hubiera cancelado a mano desde caja.

    Reportado 2026-09. Misma mecánica que _avanzar_pedidos_en_preparacion_vencidos:
    se dispara desde el polling de mesas_atendidas_view/pedidos_cobro_view,
    select_for_update(skip_locked=True) evita procesar el mismo pedido dos veces
    desde dos pantallas abiertas a la vez.
    """
    # Postgres no permite combinar SELECT ... FOR UPDATE con GROUP BY (lo que
    # genera annotate(Count(...))), asi que primero se ubican los candidatos
    # sin lock y despues se bloquean por id — re-chequeando el conteo de
    # detalles ya con el lock tomado, por si algo cambio entre medio.
    candidato_ids = list(
        VGPedido.objects
        .annotate(num_detalles=Count('detalles'))
        .filter(estado__in=MESA_ABIERTA_ORDER_STATES, num_detalles=0)
        .values_list('id', flat=True)
    )
    if not candidato_ids:
        return []

    with transaction.atomic():
        vacios = []
        previous_estados = {}
        for pedido in VGPedido.objects.select_for_update(skip_locked=True).filter(pk__in=candidato_ids):
            if pedido.detalles.exists() or (
                pedido.ajustes.filter(tipo='cambio_cuenta').exists() and pedido.total != 0
            ):
                continue
            previous_estados[pedido.id] = pedido.estado
            pedido.estado = 'cancelado'
            pedido.actualizado_por = actor_user
            pedido.save(update_fields=['estado', 'actualizado_por', 'fecha_actualizacion'])
            vacios.append(pedido)

    for pedido in vacios:
        _notify_cocina_event('PEDIDO_ACTUALIZADO', pedido, actor_user, previous_estado=previous_estados[pedido.id])

    return vacios


def kitchen_orders_view(request):
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not request.user.is_authenticated:
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion para ver pedidos.'}, status=401)

    status_filter = str(request.GET.get('estado', 'activos')).strip().lower()
    limit_raw = request.GET.get('limit', 60)

    try:
        limit = max(1, min(int(limit_raw), 200))
    except (TypeError, ValueError):
        limit = 60

    active_statuses = ['pendiente', 'en_preparacion', 'listo']
    if status_filter == 'todos':
        statuses = [
            'pendiente',
            'en_preparacion',
            'listo',
            'entregado',
            'pagado',
            'cancelado',
        ]
    else:
        statuses = active_statuses

    base_queryset = VGPedido.objects.filter(estado__in=statuses)
    if _is_mesero_user(request.user):
        # Un mesero solo debe ver sus propios pedidos, no los de sus compañeros.
        # Cajera/administrador/dueño sí necesitan visibilidad completa para
        # cobrar o supervisar cualquier mesa.
        base_queryset = base_queryset.filter(usuario=request.user)

    status_counts = {
        row['estado']: row['total']
        for row in (
            base_queryset
            .values('estado')
            .annotate(total=Count('id'))
        )
    }
    counts = {
        'pendiente': int(status_counts.get('pendiente', 0)),
        'en_preparacion': int(status_counts.get('en_preparacion', 0)),
        'listo': int(status_counts.get('listo', 0)),
    }

    pedidos = (
        base_queryset
        .select_related('mesa', 'usuario')
        .prefetch_related(
            'detalles__producto',
            'detalles__adicionales__preparacion',
            'detalles__opciones__preparacion', 'detalles__opciones__producto', 'detalles__opciones__grupo',
            'detalles__producto__receta_vinculada__receta__ingrediente',
            'detalles__producto__receta_vinculada__receta__preparacion',
            'detalles__producto__subreceta_vinculada__componentes__ingrediente',
            'detalles__producto__subreceta_vinculada__componentes__sub_preparacion',
        )
        .order_by('fecha_creacion')[:limit]
    )

    payload_orders = []

    for pedido in pedidos:

        payload_orders.append({
            'id': pedido.id,
            'estado': pedido.estado,
            'tipo_pedido': pedido.tipo_pedido,
            'mesa': pedido.mesa.numero if pedido.mesa else None,
            'mesa_id': pedido.mesa_id,
            'mesero': pedido.usuario.username,
            'cliente': pedido.cliente.nombre if pedido.cliente else '',
            'notas': pedido.notas,
            'total': str(pedido.total),
            'creado_en': pedido.fecha_creacion.isoformat(),
            'items': [
                {
                    'id': detalle.id,
                    'producto': detalle.producto.nombre,
                    'cantidad': detalle.cantidad,
                    'peso_gramos': str(detalle.peso_gramos) if detalle.peso_gramos is not None else None,
                    'grupo_armado': detalle.grupo_armado,
                    'venta_por_peso': detalle.producto.venta_por_peso,
                    'estado': detalle.estado,
                    'notas': detalle.notas,
                    'adicionales': _serialize_detalle_adicionales(detalle),
                    'opciones': _serialize_detalle_opciones(detalle),
                    'composicion': detalle.producto.nombres_composicion(),
                }
                for detalle in pedido.detalles.all()
            ],
        })

    return _auth_response({
        'ok': True,
        'server_time': timezone.now().isoformat(),
        'counts': counts,
        'orders': payload_orders,
    })


# Estados que mantienen una mesa "abierta" en el reporte de mesas atendidas: si
# algún pedido de la mesa sigue en uno de estos, todavía falta que caja lo cobre
# o facture. Una mesa pasa a "cerrada" cuando ningún pedido queda en este
# conjunto (todos terminaron en 'pagado', o se cancelaron antes de cocina).
MESA_ABIERTA_ORDER_STATES = {'pendiente', 'en_preparacion', 'listo', 'entregado'}


def _otro_mesero_en_mesa(mesa, excluir_usuario, excluir_pedido_pk=None):
    """
    Primer pedido todavía abierto en `mesa` que pertenezca a un MESERO real
    distinto de `excluir_usuario` — usado para bloquear "esta mesa ya la
    atiende otro mesero" en pedido_create_view/pedido_update_view.

    Ignora a propósito los pedidos de cajera/admin/contador: esos son ayudas
    puntuales (ver mesas_atendidas_view y la excepción de esas vistas), no un
    reclamo de la mesa — si no se ignoraran, el mesero dueño de la mesa
    quedaría bloqueado de seguir pidiendo en ELLA MISMA apenas cajera le
    registrara una ronda de ayuda, que es exactamente lo contrario de lo que
    se buscaba con esa excepción.
    """
    candidatos = (
        VGPedido.objects
        .filter(mesa=mesa, estado__in=MESA_ABIERTA_ORDER_STATES)
        .exclude(usuario=excluir_usuario)
        .select_related('usuario', 'usuario__id_role')
        .order_by('fecha_creacion')
    )
    if excluir_pedido_pk is not None:
        candidatos = candidatos.exclude(pk=excluir_pedido_pk)
    for candidato in candidatos:
        if not (_is_cajera_user(candidato.usuario) or _is_admin_user(candidato.usuario)):
            return candidato
    return None


def _rango_pedidos_abiertos(request, puede_filtrar):
    hoy = timezone.localdate()
    if 'desde' not in request.GET and 'hasta' not in request.GET:
        return (hoy, hoy), None
    if not puede_filtrar:
        return None, _auth_response({'ok': False, 'message': 'No tienes permiso para consultar otras fechas.'}, status=403)
    try:
        desde = date.fromisoformat(request.GET.get('desde', ''))
        hasta = date.fromisoformat(request.GET.get('hasta', ''))
        if desde > hasta or hasta > hoy:
            raise ValueError
    except ValueError:
        return None, _auth_response({'ok': False, 'message': 'Selecciona un rango válido hasta hoy.'}, status=400)
    return (desde, hasta), None


def _actualizar_pedidos_del_dia(usuario, hasta):
    # Consultar días anteriores no debe disparar cambios de estado.
    if hasta == timezone.localdate():
        _avanzar_pedidos_en_preparacion_vencidos(usuario)
        _avanzar_pedidos_listos_vencidos(usuario)
        _cancelar_pedidos_vacios(usuario)


def mesas_atendidas_view(request):
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not request.user.is_authenticated:
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion para ver tus mesas atendidas.'}, status=401)

    # Antes este chequeo vivía en kitchen_orders_view, disparado por el polling
    # del tablero de cocina (KitchenOrdersPage, ya eliminado — cocina no mira
    # pantalla). Esta vista es ahora la que el mesero tiene abierta casi todo
    # el tiempo (ver MesasAtendidasPage.jsx, polling cada 15s), así que es el
    # lugar que mantiene viva la cadena de avance automático a 'listo'/
    # 'entregado' — ver _avanzar_pedidos_en_preparacion_vencidos.
    # Cajera/admin/contador ven las mesas de TODOS los meseros (no solo las propias) —
    # así pueden entrar a la mesa de un mesero desbordado y registrarle una ronda desde
    # ahí (ver el mismo criterio en pedido_create_view/pedido_update_view, que además
    # los exime del bloqueo de "esta mesa ya la atiende otro mesero"). Un mesero, en
    # cambio, solo ve las suyas — ese filtro por `usuario` es lo que le da privacidad
    # frente a las mesas de sus compañeros.
    ver_todas_las_mesas = _is_cajera_user(request.user) or _is_admin_user(request.user)

    rango, error = _rango_pedidos_abiertos(request, ver_todas_las_mesas)
    if error is not None:
        return error
    _actualizar_pedidos_del_dia(request.user, rango[1])

    # Solo pedidos todavía abiertos (ni pagados ni cancelados): en cuanto caja cobra
    # el último pedido abierto de una mesa, esa mesa deja de aparecer acá para el
    # mesero. Si más tarde llega gente nueva a esa misma mesa y se le crea un pedido,
    # arranca una entrada nueva y limpia — sin arrastrar ni sumar la ronda ya cobrada
    # de antes (eso era lo que confundía al mesero: veía el total viejo sumado al de
    # la mesa recién ocupada).
    pedidos_qs = VGPedido.objects.filter(
        mesa__isnull=False, fecha_creacion__date__range=rango, estado__in=MESA_ABIERTA_ORDER_STATES,
    )
    if not ver_todas_las_mesas:
        pedidos_qs = pedidos_qs.filter(usuario=request.user)
    pedidos = (
        pedidos_qs
        .select_related('mesa', 'cliente', 'usuario')
        .prefetch_related(
            'detalles__producto', 'detalles__adicionales__preparacion',
            'detalles__opciones__preparacion', 'detalles__opciones__producto', 'detalles__opciones__grupo',
        )
        .order_by('mesa__numero', 'fecha_creacion')
    )

    mesas_por_id = {}
    for pedido in pedidos:
        fecha = timezone.localdate(pedido.fecha_creacion)
        entry = mesas_por_id.setdefault((pedido.mesa_id, fecha), {
            'fecha': fecha,
            'mesa_id': pedido.mesa_id,
            'mesa_numero': pedido.mesa.numero,
            'pedidos': [],
        })
        entry['pedidos'].append(pedido)

    mesas_payload = []
    for entry in mesas_por_id.values():
        pedidos_mesa = entry['pedidos']
        # Toda mesa que llega hasta acá tiene al menos un pedido abierto (por el
        # filtro de arriba), así que siempre es 'abierta' — ya no existe el caso
        # 'cerrada' que antes se calculaba mezclando pedidos ya cobrados con los
        # nuevos de una mesa reutilizada.
        total = sum((p.total for p in pedidos_mesa), Decimal('0.00'))
        mesas_payload.append({
            'mesa_id': entry['mesa_id'],
            'fecha': entry['fecha'],
            'mesa_numero': entry['mesa_numero'],
            'estado': 'abierta',
            'total': str(total),
            'pedidos': [
                {
                    'id': p.id,
                    'cliente': p.cliente.nombre if p.cliente else '',
                    'cliente_cedula': p.cliente.numero_documento if p.cliente else '',
                    'cliente_telefono': p.cliente.telefono if p.cliente else '',
                    'estado': p.estado,
                    'total': str(p.total),
                    'notas': p.notas,
                    'creado_en': p.fecha_creacion.isoformat(),
                    'mesero': p.usuario.get_full_name() or p.usuario.username,
                    # Marcador de "ya se mandó a imprimir" para la carta desplegada
                    # de MesasAtendidasPage — ver pedido_detalle_reimprimir_view,
                    # que usa el mismo campo para decidir si hay algo que reimprimir.
                    'impreso': p.fecha_inicio_preparacion is not None,
                    'detalles': _serialize_order_items(p),
                }
                for p in pedidos_mesa
            ],
        })

    mesas_payload.sort(key=lambda m: (-m['fecha'].toordinal(), m['mesa_numero']))

    return _auth_response({
        'ok': True,
        'server_time': timezone.now().isoformat(),
        'mesas': mesas_payload,
        'desde': rango[0], 'hasta': rango[1],
        'todas_las_mesas': ver_todas_las_mesas,
    })


def pedidos_delivery_view(request):
    """
    Pedidos abiertos para llevar y delivery, agrupados por pedido original y fecha local.
    Cada mesero ve sus pedidos. Caja y administración pueden ver todos los grupos.
    """
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    es_mesero = _is_mesero_user(request.user)
    if not (es_mesero or _is_admin_user(request.user) or _is_cajera_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para ver esta seccion.'}, status=401)

    puede_filtrar = _is_admin_user(request.user) or _is_cajera_user(request.user)
    rango, error = _rango_pedidos_abiertos(request, puede_filtrar)
    if error is not None:
        return error
    _actualizar_pedidos_del_dia(request.user, rango[1])
    pedidos = (
        _pedidos_visibles_para(request.user, VGPedido.objects).filter(
            mesa__isnull=True, tipo_pedido__in=['llevar', 'delivery'],
            fecha_creacion__date__range=rango, estado__in=MESA_ABIERTA_ORDER_STATES,
            nota_credito_origen__isnull=True,  # ya pagado por la devolución que lo originó — ver pedido_create_view
        )
        .select_related('cliente', 'usuario')
        .prefetch_related(
            'detalles__producto', 'detalles__adicionales__preparacion',
            'detalles__opciones__preparacion', 'detalles__opciones__producto', 'detalles__opciones__grupo',
        )
        .order_by('fecha_creacion')
    )

    # Se agrupa por grupo_pedido_id (el ancla explícita que arma "Agregar ronda",
    # ver pedido_create_view) y no por cliente: dos clientes distintos pueden
    # compartir nombre (y no siempre traen cédula), lo que antes podía mezclar
    # sus pedidos en un mismo grupo. Un pedido sin rondas es su propia ancla
    # (grupo_pedido_id vacío → usa su propio id).
    grupos_por_ancla = {}
    for pedido in pedidos:
        grupo_id = pedido.grupo_pedido_id or pedido.id
        fecha = timezone.localdate(pedido.fecha_creacion)
        entry = grupos_por_ancla.setdefault((grupo_id, fecha), {
            'fecha': fecha,
            'grupo_id': grupo_id,
            'cliente_id': pedido.cliente_id,
            'cliente_nombre': pedido.cliente.nombre if pedido.cliente else '',
            'cliente_telefono': pedido.cliente.telefono if pedido.cliente else '',
            'cliente_cedula': pedido.cliente.numero_documento if pedido.cliente else '',
            # Un mismo grupo no debería mezclar llevar y delivery, pero si pasa,
            # el tipo del pedido mas reciente (ultimo en la lista, ver order_by
            # arriba) es el que manda para la tarjeta del grupo.
            'tipo_pedido': pedido.tipo_pedido,
            'pedidos': [],
        })
        entry['tipo_pedido'] = pedido.tipo_pedido
        entry['pedidos'].append(pedido)

    grupos_payload = []
    for entry in grupos_por_ancla.values():
        pedidos_grupo = entry['pedidos']
        total = sum((p.total for p in pedidos_grupo), Decimal('0.00'))
        # Si caja armó el pedido original, la ronda se agrega desde un pedido
        # visible del mismo grupo para ese mesero.
        grupo_visible_id = pedidos_grupo[0].id if es_mesero else entry['grupo_id']
        grupos_payload.append({
            'grupo_id': grupo_visible_id,
            'fecha': entry['fecha'],
            'cliente_id': entry['cliente_id'],
            'cliente_nombre': entry['cliente_nombre'],
            'cliente_telefono': entry['cliente_telefono'],
            'cliente_cedula': entry['cliente_cedula'],
            'tipo_pedido': entry['tipo_pedido'],
            'total': str(total),
            'primer_pedido_en': min(p.fecha_creacion for p in pedidos_grupo).isoformat(),
            'pedidos': [
                {
                    'id': p.id,
                    'tipo_pedido': p.tipo_pedido,
                    'estado': p.estado,
                    'total': str(p.total),
                    'cargo_delivery': str(p.cargo_delivery),
                    'cargo_servicios': str(p.cargo_servicios),
                    'servicios': serializar_lineas(p),
                    'zona_delivery_nombre': p.zona_delivery_nombre,
                    'notas': p.notas,
                    'creado_en': p.fecha_creacion.isoformat(),
                    'mesero': p.usuario.get_full_name() or p.usuario.username,
                    'impreso': p.fecha_inicio_preparacion is not None,
                    'detalles': _serialize_order_items(p),
                }
                for p in pedidos_grupo
            ],
        })

    grupos_payload.sort(key=lambda g: g['primer_pedido_en'])

    return _auth_response({
        'ok': True,
        'server_time': timezone.now().isoformat(),
        'pedidos_delivery': grupos_payload,
        'desde': rango[0], 'hasta': rango[1],
    })


def mesas_ocupadas_view(request):
    """
    Mesas con un pedido todavía abierto de OTRO MESERO (nunca las propias, nunca
    las de cajera/admin/contador ayudando — ver _otro_mesero_en_mesa) hoy, para
    que el selector de mesa en Nuevo pedido las muestre deshabilitadas antes de
    que el mesero pierda tiempo eligiendo una que pedido_create_view le va a
    rechazar de todas formas.
    """
    if request.method != 'GET':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not request.user.is_authenticated:
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion.'}, status=401)

    hoy = timezone.localdate()
    pedidos = (
        VGPedido.objects
        .filter(mesa__isnull=False, fecha_creacion__date=hoy, estado__in=MESA_ABIERTA_ORDER_STATES)
        .exclude(usuario=request.user)
        .select_related('mesa', 'usuario', 'usuario__id_role')
        .order_by('fecha_creacion')
    )

    ocupadas_por_id = {}
    for pedido in pedidos:
        if pedido.mesa_id in ocupadas_por_id:
            continue
        if _is_cajera_user(pedido.usuario) or _is_admin_user(pedido.usuario):
            continue
        ocupadas_por_id[pedido.mesa_id] = {
            'mesa_id': pedido.mesa_id,
            'mesa_numero': pedido.mesa.numero,
            'mesero': pedido.usuario.get_full_name() or pedido.usuario.username,
        }

    return _auth_response({'ok': True, 'mesas_ocupadas': list(ocupadas_por_id.values())})


@csrf_exempt
def mesa_atendida_mover_view(request):
    """
    Mueve los pedidos abiertos del día seleccionado (no pagados/cancelados) de una mesa del
    mesero a otra mesa — para cuando el cliente cambia de puesto. Solo mueve
    los pedidos del propio mesero (mismo criterio de privacidad que el resto
    de "mesas atendidas"); los ya pagados/cancelados de esa mesa se quedan
    donde estaban, son historial cerrado.
    """
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not request.user.is_authenticated:
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion.'}, status=401)

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    try:
        fecha = date.fromisoformat(data['fecha']) if 'fecha' in data else timezone.localdate()
        if fecha > timezone.localdate() or (fecha != timezone.localdate() and not (
            _is_admin_user(request.user) or _is_cajera_user(request.user)
        )):
            return _auth_response({'ok': False, 'message': 'Fecha no permitida.'}, status=403)
        mesa_origen_id = int(data.get('mesa_origen_id'))
        mesa_destino_id = int(data.get('mesa_destino_id'))
    except (TypeError, ValueError):
        return _auth_response({'ok': False, 'message': 'Mesa origen o destino invalida.'}, status=400)

    if mesa_origen_id == mesa_destino_id:
        return _auth_response({'ok': False, 'message': 'La mesa destino debe ser distinta a la actual.'}, status=400)

    try:
        mesa_destino = VGMesa.objects.get(pk=mesa_destino_id)
    except VGMesa.DoesNotExist:
        return _auth_response({'ok': False, 'message': 'La mesa destino no existe.'}, status=404)

    with transaction.atomic():
        ocupada = (
            VGPedido.objects
            .select_for_update()
            .filter(mesa_id=mesa_destino_id, estado__in=MESA_ABIERTA_ORDER_STATES)
            .exists()
        )
        if ocupada:
            return _auth_response(
                {'ok': False, 'message': f'La mesa {mesa_destino.numero} ya tiene un pedido abierto.'},
                status=409,
            )

        pedidos = list(
            VGPedido.objects
            .select_for_update()
            .filter(usuario=request.user, mesa_id=mesa_origen_id, estado__in=MESA_ABIERTA_ORDER_STATES,
                    fecha_creacion__date=fecha)
            .order_by('pk')
        )
        if not pedidos:
            return _auth_response(
                {'ok': False, 'message': 'No hay pedidos abiertos en esa mesa para mover.'},
                status=404,
            )

        for pedido in pedidos:
            pedido.mesa = mesa_destino
            pedido.actualizado_por = request.user
            pedido.save(update_fields=['mesa', 'actualizado_por', 'fecha_actualizacion'])

    return _auth_response({
        'ok': True,
        'message': f'{len(pedidos)} pedido(s) movido(s) a la Mesa {mesa_destino.numero}.',
        'mesa_destino_id': mesa_destino.id,
        'mesa_destino_numero': mesa_destino.numero,
        'pedidos_movidos': len(pedidos),
    })


@csrf_exempt
def kitchen_order_status_update_view(request, pedido_id):
    if request.method not in ['POST', 'PATCH']:
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not request.user.is_authenticated:
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion para actualizar pedidos.'}, status=401)

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    next_state = str(data.get('estado', '')).strip().lower()
    allowed_states = {'pendiente', 'en_preparacion', 'listo', 'entregado', 'cancelado'}
    if next_state not in allowed_states:
        return _auth_response({'ok': False, 'message': 'Estado de destino invalido.'}, status=400)

    transitions = {
        'pendiente': {'en_preparacion', 'cancelado'},
        'en_preparacion': {'listo', 'cancelado'},
        'listo': {'entregado', 'en_preparacion', 'cancelado'},
        'entregado': {'cancelado'},
        'pagado': set(),
        'cancelado': set(),
    }

    with transaction.atomic():
        try:
            pedido = _pedidos_visibles_para(request.user, VGPedido.objects.select_for_update()).prefetch_related(
                'detalles',
            ).get(pk=pedido_id)
        except VGPedido.DoesNotExist:
            return _auth_response({'ok': False, 'message': 'El pedido no existe.'}, status=404)

        if next_state == 'cancelado':
            # El botón de pedidos sin comandar exige que siga pendiente al obtener
            # el bloqueo: otra sesión podría haberlo enviado a cocina entretanto.
            if data.get('solo_pendiente') and (
                pedido.estado != 'pendiente' or pedido.fecha_inicio_preparacion is not None
            ):
                return _auth_response({'ok': False, 'message': 'El pedido ya no está pendiente de enviar.'}, status=409)
            if pedido.estado == 'pendiente' and pedido.usuario_id != request.user.pk and not (
                _is_admin_user(request.user) or _is_cajera_user(request.user)
            ):
                return _auth_response({'ok': False, 'message': 'No tienes permiso para cancelar este pedido.'}, status=403)

        allowed_next = transitions.get(pedido.estado, set())
        if next_state not in allowed_next:
            return _auth_response(
                {'ok': False, 'message': f'No se puede cambiar de {pedido.estado} a {next_state}.'},
                status=400,
            )

        # Cancelar desde 'en_preparacion', 'listo' o 'entregado' (el pedido ya
        # está en Cobro apenas se manda a preparar, ver BILLABLE_ORDER_STATES)
        # es la cancelación "desde caja" — solo antes de cobrar, nunca después:
        # 'pagado' no admite ninguna transición (ver `transitions` arriba), así
        # que un pedido ya facturado/cobrado no se puede tocar por acá.
        # Reservada a quien maneja caja, no a cualquier mesero — ver acuerdo
        # con el usuario, 2026-09.
        if pedido.estado in ('en_preparacion', 'listo', 'entregado') and next_state == 'cancelado':
            if not (_is_admin_user(request.user) or _is_cajera_user(request.user) or _is_analista_user(request.user)):
                return _auth_response({
                    'ok': False,
                    'message': 'No tienes permiso para cancelar un pedido desde caja.',
                }, status=403)

        previous_estado = pedido.estado
        detalles_para_imprimir = None
        comanda = pedido
        if previous_estado == 'pendiente' and next_state == 'en_preparacion' and pedido.tipo_pedido == 'local' and pedido.mesa_id:
            detalles_para_imprimir = list(pedido.detalles.filter(estado='pendiente').select_related('envio').order_by('pk'))
            comanda = copy(pedido)
            comanda.notas = _notas_de_comanda(pedido, detalles_para_imprimir)
        pedido.estado = next_state
        pedido.actualizado_por = request.user
        update_fields = ['estado', 'actualizado_por', 'fecha_actualizacion']
        if next_state == 'en_preparacion':
            # Arranca (o reinicia, si viene de "Volver a preparar" desde 'listo')
            # el cronómetro del avance automático — ver
            # _avanzar_pedidos_en_preparacion_vencidos.
            pedido.fecha_inicio_preparacion = timezone.now()
            update_fields.append('fecha_inicio_preparacion')
        elif next_state == 'listo':
            # Arranca el cronómetro del avance automático a 'entregado' — ver
            # _avanzar_pedidos_listos_vencidos.
            pedido.fecha_listo = timezone.now()
            update_fields.append('fecha_listo')
        pedido.save(update_fields=update_fields)

        if next_state == 'en_preparacion':
            pedido.detalles.filter(estado='pendiente').update(estado='en_preparacion')
        elif next_state == 'listo':
            pedido.detalles.filter(estado__in=['pendiente', 'en_preparacion']).update(estado='listo')
        elif next_state == 'entregado':
            pedido.detalles.filter(estado='listo').update(estado='entregado')

    comanda.estado = pedido.estado
    impresion = _notify_cocina_event(
        'PEDIDO_ACTUALIZADO', comanda, request.user, previous_estado=previous_estado,
        detalles=detalles_para_imprimir,
    )

    return _auth_response({
        'ok': True,
        'message': 'Estado actualizado correctamente.',
        'pedido': {
            'id': pedido.id,
            'estado': pedido.estado,
        },
        # None si este cambio de estado no imprime; si imprime, {'ok', 'fallidas'}: el
        # pedido queda registrado (y en Caja) aunque la comanda fisica no haya salido.
        'impresion': impresion,
        'detalle_ids': [detalle.id for detalle in detalles_para_imprimir] if detalles_para_imprimir is not None else None,
    })


@csrf_exempt
def pedido_reimprimir_comanda_view(request, pedido_id):
    """Reimprime la comanda de cocina de un pedido a pedido del mesero/cocina, por ejemplo tras un fallo de impresora."""
    if request.method != 'POST':
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    if not request.user.is_authenticated:
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion para reimprimir comandas.'}, status=401)

    try:
        pedido = _pedidos_visibles_para(request.user, VGPedido.objects).prefetch_related('detalles').get(pk=pedido_id)
    except VGPedido.DoesNotExist:
        return _auth_response({'ok': False, 'message': 'El pedido no existe.'}, status=404)

    # El frontend puede pedir reintentar solo las impresoras que fallaron (lista de
    # 'ip:puerto'), para no duplicar la comanda en las que sí imprimieron.
    try:
        body = json.loads(request.body.decode('utf-8')) if request.body else {}
    except (json.JSONDecodeError, UnicodeDecodeError):
        body = {}
    if not isinstance(body, dict):
        return _auth_response({'ok': False, 'message': 'La selección no es válida.'}, status=400)
    destinos = body.get('destinos')
    solo_destinos = {str(d) for d in destinos} if isinstance(destinos, list) and destinos else None
    detalles = None
    if 'detalle_ids' in body:
        ids = body['detalle_ids']
        if not isinstance(ids, list) or not ids or any(type(pk) is not int or pk < 1 for pk in ids):
            return _auth_response({'ok': False, 'message': 'Selecciona los productos que necesitas reimprimir.'}, status=400)
        if pedido.usuario_id != request.user.id and not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
            return _auth_response({'ok': False, 'message': 'No tienes permiso para reimprimir esta ronda.'}, status=403)
        if not pedido.fecha_inicio_preparacion or pedido.estado not in MESA_ABIERTA_ORDER_STATES:
            return _auth_response({'ok': False, 'message': 'La ronda debe estar abierta y enviada a preparación.'}, status=409)
        detalles = list(pedido.detalles.filter(pk__in=ids).select_related('envio').order_by('pk'))
        if len(detalles) != len(set(ids)) or any(detalle.estado == 'pendiente' for detalle in detalles):
            return _auth_response({'ok': False, 'message': 'Algún producto ya no está en el pedido o sigue pendiente de enviar.'}, status=409)
    elif pedido.tipo_pedido == 'local' and pedido.mesa_id:
        return _auth_response({'ok': False, 'message': 'Selecciona los productos que necesitas reimprimir.'}, status=400)

    try:
        pedido.es_reimpresion_comanda = True
        if detalles is not None:
            pedido.notas = _notas_de_comanda(pedido, detalles)
        impresion = resumir_resultados_impresion(imprimir_comandas_pedido(pedido, detalles=detalles, solo_destinos=solo_destinos))
    except Exception:
        logger.exception('Fallo al reimprimir comandas para pedido %s', pedido.id)
        return _auth_response({'ok': False, 'message': 'No se pudo reimprimir la comanda. Revisa la impresora.'}, status=502)
    if not impresion['ok']:
        return _auth_response({
            'ok': False,
            'message': f'No se imprimió en: {mensaje_fallos_impresion(impresion)}.',
            'impresion': impresion,
        }, status=502)

    return _auth_response({'ok': True, 'message': 'Comanda reimpresa correctamente.', 'impresion': impresion})


# Apenas el mesero manda "Iniciar preparación" (se imprime la comanda y el
# pedido pasa a 'en_preparacion') ya debe verse en Cobro — caja decide desde
# ahí si lo cancela, le ajusta items (quitar/mover, ver canGestionarItems en
# CheckoutPage) o lo cobra, sin esperar ningún avance automático. 'listo' y
# 'entregado' se dejan también acá para que el pedido no desaparezca de Cobro
# a medida que _avanzar_pedidos_en_preparacion_vencidos/
# _avanzar_pedidos_listos_vencidos lo van avanzando solo en el fondo — ver
# acuerdo con el usuario, 2026-09.
BILLABLE_ORDER_STATES = ['en_preparacion', 'listo', 'entregado']


@csrf_exempt
def pedidos_cobro_view(request):
    if request.method not in ['GET', 'POST']:
        return _auth_response({'ok': False, 'message': 'Metodo no permitido.'}, status=405)

    # 401 = sin sesion; 403 = con sesion pero sin permiso (un mesero): no es "volver a
    # iniciar sesion", y el 401 llenaba el log con cada consulta de los meseros.
    if not request.user.is_authenticated:
        return _auth_response({'ok': False, 'message': 'Debes iniciar sesion para cobrar pedidos.'}, status=401)
    if not (_is_admin_user(request.user) or _is_cajera_user(request.user)):
        return _auth_response({'ok': False, 'message': 'No tienes permiso para cobrar pedidos.'}, status=403)

    if request.method == 'GET':
        _cancelar_pedidos_vacios(request.user)

        estados = Q(estado__in=BILLABLE_ORDER_STATES)
        if request.GET.get('incluir_pendientes') == '1':
            estados |= Q(tipo_pedido='local', mesa__isnull=False, estado='pendiente')
        pedidos = (
            VGPedido.objects.filter(estados, nota_credito_origen__isnull=True)
            .select_related('mesa', 'cliente', 'usuario')
            .prefetch_related('detalles__producto', 'detalles__adicionales__preparacion', 'detalles__opciones__preparacion', 'detalles__opciones__producto', 'detalles__opciones__grupo')
            .order_by('mesa__numero', 'fecha_creacion')
        )
        return _auth_response({
            'ok': True,
            # Pre-facturas cuya tasa sigue valida (ver tasa_cuenta.py): la pantalla de cobro muestra los Bs con esa tasa.
            'prefacturas_tasa_vigente': prefacturas_con_tasa_vigente(),
            'pedidos': [
                {
                    'id': pedido.id,
                    'mesa_id': pedido.mesa_id,
                    'mesa': pedido.mesa.numero if pedido.mesa else None,
                    'tipo_pedido': pedido.tipo_pedido,
                    'estado': pedido.estado,
                    'grupo_id': pedido.grupo_pedido_id or pedido.id,
                    'cliente_id': pedido.cliente_id,
                    'cliente': pedido.cliente.nombre if pedido.cliente else '',
                    'cliente_apellido': pedido.cliente.apellido if pedido.cliente else '',
                    'cliente_cedula': pedido.cliente.numero_documento if pedido.cliente else '',
                    'mesero': pedido.usuario.username,
                    'notas': pedido.notas,
                    'subtotal': str(pedido.subtotal),
                    'impuesto': str(pedido.impuesto),
                    'descuento': str(pedido.descuento),
                    'propina': str(pedido.propina),
                    'cargo_delivery': str(pedido.cargo_delivery),
                    'cargo_servicios': str(pedido.cargo_servicios),
                    'servicios': serializar_lineas(pedido),
                    'zona_delivery_id': pedido.zona_delivery_id,
                    'zona_delivery_nombre': pedido.zona_delivery_nombre,
                    'total': str(pedido.total),
                    'creado_en': pedido.fecha_creacion.isoformat(),
                    'items': [
                        {
                            'id': detalle.id,
                            'producto': detalle.producto.nombre,
                            'cantidad': detalle.cantidad,
                            'precio_unitario': str(detalle.precio_unitario),
                            'peso_gramos': str(detalle.peso_gramos) if detalle.peso_gramos is not None else None,
                            'grupo_armado': detalle.grupo_armado,
                            'venta_por_peso': detalle.producto.venta_por_peso,
                            'subtotal': str(detalle.subtotal),
                            'notas': detalle.notas,
                            'adicionales': _serialize_detalle_adicionales(detalle),
                            'opciones': _serialize_detalle_opciones(detalle),
                        }
                        for detalle in pedido.detalles.all()
                    ],
                }
                for pedido in pedidos
            ],
        })

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except json.JSONDecodeError:
        return _auth_response({'ok': False, 'message': 'Formato JSON invalido.'}, status=400)

    raw_ids = data.get('pedido_ids')
    if not isinstance(raw_ids, list) or len(raw_ids) == 0:
        return _auth_response({'ok': False, 'message': 'Debes seleccionar al menos un pedido para cobrar.'}, status=400)

    try:
        pedido_ids = sorted({int(raw_id) for raw_id in raw_ids})
    except (TypeError, ValueError):
        return _auth_response({'ok': False, 'message': 'Hay un pedido invalido en la selección.'}, status=400)

    # Cliente obligatorio: cédula + nombre (apellido opcional). Siempre tipo "V".
    cedula = ''.join(ch for ch in str(data.get('cliente_cedula', '') or '') if ch.isalnum()).upper()
    cliente_nombre = ' '.join(str(data.get('cliente_nombre', '') or '').split())
    cliente_apellido = ' '.join(str(data.get('cliente_apellido', '') or '').split())
    if not cedula:
        return _auth_response({'ok': False, 'message': 'La cédula del cliente es obligatoria.'}, status=400)
    if not cliente_nombre:
        return _auth_response({'ok': False, 'message': 'El nombre del cliente es obligatorio.'}, status=400)

    # La nota nace SIN método de pago: el FK es obligatorio en el modelo, así que
    # se usa una cuenta USD activa (efectivo primero) como relleno interno. El
    # método real se elige al cobrar (nota_entrega_abono_view).
    metodo_pago = (
        VGMetodoPago.objects.filter(activo=True, moneda='USD', es_cashea=False)
        .order_by('-es_efectivo', 'id').first()
    )
    if metodo_pago is None:
        return _auth_response({'ok': False, 'message': 'No hay ninguna cuenta en dólares activa configurada.'}, status=400)

    # Descuento manual opcional (ej. cliente frecuente, cortesía, negociación en
    # dólares) — `monto_cobrar` es el monto FINAL que se le va a cobrar al
    # cliente (no lo que se resta): si la cuenta da $13.90 y se pone $10, se
    # cobran $10, así de directo. Vacío/ausente = sin descuento, se cobra el
    # total completo de los pedidos. El motivo es obligatorio si el monto
    # puesto termina siendo menor al total: es lo único que deja constancia
    # de POR QUÉ se cobró menos de lo que sumaban los pedidos, para auditoría.
    monto_cobrar_raw = data.get('monto_cobrar')
    monto_cobrar = None
    if monto_cobrar_raw not in (None, ''):
        try:
            monto_cobrar = Decimal(str(monto_cobrar_raw))
        except InvalidOperation:
            return _auth_response({'ok': False, 'message': 'El monto a cobrar no es válido.'}, status=400)
        if monto_cobrar < 0:
            return _auth_response({'ok': False, 'message': 'El monto a cobrar no puede ser negativo.'}, status=400)

    descuento_motivo = str(data.get('descuento_motivo', '') or '').strip()

    # A esta altura la nota de entrega todavia no tiene un cobro real: el dinero
    # se registra aparte en uno o varios abonos (nota_entrega_abono_view).
    referencia = f'COBRO-{timezone.now().strftime("%Y%m%d%H%M%S")}-{pedido_ids[0]}'

    with transaction.atomic():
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
                'detalles__opciones__preparacion', 'detalles__opciones__producto', 'detalles__opciones__grupo',
            )
        )
        found_ids = {pedido.id for pedido in pedidos}
        missing_ids = sorted(set(pedido_ids) - found_ids)
        if missing_ids:
            return _auth_response(
                {'ok': False, 'message': f'Los pedidos {missing_ids} no existen.'},
                status=400,
            )

        not_billable = sorted(pedido.id for pedido in pedidos if pedido.estado not in BILLABLE_ORDER_STATES)
        if not_billable:
            return _auth_response(
                {
                    'ok': False,
                    'message': f'Los pedidos {not_billable} ya no están listos para cobrar (revisa su estado actual).',
                },
                status=409,
            )

        # Si el cliente ya tiene una cuenta de estos pedidos y el pedido cambio desde entonces (se quito un item,
        # se agrego un servicio...), la nota saldria por un monto distinto al que el cliente tiene impreso. Se
        # frena ANTES de tocar inventario o estados; la cajera regenera la cuenta o confirma el monto actual.
        aviso_cuenta = cuenta_desactualizada(pedido_ids, pedidos)
        if aviso_cuenta is not None and (aviso_cuenta['requiere_regenerar'] or not data.get('confirmar_monto_cuenta')):
            return _auth_response(respuesta_cuenta_desactualizada(aviso_cuenta), status=409)

        # Las validaciones del monto/descuento van ANTES de cerrar pedidos y descontar inventario: un `return` dentro
        # de este atomic() confirma lo ya hecho, asi que rechazar mas abajo dejaba los pedidos pagados y el stock
        # descontado aunque la respuesta fuera un error.
        total_cobrado = sum((pedido.total for pedido in pedidos), Decimal('0'))
        if monto_cobrar is not None and monto_cobrar > total_cobrado:
            return _auth_response({
                'ok': False,
                'message': f'El monto a cobrar (${monto_cobrar}) no puede ser mayor al total de la cuenta (${total_cobrado}).',
            }, status=400)

        total_con_descuento = monto_cobrar if monto_cobrar is not None else total_cobrado
        descuento_monto = (total_cobrado - total_con_descuento) if monto_cobrar is not None else Decimal('0')
        if descuento_monto > 0 and not descuento_motivo:
            return _auth_response({'ok': False, 'message': 'Indica el motivo del descuento.'}, status=400)

        components_by_preparation, yields_by_preparation = _load_preparation_structure()
        ingredient_costs = {
            row['id']: _costo_unitario_efectivo(row['costo_unitario'], row['precio_compra'], row['peso_real'])
            for row in VGIngrediente.objects.values('id', 'costo_unitario', 'precio_compra', 'peso_real')
        }
        preparation_cost_map = _compute_preparation_cost_map(components_by_preparation, ingredient_costs, yields_by_preparation)
        unit_cost_cache = {}

        # La tasa que se le dijo al cliente en su pre-factura (si sigue vigente y cubre estos pedidos) manda sobre la
        # tasa BCV de este instante; 'usar_tasa_actual' es la salida explicita de la cajera (ver tasa_cuenta.py).
        tasa_resuelta = resolver_tasa_cuenta(pedido_ids, usar_tasa_actual=bool(data.get('usar_tasa_actual')))
        tasa_cambio_pago = tasa_resuelta['tasa']
        for pedido in pedidos:
            # El dinero de la nota de entrega se cobra aparte, en uno o varios
            # abonos (ver nota_entrega_abono_view) — acá solo se cierra el
            # pedido (inventario descontado, cocina cerrada), igual que ya
            # hacía _emitir_factura para una factura con saldo pendiente.
            pedido.estado = 'pagado'
            pedido.actualizado_por = request.user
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
                        motivo=f'Venta — Pedido #{pedido.id}{_texto_merma(merma_por_ingrediente.get(ingrediente_id), ingredient.unidad_medida)}',
                        id_referencia=pedido.id,
                        creado_por=request.user,
                    )

        # El cobro directo (mesero o cajera) siempre genera una nota de entrega —
        # el recibo de venta sin efecto fiscal que hoy reemplaza a la factura
        # mientras el SENIAT termina de homologar el sistema (ver VGNotaEntrega).
        # Igual que una factura, nace con saldo pendiente por el total: el
        # dinero se registra aparte como uno o varios abonos
        # (nota_entrega_abono_view), no en el momento de la emisión. El total
        # ya sale con el descuento aplicado (si hay); descuento_monto/_motivo
        # quedan guardados aparte para que quede constancia de cuánto se
        # descontó y por qué (auditoría) sin perder el total original de los
        # pedidos, que sigue viviendo en cada VGPedido.total.
        cliente, cliente_creado = VGCliente.objects.get_or_create(
            tipo_documento='V',
            numero_documento=cedula,
            defaults={'nombre': cliente_nombre, 'apellido': cliente_apellido},
        )
        if not cliente_creado:
            # Cedula ya registrada: se reutiliza y, si la cajera corrigio el
            # nombre/apellido, se actualiza el mismo registro (nunca se crea
            # otro). Un campo vacio no borra uno ya guardado.
            cambios = []
            if cliente_nombre and cliente.nombre != cliente_nombre:
                cliente.nombre = cliente_nombre
                cambios.append('nombre')
            if cliente_apellido and cliente.apellido != cliente_apellido:
                cliente.apellido = cliente_apellido
                cambios.append('apellido')
            if cambios:
                cliente.save(update_fields=cambios)
        nota_entrega = VGNotaEntrega.objects.create(
            cliente=cliente,
            metodo_pago=metodo_pago,
            total=total_con_descuento,
            saldo_pendiente=total_con_descuento,
            estado='pendiente_pago',
            moneda='USD',
            tasa_cambio_referencia=tasa_cambio_pago,
            referencia=referencia,
            descuento_monto=descuento_monto,
            descuento_motivo=descuento_motivo,
            creado_por=request.user,
            actualizado_por=request.user,
        )
        nota_entrega.pedidos.set(pedidos)

    try:
        impreso, motivo_no_impreso = imprimir_nota_entrega_caja(nota_entrega)
    except Exception as exc:
        logger.exception('Fallo al imprimir la nota de entrega %s', nota_entrega.codigo)
        impreso, motivo_no_impreso = False, f'No se pudo imprimir: {exc}'

    return _auth_response({
        'ok': True,
        'message': f'Se cobraron {len(pedidos)} pedido(s) correctamente.',
        'impreso': bool(impreso),
        'motivo_no_impreso': motivo_no_impreso or '',
        'nota_entrega': {
            'id': nota_entrega.id,
            'codigo': nota_entrega.codigo,
            'referencia': referencia,
            'total': str(total_con_descuento),
            'saldo_pendiente': str(nota_entrega.saldo_pendiente),
            'estado': nota_entrega.estado,
            'moneda': nota_entrega.moneda,
            'tasa_cambio_referencia': str(nota_entrega.tasa_cambio_referencia or ''),
            'cliente': {'id': cliente.id, 'nombre': cliente.nombre, 'apellido': cliente.apellido, 'documento': f'V-{cliente.numero_documento}'},
            'descuento_monto': str(descuento_monto),
            'descuento_motivo': descuento_motivo,
            'pedidos': [pedido.id for pedido in pedidos],
            'tasa_cambio_referencia': str(tasa_cambio_pago) if tasa_cambio_pago is not None else None,
            'tasa_origen': tasa_resuelta['origen'],
            'tasa_prefactura': (f"PF-{tasa_resuelta['prefactura'].numero:06d}" if tasa_resuelta['prefactura'] else None),
            'tasa_prefactura_vencida': tasa_resuelta['vencio'],
        },
    }, status=201)


@method_decorator(csrf_exempt, name='dispatch')
class LoginView(generics.GenericAPIView):
    authentication_classes = []
    permission_classes = []

    def post(self, request, *args, **kwargs):
        if request.content_type and 'application/json' in request.content_type:
            data = json.loads(request.body.decode('utf-8')) if request.body else {}
        else:
            data = request.POST.dict()

        username = str(data.get('username', '')).strip()
        password = str(data.get('password', ''))

        # El identificador puede ser username o email, y ambos se comparan
        # sin distinguir mayusculas: el mesero que teclea "jhoan" tiene que
        # poder entrar igual que si escribe "Jhoan" o su correo. Resolvemos
        # primero el usuario y despues validamos la contrasena con
        # authenticate(), que es quien aplica el hasher y comprueba is_active.
        candidato = None
        if username:
            candidato = (
                VGUsuario.objects
                .filter(Q(username__iexact=username) | Q(email__iexact=username))
                .order_by('id')
                .first()
            )

        user = (
            authenticate(request, username=candidato.username, password=password)
            if candidato is not None
            else None
        )
        if user is None:
            return _auth_response({'authenticated': False, 'message': 'Credenciales inválidas'}, status=401)

        login(request, user)
        return _auth_response({
            'authenticated': True,
            'message': 'Bienvenido al sistema',
            'user': {
                'username': user.username,
                'email': user.email,
                'role': _get_role_name(user),
                'is_admin': _is_admin_user(user),
                'is_owner': _is_owner_user(user),
            },
        })


class SessionStatusView(generics.GenericAPIView):
    permission_classes = []

    def get(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            return _auth_response({
                'authenticated': True,
                'user': {
                    'username': request.user.username,
                    'email': request.user.email,
                    'role': _get_role_name(request.user),
                    'is_admin': _is_admin_user(request.user),
                    'is_owner': _is_owner_user(request.user),
                },
            })

        return _auth_response({'authenticated': False})


@method_decorator(csrf_exempt, name='dispatch')
class LogoutView(generics.GenericAPIView):
    permission_classes = []

    def get(self, request, *args, **kwargs):
        logout(request)
        return _auth_response({'authenticated': False, 'message': 'Sesion cerrada'})

    def post(self, request, *args, **kwargs):
        logout(request)
        return _auth_response({'authenticated': False, 'message': 'Sesion cerrada'})

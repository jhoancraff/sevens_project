"""
Impresión de comandas en impresoras térmicas de red (ESC/POS crudo por TCP/9100),
una por impresora física (ip:puerto). Las categorías de producto que comparten la
misma impresora (ej: Carnes y Guarniciones apuntando a la impresora de cocina) se
combinan en un solo ticket, para que un plato armado con líneas de varias categorías
no salga partido en dos comandas.

Sin dependencias externas: solo `socket` de la librería estándar. Cada impresora vive
en la misma LAN que el servidor, así que basta con abrir un socket a su IP fija y
mandarle los bytes ESC/POS — el mismo mecanismo que `printf ... | nc <ip> 9100`.
"""
import socket
import time
import logging
from decimal import Decimal

from django.utils import timezone

logger = logging.getLogger(__name__)

ESC = b'\x1b'
GS = b'\x1d'
FS = b'\x1c'
INIT = ESC + b'@'
BOLD_ON = ESC + b'E' + b'\x01'
BOLD_OFF = ESC + b'E' + b'\x00'
ALIGN_CENTER = ESC + b'a' + b'\x01'
ALIGN_LEFT = ESC + b'a' + b'\x00'
DOUBLE_SIZE = GS + b'!' + b'\x11'
DOUBLE_HEIGHT = GS + b'!' + b'\x01'
NORMAL_SIZE = GS + b'!' + b'\x00'
CUT = GS + b'V' + b'\x00'
FEED = b'\n'
# Dos intentos distintos de hacer sonar el pitido de la impresora, mandados juntos: en
# la práctica no hay un comando universal y cada clon implementa uno u otro (o ninguno,
# si el buzzer está deshabilitado por configuración interna del equipo — ver el
# docstring de _build_ticket_bytes). Un comando ESC no reconocido por el firmware
# normalmente se descarta sin imprimir basura, así que mandar ambos es seguro.
#
# 1) Pulso de apertura de gaveta de dinero (ESC p m t1 t2): en muchas impresoras
#    "todo en uno" el buzzer interno está cableado al mismo pulso que abre la gaveta.
CASH_DRAWER_KICK = ESC + b'p' + b'\x00' + b'\x19' + b'\xfa'
# 2) Comando de buzzer real de ESC/POS (ESC B n t: suena n veces, duración t) — el mismo
#    que usa la librería python-escpos (BUZZER = ESC + b'B'), soportado por varias marcas.
BUZZER_ALT = ESC + b'B' + b'\x03' + b'\x03'

ENCODING = 'cp1252'
LINE_WIDTH = 32
CONNECT_TIMEOUT_SECONDS = 4

# Según la página web del equipo DP80UL-01, el code page activo es WCP1252 (16).
ESC_POS_WCP1252 = ESC + b't' + b'\x10'
KANJI_OFF = FS + b'.'


def _text(value):
    return str(value or '').encode(ENCODING, errors='replace')


def _tipo_pedido_label(tipo_pedido):
    return {'llevar': 'Para llevar', 'delivery': 'Delivery'}.get(tipo_pedido, 'Local')


def _hora_local_del_pedido(pedido):
    return timezone.localtime(pedido.fecha_creacion).strftime('%d/%m %H:%M')


def _cantidad_label(detalle):
    if detalle.peso_gramos:
        return f'{int(detalle.peso_gramos)} g'
    return f'{detalle.cantidad}x'


def _group_detalles_por_plato(detalles):
    """Agrupa VGDetallePedido por grupo_armado (ver 'armar plato'). Usado por el recibo de
    caja (impresion_lpd.py), que es un solo ticket consolidado sin repartir por estación —
    a diferencia de _group_items_por_plato, que agrupa los ítems YA separados por destino
    de esta comanda de cocina."""
    grupos = {}
    sueltos = []
    for detalle in detalles:
        if detalle.grupo_armado:
            grupos.setdefault(detalle.grupo_armado, []).append(detalle)
        else:
            sueltos.append(detalle)
    platos = [(grupo_id, grupos[grupo_id]) for grupo_id in sorted(grupos)]
    return platos, sueltos


def _destino_categoria(categoria):
    """(ip, puerto) de la impresora de esta categoría, o None si no tiene una asignada
    (una categoría sin IP simplemente no imprime nada — mismo criterio ya usado en toda
    la app, ver AnalysPrintersPage)."""
    if categoria is None or not categoria.ip_impresora:
        return None
    return (categoria.ip_impresora, categoria.puerto_impresora)


def _destino_categoria_secundaria(categoria):
    """(ip, puerto) de la impresora SECUNDARIA de esta categoría, o None si no tiene una
    asignada. A diferencia de _destino_categoria, esta impresora nunca recibe el ticket
    completo: solo una copia reducida de las líneas principales de la categoría (ver
    _render_linea_reducida) — ej: Especialidad de la Casa imprimiendo el corte en cocina
    (destino primario) Y en la parrilla (destino secundario)."""
    if categoria is None or not categoria.ip_impresora_secundaria:
        return None
    return (categoria.ip_impresora_secundaria, categoria.puerto_impresora_secundaria)


def _detalle_nombre(detalle):
    producto = getattr(detalle, 'producto', None)
    if producto is None:
        return 'Plato eliminado'
    nombre = getattr(producto, 'nombre', None)
    return nombre or 'Plato eliminado'


def _render_detalle_principal(detalle, cantidad_override=None):
    """
    Línea principal de un detalle (cantidad/peso + nombre + notas + adicionales +
    opciones de grupos CURADOS). Las opciones de grupos DINÁMICOS (categoria_opciones,
    ej. un acompañante elegido de Guarniciones) quedan afuera a propósito: esas se
    imprimen aparte, en la comanda de la categoría de ESE acompañante, ver
    _render_acompanante y _collect_print_items.

    `cantidad_override`, si viene, reemplaza la cantidad/peso propios de ESTE detalle por
    un conteo consolidado (ver _consolidar_items) — usado cuando el mismo ítem suelto se
    repite varias veces en el pedido y se quiere imprimir una sola línea "Nx nombre" en
    vez de una línea por repetición.
    """
    out = bytearray()
    etiqueta = f'{cantidad_override}x' if cantidad_override is not None else _cantidad_label(detalle)
    out += _text(f'{etiqueta} {_detalle_nombre(detalle)}') + FEED
    if detalle.notas:
        out += _text(f'  * {detalle.notas}') + FEED
    for opcion in detalle.opciones.all():
        if opcion.producto_id:
            continue
        preparacion = getattr(opcion, 'preparacion', None)
        nombre_opcion = getattr(preparacion, 'nombre', None) or 'Opción eliminada'
        out += _text(f'  » {opcion.grupo_nombre}: {nombre_opcion}') + FEED
    for adicional in detalle.adicionales.all():
        preparacion = getattr(adicional, 'preparacion', None)
        nombre_adicional = getattr(preparacion, 'nombre', None) or 'Adicional eliminado'
        out += _text(f'  + {adicional.cantidad}x {nombre_adicional}') + FEED
    return bytes(out)


def _render_acompanante(opcion, cantidad=1, etiqueta=None, referencia=None):
    """Línea de un acompañante de grupo dinámico (VGDetallePedidoOpcion.producto), que
    imprime en su propia comanda en vez de pegado a la línea principal del plato.
    `cantidad` > 1 cuando el mismo acompañante se consolidó porque varios platos armados
    del mismo pedido eligieron la misma guarnición (ver _consolidar_items) — ej. 4 platos
    con "Yuca al vapor" de acompañante imprimen una sola línea "4x Yuca al vapor" en vez
    de repetirse dentro de cada bloque "PLATO N"."""
    out = bytearray()
    if etiqueta is not None:
        prefijo = f'{etiqueta} ' if etiqueta else ''
    else:
        prefijo = f'{cantidad}x ' if cantidad != 1 else ''
    out += _text(f'{prefijo}{opcion.producto.nombre}') + FEED
    if referencia:
        out += _text(f'  para {referencia}') + FEED
    return bytes(out)


def _calcular_porcion(opcion, detalle):
    """
    Porción de la guarnición para la comanda (ver api_views.racion_acompanante_para_comanda: las mismas reglas
    que el descuento de inventario). Si algo falla (datos raros) devuelve None y la guarnición sale solo con
    su nombre, como siempre: nunca se pierde una comanda por esto.
    """
    try:
        from .api_views import racion_acompanante_para_comanda  # import tardío: api_views importa este módulo
        return racion_acompanante_para_comanda(opcion, detalle)
    except Exception:
        logger.exception('No se pudo calcular la porción de %s para el detalle %s.', opcion.producto_id, detalle.id)
        return None


def _num(valor):
    """200.00 -> '200'; 0.50 -> '0.5'."""
    valor = Decimal(valor)
    if valor == valor.to_integral_value():
        return str(int(valor))
    return format(valor.normalize(), 'f')


def _etiqueta_porcion(unidad, valor):
    if unidad == 'g':
        return f'{_num(valor)} g'
    if unidad == 'rac':
        return f'{_num(valor)} ración' if Decimal(valor) == 1 else f'{_num(valor)} raciones'
    return f'{_num(valor)}x'


def _plato_de_la_guarnicion(item):
    """('Punta', '500 g' | '') del plato al que acompaña esta guarnición."""
    detalle = item.get('detalle_padre')
    if detalle is None:
        return ('', '')
    peso = f'{_num(detalle.peso_gramos)} g' if detalle.peso_gramos else ''
    return (_detalle_nombre(detalle), peso)


def _porcion_de_grupo(items):
    """
    Cantidad y referencia que se escriben junto a una guarnición. `items` son las apariciones (ya agrupadas por
    _clave_consolidacion: misma guarnición, misma unidad y mismo plato) de esa guarnición: se suman las
    porciones y los platos. Devuelve {'etiqueta': '200 g' | '3x' | '' , 'referencia': 'Punta 500 g' | ''}.
    """
    porciones = [item.get('porcion') for item in items]
    nombre, peso = _plato_de_la_guarnicion(items[0])
    padres = {
        item['detalle_padre'].id: Decimal(item['detalle_padre'].cantidad or 1)
        for item in items if item.get('detalle_padre')
    }
    platos = sum(padres.values(), Decimal('0'))
    referencia = ''
    if nombre:
        prefijo = f'{_num(platos)}x ' if platos > 1 else ''
        referencia = f'{prefijo}{nombre} {peso}'.strip()
    if all(porcion is not None for porcion in porciones):
        etiqueta = _etiqueta_porcion(porciones[0]['unidad'], sum((p['valor'] for p in porciones), Decimal('0')))
    else:
        etiqueta = f'{len(items)}x' if len(items) > 1 else ''
    return {'etiqueta': etiqueta, 'referencia': referencia}


def _collect_print_items(detalles):
    """
    Arma la lista de ítems a imprimir a partir de los detalles del pedido: uno por línea
    principal (ruteado según la categoría de ESE producto) y uno aparte por cada
    acompañante de un grupo dinámico (ej. "Yuca al vapor" elegida de Guarniciones para
    acompañar una Punta trasera) — así la carne sale en la comanda de Parrilla y el
    acompañante en la de Cocina, aunque vengan en la misma línea de pedido. Los
    acompañantes de grupos curados (preparacion, sin producto — ej. Arepas/Casabe) NO
    generan un ítem aparte: siguen impresos pegados a la línea principal, igual que
    siempre, dentro de _render_detalle_principal.

    Cada ítem: {'destino': (ip, puerto) | None, 'categoria': VGCategoriaProducto | None,
                'grupo_armado': int | None, 'tipo': 'principal' | 'acompanante',
                'detalle': VGDetallePedido | None, 'opcion': VGDetallePedidoOpcion | None}.
    """
    items = []
    for detalle in detalles:
        categoria = detalle.producto.categoria
        items.append({
            'destino': _destino_categoria(categoria),
            'categoria': categoria,
            'grupo_armado': detalle.grupo_armado,
            'tipo': 'principal',
            'detalle': detalle,
            'opcion': None,
        })
        for opcion in detalle.opciones.all():
            if not opcion.producto_id:
                continue
            acomp_categoria = opcion.producto.categoria
            items.append({
                'destino': _destino_categoria(acomp_categoria),
                'categoria': acomp_categoria,
                'grupo_armado': detalle.grupo_armado,
                'tipo': 'acompanante',
                'detalle': None,
                'opcion': opcion,
                # Para escribir cuanto lleva de esta guarnicion y de que plato es (ver _porcion_acompanante).
                'detalle_padre': detalle,
                'porcion': _calcular_porcion(opcion, detalle),
            })
    return items


def _render_item_individual(item):
    """Renderiza un ítem tal cual (sin consolidar), para cuando va dentro de un bloque
    "PLATO N" — ver _split_items_para_ticket."""
    if item['tipo'] == 'acompanante':
        porcion = _porcion_de_grupo([item])
        return _render_acompanante(item['opcion'], etiqueta=porcion['etiqueta'], referencia=porcion['referencia'])
    return _render_detalle_principal(item['detalle'])


def _es_prioritario(grupo_items):
    """True si algún ítem del plato pertenece a una categoría con prioridad_comanda (ej.
    Entrada) — ese plato debe imprimirse primero y con su propio encabezado "PLATO N"
    aunque sea una sola línea (ver _split_items_para_ticket y _plato_categoria_label)."""
    return any(item['categoria'] is not None and item['categoria'].prioridad_comanda for item in grupo_items)


def _etiqueta_categoria(categoria):
    """Nombre de la categoría para escribirlo en la comanda, o '' si es una categoría oculta (activa=False): las
    ocultas existen solo para armar opciones (ej. las guarniciones de un plato) y nunca se imprimen."""
    if categoria is None or not categoria.activa:
        return ''
    return categoria.nombre.upper()


def _titulo_estacion(categorias):
    """
    Título de la comanda: las categorías VISIBLES que imprimen en esa impresora, sin repetir. Las ocultas no cuentan.
    Si todas lo son (ej. el ticket solo trae una guarnición de una categoría oculta), se usan las categorías visibles
    que normalmente imprimen en esa misma impresora; si no hay ninguna, "COMANDA".
    """
    visibles = sorted({categoria.nombre.upper() for categoria in categorias if categoria.activa})
    if visibles:
        return ' / '.join(visibles)
    referencia = next((categoria for categoria in categorias if categoria.ip_impresora), None)
    if referencia is not None:
        from .models import VGCategoriaProducto  # import tardío: los modelos importan este módulo indirectamente
        habituales = list(
            VGCategoriaProducto.objects
            .filter(ip_impresora=referencia.ip_impresora, puerto_impresora=referencia.puerto_impresora, activa=True)
            .order_by('nombre').values_list('nombre', flat=True)
        )
        if habituales:
            return ' / '.join(nombre.upper() for nombre in habituales)
    return 'COMANDA'


def _titulo_plato(numero, etiqueta, mayusculas=True):
    """"PLATO 2 - CARNES", o solo "PLATO 2" si la categoría no se imprime (oculta)."""
    base = 'PLATO' if mayusculas else 'Plato'
    return f'{base} {numero} - {etiqueta}' if etiqueta else f'{base} {numero}'


def _plato_categoria_label(items):
    """Nombres de categoría (sin repetir, en mayúsculas) de los ítems de un plato, para el
    encabezado "PLATO N - CATEGORÍA". Normalmente es una sola (ej. "ENTRADA"); si el plato
    combina categorías distintas (armado manual mezclando productos) se listan todas."""
    nombres = sorted({_etiqueta_categoria(item['categoria']) for item in items} - {''})
    return ' / '.join(nombres)


def _split_items_para_ticket(items):
    """
    Separa los ítems YA filtrados para un ticket (una impresora/estación) en bloques
    "PLATO N" y en un grupo consolidable.

    Un plato armado (grupo_armado) conserva su bloque "PLATO N" en ESTE ticket cuando
    aporta más de un ítem a este mismo ticket — el caso real es una impresora que combina
    varias categorías (ej. Carnes + Guarniciones en una sola impresora de cocina), donde
    vale la pena ver "PLATO 1: Churrasco / Yuca al vapor" junto para no partir la
    composición del plato — o cuando el plato pertenece a una categoría con
    prioridad_comanda (ver _es_prioritario): esas siempre se muestran en su propio bloque,
    aunque sea una sola línea, porque lo que importa ahí es que resalten, no agrupar
    varias líneas. Si en cambio cada categoría tiene su propia impresora (lo más común) y
    ninguna es prioritaria, esta estación solo recibe UN ítem de ese plato armado (ej. solo
    la guarnición, porque la carne se fue a la impresora de Parrilla) — ese ítem suelto en
    este ticket entra al grupo consolidable igual que cualquier guarnición pedida aparte,
    así 1, 2, 3 o 4 platos que eligieron la misma guarnición terminan en una sola línea
    "Nx nombre" en vez de un "PLATO N" por cada uno.

    Los platos prioritarios siempre se ordenan antes que el resto (y entre ellos, por
    grupo_id) para que impriman primero en el ticket sin importar en qué orden el mesero
    los agregó al pedido — el número que se les asignó (grupo_id) ya viene renumerado con
    ese mismo criterio desde el carrito (ver grupoDisplayMap en NewOrderPage/EditOrderPage),
    pero este orden de impresión no depende de eso: se recalcula acá también para que un
    pedido viejo (de antes de esta prioridad) o una reimpresión salgan igual de bien.
    """
    por_grupo = {}
    consolidables = []
    for item in items:
        if item['grupo_armado']:
            por_grupo.setdefault(item['grupo_armado'], []).append(item)
        else:
            consolidables.append(item)

    platos = []
    for grupo_id, grupo_items in por_grupo.items():
        if len(grupo_items) > 1 or _es_prioritario(grupo_items):
            platos.append((grupo_id, grupo_items))
        else:
            consolidables.extend(grupo_items)
    platos.sort(key=lambda par: (0 if _es_prioritario(par[1]) else 1, par[0]))
    return platos, consolidables


def _clave_consolidacion(item):
    """Identidad de un ítem consolidable para agrupar repeticiones: mismo producto y
    mismas personalizaciones (notas/adicionales/opciones curadas) — si algo lo distingue
    (ej. "sin sal" en una sola de cuatro yucas), esa fila queda en su propio grupo en vez
    de mezclarse con las demás."""
    if item['tipo'] == 'acompanante':
        # Las guarniciones solo se juntan si son del mismo plato (mismo nombre y peso): "800 g Yuca, para 4x
        # Punta 500 g" informa; mezclar platos de pesos distintos no.
        porcion = item.get('porcion')
        return ('acompanante', item['opcion'].producto_id, porcion['unidad'] if porcion else None, _plato_de_la_guarnicion(item))
    detalle = item['detalle']
    if detalle.peso_gramos or any(opcion.producto_id for opcion in detalle.opciones.all()):
        # Un corte por peso es una pieza física distinta con sus propios gramos, y un plato con guarniciones
        # dinámicas lleva las suyas: juntarlos ("2x Punta") perdería los gramos y a quién acompaña cada guarnición.
        return ('principal', 'unico', detalle.id)
    adicionales = tuple(sorted((a.preparacion_id, a.cantidad) for a in detalle.adicionales.all()))
    opciones_curadas = tuple(sorted(
        (o.grupo_nombre, o.preparacion_id) for o in detalle.opciones.all() if not o.producto_id
    ))
    return ('principal', detalle.producto_id, detalle.notas or '', adicionales, opciones_curadas)


def _cantidad_item(item):
    if item['tipo'] == 'acompanante':
        return 1
    return item['detalle'].cantidad or 1


def _consolidar_grupos(items):
    """
    Agrupa ítems consolidables idénticos (mismo producto y misma personalización) y los
    combina en una sola línea "Nx nombre" — así si el mismo pedido pide 1, 2, 3 o 4
    guarniciones del mismo tipo, sea como plato suelto o como acompañante de platos
    armados distintos, la comanda de esa estación imprime un solo renglón consolidado en
    vez de repetirlo una vez por cada aparición. Si solo hay una fila para ese producto,
    se imprime igual que siempre (con su cantidad/peso propio, sin forzar el prefijo "1x").
    Devuelve una lista de {'item', 'cantidad' (el total consolidado, o None si no se repite)},
    en el orden en que cada producto apareció primero. La usan el ticket de texto
    (_consolidar_items) y el gráfico (_bloques_comanda), para que ambos digan lo mismo.
    """
    grupos = {}
    orden = []
    for item in items:
        clave = _clave_consolidacion(item)
        if clave not in grupos:
            grupos[clave] = {'item': item, 'cantidad_total': 0, 'num_filas': 0}
            orden.append(clave)
        grupos[clave]['cantidad_total'] += _cantidad_item(item)
        grupos[clave]['num_filas'] += 1
        grupos[clave].setdefault('items', []).append(item)

    resultado = []
    for clave in orden:
        grupo = grupos[clave]
        hay_repeticion = grupo['num_filas'] > 1
        resultado.append({
            'item': grupo['item'],
            'cantidad': grupo['cantidad_total'] if hay_repeticion else None,
            'porcion': _porcion_de_grupo(grupo['items']) if grupo['item']['tipo'] == 'acompanante' else None,
        })
    return resultado


def _consolidar_items(items):
    """Renders de texto (bytes) de los ítems consolidados, ver _consolidar_grupos."""
    renders = []
    for grupo in _consolidar_grupos(items):
        item = grupo['item']
        if item['tipo'] == 'acompanante':
            renders.append(_render_acompanante(
                item['opcion'], etiqueta=grupo['porcion']['etiqueta'], referencia=grupo['porcion']['referencia'],
            ))
        else:
            renders.append(_render_detalle_principal(item['detalle'], cantidad_override=grupo['cantidad']))
    return renders


def _build_ticket_texto_bytes(pedido, categorias, items):
    mesa_label = f'Mesa {pedido.mesa.numero}' if pedido.mesa else 'Sin mesa'
    hora = _hora_local_del_pedido(pedido)
    # Un mismo ticket puede combinar varias categorías cuando comparten impresora
    # (ej: Carnes + Guarniciones + Entradas en la impresora de cocina). Ya no se
    # etiqueta cada línea con su categoría (el título "PLATO N" en negrita ya separa
    # cada plato); este encabezado solo indica qué estación imprimió el ticket.
    encabezado = _titulo_estacion(categorias)

    out = bytearray()
    # Secuencia mínima robusta para este equipo: reset ESC/POS + salir de modo
    # Kanji + fijar code page Windows-1252 antes de enviar texto.
    out += INIT
    out += KANJI_OFF
    out += ESC_POS_WCP1252
    # Pitido apenas llega la comanda (ver CASH_DRAWER_KICK / BUZZER_ALT) — antes de
    # imprimir cualquier texto, para que la cocina lo escuche de inmediato y no al
    # terminar de imprimir todo el ticket.
    out += CASH_DRAWER_KICK
    out += BUZZER_ALT
    out += ALIGN_CENTER
    out += BOLD_ON
    out += _text('SEVEN') + FEED
    out += BOLD_OFF
    out += _text(encabezado) + FEED
    out += ALIGN_LEFT
    out += _text('=' * LINE_WIDTH) + FEED
    # Cliente, mesa y mesero en negrita y doble alto: son el primer dato que
    # ubica al cocinero/bartender al recibir la comanda (a quién/qué mesa va,
    # quién lo tomó) — con prioridad en las 3 estaciones (cocina, parrilla,
    # bar), antes que cualquier otro dato.
    out += BOLD_ON + DOUBLE_HEIGHT
    out += _text(f'Pedido #{pedido.id}') + FEED
    if getattr(pedido, 'es_ronda_comanda', False):
        out += _text('RONDA ADICIONAL') + FEED
    if getattr(pedido, 'es_reimpresion_comanda', False):
        out += _text('REIMPRESION') + FEED
    out += _text(f'Cliente: {pedido.cliente.nombre if pedido.cliente else "Consumidor Final"}') + FEED
    out += _text(mesa_label) + FEED
    out += _text(f'Mesero: {pedido.usuario.username}') + FEED
    out += NORMAL_SIZE + BOLD_OFF
    out += _text(_tipo_pedido_label(pedido.tipo_pedido)) + FEED
    out += _text(hora) + FEED
    out += _text('=' * LINE_WIDTH) + FEED

    # Un plato armado solo conserva su título "PLATO N" en este ticket cuando aporta más
    # de un ítem a ESTE ticket (ver _split_items_para_ticket) — el caso de una impresora
    # que combina varias categorías del mismo plato. Todo lo demás (sueltos, y platos
    # armados de los que este ticket solo recibió una línea) se consolida (ver
    # _consolidar_items): si el mismo producto se repite varias veces en el pedido — sea
    # la guarnición de 4 platos distintos o 4 yucas pedidas sueltas — se imprime una sola
    # línea "Nx nombre" en vez de repetirla.
    platos, consolidables = _split_items_para_ticket(items)
    renders_consolidados = _consolidar_items(consolidables)

    primer_bloque = True
    for grupo_id, plato_items in platos:
        if not primer_bloque:
            out += _text('-' * LINE_WIDTH) + FEED
        primer_bloque = False
        etiqueta_categoria = _plato_categoria_label(plato_items)
        texto_plato = f'PLATO {grupo_id} - {etiqueta_categoria}' if etiqueta_categoria else f'PLATO {grupo_id}'
        out += BOLD_ON + DOUBLE_HEIGHT
        out += _text(texto_plato) + FEED
        out += NORMAL_SIZE + BOLD_OFF
        for item in plato_items:
            out += _render_item_individual(item)
    for render in renders_consolidados:
        if not primer_bloque:
            out += _text('-' * LINE_WIDTH) + FEED
        primer_bloque = False
        out += render

    if pedido.notas:
        out += _text('=' * LINE_WIDTH) + FEED
        out += _text(f'Nota: {pedido.notas}') + FEED

    out += FEED + FEED + FEED + FEED
    out += CUT
    return bytes(out)


def _render_linea_reducida(detalle):
    """Línea mínima de un detalle para la impresora SECUNDARIA de su categoría (ej.
    Parrilla): cantidad/peso + nombre + nota — sin guarniciones (VGDetallePedidoOpcion)
    ni adicionales, que no le competen a quien solo cocina el corte."""
    out = bytearray()
    out += _text(f'{_cantidad_label(detalle)} {detalle.producto.nombre}') + FEED
    if detalle.notas:
        out += _text(f'  * {detalle.notas}') + FEED
    return bytes(out)


def _build_ticket_secundario_texto_bytes(pedido, categoria, detalles):
    """
    Ticket reducido para la impresora secundaria de `categoria`: mismo encabezado que el
    ticket normal, pero el cuerpo son solo las líneas principales de esta categoría (sin
    guarniciones ni adicionales — ver _render_linea_reducida), una por una y sin
    consolidar: cada línea es una pieza física distinta con su propio peso, consolidarlas
    (como hace _consolidar_items en el ticket primario) perdería esa información. Si el
    detalle tiene grupo_armado se antepone 'Plato N' como referencia para cruzarlo con la
    comanda completa de cocina.
    """
    mesa_label = f'Mesa {pedido.mesa.numero}' if pedido.mesa else 'Sin mesa'
    hora = _hora_local_del_pedido(pedido)

    out = bytearray()
    out += INIT
    out += KANJI_OFF
    out += ESC_POS_WCP1252
    out += CASH_DRAWER_KICK
    out += BUZZER_ALT
    out += ALIGN_CENTER
    out += BOLD_ON
    out += _text('SEVEN') + FEED
    out += BOLD_OFF
    out += _text(_titulo_estacion([categoria])) + FEED
    out += ALIGN_LEFT
    out += _text('=' * LINE_WIDTH) + FEED
    # Mismo criterio de prioridad que el ticket completo (ver _build_ticket_bytes):
    # cliente, mesa y mesero primero, en negrita y doble alto — esta impresora
    # secundaria (típicamente la parrilla) antes solo traía pedido y mesa.
    out += BOLD_ON + DOUBLE_HEIGHT
    out += _text(f'Pedido #{pedido.id}') + FEED
    if getattr(pedido, 'es_ronda_comanda', False):
        out += _text('RONDA ADICIONAL') + FEED
    if getattr(pedido, 'es_reimpresion_comanda', False):
        out += _text('REIMPRESION') + FEED
    out += _text(f'Cliente: {pedido.cliente.nombre if pedido.cliente else "Consumidor Final"}') + FEED
    out += _text(mesa_label) + FEED
    out += _text(f'Mesero: {pedido.usuario.username}') + FEED
    out += NORMAL_SIZE + BOLD_OFF
    out += _text(_tipo_pedido_label(pedido.tipo_pedido)) + FEED
    out += _text(hora) + FEED
    out += _text('=' * LINE_WIDTH) + FEED

    for detalle in detalles:
        if detalle.grupo_armado:
            out += BOLD_ON + _text(_titulo_plato(detalle.grupo_armado, _etiqueta_categoria(categoria), mayusculas=False)) + BOLD_OFF + FEED
        out += _render_linea_reducida(detalle)

    out += FEED + FEED + FEED + FEED
    out += CUT
    return bytes(out)


# ---------------------------------------------------------------------------
# Comanda gráfica (ver comanda_grafica.py): misma información que el ticket de texto, dibujada
# como imagen. Si algo falla al dibujar, se imprime el ticket de texto de siempre.
# ---------------------------------------------------------------------------
def _comanda_grafica_activa():
    from django.conf import settings
    return bool(getattr(settings, 'COMANDA_GRAFICA', True))


def _ancho_comanda():
    from django.conf import settings
    ancho = int(getattr(settings, 'COMANDA_ANCHO_PUNTOS', 576) or 576)
    return max(8, ancho - ancho % 8)


def _linea_comanda(item, cantidad=None):
    """Línea de la comanda gráfica de un plato (ver _render_detalle_principal)."""
    detalle = item['detalle']
    opciones = []
    for opcion in detalle.opciones.all():
        if opcion.producto_id:
            continue  # las guarniciones de grupo dinámico cuelgan del plato (ver _lineas_de_items)
        preparacion = getattr(opcion, 'preparacion', None)
        opciones.append(f"{opcion.grupo_nombre}: {getattr(preparacion, 'nombre', None) or 'Opción eliminada'}")
    adicionales = []
    for adicional in detalle.adicionales.all():
        preparacion = getattr(adicional, 'preparacion', None)
        adicionales.append(f"{adicional.cantidad}x {getattr(preparacion, 'nombre', None) or 'Adicional eliminado'}")
    if cantidad is not None:
        etiqueta = f'{cantidad}x'
    elif detalle.peso_gramos and (detalle.cantidad or 1) > 1:
        etiqueta = f'{detalle.cantidad}x {_num(detalle.peso_gramos)} g'
    else:
        etiqueta = _cantidad_label(detalle)
    return {
        'cantidad': etiqueta,
        'nombre': _detalle_nombre(detalle),
        'nota': detalle.notas or '',
        'opciones': opciones,
        'adicionales': adicionales,
        'hijas': [],
    }


def _lineas_hijas(items_acompanante):
    """
    Guarniciones de un mismo plato, una línea por guarnición con su porción ("200 g Papas fritas", "4x Patacón").
    Si el plato se repite, las porciones de la misma guarnición se suman.
    """
    por_guarnicion = {}
    for item in items_acompanante:
        porcion = item.get('porcion')
        clave = (item['opcion'].producto_id, porcion['unidad'] if porcion else None)
        por_guarnicion.setdefault(clave, []).append(item)
    return [
        {'cantidad': _porcion_de_grupo(grupo)['etiqueta'] or '1x', 'nombre': grupo[0]['opcion'].producto.nombre}
        for grupo in por_guarnicion.values()
    ]


def _lineas_de_items(items):
    """
    Líneas de un bloque de la comanda. Cada plato lleva debajo, con sangría, sus guarniciones. Si la guarnición
    llega a una impresora donde NO está su plato (la carne sale en la parrilla y la guarnición en la cocina), se
    escribe un encabezado con el plato y sus gramos ("Punta trasera 500 g") y las guarniciones debajo, igual.
    """
    principales = [item for item in items if item['tipo'] == 'principal']
    ids_principales = {item['detalle'].id for item in principales}
    hijas_de, huerfanas = {}, []
    for item in items:
        if item['tipo'] != 'acompanante':
            continue
        padre = item.get('detalle_padre')
        if padre is not None and padre.id in ids_principales:
            hijas_de.setdefault(padre.id, []).append(item)
        else:
            huerfanas.append(item)

    lineas = []
    for grupo in _consolidar_grupos(principales):
        linea = _linea_comanda(grupo['item'], grupo['cantidad'])
        linea['hijas'] = _lineas_hijas(hijas_de.get(grupo['item']['detalle'].id, []))
        lineas.append(linea)

    por_plato = {}
    for item in huerfanas:
        por_plato.setdefault(_plato_de_la_guarnicion(item), []).append(item)
    for (nombre, peso), its in por_plato.items():
        if not nombre:
            lineas.extend({'cantidad': _porcion_de_grupo([item])['etiqueta'] or '1x', 'nombre': item['opcion'].producto.nombre,
                           'nota': '', 'opciones': [], 'adicionales': [], 'hijas': []} for item in its)
            continue
        padres = {item['detalle_padre'].id: Decimal(item['detalle_padre'].cantidad or 1) for item in its}
        platos = sum(padres.values(), Decimal('0'))
        encabezado = f"{_num(platos) + 'x ' if platos > 1 else ''}{nombre} {peso}".strip()
        # La nota del plato ("sin sal", "bien cocida") viaja con sus guarniciones: quien las prepara también la lee.
        notas = []
        for item in its:
            nota = (item['detalle_padre'].notas or '').strip()
            if nota and nota not in notas:
                notas.append(nota)
        lineas.append({
            'cantidad': '', 'nombre': encabezado, 'encabezado': True, 'nota': ' / '.join(notas), 'opciones': [], 'adicionales': [],
            'hijas': _lineas_hijas(its),
        })
    return lineas


def _bloques_comanda(items):
    """Platos armados (con su barra "PLATO N - CATEGORÍA") y, al final, un solo bloque con todo lo demás."""
    platos, consolidables = _split_items_para_ticket(items)
    bloques = []
    for grupo_id, plato_items in platos:
        etiqueta = _plato_categoria_label(plato_items)
        bloques.append({
            'plato': f'PLATO {grupo_id} - {etiqueta}' if etiqueta else f'PLATO {grupo_id}',
            'lineas': _lineas_de_items(plato_items),
        })
    lineas = _lineas_de_items(consolidables)
    if lineas:
        bloques.append({'plato': None, 'lineas': lineas})
    return bloques


def _datos_comanda(pedido, estacion, bloques):
    tipo = _tipo_pedido_label(pedido.tipo_pedido)
    cliente = pedido.cliente.nombre if pedido.cliente else 'Consumidor Final'
    datos = {
        'estacion': estacion,
        'pedido': pedido.id,
        'hora': _hora_local_del_pedido(pedido),
        'cliente': cliente,
        'mesero': pedido.usuario.username,
        'bloques': bloques,
        'nota_pedido': pedido.notas or '',
        'ronda_adicional': getattr(pedido, 'es_ronda_comanda', False),
        'reimpresion': getattr(pedido, 'es_reimpresion_comanda', False),
    }
    if pedido.mesa:
        datos['titulo'] = f'MESA {pedido.mesa.numero}'
        datos['tipo'] = tipo.upper() if tipo != 'Local' else ''
    elif tipo != 'Local':
        # Delivery / para llevar no tienen mesa: lo que ubica al cocinero es el tipo y a quién va.
        datos['titulo'] = tipo.upper()
        datos['cliente_grande'] = cliente
        datos['cliente'] = ''
    else:
        datos['titulo'] = 'SIN MESA'
    return datos


def _comanda_a_bytes(datos):
    """Comanda dibujada, lista para enviar: pitido de llegada, imagen en franjas, avance y corte."""
    from .comanda_grafica import dibujar_comanda
    from .ticket_grafico import imagen_a_raster

    imagen = dibujar_comanda(datos, ancho=_ancho_comanda())
    # El pitido va ANTES de la imagen (ver CASH_DRAWER_KICK / BUZZER_ALT): la cocina lo oye al instante.
    return imagen_a_raster(imagen, inicio=INIT + KANJI_OFF + ESC_POS_WCP1252 + CASH_DRAWER_KICK + BUZZER_ALT)


def _build_ticket_bytes(pedido, categorias, items):
    """Comanda de una impresora: gráfica si se puede; si algo falla (Pillow, fuentes) cae al texto de siempre."""
    if _comanda_grafica_activa():
        try:
            estacion = _titulo_estacion(categorias)
            return _comanda_a_bytes(_datos_comanda(pedido, estacion, _bloques_comanda(items)))
        except Exception:
            logger.exception('No se pudo dibujar la comanda del pedido %s; se imprime en texto.', pedido.id)
    return _build_ticket_texto_bytes(pedido, categorias, items)


def _build_ticket_secundario_bytes(pedido, categoria, detalles):
    """Copia reducida para la impresora secundaria de `categoria`: gráfica si se puede, si no texto."""
    if _comanda_grafica_activa():
        try:
            bloques = []
            for detalle in detalles:
                linea = {
                    'cantidad': _cantidad_label(detalle), 'nombre': detalle.producto.nombre,
                    'nota': detalle.notas or '', 'opciones': [], 'adicionales': [],
                }
                bloques.append({
                    'plato': _titulo_plato(detalle.grupo_armado, _etiqueta_categoria(categoria)) if detalle.grupo_armado else None,
                    'lineas': [linea],
                })
            return _comanda_a_bytes(_datos_comanda(pedido, _titulo_estacion([categoria]), bloques))
        except Exception:
            logger.exception('No se pudo dibujar la comanda secundaria del pedido %s; se imprime en texto.', pedido.id)
    return _build_ticket_secundario_texto_bytes(pedido, categoria, detalles)


def _motivo_fallo_impresion(exc):
    """Por qué no salió el ticket, en una frase corta en español (se le muestra al mesero)."""
    if isinstance(exc, ConnectionRefusedError):
        return 'rechazó la conexión (revisa la IP y el puerto configurados)'
    if isinstance(exc, socket.timeout):
        return 'no respondió (¿apagada o desconectada?)'
    if isinstance(exc, socket.gaierror):
        return 'la dirección configurada no es válida'
    if isinstance(exc, OSError):
        return 'no se pudo conectar (¿apagada o fuera de la red?)'
    return 'falló el envío'


def _enviar_ticket_comanda(ip_impresora, puerto_impresora, ticket, pedido_id, etiqueta):
    """
    Abre un socket a (ip_impresora, puerto_impresora) y manda `ticket` (bytes ESC/POS ya
    armados). Nunca lanza: ante cualquier fallo (impresora apagada/inalcanzable) lo deja en
    el log y devuelve {'ok': False, 'destino', 'motivo'} — usado tanto para el destino
    primario como para el secundario de una categoría, para que un fallo en un ticket no
    afecte a los demás ni al registro del pedido. Quien llama decide si avisarle al usuario
    (ver resumir_resultados_impresion).
    """
    destino = f'{ip_impresora}:{puerto_impresora}'
    try:
        logger.info(
            'Enviando comanda pedido %s [%s] a %s (%s bytes)',
            pedido_id, etiqueta, destino, len(ticket),
        )
        with socket.create_connection((ip_impresora, puerto_impresora), timeout=CONNECT_TIMEOUT_SECONDS) as conexion:
            conexion.sendall(ticket)
            # Algunas impresoras térmicas de red (controladores clon) necesitan un
            # respiro entre el sendall() y el cierre del socket para volcar su
            # buffer de recepción al cabezal antes de que la conexión se corte;
            # cerrar de inmediato puede producir un ticket en blanco.
            conexion.shutdown(socket.SHUT_WR)
            time.sleep(0.3)
        logger.info('Comanda pedido %s [%s] enviada a %s', pedido_id, etiqueta, destino)
        return {'ok': True, 'destino': destino, 'motivo': ''}
    except Exception as exc:
        logger.exception('No se pudo imprimir pedido %s [%s] hacia %s', pedido_id, etiqueta, destino)
        return {'ok': False, 'destino': destino, 'motivo': _motivo_fallo_impresion(exc)}


def resumir_resultados_impresion(resultados):
    """
    Resume lo que devolvió imprimir_comandas_pedido en {'ok': bool, 'fallidas': [{'nombre',
    'destino', 'motivo'}]} — la forma en que las vistas se lo cuentan al frontend para que
    el mesero sepa que la comanda física NO salió aunque el pedido ya esté registrado.
    """
    fallidas = [
        {'nombre': r.get('nombre', ''), 'destino': r.get('destino', ''), 'motivo': r.get('motivo', '')}
        for r in (resultados or []) if not r.get('ok')
    ]
    return {'ok': not fallidas, 'fallidas': fallidas}


def mensaje_fallos_impresion(resumen):
    """'Cocina (192.168.1.246:9100): no respondió...; Parrilla (...)' para el mensaje de error."""
    return '; '.join(
        f"{f['nombre']} ({f['destino']}): {f['motivo']}" if f['destino'] else f"{f['nombre']}: {f['motivo']}"
        for f in resumen['fallidas']
    )


def imprimir_comandas_pedido(pedido, detalles=None, solo_destinos=None):
    """
    Imprime una comanda por cada impresora física con ítems asignados (ip:puerto),
    combinando en un solo ticket todo lo que comparte esa impresora — así un plato
    armado con líneas de varias categorías (ej: churrasco de Carnes + yuca de
    Guarniciones) sale en un único ticket cuando comparten impresora, o repartido en
    varios cuando cada parte tiene su propia estación (ej: carne en Parrilla,
    acompañante dinámico en Cocina — ver _collect_print_items). Si una impresora está
    apagada o inalcanzable, esa comanda se omite sin afectar a las demás ni al registro
    del pedido (llamar siempre envuelto en try/except desde el caller, igual que
    send_whatsapp_new_order_alert).

    Además, cada categoría con impresora secundaria configurada (VGCategoriaProducto.
    ip_impresora_secundaria, ver _destino_categoria_secundaria) recibe APARTE una copia
    reducida (solo cantidad/peso + nota, ver _build_ticket_secundario_bytes) de sus
    propias líneas — sin tocar el reparto por impresora primaria de arriba. Así una
    categoría como Especialidad de la Casa puede imprimir el ticket completo en su
    estación de siempre y, además, solo el corte de carne en una segunda impresora.

    `detalles`, si se pasa, limita la impresión a esa lista puntual de VGDetallePedido
    (ver pedido_detalle_reimprimir_view) en vez de reimprimir el pedido completo — útil
    para reimprimir un solo producto sin repetir los demás renglones ya entregados a
    cocina.

    `solo_destinos`, si se pasa (conjunto de 'ip:puerto'), limita el envío a esas impresoras:
    es el "reintentar" tras un fallo parcial, para no duplicar el ticket en las que sí
    imprimieron.

    Devuelve una lista con el resultado de cada impresora intentada: {'ok', 'nombre',
    'destino', 'motivo'} (ver resumir_resultados_impresion). Una categoría sin IP no cuenta:
    no imprimir ahí es una decisión de configuración, no un fallo.
    """
    resultados = []
    if detalles is None:
        detalles = list(
            pedido.detalles
            .select_related('producto__categoria')
            .prefetch_related(
                'adicionales__preparacion', 'opciones__preparacion', 'opciones__producto__categoria', 'opciones__grupo',
            )
            .order_by('id')  # sin orden la base devuelve los platos en cualquier orden: la comanda sale igual cada vez
        )
    if not detalles:
        return resultados

    items = _collect_print_items(detalles)

    por_destino = {}
    for item in items:
        if item['destino'] is None:
            continue
        entry = por_destino.setdefault(item['destino'], {'categorias': {}, 'items': []})
        if item['categoria'] is not None:
            entry['categorias'][item['categoria'].id] = item['categoria']
        entry['items'].append(item)

    for (ip_impresora, puerto_impresora), datos in por_destino.items():
        if solo_destinos is not None and f'{ip_impresora}:{puerto_impresora}' not in solo_destinos:
            continue
        categorias = list(datos['categorias'].values())
        nombres_categorias = ', '.join(c.nombre for c in categorias)
        ticket = _build_ticket_bytes(pedido, categorias, datos['items'])
        resultado = _enviar_ticket_comanda(
            ip_impresora, puerto_impresora, ticket, pedido.id, f'categorias [{nombres_categorias}]',
        )
        resultado['nombre'] = nombres_categorias or 'Impresora'
        resultados.append(resultado)

    por_destino_secundario = {}
    for detalle in detalles:
        destino_secundario = _destino_categoria_secundaria(detalle.producto.categoria)
        if destino_secundario is None:
            continue
        entry = por_destino_secundario.setdefault(
            destino_secundario, {'categoria': detalle.producto.categoria, 'detalles': []},
        )
        entry['detalles'].append(detalle)

    for (ip_impresora, puerto_impresora), datos in por_destino_secundario.items():
        if solo_destinos is not None and f'{ip_impresora}:{puerto_impresora}' not in solo_destinos:
            continue
        categoria = datos['categoria']
        ticket = _build_ticket_secundario_bytes(pedido, categoria, datos['detalles'])
        resultado = _enviar_ticket_comanda(
            ip_impresora, puerto_impresora, ticket, pedido.id, f'{categoria.nombre} (secundaria)',
        )
        resultado['nombre'] = f'{categoria.nombre} (secundaria)'
        resultados.append(resultado)
    return resultados

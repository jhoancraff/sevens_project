"""PDF consolidado de hojas de ajuste: solo lo aplicado afecta el balance."""
from decimal import Decimal

from .base import Columna, Seccion, formatear_numero, generar_pdf_reporte


COLUMNAS = [
    Columna('Ingrediente / insumo', 0.21),
    Columna('Movimiento', 0.10),
    Columna('Cantidad indicada', 0.11, 'derecha'),
    Columna('Cantidad aplicada', 0.11, 'derecha'),
    Columna('Costo unit. USD', 0.12, 'derecha'),
    Columna('Importe USD', 0.12, 'derecha'),
    Columna('Motivo', 0.15),
    Columna('Estado', 0.08),
]


def _cantidad(valor, unidad):
    return f'{formatear_numero(valor, 0, 6)} {unidad}'.strip()


def _dinero(valor):
    return formatear_numero(valor)


def _estado_hoja(hoja):
    if hoja['mes_cerrado']:
        return 'Mes cerrado'
    if not hoja['total_lineas']:
        return 'Vacía'
    if hoja['estado'] != 'confirmado':
        return 'Borrador'
    if hoja['lineas_pendientes']:
        return 'Cambios sin guardar'
    return 'Confirmada'


def armar_secciones_ajustes(hojas):
    secciones = []
    total_suma = total_resta = Decimal('0.00')
    for hoja in hojas:
        suma = Decimal(hoja['totales_ajustes']['sumado_usd'])
        resta = Decimal(hoja['totales_ajustes']['restado_usd'])
        total_suma += suma
        total_resta += resta
        filas = []
        for linea in hoja['detalles']:
            aplicada = linea['aplicado']
            cantidad = linea['cantidad']
            cantidad_aplicada = linea['cantidad_aplicada']
            unidad = linea['unidad_medida']
            estado = (
                'Pendiente' if not aplicada else
                'Editada' if Decimal(cantidad) != Decimal(cantidad_aplicada) else 'Aplicada'
            )
            filas.append([
                linea['ingrediente_nombre'],
                'Entrada (+)' if linea['tipo'] == 'suma' else 'Salida (-)',
                _cantidad(cantidad, unidad),
                _cantidad(cantidad_aplicada, unidad) if aplicada else '-',
                formatear_numero(linea['costo_unitario_usd'], 2, 6),
                _dinero(linea['importe_usd']) if aplicada else '-',
                linea['motivo'] or '-',
                estado,
            ])
        titulo = f"Ajuste #{hoja['id']}"
        if hoja['titulo']:
            titulo += f" - {hoja['titulo']}"
        detalle = (
            f"{hoja['fecha_creacion']:%d/%m/%Y %H:%M} | {_estado_hoja(hoja)} | "
            f"Entradas: {_dinero(suma)} USD | Salidas: {_dinero(resta)} USD | "
            f"Neto: {_dinero(suma - resta)} USD"
        )
        secciones.append(Seccion(
            titulo=titulo, detalle=detalle, columnas=COLUMNAS, filas=filas,
            mensaje_vacio='Hoja sin líneas.',
            fila_total=['Neto aplicado USD', '', '', '', '', _dinero(suma - resta), '', ''],
        ))
    secciones.append(Seccion(
        titulo='Total del período',
        detalle=f'{len(hojas)} hojas | Solo cantidades aplicadas al inventario',
        columnas=[
            Columna('Total sumado (USD)', 0.33, 'derecha'),
            Columna('Total restado (USD)', 0.33, 'derecha'),
            Columna('Balance neto (USD)', 0.34, 'derecha'),
        ],
        filas=[[_dinero(total_suma), _dinero(total_resta), _dinero(total_suma - total_resta)]],
    ))
    return secciones


def generar_pdf_ajustes_inventario(hojas, desde, hasta, generado_en=None):
    return generar_pdf_reporte(
        titulo='Ajustes de inventario',
        subtitulo=f'Del {desde:%d/%m/%Y} al {hasta:%d/%m/%Y}',
        secciones=armar_secciones_ajustes(hojas),
        resumen=(
            'Entradas menos salidas = balance neto (USD).',
            'Borradores y cambios sin aplicar no afectan el total.',
        ),
        orientacion='horizontal',
        generado_en=generado_en,
    )

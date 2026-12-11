"""Flujo por cuenta bancaria con la fecha contable y el registro de cada movimiento."""
from .base import Columna, Seccion, formatear_numero, generar_pdf_reporte


COLUMNAS_MOVIMIENTO = [
    Columna('Fecha de transacción', 0.105),
    Columna('Registro en el sistema', 0.155),
    Columna('Método', 0.12),
    Columna('Origen / documento', 0.185),
    Columna('Referencia', 0.175),
    Columna('Entrada (Bs)', 0.13, 'derecha'),
    Columna('Salida (Bs)', 0.13, 'derecha'),
]
COLUMNAS_SALDO = [Columna('Concepto', 0.77), Columna('Monto (Bs)', 0.23, 'derecha')]


def generar_pdf_flujo_banco(nombre, desde, hasta, flujo, generado_en, zona_horaria):
    filas = []
    for movimiento in flujo['movimientos']:
        registro = movimiento['registrado_en']
        origen = movimiento['origen']
        if movimiento.get('documento_codigo'):
            origen = f"{origen} · {movimiento['documento_codigo']}"
        monto = movimiento['monto_local']
        importe = formatear_numero(monto) if monto is not None else 'Sin tasa'
        filas.append([
            movimiento['fecha'].strftime('%d/%m/%Y'),
            registro.strftime('%d/%m/%Y %H:%M:%S') if registro else '—',
            movimiento['metodo_pago'] or '—', origen, movimiento['referencia'] or '—',
            importe if movimiento['tipo'] == 'entrada' else '',
            importe if movimiento['tipo'] == 'salida' else '',
        ])

    def monto_resumen(clave):
        valor = flujo[clave]
        return formatear_numero(valor) if valor is not None else 'No disponible'

    return generar_pdf_reporte(
        titulo='Flujo bancario detallado',
        subtitulo=f'{nombre} | {desde:%d/%m/%Y} al {hasta:%d/%m/%Y} | Hora local: {zona_horaria}',
        secciones=[
            Seccion(
                columnas=COLUMNAS_MOVIMIENTO,
                filas=filas,
                mensaje_vacio='No hay movimientos para esta cuenta en el período.',
                fila_total=['Total del período', '', '', '', '', monto_resumen('entrada'), monto_resumen('salida')],
            ),
            Seccion(
                titulo='Disponibilidad bancaria',
                columnas=COLUMNAS_SALDO,
                filas=[
                    ['Saldo al inicio del período', monto_resumen('saldo_inicial')],
                    ['Neto del período (entradas menos salidas)', monto_resumen('neto')],
                ],
                fila_total=[f'Saldo disponible al cierre del {hasta:%d/%m/%Y}', monto_resumen('saldo_final')],
            ),
        ],
        orientacion='horizontal',
        generado_en=generado_en,
    )

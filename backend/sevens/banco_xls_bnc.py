"""Lectura del reporte «Movimientos entre fechas» de BNC Jurídico (.xls)."""
import hashlib
import re
from decimal import Decimal
from struct import error as StructError

from .banco_excel import (
    ExtractoInvalido, _normalizar_encabezado, clasificar, huella_movimiento, parsear_fecha, parsear_monto,
)

FORMATO_BNC_JURIDICO = 'bnc_juridico_xls'
CENTIMO = Decimal('0.01')
_RANGO = re.compile(r'movimientos entre fechas del (\d{1,2}/\d{1,2}/\d{4}) al (\d{1,2}/\d{1,2}/\d{4})')
_COLUMNAS = {
    'fecha', 'codigo transaccion', 'tipo transaccion', 'tipo operacion',
    'descripcion', 'referencia', 'debe', 'haber', 'saldo',
}


def es_cuenta_bnc_juridico(cuenta):
    return _normalizar_encabezado(cuenta) in {
        'bnc juridico', 'bnc juridica', 'banco bnc juridico', 'banco bnc juridica',
        'banco nacional de credito juridico', 'banco nacional de credito juridica',
        'nacional de credito juridico', 'nacional de credito juridica',
    }


def _clasificar_operacion(operacion, tipo):
    nombre = _normalizar_encabezado(operacion)
    clase = clasificar(nombre, tipo)
    if clase not in ('otro_credito', 'otro_debito'):
        return clase
    if 'pago movil' in nombre:
        return 'pago_movil_recibido' if tipo == 'credito' else 'pago_movil_enviado'
    if tipo == 'credito' and re.search(r'\b(pos|punto de venta)\b', nombre):
        return 'pos'
    if 'transferencia' in nombre:
        return 'transferencia_recibida' if tipo == 'credito' else 'transferencia_enviada'
    return clase


def _monto(valor):
    if isinstance(valor, (float, int)):
        monto = Decimal(str(valor))
    else:
        monto = parsear_monto(valor)
    return monto.quantize(CENTIMO) if monto is not None and monto.is_finite() else None


def _referencia(valor):
    if isinstance(valor, (float, int)):
        if valor < 0 or valor != int(valor) or valor >= 10**15:
            return None
        valor = str(int(valor))
    texto = str(valor).strip()
    return (texto if texto.strip('0') else '') if len(texto) <= 40 else None


def _buscar_tabla(libro):
    tablas = []
    for hoja in libro.sheets():
        periodo = None
        for indice in range(min(hoja.nrows, 30)):
            celdas = [_normalizar_encabezado(valor) if isinstance(valor, str) else '' for valor in hoja.row_values(indice)]
            rango = next((m for celda in celdas if (m := _RANGO.fullmatch(celda))), None)
            if rango:
                periodo = rango.groups()
            if periodo and _COLUMNAS.issubset(celdas):
                tablas.append((hoja, indice, {campo: col for col, campo in enumerate(celdas) if campo in _COLUMNAS}, periodo))
                break
    if len(tablas) != 1:
        raise ExtractoInvalido('El Excel .xls debe contener una tabla de «Movimientos entre fechas» del BNC.')
    return tablas[0]


def parsear_xls_bnc(contenido):
    from xlrd import XL_CELL_BOOLEAN, XL_CELL_DATE, XL_CELL_ERROR, XLRDError, open_workbook, xldate_as_datetime
    from xlrd.compdoc import CompDocError

    libro = None
    try:
        libro = open_workbook(file_contents=contenido, on_demand=True, ragged_rows=True)
        hoja, encabezado, columnas, periodo = _buscar_tabla(libro)
        desde, hasta = (parsear_fecha(fecha) for fecha in periodo)
        if desde is None or hasta is None or not 0 <= (hasta - desde).days < 366:
            raise ExtractoInvalido('El período del Excel del BNC es inválido o supera los 366 días.')

        movimientos = []
        saldo_anterior = None
        totales = None
        for indice in range(encabezado + 1, hoja.nrows):
            fila = hoja.row_values(indice)
            datos = {campo: fila[col] if col < len(fila) else '' for campo, col in columnas.items()}
            if not any(valor != '' for valor in datos.values()):
                continue
            tipos = hoja.row_types(indice)
            if any(col < len(tipos) and tipos[col] in (XL_CELL_ERROR, XL_CELL_BOOLEAN) for col in columnas.values()):
                raise ExtractoInvalido(f'Fila {indice + 1} del BNC: hay celdas con un valor inválido.')

            debe, haber, saldo = (_monto(datos[campo]) for campo in ('debe', 'haber', 'saldo'))
            if _normalizar_encabezado(str(datos['fecha'])) == 'totales':
                totales = (0 if datos['debe'] == '' else debe, 0 if datos['haber'] == '' else haber, saldo)
                break
            fecha_raw = datos['fecha']
            fecha = (
                xldate_as_datetime(fecha_raw, libro.datemode)
                if fecha_raw != '' and tipos[columnas['fecha']] == XL_CELL_DATE
                else parsear_fecha(fecha_raw)
            )
            if fecha is None or not desde.date() <= fecha.date() <= hasta.date():
                raise ExtractoInvalido(f'Fila {indice + 1} del BNC: fecha inválida o fuera del período.')
            debe_invalido = datos['debe'] != '' and debe is None
            haber_invalido = datos['haber'] != '' and haber is None
            debe, haber = debe or Decimal('0'), haber or Decimal('0')
            if debe_invalido or haber_invalido or saldo is None or min(debe, haber) < 0 or bool(debe) == bool(haber):
                raise ExtractoInvalido(f'Fila {indice + 1} del BNC: revisa las columnas Debe, Haber y Saldo.')
            if saldo_anterior is not None and saldo != saldo_anterior - debe + haber:
                raise ExtractoInvalido(f'Fila {indice + 1} del BNC: el movimiento no coincide con el cambio de saldo.')
            saldo_anterior = saldo

            operacion = str(datos['tipo operacion']).strip()
            referencia = _referencia(datos['referencia'])
            if not operacion or referencia is None:
                raise ExtractoInvalido(f'Fila {indice + 1} del BNC: tipo de operación o referencia inválida.')
            tipo = 'debito' if debe else 'credito'
            monto = debe or haber
            # El PDF de BNC usa el nombre de la operación como descripción y la misma huella.
            movimiento = {
                'hoja': hoja.name, 'fila': indice + 1, 'fecha': fecha,
                'referencia': referencia, 'descripcion': operacion[:255], 'tipo': tipo, 'monto': monto, 'saldo': saldo,
                'observacion': str(datos['descripcion']).strip()[:255],
                'clase': _clasificar_operacion(operacion, tipo),
            }
            movimiento['huella'] = huella_movimiento(fecha, referencia, movimiento['descripcion'], tipo, monto, saldo)
            movimientos.append(movimiento)
    except (XLRDError, CompDocError, ValueError, IndexError, StructError, ArithmeticError) as exc:
        raise ExtractoInvalido('No se pudo leer el Excel .xls del BNC. Vuelve a descargar el reporte desde el banco.') from exc
    finally:
        if libro is not None:
            libro.release_resources()

    total_debe = sum((m['monto'] for m in movimientos if m['tipo'] == 'debito'), Decimal('0'))
    total_haber = sum((m['monto'] for m in movimientos if m['tipo'] == 'credito'), Decimal('0'))
    if not movimientos:
        raise ExtractoInvalido('El Excel del BNC no tiene movimientos.')
    if totales != (total_debe, total_haber, saldo_anterior):
        raise ExtractoInvalido('Los movimientos no cuadran con la fila Totales del Excel del BNC.')
    unicos = {m['huella']: m for m in movimientos}
    return {
        'formato': FORMATO_BNC_JURIDICO, 'fecha_desde': desde.date(), 'fecha_hasta': hasta.date(),
        'movimientos': list(unicos.values()), 'errores': [], 'hojas_omitidas': [],
        'hojas': [{'nombre': hoja.name, 'movimientos': len(unicos)}],
        'repetidas_en_archivo': len(movimientos) - len(unicos), 'saltos_saldo': 0,
        'huella_archivo': hashlib.sha256(contenido).hexdigest(),
    }

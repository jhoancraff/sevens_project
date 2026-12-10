"""Lectura del reporte «Movimientos entre fechas» de BNC Jurídico en Excel."""
import hashlib
import re
from datetime import datetime
from decimal import Decimal
from struct import error as StructError

from .banco_excel import (
    MAX_FILAS_BUSQUEDA_ENCABEZADO, ExtractoInvalido, _normalizar_encabezado, clasificar,
    huella_movimiento, parsear_fecha, parsear_monto,
)

FORMATO_BNC_JURIDICO = 'bnc_juridico_excel'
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


def _monto(valor, es_numero):
    try:
        monto = Decimal(str(valor)) if es_numero else parsear_monto(valor)
        return monto.quantize(CENTIMO) if monto is not None and monto.is_finite() else None
    except ArithmeticError:
        return None


def _referencia(valor, es_numero):
    if es_numero:
        try:
            numero = Decimal(str(valor))
        except ArithmeticError:
            return None
        if not numero.is_finite() or not 0 <= numero < 10**15 or numero != numero.to_integral_value():
            return None
        valor = str(int(numero))
    texto = str(valor).strip()
    return (texto if texto.strip('0') else '') if len(texto) <= 40 else None


def _buscar_tabla(hojas, opcional):
    tablas = []
    es_reporte_bnc = False
    for nombre, filas in hojas:
        periodo = None
        for indice, fila in enumerate(filas[:MAX_FILAS_BUSQUEDA_ENCABEZADO]):
            celdas = {
                _normalizar_encabezado(valor): col for col, (valor, _) in fila.items() if isinstance(valor, str)
            }
            rango = next((m for celda in celdas if (m := _RANGO.fullmatch(celda))), None)
            if rango:
                periodo = rango.groups()
            if _COLUMNAS.issubset(celdas):
                es_reporte_bnc = True
                if periodo:
                    tablas.append((nombre, filas, indice, {campo: celdas[campo] for campo in _COLUMNAS}, periodo))
                break
    if opcional and not es_reporte_bnc:
        return None
    if len(tablas) != 1:
        raise ExtractoInvalido('El Excel del BNC debe contener el período y una tabla de «Movimientos entre fechas».')
    return tablas[0]


def _parsear_reporte(contenido, tabla):
    nombre_hoja, filas, encabezado, columnas, periodo = tabla
    desde, hasta = (parsear_fecha(fecha) for fecha in periodo)
    if desde is None or hasta is None or not 0 <= (hasta - desde).days < 366:
        raise ExtractoInvalido('El período del Excel del BNC es inválido o supera los 366 días.')

    movimientos = []
    saldo_anterior = None
    totales = None
    for fila_num, fila in enumerate(filas[encabezado + 1:], start=encabezado + 2):
        datos = {campo: fila.get(col, ('', False)) for campo, col in columnas.items()}
        if not any(valor != '' for valor, _ in datos.values()):
            continue
        if any(es_numero is None for _, es_numero in datos.values()):
            raise ExtractoInvalido(f'Fila {fila_num} del BNC: hay celdas con un valor inválido.')

        debe, haber, saldo = (_monto(*datos[campo]) for campo in ('debe', 'haber', 'saldo'))
        fecha_raw, fecha_numerica = datos['fecha']
        if _normalizar_encabezado(str(fecha_raw)) == 'totales':
            totales = (0 if datos['debe'][0] == '' else debe, 0 if datos['haber'][0] == '' else haber, saldo)
            break
        if isinstance(fecha_raw, datetime):
            fecha = fecha_raw
        else:
            fecha_texto = str(fecha_raw).replace('T', ' ') if not fecha_numerica else fecha_raw
            fecha = parsear_fecha(fecha_texto, fecha_numerica)
        if fecha is None or not desde.date() <= fecha.date() <= hasta.date():
            raise ExtractoInvalido(f'Fila {fila_num} del BNC: fecha inválida o fuera del período.')
        debe_invalido = datos['debe'][0] != '' and debe is None
        haber_invalido = datos['haber'][0] != '' and haber is None
        debe, haber = debe or Decimal('0'), haber or Decimal('0')
        if debe_invalido or haber_invalido or saldo is None or min(debe, haber) < 0 or bool(debe) == bool(haber):
            raise ExtractoInvalido(f'Fila {fila_num} del BNC: revisa las columnas Debe, Haber y Saldo.')
        if saldo_anterior is not None and saldo != saldo_anterior - debe + haber:
            raise ExtractoInvalido(f'Fila {fila_num} del BNC: el movimiento no coincide con el cambio de saldo.')
        saldo_anterior = saldo

        operacion = str(datos['tipo operacion'][0]).strip()
        referencia = _referencia(*datos['referencia'])
        if not operacion or referencia is None:
            raise ExtractoInvalido(f'Fila {fila_num} del BNC: tipo de operación o referencia inválida.')
        tipo = 'debito' if debe else 'credito'
        monto = debe or haber
        # El PDF de BNC usa el nombre de la operación como descripción y la misma huella.
        movimiento = {
            'hoja': nombre_hoja, 'fila': fila_num, 'fecha': fecha,
            'referencia': referencia, 'descripcion': operacion[:255], 'tipo': tipo, 'monto': monto, 'saldo': saldo,
            'observacion': str(datos['descripcion'][0]).strip()[:255],
            'clase': _clasificar_operacion(operacion, tipo),
        }
        movimiento['huella'] = huella_movimiento(fecha, referencia, movimiento['descripcion'], tipo, monto, saldo)
        movimientos.append(movimiento)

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
        'hojas': [{'nombre': nombre_hoja, 'movimientos': len(unicos)}],
        'repetidas_en_archivo': len(movimientos) - len(unicos), 'saltos_saldo': 0,
        'huella_archivo': hashlib.sha256(contenido).hexdigest(),
    }


def parsear_xls_bnc(contenido):
    from xlrd import (
        XL_CELL_BOOLEAN, XL_CELL_DATE, XL_CELL_ERROR, XL_CELL_NUMBER, XLRDError, open_workbook, xldate_as_datetime,
    )
    from xlrd.compdoc import CompDocError

    def celda(valor, tipo):
        if tipo == XL_CELL_DATE:
            return xldate_as_datetime(valor, libro.datemode), False
        if tipo in (XL_CELL_ERROR, XL_CELL_BOOLEAN):
            return valor, None
        return valor, tipo == XL_CELL_NUMBER

    libro = None
    try:
        libro = open_workbook(file_contents=contenido, on_demand=True, ragged_rows=True)
        hojas = [
            (hoja.name, [
                {col: celda(valor, tipo) for col, (valor, tipo) in enumerate(zip(hoja.row_values(i), hoja.row_types(i)))
                 if valor != ''}
                for i in range(hoja.nrows)
            ])
            for hoja in libro.sheets()
        ]
    except (XLRDError, CompDocError, ValueError, IndexError, StructError, ArithmeticError) as exc:
        raise ExtractoInvalido('No se pudo leer el Excel .xls del BNC. Vuelve a descargar el reporte desde el banco.') from exc
    finally:
        if libro is not None:
            libro.release_resources()
    return _parsear_reporte(contenido, _buscar_tabla(hojas, opcional=False))


def parsear_xlsx_bnc(contenido, hojas):
    tabla = _buscar_tabla(hojas, opcional=True)
    return _parsear_reporte(contenido, tabla) if tabla is not None else None

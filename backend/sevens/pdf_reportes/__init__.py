"""
Reportes en PDF.

  base.py        lo comun a todos (estilos, formato de numeros, cabecera, tabla, pie).
  inventario.py  un reporte: solo sus columnas y como convertir sus datos en filas.

Para un reporte nuevo: crear <reporte>.py con sus Columna y una funcion que llame a
generar_pdf_tabla(), exportarla aqui, y agregar su vista en reportes_pdf_views.py.
"""
from .base import Columna, Seccion, escapar, formatear_numero, generar_pdf_reporte, generar_pdf_tabla
from .acta_cierre_turno import generar_pdf_acta_cierre_turno
from .ajustes_inventario import generar_pdf_ajustes_inventario
from .cashea_por_cobrar import armar_filas_cashea, generar_pdf_cashea_por_cobrar
from .comprobante_entrega import generar_pdf_comprobante_entrega
from .conciliacion_bancaria import generar_pdf_conciliacion_bancaria
from .cuentas_por_cobrar import armar_bloques_clientes, generar_pdf_cuentas_por_cobrar
from .cuentas_por_pagar import armar_bloques_cuentas, generar_pdf_cuentas_por_pagar
from .facturado import armar_dias_facturado, generar_pdf_facturado
from .flujo_banco import generar_pdf_flujo_banco
from .gastos import armar_bloques_gastos, generar_pdf_gastos
from .inventario import armar_filas_inventario, generar_pdf_inventario
from .inventario_general import generar_pdf_inventario_general
from .inventario_movimientos import generar_pdf_inventario_movimientos
from .margen_por_plato import armar_secciones_margen_por_plato, generar_pdf_margen_por_plato

__all__ = [
    'Columna', 'Seccion', 'escapar', 'formatear_numero', 'generar_pdf_reporte', 'generar_pdf_tabla',
    'generar_pdf_acta_cierre_turno', 'armar_filas_inventario', 'generar_pdf_inventario', 'armar_bloques_gastos', 'generar_pdf_gastos',
    'armar_dias_facturado', 'generar_pdf_facturado', 'armar_bloques_cuentas', 'generar_pdf_cuentas_por_pagar',
    'armar_bloques_clientes', 'generar_pdf_cuentas_por_cobrar',
    'armar_filas_cashea', 'generar_pdf_cashea_por_cobrar', 'generar_pdf_comprobante_entrega',
    'generar_pdf_inventario_general', 'generar_pdf_inventario_movimientos',
    'armar_secciones_margen_por_plato', 'generar_pdf_margen_por_plato', 'generar_pdf_conciliacion_bancaria',
    'generar_pdf_flujo_banco', 'generar_pdf_ajustes_inventario',
]

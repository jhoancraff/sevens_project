from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase
from django.utils import timezone

from .cashea_views import _serialize_pendiente
from .pdf_reportes.cashea_por_cobrar import generar_pdf_cashea_por_cobrar


class CasheaReporteCedulaTests(SimpleTestCase):
    def test_reporte_muestra_la_cedula_o_un_guion(self):
        fecha = timezone.now()
        cliente = SimpleNamespace(nombre_completo='Ana', numero_documento='01234567')
        nota = SimpleNamespace(id=1, codigo='00000001', estado='pagada', cliente=cliente)
        pago = SimpleNamespace(
            id=1, nota_entrega=nota, fecha_pago=fecha, tasa_cambio_referencia=Decimal('250'),
            monto=Decimal('12'), referencia='209000011', creado_por=None,
        )

        for documento, esperado in (('01234567', '01234567'), ('', '—')):
            with self.subTest(documento=documento):
                cliente.numero_documento = documento
                fila = _serialize_pendiente(pago, timezone.localdate(fecha), Decimal('300'))
                self.assertEqual(fila['cliente_cedula'], documento)

                with patch('sevens.pdf_reportes.cashea_por_cobrar.generar_pdf_tabla') as generar_tabla:
                    generar_pdf_cashea_por_cobrar([fila])

                tabla = generar_tabla.call_args.kwargs
                self.assertEqual(tabla['columnas'][4].etiqueta, 'Cédula')
                self.assertEqual(tabla['filas'][0][4:6], [esperado, '12,00'])

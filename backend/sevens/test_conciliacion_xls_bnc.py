from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase
from django.utils import timezone
from xlrd import open_workbook

from .banco_excel import ExtractoInvalido, parsear_extracto
from .models import (
    VGConciliacionMovimiento, VGExtractoBancario, VGMetodoPago, VGMovimientoBancario,
    VGNotaEntrega, VGPago, VGRol, VGUsuario,
)
from .tests import _xlsx_bytes

XLS_BNC = Path(__file__).with_name('fixtures') / 'bnc_juridico_movimientos_prueba.xls'
CUENTA = 'BNC Jurídico'
API = '/api/admin/conciliacion-bancaria/'


def _reporte_convertido_a_xlsx():
    libro = open_workbook(file_contents=XLS_BNC.read_bytes())
    hoja = libro.sheet_by_index(0)
    return _xlsx_bytes([(hoja.name, [hoja.row_values(i) for i in range(hoja.nrows)])])


class LecturaXlsBncTests(SimpleTestCase):
    def test_lee_los_importes_referencias_y_periodo_del_reporte(self):
        extracto = parsear_extracto(XLS_BNC.read_bytes(), XLS_BNC.name)
        self.assertEqual(extracto['fecha_desde'], date(2026, 12, 1))
        self.assertEqual(extracto['fecha_hasta'], date(2026, 12, 8))
        self.assertEqual(extracto['saltos_saldo'], 0)
        self.assertEqual([
            (m['fecha'].day, m['tipo'], m['referencia'], m['monto'], m['saldo'], m['clase'])
            for m in extracto['movimientos']
        ], [
            (2, 'credito', '900100123456', Decimal('2000.01'), Decimal('3000.01'), 'pago_movil_recibido'),
            (2, 'debito', '', Decimal('49.99'), Decimal('2950.02'), 'comision'),
            (3, 'debito', '000814159', Decimal('200.02'), Decimal('2750.00'), 'transferencia_enviada'),
            (4, 'credito', '222333', Decimal('50.01'), Decimal('2800.01'), 'pos'),
        ])

    def test_el_mismo_reporte_en_xls_y_xlsx_conserva_movimientos_y_huellas(self):
        xls = parsear_extracto(XLS_BNC.read_bytes(), XLS_BNC.name)
        xlsx = parsear_extracto(_reporte_convertido_a_xlsx(), 'movimientos.xlsx')
        self.assertEqual(xlsx['movimientos'], xls['movimientos'])
        self.assertEqual(xlsx['fecha_desde'], xls['fecha_desde'])
        self.assertEqual(xlsx['fecha_hasta'], xls['fecha_hasta'])

    def test_rechaza_un_archivo_que_no_es_un_libro_xls(self):
        with self.assertRaises(ExtractoInvalido):
            parsear_extracto(b'Fecha,Debe,Haber\n02/12/2026,,100', 'invalido.xls')

    def test_rechaza_un_salto_de_saldo_o_un_total_que_no_cuadra(self):
        contenido = XLS_BNC.read_bytes()
        for fila, mensaje in [(17, 'cambio de saldo'), (20, 'fila Totales')]:
            with self.subTest(fila=fila):
                libro = open_workbook(file_contents=contenido)
                hoja = libro.sheet_by_index(0)
                filas = [hoja.row_values(i) for i in range(hoja.nrows)]
                filas[fila][16] += 1
                with patch.object(hoja, 'row_values', side_effect=filas.__getitem__), patch('xlrd.open_workbook', return_value=libro):
                    with self.assertRaisesMessage(ExtractoInvalido, mensaje):
                        parsear_extracto(contenido, XLS_BNC.name)


class ImportacionXlsBncTests(TestCase):
    def setUp(self):
        self.usuario = VGUsuario.objects.create_user(
            username='conciliar_bnc_xls', password='claveConc123', cedula='93900011',
            id_role=VGRol.objects.get_or_create(nombre_role='Contador')[0],
        )
        self.client.force_login(self.usuario)
        self.metodo = VGMetodoPago.objects.create(nombre='Pago móvil de prueba BNC', moneda='VES', cuenta_bancaria=CUENTA)

    def _importar(self, accion, cuenta=CUENTA, *, xlsx=False):
        archivo = (
            SimpleUploadedFile('movimientos.xlsx', _reporte_convertido_a_xlsx())
            if xlsx else SimpleUploadedFile(XLS_BNC.name, XLS_BNC.read_bytes())
        )
        return self.client.post(API + 'importar/', {
            'cuenta': cuenta, 'action': accion,
            'archivo': archivo,
        })

    def _pago(self, referencia, dia, monto, monto_bs):
        admite_monto_original = hasattr(VGPago, 'monto_bs_original')
        tasa = Decimal('50000') if admite_monto_original else Decimal('100')
        if not admite_monto_original:
            monto = monto_bs / tasa
        nota = VGNotaEntrega.objects.create(metodo_pago=self.metodo, total=monto, estado='pagada')
        pago = VGPago.objects.create(
            nota_entrega=nota, metodo_pago=self.metodo, monto=monto, referencia=referencia,
            tasa_cambio_referencia=tasa, **({'monto_bs_original': monto_bs} if admite_monto_original else {}),
        )
        VGPago.objects.filter(pk=pago.pk).update(fecha_pago=timezone.make_aware(datetime(2026, 12, dia, 12)))
        return pago

    def test_vista_previa_importacion_cruce_y_reimportacion(self):
        pago = self._pago('123456', 2, Decimal('0.040000'), Decimal('2000.01'))
        sin_banco = self._pago('789987', 1, Decimal('0.002000'), Decimal('100.00'))
        preview = self._importar('preview', xlsx=True)
        self.assertEqual(preview.status_code, 200, preview.content)
        resumen = preview.json()['resumen']
        self.assertEqual((resumen['leidos'], resumen['desde'], resumen['hasta']), (4, '2026-12-01', '2026-12-08'))
        self.assertEqual((resumen['debitos'], resumen['creditos']), ('250.01', '2050.02'))
        self.assertFalse(VGExtractoBancario.objects.exists())

        confirmar = self._importar('confirm', xlsx=True)
        self.assertEqual(confirmar.status_code, 201, confirmar.content)
        self.assertEqual(confirmar.json()['extracto']['desde'], '2026-12-01')
        conciliado = VGConciliacionMovimiento.objects.get(origen_tipo='pago', origen_id=pago.id, estado='confirmado')
        self.assertEqual(conciliado.monto_sistema, Decimal('2000.01'))
        self.assertEqual(conciliado.movimiento.estado, 'conciliado')
        self.assertTrue(VGMovimientoBancario.objects.filter(estado='sin_coincidencia').exists())
        reverso = self.client.get(API + 'reverso/', {
            'cuenta': CUENTA, 'desde': resumen['desde'], 'hasta': resumen['hasta'],
        })
        self.assertEqual([r['id'] for r in reverso.json()['registros']], [sin_banco.id])

        repetido = self._importar('confirm')
        self.assertEqual(repetido.status_code, 201, repetido.content)
        self.assertEqual(repetido.json()['extracto']['nuevos'], 0)
        self.assertEqual(VGMovimientoBancario.objects.count(), 4)

    def test_el_formato_solo_esta_habilitado_para_bnc_juridico_en_bolivares(self):
        for orden, cuenta, moneda in [
            (1, 'BNC Natural', 'VES'), (2, 'Banco Plaza', 'VES'), (3, 'BNC Jurídica', 'USD'),
        ]:
            VGMetodoPago.objects.create(nombre=f'Método de prueba {orden}', moneda=moneda, cuenta_bancaria=cuenta)
        cuentas = self.client.get(API + 'cuentas/').json()['cuentas']
        self.assertEqual([c['nombre'] for c in cuentas if c['acepta_xls_bnc']], [CUENTA])

        for cuenta in ('BNC Natural', 'Banco Plaza', 'BNC Jurídica'):
            for xlsx in (False, True):
                with self.subTest(cuenta=cuenta, xlsx=xlsx):
                    respuesta = self._importar('confirm', cuenta=cuenta, xlsx=xlsx)
                    self.assertEqual(respuesta.status_code, 400, respuesta.content)
                    self.assertIn('únicamente en la cuenta BNC Jurídico', respuesta.json()['message'])
        self.assertFalse(VGExtractoBancario.objects.exists())

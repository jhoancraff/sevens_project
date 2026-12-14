from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from .cashea_views import _serialize_pendiente
from .models import VGAbonoCashea, VGMetodoPago, VGNotaEntrega, VGPago, VGRol, VGTasaCambio, VGUsuario
from .pdf_reportes.cashea_por_cobrar import generar_pdf_cashea_por_cobrar
from .reportes import cashea_por_cobrar_total, disponibilidad_por_cuenta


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


class CasheaAbonosDirectosTests(TestCase):
    def setUp(self):
        rol, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        admin = VGUsuario.objects.create_superuser(
            username='admin_abonos_cashea', password='prueba-local', cedula='90000104',
            email='abonos-cashea@sevens.test', id_role=rol,
        )
        self.client.force_login(admin)
        self.hoy = timezone.localdate()
        VGTasaCambio.objects.update_or_create(fecha=self.hoy, defaults={'tasa': 250})
        self.cashea = VGMetodoPago.objects.create(nombre='Cashea abonos', moneda='USD', es_cashea=True)
        self.banco = VGMetodoPago.objects.create(nombre='Banescuenta Cashea', moneda='VES', cuenta_bancaria='Banesco')
        self.nota = VGNotaEntrega.objects.create(metodo_pago=self.cashea, total='20.00', estado='pagada')
        self.pago = VGPago.objects.create(
            nota_entrega=self.nota, metodo_pago=self.cashea, monto='12.004000',
            referencia='209000099', tasa_cambio_referencia='250',
        )
        self.url = '/api/admin/cashea/liquidaciones/'

    def _post(self, action, **campos):
        return self.client.post(self.url, data={'action': action, **campos}, content_type='application/json')

    def _abonar(self, referencia, usd, bs):
        return self._post(
            'registrar_abono', pago_id=self.pago.id, cuenta_destino_id=self.banco.id,
            fecha_abono=self.hoy.isoformat(), referencia=referencia, monto_usd=usd, monto_bs=bs,
        )

    def _pendientes(self):
        return self.client.get('/api/admin/cashea/pendientes/').json()['pendientes']

    def test_varios_abonos_acreditan_el_banco_y_saldan_solo_la_orden(self):
        primer_abono = self._abonar('001234', '4.00', '1000.00')
        self.assertEqual(primer_abono.status_code, 201, primer_abono.content)
        fila, = self._pendientes()
        self.assertEqual((fila['monto_usd'], fila['abonado_usd']), ('8.00', '4.00'))
        self.assertEqual(fila['monto_usd_exacto'], '8.004000')
        self.assertEqual(cashea_por_cobrar_total(), {'cantidad': 1, 'total_usd': Decimal('8.00')})

        with patch('sevens.reportes_pdf_views.generar_pdf_cashea_por_cobrar', return_value=b'%PDF') as generar_pdf:
            self.assertEqual(self.client.get('/api/admin/reportes/cashea-por-cobrar-pdf/').status_code, 200)
        self.assertEqual(generar_pdf.call_args.args[0][0]['monto_usd'], '8.00')

        self.assertEqual(self._abonar('001234', '4.00', '1000.00').status_code, 200)
        self.assertEqual(self._abonar('001234', '2.00', '500.00').status_code, 409)
        self.assertEqual(self._abonar('001235', '8.01', '2025.00').status_code, 400)
        self.assertEqual(self._abonar('001235', '8.00', '2080.00').status_code, 201)
        self.assertEqual(self._pendientes(), [])
        self.assertEqual(VGAbonoCashea.objects.count(), 2)
        self.assertEqual(len(self.client.get(self.url).json()['abonos_directos']), 2)
        self.nota.refresh_from_db()
        self.assertEqual(self.nota.estado, 'pagada')
        self.assertEqual(self.nota.pagos.count(), 1)
        cuentas, _ = disponibilidad_por_cuenta(self.hoy)
        por_id = {item['id']: item for item in cuentas}
        self.assertEqual(por_id[self.banco.id]['saldo_disponible_bs'], Decimal('3080.00'))
        self.assertEqual(por_id[self.cashea.id]['saldo_disponible'].quantize(Decimal('0.000001')), Decimal('0'))

    def test_liquidacion_usa_el_saldo_y_al_anularla_conserva_el_abono(self):
        abono = self._abonar('001236', '4.00', '1000.00').json()['abono']
        fecha = self.hoy.isoformat()
        datos = dict(
            periodo_desde=fecha, periodo_hasta=fecha, fecha_deposito=fecha,
            cuenta_destino_id=self.banco.id, deposito_bs='2000.00',
            monto_financiado_reporte='8.00', total_pagar_usd='8.00',
        )
        self.assertEqual(self._post('registrar', pago_ids=[], **datos).status_code, 400)
        respuesta = self._post('registrar', pago_ids=[self.pago.id], **datos)
        self.assertEqual(respuesta.status_code, 201, respuesta.content)
        self.assertEqual(self._pendientes(), [])
        self.assertEqual(self._post('anular_abono', id=abono['id'], motivo='Corrección').status_code, 409)

        liquidacion = respuesta.json()['liquidacion']
        self.assertEqual(self._post('anular', id=liquidacion['id'], motivo='Corrección').status_code, 200)
        self.assertEqual(self._pendientes()[0]['monto_usd'], '8.00')
        self.assertEqual(self._post('anular_abono', id=abono['id'], motivo='Depósito duplicado').status_code, 200)
        self.assertEqual(self._pendientes()[0]['monto_usd'], '12.00')
        self.assertTrue(self.client.get(self.url).json()['abonos_directos'][0]['anulado'])

from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from sevens.models import VGCliente, VGLiquidacionCashea, VGMetodoPago, VGNotaEntrega, VGPago, VGRol, VGUsuario
from sevens.reportes import disponibilidad_por_cuenta


class RedondeoLiquidacionCasheaTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        rol, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        cls.admin = VGUsuario.objects.create_user(
            username='administrador_cashea_redondeo', cedula='99000301',
            email='administrador_cashea_redondeo@sevens.test', id_role=rol,
        )
        cls.cashea = VGMetodoPago.objects.create(nombre='Cashea', moneda='USD', es_cashea=True)
        cls.banco = VGMetodoPago.objects.create(nombre='Banco Bs', moneda='VES')
        cliente = VGCliente.objects.create(nombre='Cliente de la prueba de liquidación')
        cls.nota = VGNotaEntrega.objects.create(
            cliente=cliente, total=Decimal('29.20'), moneda='USD', estado='pagada',
            saldo_pendiente=0, metodo_pago=cls.cashea, creado_por=cls.admin, actualizado_por=cls.admin,
        )

    def setUp(self):
        self.client.force_login(self.admin)
        self.hoy = timezone.localdate()

    def pago(self, monto):
        return VGPago.objects.create(
            nota_entrega=self.nota, monto=Decimal(monto), metodo_pago=self.cashea,
            creado_por=self.admin, tasa_cambio_referencia=Decimal('936.3518'),
        )

    def liquidar(self, pago, neto='29.20'):
        return self.client.post('/api/admin/cashea/liquidaciones/', {
            'pago_ids': [pago.id],
            'periodo_desde': self.hoy.isoformat(), 'periodo_hasta': self.hoy.isoformat(),
            'fecha_deposito': self.hoy.isoformat(), 'cuenta_destino_id': self.banco.id,
            'deposito_bs': '27359.24', 'monto_financiado_reporte': '29.20', 'total_pagar_usd': neto,
        }, content_type='application/json')

    def saldos(self):
        return {cuenta['id']: cuenta for cuenta in disponibilidad_por_cuenta(self.hoy)[0]}

    def test_liquida_y_revierte_el_cobro_con_redondeo(self):
        pago = self.pago('29.199999')
        respuesta = self.liquidar(pago)
        self.assertEqual(respuesta.status_code, 201, respuesta.json())
        liquidacion = VGLiquidacionCashea.objects.get()
        pago.refresh_from_db()
        self.assertEqual(pago.liquidacion_cashea_id, liquidacion.id)
        self.assertEqual(liquidacion.monto_financiado_usd, Decimal('29.199999'))
        self.assertEqual(liquidacion.comision_usd, Decimal('0'))
        self.assertIsNone(liquidacion.gasto_id)
        self.assertEqual(liquidacion.transferencia.monto_usd, Decimal('29.20'))
        self.assertEqual(liquidacion.transferencia.monto_destino, Decimal('27359.24'))

        cuentas = self.saldos()
        self.assertEqual(cuentas[self.cashea.id]['saldo_disponible'], Decimal('0'))
        self.assertEqual(cuentas[self.banco.id]['saldo_disponible_bs'], Decimal('27359.24'))

        respuesta = self.client.post('/api/admin/cashea/liquidaciones/', {
            'action': 'anular', 'id': liquidacion.id, 'motivo': 'Prueba de reversión',
        }, content_type='application/json')
        self.assertEqual(respuesta.status_code, 200, respuesta.json())
        pago.refresh_from_db()
        self.assertIsNone(pago.liquidacion_cashea_id)
        cuentas = self.saldos()
        self.assertEqual(cuentas[self.cashea.id]['saldo_disponible'], Decimal('29.199999'))
        self.assertEqual(cuentas[self.banco.id]['saldo_disponible_bs'], Decimal('0'))

    def test_el_residuo_positivo_tampoco_se_registra_como_comision(self):
        pago = self.pago('29.200001')
        respuesta = self.liquidar(pago)
        self.assertEqual(respuesta.status_code, 201, respuesta.json())
        self.assertIsNone(VGLiquidacionCashea.objects.get().gasto_id)
        self.assertEqual(self.saldos()[self.cashea.id]['saldo_disponible'], Decimal('0'))

    def test_rechaza_cuando_el_neto_supera_el_financiado_en_un_centavo(self):
        pago = self.pago('29.199999')
        respuesta = self.liquidar(pago, neto='29.21')
        self.assertEqual(respuesta.status_code, 400)
        self.assertIn('mayor a lo que se financió', respuesta.json()['message'])
        self.assertFalse(VGLiquidacionCashea.objects.exists())
        pago.refresh_from_db()
        self.assertIsNone(pago.liquidacion_cashea_id)

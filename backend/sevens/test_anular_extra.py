from decimal import Decimal

from django.utils import timezone

from sevens.models import (
    VGCierreCaja, VGCierreTurno, VGConciliacionMovimiento, VGExtractoBancario,
    VGIngresoExtra, VGMetodoPago, VGMovimientoBancario, VGRol,
)
from sevens.reportes import efectivo_esperado_dia
from sevens.tests import LotesPOSBase


class AnularExtraTests(LotesPOSBase):
    url = '/api/admin/reportes/cuadre-caja/'

    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin)
        self.efectivo = VGMetodoPago.objects.create(nombre='Efectivo prueba', moneda='USD', es_efectivo=True)

    def extra(self, tipo='propina'):
        return VGIngresoExtra.objects.create(
            tipo=tipo, monto=Decimal('5'), metodo_pago=self.efectivo, creado_por=self.cajera,
        )

    def anular(self, item, **kwargs):
        return self.client.post(self.url, {
            'action': 'anular_ingreso_extra', 'id': item.pk, 'fecha': self.hoy.isoformat(),
            'motivo': '  Registro duplicado  ', **kwargs,
        }, content_type='application/json')

    def test_historial_y_cuadre_sin_doble_descuento(self):
        original = self.extra()
        vigente = self.extra('pago_extra')
        antes = efectivo_esperado_dia(self.hoy)
        self.assertEqual(self.anular(original).status_code, 200)
        self.assertEqual(self.anular(original).status_code, 409)
        original.refresh_from_db()
        self.assertEqual(original.monto, Decimal('5'))
        self.assertEqual(original.anulado_por, self.admin)
        self.assertIsNotNone(original.fecha_anulacion)
        self.assertEqual(original.creado_por, self.cajera)
        self.assertEqual(efectivo_esperado_dia(self.hoy), antes - Decimal('5'))
        for url, periodo in [(self.url + f'?fecha={self.hoy}', 'dia'),
                             (f'/api/admin/reportes/cuadre-caja-rango/?desde={self.hoy}&hasta={self.hoy}', 'rango')]:
            data = self.client.get(url).json()
            self.assertEqual([x['id'] for x in data[f'ingresos_extra_{periodo}']], [vigente.pk])
            self.assertEqual(Decimal(data[f'total_ingresos_extra_{periodo}']), 5)
            self.assertEqual(data['anulaciones_extra'][0]['motivo_anulacion'], 'Registro duplicado')

    def test_validacion_y_permisos(self):
        item = self.extra()
        self.assertEqual(self.anular(item, motivo='   ').status_code, 400)
        self.assertEqual(self.anular(self.extra('ingreso_no_facturado')).status_code, 404)
        self.client.force_login(self.cajera)
        self.assertEqual(self.anular(item).status_code, 403)
        self.cajera.id_role = VGRol.objects.get_or_create(nombre_role='Contador')[0]
        self.cajera.save()
        self.assertEqual(self.anular(item).status_code, 403)
        self.assertTrue(VGIngresoExtra.objects.vigentes().filter(pk=item.pk).exists())

    def test_bloquea_conciliacion_hasta_desvincular(self):
        item = self.extra()
        mov = VGMovimientoBancario.objects.create(
            extracto=VGExtractoBancario.objects.create(cuenta_bancaria='Banco'), cuenta_bancaria='Banco',
            fecha=timezone.now(), tipo='credito', monto=5, clase='otro_credito', huella='extra1',
        )
        vinculo = VGConciliacionMovimiento.objects.create(
            movimiento=mov, origen_tipo='ingreso_extra', origen_id=item.pk, metodo='manual', estado='sugerido',
        )
        self.assertEqual(self.anular(item).status_code, 409)
        vinculo.estado = 'confirmado'
        vinculo.save()
        self.assertEqual(self.anular(item).status_code, 409)
        vinculo.estado = 'rechazado'
        vinculo.save()
        self.assertEqual(self.anular(item).status_code, 200)

    def test_bloquea_cierres(self):
        item = self.extra()
        item.cierre_turno = VGCierreTurno.objects.create(numero=1, tipo='normal', fecha_cierre=timezone.now())
        item.save()
        self.assertEqual(self.anular(item).status_code, 409)
        VGCierreCaja.objects.create(fecha=self.hoy)
        self.assertEqual(self.anular(self.extra()).status_code, 409)

    def test_pos_recalcula_abierto_y_bloquea_cerrado_y_acreditado(self):
        lote = self.pago('10').lote_pos
        def agregar():
            r = self.client.post('/api/contabilidad/ingresos-extra/', {
                'tipo': 'pago_extra', 'monto': '120', 'metodo_pago_id': self.pos.pk,
            }, content_type='application/json')
            return VGIngresoExtra.objects.get(pk=r.json()['ingreso']['id'])
        extra = agregar()
        self.assertEqual(self.saldo_banco('Banesco')['por_acreditar_bs'], Decimal('1120'))
        self.assertEqual(self.anular(extra).status_code, 200)
        lote.refresh_from_db()
        self.assertEqual(lote.monto_bruto_sistema_bs, Decimal('1000'))
        self.assertEqual(self.saldo_banco('Banesco')['por_acreditar_bs'], Decimal('1000'))
        otro = agregar()
        lote = self.cerrar(lote)
        self.assertEqual(self.anular(otro).status_code, 409)
        self.acreditar(lote)
        self.assertEqual(self.anular(otro).status_code, 409)

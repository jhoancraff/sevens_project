from decimal import Decimal
from unittest.mock import patch

from sevens import lotes_pos
from sevens.cierre_turno import extras_pendientes, lotes_pos_abiertos_con_cobros_de
from sevens.conciliacion_bancaria import _cargar_pool, resumen_pos
from sevens.impresion_lpd import _build_cierre_lote_pos_bytes
from sevens.models import VGConfiguracionCierreTurno, VGIngresoExtra, VGMetodoPago
from sevens.reportes import totales_pagos_por_metodo
from sevens.tests import LotesPOSBase, flujo_bancario_mensual


class IngresosExtraPOSTests(LotesPOSBase):
    def registrar(self, tipo, monto, metodo=None):
        return self.client.post('/api/contabilidad/ingresos-extra/', {
            'tipo': tipo, 'monto': monto, 'metodo_pago_id': (metodo or self.pos).id,
        }, content_type='application/json')

    def test_propina_y_pago_extra_se_acreditan_dentro_del_mismo_lote(self):
        pago = self.pago('10', usuario=self.cajera)
        self.client.force_login(self.cajera)
        lote = pago.lote_pos
        for tipo, monto in [('propina', '150.25'), ('pago_extra', '25.50')]:
            respuesta = self.registrar(tipo, monto)
            self.assertEqual(respuesta.status_code, 201, respuesta.content)
            self.assertEqual(respuesta.json()['ingreso']['lote_pos_id'], lote.id)
            self.assertEqual(respuesta.json()['ingreso']['lote_pos_estado'], 'abierto')
        lote.refresh_from_db()
        self.assertEqual(lote.monto_bruto_sistema_bs, Decimal('1175.75'))
        self.assertEqual(lote.monto_bruto_usd, Decimal('11.757500'))
        banco = self.saldo_banco('Banesco')
        self.assertEqual(banco['saldo_disponible_bs'], Decimal('0'))
        self.assertEqual(banco['por_acreditar_bs'], Decimal('1175.75'))

        cuadre = next(item for item in totales_pagos_por_metodo(self.hoy) if item['id'] == self.pos.id)
        self.assertEqual(cuadre['ingresos_extra'], Decimal('1.757500'))
        self.assertEqual(cuadre['total_bs'], Decimal('1175.75'))
        contenido = self.client.get(f'/api/admin/lotes-pos/?lote_id={lote.id}').json()['lote']
        self.assertEqual(contenido['num_pagos'], 3)
        self.assertEqual(
            {fila['origen'] for fila in contenido['pagos'] if fila['tipo_registro'] == 'ingreso_extra'},
            {'Propina', 'Pago extra'},
        )
        ticket = _build_cierre_lote_pos_bytes(lote)
        self.assertIn(b'Propina', ticket)
        self.assertIn(b'Pago extra', ticket)
        self.assertFalse(_cargar_pool('Banesco', self.hoy, self.hoy, True))

        lote = self.cerrar(lote)
        self.assertEqual(self.saldo_banco('Banesco')['saldo_disponible'], 0)
        self.assertEqual(flujo_bancario_mensual(self.hoy.year, self.hoy.month, 'Banesco')['total_entrada'], 0)
        lote = self.acreditar(lote)
        banco = self.saldo_banco('Banesco')
        self.assertEqual(banco['saldo_disponible'], Decimal('11.757500'))
        self.assertEqual(banco['saldo_disponible_bs'], Decimal('1175.75'))
        self.assertEqual(banco['ingresos_acumulados'], Decimal('10.000000'))
        self.assertEqual(banco['ingresos_extra_acumulados'], Decimal('1.757500'))
        self.assertEqual(banco['por_acreditar_bs'], 0)
        self.assertEqual(flujo_bancario_mensual(self.hoy.year, self.hoy.month, 'Banesco')['total_entrada'], Decimal('11.757500'))
        self.assertEqual(resumen_pos('Banesco', self.hoy, self.hoy)[0]['sistema'], Decimal('1175.75'))
        lote = lotes_pos.revertir_acreditacion(lote, self.admin, 'Prueba')
        self.assertEqual(self.saldo_banco('Banesco')['saldo_disponible'], 0)
        self.assertEqual(self.saldo_banco('Banesco')['por_acreditar_bs'], Decimal('1175.75'))

    def test_lote_con_solo_una_propina_puede_cerrarse_y_reubicarse(self):
        self.client.force_login(self.cajera)
        respuesta = self.registrar('propina', '250')
        self.assertEqual(respuesta.status_code, 201, respuesta.content)
        ingreso = VGIngresoExtra.objects.get(pk=respuesta.json()['ingreso']['id'])
        config = VGConfiguracionCierreTurno.obtener_config()
        config.fecha_activacion = self.hoy
        config.save(update_fields=['fecha_activacion'])
        self.assertFalse(extras_pendientes(self.cajera, config).exists())
        self.assertEqual(list(lotes_pos_abiertos_con_cobros_de(self.cajera)), [ingreso.lote_pos])
        cerrados = lotes_pos.autoclausurar_lotes_abiertos(self.admin)
        self.assertEqual([l.pk for l in cerrados], [ingreso.lote_pos_id])
        self.assertFalse(lotes_pos_abiertos_con_cobros_de(self.cajera).exists())
        anterior = lotes_pos.anular_lote(cerrados[0], self.admin, 'Lote incorrecto')
        ingreso.refresh_from_db()
        self.assertNotEqual(ingreso.lote_pos_id, anterior.id)
        self.assertEqual(ingreso.lote_pos.estado, 'abierto')
        self.assertEqual(ingreso.lote_pos.monto_bruto_sistema_bs, Decimal('250.00'))
        self.assertEqual(self.saldo_banco('Banesco')['por_acreditar_bs'], Decimal('250.00'))

    def test_caja_puede_corregir_la_cuenta_de_un_extra_en_lote_abierto(self):
        self.client.force_login(self.cajera)
        banco = VGMetodoPago.objects.create(nombre='Transferencia Banesco prueba POS', moneda='VES', cuenta_bancaria='Banesco')
        respuesta = self.registrar('pago_extra', '450')
        self.assertEqual(respuesta.status_code, 201, respuesta.content)
        ingreso = VGIngresoExtra.objects.get(pk=respuesta.json()['ingreso']['id'])
        lote = ingreso.lote_pos
        respuesta = self.client.post('/api/admin/reportes/cuadre-caja/', {
            'action': 'cambiar_metodo_pago', 'tipo': 'ingreso_extra', 'id': ingreso.id,
            'metodo_pago_id': banco.id, 'fecha': self.hoy.isoformat(), 'motivo': 'Era una transferencia',
        }, content_type='application/json')
        self.assertEqual(respuesta.status_code, 200, respuesta.content)
        lote.refresh_from_db()
        ingreso.refresh_from_db()
        self.assertIsNone(ingreso.lote_pos_id)
        self.assertEqual(lote.monto_bruto_usd, 0)
        self.assertEqual(self.saldo_banco('Banesco')['saldo_disponible_bs'], Decimal('450.00'))

    def test_administracion_puede_mover_un_extra_desde_un_lote_cerrado(self):
        self.client.force_login(self.admin)
        respuesta = self.registrar('propina', '250')
        self.assertEqual(respuesta.status_code, 201, respuesta.content)
        ingreso = VGIngresoExtra.objects.get(pk=respuesta.json()['ingreso']['id'])
        lote = self.cerrar(ingreso.lote_pos)
        respuesta = self.client.post('/api/admin/lotes-pos/', {
            'action': 'mover_pago', 'tipo_registro': 'ingreso_extra', 'pago_id': ingreso.id,
            'lote_id': lote.id, 'metodo_pago_id': self.otro_pos.id, 'motivo': 'Se usó el otro punto',
        }, content_type='application/json')
        self.assertEqual(respuesta.status_code, 200, respuesta.content)
        ingreso.refresh_from_db()
        lote.refresh_from_db()
        self.assertEqual(lote.estado, 'anulado')
        self.assertEqual(ingreso.lote_pos.metodo_pago_id, self.otro_pos.id)
        self.assertEqual(self.saldo_banco('Mercantil')['por_acreditar_bs'], Decimal('250.00'))

    def test_un_fallo_al_asignar_el_lote_no_deja_un_ingreso_disponible(self):
        self.client.force_login(self.cajera)
        with patch('sevens.contabilidad_views.asignar_ingreso_extra_a_lote', side_effect=lotes_pos.LoteError('Sin lote')):
            respuesta = self.registrar('propina', '250')
        self.assertEqual(respuesta.status_code, 400, respuesta.content)
        self.assertFalse(VGIngresoExtra.objects.filter(metodo_pago=self.pos).exists())

from datetime import timedelta
from decimal import Decimal
from secrets import token_urlsafe

from django.test import TestCase
from django.utils import timezone

from .models import (
    VGCategoriaProducto, VGDetallePedido, VGMetodoPago, VGNotaEntrega, VGPago, VGPedido,
    VGProducto, VGRol, VGUsuario,
)
from .tests import _set_tasa_actual


class AnulacionCobrosTests(TestCase):
    def setUp(self):
        self.clave = token_urlsafe(24)
        rol, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.admin = VGUsuario.objects.create_superuser(
            username='anulacion_prueba', password=self.clave, cedula='90003200',
            email='anulacion@example.test', id_role=rol,
        )
        self.client.force_login(self.admin)
        self.efectivo, _ = VGMetodoPago.objects.get_or_create(
            nombre='Efectivo USD', defaults={'es_efectivo': True, 'moneda': 'USD'},
        )
        self.pagomovil = VGMetodoPago.objects.create(nombre='Pago móvil prueba anulación', moneda='VES')
        self.cashea = VGMetodoPago.objects.create(nombre='Cashea', moneda='USD', es_cashea=True)
        categoria = VGCategoriaProducto.objects.create(nombre='Categoría prueba anulación')
        self.producto = VGProducto.objects.create(
            nombre='Producto prueba anulación', categoria=categoria, precio_venta='20.00', disponible=True,
        )
        _set_tasa_actual(250)

    def _post(self, url, cuerpo):
        return self.client.post(url, data=cuerpo, content_type='application/json')

    def _nota(self, precio='20.00'):
        pedido = VGPedido.objects.create(
            usuario=self.admin, tipo_pedido='local', estado='entregado', subtotal='0', total='0',
        )
        VGDetallePedido.objects.create(
            pedido=pedido, producto=self.producto, cantidad=1, precio_unitario=precio, estado='entregado',
        )
        VGPedido.objects.filter(pk=pedido.pk).update(subtotal=precio, total=precio)
        respuesta = self._post('/api/pedidos/cobro/', {
            'pedido_ids': [pedido.id], 'cliente_cedula': '12345678', 'cliente_nombre': 'Cliente de prueba',
        })
        self.assertEqual(respuesta.status_code, 201, respuesta.content)
        return VGNotaEntrega.objects.get(pk=respuesta.json()['nota_entrega']['id'])

    def _cobrar(self, nota, **cuerpo):
        return self._post(f'/api/notas-entrega/{nota.id}/abonos/', cuerpo)

    def _abonar(self, nota_id, metodo, monto, referencia='', confirmar=False):
        return self._post(f'/api/notas-entrega/{nota_id}/abonos/', {
            'monto': monto, 'metodo_pago_id': metodo.id, 'referencia': referencia,
            'confirmar_cambio_metodo': confirmar,
        })

    def _anular_cobro(self, nota_id, pago_id, password=None):
        return self._post(f'/api/notas-entrega/{nota_id}/abonos/{pago_id}/anular/', {
            'autorizador_username': self.admin.username,
            'autorizador_password': self.clave if password is None else password,
        })

    def test_anula_solo_el_cobro_elegido_y_recupera_la_disponibilidad_exacta(self):
        from sevens.reportes import disponibilidad_por_cuenta

        _set_tasa_actual(50000)
        nota_base = self._nota('10').id
        self.assertEqual(self._abonar(nota_base, self.pagomovil, '10000', 'base').status_code, 201)
        nota_id = self._nota('10').id
        cobro = self._abonar(nota_id, self.pagomovil, '2000.01', 'cobro-errado')
        self.assertEqual(cobro.status_code, 201, cobro.content)
        pago_id = cobro.json()['pago']['id']
        otro = self._abonar(nota_id, self.efectivo, '9.96', confirmar=True)
        self.assertEqual(otro.status_code, 201, otro.content)
        self.assertEqual(otro.json()['nota_entrega']['estado'], 'pagada')
        _set_tasa_actual(60000)

        def disponibilidad():
            cuentas, _ = disponibilidad_por_cuenta(timezone.localdate())
            return next(cuenta['saldo_disponible_bs'] for cuenta in cuentas if cuenta['id'] == self.pagomovil.id)

        self.assertEqual(disponibilidad(), Decimal('12000.01'))
        self.assertEqual(self._anular_cobro(nota_id, pago_id, password='incorrecta').status_code, 403)
        self.assertEqual(self._anular_cobro(nota_base, pago_id).status_code, 404)
        respuesta = self._anular_cobro(nota_id, pago_id)
        self.assertEqual(respuesta.status_code, 200, respuesta.content)
        self.assertEqual(respuesta.json()['pagos_anulados'], [pago_id])
        nota = respuesta.json()['nota_entrega']
        self.assertEqual(nota['estado'], 'abonada_parcial')
        self.assertEqual(Decimal(nota['saldo_pendiente']), Decimal('0.04'))
        self.assertEqual([pago['id'] for pago in nota['pagos']], [otro.json()['pago']['id']])
        self.assertEqual(disponibilidad(), Decimal('10000.00'))
        self.assertEqual(self._anular_cobro(nota_id, pago_id).status_code, 409)
        self.assertEqual(disponibilidad(), Decimal('10000.00'))
        self.assertEqual(self._abonar(nota_id, self.efectivo, '0.04').status_code, 201)

    def test_anula_cobro_pos_en_lote_acreditado_sin_restar_otros_cobros(self):
        from sevens.lotes_pos import acreditar_lote, cerrar_lote
        from sevens.reportes import disponibilidad_por_cuenta

        pos = VGMetodoPago.objects.create(nombre='Tarjeta prueba anulación', moneda='VES', es_punto_venta=True)
        nota_id = self._nota().id
        primero = self._abonar(nota_id, pos, '1000.01', 'tarjeta-1')
        segundo = self._abonar(nota_id, pos, '2000', 'tarjeta-2')
        self.assertEqual(primero.status_code, 201, primero.content)
        self.assertEqual(segundo.status_code, 201, segundo.content)
        pago = VGPago.objects.get(pk=segundo.json()['pago']['id'])
        acreditar_lote(cerrar_lote(pago.lote_pos, self.admin), self.admin)
        respuesta = self._anular_cobro(nota_id, pago.id)
        self.assertEqual(respuesta.status_code, 200, respuesta.content)
        self.assertEqual([p['id'] for p in respuesta.json()['nota_entrega']['pagos']], [primero.json()['pago']['id']])
        cuentas, _ = disponibilidad_por_cuenta(timezone.localdate())
        fila = next(cuenta for cuenta in cuentas if cuenta['id'] == pos.id)
        self.assertEqual(fila['saldo_disponible_bs'], Decimal('1000.01'))
        pago.lote_pos.refresh_from_db()
        self.assertEqual(pago.lote_pos.estado, 'acreditado')
        self.assertIn(f'Cobro #{pago.id} anulado', pago.lote_pos.notas)

    def test_anular_nota_con_cashea_revierte_la_inicial_y_el_financiamiento(self):
        from sevens.reportes import cashea_por_cobrar_total, disponibilidad_por_cuenta

        nota = self._nota()
        cobro = self._cobrar(
            nota, monto='1000.01', metodo_pago_id=self.pagomovil.id, referencia='PM', cashea_orden='209555005',
        )
        self.assertEqual(cobro.status_code, 201, cobro.content)
        datos = {
            'documento_tipo': 'nota_entrega', 'documento_id': nota.id,
            'motivo': 'error_cobro', 'tipo_resolucion': 'canje',
            'autorizador_username': self.admin.username, 'autorizador_password': self.clave,
        }
        rechazo = self._post('/api/devoluciones/', datos)
        self.assertEqual(rechazo.status_code, 400, rechazo.content)
        self.assertEqual(cashea_por_cobrar_total()['cantidad'], 1)
        datos['tipo_resolucion'] = 'reembolso'
        respuesta = self._post('/api/devoluciones/', datos)
        self.assertEqual(respuesta.status_code, 201, respuesta.content)
        self.assertEqual(respuesta.json()['pagos_revertidos'], 2)
        nota.refresh_from_db()
        self.assertEqual(nota.estado, 'anulada')
        self.assertEqual(nota.saldo_pendiente, Decimal('0'))
        self.assertEqual(cashea_por_cobrar_total()['cantidad'], 0)
        cuentas, _ = disponibilidad_por_cuenta(timezone.localdate())
        self.assertEqual(next(c['saldo_disponible_bs'] for c in cuentas if c['id'] == self.pagomovil.id), Decimal('0'))

    def test_anular_cashea_sin_inicial_conserva_un_abono_previo(self):
        nota = self._nota()
        previo = self._cobrar(nota, monto='4', metodo_pago_id=self.efectivo.id)
        self.assertEqual(previo.status_code, 201, previo.content)
        cobro = self._cobrar(nota, cashea_orden='209555006')
        self.assertEqual(cobro.status_code, 201, cobro.content)
        pago_id = cobro.json()['pago']['id']
        respuesta = self._anular_cobro(nota.id, pago_id)
        self.assertEqual(respuesta.status_code, 200, respuesta.content)
        detalle = respuesta.json()['nota_entrega']
        self.assertEqual(respuesta.json()['pagos_anulados'], [pago_id])
        self.assertEqual(detalle['estado'], 'abonada_parcial')
        self.assertEqual(Decimal(detalle['saldo_pendiente']), Decimal('16'))
        self.assertEqual([pago['id'] for pago in detalle['pagos']], [previo.json()['pago']['id']])

    def test_anular_la_inicial_revierte_tambien_su_cobro_cashea(self):
        nota = self._nota()
        cobro = self._cobrar(nota, monto='4', metodo_pago_id=self.efectivo.id, cashea_orden='209555007')
        self.assertEqual(cobro.status_code, 201, cobro.content)
        pago_id = cobro.json()['pago']['id']
        respuesta = self._anular_cobro(nota.id, pago_id)
        self.assertEqual(respuesta.status_code, 200, respuesta.content)
        detalle = respuesta.json()['nota_entrega']
        self.assertEqual(respuesta.json()['pagos_anulados'], [pago_id, cobro.json()['pago_cashea']['id']])
        self.assertEqual(detalle['estado'], 'pendiente_pago')
        self.assertEqual(Decimal(detalle['saldo_pendiente']), Decimal('20'))
        self.assertEqual(detalle['pagos'], [])

    def test_anular_cashea_liquidado_conserva_el_deposito_registrado(self):
        from sevens.models import VGLiquidacionCashea
        from sevens.reportes import cashea_por_cobrar_total, disponibilidad_por_cuenta

        nota = self._nota()
        cobro = self._cobrar(
            nota, monto='1000', metodo_pago_id=self.pagomovil.id, referencia='PM', cashea_orden='209555008',
        )
        self.assertEqual(cobro.status_code, 201, cobro.content)
        fecha = timezone.localdate().isoformat()
        liquidacion = self._post('/api/admin/cashea/liquidaciones/', {
            'periodo_desde': fecha, 'periodo_hasta': fecha, 'fecha_deposito': fecha,
            'cuenta_destino_id': self.pagomovil.id, 'deposito_bs': '3750', 'total_pagar_usd': '15',
            'monto_financiado_reporte': '16',
        })
        self.assertEqual(liquidacion.status_code, 201, liquidacion.content)
        respuesta = self._anular_cobro(nota.id, cobro.json()['pago_cashea']['id'])
        self.assertEqual(respuesta.status_code, 200, respuesta.content)
        self.assertEqual(cashea_por_cobrar_total()['cantidad'], 0)
        self.assertEqual(VGLiquidacionCashea.objects.get().estado, 'registrada')
        cuentas, _ = disponibilidad_por_cuenta(timezone.localdate())
        por_id = {cuenta['id']: cuenta for cuenta in cuentas}
        self.assertEqual(por_id[self.pagomovil.id]['saldo_disponible_bs'], Decimal('3750.00'))
        self.assertEqual(por_id[self.cashea.id]['saldo_disponible'], Decimal('-16'))

    def test_migracion_vincula_la_inicial_historica_sin_tomar_un_abono_anterior(self):
        from importlib import import_module
        from types import SimpleNamespace
        from django.apps import apps
        from django.db import connection

        nota_con_inicial = self._nota()
        unificado = self._cobrar(nota_con_inicial, monto='4', metodo_pago_id=self.efectivo.id, cashea_orden='209555009')
        self.assertEqual(unificado.status_code, 201, unificado.content)
        nota_sin_inicial = self._nota()
        previo = self._cobrar(nota_sin_inicial, monto='4', metodo_pago_id=self.efectivo.id)
        self.assertEqual(previo.status_code, 201, previo.content)
        financiado = self._cobrar(nota_sin_inicial, cashea_orden='209555010')
        self.assertEqual(financiado.status_code, 201, financiado.content)
        VGPago.objects.filter(pk=previo.json()['pago']['id']).update(
            fecha_pago=timezone.now() - timedelta(minutes=1),
        )

        pago_unificado = VGPago.objects.get(pk=unificado.json()['pago_cashea']['id'])
        pago_sin_inicial = VGPago.objects.get(pk=financiado.json()['pago']['id'])
        VGPago.objects.filter(pk=pago_unificado.pk).update(inicial_cashea=None)
        migracion = import_module('sevens.migrations.0096_anulacion_cobros_nota_entrega')
        migracion.vincular_iniciales_cashea(apps, SimpleNamespace(connection=connection))
        pago_unificado.refresh_from_db()
        pago_sin_inicial.refresh_from_db()
        self.assertEqual(pago_unificado.inicial_cashea_id, unificado.json()['pago']['id'])
        self.assertIsNone(pago_sin_inicial.inicial_cashea_id)

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from decimal import Decimal
from unittest.mock import patch

from django.db import connection
from django.test import TransactionTestCase, skipUnlessDBFeature
from django.test.utils import CaptureQueriesContext

from . import lotes_pos as pos
from .conciliacion_bancaria import resumen_pos
from .impresion_lpd import _build_cierre_lote_pos_bytes
from .models import (
    VGCliente, VGCorreccionMetodoPago, VGCorrelativoFiscal, VGFactura, VGIngresoExtra,
    VGLotePOS, VGMetodoPago, VGNotaEntrega, VGPago, VGRol, VGTrasladoLotePOS, VGUsuario,
)
from .reportes import pos_por_cobrar_transitorio, totales_pagos_por_metodo
from .tests import LotesPOSBase, _set_tasa_actual, flujo_bancario_mensual


class TrasladoPOSTests(LotesPOSBase):
    url = '/api/admin/lotes-pos/'

    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin)

    def detalle(self, lote):
        return self.client.get(self.url, {'lote_id': lote.id}).json()['lote']

    def post(self, action, datos, **kwargs):
        return self.client.post(self.url, {'action': action, **datos, **kwargs}, content_type='application/json')

    def datos(self, registro, destino):
        return {
            'lote_id': registro.lote_pos_id, 'pago_id': registro.id,
            'tipo_registro': 'pago' if isinstance(registro, VGPago) else 'ingreso_extra',
            'destino_id': destino.pk if destino != 'nuevo' else 'nuevo',
        }

    def previa(self, datos):
        r = self.post('previsualizar_traslado', datos)
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()['previa']

    def confirmar(self, datos, firma, motivo='Cierre físico'):
        return self.post('confirmar_traslado', datos, firma=firma, motivo=motivo)

    def mover(self, registro, destino):
        datos = self.datos(registro, destino)
        r = self.confirmar(datos, self.previa(datos)['firma'])
        self.assertEqual(r.status_code, 200, r.content)
        registro.refresh_from_db()
        return r.json()['lote']

    def extra(self, tipo, monto='2.501234'):
        extra = VGIngresoExtra.objects.create(
            metodo_pago=self.pos, tipo=tipo, monto=Decimal(monto), tasa_cambio_referencia=Decimal('100'),
            creado_por=self.cajera, descripcion='Prueba de cierre',
        )
        pos.asignar_ingreso_extra_a_lote(extra, self.cajera)
        extra.refresh_from_db()
        return extra

    def saldos(self):
        total = pos_por_cobrar_transitorio(self.hoy)
        banco = self.saldo_banco('Banesco')
        return (total['total_bs'], total['total_usd'], banco['saldo_disponible_bs'], banco['saldo_disponible'],
                banco['por_acreditar_bs'], banco['por_acreditar_usd'])

    def test_cerrados_nota_original_precision_saldos_y_reportes(self):
        cliente = VGCliente.objects.create(nombre='Cliente POS')
        nota = VGNotaEntrega.objects.create(cliente=cliente, metodo_pago=self.pos, total=Decimal('20'))
        pago = VGPago.objects.create(
            nota_entrega=nota, monto=Decimal('12.345678'), monto_bs_original=Decimal('1234.58'),
            tasa_cambio_referencia=Decimal('100.0000'), referencia='REF-123', numero_cobro=42,
            metodo_pago=self.pos, creado_por=self.cajera,
        )
        pos.asignar_pago_a_lote(pago, self.cajera)
        self.pago('2')
        origen = self.cerrar(pago.lote_pos)
        destino = self.cerrar(self.pago('8').lote_pos)
        VGLotePOS.objects.filter(pk=origen.pk).update(fecha_operacion=self.hoy - timedelta(days=1))
        _set_tasa_actual('800')
        antes = self.saldos()
        original = VGPago.objects.values().get(pk=pago.pk)
        totales = totales_pagos_por_metodo(self.hoy)
        datos = self.datos(pago, destino)
        previa = self.previa(datos)
        self.assertIn('fechas diferentes', ' '.join(previa['avisos']))
        self.assertEqual(previa['saldos'], {
            'monto_bs': '1234.58', 'monto_usd': '12.345678',
            'origen_antes_bs': '1434.58', 'origen_despues_bs': '200.00',
            'origen_antes_usd': '14.345678', 'origen_despues_usd': '2.000000',
            'destino_antes_bs': '800.00', 'destino_despues_bs': '2034.58',
            'destino_antes_usd': '8.000000', 'destino_despues_usd': '20.345678',
        })
        self.assertEqual(self.confirmar(datos, previa['firma']).status_code, 200)
        self.assertEqual(VGPago.objects.values().get(pk=pago.pk), {**original, 'lote_pos_id': destino.pk})
        self.assertEqual(VGPago.objects.count(), 3)
        self.assertEqual(self.saldos(), antes)
        self.assertEqual(totales_pagos_por_metodo(self.hoy), totales)
        self.assertFalse(VGCorreccionMetodoPago.objects.exists())
        for lote in [origen, destino]:
            lote.refresh_from_db()
            self.assertEqual(lote.estado, 'cerrado')
            self.assertIn('Cierre físico', lote.notas)
            traslado, = self.detalle(lote)['historial_traslados']
            self.assertEqual(traslado['nombre_usuario'], self.admin.username)
            self.assertEqual(traslado['registro_id'], pago.pk)
            for k, v in previa['saldos'].items():
                self.assertEqual(traslado[k], v)
        cuadre = self.client.get('/api/admin/reportes/cuadre-caja/', {'fecha': self.hoy}).json()['pos']
        self.assertEqual(cuadre['cobrado_dia_bs'], '2034.58')
        self.assertEqual(cuadre['por_acreditar_bs'], '2234.58')
        self.assertEqual(Decimal(cuadre['disponibilidad_real_usd']), 0)
        self.assertFalse(resumen_pos('Banesco', self.hoy, self.hoy))
        self.assertIn(b'Fecha original', _build_cierre_lote_pos_bytes(origen, True))
        self.assertIn(nota.codigo.encode(), _build_cierre_lote_pos_bytes(destino, True))
        self.acreditar(destino)
        self.assertEqual(resumen_pos('Banesco', self.hoy, self.hoy)[0]['sistema'], Decimal('2034.58'))
        self.assertEqual(flujo_bancario_mensual(self.hoy.year, self.hoy.month, 'Banesco')['total_entrada'], Decimal('20.345678'))

    def test_solo_lectura_y_nuevo_lote_una_vez(self):
        pago = self.pago()
        origen = self.cerrar(pago.lote_pos)
        opciones = self.detalle(origen)['destinos']
        self.assertEqual([(o['id'], o['estado']) for o in opciones], [('nuevo', 'abierto')])
        datos = self.datos(pago, 'nuevo')
        with CaptureQueriesContext(connection) as consultas:
            previa = self.previa(datos)
        for consulta in consultas:
            self.assertNotRegex(consulta['sql'], r'(?i)\b(INSERT|UPDATE|DELETE|NEXTVAL)\b')
        self.assertTrue(previa['anular_origen'])
        self.assertEqual(VGLotePOS.objects.count(), 1)
        self.assertEqual(self.confirmar(datos, previa['firma']).status_code, 200)
        self.assertEqual(self.confirmar(datos, previa['firma']).status_code, 400)
        origen.refresh_from_db()
        self.assertEqual(origen.estado, 'anulado')
        self.assertIn('sin movimientos', origen.notas)
        destino = VGLotePOS.objects.get(estado='abierto')
        self.assertEqual(destino.monto_bruto_usd, pago.monto)
        self.acreditar(self.cerrar(destino))
        self.assertEqual(VGTrasladoLotePOS.objects.count(), 1)
        self.assertEqual(self.detalle(origen)['historial_traslados'], self.detalle(destino)['historial_traslados'])

    def test_factura_abierto_a_cerrado_conserva_abierto_vacio(self):
        destino = self.cerrar(self.pago('3').lote_pos)
        factura = VGFactura.objects.create(numero_factura=424, numero_control=45, cliente=VGCliente.objects.create(nombre='POS'))
        pago = VGPago.objects.create(factura=factura, metodo_pago=self.pos, monto=Decimal('5'), tasa_cambio_referencia=100)
        pos.asignar_pago_a_lote(pago, self.admin)
        self.assertEqual(self.detalle(pago.lote_pos)['pagos'][0]['origen'], 'Factura #424')
        origen = self.mover(pago, destino)
        self.assertEqual((origen['estado'], origen['num_pagos']), ('abierto', 0))
        self.assertEqual(self.pago().lote_pos_id, origen['id'])
        self.assertEqual((pago.lote_pos_id, pago.factura_id), (destino.pk, factura.pk))

    def test_extras_cierre_reimpresion_y_conservacion(self):
        propina = self.extra('propina')
        extra = self.extra('pago_extra', '1')
        origen = self.cerrar(extra.lote_pos)
        destino = self.pago('5').lote_pos
        antes = self.saldos()
        original = VGIngresoExtra.objects.values().get(pk=propina.pk)
        self.assertEqual(self.mover(propina, destino)['estado'], 'cerrado')
        self.assertEqual(VGIngresoExtra.objects.values().get(pk=propina.pk), {**original, 'lote_pos_id': destino.pk})
        ticket = _build_cierre_lote_pos_bytes(origen, True)
        self.assertIn(b'Pago extra', ticket)
        self.assertIn(b'100,00', ticket)
        self.assertNotIn(b'Propina', ticket)
        self.assertEqual(self.mover(extra, destino)['estado'], 'anulado')
        self.assertEqual(self.saldos(), antes)
        self.assertEqual(set(VGTrasladoLotePOS.objects.values_list('tipo', flat=True)), {'propina', 'pago_extra'})
        ticket = _build_cierre_lote_pos_bytes(self.cerrar(destino), True)
        for texto in (b'850,12', b'Propina', b'Pago extra', b'REIMPRESION'):
            self.assertIn(texto, ticket)

    def test_solo_extras_pueden_cerrarse_e_imprimirse(self):
        for tipo, etiqueta in [('propina', b'Propina'), ('pago_extra', b'Pago extra')]:
            lote = self.extra(tipo).lote_pos
            with patch('sevens.contabilidad_views.imprimir_cierre_lote_pos', return_value=(True, None)) as imprimir:
                r = self.post('cerrar_lote', {'lote_id': lote.pk})
                self.assertEqual(r.status_code, 200, r.content)
                self.assertEqual(r.json()['lote']['num_pagos'], 1)
                self.assertIn(etiqueta, _build_cierre_lote_pos_bytes(imprimir.call_args.args[0]))
                self.assertEqual(self.post('imprimir_lote', {'lote_id': lote.pk}).status_code, 200)
                self.assertTrue(imprimir.call_args.kwargs['es_reimpresion'])

    def test_destinos_incompatibles_estados_y_anulacion(self):
        pago = self.pago()
        origen = self.cerrar(pago.lote_pos)
        otro = self.pago(metodo=self.otro_pos).lote_pos
        destino = self.pago().lote_pos
        opciones = self.detalle(origen)['destinos']
        self.assertEqual([(o['id'], o['estado']) for o in opciones], [(destino.pk, 'abierto')])
        datos = self.datos(pago, destino)
        for invalido in [origen.pk, otro.pk, 'nuevo', None]:
            self.assertEqual(self.post('previsualizar_traslado', datos, destino_id=invalido).status_code, 400)
        for campo, valor in [('cuenta_bancaria', 'Otro'), ('moneda', 'USD'), ('estado', 'anulado'), ('estado', 'acreditado')]:
            VGLotePOS.objects.filter(pk=destino.pk).update(**{campo: valor})
            self.assertEqual(self.post('previsualizar_traslado', datos).status_code, 400)
            self.assertNotIn(destino.pk, [o['id'] for o in self.detalle(origen)['destinos']])
            VGLotePOS.objects.filter(pk=destino.pk).update(**{campo: getattr(destino, campo)})
        for estado in ['anulado', 'acreditado']:
            VGLotePOS.objects.filter(pk=origen.pk).update(estado=estado)
            self.assertEqual(self.post('previsualizar_traslado', datos).status_code, 400)
        VGLotePOS.objects.filter(pk=origen.pk).update(estado='cerrado')
        VGPago.objects.filter(pk=pago.pk).update(estado='anulado')
        self.assertEqual(self.post('previsualizar_traslado', datos).status_code, 400)
        self.assertFalse(VGTrasladoLotePOS.objects.exists())

    def test_permisos_motivo_y_firma_ligada_al_usuario(self):
        pago = self.pago()
        self.cerrar(pago.lote_pos)
        datos = self.datos(pago, 'nuevo')
        firma = self.previa(datos)['firma']
        for motivo in ['', '   ', None]:
            self.assertEqual(self.confirmar(datos, firma, motivo).status_code, 400)
        self.assertEqual(self.confirmar(datos, None).status_code, 400)
        self.client.force_login(self.cajera)
        self.assertEqual(self.post('previsualizar_traslado', datos).status_code, 401)
        self.assertEqual(self.confirmar(datos, firma).status_code, 401)
        self.cajera.id_role = VGRol.objects.get_or_create(nombre_role='Contador')[0]
        self.cajera.save(update_fields=['id_role'])
        self.assertEqual(self.confirmar(datos, firma).status_code, 400)
        self.assertEqual(self.confirmar(datos, self.previa(datos)['firma']).status_code, 200)
        self.assertEqual(VGTrasladoLotePOS.objects.get().usuario, self.cajera)

    def test_version_cambia_por_creacion_cobro_cierre_o_acreditacion(self):
        pago = self.pago()
        self.cerrar(pago.lote_pos)
        datos = self.datos(pago, 'nuevo')
        firma = self.previa(datos)['firma']
        destino = self.pago().lote_pos
        self.assertEqual(self.confirmar(datos, firma).status_code, 400)
        datos = self.datos(pago, destino)
        for accion in [self.pago, lambda: self.cerrar(destino), lambda: self.acreditar(destino)]:
            firma = self.previa(datos)['firma']
            accion()
            respuesta = self.confirmar(datos, firma)
            self.assertEqual(respuesta.status_code, 400)
            self.assertIn('vista previa', respuesta.json()['message'])
        self.assertFalse(VGTrasladoLotePOS.objects.exists())

    def test_fallo_historial_revierte_hasta_el_correlativo(self):
        pago = self.pago()
        origen = self.cerrar(pago.lote_pos)
        correlativo = VGCorrelativoFiscal.objects.get(serie='LOTE_POS')
        args = (self.admin, origen.pk, 'pago', pago.pk, 'nuevo')
        firma = pos.previsualizar_traslado(*args)['firma']
        with patch.object(VGTrasladoLotePOS.objects, 'create', side_effect=RuntimeError('historial')):
            with self.assertRaisesRegex(RuntimeError, 'historial'):
                pos.confirmar_traslado(*args, 'Error de prueba', firma)
        pago.refresh_from_db()
        origen.refresh_from_db()
        self.assertEqual((pago.lote_pos_id, origen.estado, origen.notas), (origen.pk, 'cerrado', ''))
        self.assertEqual(origen.monto_bruto_usd, pago.monto)
        self.assertEqual(VGLotePOS.objects.count(), 1)
        self.assertEqual(VGCorrelativoFiscal.objects.get(pk=correlativo.pk).ultimo_numero, correlativo.ultimo_numero)

    def test_cambiar_cuenta_desde_abierto_se_audita_aparte(self):
        pago = self.pago()
        respuesta = self.post('mover_pago', {
            'pago_id': pago.id, 'lote_id': pago.lote_pos_id, 'metodo_pago_id': self.otro_pos.pk, 'motivo': 'Otro POS',
        })
        self.assertEqual(respuesta.status_code, 200, respuesta.content)
        self.assertEqual(respuesta.json()['lote']['estado'], 'abierto')
        pago.refresh_from_db()
        self.assertEqual(pago.lote_pos.metodo_pago_id, self.otro_pos.id)
        self.assertEqual(VGCorreccionMetodoPago.objects.get(registro_id=pago.pk).motivo, 'Otro POS')
        self.assertFalse(VGTrasladoLotePOS.objects.exists())

    def test_cambio_de_referencia_o_saldo_inconsistente_invalida_la_vista(self):
        pago = self.pago()
        self.cerrar(pago.lote_pos)
        datos = self.datos(pago, 'nuevo')
        firma = self.previa(datos)['firma']
        VGPago.objects.filter(pk=pago.pk).update(referencia='Otra referencia')
        self.assertEqual(self.confirmar(datos, firma).status_code, 400)
        VGLotePOS.objects.filter(pk=pago.lote_pos_id).update(monto_bruto_sistema_bs=1)
        self.assertEqual(self.post('previsualizar_traslado', datos).status_code, 400)
        self.assertFalse(VGTrasladoLotePOS.objects.exists())

    def test_resultado_distinto_de_la_previa_revierte_el_traslado(self):
        pago = self.pago()
        self.cerrar(pago.lote_pos)
        destino = self.pago().lote_pos
        datos = self.datos(pago, destino)
        firma = self.previa(datos)['firma']
        with patch.object(pos, 'recalcular_lote'):
            self.assertEqual(self.confirmar(datos, firma).status_code, 400)
        pago.refresh_from_db()
        self.assertEqual(pago.lote_pos_id, datos['lote_id'])
        self.assertFalse(VGTrasladoLotePOS.objects.exists())


class TrasladoSimultaneoTests(TransactionTestCase):
    @skipUnlessDBFeature('has_select_for_update')
    def test_dos_confirmaciones_simultaneas_crean_un_solo_destino_e_historial(self):
        usuario = VGUsuario.objects.create_user(username='pos_simultaneo', cedula='90120100', is_staff=True)
        metodo = VGMetodoPago.objects.create(
            nombre='Punto simultáneo', moneda='VES', cuenta_bancaria='Banesco', es_punto_venta=True,
        )
        ingreso = VGIngresoExtra.objects.create(
            metodo_pago=metodo, tipo='propina', monto=Decimal('5'), tasa_cambio_referencia=Decimal('100'),
        )
        origen = pos.cerrar_lote(pos.asignar_ingreso_extra_a_lote(ingreso, usuario), usuario)
        args = (usuario, origen.pk, 'ingreso_extra', ingreso.pk, 'nuevo')
        firma = pos.previsualizar_traslado(*args)['firma']
        barrera = Barrier(2, timeout=10)

        def confirmar():
            try:
                barrera.wait()
                pos.confirmar_traslado(*args, 'Cierre físico', firma)
                return True
            except pos.LoteError:
                return False
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            respuestas = [pool.submit(confirmar) for _ in range(2)]
            self.assertCountEqual([r.result(timeout=20) for r in respuestas], [True, False])
        self.assertEqual(VGTrasladoLotePOS.objects.count(), 1)
        self.assertEqual(VGLotePOS.objects.get(estado='abierto').monto_bruto_sistema_bs, Decimal('500.00'))

from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.test import TestCase
from django.utils import timezone

from sevens.models import (
    VGAjustePedido, VGCategoriaProducto, VGDetallePedido, VGMesa,
    VGPedido, VGProducto, VGRol, VGUsuario,
)


class AgregarProductosAlPedidoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        mesero, _ = VGRol.objects.get_or_create(nombre_role='Mesero')
        cajera, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        cls.mesero = VGUsuario.objects.create_user(
            username='mesero_salon', cedula='99711001', email='mesero_salon@sevens.test', id_role=mesero,
        )
        cls.cajera = VGUsuario.objects.create_user(
            username='cajera_salon', cedula='99711002', email='cajera_salon@sevens.test', id_role=cajera,
        )
        cls.mesa = VGMesa.objects.create(numero=987)
        parrilla = VGCategoriaProducto.objects.create(nombre='Parrilla salón', ip_impresora='192.0.2.20')
        barra = VGCategoriaProducto.objects.create(nombre='Barra salón', ip_impresora='192.0.2.21')
        cls.carne = VGProducto.objects.create(nombre='Carne en vara', categoria=parrilla, precio_venta=12, costo_estimado=4)
        cls.jugo = VGProducto.objects.create(nombre='Jugo', categoria=barra, precio_venta=3, costo_estimado=1)

    def setUp(self):
        self.client.force_login(self.mesero)
        whatsapp = patch('sevens.api_views.send_whatsapp_new_order_alert')
        whatsapp.start()
        self.addCleanup(whatsapp.stop)

    def post(self, ruta, datos=None):
        return self.client.post(ruta, datos or {}, content_type='application/json')

    def crear_cuenta(self, nombre='Ana', producto=None):
        datos = self.datos_pedido(nombre, producto or self.carne)
        respuesta = self.post('/api/pedidos/', datos)
        self.assertEqual(respuesta.status_code, 201, respuesta.content)
        pedido = VGPedido.objects.get(pk=respuesta.json()['pedido']['id'])
        pedido.estado = 'entregado'
        pedido.fecha_inicio_preparacion = timezone.now()
        pedido.save(update_fields=['estado', 'fecha_inicio_preparacion'])
        pedido.detalles.update(estado='entregado')
        return pedido

    def datos_pedido(self, nombre, producto):
        return {
            'tipo_pedido': 'local', 'mesa_id': self.mesa.id,
            'cliente_nombre': nombre, 'items': [{'product_id': producto.id, 'cantidad': 1}],
        }

    def datos_ronda(self, cuenta):
        return self.datos_pedido('Nombre ajeno', self.jugo) | {
            'solicitud_ronda': str(uuid4()),
        }

    def agregar_ronda(self, pedido, datos=None):
        return self.post(f'/api/pedidos/{pedido.id}/agregar-productos/', datos or self.datos_ronda(pedido))

    def cobrar(self, pedidos, **extra):
        return self.post('/api/pedidos/cobro/', {
            'pedido_ids': pedidos, 'cliente_nombre': 'Ana', 'cliente_cedula': '99711111', **extra,
        })

    @patch('sevens.impresion_termica._enviar_ticket_comanda', return_value={'ok': True})
    def test_el_jugo_se_agrega_al_mismo_pedido_y_se_imprime_una_vez_en_barra(self, enviar):
        ana = self.crear_cuenta()
        otra_ana = self.crear_cuenta()
        luis = self.crear_cuenta('Luis')
        carne = ana.detalles.get()
        datos = self.datos_ronda(ana)
        datos['notas'] = 'Jugo sin hielo'

        respuesta = self.agregar_ronda(ana, datos)
        self.assertEqual(respuesta.status_code, 200, respuesta.content)
        self.assertEqual(respuesta.json()['pedido']['id'], ana.id)
        self.assertTrue(self.agregar_ronda(ana, datos).json()['ya_registrada'])
        enviar.assert_called_once()
        self.assertEqual(enviar.call_args.args[0], '192.0.2.21')
        self.assertEqual(VGPedido.objects.filter(mesa=self.mesa).count(), 3)
        ana.refresh_from_db()
        carne.refresh_from_db()
        jugo = ana.detalles.get(producto=self.jugo)
        self.assertEqual((carne.estado, jugo.estado), ('entregado', 'en_preparacion'))
        self.assertEqual(jugo.envio.notas, 'Jugo sin hielo')
        self.assertEqual(ana.total, Decimal('15.00'))
        self.assertEqual(otra_ana.detalles.count(), 1)
        self.assertEqual(luis.detalles.count(), 1)
        mesa = self.client.get('/api/pedidos/mesas-atendidas/').json()['mesas'][0]
        self.assertEqual(len(mesa['pedidos']), 3)
        self.assertEqual(len(next(p for p in mesa['pedidos'] if p['id'] == ana.id)['detalles']), 2)

    def test_reimpresion_envia_solo_el_producto_marcado(self):
        ana = self.crear_cuenta()
        luis = self.crear_cuenta('Luis')
        with patch('sevens.api_views.imprimir_comandas_pedido', return_value=[]):
            self.assertEqual(self.agregar_ronda(ana).status_code, 200)
        jugo = ana.detalles.get(producto=self.jugo)
        ruta = f'/api/pedidos/{ana.id}/reimprimir-comanda/'
        with patch('sevens.api_views.imprimir_comandas_pedido', return_value=[]) as imprimir:
            self.assertEqual(self.post(ruta).status_code, 400)
            self.assertEqual(self.post(ruta, {'detalle_ids': [luis.detalles.get().pk]}).status_code, 409)
            self.assertEqual(self.post(ruta, {'detalle_ids': [jugo.pk], 'destinos': ['192.0.2.21:9100']}).status_code, 200)
            imprimir.assert_called_once()
        self.assertEqual(imprimir.call_args.kwargs['detalles'], [jugo])
        self.assertEqual(imprimir.call_args.kwargs['solo_destinos'], {'192.0.2.21:9100'})
        self.assertTrue(imprimir.call_args.args[0].es_reimpresion_comanda)

    def test_caja_mueve_el_unico_producto_al_pedido_existente_sin_imprimir(self):
        ana = self.crear_cuenta()
        luis = self.crear_cuenta('Luis', self.jugo)
        detalle = luis.detalles.get()
        detalle.notas = 'Sin hielo'
        detalle.save(update_fields=['notas'])
        ruta = f'/api/pedidos/{luis.id}/items/{detalle.id}/mover/'
        datos = {'pedido_destino_id': ana.id, 'motivo': 'El jugo era de Ana'}
        self.assertGreaterEqual(self.post(ruta, datos).status_code, 400)
        self.client.force_login(self.cajera)
        with patch('sevens.api_views.imprimir_comandas_pedido') as imprimir:
            respuesta = self.post(ruta, datos)
            self.assertEqual(respuesta.status_code, 200, respuesta.content)
            imprimir.assert_not_called()
        luis.refresh_from_db()
        ana.refresh_from_db()
        detalle.refresh_from_db()
        self.assertEqual(luis.estado, 'cancelado')
        self.assertEqual(luis.total, 0)
        self.assertEqual(detalle.pedido_id, ana.id)
        self.assertEqual(ana.total, Decimal('15.00'))
        self.assertEqual(detalle.notas, 'Sin hielo')
        self.assertEqual(detalle.estado, 'entregado')
        self.assertEqual(VGPedido.objects.filter(mesa=self.mesa).count(), 2)
        ajuste = VGAjustePedido.objects.get(tipo='cambio_cuenta')
        self.assertEqual((ajuste.cuenta_origen, ajuste.cuenta_destino, ajuste.creado_por), (luis.id, ana.id, self.cajera))

    @patch('sevens.facturacion_views.imprimir_prefactura_caja')
    def test_precuenta_se_regenera_con_el_mismo_numero_de_pedido(self, imprimir):
        ana = self.crear_cuenta()
        self.client.force_login(self.cajera)
        anterior = self.post('/api/prefacturas/', {'pedido_ids': [ana.id]})
        self.assertEqual(anterior.status_code, 201, anterior.content)
        self.client.force_login(self.mesero)
        with patch('sevens.api_views.imprimir_comandas_pedido', return_value=[]):
            self.assertEqual(self.agregar_ronda(ana).status_code, 200)
        self.client.force_login(self.cajera)

        cobro = self.cobrar([ana.id], confirmar_monto_cuenta=True)
        self.assertEqual(cobro.status_code, 409, cobro.content)
        self.assertTrue(cobro.json()['requiere_regenerar'])
        nueva = self.post('/api/prefacturas/', {'pedido_ids': [ana.id]})
        self.assertEqual(nueva.status_code, 201, nueva.content)
        cobro = self.cobrar([ana.id])
        self.assertEqual(cobro.status_code, 201, cobro.content)
        self.assertEqual(Decimal(cobro.json()['nota_entrega']['total']), Decimal('15.00'))
        self.client.force_login(self.mesero)
        self.assertEqual(self.agregar_ronda(ana).status_code, 409)

    def test_agregar_al_pedido_sin_enviar_conserva_los_productos_pendientes(self):
        ana = self.crear_cuenta()
        VGPedido.objects.filter(pk=ana.id).update(estado='pendiente', fecha_inicio_preparacion=None)
        ana.detalles.update(estado='pendiente')
        with patch('sevens.api_views.imprimir_comandas_pedido', return_value=[]) as imprimir:
            self.assertEqual(self.agregar_ronda(ana).status_code, 200)
            imprimir.assert_not_called()
            respuesta = self.post(f'/api/pedidos/{ana.id}/estado/', {'estado': 'en_preparacion'})
            self.assertEqual(respuesta.status_code, 200, respuesta.content)
            ids = list(ana.detalles.order_by('pk').values_list('pk', flat=True))
            self.assertEqual(respuesta.json()['detalle_ids'], ids)
            self.assertEqual([detalle.id for detalle in imprimir.call_args.kwargs['detalles']], ids)

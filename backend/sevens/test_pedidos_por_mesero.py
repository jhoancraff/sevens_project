from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase

from sevens.models import (
    VGCategoriaProducto, VGCliente, VGDetallePedido, VGPedido, VGProducto, VGRol, VGUsuario,
)


@patch('sevens.api_views._notify_cocina_event', return_value=None)
class PedidosPorMeseroTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for index, (atributo, nombre_rol) in enumerate([
            ('mesero', 'Mesero'),
            ('otro', 'Mesero'),
            ('caja', 'Cajera'),
            ('admin', 'Administrador'),
            ('contador', 'Contador'),
            ('cocina', 'Cocinero'),
        ], start=1):
            rol, _ = VGRol.objects.get_or_create(nombre_role=nombre_rol)
            usuario = VGUsuario.objects.create_user(
                username=f'pedido_por_mesero_{index}', cedula=str(99000100 + index),
                email=f'pedido_por_mesero_{index}@sevens.test', id_role=rol,
            )
            setattr(cls, atributo, usuario)
        categoria = VGCategoriaProducto.objects.create(nombre='Platos para pedidos por mesero')
        cls.plato = VGProducto.objects.create(nombre='Plato', categoria=categoria, precio_venta=10, costo_estimado=5)
        cls.cliente = VGCliente.objects.create(nombre='Cliente compartido')

    def pedido(self, usuario, tipo='llevar', total='10.00', grupo=None, estado='pendiente'):
        pedido = VGPedido.objects.create(
            usuario=usuario, cliente=self.cliente, tipo_pedido=tipo, estado=estado,
            subtotal=total, total=total, grupo_pedido=grupo,
        )
        VGDetallePedido.objects.create(pedido=pedido, producto=self.plato, cantidad=1, precio_unitario=total)
        return pedido

    def grupos_visibles(self, usuario):
        self.client.force_login(usuario)
        respuesta = self.client.get('/api/pedidos/delivery/')
        self.assertEqual(respuesta.status_code, 200, respuesta.json())
        return respuesta.json()['pedidos_delivery']

    def payload(self, tipo='llevar', **extra):
        return {
            'tipo_pedido': tipo, 'cliente_nombre': self.cliente.nombre,
            'items': [{'product_id': self.plato.id, 'cantidad': 1}], **extra,
        }

    def post(self, ruta, datos):
        return self.client.post(ruta, datos, content_type='application/json')

    def test_separacion_por_mesero_con_cliente_y_grupo_compartidos(self, _notify):
        original = self.pedido(self.otro, 'delivery', '30.00')
        ronda = self.pedido(self.mesero, 'delivery', '12.00', grupo=original)
        llevar = self.pedido(self.mesero, total='15.00')
        self.pedido(self.otro, estado='pagado')

        propios = self.grupos_visibles(self.mesero)
        self.assertEqual({g['grupo_id'] for g in propios}, {ronda.id, llevar.id})
        self.assertEqual({p['id'] for g in propios for p in g['pedidos']}, {ronda.id, llevar.id})
        self.assertEqual(sum(Decimal(g['total']) for g in propios), Decimal('27.00'))

        ajenos = self.grupos_visibles(self.otro)
        self.assertEqual([p['id'] for g in ajenos for p in g['pedidos']], [original.id])
        self.assertEqual(ajenos[0]['total'], '30.00')

        for usuario in (self.caja, self.admin, self.contador):
            with self.subTest(usuario=usuario.username):
                grupos = self.grupos_visibles(usuario)
                conjunto = next(g for g in grupos if g['grupo_id'] == original.id)
                self.assertEqual({p['id'] for p in conjunto['pedidos']}, {ronda.id, original.id})
                self.assertEqual(conjunto['total'], '42.00')

    def test_un_mesero_no_puede_consultar_editar_ni_enviar_pedidos_ajenos(self, _notify):
        self.client.force_login(self.mesero)
        for tipo in ('llevar', 'delivery'):
            with self.subTest(tipo=tipo):
                pedido = self.pedido(self.otro, tipo)
                detalle = pedido.detalles.get()
                ruta = f'/api/pedidos/{pedido.id}/'
                self.assertEqual(self.client.get(ruta).status_code, 404)
                operaciones = {
                    'actualizar/': self.payload(tipo),
                    'estado/': {'estado': 'en_preparacion'},
                    'reimprimir-comanda/': {},
                    f'items/{detalle.id}/reimprimir/': {},
                }
                for operacion, datos in operaciones.items():
                    self.assertEqual(self.post(ruta + operacion, datos).status_code, 404)
                pedido.refresh_from_db()
                self.assertEqual(pedido.estado, 'pendiente')

    def test_solo_puede_usar_un_pedido_visible_como_origen_de_la_ronda(self, _notify):
        original = self.pedido(self.otro, 'delivery')
        propia = self.pedido(self.mesero, 'delivery', grupo=original)
        self.client.force_login(self.mesero)
        respuesta = self.post('/api/pedidos/', self.payload('delivery', grupo_pedido_id=original.id))
        self.assertEqual(respuesta.status_code, 400)
        respuesta = self.post('/api/pedidos/', self.payload('delivery', grupo_pedido_id=propia.id))
        self.assertEqual(respuesta.status_code, 201, respuesta.json())
        ronda = VGPedido.objects.get(pk=respuesta.json()['pedido']['id'])
        self.assertEqual((ronda.usuario_id, ronda.grupo_pedido_id), (self.mesero.id, original.id))

    def test_el_dueno_puede_editar_y_cocina_puede_iniciar_la_preparacion(self, _notify):
        pedido = self.pedido(self.mesero, 'delivery')
        ruta = f'/api/pedidos/{pedido.id}/'
        self.client.force_login(self.mesero)
        self.assertEqual(self.client.get(ruta).status_code, 200)
        respuesta = self.post(ruta + 'actualizar/', self.payload('delivery', notas='Enviar a domicilio'))
        self.assertEqual(respuesta.status_code, 200, respuesta.json())

        self.client.force_login(self.cocina)
        self.assertEqual(self.client.get(ruta).status_code, 200)
        respuesta = self.post(ruta + 'estado/', {'estado': 'en_preparacion'})
        self.assertEqual(respuesta.status_code, 200, respuesta.json())
        pedido.refresh_from_db()
        self.assertEqual(pedido.estado, 'en_preparacion')

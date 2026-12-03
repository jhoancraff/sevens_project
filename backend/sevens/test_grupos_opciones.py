from unittest.mock import patch
from uuid import uuid4

from django.test import TestCase

from sevens.models import (
    VGCategoriaProducto, VGGrupoOpcionProducto, VGGrupoOpcionRacionPorTamano,
    VGMesa, VGPedido, VGProducto, VGRol, VGUsuario,
)


@patch('sevens.api_views._notify_cocina_event', return_value=None)
class OpcionesConfiguradasDelPedidoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        rol, _ = VGRol.objects.get_or_create(nombre_role='Mesero')
        cls.mesero = VGUsuario.objects.create_user(
            username='mesero_opciones', password='claveMesero123', cedula='97000041',
            email='mesero-opciones@sevens.test', id_role=rol,
        )
        platos = VGCategoriaProducto.objects.create(nombre='Promociones')
        cls.bebidas = VGCategoriaProducto.objects.create(nombre='Bebidas frías')
        cls.promo = VGProducto.objects.create(
            nombre='Promoción de pollo', categoria=platos, precio_venta=20, costo_estimado=10,
        )
        cls.mora = VGProducto.objects.create(nombre='Frappé de mora', categoria=cls.bebidas, precio_venta=3)
        cls.papelon = VGProducto.objects.create(nombre='Frappé de papelón', categoria=cls.bebidas, precio_venta=3)
        cls.sangria = VGProducto.objects.create(nombre='Frappé de sangría', categoria=cls.bebidas, precio_venta=5)
        cls.grupo = VGGrupoOpcionProducto.objects.create(
            producto=cls.promo, nombre='Frappé', categoria_opciones=cls.bebidas, maximo_selecciones=2,
        )
        cls.mesa, _ = VGMesa.objects.get_or_create(numero=41)

    def setUp(self):
        self.client.force_login(self.mesero)

    def configurar_tabla(self):
        VGGrupoOpcionRacionPorTamano.objects.bulk_create([
            VGGrupoOpcionRacionPorTamano(
                grupo=self.grupo, producto=bebida, tramo_peso_gramos=gramos, cantidad=1, unidad_porcion='u',
            )
            for bebida, gramos in [(self.mora, 1), (self.papelon, 1), (self.mora, 500)]
        ])

    def payload(self, *bebidas, cantidad=1):
        return {
            'tipo_pedido': 'local', 'mesa_id': self.mesa.id, 'cliente_nombre': 'Cliente',
            'items': [{
                'product_id': self.promo.id, 'cantidad': cantidad,
                'opciones': [{'grupo_id': self.grupo.id, 'producto_id': bebida.id} for bebida in bebidas],
            }],
        }

    def post(self, ruta, datos):
        return self.client.post(ruta, datos, content_type='application/json')

    def test_publica_la_lista_y_valida_las_altas_y_las_rondas(self, _notify):
        self.configurar_tabla()
        catalogo = self.client.get('/api/productos/').json()
        promo = next(producto for producto in catalogo if producto['id'] == self.promo.id)
        self.assertEqual(promo['grupos_opciones'][0]['productos_configurados_ids'], [self.mora.id, self.papelon.id])

        respuesta = self.post('/api/pedidos/', self.payload(self.sangria))
        self.assertEqual(respuesta.status_code, 400)
        self.assertIn('no está configurado', respuesta.json()['message'])
        respuesta = self.post('/api/pedidos/', self.payload(self.mora, self.mora))
        self.assertEqual(respuesta.status_code, 201, respuesta.json())
        pedido = VGPedido.objects.get(pk=respuesta.json()['pedido']['id'])

        ronda = {'solicitud_ronda': str(uuid4()), **self.payload(self.sangria)}
        respuesta = self.post(f'/api/pedidos/{pedido.id}/agregar-productos/', ronda)
        self.assertEqual(respuesta.status_code, 400)
        self.assertEqual(pedido.detalles.count(), 1)

    def test_tabla_vacia_ofrece_la_categoria_y_editar_conserva_la_eleccion_previa(self, _notify):
        respuesta = self.post('/api/pedidos/', self.payload(self.sangria))
        self.assertEqual(respuesta.status_code, 201, respuesta.json())
        pedido = VGPedido.objects.get(pk=respuesta.json()['pedido']['id'])
        # Al guardar el producto se reemplaza el grupo, pero el pedido guarda su nombre.
        self.grupo.delete()
        self.grupo = VGGrupoOpcionProducto.objects.create(
            producto=self.promo, nombre='Frappé', categoria_opciones=self.bebidas, maximo_selecciones=2,
        )
        self.configurar_tabla()
        ruta = f'/api/pedidos/{pedido.id}/actualizar/'
        respuesta = self.post(ruta, self.payload(self.sangria, cantidad=2))
        self.assertEqual(respuesta.status_code, 400)
        respuesta = self.post(ruta, {**self.payload(self.sangria), 'notas': 'Entregar con el pollo'})
        self.assertEqual(respuesta.status_code, 200, respuesta.json())
        self.assertEqual(pedido.detalles.get().opciones.get().producto_id, self.sangria.id)

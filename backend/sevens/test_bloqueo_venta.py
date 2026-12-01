from django.test import TestCase

from .models import VGCategoriaProducto, VGIngrediente, VGProducto, VGRecetaProducto, VGRol, VGUsuario


class BloqueoVentaTests(TestCase):
    def setUp(self):
        rol, _ = VGRol.objects.get_or_create(nombre_role='Mesero')
        usuario = VGUsuario.objects.create_user(username='mesero_costos', cedula='12112345', id_role=rol)
        self.client.force_login(usuario)
        self.producto = VGProducto.objects.create(
            nombre='Plato', precio_venta='10', disponible=True,
            categoria=VGCategoriaProducto.objects.create(nombre='Platos'),
        )

    def pedido(self):
        return self.client.post('/api/pedidos/', {
            'tipo_pedido': 'local', 'cliente_nombre': 'Cliente',
            'items': [{'product_id': self.producto.pk, 'cantidad': 1}],
        }, content_type='application/json')

    def bloqueado(self):
        productos = self.client.get('/api/productos/').json()
        return next(p['bloqueado_para_venta'] for p in productos if p['id'] == self.producto.pk)

    def test_se_habilita_en_cuanto_el_ingrediente_recibe_costo(self):
        ingrediente = VGIngrediente.objects.create(nombre='Harina', unidad_medida='g', costo_unitario=0)
        VGRecetaProducto.objects.create(producto=self.producto, ingrediente=ingrediente, cantidad_requerida=5)
        self.assertTrue(self.bloqueado())
        self.assertContains(self.pedido(), 'sin costo registrado', status_code=400)

        VGIngrediente.objects.filter(pk=ingrediente.pk).update(costo_unitario='0.10')
        self.assertFalse(self.bloqueado())
        self.assertEqual(self.pedido().status_code, 201)

    def test_el_costo_estimado_habilita_un_producto_sin_receta_si_tiene_precio(self):
        self.assertTrue(self.bloqueado())
        self.assertEqual(self.pedido().status_code, 400)

        VGProducto.objects.filter(pk=self.producto.pk).update(costo_estimado='3')
        self.assertFalse(self.bloqueado())
        self.assertEqual(self.pedido().status_code, 201)

        VGProducto.objects.filter(pk=self.producto.pk).update(precio_venta=0)
        self.assertTrue(self.bloqueado())
        self.assertContains(self.pedido(), 'precio de venta en cero', status_code=400)

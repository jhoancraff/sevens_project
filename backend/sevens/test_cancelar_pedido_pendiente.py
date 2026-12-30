from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from sevens.models import (
    VGCategoriaProducto, VGDetallePedido, VGMesa, VGPedido, VGProducto, VGRol, VGUsuario,
)


class CancelarPedidoPendienteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for index, (atributo, nombre) in enumerate((
            ('mesero', 'Mesero'), ('otro', 'Mesero'), ('admin', 'Administrador'),
            ('caja', 'Cajera'), ('contador', 'Contador'), ('cocina', 'Cocinero'),
        ), start=1):
            rol, _ = VGRol.objects.get_or_create(nombre_role=nombre)
            setattr(cls, atributo, VGUsuario.objects.create_user(
                username=f'cancelar_pendiente_{index}', cedula=str(99713000 + index),
                email=f'cancelar_pendiente_{index}@sevens.test', id_role=rol,
            ))
        cls.mesa = VGMesa.objects.create(numero=984)
        categoria = VGCategoriaProducto.objects.create(nombre='Cancelación sin comandar')
        cls.producto = VGProducto.objects.create(
            nombre='Plato sin comandar', categoria=categoria, precio_venta=10, costo_estimado=5,
        )

    def setUp(self):
        impresion = patch('sevens.api_views.imprimir_comandas_pedido')
        self.imprimir = impresion.start()
        self.addCleanup(impresion.stop)
        whatsapp = patch('sevens.api_views.send_whatsapp_new_order_alert')
        self.whatsapp = whatsapp.start()
        self.addCleanup(whatsapp.stop)

    def pedido(self, tipo='local', estado='pendiente', enviado=False):
        pedido = VGPedido.objects.create(
            usuario=self.mesero, tipo_pedido=tipo, mesa=self.mesa if tipo == 'local' else None,
            estado=estado, subtotal=10, total=10,
            fecha_inicio_preparacion=timezone.now() if enviado else None,
        )
        VGDetallePedido.objects.create(
            pedido=pedido, producto=self.producto, cantidad=1, precio_unitario=10, estado=estado,
        )
        return pedido

    def cancelar(self, pedido, usuario, solo_pendiente=True):
        self.client.force_login(usuario)
        return self.client.post(f'/api/pedidos/{pedido.pk}/estado/', {
            'estado': 'cancelado', 'solo_pendiente': solo_pendiente,
        }, content_type='application/json')

    def test_mesero_propietario_y_caja_admin_contador_pueden_anular_sin_imprimir(self):
        for usuario in (self.mesero, self.caja, self.admin, self.contador):
            for tipo in ('local', 'llevar', 'delivery'):
                with self.subTest(rol=usuario.username, tipo=tipo):
                    pedido = self.pedido(tipo)
                    respuesta = self.cancelar(pedido, usuario)
                    self.assertEqual(respuesta.status_code, 200, respuesta.content)
                    self.assertIsNone(respuesta.json()['impresion'])
                    pedido.refresh_from_db()
                    self.assertEqual(pedido.estado, 'cancelado')
                    self.assertEqual(pedido.actualizado_por_id, usuario.pk)
                    self.assertIsNone(pedido.fecha_inicio_preparacion)
                    self.assertEqual(pedido.detalles.count(), 1)
        self.imprimir.assert_not_called()
        self.whatsapp.assert_not_called()

    def test_otro_mesero_no_puede_anular_un_pedido_ajeno(self):
        for tipo, esperado in (('local', 403), ('llevar', 404), ('delivery', 404)):
            with self.subTest(tipo=tipo):
                pedido = self.pedido(tipo)
                respuesta = self.cancelar(pedido, self.otro)
                self.assertEqual(respuesta.status_code, esperado, respuesta.content)
                pedido.refresh_from_db()
                self.assertEqual(pedido.estado, 'pendiente')

    def test_cocina_no_puede_anular_un_pedido_ajeno_sin_comandar(self):
        pedido = self.pedido()
        self.assertEqual(self.cancelar(pedido, self.cocina).status_code, 403)

    def test_rechaza_si_ya_se_comando_o_cambio_de_estado(self):
        for estado in ('en_preparacion', 'listo', 'entregado', 'pagado', 'cancelado'):
            with self.subTest(estado=estado):
                pedido = self.pedido(estado=estado, enviado=True)
                respuesta = self.cancelar(pedido, self.caja)
                self.assertEqual(respuesta.status_code, 409, respuesta.content)
                pedido.refresh_from_db()
                self.assertEqual(pedido.estado, estado)
        pedido = self.pedido(enviado=True)
        self.assertEqual(self.cancelar(pedido, self.caja).status_code, 409)
        self.imprimir.assert_not_called()

    def test_anular_no_impide_la_cancelacion_existente_desde_caja(self):
        pedido = self.pedido(estado='en_preparacion', enviado=True)
        respuesta = self.cancelar(pedido, self.caja, solo_pendiente=False)
        self.assertEqual(respuesta.status_code, 200, respuesta.content)
        pedido.refresh_from_db()
        self.assertEqual(pedido.estado, 'cancelado')

    def test_pedido_anulado_desaparece_de_las_listas_abiertas(self):
        for tipo in ('local', 'llevar', 'delivery'):
            with self.subTest(tipo=tipo):
                pedido = self.pedido(tipo)
                ruta, clave = ('mesas-atendidas', 'mesas') if tipo == 'local' else ('delivery', 'pedidos_delivery')
                self.client.force_login(self.mesero)
                antes = self.client.get(f'/api/pedidos/{ruta}/').json()[clave]
                self.assertIn(pedido.pk, [p['id'] for g in antes for p in g['pedidos']])
                self.assertEqual(self.cancelar(pedido, self.mesero).status_code, 200)
                despues = self.client.get(f'/api/pedidos/{ruta}/').json()[clave]
                self.assertNotIn(pedido.pk, [p['id'] for g in despues for p in g['pedidos']])

    def test_no_se_puede_enviar_a_cocina_tras_anular(self):
        pedido = self.pedido()
        self.assertEqual(self.cancelar(pedido, self.mesero).status_code, 200)
        respuesta = self.client.post(f'/api/pedidos/{pedido.pk}/estado/', {
            'estado': 'en_preparacion',
        }, content_type='application/json')
        self.assertEqual(respuesta.status_code, 400)
        self.imprimir.assert_not_called()

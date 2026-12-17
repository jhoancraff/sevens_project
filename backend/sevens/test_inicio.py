from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from .models import (
    VGCategoriaProducto, VGDetallePedido, VGIngrediente, VGMesa, VGMetodoPago,
    VGNotaEntrega, VGPago, VGPedido, VGProducto, VGRol, VGUsuario,
)


class InicioTests(TestCase):
    url = '/api/admin/reportes/inicio/'

    def setUp(self):
        rol, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.usuario = VGUsuario.objects.create_user(
            username='inicio', password='ClavePrueba1', id_role=rol, cedula='97000512', email='inicio@sevens.test',
        )
        self.client.force_login(self.usuario)
        self.metodo = VGMetodoPago.objects.create(nombre='Pago de prueba')

    def test_acceso_y_periodo(self):
        self.assertEqual(self.client.get(self.url, {'periodo': 'otro'}).status_code, 400)
        self.usuario.id_role, _ = VGRol.objects.get_or_create(nombre_role='Mesero')
        self.usuario.save()
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_ventas_pagos_mesas_y_alertas(self):
        mesa = VGMesa.objects.create(numero=911)
        producto = VGProducto.objects.create(
            nombre='Yuca', categoria=VGCategoriaProducto.objects.create(nombre='Prueba inicio'), precio_venta=5,
        )
        nota = VGNotaEntrega.objects.create(metodo_pago=self.metodo, total=30)
        for _ in range(2):
            pedido = VGPedido.objects.create(usuario=self.usuario, estado='pagado', subtotal=15, total=15)
            nota.pedidos.add(pedido)
            VGDetallePedido.objects.create(pedido=pedido, producto=producto, cantidad=3, precio_unitario=5)
            VGPedido.objects.create(usuario=self.usuario, mesa=mesa, estado='pendiente', subtotal=5, total=5)
        VGPago.objects.create(nota_entrega=nota, monto=20, metodo_pago=self.metodo)
        VGPago.objects.create(nota_entrega=nota, monto=10, metodo_pago=self.metodo, estado='anulado')
        VGIngrediente.objects.create(nombre='Aceite', unidad_medida='ml', stock_minimo=10, stock_actual=0)
        datos = self.client.get(self.url).json()
        self.assertEqual(float(datos['actual']['ventas']), 30)
        self.assertEqual(datos['actual']['pedidos'], 2)
        self.assertEqual(datos['actual']['tickets'], 1)
        self.assertEqual(len(datos['actual']['serie']), 24)
        self.assertEqual(float(datos['pagos'][0]['monto']), 20)
        self.assertEqual(datos['mesas']['ocupadas'], 1)
        self.assertEqual(datos['productos'][0]['unidades'], 6)
        self.assertEqual(datos['alertas'][0]['nombre'], 'Aceite')

    def test_periodos(self):
        ayer = timezone.localtime() - timedelta(days=1)
        nota = VGNotaEntrega.objects.create(metodo_pago=self.metodo, total=25)
        VGNotaEntrega.objects.filter(pk=nota.pk).update(fecha_emision=ayer)
        datos = self.client.get(self.url).json()
        self.assertEqual(float(datos['actual']['ventas']), 0)
        self.assertEqual(float(datos['anterior']['ventas']), 25)
        semana = self.client.get(self.url, {'periodo': 'semana'}).json()
        self.assertEqual(len(semana['actual']['serie']), 7)
        self.assertEqual(float(semana['actual']['serie'][5]['ventas']), 25)

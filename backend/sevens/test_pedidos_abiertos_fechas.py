from datetime import datetime, time, timedelta, timezone as dt_timezone
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from sevens.models import (
    VGCategoriaProducto, VGDetallePedido, VGMesa, VGPedido, VGProducto, VGRol, VGUsuario,
)


class PedidosAbiertosFechasTests(TestCase):
    rutas = ('/api/pedidos/mesas-atendidas/', '/api/pedidos/delivery/')

    @classmethod
    def setUpTestData(cls):
        for index, rol in enumerate(('Administrador', 'Cajera', 'Contador', 'Mesero'), start=1):
            role, _ = VGRol.objects.get_or_create(nombre_role=rol)
            setattr(cls, rol.lower(), VGUsuario.objects.create_user(
                username=f'fechas_{index}', cedula=str(99712000 + index),
                email=f'fechas_{index}@sevens.test', id_role=role,
            ))
        cls.mesa = VGMesa.objects.create(numero=986)
        cls.destino = VGMesa.objects.create(numero=985)
        categoria = VGCategoriaProducto.objects.create(nombre='Pedidos históricos')
        cls.producto = VGProducto.objects.create(
            nombre='Plato histórico', categoria=categoria, precio_venta=10, costo_estimado=5,
        )

    def setUp(self):
        self.hoy = timezone.localdate()
        self.ayer = self.hoy - timedelta(days=1)
        self.automatismos = []
        for nombre in ('_avanzar_pedidos_en_preparacion_vencidos', '_avanzar_pedidos_listos_vencidos', '_cancelar_pedidos_vacios'):
            parche = patch('sevens.api_views.' + nombre)
            self.automatismos.append(parche.start())
            self.addCleanup(parche.stop)
        self.client.force_login(self.administrador)

    def pedido(self, fecha, tipo='local', estado='entregado', grupo=None, usuario=None, total='10.00'):
        pedido = VGPedido.objects.create(
            usuario=usuario or self.mesero, mesa=self.mesa if tipo == 'local' else None,
            tipo_pedido=tipo, estado=estado, subtotal=total, total=total, grupo_pedido=grupo,
        )
        VGDetallePedido.objects.create(pedido=pedido, producto=self.producto, cantidad=1, precio_unitario=total)
        creado = timezone.make_aware(datetime.combine(fecha, time(12)))
        VGPedido.objects.filter(pk=pedido.pk).update(fecha_creacion=creado)
        return pedido

    def rango(self, desde=None, hasta=None):
        return {'desde': (desde or self.ayer).isoformat(), 'hasta': (hasta or self.hoy).isoformat()}

    def test_roles_autorizados_consultan_solo_abiertos_separados_por_dia(self):
        antiguos = [self.pedido(self.ayer, tipo) for tipo in ('local', 'llevar', 'delivery')]
        actuales = [self.pedido(self.hoy, tipo) for tipo in ('local', 'llevar', 'delivery')]
        for tipo in ('local', 'llevar', 'delivery'):
            self.pedido(self.ayer, tipo, 'pagado')
            self.pedido(self.ayer, tipo, 'cancelado')
            self.pedido(self.ayer - timedelta(days=1), tipo)
        for usuario in (self.administrador, self.cajera, self.contador):
            self.client.force_login(usuario)
            for ruta, clave, esperados in (
                (self.rutas[0], 'mesas', [antiguos[0], actuales[0]]),
                (self.rutas[1], 'pedidos_delivery', antiguos[1:] + actuales[1:]),
            ):
                with self.subTest(rol=usuario.username, ruta=ruta):
                    respuesta = self.client.get(ruta, self.rango())
                    self.assertEqual(respuesta.status_code, 200, respuesta.content)
                    grupos = respuesta.json()[clave]
                    self.assertEqual({p['id'] for g in grupos for p in g['pedidos']}, {p.pk for p in esperados})
                    self.assertEqual({g['fecha'] for g in grupos}, {self.ayer.isoformat(), self.hoy.isoformat()})
                    self.assertTrue(all(g['total'] == '10.00' for g in grupos))

    def test_sin_rango_muestra_hoy_y_conserva_privacidad_del_mesero(self):
        for tipo in ('local', 'delivery'):
            self.pedido(self.ayer, tipo)
            propio = self.pedido(self.hoy, tipo)
            self.pedido(self.hoy, tipo, usuario=self.administrador)
            ruta, clave = (self.rutas[0], 'mesas') if tipo == 'local' else (self.rutas[1], 'pedidos_delivery')
            self.client.force_login(self.mesero)
            respuesta = self.client.get(ruta)
            self.assertEqual(respuesta.status_code, 200)
            self.assertEqual([p['id'] for g in respuesta.json()[clave] for p in g['pedidos']], [propio.pk])

    def test_mesero_no_puede_consultar_otras_fechas(self):
        self.client.force_login(self.mesero)
        for ruta in self.rutas:
            self.assertEqual(self.client.get(ruta, self.rango()).status_code, 403)
        for automatismo in self.automatismos:
            automatismo.assert_not_called()

    def test_rechaza_rangos_invalidos_antes_de_cambiar_estados(self):
        for ruta in self.rutas:
            for rango in (
                {'desde': self.ayer.isoformat()}, {'hasta': self.hoy.isoformat()},
                {'desde': 'no-es-fecha', 'hasta': self.hoy.isoformat()},
                self.rango(self.hoy, self.ayer), self.rango(self.hoy, self.hoy + timedelta(days=1)),
            ):
                with self.subTest(ruta=ruta, rango=rango):
                    self.assertEqual(self.client.get(ruta, rango).status_code, 400)
        for automatismo in self.automatismos:
            automatismo.assert_not_called()

    def test_consulta_historica_no_dispara_automatismos(self):
        for ruta in self.rutas:
            self.assertEqual(self.client.get(ruta, self.rango(self.ayer, self.ayer)).status_code, 200)
        for automatismo in self.automatismos:
            automatismo.assert_not_called()
        self.client.get(self.rutas[0])
        for automatismo in self.automatismos:
            automatismo.assert_called_once()

    def test_limites_del_rango_usan_fecha_de_caracas(self):
        for ruta, tipo, clave in ((self.rutas[0], 'local', 'mesas'), (self.rutas[1], 'delivery', 'pedidos_delivery')):
            incluido = self.pedido(self.ayer, tipo)
            excluido = self.pedido(self.hoy, tipo)
            medianoche_utc = datetime.combine(self.hoy, time(0), tzinfo=dt_timezone.utc)
            VGPedido.objects.filter(pk=incluido.pk).update(fecha_creacion=medianoche_utc + timedelta(hours=3, minutes=59))
            VGPedido.objects.filter(pk=excluido.pk).update(fecha_creacion=medianoche_utc + timedelta(hours=4))
            respuesta = self.client.get(ruta, self.rango(self.ayer, self.ayer))
            self.assertEqual([p['id'] for g in respuesta.json()[clave] for p in g['pedidos']], [incluido.pk])

    def test_delivery_con_rondas_en_dias_distintos_no_mezcla_totales(self):
        original = self.pedido(self.ayer, 'delivery')
        ronda = self.pedido(self.hoy, 'delivery', grupo=original, total='15.00')
        grupos = self.client.get(self.rutas[1], self.rango()).json()['pedidos_delivery']
        self.assertEqual(len(grupos), 2)
        self.assertEqual([g['grupo_id'] for g in grupos], [original.pk, original.pk])
        self.assertEqual([g['total'] for g in grupos], ['10.00', '15.00'])
        self.assertEqual([g['pedidos'][0]['id'] for g in grupos], [original.pk, ronda.pk])

    def test_mover_mesa_solo_afecta_la_fecha_seleccionada(self):
        anterior = self.pedido(self.ayer, usuario=self.administrador)
        actual = self.pedido(self.hoy, usuario=self.administrador)
        respuesta = self.client.post('/api/pedidos/mesas-atendidas/mover/', {
            'mesa_origen_id': self.mesa.pk, 'mesa_destino_id': self.destino.pk,
            'fecha': self.ayer.isoformat(),
        }, content_type='application/json')
        self.assertEqual(respuesta.status_code, 200, respuesta.content)
        anterior.refresh_from_db()
        actual.refresh_from_db()
        self.assertEqual(anterior.mesa_id, self.destino.pk)
        self.assertEqual(actual.mesa_id, self.mesa.pk)

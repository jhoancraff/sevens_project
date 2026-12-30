from decimal import Decimal
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from sevens.api_views import armar_margen_ganancia_detallado
from sevens.models import (
    VGCategoriaProducto, VGConfiguracionCosteo, VGDetallePedido, VGMetodoPago,
    VGNotaEntrega, VGPedido, VGProducto, VGRol, VGUsuario,
)
from sevens.pdf_reportes.margen_por_plato import armar_secciones_margen_por_plato


class MargenDescuentosTests(TestCase):
    def setUp(self):
        rol, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.usuario = VGUsuario.objects.create_superuser(
            username='margen_descuentos', password='test123', cedula='margen-dto', id_role=rol,
        )
        self.client.force_login(self.usuario)
        self.hoy = timezone.localdate()
        self.categoria = VGCategoriaProducto.objects.create(nombre='Platos descuentos')
        self.metodo = VGMetodoPago.objects.create(nombre='Efectivo descuento', moneda='USD', es_efectivo=True)
        config = VGConfiguracionCosteo.obtener_config()
        config.rendimiento_receta_pct = 0
        config.save()

    def pedido(self, precios, costo='4', descuento='0', servicios='0', delivery='0', impuesto='0', propina='0'):
        precios = [Decimal(p) for p in precios]
        subtotal = sum(precios, Decimal('0'))
        pedido = VGPedido.objects.create(
            usuario=self.usuario, estado='pagado', subtotal=subtotal, descuento=descuento,
            cargo_servicios=servicios, cargo_delivery=delivery, impuesto=impuesto, propina=propina,
            total=subtotal + Decimal(servicios) + Decimal(delivery) + Decimal(impuesto) + Decimal(propina) - Decimal(descuento),
        )
        for precio in precios:
            producto = VGProducto.objects.create(
                nombre=f'Plato {VGProducto.objects.count()}', categoria=self.categoria, precio_venta=precio,
            )
            VGDetallePedido.objects.create(
                pedido=pedido, producto=producto, cantidad=1, precio_unitario=precio,
                costo_unitario_venta=costo, margen_produccion_pct_venta=0,
            )
        return pedido

    def nota(self, pedidos, descuento='0', total=None, saldo='0', estado='pagada'):
        total = sum((p.total for p in pedidos), Decimal('0')) - Decimal(descuento) if total is None else Decimal(total)
        nota = VGNotaEntrega.objects.create(
            metodo_pago=self.metodo, estado=estado, total=total, saldo_pendiente=saldo,
            descuento_monto=descuento, tasa_cambio_referencia=100,
        )
        nota.pedidos.set(pedidos)
        return nota

    def reporte(self):
        return armar_margen_ganancia_detallado(self.hoy, self.hoy)

    def assert_concilia(self, datos):
        estado = self.client.get('/api/admin/reportes/estado-resultados/', {
            'desde': self.hoy.isoformat(), 'hasta': self.hoy.isoformat(),
        }).json()
        r = datos['resumen_ventas']
        self.assertEqual(r['ingreso_total'], estado['ventas_total'])
        self.assertEqual(datos['totales']['costo_con_margen_total'], estado['costo_ventas'])
        self.assertEqual(r['ganancia_monto'], estado['utilidad_bruta'])
        self.assertEqual(r['ganancia_pct'], estado['utilidad_bruta_pct'])
        self.assertEqual(sum((Decimal(r[c]) for c in (
            'productos_neto', 'servicios_total', 'delivery_total', 'impuestos_total',
            'propinas_total', 'ajustes_notas_total', 'redondeo_total',
        )), Decimal('0')), Decimal(r['ingreso_total']))

    def test_reparte_descuento_entre_platos_y_conserva_costo_y_cantidades(self):
        self.nota([self.pedido(['20', '30'])], descuento='10')
        datos = self.reporte()
        filas = sorted((s['filas'][0] for s in datos['secciones']), key=lambda f: Decimal(f['ingreso']))
        self.assertEqual([f['ingreso'] for f in filas], ['16.00', '24.00'])
        self.assertEqual([f['descuento'] for f in filas], ['4.00', '6.00'])
        self.assertEqual([f['costo'] for f in filas], ['4.00', '4.00'])
        self.assertEqual([s['total_unidades'] for s in datos['secciones']], ['1.00', '1.00'])
        self.assertEqual(datos['resumen_ventas']['descuentos_productos'], '10.00')
        self.assertEqual(datos['resumen_ventas']['ajustes_notas'], [])
        self.assert_concilia(datos)

    def test_abono_parcial_con_descuento_servicios_delivery_impuestos_y_propina(self):
        self.nota([self.pedido(['100'], costo='20', servicios='10', delivery='10', impuesto='5', propina='5')],
                  descuento='26', saldo='52', estado='abonada_parcial')
        datos = self.reporte()
        r = datos['resumen_ventas']
        self.assertEqual(r['productos_neto'], '40.00')
        self.assertEqual(r['servicios_total'], '4.00')
        self.assertEqual(r['delivery_total'], '4.00')
        self.assertEqual((r['impuestos_total'], r['propinas_total']), ('2.00', '2.00'))
        fila = datos['secciones'][0]['filas'][0]
        self.assertEqual((fila['ingreso_bruto'], fila['descuento'], fila['costo']), ('50.00', '10.00', '10.00'))
        self.assertEqual(fila['fraccion_cobrada'], '0.5000')
        self.assert_concilia(datos)

    def test_descuento_del_pedido_no_se_reparte_a_otros_pedidos(self):
        self.nota([self.pedido(['20'], descuento='10'), self.pedido(['30'])], descuento='4')
        datos = self.reporte()
        self.assertEqual(sorted(s['total_ingreso'] for s in datos['secciones']), ['27.00', '9.00'])
        self.assertEqual(datos['resumen_ventas']['ingreso_total'], '36.00')
        self.assert_concilia(datos)

    def test_diferencia_historica_es_ajuste_y_no_descuento_inventado(self):
        nota = self.nota([self.pedido(['25'])], total='20')
        datos = self.reporte()
        r = datos['resumen_ventas']
        self.assertEqual(datos['totales']['ingreso_total'], '25.00')
        self.assertEqual(r['descuentos_productos'], '0.00')
        self.assertEqual(r['ajustes_notas_total'], '-5.00')
        self.assertEqual(r['ajustes_notas'][0]['nota_entrega_id'], nota.pk)
        nota.refresh_from_db()
        self.assertEqual(nota.descuento_monto, 0)
        self.assert_concilia(datos)

    def test_redondeo_explica_el_centavo_al_sumar_componentes_visibles(self):
        self.nota([self.pedido(['4'], servicios='1', delivery='1')], saldo='5', estado='abonada_parcial')
        datos = self.reporte()
        r = datos['resumen_ventas']
        self.assertEqual((r['productos_neto'], r['servicios_total'], r['delivery_total']), ('0.67', '0.17', '0.17'))
        self.assertEqual(r['redondeo_total'], '-0.01')
        self.assertEqual(r['ajustes_notas'], [])
        self.assert_concilia(datos)

    def test_descuento_completo_da_ingreso_cero_con_costo_de_lo_entregado(self):
        self.nota([self.pedido(['20'])], descuento='20')
        datos = self.reporte()
        self.assertEqual(datos['totales']['ingreso_total'], '0.00')
        self.assertEqual(datos['totales']['costo_con_margen_total'], '4.00')
        self.assertEqual(datos['resumen_ventas']['descuentos_productos'], '20.00')
        self.assert_concilia(datos)

    def test_producto_por_peso_reparte_el_descuento_sobre_su_importe_real(self):
        pedido = self.pedido(['20'], costo='8')
        detalle = pedido.detalles.get()
        detalle.peso_gramos = Decimal('250')
        detalle.producto.venta_por_peso = True
        detalle.producto.save()
        detalle.save()
        pedido.subtotal = pedido.total = Decimal('5')
        pedido.save()
        self.nota([pedido], descuento='1')
        datos = self.reporte()
        self.assertEqual(datos['totales']['ingreso_total'], '4.00')
        self.assertEqual(datos['secciones'][0]['total_kg'], '0.25')
        self.assertEqual(datos['totales']['costo_con_margen_total'], '2.00')
        self.assert_concilia(datos)

    def test_solo_cargos_tambien_concilia_y_genera_pdf(self):
        self.nota([self.pedido([], servicios='3', delivery='4')])
        datos = self.reporte()
        self.assertEqual(datos['secciones'], [])
        self.assertEqual(datos['resumen_ventas']['ingreso_total'], '7.00')
        self.assert_concilia(datos)
        response = self.client.get('/api/admin/reportes/margen-por-plato-pdf/')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b'%PDF'))

    def test_pdf_general_lleva_conciliacion_y_filtrado_solo_el_plato_neto(self):
        self.nota([self.pedido(['20'], servicios='3', delivery='2')], descuento='5')
        datos = self.reporte()
        bloques = armar_secciones_margen_por_plato(datos['secciones'], datos['totales'], datos['resumen_ventas'])
        self.assertIn(['Servicios adicionales', '2,40'], bloques[0].filas)
        self.assertIn(['Delivery', '1,60'], bloques[0].filas)
        self.assertEqual(bloques[0].fila_total, ['Ventas totales', '20,00'])
        with mock.patch('sevens.reportes_pdf_views.generar_pdf_margen_por_plato', return_value=b'%PDF') as generar:
            self.client.get('/api/admin/reportes/margen-por-plato-pdf/')
            self.assertEqual(generar.call_args.kwargs['resumen_ventas'], datos['resumen_ventas'])
            self.client.get('/api/admin/reportes/margen-por-plato-pdf/', {'producto_id': datos['secciones'][0]['producto_id']})
            self.assertIsNone(generar.call_args.kwargs['resumen_ventas'])
            self.assertEqual(generar.call_args.args[1]['ingreso_total'], '16.00')

    def test_periodo_vacio_pendiente_o_anulado_no_suma_ingresos(self):
        self.nota([self.pedido(['20'], servicios='3')], estado='anulada')
        self.nota([self.pedido(['10'], delivery='2')], estado='pendiente_pago', saldo='12')
        datos = self.reporte()
        self.assertEqual(datos['resumen_ventas']['ingreso_total'], '0.00')
        self.assertEqual(datos['secciones'], [])
        self.assert_concilia(datos)

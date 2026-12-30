import json
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone
from unittest.mock import MagicMock, patch

from sevens.models import (
    VGAbonoCompra,
    VGAbonoGasto,
    VGAjusteInventario,
    VGCategoriaGasto,
    VGCategoriaProducto,
    VGCierreInventario,
    VGCliente,
    VGCompra,
    VGCompraBorrador,
    VGDetalleAjusteInventario,
    VGDetalleCompra,
    VGDetalleCompraBorrador,
    VGDetallePedido,
    VGDetallePedidoAdicional,
    VGDetallePedidoOpcion,
    VGFactura,
    VGGasto,
    VGGrupoOpcionProducto,
    VGGrupoOpcionRacionPorTamano,
    VGIngrediente,
    VGIngresoExtra,
    VGMetodoPago,
    VGMovimientoInventario,
    VGNotaEntrega,
    VGPago,
    VGPedido,
    VGPreparacion,
    VGProducto,
    VGRecetaPreparacion,
    VGRecetaProducto,
    VGRol,
    VGTasaCambio,
    VGTransferenciaCuenta,
    VGUsuario,
)
from sevens.api_views import _importar_ingredientes, _load_preparation_cost_map, _preview_ingrediente_row
from sevens.unit_rescale import rescale_legacy_units


class LoginViewTests(TestCase):
    def test_login_creates_session_for_valid_user(self):
        mesero_role, _ = VGRol.objects.get_or_create(nombre_role='Mesero')
        VGUsuario.objects.create_user(
            username='chef',
            password='restaurante123',
            cedula='12345678',
            email='chef@sevens.test',
            id_role=mesero_role,
        )

        response = self.client.post('/api/auth/login/', {
            'username': 'chef',
            'password': 'restaurante123',
        })

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['authenticated'])
        self.assertEqual(response.json()['user']['username'], 'chef')
        self.assertEqual(response.json()['user']['role'], 'Mesero')
        self.assertIn('_auth_user_id', self.client.session)

    def test_login_accepts_email_identifier(self):
        VGUsuario.objects.create_user(
            username='meseroemail',
            password='claveSegura789',
            cedula='12345670',
            email='mesero.email@sevens.test',
        )

        response = self.client.post('/api/auth/login/', {
            'username': 'mesero.email@sevens.test',
            'password': 'claveSegura789',
        })

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['authenticated'])
        self.assertEqual(response.json()['user']['username'], 'meseroemail')

    def test_login_accepts_case_insensitive_username(self):
        VGUsuario.objects.create_user(
            username='Jhoan',
            password='claveJhoan789',
            cedula='12345671',
            email='jhoan@sevens.test',
        )

        response = self.client.post('/api/auth/login/', {
            'username': 'jhoan',
            'password': 'claveJhoan789',
        })

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['authenticated'])
        self.assertEqual(response.json()['user']['username'], 'Jhoan')

    def test_session_status_returns_authenticated_user_after_login(self):
        VGUsuario.objects.create_user(
            username='mesero',
            password='claveSegura123',
            cedula='12345679',
            email='mesero@sevens.test',
        )

        self.client.post('/api/auth/login/', {
            'username': 'mesero',
            'password': 'claveSegura123',
        })

        response = self.client.get('/api/auth/status/')

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['authenticated'])
        self.assertEqual(response.json()['user']['username'], 'mesero')

    def test_logout_clears_session_and_status(self):
        VGUsuario.objects.create_user(
            username='admincocina',
            password='claveAdmin456',
            cedula='12345680',
            email='admin@sevens.test',
        )

        self.client.post('/api/auth/login/', {
            'username': 'admincocina',
            'password': 'claveAdmin456',
        })

        logout_response = self.client.post('/api/auth/logout/')
        status_response = self.client.get('/api/auth/status/')

        self.assertEqual(logout_response.status_code, 200)
        self.assertFalse(logout_response.json()['authenticated'])
        self.assertEqual(status_response.status_code, 200)
        self.assertFalse(status_response.json()['authenticated'])
        self.assertNotIn('_auth_user_id', self.client.session)


class AdminCatalogApiTests(TestCase):
    def setUp(self):
        self.admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.admin = VGUsuario.objects.create_superuser(
            username='admincatalogo',
            password='claveAdmin123',
            cedula='99999999',
            email='admincatalogo@sevens.test',
            id_role=self.admin_role,
        )
        self.client.force_login(self.admin)

    def test_admin_catalog_endpoint_persists_inventory_recipes_and_beverages(self):
        inventory_payload = {
            'tipo': 'inventario',
            'nombre': 'Tomate',
            'ingrediente_id': '',
            'cantidad': '5.5',
            'unidad': 'g',
            'proveedor': 'Proveedor Uno',
            'stock_minimo': '1.0',
            # El endpoint deriva costo_unitario de precio_total/cantidad (nunca
            # lee un costo_unitario recibido) -- 12.375 / 5.5 = 2.25.
            'precio_total': '12.375',
        }
        response = self.client.post(
            '/api/admin/catalogo/',
            data=json.dumps(inventory_payload),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 200)
        ingredient = VGIngrediente.objects.get(nombre='Tomate')
        self.assertEqual(ingredient.stock_actual, 5.5)
        self.assertEqual(ingredient.unidad_medida, 'g')
        self.assertEqual(ingredient.ultimo_proveedor, 'Proveedor Uno')
        self.assertEqual(ingredient.stock_minimo, Decimal('1.0'))
        self.assertEqual(ingredient.costo_unitario, Decimal('2.25'))
        compra = VGCompra.objects.get(proveedor_nombre='Proveedor Uno')
        detalle = VGDetalleCompra.objects.get(compra=compra, ingrediente=ingredient)
        movimiento = VGMovimientoInventario.objects.get(ingrediente=ingredient, id_referencia=compra.id)
        self.assertEqual(compra.estado, 'recibido')
        self.assertEqual(detalle.cantidad, Decimal('5.5'))
        self.assertEqual(movimiento.tipo_movimiento, 'entrada')

        recipe_payload = {
            'tipo': 'recetas',
            'nombre': 'Salsa roja',
            'rendimiento_cantidad': '1.0',
            'rendimiento_unidad': 'l',
            'componentes': [
                {'tipo': 'ingrediente', 'nombre': 'Tomate', 'cantidad': '0.800'},
                {'tipo': 'sub_preparacion', 'nombre': 'Base de tomate', 'cantidad': '0.200'},
            ],
        }
        response = self.client.post(
            '/api/admin/catalogo/',
            data=json.dumps(recipe_payload),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 200)
        preparation = VGPreparacion.objects.get(nombre='Salsa roja')
        self.assertEqual(preparation.rendimiento_cantidad, 1.0)
        self.assertEqual(preparation.componentes.count(), 2)
        self.assertTrue(VGRecetaPreparacion.objects.filter(preparacion=preparation, ingrediente=ingredient).exists())
        sub_preparation = VGPreparacion.objects.get(nombre='Base de tomate')
        self.assertTrue(VGRecetaPreparacion.objects.filter(preparacion=preparation, sub_preparacion=sub_preparation).exists())

        beverage_payload = {
            'tipo': 'bebidas',
            'nombre': 'Jugo de naranja',
            'categoria': 'Jugos',
            'precio': '3.80',
        }
        response = self.client.post(
            '/api/admin/catalogo/',
            data=json.dumps(beverage_payload),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 200)
        category = VGCategoriaProducto.objects.get(nombre='Jugos')
        beverage = VGProducto.objects.get(nombre='Jugo de naranja')
        self.assertEqual(beverage.categoria, category)
        self.assertEqual(beverage.precio_venta, Decimal('3.80'))

        response = self.client.get('/api/admin/catalogo/')
        payload = response.json()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(any(item['nombre'] == 'Tomate' for item in payload['inventory']))
        self.assertTrue(any(item['nombre'] == 'Salsa roja' for item in payload['recipes']))
        self.assertTrue(any(item['nombre'] == 'Jugo de naranja' for item in payload['beverages']))

    def test_subrecipe_cost_uses_price_fields_when_ingredient_cost_is_stale_zero(self):
        ingredient = VGIngrediente.objects.create(
            nombre='Queso con costo desincronizado', unidad_medida='g', costo_unitario='0',
            contenido_envase='1000', peso_real='800', precio_compra='400',
        )
        preparation = VGPreparacion.objects.create(
            nombre='Salsa con queso desincronizado', rendimiento_cantidad='1000', rendimiento_unidad='g',
        )
        VGRecetaPreparacion.objects.create(
            preparacion=preparation, ingrediente=ingredient, cantidad_requerida='200',
        )

        costs = _load_preparation_cost_map()[preparation.id]

        self.assertEqual(costs['costo_total'], Decimal('100.000000'))
        self.assertEqual(costs['costo_unitario'], Decimal('0.100000'))

        response = self.client.get('/api/admin/catalogo/')
        self.assertEqual(response.status_code, 200)
        inventory_item = next(item for item in response.json()['inventory'] if item['id'] == ingredient.id)
        self.assertEqual(Decimal(inventory_item['costo_unitario']), Decimal('0.500000'))

    def test_admin_catalog_endpoint_updates_existing_records(self):
        ingredient = VGIngrediente.objects.create(
            nombre='Cebolla',
            unidad_medida='g',
            stock_actual='2.00',
            stock_minimo='1.00',
            costo_unitario='0.50',
            ultimo_proveedor='Inicial',
        )
        preparation = VGPreparacion.objects.create(
            nombre='Salsa base',
            rendimiento_cantidad='1.000',
            rendimiento_unidad='ml',
        )
        category = VGCategoriaProducto.objects.create(nombre='Jugos')
        beverage = VGProducto.objects.create(
            nombre='Jugo de piña',
            categoria=category,
            precio_venta='2.50',
            disponible=True,
        )

        response = self.client.post(
            '/api/admin/catalogo/',
            data=json.dumps({
                'tipo': 'inventario',
                'id': ingredient.id,
                'ingrediente_id': ingredient.id,
                'nombre': 'Cebolla',
                'cantidad': '7.25',
                'unidad': 'g',
                'proveedor': 'Proveedor Editado',
                'stock_minimo': '1.50',
                # 6.525 / 7.25 = 0.90 (el endpoint deriva costo_unitario de precio_total/cantidad).
                'precio_total': '6.525',
            }),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        ingredient.refresh_from_db()
        self.assertEqual(ingredient.stock_actual, Decimal('9.25'))
        self.assertEqual(ingredient.ultimo_proveedor, 'Proveedor Editado')
        self.assertEqual(ingredient.stock_minimo, Decimal('1.50'))
        self.assertEqual(ingredient.costo_unitario, Decimal('0.90'))
        self.assertTrue(VGCompra.objects.filter(proveedor_nombre='Proveedor Editado').exists())
        self.assertTrue(VGMovimientoInventario.objects.filter(ingrediente=ingredient, tipo_movimiento='entrada').exists())

        response = self.client.post(
            '/api/admin/catalogo/',
            data=json.dumps({
                'tipo': 'recetas',
                'id': preparation.id,
                'nombre': 'Salsa base',
                'rendimiento_cantidad': '2.500',
                'rendimiento_unidad': 'l',
                'componentes': [],
            }),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        preparation.refresh_from_db()
        self.assertEqual(preparation.rendimiento_cantidad, Decimal('2.500'))

        response = self.client.post(
            '/api/admin/catalogo/',
            data=json.dumps({
                'tipo': 'bebidas',
                'id': beverage.id,
                'nombre': 'Jugo de piña',
                'categoria': 'Jugos',
                'precio': '4.20',
            }),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        beverage.refresh_from_db()
        self.assertEqual(beverage.precio_venta, Decimal('4.20'))

    def test_admin_catalog_endpoint_deletes_existing_records(self):
        ingredient = VGIngrediente.objects.create(
            nombre='Pimenton',
            unidad_medida='g',
            stock_actual='1.00',
            stock_minimo='1.00',
            costo_unitario='1.00',
        )
        preparation = VGPreparacion.objects.create(
            nombre='Salsa temporal',
            rendimiento_cantidad='1.000',
            rendimiento_unidad='ml',
        )
        category = VGCategoriaProducto.objects.create(nombre='Jugos')
        beverage = VGProducto.objects.create(
            nombre='Jugo de mango',
            categoria=category,
            precio_venta='2.50',
            disponible=True,
        )

        response = self.client.post(
            '/api/admin/catalogo/',
            data=json.dumps({'tipo': 'eliminar_inventario', 'id': ingredient.id}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(VGIngrediente.objects.filter(pk=ingredient.id).exists())

        response = self.client.post(
            '/api/admin/catalogo/',
            data=json.dumps({'tipo': 'eliminar_receta', 'id': preparation.id}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(VGPreparacion.objects.filter(pk=preparation.id).exists())

        response = self.client.post(
            '/api/admin/catalogo/',
            data=json.dumps({'tipo': 'eliminar_bebida', 'id': beverage.id}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(VGProducto.objects.filter(pk=beverage.id).exists())

    def test_crear_ingrediente_requiere_precio_compra(self):
        response = self.client.post(
            '/api/admin/catalogo/',
            data=json.dumps({
                'tipo': 'crear_ingrediente',
                'nombre': 'Aji dulce',
                'unidad': 'g',
                'contenido_envase': '500',
                'peso_real': '450',
                # precio_compra ausente a propósito.
            }),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(VGIngrediente.objects.filter(nombre='Aji dulce').exists())

    def test_crear_ingrediente_deriva_costo_unitario_de_precio_compra(self):
        response = self.client.post(
            '/api/admin/catalogo/',
            data=json.dumps({
                'tipo': 'crear_ingrediente',
                'nombre': 'Costillas',
                'unidad': 'g',
                'contenido_envase': '1000',
                'peso_real': '850',
                'precio_compra': '4250',
                # Un costo_unitario mandado por el cliente se debe ignorar por completo.
                'costo_unitario': '999',
            }),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 201)
        ingredient = VGIngrediente.objects.get(nombre='Costillas')
        self.assertEqual(ingredient.precio_compra, Decimal('4250.00'))
        self.assertEqual(ingredient.costo_unitario, Decimal('5.000000'))

    def test_actualizar_ingrediente_recalcula_al_completar_triple(self):
        ingredient = VGIngrediente.objects.create(
            nombre='Queso amarillo',
            unidad_medida='g',
            stock_actual='0',
            costo_unitario='0.30',
        )
        response = self.client.post(
            '/api/admin/catalogo/',
            data=json.dumps({
                'tipo': 'actualizar_ingrediente',
                'id': ingredient.id,
                'nombre': 'Queso amarillo',
                'unidad': 'g',
                'contenido_envase': '2000',
                'peso_real': '2000',
                'precio_compra': '900',
                # También se ignora al completar el trío.
                'costo_unitario': '0.10',
            }),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        ingredient.refresh_from_db()
        self.assertEqual(ingredient.costo_unitario, Decimal('0.450000'))

    def test_actualizar_ingrediente_legacy_sin_precio_compra_respeta_costo_manual(self):
        """
        Regresión: el frontend real siempre manda contenido_envase/peso_real (con su
        valor guardado) pero puede mandar precio_compra vacío si el ingrediente es de
        antes de este campo. Editar otro dato (ej. proveedor) sin tocar precio de compra
        NO debe bloquear el guardado ni recalcular el costo.
        """
        ingredient = VGIngrediente.objects.create(
            nombre='Yuca',
            unidad_medida='g',
            stock_actual='0',
            costo_unitario='0.02',
            contenido_envase='1000',
            peso_real='1000',
        )
        response = self.client.post(
            '/api/admin/catalogo/',
            data=json.dumps({
                'tipo': 'actualizar_ingrediente',
                'id': ingredient.id,
                'nombre': 'Yuca',
                'unidad': 'g',
                'proveedor': 'Agromercado Andino',
                'contenido_envase': '1000',
                'peso_real': '1000',
                'precio_compra': None,
                'costo_unitario': '0.02',
            }),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        ingredient.refresh_from_db()
        self.assertEqual(ingredient.ultimo_proveedor, 'Agromercado Andino')
        self.assertEqual(ingredient.costo_unitario, Decimal('0.02'))
        self.assertIsNone(ingredient.precio_compra)

    def test_actualizar_ingrediente_envase_peso_parcial_rechazada(self):
        ingredient = VGIngrediente.objects.create(
            nombre='Pimienta blanca', unidad_medida='g', stock_actual='0', costo_unitario='0.05',
        )
        response = self.client.post(
            '/api/admin/catalogo/',
            data=json.dumps({
                'tipo': 'actualizar_ingrediente',
                'id': ingredient.id,
                'nombre': 'Pimienta blanca',
                'unidad': 'g',
                'contenido_envase': '500',
                # peso_real ausente: sigue siendo un par obligatorio, sin cambios.
            }),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)
        ingredient.refresh_from_db()
        self.assertIsNone(ingredient.contenido_envase)

    def _editar_ingrediente(self, ingredient, **extra):
        cuerpo = {'tipo': 'actualizar_ingrediente', 'id': ingredient.id, 'nombre': ingredient.nombre, 'unidad': 'g', **extra}
        return self.client.post('/api/admin/catalogo/', data=json.dumps(cuerpo), content_type='application/json')

    def test_editar_un_ingrediente_no_permite_cambiar_el_stock(self):
        ingredient = VGIngrediente.objects.create(nombre='Carbon stock', unidad_medida='g', stock_actual='2000', costo_unitario='0.01')

        response = self._editar_ingrediente(ingredient, stock_actual='5000')
        self.assertEqual(response.status_code, 400)
        self.assertIn('Ajuste de inventario', response.json()['message'])
        ingredient.refresh_from_db()
        self.assertEqual(ingredient.stock_actual, Decimal('2000'))

        # otros campos siguen editandose, y mandar el mismo stock que ya hay no es un cambio
        response = self._editar_ingrediente(ingredient, stock_actual='2000', stock_minimo='300')
        self.assertEqual(response.status_code, 200, response.content)
        ingredient.refresh_from_db()
        self.assertEqual((ingredient.stock_actual, ingredient.stock_minimo), (Decimal('2000'), Decimal('300')))

    def test_guardar_la_edicion_no_pisa_el_stock_que_cambio_mientras_tanto(self):
        ingredient = VGIngrediente.objects.create(nombre='Pollo stock', unidad_medida='g', stock_actual='2000', costo_unitario='0.01')
        # una venta o un ajuste baja el stock mientras la pantalla de edicion estaba abierta
        VGIngrediente.objects.filter(pk=ingredient.pk).update(stock_actual=Decimal('1500'))

        response = self._editar_ingrediente(ingredient, stock_minimo='100')    # la pantalla ya no manda el stock
        self.assertEqual(response.status_code, 200, response.content)
        ingredient.refresh_from_db()
        self.assertEqual(ingredient.stock_actual, Decimal('1500'))

    def test_ingreso_administrativo_no_desincroniza_costo_unitario_existente(self):
        """
        Ver _costo_unitario_por_compra vs. la división simple: reponer stock desde
        "Ingreso administrativo" (tipo='inventario') sobre un ingrediente que ya tiene su
        trío completo debe respetar la merma, no pisarlo con precio_total/cantidad.
        """
        ingredient = VGIngrediente.objects.create(
            nombre='Punta trasera QA',
            unidad_medida='g',
            stock_actual='0',
            costo_unitario='5.00',
            contenido_envase='1000',
            peso_real='850',
            precio_compra='4250',
        )
        response = self.client.post(
            '/api/admin/catalogo/',
            data=json.dumps({
                'tipo': 'inventario',
                'ingrediente_id': ingredient.id,
                'nombre': 'Punta trasera QA',
                'cantidad': '2000',
                'unidad': 'g',
                'precio_total': '8500',
            }),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        ingredient.refresh_from_db()
        # Naive: 8500/2000 = 4.25. Ajustado por merma (850/1000): 8500/(2000*0.85) = 5.00.
        self.assertEqual(ingredient.costo_unitario, Decimal('5.000000'))


class ImportarIngredientesExcelTests(TestCase):
    def setUp(self):
        self.admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.admin = VGUsuario.objects.create_superuser(
            username='adminimportexcel',
            password='claveAdmin123',
            cedula='99999998',
            email='adminimportexcel@sevens.test',
            id_role=self.admin_role,
        )

    def test_preview_ingrediente_nuevo_sin_trio_es_error(self):
        row = {
            'fila': 2, 'nombre': 'Chorizo', 'unidad': 'g', 'cantidad': '5000',
            'precio_total': '', 'contenido_envase': '', 'peso_real': '', 'precio_compra': '',
        }
        resultado = _preview_ingrediente_row(row)
        self.assertEqual(resultado['accion'], 'error')

    def test_importar_ingrediente_nuevo_sin_trio_no_crea_nada(self):
        resumen = _importar_ingredientes(
            [{'nombre': 'Chorizo', 'unidad': 'g', 'cantidad': '5000'}],
            self.admin,
        )
        self.assertEqual(resumen['creados'], 0)
        self.assertEqual(len(resumen['errores']), 1)
        self.assertFalse(VGIngrediente.objects.filter(nombre='Chorizo').exists())

    def test_importar_ingrediente_nuevo_con_total_crea_y_deriva_costo(self):
        # 5000 g por $22.500 en envases de 1000 g -> 5 envases -> precio de compra $4.500 por envase.
        resumen = _importar_ingredientes(
            [{
                'nombre': 'Chorizo', 'unidad': 'g', 'cantidad': '5000', 'precio_total': '22500',
                'contenido_envase': '1000', 'peso_real': '1000',
            }],
            self.admin,
        )
        self.assertEqual(resumen['creados'], 1)
        self.assertEqual(resumen['errores'], [])
        ingredient = VGIngrediente.objects.get(nombre='Chorizo')
        self.assertEqual(ingredient.stock_actual, Decimal('5000'))
        self.assertEqual(ingredient.precio_compra, Decimal('4500.00'))
        self.assertEqual(ingredient.costo_unitario, Decimal('4.500000'))

    def test_precio_de_compra_se_calcula_con_total_peso_neto_y_cantidad(self):
        # 5000 g por $25 en envases de 1000 g (aprovechables 900 g): 5 envases -> $5 el envase.
        resumen = _importar_ingredientes(
            [{
                'nombre': 'Harina', 'unidad': 'g', 'cantidad': '5000', 'precio_total': '25',
                'contenido_envase': '1000', 'peso_real': '900',
            }],
            self.admin,
        )
        self.assertEqual(resumen['errores'], [])
        ingredient = VGIngrediente.objects.get(nombre='Harina')
        self.assertEqual(ingredient.contenido_envase, Decimal('1000'))
        self.assertEqual(ingredient.peso_real, Decimal('900'))
        self.assertEqual(ingredient.precio_compra, Decimal('5.00'))
        # Costo por gramo aprovechable = 5 / 900 (la convencion del Excel: descuenta la merma).
        self.assertEqual(ingredient.costo_unitario, Decimal('0.005556'))
        # La linea de la factura queda con lo que se pago de verdad por gramo comprado: 25 / 5000.
        detalle = VGDetalleCompra.objects.get(ingrediente=ingredient)
        self.assertEqual(detalle.costo_unitario, Decimal('0.005000'))

    def test_precio_de_compra_de_un_ingrediente_por_unidad_es_el_precio_de_una_unidad(self):
        # 24 latas por $26: cada lata $1.083333; el precio de compra guarda $1.08 (2 decimales) pero el costo es exacto.
        resumen = _importar_ingredientes(
            [{
                'nombre': 'Lata de refresco', 'unidad': 'unidad', 'cantidad': '24', 'precio_total': '26',
                'contenido_envase': '355', 'peso_real': '355',
            }],
            self.admin,
        )
        self.assertEqual(resumen['errores'], [])
        ingredient = VGIngrediente.objects.get(nombre='Lata de refresco')
        self.assertEqual(ingredient.precio_compra, Decimal('1.08'))
        self.assertEqual(ingredient.costo_unitario, Decimal('1.083333'))
        self.assertEqual(VGDetalleCompra.objects.get(ingrediente=ingredient).costo_unitario, Decimal('1.083333'))

    def test_existente_con_pesos_guardados_solo_necesita_cantidad_y_total(self):
        ingredient = VGIngrediente.objects.create(
            nombre='Papeleta', unidad_medida='g', stock_actual='100', costo_unitario='0.008889',
            contenido_envase='1000', peso_real='900', precio_compra='8.00',
        )
        resumen = _importar_ingredientes(
            [{'nombre': 'Papeleta', 'unidad': 'g', 'cantidad': '2000', 'precio_total': '20'}],
            self.admin,
        )
        self.assertEqual(resumen['errores'], [])
        self.assertEqual(resumen['actualizados'], 1)
        ingredient.refresh_from_db()
        self.assertEqual(ingredient.stock_actual, Decimal('2100'))
        self.assertEqual(ingredient.contenido_envase, Decimal('1000'))
        self.assertEqual(ingredient.peso_real, Decimal('900'))
        # 2000 g por $20 -> 2 envases de 1000 g -> $10 el envase (el de antes era $8: sube el costo de reportes).
        self.assertEqual(ingredient.precio_compra, Decimal('10.00'))
        self.assertEqual(ingredient.costo_unitario, Decimal('0.011111'))

    def test_existente_sin_pesos_y_solo_total_costea_con_total_entre_cantidad(self):
        ingredient = VGIngrediente.objects.create(
            nombre='Sal', unidad_medida='g', stock_actual='0', costo_unitario='0.001',
        )
        resumen = _importar_ingredientes(
            [{'nombre': 'Sal', 'unidad': 'g', 'cantidad': '1000', 'precio_total': '2'}],
            self.admin,
        )
        self.assertEqual(resumen['errores'], [])
        ingredient.refresh_from_db()
        self.assertEqual(ingredient.costo_unitario, Decimal('0.002000'))
        self.assertIsNone(ingredient.precio_compra)

    def test_pesos_sin_precio_total_da_error_y_no_toca_nada(self):
        ingredient = VGIngrediente.objects.create(
            nombre='Cilantro', unidad_medida='g', stock_actual='500', costo_unitario='0.02',
        )
        resumen = _importar_ingredientes(
            [{'nombre': 'Cilantro', 'unidad': 'g', 'cantidad': '1000', 'contenido_envase': '1000', 'peso_real': '900'}],
            self.admin,
        )
        self.assertEqual(resumen['actualizados'], 0)
        self.assertEqual(len(resumen['errores']), 1)
        self.assertIn('precio total', resumen['errores'][0])
        ingredient.refresh_from_db()
        self.assertEqual(ingredient.stock_actual, Decimal('500'))
        self.assertIsNone(ingredient.peso_real)

    def test_el_precio_de_compra_que_llegue_en_el_item_se_ignora(self):
        _importar_ingredientes(
            [{
                'nombre': 'Aceite', 'unidad': 'ml', 'cantidad': '4000', 'precio_total': '12',
                'contenido_envase': '1000', 'peso_real': '1000', 'precio_compra': '9999',
            }],
            self.admin,
        )
        self.assertEqual(VGIngrediente.objects.get(nombre='Aceite').precio_compra, Decimal('3.00'))

    def test_sin_cantidad_no_se_calcula_ni_se_toca_el_costeo(self):
        ingredient = VGIngrediente.objects.create(
            nombre='Orégano', unidad_medida='g', stock_actual='500', costo_unitario='0.02',
            contenido_envase='500', peso_real='450', precio_compra='5.00',
        )
        resumen = _importar_ingredientes(
            [{
                'nombre': 'Orégano', 'unidad': 'g', 'cantidad': '', 'precio_total': '20',
                'contenido_envase': '1000', 'peso_real': '900',
            }],
            self.admin,
        )
        self.assertEqual(resumen['actualizados'], 0)
        self.assertEqual(resumen['ignorados'], 1)
        ingredient.refresh_from_db()
        self.assertEqual(ingredient.precio_compra, Decimal('5.00'))
        self.assertEqual(ingredient.contenido_envase, Decimal('500'))

    def test_preview_calcula_el_precio_de_compra_con_los_pesos_de_la_fila(self):
        resultado = _preview_ingrediente_row({
            'fila': 2, 'nombre': 'Harina', 'unidad': 'g', 'cantidad': '5000', 'precio_total': '25',
            'contenido_envase': '1000', 'peso_real': '900',
        })
        self.assertEqual(resultado['accion'], 'nuevo')
        self.assertEqual(resultado['precio_compra'], '5.00')

    def test_preview_calcula_el_precio_de_compra_con_los_pesos_guardados_del_ingrediente(self):
        VGIngrediente.objects.create(
            nombre='Papeleta', unidad_medida='g', stock_actual='100', costo_unitario='0.008889',
            contenido_envase='1000', peso_real='900', precio_compra='8.00',
        )
        resultado = _preview_ingrediente_row({
            'fila': 2, 'nombre': 'Papeleta', 'unidad': 'g', 'cantidad': '2000', 'precio_total': '20',
            'contenido_envase': '', 'peso_real': '',
        })
        self.assertEqual(resultado['accion'], 'actualizar')
        self.assertEqual(resultado['precio_compra'], '10.00')
        self.assertEqual(resultado['contenido_envase'], '1000.00')
        self.assertEqual(resultado['precio_compra_actual'], '8.00')

    def test_la_plantilla_trae_precio_total_y_no_precio_de_compra(self):
        from pathlib import Path
        from sevens.ingredientes_excel import parse_ingredientes_workbook
        ruta = Path(__file__).resolve().parent.parent.parent / 'frontend' / 'public' / 'plantilla_ingredientes.xlsx'
        with open(ruta, 'rb') as archivo:
            filas = parse_ingredientes_workbook(archivo)
        self.assertEqual(len(filas), 1)
        fila = filas[0]
        self.assertNotIn('precio_compra', fila)
        self.assertEqual((fila['cantidad'], fila['precio_total'], fila['contenido_envase'], fila['peso_real']), ('20000', '170', '1000', '900'))
        # El ejemplo de la plantilla da $8,50 por envase de 1000 g: 20 envases por $170.
        resultado = _preview_ingrediente_row({**fila, 'nombre': 'Tomate nuevo'})
        self.assertEqual(resultado['accion'], 'nuevo')
        self.assertEqual(resultado['precio_compra'], '8.50')

    def _papeleta(self):
        # Costo efectivo de hoy: 8 / 900 = 0.008889 por gramo aprovechable.
        return VGIngrediente.objects.create(
            nombre='Papeleta', unidad_medida='g', stock_actual='100', costo_unitario='0.008889',
            contenido_envase='1000', peso_real='900', precio_compra='8.00',
        )

    def _fila_papeleta(self, precio_total):
        return {
            'fila': 2, 'nombre': 'Papeleta', 'unidad': 'g', 'cantidad': '2000', 'precio_total': precio_total,
            'contenido_envase': '', 'peso_real': '',
        }

    def test_preview_muestra_el_costo_nuevo_y_la_variacion_sin_pasar_el_umbral(self):
        from sevens.models import VGConfiguracionCosteo
        config = VGConfiguracionCosteo.obtener_config()
        config.alerta_variacion_costo_pct = Decimal('30')
        config.save()
        self._papeleta()
        # 2000 g por $20 -> envase $10 -> 10 / 900 = 0.011111: sube 25%, por debajo del 30%.
        resultado = _preview_ingrediente_row(self._fila_papeleta('20'))
        self.assertEqual(resultado['costo_actual'], '0.008889')
        self.assertEqual(resultado['costo_nuevo'], '0.011111')
        self.assertEqual(resultado['variacion_pct'], '25.00')
        self.assertFalse(resultado['alerta_variacion'])

    def test_preview_marca_la_alerta_cuando_el_costo_sube_mas_que_el_umbral_configurado(self):
        from sevens.models import VGConfiguracionCosteo
        config = VGConfiguracionCosteo.obtener_config()
        config.alerta_variacion_costo_pct = Decimal('30')
        config.save()
        self._papeleta()
        # 2000 g por $30 -> envase $15 -> 15 / 900 = 0.016667: sube 87.5%.
        resultado = _preview_ingrediente_row(self._fila_papeleta('30'))
        self.assertEqual(resultado['costo_nuevo'], '0.016667')
        self.assertEqual(resultado['variacion_pct'], '87.50')
        self.assertTrue(resultado['alerta_variacion'])
        # Con el umbral en 100% esa misma subida ya no es alerta.
        self.assertFalse(_preview_ingrediente_row(self._fila_papeleta('30'), umbral=Decimal('100'))['alerta_variacion'])

    def test_preview_tambien_marca_una_baja_fuerte_del_costo(self):
        self._papeleta()
        # 2000 g por $8 -> envase $4 -> 4 / 900 = 0.004444: baja 50% (el costo se compara ya redondeado a 6 decimales,
        # igual que lo guarda y lo mide la alerta de precio: 0.004444 contra 0.008889).
        resultado = _preview_ingrediente_row(self._fila_papeleta('8'), umbral=Decimal('30'))
        self.assertEqual(resultado['variacion_pct'], '-50.01')
        self.assertTrue(resultado['alerta_variacion'])

    def test_preview_de_ingrediente_nuevo_muestra_el_costo_pero_no_hay_con_que_compararlo(self):
        resultado = _preview_ingrediente_row({
            'fila': 2, 'nombre': 'Harina', 'unidad': 'g', 'cantidad': '5000', 'precio_total': '25',
            'contenido_envase': '1000', 'peso_real': '900',
        }, umbral=Decimal('30'))
        self.assertEqual(resultado['costo_nuevo'], '0.005556')
        self.assertIsNone(resultado['costo_actual'])
        self.assertIsNone(resultado['variacion_pct'])
        self.assertFalse(resultado['alerta_variacion'])

    def test_preview_sin_precio_total_no_cambia_el_costo(self):
        self._papeleta()
        resultado = _preview_ingrediente_row(self._fila_papeleta(''), umbral=Decimal('30'))
        self.assertIsNone(resultado['costo_nuevo'])
        self.assertIsNone(resultado['variacion_pct'])
        self.assertFalse(resultado['alerta_variacion'])

    def test_preview_sin_pesos_guardados_costea_con_total_entre_cantidad(self):
        VGIngrediente.objects.create(nombre='Sal', unidad_medida='g', stock_actual='0', costo_unitario='0.001')
        resultado = _preview_ingrediente_row({
            'fila': 2, 'nombre': 'Sal', 'unidad': 'g', 'cantidad': '1000', 'precio_total': '2',
            'contenido_envase': '', 'peso_real': '',
        }, umbral=Decimal('30'))
        self.assertEqual(resultado['costo_nuevo'], '0.002000')
        self.assertEqual(resultado['variacion_pct'], '100.00')
        self.assertTrue(resultado['alerta_variacion'])

    def test_la_vista_de_preview_devuelve_el_umbral_configurado(self):
        import io
        from django.core.files.uploadedfile import SimpleUploadedFile
        from pathlib import Path
        from sevens.models import VGConfiguracionCosteo
        config = VGConfiguracionCosteo.obtener_config()
        config.alerta_variacion_costo_pct = Decimal('25')
        config.save()
        ruta = Path(__file__).resolve().parent.parent.parent / 'frontend' / 'public' / 'plantilla_ingredientes.xlsx'
        self.client.force_login(self.admin)
        respuesta = self.client.post(
            '/api/admin/catalogo/importar/',
            {'action': 'preview', 'archivo': SimpleUploadedFile('plantilla.xlsx', ruta.read_bytes())},
            HTTP_HOST='localhost',
        )
        self.assertEqual(respuesta.status_code, 200)
        datos = respuesta.json()
        self.assertEqual(Decimal(datos['umbral_alerta_pct']), Decimal('25'))
        self.assertEqual(datos['filas'][0]['costo_nuevo'], '0.009444')

    def test_importar_ingrediente_existente_trio_parcial_da_error(self):
        ingredient = VGIngrediente.objects.create(
            nombre='Cilantro', unidad_medida='g', stock_actual='500', costo_unitario='0.02',
        )
        resumen = _importar_ingredientes(
            [{'nombre': 'Cilantro', 'unidad': 'g', 'cantidad': '', 'peso_real': '900'}],
            self.admin,
        )
        self.assertEqual(resumen['actualizados'], 0)
        self.assertEqual(len(resumen['errores']), 1)
        ingredient.refresh_from_db()
        self.assertIsNone(ingredient.peso_real)
        self.assertEqual(ingredient.stock_actual, Decimal('500'))

    def test_importar_ingrediente_existente_suma_cantidad_al_stock(self):
        # -5 + 10 = 5, no 10: "cantidad" es lo que la carga suma, nunca el valor final.
        ingredient = VGIngrediente.objects.create(
            nombre='Cerveza', unidad_medida='unidad', stock_actual='-5', costo_unitario='1.00',
        )
        resumen = _importar_ingredientes(
            [{'nombre': 'Cerveza', 'unidad': 'unidad', 'cantidad': '10'}],
            self.admin,
        )
        self.assertEqual(resumen['errores'], [])
        self.assertEqual(resumen['actualizados'], 1)
        ingredient.refresh_from_db()
        self.assertEqual(ingredient.stock_actual, Decimal('5'))
        movimiento = VGMovimientoInventario.objects.filter(ingrediente=ingredient).latest('fecha_movimiento')
        self.assertEqual(movimiento.cantidad, Decimal('10'))
        self.assertEqual(movimiento.tipo_movimiento, 'entrada')

    def test_importar_ingrediente_existente_cantidad_negativa_resta_del_stock(self):
        ingredient = VGIngrediente.objects.create(
            nombre='Ron', unidad_medida='unidad', stock_actual='10', costo_unitario='1.00',
        )
        resumen = _importar_ingredientes(
            [{'nombre': 'Ron', 'unidad': 'unidad', 'cantidad': '-3'}],
            self.admin,
        )
        self.assertEqual(resumen['errores'], [])
        self.assertEqual(resumen['actualizados'], 1)
        ingredient.refresh_from_db()
        self.assertEqual(ingredient.stock_actual, Decimal('7'))
        movimiento = VGMovimientoInventario.objects.filter(ingrediente=ingredient).latest('fecha_movimiento')
        self.assertEqual(movimiento.cantidad, Decimal('-3'))
        self.assertEqual(movimiento.tipo_movimiento, 'ajuste')


class AdminUsersApiTests(TestCase):
    def setUp(self):
        self.admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.mesero_role, _ = VGRol.objects.get_or_create(nombre_role='Mesero')
        self.analista_role, _ = VGRol.objects.get_or_create(nombre_role='Analista')
        self.admin_user = VGUsuario.objects.create_user(
            username='adminusuarios',
            password='claveAdmin999',
            cedula='90000001',
            email='adminusuarios@sevens.test',
            id_role=self.admin_role,
            is_staff=True,
        )
        self.target_user = VGUsuario.objects.create_user(
            username='meseroexistente',
            password='claveMesero111',
            cedula='90000002',
            email='mesero@sevens.test',
            id_role=self.mesero_role,
        )

    def test_admin_users_endpoint_requires_admin_role(self):
        outsider = VGUsuario.objects.create_user(
            username='sinpermiso',
            password='claveSinPermiso1',
            cedula='90000003',
            email='sinpermiso@sevens.test',
            id_role=self.mesero_role,
        )
        self.client.force_login(outsider)

        response = self.client.get('/api/admin/usuarios/')

        self.assertEqual(response.status_code, 401)

    def test_admin_users_endpoint_lists_roles_and_users(self):
        self.client.force_login(self.admin_user)

        response = self.client.get('/api/admin/usuarios/')
        payload = response.json()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(any(role['nombre_role'] == 'Administrador' for role in payload['roles']))
        self.assertTrue(any(user['username'] == 'meseroexistente' for user in payload['users']))

    def test_contador_can_create_user_through_admin_users_endpoint(self):
        contador_role, _ = VGRol.objects.get_or_create(nombre_role='Contador')
        contador = VGUsuario.objects.create_user(
            username='contadorusuarios',
            password='claveContador999',
            cedula='90000005',
            id_role=contador_role,
        )

        login_response = self.client.post(
            '/api/auth/login/',
            data=json.dumps({'username': contador.username, 'password': 'claveContador999'}),
            content_type='application/json',
        )
        self.assertEqual(login_response.status_code, 200, login_response.json())
        self.assertTrue(login_response.json()['user']['is_admin'])

        response = self.client.post(
            '/api/admin/usuarios/',
            data=json.dumps({
                'action': 'create',
                'username': 'creadoporcontador',
                'password': 'ClaveNueva123',
                'cedula': '90000006',
                'role_id': self.mesero_role.id,
            }),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 201, response.json())
        created_user = VGUsuario.objects.get(username='creadoporcontador')
        self.assertTrue(created_user.check_password('ClaveNueva123'))
        self.assertEqual(created_user.id_role, self.mesero_role)

    def test_admin_users_endpoint_creates_updates_and_deletes_user(self):
        self.client.force_login(self.admin_user)

        create_response = self.client.post(
            '/api/admin/usuarios/',
            data=json.dumps({
                'action': 'create',
                'username': 'nuevoanalista',
                'password': 'ClaveNueva123',
                'first_name': 'Ana',
                'last_name': 'Lista',
                'email': 'ana@sevens.test',
                'cedula': '90000004',
                'telefono': '04120000000',
                'fecha_nacimiento': '1995-01-10',
                'role_id': self.analista_role.id,
                'is_active': True,
            }),
            content_type='application/json',
        )
        self.assertEqual(create_response.status_code, 201)
        created_user = VGUsuario.objects.get(username='nuevoanalista')
        self.assertTrue(created_user.check_password('ClaveNueva123'))
        self.assertEqual(created_user.id_role, self.analista_role)

        update_response = self.client.post(
            '/api/admin/usuarios/',
            data=json.dumps({
                'action': 'update',
                'id': created_user.id,
                'username': 'nuevoanalista',
                'password': 'ClaveActualizada456',
                'first_name': 'Ana Maria',
                'last_name': 'Lista',
                'email': 'anamaria@sevens.test',
                'cedula': '90000004',
                'telefono': '04125555555',
                'fecha_nacimiento': '1995-01-12',
                'role_id': self.admin_role.id,
                'is_active': False,
            }),
            content_type='application/json',
        )
        self.assertEqual(update_response.status_code, 200)
        created_user.refresh_from_db()
        self.assertEqual(created_user.first_name, 'Ana Maria')
        self.assertEqual(created_user.email, 'anamaria@sevens.test')
        self.assertEqual(created_user.id_role, self.admin_role)
        self.assertTrue(created_user.is_staff)
        self.assertFalse(created_user.is_active)
        self.assertTrue(created_user.check_password('ClaveActualizada456'))

        delete_response = self.client.post(
            '/api/admin/usuarios/',
            data=json.dumps({'action': 'delete', 'id': created_user.id}),
            content_type='application/json',
        )
        self.assertEqual(delete_response.status_code, 200)
        self.assertFalse(VGUsuario.objects.filter(pk=created_user.id).exists())


class KitchenOrdersApiTests(TestCase):
    def setUp(self):
        self.mesero_role, _ = VGRol.objects.get_or_create(nombre_role='Mesero')
        self.admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.user = VGUsuario.objects.create_user(
            username='cocinero',
            password='claveCocina123',
            cedula='22345680',
            email='cocina@sevens.test',
            id_role=self.mesero_role,
        )
        self.client.force_login(self.user)

        self.category = VGCategoriaProducto.objects.create(nombre='Platos')
        self.product = VGProducto.objects.create(
            nombre='Pabellon criollo',
            categoria=self.category,
            precio_venta='11.50',
            costo_estimado='4.00',
            disponible=True,
        )

    def _create_order(self, estado='pendiente'):
        pedido = VGPedido.objects.create(
            usuario=self.user,
            tipo_pedido='local',
            estado=estado,
            subtotal='11.50',
            total='11.50',
        )
        VGDetallePedido.objects.create(
            pedido=pedido,
            producto=self.product,
            cantidad=1,
            precio_unitario='11.50',
            estado='pendiente',
            notas='Sin cebolla',
        )
        return pedido

    def test_kitchen_orders_endpoint_returns_active_orders(self):
        pedido = self._create_order(estado='pendiente')

        response = self.client.get('/api/pedidos/cocina/?estado=activos')
        payload = response.json()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(payload['ok'])
        self.assertEqual(len(payload['orders']), 1)
        self.assertEqual(payload['orders'][0]['id'], pedido.id)
        self.assertEqual(payload['orders'][0]['items'][0]['producto'], 'Pabellon criollo')

    def test_kitchen_orders_counts_use_full_queryset_not_limit(self):
        self._create_order(estado='pendiente')
        self._create_order(estado='pendiente')
        self._create_order(estado='en_preparacion')

        response = self.client.get('/api/pedidos/cocina/?estado=activos&limit=1')
        payload = response.json()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(payload['ok'])
        self.assertEqual(len(payload['orders']), 1)
        self.assertEqual(payload['counts']['pendiente'], 2)
        self.assertEqual(payload['counts']['en_preparacion'], 1)

    def test_kitchen_order_status_update_changes_order_and_items(self):
        pedido = self._create_order(estado='pendiente')

        response = self.client.post(
            f'/api/pedidos/{pedido.id}/estado/',
            data='{"estado": "en_preparacion"}',
            content_type='application/json',
        )

        pedido.refresh_from_db()
        detalle = pedido.detalles.first()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(pedido.estado, 'en_preparacion')
        self.assertEqual(detalle.estado, 'en_preparacion')

    def test_kitchen_order_status_rejects_invalid_transition(self):
        pedido = self._create_order(estado='pendiente')

        response = self.client.post(
            f'/api/pedidos/{pedido.id}/estado/',
            data='{"estado": "entregado"}',
            content_type='application/json',
        )

        pedido.refresh_from_db()
        self.assertEqual(response.status_code, 400)
        self.assertEqual(pedido.estado, 'pendiente')

    @patch('sevens.api_views._notify_cocina_event')
    def test_create_order_triggers_notification_regardless_of_role(self, notify_mock):
        # pedido_create_view llama a _notify_cocina_event('NUEVA_COMANDAS', ...)
        # sin chequeo de rol -- cocina necesita enterarse de CUALQUIER pedido
        # nuevo, sin importar quién lo registró.
        payload = {
            'tipo_pedido': 'local',
            'cliente_nombre': 'Cliente de prueba',
            'items': [
                {
                    'product_id': self.product.id,
                    'cantidad': 1,
                    'notas': '',
                },
            ],
        }

        response = self.client.post(
            '/api/pedidos/',
            data=json.dumps(payload),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(notify_mock.called)

        notify_mock.reset_mock()
        self.user.id_role = self.admin_role
        self.user.save(update_fields=['id_role'])

        response = self.client.post(
            '/api/pedidos/',
            data=json.dumps(payload),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(notify_mock.called)


class PedidoCobroInventoryDeductionTests(TestCase):
    """
    Al cobrar un pedido, el inventario debe descontarse según la receta de cada producto:
    ingredientes directos, subrecetas prorrateadas por rendimiento (incluyendo subrecetas
    anidadas), productos vinculados a una receta/subreceta, y adicionales.
    """

    def setUp(self):
        self.cajero_role, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        self.user = VGUsuario.objects.create_user(
            username='cajera',
            password='claveCajera123',
            cedula='33345680',
            email='cajera@sevens.test',
            id_role=self.cajero_role,
        )
        self.client.force_login(self.user)
        self.category = VGCategoriaProducto.objects.create(nombre='Platos')
        self.metodo_pago, _ = VGMetodoPago.objects.get_or_create(
            nombre='Efectivo', defaults={'es_efectivo': True},
        )

    def _cobrar(self, pedido_ids):
        return self.client.post(
            '/api/pedidos/cobro/',
            data=json.dumps({'pedido_ids': pedido_ids, 'cliente_cedula': '12345678', 'cliente_nombre': 'Cliente Prueba'}),
            content_type='application/json',
        )

    def test_cobro_deducts_direct_ingredient_from_stock(self):
        arroz = VGIngrediente.objects.create(
            nombre='Arroz', unidad_medida='g', stock_actual='5000', costo_unitario='0.01',
        )
        plato = VGProducto.objects.create(
            nombre='Arroz blanco', categoria=self.category, precio_venta='3.00', disponible=True,
        )
        VGRecetaProducto.objects.create(producto=plato, ingrediente=arroz, cantidad_requerida='150.000')

        pedido = VGPedido.objects.create(
            usuario=self.user, tipo_pedido='local', estado='entregado', subtotal='6.00', total='6.00',
        )
        VGDetallePedido.objects.create(
            pedido=pedido, producto=plato, cantidad=2, precio_unitario='3.00', estado='entregado',
        )

        response = self._cobrar([pedido.id])

        self.assertEqual(response.status_code, 201)
        arroz.refresh_from_db()
        # 150g x 2 platos = 300g descontados de 5000g
        self.assertEqual(arroz.stock_actual, Decimal('4700.00'))
        pedido.refresh_from_db()
        self.assertEqual(pedido.estado, 'pagado')
        movimiento = VGMovimientoInventario.objects.get(ingrediente=arroz, id_referencia=pedido.id)
        self.assertEqual(movimiento.tipo_movimiento, 'salida')
        self.assertEqual(movimiento.cantidad, Decimal('300.00'))

    def test_cobro_prorates_subreceta_by_rendimiento_including_nested(self):
        tomate = VGIngrediente.objects.create(
            nombre='Tomate', unidad_medida='g', stock_actual='10000', costo_unitario='0.01',
        )
        base = VGPreparacion.objects.create(
            nombre='Base de tomate', rendimiento_cantidad='500.000', rendimiento_unidad='g',
        )
        VGRecetaPreparacion.objects.create(preparacion=base, ingrediente=tomate, cantidad_requerida='500.000')

        salsa = VGPreparacion.objects.create(
            nombre='Salsa de la casa', rendimiento_cantidad='1000.000', rendimiento_unidad='g',
        )
        VGRecetaPreparacion.objects.create(preparacion=salsa, sub_preparacion=base, cantidad_requerida='400.000')

        plato = VGProducto.objects.create(
            nombre='Pasta con salsa', categoria=self.category, precio_venta='8.00', disponible=True,
        )
        # El plato lleva 200g de una salsa cuyo lote rinde 1000g (usa 1/5 del lote).
        VGRecetaProducto.objects.create(producto=plato, preparacion=salsa, cantidad_requerida='200.000')

        pedido = VGPedido.objects.create(
            usuario=self.user, tipo_pedido='local', estado='entregado', subtotal='8.00', total='8.00',
        )
        VGDetallePedido.objects.create(
            pedido=pedido, producto=plato, cantidad=1, precio_unitario='8.00', estado='entregado',
        )

        response = self._cobrar([pedido.id])

        self.assertEqual(response.status_code, 201)
        tomate.refresh_from_db()
        # 200g de salsa -> 1/5 del lote de 1000g -> 1/5 de 400g de base -> 80g de base
        # 80g de base -> 80/500 del lote de base -> 16% de 500g de tomate -> 80g de tomate
        self.assertEqual(tomate.stock_actual, Decimal('9920.00'))

    def test_cobro_deducts_ingredients_for_producto_vinculado_a_receta(self):
        pollo = VGIngrediente.objects.create(
            nombre='Pollo', unidad_medida='g', stock_actual='3000', costo_unitario='0.02',
        )
        recetas_category = VGCategoriaProducto.objects.get_or_create(nombre='Recetas')[0]
        receta_maestra = VGProducto.objects.create(
            nombre='Pollo a la plancha (receta)', categoria=recetas_category, precio_venta='0', disponible=False,
        )
        VGRecetaProducto.objects.create(producto=receta_maestra, ingrediente=pollo, cantidad_requerida='250.000')

        plato_vendible = VGProducto.objects.create(
            nombre='Pollo a la plancha', categoria=self.category, precio_venta='9.50', disponible=True,
            receta_vinculada=receta_maestra,
        )

        pedido = VGPedido.objects.create(
            usuario=self.user, tipo_pedido='local', estado='entregado', subtotal='9.50', total='9.50',
        )
        VGDetallePedido.objects.create(
            pedido=pedido, producto=plato_vendible, cantidad=1, precio_unitario='9.50', estado='entregado',
        )

        response = self._cobrar([pedido.id])

        self.assertEqual(response.status_code, 201)
        pollo.refresh_from_db()
        self.assertEqual(pollo.stock_actual, Decimal('2750.00'))

    def test_cobro_deducts_ingredients_for_adicional(self):
        queso = VGIngrediente.objects.create(
            nombre='Queso', unidad_medida='g', stock_actual='2000', costo_unitario='0.03',
        )
        extra_queso = VGPreparacion.objects.create(
            nombre='Queso extra', rendimiento_cantidad='1000.000', rendimiento_unidad='g', es_adicional=True,
        )
        VGRecetaPreparacion.objects.create(preparacion=extra_queso, ingrediente=queso, cantidad_requerida='1000.000')

        plato = VGProducto.objects.create(
            nombre='Hamburguesa', categoria=self.category, precio_venta='6.00', disponible=True,
        )

        pedido = VGPedido.objects.create(
            usuario=self.user, tipo_pedido='local', estado='entregado', subtotal='6.00', total='6.00',
        )
        detalle = VGDetallePedido.objects.create(
            pedido=pedido, producto=plato, cantidad=1, precio_unitario='6.00', estado='entregado',
        )
        VGDetallePedidoAdicional.objects.create(
            detalle_pedido=detalle, preparacion=extra_queso, cantidad=100, precio_unitario='0.30',
        )

        response = self._cobrar([pedido.id])

        self.assertEqual(response.status_code, 201)
        queso.refresh_from_db()
        # 100g de "queso extra" a partir de un lote 1:1 -> 100g de queso descontados.
        self.assertEqual(queso.stock_actual, Decimal('1900.00'))

    def test_cobro_deducts_chistorra_chorizo_adicionales_por_unidad_and_salsa(self):
        chistorra = VGIngrediente.objects.create(
            nombre='Chistorra', unidad_medida='unidad', stock_actual='10', costo_unitario='0.70',
        )
        chorizo = VGIngrediente.objects.create(
            nombre='Chorizo', unidad_medida='unidad', stock_actual='12', costo_unitario='0.90',
        )
        tomate = VGIngrediente.objects.create(
            nombre='Tomate', unidad_medida='g', stock_actual='4000', costo_unitario='0.02',
        )

        adicional_chistorra = VGPreparacion.objects.create(
            nombre='Chistorra extra', rendimiento_cantidad='1.000', rendimiento_unidad='unidad', es_adicional=True,
        )
        VGRecetaPreparacion.objects.create(
            preparacion=adicional_chistorra, ingrediente=chistorra, cantidad_requerida='1.000',
        )

        adicional_chorizo = VGPreparacion.objects.create(
            nombre='Chorizo extra', rendimiento_cantidad='1.000', rendimiento_unidad='unidad', es_adicional=True,
        )
        VGRecetaPreparacion.objects.create(
            preparacion=adicional_chorizo, ingrediente=chorizo, cantidad_requerida='1.000',
        )

        salsa = VGPreparacion.objects.create(
            nombre='Salsa de la casa', rendimiento_cantidad='1000.000', rendimiento_unidad='g',
        )
        VGRecetaPreparacion.objects.create(
            preparacion=salsa, ingrediente=tomate, cantidad_requerida='300.000',
        )

        plato = VGProducto.objects.create(
            nombre='Plato con salsa', categoria=self.category, precio_venta='12.00', disponible=True,
        )
        VGRecetaProducto.objects.create(producto=plato, preparacion=salsa, cantidad_requerida='200.000')

        pedido = VGPedido.objects.create(
            usuario=self.user, tipo_pedido='local', estado='entregado', subtotal='12.00', total='12.00',
        )
        detalle = VGDetallePedido.objects.create(
            pedido=pedido, producto=plato, cantidad=1, precio_unitario='12.00', estado='entregado',
        )
        VGDetallePedidoAdicional.objects.create(
            detalle_pedido=detalle, preparacion=adicional_chistorra, cantidad=2, precio_unitario='1.40',
        )
        VGDetallePedidoAdicional.objects.create(
            detalle_pedido=detalle, preparacion=adicional_chorizo, cantidad=3, precio_unitario='2.40',
        )

        response = self._cobrar([pedido.id])

        self.assertEqual(response.status_code, 201)

        chistorra.refresh_from_db()
        chorizo.refresh_from_db()
        tomate.refresh_from_db()

        # 2 chistorra extra => 2 unidades; 3 chorizo extra => 3 unidades; la salsa usa 20% del lote de tomate.
        self.assertEqual(chistorra.stock_actual, Decimal('8.00'))
        self.assertEqual(chorizo.stock_actual, Decimal('9.00'))
        self.assertEqual(tomate.stock_actual, Decimal('3940.00'))


class TablaRacionesPorTamanoTests(TestCase):
    """
    Reproduce la tabla física completa acordada con el usuario para un plato de
    proteína a peso variable con 4 acompañantes dinámicos (3 vendidos por peso,
    1 por unidad), verificando el descuento de inventario real vía
    /api/pedidos/cobro/ (no solo la función de lookup por separado):

        Proteína   Papas fritas  Ensalada  Yuca    Patacón
        250g       120g          120g      150g    3 UND
        500g       120g          200g      200g    4 UND
        750g       180g          250g      300g    6 UND
        1000g      360g          350g      400g    8 UND
    """

    TABLA = {
        250: {'papas': Decimal('120'), 'ensalada': Decimal('120'), 'yuca': Decimal('150'), 'patacon': Decimal('3')},
        500: {'papas': Decimal('120'), 'ensalada': Decimal('200'), 'yuca': Decimal('200'), 'patacon': Decimal('4')},
        750: {'papas': Decimal('180'), 'ensalada': Decimal('250'), 'yuca': Decimal('300'), 'patacon': Decimal('6')},
        1000: {'papas': Decimal('360'), 'ensalada': Decimal('350'), 'yuca': Decimal('400'), 'patacon': Decimal('8')},
    }

    def setUp(self):
        self.cajero_role, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        self.user = VGUsuario.objects.create_user(
            username='cajera_raciones',
            password='claveCajera123',
            cedula='33345681',
            email='cajera_raciones@sevens.test',
            id_role=self.cajero_role,
        )
        self.client.force_login(self.user)
        self.metodo_pago, _ = VGMetodoPago.objects.get_or_create(
            nombre='Efectivo', defaults={'es_efectivo': True},
        )
        self.category_platos = VGCategoriaProducto.objects.create(nombre='Platos raciones')
        self.category_guarniciones = VGCategoriaProducto.objects.create(nombre='Guarniciones')

        # Un ingrediente crudo por acompañante, para poder aislar cada descuento.
        self.papa_ing = VGIngrediente.objects.create(
            nombre='Papa cruda', unidad_medida='g', stock_actual='1000000', costo_unitario='0.01',
        )
        self.lechuga_ing = VGIngrediente.objects.create(
            nombre='Lechuga y tomate', unidad_medida='g', stock_actual='1000000', costo_unitario='0.01',
        )
        self.yuca_ing = VGIngrediente.objects.create(
            nombre='Yuca cruda', unidad_medida='g', stock_actual='1000000', costo_unitario='0.01',
        )
        self.platano_ing = VGIngrediente.objects.create(
            nombre='Plátano verde', unidad_medida='unidad', stock_actual='1000', costo_unitario='0.20',
        )

        # Acompañantes con receta 1:1 (1000g de ingrediente por "1 unidad" del
        # producto vendido por peso == 1kg; 1 unidad de ingrediente por unidad
        # del producto vendido por unidad), para que la cantidad descontada sea
        # EXACTAMENTE la celda de la tabla, sin factores que compliquen la aserción.
        self.papas_fritas = VGProducto.objects.create(
            nombre='Papas fritas', categoria=self.category_guarniciones, precio_venta='0',
            disponible=True, venta_por_peso=True,
        )
        VGRecetaProducto.objects.create(
            producto=self.papas_fritas, ingrediente=self.papa_ing, cantidad_requerida='1000.000',
        )
        self.ensalada = VGProducto.objects.create(
            nombre='Ensalada', categoria=self.category_guarniciones, precio_venta='0',
            disponible=True, venta_por_peso=True,
        )
        VGRecetaProducto.objects.create(
            producto=self.ensalada, ingrediente=self.lechuga_ing, cantidad_requerida='1000.000',
        )
        self.yuca = VGProducto.objects.create(
            nombre='Yuca', categoria=self.category_guarniciones, precio_venta='0',
            disponible=True, venta_por_peso=True,
        )
        VGRecetaProducto.objects.create(
            producto=self.yuca, ingrediente=self.yuca_ing, cantidad_requerida='1000.000',
        )
        self.patacon = VGProducto.objects.create(
            nombre='Patacón', categoria=self.category_guarniciones, precio_venta='0',
            disponible=True, venta_por_peso=False,
        )
        VGRecetaProducto.objects.create(
            producto=self.patacon, ingrediente=self.platano_ing, cantidad_requerida='1.000',
        )

        # Plato principal a peso variable, SIN receta propia — así la única
        # deducción de inventario del pedido es la del acompañante elegido y
        # la aserción queda limpia.
        self.proteina = VGProducto.objects.create(
            nombre='Proteína', categoria=self.category_platos, precio_venta='0.02',
            disponible=True, venta_por_peso=True,
        )
        self.grupo = VGGrupoOpcionProducto.objects.create(
            producto=self.proteina, nombre='Acompañante',
            categoria_opciones=self.category_guarniciones,
        )

        for tramo, fila in self.TABLA.items():
            VGGrupoOpcionRacionPorTamano.objects.create(
                grupo=self.grupo, producto=self.papas_fritas, tramo_peso_gramos=tramo, cantidad=fila['papas'],
            )
            VGGrupoOpcionRacionPorTamano.objects.create(
                grupo=self.grupo, producto=self.ensalada, tramo_peso_gramos=tramo, cantidad=fila['ensalada'],
            )
            VGGrupoOpcionRacionPorTamano.objects.create(
                grupo=self.grupo, producto=self.yuca, tramo_peso_gramos=tramo, cantidad=fila['yuca'],
            )
            VGGrupoOpcionRacionPorTamano.objects.create(
                grupo=self.grupo, producto=self.patacon, tramo_peso_gramos=tramo, cantidad=fila['patacon'],
            )

    def _pedir_y_cobrar(self, peso_gramos, producto_acompanante, grupo=None):
        """Crea un pedido de 1 Proteína a `peso_gramos` con `producto_acompanante`
        de acompañante, lo cobra vía el endpoint real, y devuelve la respuesta."""
        pedido = VGPedido.objects.create(
            usuario=self.user, tipo_pedido='local', estado='entregado', subtotal='0.02', total='0.02',
        )
        detalle = VGDetallePedido.objects.create(
            pedido=pedido, producto=self.proteina, cantidad=1, precio_unitario='0.02',
            estado='entregado', peso_gramos=str(peso_gramos),
        )
        VGDetallePedidoOpcion.objects.create(
            detalle_pedido=detalle, grupo_nombre='Acompañante', grupo=grupo or self.grupo,
            producto=producto_acompanante, precio_unitario='0',
        )
        response = self.client.post(
            '/api/pedidos/cobro/',
            data=json.dumps({'pedido_ids': [pedido.id], 'cliente_cedula': '12345678', 'cliente_nombre': 'Cliente Prueba'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 201, response.content)
        return response

    def test_cada_tramo_exacto_descuenta_la_celda_exacta_de_la_tabla(self):
        casos = [
            (250, self.papas_fritas, self.papa_ing, Decimal('120')),
            (500, self.ensalada, self.lechuga_ing, Decimal('200')),
            (750, self.yuca, self.yuca_ing, Decimal('300')),
            (1000, self.patacon, self.platano_ing, Decimal('8')),
        ]
        for peso_gramos, producto, ingrediente, esperado in casos:
            with self.subTest(peso=peso_gramos, producto=producto.nombre):
                ingrediente.refresh_from_db()
                antes = ingrediente.stock_actual
                self._pedir_y_cobrar(peso_gramos, producto)
                ingrediente.refresh_from_db()
                self.assertEqual(antes - ingrediente.stock_actual, esperado)

    def test_peso_intermedio_usa_el_tramo_mas_cercano(self):
        # 600g está a 100g de 500 y a 150g de 750 -> el tramo más cercano es 500.
        self.papa_ing.refresh_from_db()
        antes = self.papa_ing.stock_actual
        self._pedir_y_cobrar(600, self.papas_fritas)
        self.papa_ing.refresh_from_db()
        self.assertEqual(antes - self.papa_ing.stock_actual, self.TABLA[500]['papas'])

    def test_peso_fuera_de_rango_por_debajo_usa_el_tramo_limite_mas_chico(self):
        self.yuca_ing.refresh_from_db()
        antes = self.yuca_ing.stock_actual
        self._pedir_y_cobrar(100, self.yuca)
        self.yuca_ing.refresh_from_db()
        self.assertEqual(antes - self.yuca_ing.stock_actual, self.TABLA[250]['yuca'])

    def test_peso_fuera_de_rango_por_encima_usa_el_tramo_limite_mas_grande(self):
        self.platano_ing.refresh_from_db()
        antes = self.platano_ing.stock_actual
        self._pedir_y_cobrar(5000, self.patacon)
        self.platano_ing.refresh_from_db()
        self.assertEqual(antes - self.platano_ing.stock_actual, self.TABLA[1000]['patacon'])

    def test_grupo_sin_tabla_configurada_sigue_el_comportamiento_de_siempre(self):
        """
        Retrocompatibilidad: un grupo/producto SIN ninguna fila en
        VGGrupoOpcionRacionPorTamano debe seguir funcionando exactamente igual
        que antes de este cambio — acá, escalando a la par del peso del plato
        principal (sin gramos_base_racion configurado tampoco).
        """
        arepa_ing = VGIngrediente.objects.create(
            nombre='Harina de maíz', unidad_medida='g', stock_actual='100000', costo_unitario='0.01',
        )
        arepa = VGProducto.objects.create(
            nombre='Arepa', categoria=self.category_guarniciones, precio_venta='0',
            disponible=True, venta_por_peso=True,
        )
        VGRecetaProducto.objects.create(producto=arepa, ingrediente=arepa_ing, cantidad_requerida='1000.000')

        # Grupo hermano, sin ninguna fila en VGGrupoOpcionRacionPorTamano.
        grupo_sin_tabla = VGGrupoOpcionProducto.objects.create(
            producto=self.proteina, nombre='Acompañante sin tabla',
            categoria_opciones=self.category_guarniciones,
        )

        arepa_ing.refresh_from_db()
        antes = arepa_ing.stock_actual
        self._pedir_y_cobrar(500, arepa, grupo=grupo_sin_tabla)
        arepa_ing.refresh_from_db()
        # Sin tabla ni gramos_base_racion: cantidad_platos = 1 x (500/1000) = 0.5 ->
        # 1000g de receta x 0.5 = 500g descontados (mismo cálculo que antes de este cambio).
        self.assertEqual(antes - arepa_ing.stock_actual, Decimal('500.00'))


class UnidadesMedidaTests(TestCase):
    """
    El negocio ya no maneja kg/l: el catálogo de unidades solo admite
    gramos/mililitros/unidad, los formularios que crean ingredientes lo
    validan, y los datos que ya existían en kg/l se reescalan correctamente
    (misma cantidad física, mismo dinero total) al pasar a g/ml — ver
    sevens/unit_rescale.py y la migración 0025_solo_gramos_ml_unidad.
    """

    def test_unidades_de_ingrediente_son_solo_gramos_mililitros_unidad(self):
        self.assertEqual(
            VGIngrediente.UNIDADES,
            [('g', 'Gramos'), ('ml', 'Mililitros'), ('unidad', 'Unidad')],
        )

    def test_crear_ingrediente_con_unidad_kg_es_rechazado(self):
        admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        admin = VGUsuario.objects.create_superuser(
            username='adminunidades',
            password='claveAdmin123',
            cedula='88888888',
            email='adminunidades@sevens.test',
            id_role=admin_role,
        )
        self.client.force_login(admin)

        response = self.client.post(
            '/api/admin/compras/borrador/agregar/',
            data=json.dumps({
                'nombre': 'Ingrediente en kilos',
                'unidad': 'kg',
                'cantidad': '10',
                'precio_total': '20',
            }),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 400)
        payload = response.json()
        self.assertFalse(payload['ok'])
        self.assertIn('g, ml o unidad', payload['message'])
        self.assertFalse(VGIngrediente.objects.filter(nombre='Ingrediente en kilos').exists())

    def test_rescale_legacy_units_convierte_kg_y_litros_manteniendo_el_dinero(self):
        # Ingrediente en kg, con stock/costo, una compra histórica y una receta que lo usa.
        carne = VGIngrediente.objects.create(
            nombre='Carne (legacy kg)', unidad_medida='kg',
            stock_actual='100.00', stock_minimo='10.00', costo_unitario='5.0000',
        )
        compra = VGCompra.objects.create(proveedor_nombre='Frigorifico X')
        detalle_compra = VGDetalleCompra.objects.create(
            compra=compra, ingrediente=carne, cantidad='50.00', costo_unitario='4.0000',
        )
        borrador = VGCompraBorrador.objects.create()
        detalle_borrador = VGDetalleCompraBorrador.objects.create(
            borrador=borrador, ingrediente=carne, cantidad='20.00', precio_total='80.00',
        )
        category = VGCategoriaProducto.objects.create(nombre='Platos legacy')
        plato = VGProducto.objects.create(
            nombre='Bistec (legacy)', categoria=category, precio_venta='10.00', disponible=True,
        )
        receta_directa = VGRecetaProducto.objects.create(
            producto=plato, ingrediente=carne, cantidad_requerida='0.200',
        )

        # Subreceta en litros que también usa el ingrediente en kg, y un plato
        # que a su vez usa esa subreceta -- para probar la cascada de las dos
        # direcciones (por ingrediente Y por preparación) en un solo test.
        salsa = VGPreparacion.objects.create(
            nombre='Salsa (legacy l)', rendimiento_cantidad='2.000', rendimiento_unidad='l',
        )
        receta_salsa = VGRecetaPreparacion.objects.create(
            preparacion=salsa, ingrediente=carne, cantidad_requerida='0.500',
        )
        receta_plato_salsa = VGRecetaProducto.objects.create(
            producto=plato, preparacion=salsa, cantidad_requerida='0.300',
        )

        # Ingrediente que YA estaba en gramos no debe tocarse.
        sal = VGIngrediente.objects.create(
            nombre='Sal (ya en g)', unidad_medida='g', stock_actual='500.00', costo_unitario='0.01',
        )

        counts = rescale_legacy_units(
            VGIngrediente=VGIngrediente,
            VGPreparacion=VGPreparacion,
            VGDetalleCompra=VGDetalleCompra,
            VGDetalleCompraBorrador=VGDetalleCompraBorrador,
            VGRecetaProducto=VGRecetaProducto,
            VGRecetaPreparacion=VGRecetaPreparacion,
        )

        self.assertEqual(counts, {
            'ingredientes': 1,
            'preparaciones': 1,
            'detalle_compra': 1,
            'detalle_compra_borrador': 1,
            'receta_producto': 2,
            'receta_preparacion': 1,
        })

        carne.refresh_from_db()
        self.assertEqual(carne.unidad_medida, 'g')
        self.assertEqual(carne.stock_actual, Decimal('100000.00'))
        self.assertEqual(carne.stock_minimo, Decimal('10000.00'))
        self.assertEqual(carne.costo_unitario, Decimal('0.005000'))
        # El valor total del inventario (cantidad x costo) no cambia.
        self.assertEqual(Decimal('100.00') * Decimal('5.0000'), Decimal('100000.00') * Decimal('0.005000'))

        detalle_compra.refresh_from_db()
        self.assertEqual(detalle_compra.cantidad, Decimal('50000.00'))
        self.assertEqual(detalle_compra.costo_unitario, Decimal('0.004000'))
        self.assertEqual(detalle_compra.subtotal, Decimal('50.00') * Decimal('4.0000'))  # $200, invariante

        detalle_borrador.refresh_from_db()
        self.assertEqual(detalle_borrador.cantidad, Decimal('20000.00'))
        self.assertEqual(detalle_borrador.precio_total, Decimal('80.00'))  # dinero total, no se toca
        self.assertEqual(detalle_borrador.costo_unitario, Decimal('80.00') / Decimal('20000.00'))

        receta_directa.refresh_from_db()
        self.assertEqual(receta_directa.cantidad_requerida, Decimal('200.000'))

        salsa.refresh_from_db()
        self.assertEqual(salsa.rendimiento_unidad, 'ml')
        self.assertEqual(salsa.rendimiento_cantidad, Decimal('2000.000'))

        receta_salsa.refresh_from_db()
        self.assertEqual(receta_salsa.cantidad_requerida, Decimal('500.000'))

        receta_plato_salsa.refresh_from_db()
        self.assertEqual(receta_plato_salsa.cantidad_requerida, Decimal('300.000'))

        sal.refresh_from_db()
        self.assertEqual(sal.unidad_medida, 'g')
        self.assertEqual(sal.stock_actual, Decimal('500.00'))
        self.assertEqual(sal.costo_unitario, Decimal('0.010000'))

        # Correr la función una segunda vez es un no-op: ya no queda nada en kg/l.
        second_pass_counts = rescale_legacy_units(
            VGIngrediente=VGIngrediente,
            VGPreparacion=VGPreparacion,
            VGDetalleCompra=VGDetalleCompra,
            VGDetalleCompraBorrador=VGDetalleCompraBorrador,
            VGRecetaProducto=VGRecetaProducto,
            VGRecetaPreparacion=VGRecetaPreparacion,
        )
        self.assertEqual(second_pass_counts, {
            'ingredientes': 0,
            'preparaciones': 0,
            'detalle_compra': 0,
            'detalle_compra_borrador': 0,
            'receta_producto': 0,
            'receta_preparacion': 0,
        })


def _set_tasa_actual(tasa):
    """
    Simula "la tasa BCV actual del sistema" para un test: obtener_tasa_actual()
    devuelve la VGTasaCambio con el fecha_actualizacion (auto_now) mas reciente,
    y no la refresca contra la fuente externa mientras no este vencida (6h) — así
    que crear/actualizar directamente la fila de hoy es suficiente para que la
    vea como "la tasa actual" sin tener que mockear la llamada de red.
    """
    fila, _created = VGTasaCambio.objects.update_or_create(
        fecha=timezone.localdate(), defaults={'tasa': Decimal(str(tasa)), 'fuente': 'BCV'},
    )
    return fila


class TasaCambioAutoAssignTests(TestCase):
    """
    Persistencia automática de tasa: crear un VGGasto, VGCompra o VGPago sin
    mandar tasa_cambio_referencia debe dejarlo con la tasa BCV actual del
    sistema en ese momento (ver tasa_cambio_para_registro/obtener_tasa_actual),
    nunca en NULL.
    """

    def setUp(self):
        self.admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.admin = VGUsuario.objects.create_superuser(
            username='tasa_admin', password='claveAdmin123', cedula='90000001',
            email='tasa_admin@sevens.test', id_role=self.admin_role,
        )
        self.client.force_login(self.admin)
        self.metodo_pago = VGMetodoPago.objects.create(nombre='Efectivo test', moneda='USD', es_efectivo=True)
        self.categoria_gasto = VGCategoriaGasto.objects.create(nombre='Servicios test')
        self.tasa_actual = _set_tasa_actual('780.5000')

    def test_gasto_creation_auto_assigns_current_rate(self):
        response = self.client.post(
            '/api/admin/gastos/',
            data=json.dumps({
                'categoria_id': self.categoria_gasto.id,
                'descripcion': 'Factura de luz',
                'monto': '50.00',
                'fecha_gasto': timezone.localdate().isoformat(),
                # tasa_cambio_referencia deliberadamente omitida.
            }),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 201)
        gasto = VGGasto.objects.get(descripcion='Factura de luz')
        self.assertEqual(gasto.tasa_cambio_referencia, self.tasa_actual.tasa)
        self.assertEqual(response.json()['gasto']['tasa_cambio_referencia'], str(self.tasa_actual.tasa))

    def test_compra_creation_auto_assigns_current_rate(self):
        # El alta de un ingrediente NUEVO por /api/admin/catalogo/ crea de una vez
        # un VGCompra (ver AdminCatalogApiTests) — no hace falta un flujo aparte.
        response = self.client.post(
            '/api/admin/catalogo/',
            data=json.dumps({
                'tipo': 'inventario',
                'nombre': 'Cebolla test',
                'ingrediente_id': '',
                'cantidad': '10',
                'unidad': 'kg',
                'proveedor': 'Proveedor tasa test',
                'stock_minimo': '1.0',
                'precio_total': '20.00',
            }),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 200)
        compra = VGCompra.objects.get(proveedor_nombre='Proveedor tasa test')
        self.assertEqual(compra.tasa_cambio_referencia, self.tasa_actual.tasa)

    def test_pago_creation_auto_assigns_current_rate(self):
        cliente = VGCliente.objects.create(nombre='Cliente tasa test')
        factura = VGFactura.objects.create(
            numero_factura=900001, numero_control=900001, cliente=cliente,
            total=Decimal('100.00'), saldo_pendiente=Decimal('100.00'),
        )

        response = self.client.post(
            f'/api/facturas/{factura.id}/abonos/',
            data=json.dumps({'monto': '100.00', 'metodo_pago_id': self.metodo_pago.id}),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 201)
        pago = factura.pagos.get()
        self.assertEqual(pago.tasa_cambio_referencia, self.tasa_actual.tasa)


class TasaCambioInmutabilidadFinancieraTests(TestCase):
    """
    Un registro ya creado no debe cambiar de valor en bolívares cuando la tasa
    BCV vigente cambia después — tasa_cambio_referencia queda congelada a la
    tasa que estaba activa al momento de crearlo. La única excepción
    deliberada es el bolívar EQUIVALENTE de un gasto en dólares mientras sigue
    pendiente (ver moneda_origen y _serialize_gasto en gastos_views.py): como
    esa deuda aun no se pagó, su equivalente en bs debe reflejar lo que
    costaría saldarla HOY, no lo que costaba el día que se registró — a
    diferencia de un gasto registrado directamente en bolívares, que sí queda
    fijo en ese monto (reportado 2026-09).
    """

    def setUp(self):
        self.admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.admin = VGUsuario.objects.create_superuser(
            username='inmutable_admin', password='claveAdmin123', cedula='90000002',
            email='inmutable_admin@sevens.test', id_role=self.admin_role,
        )
        self.client.force_login(self.admin)
        self.categoria_gasto = VGCategoriaGasto.objects.create(nombre='Alquiler test')

    def test_gasto_en_usd_recalcula_su_bs_a_la_tasa_actual_mientras_este_pendiente(self):
        tasa_x = _set_tasa_actual('750.0000')

        response = self.client.post(
            '/api/admin/gastos/',
            data=json.dumps({
                'categoria_id': self.categoria_gasto.id,
                'descripcion': 'Alquiler de septiembre',
                'monto': '200.00',
                'fecha_gasto': timezone.localdate().isoformat(),
            }),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 201)
        gasto_id = response.json()['gasto']['id']

        # La tasa "actual" del sistema sube después de crear el gasto.
        tasa_y = _set_tasa_actual('900.0000')
        self.assertNotEqual(tasa_x.tasa, tasa_y.tasa)

        detail_response = self.client.get(f'/api/admin/gastos/{gasto_id}/')
        self.assertEqual(detail_response.status_code, 200)
        gasto_payload = detail_response.json()['gasto']

        # tasa_cambio_referencia (la que se congeló al registrar el gasto) no
        # cambia nunca — eso sigue siendo inmutable.
        self.assertEqual(gasto_payload['tasa_cambio_referencia'], str(tasa_x.tasa))

        # Pero total_bs/saldo_pendiente_bs de un gasto en USD SI se recalculan
        # con la tasa vigente mientras siga pendiente.
        bs_con_tasa_nueva = (Decimal('200.00') * tasa_y.tasa).quantize(Decimal('0.01'))
        self.assertEqual(gasto_payload['total_bs'], str(bs_con_tasa_nueva))
        self.assertEqual(gasto_payload['saldo_pendiente_bs'], str(bs_con_tasa_nueva))

    def test_gasto_en_bs_mantiene_su_monto_en_bolivares_fijo(self):
        tasa_x = _set_tasa_actual('750.0000')

        response = self.client.post(
            '/api/admin/gastos/',
            data=json.dumps({
                'categoria_id': self.categoria_gasto.id,
                'descripcion': 'Jabón',
                'monto_bs': '2000.00',
                'fecha_gasto': timezone.localdate().isoformat(),
            }),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 201)
        gasto_id = response.json()['gasto']['id']

        _set_tasa_actual('900.0000')

        detail_response = self.client.get(f'/api/admin/gastos/{gasto_id}/')
        self.assertEqual(detail_response.status_code, 200)
        gasto_payload = detail_response.json()['gasto']

        self.assertEqual(gasto_payload['moneda_origen'], 'VES')
        self.assertEqual(gasto_payload['tasa_cambio_referencia'], str(tasa_x.tasa))
        self.assertEqual(gasto_payload['total_bs'], '2000.00')
        self.assertEqual(gasto_payload['saldo_pendiente_bs'], '2000.00')


class EstadoResultadosHistoricoAcumuladoTests(TestCase):
    """
    El total en bolívares de un reporte que abarca varios registros con tasas
    congeladas distintas debe ser la suma de cada uno convertido con SU PROPIA
    tasa (registro por registro) — no la suma en USD del período multiplicada
    por la tasa vigente al momento de pedir el reporte (ver
    reporte_estado_resultados_view / _calcular_margen_periodo en
    api_views.py/contabilidad_views.py).
    """

    def setUp(self):
        self.admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.admin = VGUsuario.objects.create_superuser(
            username='reporte_admin', password='claveAdmin123', cedula='90000003',
            email='reporte_admin@sevens.test', id_role=self.admin_role,
        )
        self.client.force_login(self.admin)
        self.categoria_gasto = VGCategoriaGasto.objects.create(nombre='Nomina test')

    def test_gastos_total_bs_es_la_suma_registro_por_registro_no_usd_por_tasa_actual(self):
        hoy = timezone.localdate()

        tasa_x = _set_tasa_actual('700.0000')
        gasto_1 = VGGasto.objects.create(
            categoria=self.categoria_gasto, descripcion='Nomina quincena 1',
            monto=Decimal('300.00'), saldo_pendiente=Decimal('300.00'),
            fecha_gasto=hoy, tasa_cambio_referencia=tasa_x.tasa,
        )

        tasa_y = _set_tasa_actual('950.0000')
        gasto_2 = VGGasto.objects.create(
            categoria=self.categoria_gasto, descripcion='Nomina quincena 2',
            monto=Decimal('300.00'), saldo_pendiente=Decimal('300.00'),
            fecha_gasto=hoy, tasa_cambio_referencia=tasa_y.tasa,
        )

        response = self.client.get(
            f'/api/admin/reportes/estado-resultados/?desde={hoy.isoformat()}&hasta={hoy.isoformat()}',
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()

        esperado_bs = (
            gasto_1.monto * tasa_x.tasa + gasto_2.monto * tasa_y.tasa
        ).quantize(Decimal('0.01'))
        self.assertEqual(payload['gastos_total_bs'], str(esperado_bs))

        # El bug que se corrigió: sumar el USD del período y multiplicarlo por
        # la tasa vigente AL CONSULTAR dá un número distinto — probamos que el
        # endpoint ya NO devuelve ese valor.
        usd_total = gasto_1.monto + gasto_2.monto
        bs_con_tasa_actual_al_consultar = (usd_total * tasa_y.tasa).quantize(Decimal('0.01'))
        self.assertNotEqual(payload['gastos_total_bs'], str(bs_con_tasa_actual_al_consultar))


class AjusteInventarioTests(TestCase):
    """
    Cubre las reglas de negocio mas delicadas del modulo de ajuste de
    inventario (ver ajustes_inventario_views.py): guardar solo procesa lineas
    nuevas/modificadas sin retocar lo ya aplicado, editar/quitar una linea ya
    aplicada mueve solo el delta (o el reverso exacto) en vez de recalcular
    todo desde cero, y el cierre mensual bloquea el mes completo.
    """

    def setUp(self):
        self.admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.admin = VGUsuario.objects.create_superuser(
            username='ajusteinventario', password='claveAdmin123', cedula='90000004',
            email='ajusteinventario@sevens.test', id_role=self.admin_role,
        )
        self.client.force_login(self.admin)
        self.harina = VGIngrediente.objects.create(
            nombre='Harina', unidad_medida='g', stock_actual=Decimal('100.00'),
        )
        self.queso = VGIngrediente.objects.create(
            nombre='Queso', unidad_medida='g', stock_actual=Decimal('50.00'),
        )
        # Cada prueba trabaja sobre una hoja de ajuste propia (varias por dia).
        self.hoja_id = self.client.post(
            '/api/admin/inventario/ajuste/crear/', data=json.dumps({}), content_type='application/json',
        ).json()['ajuste']['id']

    def _guardar(self):
        return self.client.post(
            '/api/admin/inventario/ajuste/guardar/',
            data=json.dumps({'ajuste_id': self.hoja_id}), content_type='application/json',
        )

    def _descartar(self):
        return self.client.post(
            '/api/admin/inventario/ajuste/descartar/',
            data=json.dumps({'ajuste_id': self.hoja_id}), content_type='application/json',
        )

    def _agregar(self, ingrediente, tipo, cantidad, motivo=''):
        return self.client.post(
            '/api/admin/inventario/ajuste/agregar/',
            data=json.dumps({
                'ajuste_id': self.hoja_id,
                'ingrediente_id': ingrediente.id, 'tipo': tipo, 'cantidad': cantidad, 'motivo': motivo,
            }),
            content_type='application/json',
        )

    def test_valor_de_ajustes_aplicados_y_costo_historico(self):
        self.harina.costo_unitario = Decimal('0.001235')
        self.harina.save()
        self.queso.costo_unitario = Decimal('0.25')
        self.queso.save()
        self._agregar(self.harina, 'suma', '1000')
        borrador = self._agregar(self.queso, 'resta', '10.5').json()['ajuste']
        self.assertEqual(borrador['totales_ajustes'], {'sumado_usd': '0.00', 'restado_usd': '0.00'})
        hoja = self._guardar().json()['ajuste']
        esperado = {'sumado_usd': '1.24', 'restado_usd': '2.63'}
        self.assertEqual(hoja['totales_ajustes'], esperado)
        self.queso.costo_unitario = Decimal('0.40')
        self.queso.save(update_fields=['costo_unitario'])
        url = '/api/admin/inventario-movimientos/'
        datos = self.client.get(url, {'tipo': 'ajuste'}).json()
        self.assertEqual(datos['totales_ajustes'], esperado)
        queso = next(m for m in datos['movimientos'] if m['articulo'] == 'Queso')
        self.assertNotIn('costo_unitario_usd', queso)
        self.assertNotIn('importe_usd', queso)
        linea = next(d for d in hoja['detalles'] if d['ingrediente_nombre'] == 'Queso')
        self.assertEqual(linea['costo_unitario_usd'], '0.250000')
        self.assertEqual(linea['importe_usd'], '-2.63')
        resumen = self.client.get(url, {'solo_resumen': 1, 'q': 'Harina'}).json()
        self.assertEqual(resumen['totales_ajustes'], {'sumado_usd': '1.24', 'restado_usd': '0.00'})

    def test_pdf_mes_consolida_hojas_y_valora_solo_cantidades_aplicadas(self):
        from sevens.pdf_reportes.ajustes_inventario import armar_secciones_ajustes

        self.harina.costo_unitario = Decimal('0.01')
        self.harina.save()
        self.queso.costo_unitario = Decimal('0.25')
        self.queso.save()
        self._agregar(self.harina, 'suma', '1000', motivo='Conteo')
        self._agregar(self.queso, 'resta', '20', motivo='Merma')
        self._guardar()
        VGDetalleAjusteInventario.objects.filter(ajuste_id=self.hoja_id, ingrediente=self.queso).update(
            cantidad=Decimal('30'),
        )
        borrador = self.client.post(
            '/api/admin/inventario/ajuste/crear/', data=json.dumps({'titulo': 'Pendiente'}),
            content_type='application/json',
        ).json()['ajuste']['id']
        VGDetalleAjusteInventario.objects.create(
            ajuste_id=borrador, ingrediente=self.harina, tipo='suma', cantidad=Decimal('999'),
        )
        hoy = timezone.localdate()
        fuera = VGAjusteInventario.objects.create(anio=hoy.year, mes=hoy.month, titulo='Fuera del rango')
        VGAjusteInventario.objects.filter(pk=fuera.pk).update(
            fecha_creacion=timezone.now() - timedelta(days=45),
        )
        self.harina.costo_unitario = Decimal('0.03')
        self.harina.save(update_fields=['costo_unitario'])
        url = '/api/admin/reportes/ajustes-inventario-pdf/'
        with patch('sevens.reportes_pdf_views.generar_pdf_ajustes_inventario', return_value=b'%PDF-falso') as generar:
            respuesta = self.client.get(url, {'desde': hoy.replace(day=1), 'hasta': hoy})
        self.assertEqual(respuesta.status_code, 200)
        datos, desde, hasta = generar.call_args.args
        self.assertEqual((desde, hasta), (hoy.replace(day=1), hoy))
        self.assertEqual([h['id'] for h in datos], [self.hoja_id, borrador])
        secciones = armar_secciones_ajustes(datos)
        self.assertEqual(secciones[-1].filas, [['10,00', '5,00', '5,00']])
        self.assertEqual(secciones[0].filas[0][4:6], ['0,01', '10,00'])
        self.assertEqual(secciones[0].filas[1][2:4], ['30 g', '20 g'])
        self.assertEqual(secciones[0].filas[1][-1], 'Editada')
        self.assertEqual(secciones[1].filas[0][5], '-')
        self.assertEqual(secciones[1].filas[0][-1], 'Pendiente')
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r['Content-Type'], 'application/pdf')
        self.assertIn('ajustes-inventario-', r['Content-Disposition'])
        self.assertTrue(r.content.startswith(b'%PDF'))
        self.assertEqual(self.client.get(url, {'desde': 'invalida'}).status_code, 400)
        self.assertEqual(self.client.get(url, {'desde': '2026-12-02', 'hasta': '2026-12-01'}).status_code, 400)
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 401)

    def test_guardar_aplica_deltas_y_crea_movimientos_trazables(self):
        self._agregar(self.harina, 'suma', '30.00')
        self._agregar(self.queso, 'resta', '10.00')

        response = self._guardar()
        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()
        self.assertTrue(payload['ok'])
        ajuste_id = payload['ajuste']['id']

        self.harina.refresh_from_db()
        self.queso.refresh_from_db()
        self.assertEqual(self.harina.stock_actual, Decimal('130.00'))
        self.assertEqual(self.queso.stock_actual, Decimal('40.00'))

        movimientos = VGMovimientoInventario.objects.filter(tipo_movimiento='ajuste', id_referencia=ajuste_id)
        self.assertEqual(movimientos.count(), 2)
        self.assertEqual(
            set(movimientos.values_list('ingrediente_id', 'cantidad')),
            {(self.harina.id, Decimal('30.00')), (self.queso.id, Decimal('-10.00'))},
        )

        for detalle in payload['ajuste']['detalles']:
            self.assertTrue(detalle['aplicado'])
            self.assertEqual(detalle['cantidad'], detalle['cantidad_aplicada'])

    def test_guardar_de_nuevo_solo_procesa_la_linea_nueva(self):
        self._agregar(self.harina, 'suma', '30.00')
        self._guardar()

        self._agregar(self.queso, 'resta', '5.00')
        response = self._guardar()
        self.assertEqual(response.status_code, 200, response.content)

        self.harina.refresh_from_db()
        self.queso.refresh_from_db()
        # La linea de harina YA aplicada no se vuelve a tocar/duplicar.
        self.assertEqual(self.harina.stock_actual, Decimal('130.00'))
        self.assertEqual(self.queso.stock_actual, Decimal('45.00'))

        self.assertEqual(
            VGMovimientoInventario.objects.filter(tipo_movimiento='ajuste', ingrediente=self.harina).count(), 1,
        )
        self.assertEqual(
            VGMovimientoInventario.objects.filter(tipo_movimiento='ajuste', ingrediente=self.queso).count(), 1,
        )

    def test_editar_linea_aplicada_mueve_solo_el_delta(self):
        self._agregar(self.harina, 'suma', '30.00')
        self._guardar()

        detalle_id = VGDetalleAjusteInventario.objects.get(ingrediente=self.harina).id
        response = self.client.post(
            '/api/admin/inventario/ajuste/editar/',
            data=json.dumps({'detalle_id': detalle_id, 'cantidad': '50.00'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200, response.content)

        self.harina.refresh_from_db()
        # 100 base + 30 (primer guardado) + 20 de delta (50 - 30) = 150, NUNCA
        # se revierte el aplicado original para re-sumar 50 desde cero.
        self.assertEqual(self.harina.stock_actual, Decimal('150.00'))

        movimientos = VGMovimientoInventario.objects.filter(tipo_movimiento='ajuste', ingrediente=self.harina).order_by('id')
        self.assertEqual(list(movimientos.values_list('cantidad', flat=True)), [Decimal('30.00'), Decimal('20.00')])

    def test_quitar_linea_aplicada_revierte_exactamente_lo_aplicado(self):
        self._agregar(self.queso, 'resta', '10.00')
        self._guardar()
        self.queso.refresh_from_db()
        self.assertEqual(self.queso.stock_actual, Decimal('40.00'))

        detalle_id = VGDetalleAjusteInventario.objects.get(ingrediente=self.queso).id
        response = self.client.post(
            '/api/admin/inventario/ajuste/quitar/',
            data=json.dumps({'detalle_id': detalle_id}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200, response.content)

        self.queso.refresh_from_db()
        self.assertEqual(self.queso.stock_actual, Decimal('50.00'))
        self.assertFalse(VGDetalleAjusteInventario.objects.filter(pk=detalle_id).exists())

        reversos = VGMovimientoInventario.objects.filter(tipo_movimiento='ajuste', ingrediente=self.queso).order_by('id')
        self.assertEqual(list(reversos.values_list('cantidad', flat=True)), [Decimal('-10.00'), Decimal('10.00')])

    def test_quitar_linea_no_aplicada_no_genera_movimiento(self):
        self._agregar(self.harina, 'suma', '30.00')
        detalle_id = VGDetalleAjusteInventario.objects.get(ingrediente=self.harina).id

        response = self.client.post(
            '/api/admin/inventario/ajuste/quitar/',
            data=json.dumps({'detalle_id': detalle_id}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200, response.content)

        self.harina.refresh_from_db()
        self.assertEqual(self.harina.stock_actual, Decimal('100.00'))
        self.assertFalse(VGMovimientoInventario.objects.filter(tipo_movimiento='ajuste', ingrediente=self.harina).exists())

    def test_cierre_mensual_bloquea_agregar_y_exige_lineas_guardadas(self):
        self._agregar(self.harina, 'suma', '30.00')

        # No se puede cerrar con una linea sin guardar todavia.
        rechazo = self.client.post('/api/admin/inventario/cierre/', data=json.dumps({}), content_type='application/json')
        self.assertEqual(rechazo.status_code, 400)

        self._guardar()
        cierre = self.client.post('/api/admin/inventario/cierre/', data=json.dumps({}), content_type='application/json')
        self.assertEqual(cierre.status_code, 201, cierre.content)

        anio = timezone.localtime(timezone.now()).year
        mes = timezone.localtime(timezone.now()).month
        self.assertTrue(VGCierreInventario.objects.filter(anio=anio, mes=mes).exists())

        bloqueado = self._agregar(self.queso, 'resta', '5.00')
        self.assertEqual(bloqueado.status_code, 400)
        self.assertFalse(VGDetalleAjusteInventario.objects.filter(ingrediente=self.queso).exists())

    def test_descartar_ajuste_sin_lineas_aplicadas(self):
        self._agregar(self.harina, 'suma', '30.00')
        response = self._descartar()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()['ok'])
        self.assertFalse(VGAjusteInventario.objects.exists())

    def test_descartar_rechazado_si_ya_tiene_lineas_aplicadas(self):
        self._agregar(self.harina, 'suma', '30.00')
        self._guardar()

        response = self._descartar()
        self.assertEqual(response.status_code, 400)
        self.assertTrue(VGAjusteInventario.objects.exists())


class AjusteInventarioHojasTests(TestCase):
    """Ajuste de inventario por hojas: varias por dia, cada una con su borrador y su confirmacion."""

    BASE = '/api/admin/inventario/ajuste/'

    def setUp(self):
        admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        cajera_role, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        self.admin = VGUsuario.objects.create_superuser(
            username='aj_admin', password='claveAdmin123', cedula='98000001', email='aj_admin@varagrill.test', id_role=admin_role,
        )
        self.cajera = VGUsuario.objects.create_user(
            username='aj_cajera', password='claveCajera123', cedula='98000002', email='aj_cajera@varagrill.test', id_role=cajera_role,
        )
        self.pork = VGIngrediente.objects.create(nombre='Pork belly AJ', unidad_medida='g', stock_actual=Decimal('1000'), costo_unitario=Decimal('0.02'))
        self.sal = VGIngrediente.objects.create(nombre='Sal AJ', unidad_medida='g', stock_actual=Decimal('500'), costo_unitario=Decimal('0.01'))
        self.client.force_login(self.admin)

    def post(self, ruta, datos):
        return self.client.post(self.BASE + ruta, data=json.dumps(datos), content_type='application/json')

    def crear(self, titulo=''):
        r = self.post('crear/', {'titulo': titulo})
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()['ajuste']

    def agregar(self, hoja, ingrediente, tipo='resta', cantidad='10', motivo=''):
        r = self.post('agregar/', {'ajuste_id': hoja['id'], 'ingrediente_id': ingrediente.id, 'tipo': tipo, 'cantidad': cantidad, 'motivo': motivo})
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()['ajuste']

    def stock(self, ingrediente):
        ingrediente.refresh_from_db()
        return ingrediente.stock_actual

    def test_un_mismo_dia_puede_tener_varias_hojas_independientes(self):
        a = self.crear('Conteo cocina')
        b = self.crear('Merma pork belly')
        self.assertNotEqual(a['id'], b['id'])
        self.agregar(a, self.sal, 'suma', '50')
        self.agregar(b, self.pork, 'resta', '200')
        self.assertEqual(len(self.client.get(f"{self.BASE}{a['id']}/").json()['ajuste']['detalles']), 1)
        self.assertEqual(self.client.get(f"{self.BASE}{b['id']}/").json()['ajuste']['detalles'][0]['ingrediente_nombre'], 'Pork belly AJ')
        # confirmar una hoja no aplica las lineas de la otra
        self.assertEqual(self.post('guardar/', {'ajuste_id': a['id']}).status_code, 200)
        self.assertEqual(self.stock(self.sal), Decimal('550'))
        self.assertEqual(self.stock(self.pork), Decimal('1000'))
        self.assertEqual(self.post('guardar/', {'ajuste_id': b['id']}).status_code, 200)
        self.assertEqual(self.stock(self.pork), Decimal('800'))
        movimientos = VGMovimientoInventario.objects.filter(tipo_movimiento='ajuste')
        self.assertEqual({m.id_referencia for m in movimientos}, {a['id'], b['id']})

    def test_el_borrador_no_toca_el_stock_hasta_confirmar_y_no_se_aplica_dos_veces(self):
        hoja = self.crear()
        self.agregar(hoja, self.pork, 'resta', '100')
        self.assertEqual(self.stock(self.pork), Decimal('1000'))
        self.assertEqual(self.post('guardar/', {'ajuste_id': hoja['id']}).status_code, 200)
        self.assertEqual(self.stock(self.pork), Decimal('900'))
        # nada pendiente: un segundo guardado no vuelve a aplicar
        self.assertEqual(self.post('guardar/', {'ajuste_id': hoja['id']}).status_code, 400)
        self.assertEqual(self.stock(self.pork), Decimal('900'))
        self.assertEqual(self.client.get(f"{self.BASE}{hoja['id']}/").json()['ajuste']['estado'], 'confirmado')

    def test_una_hoja_confirmada_sigue_editable_y_solo_mueve_la_diferencia(self):
        hoja = self.crear()
        hoja = self.agregar(hoja, self.pork, 'resta', '100')
        self.post('guardar/', {'ajuste_id': hoja['id']})
        detalle_id = self.client.get(f"{self.BASE}{hoja['id']}/").json()['ajuste']['detalles'][0]['id']
        r = self.post('editar/', {'detalle_id': detalle_id, 'cantidad': '150'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.stock(self.pork), Decimal('850'))
        r = self.post('quitar/', {'detalle_id': detalle_id})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.stock(self.pork), Decimal('1000'))

    def test_el_listado_filtra_por_titulo_ingrediente_numero_y_fecha(self):
        a = self.crear('Conteo cocina')
        b = self.crear('Merma')
        self.agregar(b, self.pork)

        def ids(**params):
            return {h['id'] for h in self.client.get(self.BASE, params).json()['hojas']}

        self.assertEqual(ids(), {a['id'], b['id']})
        self.assertEqual(ids(q='conteo'), {a['id']})
        self.assertEqual(ids(q='pork'), {b['id']})
        self.assertEqual(ids(q=f"#{b['id']}"), {b['id']})
        ayer_fecha = timezone.localdate() - timedelta(days=1)
        ayer = ayer_fecha.isoformat()
        self.assertEqual(ids(desde=ayer, hasta=ayer), set())
        VGAjusteInventario.objects.filter(pk=a['id']).update(
            fecha_creacion=timezone.make_aware(datetime(ayer_fecha.year, ayer_fecha.month, ayer_fecha.day, 12, 0)),
        )
        self.assertEqual(ids(desde=ayer, hasta=ayer), {a['id']})
        self.assertEqual(self.client.get(self.BASE, {'desde': 'x'}).status_code, 400)

    def test_el_listado_informa_lineas_y_pendientes(self):
        hoja = self.crear('Con pendientes')
        self.agregar(hoja, self.pork)
        self.post('guardar/', {'ajuste_id': hoja['id']})
        self.agregar(hoja, self.sal)
        item = next(h for h in self.client.get(self.BASE).json()['hojas'] if h['id'] == hoja['id'])
        self.assertEqual((item['total_lineas'], item['lineas_pendientes'], item['estado']), (2, 1, 'confirmado'))

    def test_descartar_solo_si_ninguna_linea_fue_aplicada(self):
        sin_aplicar = self.crear()
        self.agregar(sin_aplicar, self.pork)
        self.assertEqual(self.post('descartar/', {'ajuste_id': sin_aplicar['id']}).status_code, 200)
        self.assertFalse(VGAjusteInventario.objects.filter(pk=sin_aplicar['id']).exists())
        aplicada = self.crear()
        self.agregar(aplicada, self.pork)
        self.post('guardar/', {'ajuste_id': aplicada['id']})
        self.assertEqual(self.post('descartar/', {'ajuste_id': aplicada['id']}).status_code, 400)

    def test_titulo_se_puede_cambiar_y_tiene_limite(self):
        hoja = self.crear('Viejo')
        r = self.post('actualizar/', {'ajuste_id': hoja['id'], 'titulo': 'Nuevo', 'notas': 'algo'})
        self.assertEqual((r.status_code, r.json()['ajuste']['titulo'], r.json()['ajuste']['notas']), (200, 'Nuevo', 'algo'))
        self.assertEqual(self.post('actualizar/', {'ajuste_id': hoja['id'], 'titulo': 'x' * 121}).status_code, 400)
        self.assertEqual(self.post('crear/', {'titulo': 'x' * 121}).status_code, 400)

    def cerrar_mes(self):
        return self.client.post('/api/admin/inventario/cierre/', data='{}', content_type='application/json')

    def test_el_cierre_del_mes_bloquea_todas_las_hojas(self):
        hoja = self.crear()
        self.agregar(hoja, self.pork)
        # linea sin guardar: no deja cerrar
        self.assertEqual(self.cerrar_mes().status_code, 400)
        self.post('guardar/', {'ajuste_id': hoja['id']})
        self.assertEqual(self.cerrar_mes().status_code, 201)
        ajuste = self.client.get(f"{self.BASE}{hoja['id']}/").json()['ajuste']
        self.assertTrue(ajuste['mes_cerrado'])
        detalle_id = ajuste['detalles'][0]['id']
        for ruta, datos in [
            ('crear/', {}),
            ('agregar/', {'ajuste_id': hoja['id'], 'ingrediente_id': self.pork.id, 'tipo': 'suma', 'cantidad': '1'}),
            ('editar/', {'detalle_id': detalle_id, 'cantidad': '5'}),
            ('quitar/', {'detalle_id': detalle_id}),
            ('guardar/', {'ajuste_id': hoja['id']}),
            ('descartar/', {'ajuste_id': hoja['id']}),
            ('actualizar/', {'ajuste_id': hoja['id'], 'titulo': 'x'}),
        ]:
            self.assertEqual(self.post(ruta, datos).status_code, 400, ruta)
        self.assertEqual(self.stock(self.pork), Decimal('990'))

    def test_el_cierre_tambien_se_bloquea_con_una_linea_aplicada_y_editada_sin_guardar(self):
        hoja = self.crear()
        self.agregar(hoja, self.pork)
        self.post('guardar/', {'ajuste_id': hoja['id']})
        VGDetalleAjusteInventario.objects.filter(ajuste_id=hoja['id']).update(cantidad=Decimal('20'))
        self.assertEqual(self.cerrar_mes().status_code, 400)

    def test_solo_un_administrador_y_metodos_correctos(self):
        hoja = self.crear()
        self.assertEqual(self.client.post(self.BASE).status_code, 405)
        self.assertEqual(self.client.get(self.BASE + 'crear/').status_code, 405)
        self.assertEqual(self.client.get(f"{self.BASE}999999/").status_code, 404)
        self.assertEqual(self.post('agregar/', {'ajuste_id': 999999, 'ingrediente_id': self.pork.id, 'tipo': 'suma', 'cantidad': '1'}).status_code, 400)
        self.client.force_login(self.cajera)
        self.assertEqual(self.client.get(self.BASE).status_code, 401)
        self.assertEqual(self.client.get(f"{self.BASE}{hoja['id']}/").status_code, 401)
        self.assertEqual(self.post('crear/', {}).status_code, 401)


class TransferenciaCuentasTests(TestCase):
    """
    Cubre la transferencia manual de dinero entre cuentas propias
    (VGTransferenciaCuenta) y su integracion en disponibilidad_por_cuenta
    (reportes.py) via contabilidad_views.transferencias_cuentas_view. Los
    saldos de apertura se siembran con VGIngresoExtra (mismo mecanismo que
    usa disponibilidad_por_cuenta para sumar dinero real entrado por cada
    cuenta).
    """

    def setUp(self):
        self.admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.admin = VGUsuario.objects.create_superuser(
            username='transferencias_admin', password='claveAdmin123', cedula='90000005',
            email='transferencias_admin@sevens.test', id_role=self.admin_role,
        )
        self.client.force_login(self.admin)

        self.zelle = VGMetodoPago.objects.create(nombre='Zelle Test', moneda='USD')
        self.binance = VGMetodoPago.objects.create(nombre='Binance Test', moneda='USD')
        self.banesco = VGMetodoPago.objects.create(nombre='Banesco Test', moneda='VES')

        self.hoy = timezone.localdate()

        # Saldo de apertura: 1000 USD en Zelle.
        VGIngresoExtra.objects.create(
            tipo='pago_extra', monto=Decimal('1000.00'), metodo_pago=self.zelle,
        )
        # Saldo de apertura en Banesco: 100 USD equivalentes, congelados a una
        # tasa de 40 Bs/USD -> 4000 Bs reales en esa cuenta.
        VGIngresoExtra.objects.create(
            tipo='pago_extra', monto=Decimal('100.00'), metodo_pago=self.banesco,
            tasa_cambio_referencia=Decimal('40.0000'),
        )

    def _disponibilidad(self):
        response = self.client.get(f'/api/admin/reportes/disponibilidad-cuentas/?fecha={self.hoy.isoformat()}')
        self.assertEqual(response.status_code, 200, response.content)
        return {cuenta['id']: cuenta for cuenta in response.json()['cuentas']}

    def _transferir(self, **overrides):
        body = {
            'fecha': self.hoy.isoformat(),
            'cuenta_origen_id': self.zelle.id,
            'cuenta_destino_id': self.binance.id,
            'monto_origen': '200.00',
            'concepto': 'Reorganizando fondos',
        }
        body.update(overrides)
        return self.client.post(
            '/api/admin/transferencias-cuentas/', data=json.dumps(body), content_type='application/json',
        )

    def test_transferencia_misma_moneda_mueve_el_saldo_exacto(self):
        response = self._transferir()
        self.assertEqual(response.status_code, 201, response.content)
        payload = response.json()
        self.assertEqual(payload['transferencia']['monto_usd'], '200.00')

        saldos = self._disponibilidad()
        self.assertEqual(Decimal(saldos[self.zelle.id]['saldo_disponible']), Decimal('800.00'))
        self.assertEqual(Decimal(saldos[self.binance.id]['saldo_disponible']), Decimal('200.00'))
        self.assertEqual(Decimal(saldos[self.zelle.id]['transferencias_salientes_acumuladas']), Decimal('200.00'))
        self.assertEqual(Decimal(saldos[self.binance.id]['transferencias_entrantes_acumuladas']), Decimal('200.00'))

    def test_transferencia_misma_moneda_rechaza_montos_distintos(self):
        response = self._transferir(monto_destino='150.00')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(VGTransferenciaCuenta.objects.exists())

    def test_transferencia_entre_cuentas_en_bs_usa_la_tasa_de_la_fecha_sin_pedirla(self):
        destino = VGMetodoPago.objects.create(nombre='Provincial Test', moneda='VES')
        ayer = self.hoy - timedelta(days=1)
        VGIngresoExtra.objects.filter(metodo_pago=self.banesco).update(
            fecha_creacion=timezone.make_aware(datetime.combine(ayer, datetime.min.time())),
        )
        VGTasaCambio.objects.update_or_create(fecha=ayer, defaults={'tasa': Decimal('40.0000')})
        VGTasaCambio.objects.update_or_create(fecha=self.hoy, defaults={'tasa': Decimal('50.0000')})
        response = self._transferir(
            fecha=ayer.isoformat(), cuenta_origen_id=self.banesco.id, cuenta_destino_id=destino.id,
            monto_origen='800.40', monto_destino='800.40',
        )
        self.assertEqual(response.status_code, 201, response.content)
        transferencia = response.json()['transferencia']
        self.assertEqual(transferencia['monto_usd'], '20.01')
        self.assertIsNone(transferencia['tasa_cambio'])
        saldos = self._disponibilidad()
        self.assertEqual(Decimal(saldos[self.banesco.id]['saldo_disponible_bs']), Decimal('3199.60'))
        self.assertEqual(Decimal(saldos[destino.id]['saldo_disponible_bs']), Decimal('800.40'))

    def test_transferencia_entre_cuentas_en_bs_avisa_si_no_hay_tasa_historica(self):
        VGTasaCambio.objects.all().delete()
        destino = VGMetodoPago.objects.create(nombre='Provincial Test', moneda='VES')
        response = self._transferir(
            cuenta_origen_id=self.banesco.id, cuenta_destino_id=destino.id, monto_origen='800.00',
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('tasa de referencia registrada', response.json()['message'])
        self.assertFalse(VGTransferenciaCuenta.objects.exists())

    def test_transferencia_cruzada_usa_tasa_manual_no_bcv(self):
        # 800 Bs de Banesco -> Zelle, a una tasa ACORDADA de 40 (coincide con
        # la tasa congelada del saldo inicial a proposito, para que el
        # resultado en Bs sea facil de verificar), nunca la BCV automatica.
        response = self._transferir(
            cuenta_origen_id=self.banesco.id,
            cuenta_destino_id=self.zelle.id,
            monto_origen='800.00',
            monto_destino='20.00',
            tasa_cambio='40.0000',
        )
        self.assertEqual(response.status_code, 201, response.content)
        payload = response.json()['transferencia']
        self.assertEqual(payload['monto_usd'], '20.00')
        self.assertEqual(payload['tasa_cambio'], '40.0000')

        saldos = self._disponibilidad()
        # Banesco: baja 800 Bs reales Y 20 USD del saldo normalizado general.
        self.assertEqual(Decimal(saldos[self.banesco.id]['saldo_disponible_bs']), Decimal('3200.00'))
        self.assertEqual(Decimal(saldos[self.banesco.id]['saldo_disponible']), Decimal('80.00'))
        # Zelle: sube 20 USD (el lado ya en dolares no tiene saldo en Bs).
        self.assertEqual(Decimal(saldos[self.zelle.id]['saldo_disponible']), Decimal('1020.00'))

    def test_transferencia_cruzada_sin_tasa_se_rechaza(self):
        response = self._transferir(
            cuenta_origen_id=self.banesco.id,
            cuenta_destino_id=self.zelle.id,
            monto_origen='800.00',
            monto_destino='20.00',
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(VGTransferenciaCuenta.objects.exists())

    def test_no_permite_transferir_a_la_misma_cuenta(self):
        response = self._transferir(cuenta_destino_id=self.zelle.id)
        self.assertEqual(response.status_code, 400)

    def test_rechaza_si_no_hay_saldo_suficiente(self):
        response = self._transferir(monto_origen='5000.00')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(VGTransferenciaCuenta.objects.exists())

    def test_concepto_es_obligatorio(self):
        response = self._transferir(concepto='')
        self.assertEqual(response.status_code, 400)

    def test_get_sin_filtros_devuelve_el_mes_en_curso(self):
        self._transferir()
        response = self.client.get('/api/admin/transferencias-cuentas/')
        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()
        self.assertEqual(len(payload['transferencias']), 1)
        self.assertEqual(payload['transferencias'][0]['cuenta_origen_nombre'], 'Zelle Test')
        self.assertEqual(payload['transferencias'][0]['cuenta_destino_nombre'], 'Binance Test')
        self.assertEqual(payload['total_usd'], '200.00')

    def test_get_filtra_por_rango_de_fechas(self):
        self._transferir()
        ayer = (self.hoy - timedelta(days=1)).isoformat()
        anteayer = (self.hoy - timedelta(days=2)).isoformat()
        response = self.client.get(f'/api/admin/transferencias-cuentas/?desde={anteayer}&hasta={ayer}')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['transferencias'], [])

    def test_get_filtra_por_id(self):
        self._transferir()
        primera_id = VGTransferenciaCuenta.objects.get().id
        self._transferir(concepto='Otra transferencia')

        response = self.client.get(f'/api/admin/transferencias-cuentas/?id={primera_id}')
        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()
        self.assertEqual(len(payload['transferencias']), 1)
        self.assertEqual(payload['transferencias'][0]['id'], primera_id)

    def test_get_filtra_por_cuenta_como_origen_o_destino(self):
        self._transferir()  # Zelle Test -> Binance Test
        self._transferir(
            cuenta_origen_id=self.banesco.id, cuenta_destino_id=self.zelle.id,
            monto_origen='400.00', monto_destino='10.00', tasa_cambio='40.0000',
        )  # Banesco Test -> Zelle Test

        response = self.client.get(f'/api/admin/transferencias-cuentas/?cuenta_id={self.binance.id}')
        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()
        self.assertEqual(len(payload['transferencias']), 1)
        self.assertEqual(payload['transferencias'][0]['cuenta_destino_nombre'], 'Binance Test')

        # Zelle Test participa como origen en una y como destino en la otra —
        # el filtro por cuenta debe encontrar las dos.
        response_zelle = self.client.get(f'/api/admin/transferencias-cuentas/?cuenta_id={self.zelle.id}')
        self.assertEqual(len(response_zelle.json()['transferencias']), 2)


class ReporteMovimientoProductosTests(TestCase):
    """
    El reporte de movimiento de productos NO agrega ventas — cada linea de
    pedido pagada es su propia fila en la seccion de su producto. Cobra los
    pedidos a traves del endpoint real /api/pedidos/cobro/ (igual criterio
    que PedidoCobroInventoryDeductionTests) para probar contra datos reales,
    no solo contra un lookup aislado.
    """

    def setUp(self):
        self.admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.admin = VGUsuario.objects.create_superuser(
            username='movimiento_admin', password='claveAdmin123', cedula='90000006',
            email='movimiento_admin@sevens.test', id_role=self.admin_role,
        )
        self.client.force_login(self.admin)
        self.categoria_entradas = VGCategoriaProducto.objects.create(nombre='Entradas')
        self.categoria_fuertes = VGCategoriaProducto.objects.create(nombre='Platos fuertes')
        self.metodo_pago, _ = VGMetodoPago.objects.get_or_create(
            nombre='Efectivo', defaults={'es_efectivo': True},
        )
        self.tequenos = VGProducto.objects.create(
            nombre='Tequeños', categoria=self.categoria_entradas, precio_venta='4.00', disponible=True,
        )
        self.carne = VGProducto.objects.create(
            nombre='Carne a la parrilla', categoria=self.categoria_fuertes, precio_venta='10.00',
            disponible=True, venta_por_peso=True,
        )
        self.hoy = timezone.localdate()

    def _crear_pedido_pagado(self, lineas, estado_inicial='entregado'):
        """lineas: [(producto, cantidad, peso_gramos|None)] — cobra via el endpoint real de cobro."""
        pedido = VGPedido.objects.create(
            usuario=self.admin, tipo_pedido='local', estado=estado_inicial, subtotal='0', total='0',
        )
        for producto, cantidad, peso in lineas:
            VGDetallePedido.objects.create(
                pedido=pedido, producto=producto, cantidad=cantidad, precio_unitario='1.00',
                peso_gramos=peso, estado='entregado',
            )
        response = self.client.post(
            '/api/pedidos/cobro/',
            data=json.dumps({'pedido_ids': [pedido.id], 'cliente_cedula': '12345678', 'cliente_nombre': 'Cliente Prueba'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 201, response.content)
        return pedido

    def _reporte(self, desde=None, hasta=None):
        query = {}
        if desde:
            query['desde'] = desde
        if hasta:
            query['hasta'] = hasta
        response = self.client.get('/api/admin/reportes/movimiento-productos/', data=query)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_producto_por_unidad_muestra_cada_venta_como_fila_separada(self):
        for _ in range(5):
            self._crear_pedido_pagado([(self.tequenos, 1, None)])

        payload = self._reporte(self.hoy.isoformat(), self.hoy.isoformat())
        grupo = next(p for p in payload['productos'] if p['producto_id'] == self.tequenos.id)
        self.assertEqual(len(grupo['filas']), 5)
        self.assertEqual(grupo['total_cantidad'], '5.00')
        self.assertEqual(grupo['unidad'], 'unidad')
        # Las filas van en orden cronologico (la mas vieja primero).
        fechas = [fila['fecha_hora'] for fila in grupo['filas']]
        self.assertEqual(fechas, sorted(fechas))

    def test_producto_por_peso_muestra_el_peso_exacto_de_cada_venta_y_suma_correcto(self):
        self._crear_pedido_pagado([(self.carne, 1, Decimal('250.00'))])
        self._crear_pedido_pagado([(self.carne, 1, Decimal('500.00'))])

        payload = self._reporte(self.hoy.isoformat(), self.hoy.isoformat())
        grupo = next(p for p in payload['productos'] if p['producto_id'] == self.carne.id)
        self.assertEqual(len(grupo['filas']), 2)
        # Cada fila trae SU PROPIO peso exacto — nunca un promedio.
        self.assertEqual({fila['peso_gramos'] for fila in grupo['filas']}, {'250.00', '500.00'})
        self.assertEqual(grupo['unidad'], 'kg')
        self.assertEqual(grupo['total_cantidad'], '0.75')

    def test_fila_muestra_el_codigo_de_nota_de_entrega_o_guion_si_no_tiene(self):
        pedido_con_nota = self._crear_pedido_pagado([(self.tequenos, 1, None)])
        nota = VGNotaEntrega.objects.get(pedidos=pedido_con_nota)

        # Un pedido pagado sin nota de entrega (dato historico/de borde) no
        # debe romper el reporte — la fila debe traer None, no un error.
        pedido_sin_nota = VGPedido.objects.create(
            usuario=self.admin, tipo_pedido='local', estado='pagado', subtotal='4.00', total='4.00',
        )
        VGDetallePedido.objects.create(
            pedido=pedido_sin_nota, producto=self.tequenos, cantidad=1, precio_unitario='4.00', estado='entregado',
        )

        payload = self._reporte(self.hoy.isoformat(), self.hoy.isoformat())
        grupo = next(p for p in payload['productos'] if p['producto_id'] == self.tequenos.id)
        codigos_por_pedido = {fila['pedido_id']: fila['nota_entrega_codigo'] for fila in grupo['filas']}
        self.assertEqual(codigos_por_pedido[pedido_con_nota.id], nota.codigo)
        self.assertIsNone(codigos_por_pedido[pedido_sin_nota.id])

    def test_rango_por_defecto_es_solo_hoy(self):
        self._crear_pedido_pagado([(self.tequenos, 1, None)])

        pedido_ayer = VGPedido.objects.create(
            usuario=self.admin, tipo_pedido='local', estado='pagado', subtotal='4.00', total='4.00',
        )
        VGDetallePedido.objects.create(
            pedido=pedido_ayer, producto=self.tequenos, cantidad=1, precio_unitario='4.00', estado='entregado',
        )
        VGPedido.objects.filter(pk=pedido_ayer.pk).update(fecha_creacion=timezone.now() - timedelta(days=1))

        response = self.client.get('/api/admin/reportes/movimiento-productos/')
        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()
        self.assertEqual(payload['desde'], self.hoy.isoformat())
        self.assertEqual(payload['hasta'], self.hoy.isoformat())
        grupo = next(p for p in payload['productos'] if p['producto_id'] == self.tequenos.id)
        self.assertEqual(len(grupo['filas']), 1)

    def test_secciones_ordenadas_de_mayor_a_menor_movimiento(self):
        for _ in range(3):
            self._crear_pedido_pagado([(self.tequenos, 1, None)])
        self._crear_pedido_pagado([(self.carne, 1, Decimal('100.00'))])

        payload = self._reporte(self.hoy.isoformat(), self.hoy.isoformat())
        nombres = [producto['nombre'] for producto in payload['productos']]
        self.assertEqual(nombres[0], 'Tequeños')


class ReporteMargenGananciaDetalleTests(TestCase):
    """
    El reporte de margen de ganancia detallado debe mostrar el ingreso y el
    costo CONGELADOS de cada venta, nunca recalculados con los precios o
    costos de HOY — ver reporte_margen_ganancia_view (api_views.py).
    Cobra a traves del endpoint real /api/pedidos/cobro/ (que es quien
    congela VGDetallePedido.costo_unitario_venta al cobrar, ver
    _snapshot_costo_venta_detalles) para probar contra el mecanismo real,
    no contra un valor puesto a mano.
    """

    def setUp(self):
        self.admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.admin = VGUsuario.objects.create_superuser(
            username='margen_admin', password='claveAdmin123', cedula='90000007',
            email='margen_admin@sevens.test', id_role=self.admin_role,
        )
        self.client.force_login(self.admin)
        self.categoria = VGCategoriaProducto.objects.create(nombre='Platos fuertes')
        self.metodo_pago, _ = VGMetodoPago.objects.get_or_create(
            nombre='Efectivo', defaults={'es_efectivo': True},
        )
        self.carne = VGIngrediente.objects.create(
            nombre='Carne', unidad_medida='g', stock_actual='100000', costo_unitario='0.02',
        )
        self.bistec = VGProducto.objects.create(
            nombre='Bistec', categoria=self.categoria, precio_venta='10.00', disponible=True,
        )
        VGRecetaProducto.objects.create(producto=self.bistec, ingrediente=self.carne, cantidad_requerida='150.000')
        self.hoy = timezone.localdate()

    def _crear_pedido_pagado(self, producto, precio_unitario):
        pedido = VGPedido.objects.create(
            usuario=self.admin, tipo_pedido='local', estado='entregado', subtotal='0', total='0',
        )
        VGDetallePedido.objects.create(
            pedido=pedido, producto=producto, cantidad=1, precio_unitario=precio_unitario, estado='entregado',
        )
        response = self.client.post(
            '/api/pedidos/cobro/',
            data=json.dumps({'pedido_ids': [pedido.id], 'cliente_cedula': '12345678', 'cliente_nombre': 'Cliente Prueba'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 201, response.content)
        # El cobro deja la nota de entrega pendiente de pago; el reporte solo cuenta ventas cobradas (notas
        # pagadas o abonadas), asi que se marca pagada como si ya se hubiera abonado todo.
        VGNotaEntrega.objects.filter(pedidos=pedido).update(estado='pagada', saldo_pendiente=0)
        return pedido

    def _reporte(self):
        response = self.client.get(
            '/api/admin/reportes/margen-ganancia/',
            data={'desde': self.hoy.isoformat(), 'hasta': self.hoy.isoformat()},
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def _fila(self, payload, pedido_id):
        grupo = next(p for p in payload['secciones'] if p['producto_id'] == self.bistec.id)
        return next(f for f in grupo['filas'] if f['pedido_id'] == pedido_id)

    def test_ingreso_y_costo_quedan_congelados_aunque_cambien_despues(self):
        pedido = self._crear_pedido_pagado(self.bistec, '10.00')

        detalle = VGDetallePedido.objects.get(pedido=pedido)
        self.assertEqual(detalle.costo_unitario_venta, Decimal('3.00'))  # 150g x $0.02/g

        # Cambia el precio de venta actual del producto Y el costo actual del
        # ingrediente — si el reporte recalculara con cualquiera de los dos,
        # esta prueba lo detecta.
        self.bistec.precio_venta = Decimal('999.00')
        self.bistec.save(update_fields=['precio_venta'])
        self.carne.costo_unitario = Decimal('5.00')
        self.carne.save(update_fields=['costo_unitario'])

        payload = self._reporte()
        fila = self._fila(payload, pedido.id)
        self.assertEqual(fila['ingreso'], '10.00')
        self.assertEqual(fila['costo'], '3.00')
        self.assertEqual(fila['ganancia_monto'], '7.00')
        self.assertFalse(fila['costo_estimado'])

    def test_venta_sin_costo_congelado_cae_a_costo_estimado(self):
        pedido = self._crear_pedido_pagado(self.bistec, '10.00')
        # Simula una venta vieja de antes de que existiera el snapshot de costo.
        VGDetallePedido.objects.filter(pedido=pedido).update(costo_unitario_venta=None)

        # El costo ACTUAL de la receta en este momento: 150g x $0.02/g = $3.00.
        payload = self._reporte()
        fila = self._fila(payload, pedido.id)
        self.assertTrue(fila['costo_estimado'])
        self.assertEqual(fila['costo'], '3.00')

        grupo = next(p for p in payload['secciones'] if p['producto_id'] == self.bistec.id)
        self.assertTrue(grupo['tiene_costo_estimado'])

    def test_seccion_marca_estimado_solo_en_la_fila_que_corresponde(self):
        pedido_real = self._crear_pedido_pagado(self.bistec, '10.00')
        pedido_estimado = self._crear_pedido_pagado(self.bistec, '10.00')
        VGDetallePedido.objects.filter(pedido=pedido_estimado).update(costo_unitario_venta=None)

        payload = self._reporte()
        fila_real = self._fila(payload, pedido_real.id)
        fila_estimada = self._fila(payload, pedido_estimado.id)
        self.assertFalse(fila_real['costo_estimado'])
        self.assertTrue(fila_estimada['costo_estimado'])

        grupo = next(p for p in payload['secciones'] if p['producto_id'] == self.bistec.id)
        self.assertTrue(grupo['tiene_costo_estimado'])
        self.assertEqual(len(grupo['filas']), 2)
        # Los totales de la seccion siguen sumando bien aunque mezcle fuentes.
        self.assertEqual(grupo['total_ingreso'], '20.00')
        self.assertEqual(grupo['total_costo'], '6.00')

    def test_rango_por_defecto_es_solo_hoy(self):
        pedido = self._crear_pedido_pagado(self.bistec, '10.00')
        # El rango se filtra por la fecha de emision de la nota (la del cobro): una nota de ayer no entra hoy.
        VGNotaEntrega.objects.filter(pedidos=pedido).update(fecha_emision=timezone.now() - timedelta(days=1))

        response = self.client.get('/api/admin/reportes/margen-ganancia/')
        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()
        self.assertEqual(payload['desde'], self.hoy.isoformat())
        self.assertEqual(payload['hasta'], self.hoy.isoformat())
        self.assertEqual(payload['secciones'], [])


class ReporteFlujoBancoTests(TestCase):
    """
    El reporte de flujo de banco diario debe agrupar cada salida por su
    fecha REAL, resuelta distinto segun el tipo de movimiento — ver
    reportes._movimientos_banco_mes. Usa un mes FIJO (no "el actual") para
    que la prueba no dependa de en que dia del mes corra el test.
    """

    def setUp(self):
        self.admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.admin = VGUsuario.objects.create_superuser(
            username='flujo_admin', password='claveAdmin123', cedula='90000008',
            email='flujo_admin@sevens.test', id_role=self.admin_role,
        )
        self.client.force_login(self.admin)
        self.banco = VGMetodoPago.objects.create(nombre='Banesco Flujo', moneda='VES')
        self.categoria_gasto = VGCategoriaGasto.objects.create(nombre='Servicios Flujo')
        self.anio = 2026
        self.mes = 6

    def _reporte(self):
        response = self.client.get('/api/admin/reportes/flujo-banco/', data={
            'anio': self.anio, 'mes': self.mes, 'metodo_pago_ids': str(self.banco.id),
        })
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def _detalle(self, fecha, tipo):
        response = self.client.get('/api/admin/reportes/flujo-banco/detalle/', data={
            'fecha': fecha.isoformat(), 'tipo': tipo, 'metodo_pago_ids': str(self.banco.id),
        })
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_gasto_se_agrupa_por_fecha_manual_no_por_fecha_de_creacion_del_abono(self):
        fecha_real = date(self.anio, self.mes, 5)
        gasto = VGGasto.objects.create(
            categoria=self.categoria_gasto, descripcion='Luz atrasada', monto=Decimal('80.00'),
            saldo_pendiente=Decimal('80.00'), fecha_gasto=fecha_real,
        )
        # El abono se registra HOY (fecha_pago, automatica) pero el analista eligio
        # como fecha del pago el dia real (fecha_abono) — simula cargar un gasto
        # atrasado varios dias despues de que paso de verdad.
        VGAbonoGasto.objects.create(gasto=gasto, monto=Decimal('80.00'), metodo_pago=self.banco, fecha_abono=fecha_real)

        payload = self._reporte()
        dia = next(d for d in payload['dias'] if d['fecha'] == fecha_real.isoformat())
        self.assertEqual(dia['salida'], '80.00')

        detalle = self._detalle(fecha_real, 'salida')
        self.assertEqual(len(detalle['movimientos']), 1)
        self.assertIsNone(detalle['movimientos'][0]['hora'])  # sin hora real que mostrar

    def test_compra_con_abonos_parciales_en_fechas_distintas_genera_dos_salidas_separadas(self):
        compra = VGCompra.objects.create(
            proveedor_nombre='Proveedor Flujo', estado='recibido',
            total=Decimal('1000.00'), saldo_pendiente=Decimal('1000.00'),
        )
        abono1 = VGAbonoCompra.objects.create(compra=compra, monto=Decimal('500.00'), metodo_pago=self.banco)
        abono2 = VGAbonoCompra.objects.create(compra=compra, monto=Decimal('500.00'), metodo_pago=self.banco)

        # Forzamos el timestamp de cada abono a su propia fecha real de pago
        # (fecha_pago es auto_now_add, normalmente no editable a mano).
        VGAbonoCompra.objects.filter(pk=abono1.pk).update(
            fecha_pago=timezone.make_aware(datetime(self.anio, self.mes, 5, 10, 0)),
            fecha_abono=date(self.anio, self.mes, 5),
        )
        VGAbonoCompra.objects.filter(pk=abono2.pk).update(
            fecha_pago=timezone.make_aware(datetime(self.anio, self.mes, 12, 15, 0)),
            fecha_abono=date(self.anio, self.mes, 12),
        )

        payload = self._reporte()
        dia5 = next(d for d in payload['dias'] if d['fecha'] == date(self.anio, self.mes, 5).isoformat())
        dia12 = next(d for d in payload['dias'] if d['fecha'] == date(self.anio, self.mes, 12).isoformat())
        self.assertEqual(dia5['salida'], '500.00')
        self.assertEqual(dia12['salida'], '500.00')

        # La fecha de la FACTURA (hoy, VGCompra.fecha_compra es auto_now_add)
        # no agrupa nada — cada abono vive en su propia fecha real.
        detalle_dia5 = self._detalle(date(self.anio, self.mes, 5), 'salida')
        self.assertEqual(len(detalle_dia5['movimientos']), 1)
        self.assertEqual(detalle_dia5['movimientos'][0]['monto_usd'], '500.00')

    def test_total_del_dia_coincide_con_el_detalle_en_el_limite_de_medianoche(self):
        pedido = VGPedido.objects.create(
            usuario=self.admin, tipo_pedido='local', estado='pagado', subtotal='0', total='0',
        )
        pago = VGPago.objects.create(
            pedido=pedido, monto=Decimal('120.00'), metodo_pago=self.banco, estado='completado',
        )
        VGPago.objects.filter(pk=pago.pk).update(
            fecha_pago=timezone.make_aware(datetime(self.anio, self.mes, 5, 23, 59, 59)),
        )

        payload = self._reporte()
        dia5 = next(d for d in payload['dias'] if d['fecha'] == date(self.anio, self.mes, 5).isoformat())
        detalle = self._detalle(date(self.anio, self.mes, 5), 'entrada')
        suma_detalle = sum((Decimal(m['monto_usd']) for m in detalle['movimientos']), Decimal('0'))
        self.assertEqual(Decimal(dia5['entrada']), suma_detalle)
        self.assertEqual(dia5['entrada'], '120.00')

    def test_movimiento_ves_usa_tasa_congelada_no_la_tasa_bcv_actual(self):
        pedido = VGPedido.objects.create(
            usuario=self.admin, tipo_pedido='local', estado='pagado', subtotal='0', total='0',
        )
        pago = VGPago.objects.create(
            pedido=pedido, monto=Decimal('10.00'), metodo_pago=self.banco, estado='completado',
            tasa_cambio_referencia=Decimal('40.0000'),
        )
        VGPago.objects.filter(pk=pago.pk).update(
            fecha_pago=timezone.make_aware(datetime(self.anio, self.mes, 8, 12, 0)),
        )

        # La tasa BCV "oficial" cambia DESPUES de la venta.
        VGTasaCambio.objects.update_or_create(
            fecha=timezone.localdate(), defaults={'tasa': Decimal('999.0000'), 'fuente': 'BCV'},
        )

        payload = self._reporte()
        dia8 = next(d for d in payload['dias'] if d['fecha'] == date(self.anio, self.mes, 8).isoformat())
        self.assertEqual(dia8['entrada_local'], '400.00')  # 10 x 40 (congelada), nunca 10 x 999

        detalle = self._detalle(date(self.anio, self.mes, 8), 'entrada')
        self.assertEqual(detalle['movimientos'][0]['monto_local'], '400.00')

    def test_endpoint_rechaza_cuentas_de_moneda_mixta(self):
        cuenta_usd = VGMetodoPago.objects.create(nombre='Zelle Flujo', moneda='USD')
        response = self.client.get('/api/admin/reportes/flujo-banco/', data={
            'anio': self.anio, 'mes': self.mes,
            'metodo_pago_ids': f'{self.banco.id},{cuenta_usd.id}',
        })
        self.assertEqual(response.status_code, 400)

    def test_pdf_agrupa_el_banco_y_distingue_fecha_contable_del_registro(self):
        self.banco.cuenta_bancaria = 'Banesco'
        self.banco.save(update_fields=['cuenta_bancaria'])
        pago_movil = VGMetodoPago.objects.create(nombre='Pago móvil Banesco', cuenta_bancaria='Banesco', moneda='VES')
        otro_banco = VGMetodoPago.objects.create(nombre='Otro banco', moneda='VES')
        pedido = VGPedido.objects.create(
            usuario=self.admin, tipo_pedido='local', estado='pagado', subtotal='0', total='0',
        )
        for metodo, momento, monto_bs in (
            (self.banco, datetime(2026, 5, 30, 9), '1000.00'),
            (pago_movil, datetime(2026, 6, 1, 9, 18, 27), '300.01'),
            (otro_banco, datetime(2026, 6, 1, 10), '900.00'),
            (self.banco, datetime(2026, 6, 3, 10), '800.00'),
        ):
            pago = VGPago.objects.create(
                pedido=pedido, metodo_pago=metodo, estado='completado', monto='5.00',
                tasa_cambio_referencia='40.0000', monto_bs_original=monto_bs,
            )
            VGPago.objects.filter(pk=pago.pk).update(fecha_pago=timezone.make_aware(momento))
        gasto = VGGasto.objects.create(
            categoria=self.categoria_gasto, descripcion='Reparación', monto='2.00',
            saldo_pendiente='0', fecha_gasto=date(2026, 5, 31),
        )
        abono = VGAbonoGasto.objects.create(
            gasto=gasto, metodo_pago=self.banco, monto='2.00',
            fecha_abono=date(2026, 5, 31), tasa_cambio_referencia='40.0000',
        )
        registrado = timezone.make_aware(datetime(2026, 6, 4, 16, 35, 42))
        VGAbonoGasto.objects.filter(pk=abono.pk).update(fecha_pago=registrado)

        from sevens.reportes_pdf_views import generar_pdf_flujo_banco

        with patch('sevens.reportes_pdf_views.generar_pdf_flujo_banco', wraps=generar_pdf_flujo_banco) as render:
            response = self.client.get('/api/admin/reportes/flujo-banco/pdf/', data={
                'desde': '2026-05-31', 'hasta': '2026-06-02', 'metodo_pago_id': pago_movil.id,
            })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b'%PDF-'))
        self.assertIn('flujo-bancario-banesco-2026-05-31-al-2026-06-02.pdf', response['Content-Disposition'])

        flujo = render.call_args.args[3]
        salida, entrada = flujo['movimientos']
        self.assertEqual(salida['fecha'], date(2026, 5, 31))
        self.assertEqual(salida['registrado_en'], registrado)
        self.assertEqual(entrada['metodo_pago'], pago_movil.nombre)
        self.assertEqual(flujo['entrada'], Decimal('300.01'))
        self.assertEqual(flujo['salida'], Decimal('80.00'))
        self.assertEqual(flujo['neto'], Decimal('220.01'))
        self.assertEqual(flujo['saldo_inicial'], Decimal('1000.00'))
        self.assertEqual(flujo['saldo_final'], Decimal('1220.01'))

    def test_pdf_rechaza_fechas_invertidas_y_requiere_sesion(self):
        url = '/api/admin/reportes/flujo-banco/pdf/'
        filtros = {'desde': '2026-06-02', 'hasta': '2026-06-01', 'metodo_pago_id': self.banco.id}
        self.assertEqual(self.client.get(url, filtros).status_code, 400)
        self.client.logout()
        self.assertEqual(self.client.get(url, filtros).status_code, 401)


class IngresoNoFacturadoTests(TestCase):
    """
    Tercer tipo de VGIngresoExtra ('ingreso_no_facturado'): dinero que entra a
    una cuenta sin pasar por un cobro de venta. Reusa el mismo endpoint de
    propina/pago_extra (ingresos_extra_view) — la unica diferencia de
    validacion es que la descripcion es obligatoria para este tipo.
    """

    def setUp(self):
        self.admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.admin = VGUsuario.objects.create_superuser(
            username='ingreso_admin', password='claveAdmin123', cedula='90000009',
            email='ingreso_admin@sevens.test', id_role=self.admin_role,
        )
        self.client.force_login(self.admin)
        self.cuenta_usd = VGMetodoPago.objects.create(nombre='Zelle Ingreso', moneda='USD')
        self.cuenta_ves = VGMetodoPago.objects.create(nombre='Pago Movil Ingreso', moneda='VES')

    def _registrar(self, **overrides):
        body = {
            'tipo': 'ingreso_no_facturado', 'monto': '100', 'metodo_pago_id': self.cuenta_usd.id,
            'descripcion': 'Deposito de un socio',
        }
        body.update(overrides)
        return self.client.post(
            '/api/contabilidad/ingresos-extra/', data=json.dumps(body), content_type='application/json',
        )

    def test_rechaza_sin_descripcion(self):
        response = self._registrar(descripcion='')
        self.assertEqual(response.status_code, 400)
        self.assertIn('descripción', response.json()['message'].lower())
        self.assertFalse(VGIngresoExtra.objects.exists())

    def test_crea_con_descripcion(self):
        response = self._registrar()
        self.assertEqual(response.status_code, 201, response.content)
        ingreso = VGIngresoExtra.objects.get()
        self.assertEqual(ingreso.tipo, 'ingreso_no_facturado')
        self.assertEqual(ingreso.descripcion, 'Deposito de un socio')

    def test_propina_sigue_sin_exigir_descripcion(self):
        response = self._registrar(tipo='propina', descripcion='')
        self.assertEqual(response.status_code, 201, response.content)

    def test_monto_en_cuenta_ves_se_reconstruye_exacto_con_tasa_congelada(self):
        _set_tasa_actual('40.0000')
        response = self._registrar(metodo_pago_id=self.cuenta_ves.id, monto='4000.00')
        self.assertEqual(response.status_code, 201, response.content)
        ingreso = VGIngresoExtra.objects.get()
        self.assertIsNotNone(ingreso.tasa_cambio_referencia)

        # La tasa "oficial" cambia DESPUES de registrar.
        _set_tasa_actual('999.0000')

        reconstruido = (ingreso.monto * ingreso.tasa_cambio_referencia).quantize(Decimal('0.01'))
        self.assertEqual(reconstruido, Decimal('4000.00'))

    def test_saldo_de_la_cuenta_sube_exactamente_ese_monto(self):
        hoy = timezone.localdate().isoformat()
        antes = self.client.get(f'/api/admin/reportes/disponibilidad-cuentas/?fecha={hoy}').json()
        saldo_antes = Decimal(next(c for c in antes['cuentas'] if c['id'] == self.cuenta_usd.id)['saldo_disponible'])

        self._registrar(monto='250.00')

        despues = self.client.get(f'/api/admin/reportes/disponibilidad-cuentas/?fecha={hoy}').json()
        saldo_despues = Decimal(next(c for c in despues['cuentas'] if c['id'] == self.cuenta_usd.id)['saldo_disponible'])
        self.assertEqual(saldo_despues - saldo_antes, Decimal('250.00'))

    def test_aparece_en_flujo_de_banco_diario_con_su_descripcion(self):
        self._registrar(descripcion='Reembolso de proveedor')
        hoy = timezone.localdate()
        response = self.client.get('/api/admin/reportes/flujo-banco/', data={
            'anio': hoy.year, 'mes': hoy.month, 'metodo_pago_ids': str(self.cuenta_usd.id),
        })
        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()
        dia = next(d for d in payload['dias'] if d['fecha'] == hoy.isoformat())
        self.assertEqual(dia['entrada'], '100.00')

        detalle = self.client.get('/api/admin/reportes/flujo-banco/detalle/', data={
            'fecha': hoy.isoformat(), 'tipo': 'entrada', 'metodo_pago_ids': str(self.cuenta_usd.id),
        })
        movimiento = detalle.json()['movimientos'][0]
        self.assertEqual(movimiento['origen'], 'Ingreso no facturado')
        self.assertEqual(movimiento['referencia'], 'Reembolso de proveedor')

    def test_historial_filtra_por_rango_y_cuenta(self):
        self._registrar(descripcion='Uno')
        self._registrar(metodo_pago_id=self.cuenta_ves.id, monto='1000', descripcion='Dos')
        # Un registro del mes pasado no debe aparecer en el default (mes actual).
        fuera = VGIngresoExtra.objects.create(
            tipo='ingreso_no_facturado', monto=Decimal('10'), descripcion='Viejo', metodo_pago=self.cuenta_usd,
        )
        mes_pasado = timezone.localdate().replace(day=1) - timedelta(days=1)
        VGIngresoExtra.objects.filter(pk=fuera.pk).update(
            fecha_creacion=timezone.make_aware(datetime.combine(mes_pasado, datetime.min.time())),
        )

        response = self.client.get('/api/admin/ingresos-no-facturados/')
        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()
        self.assertEqual(len(payload['ingresos']), 2)

        response_filtrado = self.client.get(
            '/api/admin/ingresos-no-facturados/', data={'metodo_pago_id': self.cuenta_usd.id},
        )
        payload_filtrado = response_filtrado.json()
        self.assertEqual(len(payload_filtrado['ingresos']), 1)
        self.assertEqual(payload_filtrado['ingresos'][0]['descripcion'], 'Uno')


class NotaEntregaCobroFlujoTests(TestCase):
    """
    Flujo rehecho de nota de entrega y cobro: cliente obligatorio al emitir,
    método elegido al cobrar, notas de cobro (COB-xxxxxx) y NC en bolívares.
    Todo a través de los endpoints reales.
    """

    def setUp(self):
        from sevens.models import VGImpresoraCaja
        self.admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.admin = VGUsuario.objects.create_superuser(
            username='cobro_admin', password='claveAdmin123', cedula='90000099',
            email='cobro_admin@sevens.test', id_role=self.admin_role,
        )
        self.client.force_login(self.admin)
        self.efectivo, _ = VGMetodoPago.objects.get_or_create(
            nombre='Efectivo USD', defaults={'es_efectivo': True, 'moneda': 'USD'},
        )
        self.pagomovil = VGMetodoPago.objects.create(nombre='Pago movil test', es_efectivo=False, moneda='VES')
        self.binance = VGMetodoPago.objects.create(nombre='Binance test', es_efectivo=False, moneda='USD')
        self.categoria = VGCategoriaProducto.objects.create(nombre='Cat cobro')
        self.producto = VGProducto.objects.create(
            nombre='Plato cobro', categoria=self.categoria, precio_venta='10.00', disponible=True,
        )
        _set_tasa_actual(250)
        self.VGImpresoraCaja = VGImpresoraCaja

    def _pedido(self, precio='10.00'):
        pedido = VGPedido.objects.create(
            usuario=self.admin, tipo_pedido='local', estado='entregado', subtotal='0', total='0',
        )
        VGDetallePedido.objects.create(
            pedido=pedido, producto=self.producto, cantidad=1, precio_unitario=precio, estado='entregado',
        )
        VGPedido.objects.filter(pk=pedido.pk).update(subtotal=precio, total=precio)
        pedido.refresh_from_db()
        return pedido

    def _emitir(self, pedido, **extra):
        body = {'pedido_ids': [pedido.id], 'cliente_cedula': '12345678', 'cliente_nombre': 'Ana'}
        body.update(extra)
        return self.client.post('/api/pedidos/cobro/', data=json.dumps(body), content_type='application/json')

    def _abonar(self, nota_id, metodo, monto, referencia='', confirmar=False):
        return self.client.post(
            f'/api/notas-entrega/{nota_id}/abonos/',
            data=json.dumps({
                'monto': str(monto), 'metodo_pago_id': metodo.id, 'referencia': referencia,
                'confirmar_cambio_metodo': confirmar,
            }),
            content_type='application/json',
        )

    def _anular_cobro(self, nota_id, pago_id, password='claveAdmin123'):
        return self.client.post(
            f'/api/notas-entrega/{nota_id}/abonos/{pago_id}/anular/',
            data={'autorizador_username': self.admin.username, 'autorizador_password': password},
            content_type='application/json',
        )

    def test_efectivo_usd_acepta_saldo_redondeado_pero_no_otro_centavo(self):
        _set_tasa_actual(10000)
        nota_id = self._emitir(self._pedido('100.00')).json()['nota_entrega']['id']
        parcial = self._abonar(nota_id, self.pagomovil, '997116.47', 'parcial')
        self.assertEqual(parcial.status_code, 201, parcial.content)
        nota = VGNotaEntrega.objects.get(pk=nota_id)
        self.assertEqual(nota.saldo_pendiente, Decimal('0.288353'))

        exceso = self._abonar(nota_id, self.efectivo, '0.30', confirmar=True)
        self.assertEqual(exceso.status_code, 400, exceso.content)
        self.assertIn('excede el saldo', exceso.json()['message'])
        cierre = self._abonar(nota_id, self.efectivo, '0.29', confirmar=True)
        self.assertEqual(cierre.status_code, 201, cierre.content)
        nota.refresh_from_db()
        self.assertEqual(nota.estado, 'pagada')
        self.assertEqual(nota.saldo_pendiente, Decimal('0'))
        self.assertEqual(VGPago.objects.get(nota_entrega=nota, metodo_pago=self.efectivo).monto, Decimal('0.29'))

    def test_anula_solo_el_cobro_elegido_y_recupera_la_disponibilidad_exacta(self):
        from sevens.reportes import disponibilidad_por_cuenta

        _set_tasa_actual(50000)
        nota_base = self._emitir(self._pedido()).json()['nota_entrega']['id']
        self.assertEqual(self._abonar(nota_base, self.pagomovil, '10000', 'base').status_code, 201)
        nota_id = self._emitir(self._pedido()).json()['nota_entrega']['id']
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
        nota_id = self._emitir(self._pedido(precio='20')).json()['nota_entrega']['id']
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

    def test_emision_informa_si_la_nota_de_entrega_no_se_pudo_imprimir(self):
        from unittest.mock import patch

        pedido = self._pedido()
        motivo = 'No se pudo conectar al servidor LPD 192.168.1.20:515 (cola "Caja"): timeout.'
        with patch('sevens.api_views.imprimir_nota_entrega_caja', return_value=(False, motivo)) as imprimir:
            response = self._emitir(pedido)

        self.assertEqual(response.status_code, 201, response.content)
        self.assertFalse(response.json()['impreso'])
        self.assertEqual(response.json()['motivo_no_impreso'], motivo)
        self.assertTrue(VGNotaEntrega.objects.filter(pk=response.json()['nota_entrega']['id']).exists())
        imprimir.assert_called_once()

    def test_error_lpd_cola_no_reconocida_identifica_el_nombre_que_hay_que_corregir(self):
        from unittest.mock import MagicMock, patch
        from sevens.impresion_lpd import LpdError, enviar_trabajo_lpd

        sock = MagicMock()
        sock.__enter__.return_value = sock
        sock.recv.return_value = b'\x01'
        with patch('sevens.impresion_lpd.socket.create_connection', return_value=sock):
            with self.assertRaisesRegex(
                LpdError,
                'no reconoce la cola compartida "Caja_Recepcion".*nombre compartido',
            ):
                enviar_trabajo_lpd('192.168.1.20', 515, 'Caja_Recepcion', b'ticket')

        sock.sendall.assert_called_once_with(b'\x02Caja_Recepcion\n')

    def test_emision_exige_cedula_y_nombre_y_reutiliza_cliente(self):
        p1 = self._pedido()
        r = self._emitir(p1, cliente_cedula='')
        self.assertEqual(r.status_code, 400)
        r = self._emitir(p1, cliente_nombre='')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(VGNotaEntrega.objects.count(), 0)

        r = self._emitir(p1, cliente_apellido='Perez')
        self.assertEqual(r.status_code, 201, r.content)
        nota = VGNotaEntrega.objects.get()
        self.assertEqual(nota.moneda, 'USD')
        self.assertEqual(nota.cliente.nombre, 'Ana')
        self.assertEqual(nota.cliente.apellido, 'Perez')
        self.assertEqual(nota.cliente.tipo_documento, 'V')
        self.assertEqual(r.json()['nota_entrega']['moneda'], 'USD')

        p2 = self._pedido()
        r = self._emitir(p2, cliente_nombre='Otro Nombre', cliente_apellido='X')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(VGCliente.objects.filter(numero_documento='12345678').count(), 1)
        cliente = VGCliente.objects.get(numero_documento='12345678')
        # Cedula ya registrada: se reutiliza el MISMO cliente (nunca se crea otro) y, si la
        # cajera corrigio el nombre/apellido, se actualiza ese registro.
        self.assertEqual((cliente.nombre, cliente.apellido), ('Otro Nombre', 'X'))
        self.assertEqual(VGNotaEntrega.objects.filter(cliente=cliente).count(), 2)

    def test_abonos_numero_cobro_cambio_de_cuenta_y_tickets(self):
        from sevens.impresion_lpd import _build_nota_cobro_bytes
        pedido = self._pedido('10.00')
        self._emitir(pedido)
        nota = VGNotaEntrega.objects.get()
        self.assertEqual(nota.saldo_pendiente, Decimal('10.00'))

        # Primer abono en Bs (1.250 Bs a 250 = $5): no pide confirmación.
        r = self._abonar(nota.id, self.pagomovil, '1250')
        self.assertEqual(r.status_code, 400)  # falta referencia
        r = self._abonar(nota.id, self.pagomovil, '1250', referencia='REF9988')
        self.assertEqual(r.status_code, 201, r.content)
        data = r.json()
        self.assertEqual(data['pago']['codigo_cobro'], 'COB-000001')
        self.assertIn('impreso', data)
        self.assertEqual(Decimal(data['nota_entrega']['saldo_pendiente']), Decimal('5'))

        # Segundo abono con otra cuenta: pide confirmación.
        r = self._abonar(nota.id, self.efectivo, '5')
        self.assertEqual(r.status_code, 409)
        self.assertTrue(r.json()['requiere_confirmacion'])
        r = self._abonar(nota.id, self.efectivo, '5', confirmar=True)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['pago']['codigo_cobro'], 'COB-000002')
        nota.refresh_from_db()
        self.assertEqual(nota.estado, 'pagada')
        self.assertEqual(nota.moneda, 'USD')

        pagos = list(nota.pagos.order_by('numero_cobro'))
        self.assertEqual([p.numero_cobro for p in pagos], [1, 2])
        self.assertEqual(pagos[0].saldo_posterior, Decimal('5'))
        self.assertEqual(pagos[1].saldo_posterior, Decimal('0'))

        t_bs = _build_nota_cobro_bytes(pagos[0]).decode('cp1252')
        for texto in ('NOTA DE COBRO', 'COB-000001', 'Bs. 1.250,00', '250,00', 'REF9988', nota.codigo,
                      'Saldo pendiente: Bs. 1.250,00', 'Ana', 'V-12345678', 'Documento sin efecto fiscal'):
            self.assertIn(texto, t_bs)
        self.assertNotIn('REIMPRESION', t_bs)
        # La nota de cobro no imprime la tasa del dia: solo el monto cobrado.
        self.assertNotIn('Tasa', t_bs)
        t_usd = _build_nota_cobro_bytes(pagos[1], es_reimpresion=True).decode('cp1252')
        self.assertIn('$5.00', t_usd)
        self.assertIn('SALDADA', t_usd)
        self.assertIn('REIMPRESION', t_usd)
        # el abono se cobra en una sola moneda (dolares), pero el detalle de la nota trae el Bs de cada producto
        self.assertIn('MONTO COBRADO: $5.00', t_usd)
        self.assertNotIn('MONTO COBRADO: Bs.', t_usd)
        self.assertIn('DETALLE DE LA NOTA', t_usd)
        self.assertIn('  Bs. 2.500,00', t_usd)

    def test_fiado_dias_anteriores_cobra_a_tasa_de_hoy(self):
        pedido = self._pedido('10.00')
        self._emitir(pedido)
        nota = VGNotaEntrega.objects.get()
        VGNotaEntrega.objects.filter(pk=nota.pk).update(
            fecha_emision=timezone.now() - timedelta(days=3), tasa_cambio_referencia=Decimal('200'),
        )
        _set_tasa_actual(300)
        data = self.client.get(f'/api/notas-entrega/{nota.id}/').json()['nota_entrega']
        self.assertEqual(Decimal(data['tasa_cobro_vigente']), Decimal('300'))
        self.assertEqual(Decimal(data['saldo_pendiente_bs_vigente']), Decimal('3000.00'))
        r = self._abonar(nota.id, self.pagomovil, data['saldo_pendiente_bs_vigente'], referencia='R1')
        self.assertEqual(r.status_code, 201, r.content)
        nota.refresh_from_db()
        self.assertEqual(nota.estado, 'pagada')

    def test_notas_de_credito_en_bolivares(self):
        from sevens.models import VGNotaCredito
        pedido = self._pedido('20.00')
        self._emitir(pedido)
        nota = VGNotaEntrega.objects.get()
        self.assertEqual(self._abonar(nota.id, self.efectivo, '10').status_code, 201)
        VGNotaEntrega.objects.filter(pk=nota.pk).update(tasa_cambio_referencia=Decimal('250'))

        r = self.client.post('/api/devoluciones/', data=json.dumps({
            'documento_tipo': 'nota_entrega', 'documento_id': nota.id, 'motivo': 'otro',
            'tipo_resolucion': 'ajuste_parcial', 'monto_ajuste': '10.00',
            'autorizador_username': 'cobro_admin', 'autorizador_password': 'claveAdmin123',
        }), content_type='application/json')
        self.assertIn(r.status_code, (200, 201), r.content)
        data = r.json()
        self.assertEqual(data['nota_credito']['moneda'], 'VES')
        self.assertEqual(data['nota_credito']['monto_bs'], '2500.00')
        self.assertEqual(VGNotaCredito.objects.get().moneda, 'VES')

        hoy = timezone.localdate().isoformat()
        rep = self.client.get('/api/notas-credito/', data={'desde': hoy, 'hasta': hoy})
        self.assertEqual(rep.status_code, 200, rep.content)
        self.assertEqual(rep.json()['analisis']['total_devuelto_bs'], '2500.00')
        self.assertEqual(rep.json()['notas_credito'][0]['monto_bs'], '2500.00')

    def test_reimprimir_cobro(self):
        pedido = self._pedido('10.00')
        self._emitir(pedido)
        nota = VGNotaEntrega.objects.get()
        r = self._abonar(nota.id, self.efectivo, '4')
        pago_id = r.json()['pago']['id']
        url = f'/api/notas-entrega/{nota.id}/abonos/{pago_id}/reimprimir/'

        r = self.client.post(url)
        self.assertEqual(r.status_code, 502)
        self.assertTrue(r.json()['message'])

        self.VGImpresoraCaja.objects.create(ip='127.0.0.1', puerto=515, cola='caja', activo=True)
        with patch('sevens.impresion_lpd.enviar_trabajo_lpd') as enviar:
            r = self.client.post(url)
        self.assertEqual(r.status_code, 200, r.content)
        enviar.assert_called_once()
        self.assertEqual(self.client.post(f'/api/notas-entrega/{nota.id}/abonos/99999/reimprimir/').status_code, 404)


# ---------------------------------------------------------------------------
# Lotes de punto de venta (POS) — cierre de lotes y acreditacion con un clic
# ---------------------------------------------------------------------------
from datetime import timedelta  # noqa: E402

from django.db import IntegrityError, transaction  # noqa: E402

from sevens import lotes_pos  # noqa: E402
from sevens.models import VGCierreCaja, VGLotePOS, VGPago  # noqa: E402
from sevens.reportes import disponibilidad_por_cuenta, pos_por_cobrar_transitorio, resumen_flujo_banco_mes  # noqa: E402


def flujo_bancario_mensual(anio, mes, banco_clave):
    """Adaptador al formato de Sevens: totales de entrada/salida de los metodos de ese banco en el mes."""
    ids = list(VGMetodoPago.objects.filter(cuenta_bancaria=banco_clave).values_list('id', flat=True))
    dias = resumen_flujo_banco_mes(anio, mes, ids)
    return {
        'dias': [
            {'fecha': d['fecha'], 'entrada': d['entrada'], 'salida': d['salida'], 'entrada_bs': d['entrada_local'], 'salida_bs': d['salida_local']}
            for d in dias
        ],
        'total_entrada': sum((d['entrada'] for d in dias), Decimal('0')),
        'total_salida': sum((d['salida'] for d in dias), Decimal('0')),
    }


class LotesPOSBase(TestCase):
    def setUp(self):
        self.admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.cajera_role, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        self.admin = VGUsuario.objects.create_superuser(
            username='pos_admin', password='claveAdmin123', cedula='91000001',
            email='pos_admin@sevens.test', id_role=self.admin_role,
        )
        self.cajera = VGUsuario.objects.create_user(
            username='pos_cajera', password='claveCajera123', cedula='91000002',
            email='pos_cajera@sevens.test', id_role=self.cajera_role,
        )
        self.hoy = timezone.localdate()
        self.tasa_hoy = _set_tasa_actual('100.0000')
        self.pos = VGMetodoPago.objects.create(
            nombre='Punto Banesco', moneda='VES', cuenta_bancaria='Banesco', es_punto_venta=True,
        )
        self.otro_pos = VGMetodoPago.objects.create(
            nombre='Punto Mercantil', moneda='VES', cuenta_bancaria='Mercantil', es_punto_venta=True,
        )

    def pago(self, monto_usd='100', tasa='100.0000', metodo=None, usuario=None):
        pedido = VGPedido.objects.create(
            usuario=usuario or self.admin, tipo_pedido='local', estado='entregado',
            subtotal=monto_usd, total=monto_usd,
        )
        pago = VGPago.objects.create(
            pedido=pedido, monto=Decimal(monto_usd), metodo_pago=metodo or self.pos,
            estado='completado', tasa_cambio_referencia=Decimal(tasa), creado_por=usuario or self.admin,
        )
        lotes_pos.asignar_pago_a_lote(pago, usuario or self.admin)
        pago.refresh_from_db()
        return pago

    def cerrar(self, lote):
        return lotes_pos.cerrar_lote(lote, self.admin)

    def acreditar(self, lote):
        return lotes_pos.acreditar_lote(lote, self.admin)

    def saldo_banco(self, nombre, fecha=None):
        _cuentas, bancos = disponibilidad_por_cuenta(fecha or self.hoy)
        return next(b for b in bancos if b['nombre'] == nombre)


class LotePOSCicloTests(LotesPOSBase):
    def test_cobro_pos_crea_y_reutiliza_el_lote_abierto(self):
        p1 = self.pago('40')
        p2 = self.pago('60')
        self.assertEqual(p1.lote_pos_id, p2.lote_pos_id)
        lote = VGLotePOS.objects.get(pk=p1.lote_pos_id)
        self.assertEqual(lote.estado, 'abierto')
        self.assertEqual(lote.monto_bruto_usd, Decimal('100.000000'))
        self.assertEqual(lote.monto_bruto_sistema_bs, Decimal('10000.00'))

    def test_metodo_que_no_es_pos_no_genera_lote(self):
        efectivo = VGMetodoPago.objects.create(nombre='Efectivo USD test', es_efectivo=True)
        pago = self.pago('10', metodo=efectivo)
        self.assertIsNone(pago.lote_pos_id)
        self.assertEqual(VGLotePOS.objects.count(), 0)

    def test_no_pueden_existir_dos_lotes_abiertos_del_mismo_metodo(self):
        self.pago('10')
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                VGLotePOS.objects.create(numero=999, metodo_pago=self.pos, fecha_operacion=self.hoy)

    def test_cierre_parcial_el_siguiente_cobro_abre_otro_lote(self):
        primero = self.pago('50').lote_pos
        self.cerrar(primero)
        segundo = self.pago('30').lote_pos
        self.assertNotEqual(primero.pk, segundo.pk)
        primero.refresh_from_db()
        self.assertEqual(primero.estado, 'cerrado')
        self.assertEqual(segundo.estado, 'abierto')
        self.assertEqual(primero.monto_bruto_usd, Decimal('50.000000'))

    def test_no_se_cierra_un_lote_vacio(self):
        pago = self.pago('10')
        pago.estado = 'anulado'
        pago.save(update_fields=['estado'])
        lotes_pos.pago_anulado(pago)
        with self.assertRaises(lotes_pos.LoteError):
            self.cerrar(pago.lote_pos)

    def test_anular_un_pago_recalcula_la_sumatoria_del_lote_abierto(self):
        p1 = self.pago('40')
        p2 = self.pago('60')
        p2.estado = 'anulado'
        p2.save(update_fields=['estado'])
        lotes_pos.pago_anulado(p2)
        lote = VGLotePOS.objects.get(pk=p1.lote_pos_id)
        self.assertEqual(lote.monto_bruto_usd, Decimal('40.000000'))
        self.assertEqual(lote.monto_bruto_sistema_bs, Decimal('4000.00'))

    def test_reabrir_y_anular_exigen_motivo_y_no_aplican_a_acreditados(self):
        lote = self.cerrar(self.pago('10').lote_pos)
        with self.assertRaises(lotes_pos.LoteError):
            lotes_pos.reabrir_lote(lote, self.admin, '')
        lote = lotes_pos.reabrir_lote(lote, self.admin, 'Cierre por error')
        self.assertEqual(lote.estado, 'abierto')
        self.assertIn('Cierre por error', lote.notas)

        lote = self.acreditar(self.cerrar(lote))
        with self.assertRaises(lotes_pos.LoteError):
            lotes_pos.reabrir_lote(lote, self.admin, 'x')
        with self.assertRaises(lotes_pos.LoteError):
            lotes_pos.anular_lote(lote, self.admin, 'x')

    def test_anular_lote_cerrado_mueve_sus_cobros_al_lote_abierto(self):
        cerrado = self.cerrar(self.pago('25').lote_pos)
        lotes_pos.anular_lote(cerrado, self.admin, 'Lote duplicado')
        cerrado.refresh_from_db()
        self.assertEqual(cerrado.estado, 'anulado')
        abierto = VGLotePOS.objects.get(metodo_pago=self.pos, estado='abierto')
        self.assertEqual(abierto.monto_bruto_usd, Decimal('25.000000'))

    def test_cobro_de_lote_cerrado_no_cambia_de_cuenta(self):
        pago = self.pago('10')
        self.cerrar(pago.lote_pos)
        pago.refresh_from_db()
        self.assertIn('lote POS', lotes_pos.validar_cambio_metodo_pago(pago))


class AcreditacionLotePOSTests(LotesPOSBase):
    def test_disponibilidad_solo_suma_cuando_se_acredita_el_lote(self):
        lote = self.pago('100').lote_pos

        # Abierto: nada disponible, todo por acreditar.
        banco = self.saldo_banco('Banesco')
        self.assertEqual(banco['saldo_disponible'], Decimal('0'))
        self.assertEqual(banco['por_acreditar_usd'], Decimal('100.000000'))

        lote = self.cerrar(lote)
        banco = self.saldo_banco('Banesco')
        self.assertEqual(banco['saldo_disponible'], Decimal('0'))
        self.assertEqual(banco['por_acreditar_usd'], Decimal('100.000000'))
        self.assertEqual(len(banco['lotes_por_acreditar']), 1)

        # Un clic: el monto del lote suma completo a la cuenta, en USD y en Bs.
        lote = self.acreditar(lote)
        self.assertEqual(lote.estado, 'acreditado')
        self.assertEqual(lote.fecha_abono_real, self.hoy)
        self.assertEqual(lote.acreditado_por, self.admin)
        banco = self.saldo_banco('Banesco')
        self.assertEqual(banco['saldo_disponible'], Decimal('100.000000'))
        self.assertEqual(banco['saldo_disponible_bs'], Decimal('10000.00'))
        self.assertEqual(banco['por_acreditar_usd'], Decimal('0'))

    def test_solo_se_acredita_un_lote_cerrado_y_una_sola_vez(self):
        lote = self.pago('100').lote_pos
        with self.assertRaises(lotes_pos.LoteError):
            self.acreditar(lote)  # abierto: primero se cierra
        lote = self.acreditar(self.cerrar(lote))
        with self.assertRaises(lotes_pos.LoteError):
            self.acreditar(lote)  # doble clic: no suma dos veces
        self.assertEqual(self.saldo_banco('Banesco')['saldo_disponible'], Decimal('100.000000'))

    def test_acreditado_se_ve_solo_desde_su_fecha(self):
        self.acreditar(self.cerrar(self.pago('100').lote_pos))
        ayer = self.hoy - timedelta(days=1)
        self.assertEqual(self.saldo_banco('Banesco', ayer)['saldo_disponible'], Decimal('0'))
        self.assertEqual(self.saldo_banco('Banesco', self.hoy)['saldo_disponible'], Decimal('100.000000'))

    def test_revertir_acreditacion_quita_el_monto_del_saldo(self):
        lote = self.acreditar(self.cerrar(self.pago('100').lote_pos))
        with self.assertRaises(lotes_pos.LoteError):
            lotes_pos.revertir_acreditacion(lote, self.admin, '')
        lote = lotes_pos.revertir_acreditacion(lote, self.admin, 'Click por error')
        self.assertEqual(lote.estado, 'cerrado')
        self.assertIn('Click por error', lote.notas)
        self.assertEqual(self.saldo_banco('Banesco')['saldo_disponible'], Decimal('0'))
        self.assertEqual(self.saldo_banco('Banesco')['por_acreditar_usd'], Decimal('100.000000'))

    def test_transitorio_pos_por_cobrar(self):
        self.cerrar(self.pago('100').lote_pos)
        self.pago('50', metodo=self.otro_pos)  # lote abierto de otro banco
        data = pos_por_cobrar_transitorio(self.hoy)
        self.assertEqual(data['total_usd'], Decimal('150.000000'))
        self.assertEqual({item['banco'] for item in data['por_banco']}, {'Banesco', 'Mercantil'})

    def test_flujo_bancario_cuenta_el_lote_una_sola_vez_el_dia_que_se_acredita(self):
        self.assertEqual(flujo_bancario_mensual(self.hoy.year, self.hoy.month, 'Banesco')['total_entrada'], Decimal('0'))
        lote = self.cerrar(self.pago('100').lote_pos)
        self.assertEqual(flujo_bancario_mensual(self.hoy.year, self.hoy.month, 'Banesco')['total_entrada'], Decimal('0'))
        self.acreditar(lote)
        flujo = flujo_bancario_mensual(self.hoy.year, self.hoy.month, 'Banesco')
        dia = next(d for d in flujo['dias'] if d['fecha'] == self.hoy)
        self.assertEqual(dia['entrada'], Decimal('100.000000'))
        self.assertEqual(flujo['total_entrada'], Decimal('100.000000'))

    def test_backfill_historico_no_altera_el_saldo_conocido(self):
        metodo = VGMetodoPago.objects.create(nombre='Punto viejo', moneda='VES', cuenta_bancaria='Provincial')
        for monto, dias_atras in (('40', 20), ('60', 15)):
            pedido = VGPedido.objects.create(usuario=self.admin, tipo_pedido='local', estado='entregado', subtotal=monto, total=monto)
            pago = VGPago.objects.create(
                pedido=pedido, monto=Decimal(monto), metodo_pago=metodo, estado='completado',
                tasa_cambio_referencia=Decimal('100'),
            )
            VGPago.objects.filter(pk=pago.pk).update(fecha_pago=timezone.now() - timedelta(days=dias_atras))
        antes = self.saldo_banco('Provincial')['saldo_disponible']
        self.assertEqual(antes, Decimal('100.000000'))

        metodo.es_punto_venta = True
        metodo.save()
        self.assertEqual(lotes_pos.backfill_historico_metodo(metodo), 2)
        self.assertEqual(self.saldo_banco('Provincial')['saldo_disponible'], antes)
        self.assertEqual(VGLotePOS.objects.filter(metodo_pago=metodo, estado='acreditado').count(), 2)
        # Idempotente: ya no quedan cobros sin lote.
        self.assertEqual(lotes_pos.backfill_historico_metodo(metodo), 0)


class CierreCajaPOSApiTests(LotesPOSBase):
    def post_cuadre(self, **payload):
        return self.client.post(
            '/api/admin/reportes/cuadre-caja/', data=json.dumps({'fecha': self.hoy.isoformat(), **payload}),
            content_type='application/json',
        )

    def test_cerrar_caja_autoclausura_lotes_y_persiste_el_snapshot(self):
        lote = self.pago('100').lote_pos
        self.client.force_login(self.cajera)

        response = self.post_cuadre(action='cerrar_caja')
        self.assertEqual(response.status_code, 201, response.content)
        cierre = VGCierreCaja.objects.get(fecha=self.hoy)
        lote.refresh_from_db()
        self.assertEqual(lote.estado, 'cerrado')
        self.assertFalse(cierre.conteo_efectivo_realizado)
        self.assertEqual(cierre.diferencia, Decimal('0'))
        self.assertEqual(cierre.pos_por_acreditar_usd, Decimal('100.000000'))
        self.assertFalse(VGLotePOS.objects.filter(estado='abierto').exists())

        # El snapshot del cierre es inmutable: acreditar despues no lo cambia.
        self.acreditar(lote)
        cierre.refresh_from_db()
        self.assertEqual(cierre.pos_por_acreditar_usd, Decimal('100.000000'))

    def test_cerrar_caja_sin_lotes(self):
        self.client.force_login(self.cajera)
        self.assertEqual(self.post_cuadre(action='cerrar_caja').status_code, 201)

    def test_cuadre_trae_el_bloque_pos_y_la_disponibilidad_real(self):
        self.pago('100')
        self.client.force_login(self.admin)
        data = self.client.get(f'/api/admin/reportes/cuadre-caja/?fecha={self.hoy.isoformat()}').json()
        self.assertEqual(data['pos']['cobrado_dia_usd'], '100.000000')
        self.assertEqual(data['pos']['por_acreditar_usd'], '100.000000')
        self.assertEqual(data['pos']['acreditado_hoy_usd'], '0')
        self.assertEqual(Decimal(data['pos']['disponibilidad_real_usd']), Decimal('0'))
        # los puntos tambien en bolivares, exactos (100 $ a tasa 100 = Bs 10.000,00)
        self.assertEqual((Decimal(data['pos']['cobrado_dia_bs']), Decimal(data['pos']['por_acreditar_bs'])), (Decimal('10000.00'), Decimal('10000.00')))
        self.assertEqual(Decimal(data['pos']['acreditado_hoy_bs']), Decimal('0'))

    def test_el_bloque_pos_suma_en_bolivares_lo_que_vale_cada_cobro_y_no_convierte_el_total(self):
        # tres cobros de $33,333333 a tasa 877,4321: cada uno vale Bs 29.247,74 (redondeado por cobro); el total es la
        # suma de lo cobrado (Bs 87.743,22), no 99,999999 x tasa (Bs 87.743,21)
        for _ in range(3):
            self.pago('33.333333', tasa='877.4321')
        self.client.force_login(self.admin)
        data = self.client.get(f'/api/admin/reportes/cuadre-caja/?fecha={self.hoy.isoformat()}').json()
        self.assertEqual(Decimal(data['pos']['cobrado_dia_bs']), Decimal('87743.22'))
        self.assertEqual(Decimal(data['pos']['por_acreditar_bs']), Decimal('87743.22'))
        self.assertEqual(pos_por_cobrar_transitorio(self.hoy)['total_bs'], Decimal('87743.22'))

    def test_endpoint_lotes_cierra_y_acredita_con_un_clic(self):
        lote = self.pago('100').lote_pos
        self.client.force_login(self.cajera)

        def post(**payload):
            return self.client.post('/api/admin/lotes-pos/', data=json.dumps(payload), content_type='application/json')

        r = post(action='cerrar_lote', lote_id=lote.id)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['lote']['estado'], 'cerrado')

        r = post(action='acreditar_lote', lote_id=lote.id)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['lote']['estado'], 'acreditado')
        self.assertEqual(self.saldo_banco('Banesco')['saldo_disponible'], Decimal('100.000000'))

        # Revertir, reabrir y anular son de administrador/contador, no de la cajera.
        self.assertEqual(post(action='revertir_acreditacion', lote_id=lote.id, motivo='x').status_code, 401)
        self.client.force_login(self.admin)
        self.assertEqual(post(action='revertir_acreditacion', lote_id=lote.id, motivo='x').status_code, 200)

        listado = self.client.get('/api/admin/lotes-pos/').json()
        self.assertTrue(any(item['id'] == lote.id and item['estado'] == 'cerrado' for item in listado['lotes']))

    def test_marcar_punto_venta_valida_y_hace_backfill(self):
        self.client.force_login(self.admin)

        def post(**payload):
            return self.client.post('/api/admin/metodos-pago/', data=json.dumps(payload), content_type='application/json')

        usd = VGMetodoPago.objects.create(nombre='Zelle test', moneda='USD')
        self.assertEqual(post(action='marcar_punto_venta', id=usd.id, es_punto_venta=True).status_code, 400)

        nuevo = VGMetodoPago.objects.create(nombre='Punto Provincial', moneda='VES', cuenta_bancaria='Provincial')
        r = post(action='marcar_punto_venta', id=nuevo.id, es_punto_venta=True)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()['metodo_pago']['es_punto_venta'])

        # Con un lote sin acreditar no se le puede quitar la marca.
        nuevo.refresh_from_db()
        self.pago('10', metodo=nuevo)
        self.assertEqual(post(action='marcar_punto_venta', id=nuevo.id, es_punto_venta=False).status_code, 400)


class ImpresionCierreLotePOSTests(LotesPOSBase):
    def test_ticket_lista_cada_cobro_y_el_total_en_bs(self):
        from sevens.impresion_lpd import _build_cierre_lote_pos_bytes
        self.pago('40')
        lote = self.pago('60').lote_pos
        lote = self.cerrar(lote)
        texto = _build_cierre_lote_pos_bytes(lote).decode('cp1252', errors='replace')
        self.assertIn('CIERRE DE LOTE POS', texto)
        self.assertIn(f'LOTE-{lote.numero:06d}', texto)
        self.assertIn('COBROS DEL LOTE (2)', texto)
        self.assertIn('Bs.4.000,00', texto)   # 40 USD x 100
        self.assertIn('Bs.6.000,00', texto)   # 60 USD x 100
        self.assertIn('TOTAL Bs.', texto)
        self.assertIn('10.000,00', texto)
        self.assertIn('REIMPRESION', _build_cierre_lote_pos_bytes(lote, es_reimpresion=True).decode('cp1252', errors='replace'))

    def test_cerrar_lote_imprime_y_un_fallo_de_impresora_no_tumba_el_cierre(self):
        from unittest.mock import patch
        lote = self.pago('100').lote_pos
        self.client.force_login(self.cajera)

        def post(**payload):
            return self.client.post('/api/admin/lotes-pos/', data=json.dumps(payload), content_type='application/json')

        with patch('sevens.contabilidad_views.imprimir_cierre_lote_pos', return_value=(False, 'No hay una impresora de caja activa configurada.')) as impresora:
            r = post(action='cerrar_lote', lote_id=lote.id)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['lote']['estado'], 'cerrado')
        self.assertFalse(r.json()['impresion']['ok'])
        self.assertIn('No se pudo imprimir', r.json()['message'])
        impresora.assert_called_once()

        with patch('sevens.contabilidad_views.imprimir_cierre_lote_pos', return_value=(True, None)) as impresora:
            r = post(action='imprimir_lote', lote_id=lote.id)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(impresora.call_args.kwargs['es_reimpresion'])

        with patch('sevens.contabilidad_views.imprimir_cierre_lote_pos', return_value=(False, 'sin impresora')):
            self.assertEqual(post(action='imprimir_lote', lote_id=lote.id).status_code, 502)

    def test_cerrar_caja_imprime_los_lotes_que_se_cierran_solos(self):
        from unittest.mock import patch
        self.pago('100')
        self.client.force_login(self.cajera)
        with patch('sevens.contabilidad_views.imprimir_cierre_lote_pos', return_value=(True, None)) as impresora:
            r = self.client.post(
                '/api/admin/reportes/cuadre-caja/',
                data=json.dumps({'action': 'cerrar_caja', 'fecha': self.hoy.isoformat()}), content_type='application/json',
            )
        self.assertEqual(r.status_code, 201, r.content)
        impresora.assert_called_once()
        self.assertIn('Se imprimió el detalle', r.json()['message'])


class MontoBsDelLoteInmutableTests(LotesPOSBase):
    """El monto en Bs de un lote es lo que se cobro en el punto: la tasa BCV no lo toca nunca."""

    def test_cambiar_la_tasa_bcv_no_mueve_ningun_monto_en_bs(self):
        from sevens.impresion_lpd import _build_cierre_lote_pos_bytes
        from sevens.models import VGTasaCambio

        # Cobros en Bs: 1.234,56 y 8.765,44 (suman 10.000,00), tasa del dia 100.
        pedido = VGPedido.objects.create(usuario=self.admin, tipo_pedido='local', estado='entregado', subtotal='1', total='1')
        for bs in ('1234.56', '8765.44'):
            usd = (Decimal(bs) / Decimal('100')).quantize(Decimal('0.000001'))
            pago = VGPago.objects.create(
                pedido=pedido, monto=usd, metodo_pago=self.pos, estado='completado',
                tasa_cambio_referencia=Decimal('100.0000'), creado_por=self.admin,
            )
            lotes_pos.asignar_pago_a_lote(pago, self.admin)
        lote = VGLotePOS.objects.get(metodo_pago=self.pos, estado='abierto')
        self.assertEqual(lote.monto_bruto_sistema_bs, Decimal('10000.00'))
        lote = self.cerrar(lote)

        # El BCV se dispara: hoy y en los dias siguientes.
        _set_tasa_actual('250.0000')
        VGTasaCambio.objects.create(fecha=self.hoy + timedelta(days=1), tasa=Decimal('400.0000'))

        lote.refresh_from_db()
        self.assertEqual(lote.monto_bruto_sistema_bs, Decimal('10000.00'))
        self.assertIn('10.000,00', _build_cierre_lote_pos_bytes(lote).decode('cp1252', errors='replace'))

        lote = self.acreditar(lote)
        self.assertEqual(lote.monto_bruto_sistema_bs, Decimal('10000.00'))
        self.assertEqual(self.saldo_banco('Banesco')['saldo_disponible_bs'], Decimal('10000.00'))
        flujo = flujo_bancario_mensual(self.hoy.year, self.hoy.month, 'Banesco')
        dia = next(d for d in flujo['dias'] if d['fecha'] == self.hoy)
        self.assertEqual(dia['entrada_bs'], Decimal('10000.00'))

        self.client.force_login(self.admin)
        detalle = self.client.get(f'/api/admin/lotes-pos/?lote_id={lote.id}').json()['lote']
        self.assertEqual(detalle['monto_bs'], '10000.00')
        self.assertEqual(sum(Decimal(pago['monto_bs']) for pago in detalle['pagos']), Decimal('10000.00'))


class EfectivoPorMonedaTests(LotesPOSBase):
    def test_separa_el_efectivo_en_bs_y_dolares_y_suma_el_esperado(self):
        from sevens.models import VGAbonoGasto
        from sevens.reportes import efectivo_esperado_dia, efectivo_esperado_por_moneda

        efectivo_bs = VGMetodoPago.objects.create(nombre='Efectivo Bs test', moneda='VES', es_efectivo=True)
        efectivo_usd = VGMetodoPago.objects.create(nombre='Efectivo USD test2', moneda='USD', es_efectivo=True)
        # Cobros: Bs 5.000 (tasa 100 = $50) y $20 en dolares. El punto de venta NO cuenta como efectivo.
        self.pago('50', tasa='100.0000', metodo=efectivo_bs)
        self.pago('20', metodo=efectivo_usd)
        self.pago('99', metodo=self.pos)
        # Gasto pagado en efectivo en bolivares: Bs 1.000 ($10 a tasa 100) y otro en dolares: $5.
        categoria = VGCategoriaGasto.objects.create(nombre='Aseo test')
        for monto, metodo, tasa in (('10', efectivo_bs, '100.0000'), ('5', efectivo_usd, None)):
            gasto = VGGasto.objects.create(
                categoria=categoria, descripcion='Gasto en efectivo', monto=Decimal(monto), saldo_pendiente=0,
                estado_pago='pagado', fecha_gasto=self.hoy,
            )
            VGAbonoGasto.objects.create(
                gasto=gasto, monto=Decimal(monto), metodo_pago=metodo, tasa_cambio_referencia=Decimal(tasa) if tasa else None,
            )

        datos = efectivo_esperado_por_moneda(self.hoy)
        self.assertEqual(datos['bs'], Decimal('4000.00'))      # 5.000 − 1.000
        self.assertEqual(datos['usd'], Decimal('15.000000'))   # 20 − 5
        self.assertEqual(datos['usd'] + datos['bs_en_usd'], efectivo_esperado_dia(self.hoy))

        # El BCV cambia: los bolivares en la gaveta no se mueven.
        _set_tasa_actual('900.0000')
        self.assertEqual(efectivo_esperado_por_moneda(self.hoy)['bs'], Decimal('4000.00'))

        self.client.force_login(self.cajera)
        data = self.client.get(f'/api/admin/reportes/cuadre-caja/?fecha={self.hoy.isoformat()}').json()
        self.assertEqual(data['efectivo_por_moneda']['bs'], '4000.00')
        self.assertEqual(data['efectivo_por_moneda']['usd'], '15.000000')


class DeshacerPuntoDeVentaTests(LotesPOSBase):
    """Si un cobro entra a un lote (o un metodo se marca POS) por error, se puede deshacer sin descuadrar nada."""

    def post_metodos(self, **payload):
        return self.client.post('/api/admin/metodos-pago/', data=json.dumps(payload), content_type='application/json')

    def test_cobro_en_punto_por_error_se_saca_del_lote_abierto_cambiando_la_cuenta(self):
        pago_movil = VGMetodoPago.objects.create(nombre='Pago movil test', moneda='VES', cuenta_bancaria='Banesco')
        pago = self.pago('50')  # se cobro con el punto por error
        lote = pago.lote_pos
        self.assertEqual(self.saldo_banco('Banesco')['saldo_disponible'], Decimal('0'))

        self.client.force_login(self.cajera)
        r = self.client.post(
            '/api/admin/reportes/cuadre-caja/',
            data=json.dumps({
                'action': 'cambiar_metodo_pago', 'fecha': self.hoy.isoformat(), 'tipo': 'pago', 'id': pago.id,
                'metodo_pago_id': pago_movil.id, 'motivo': 'Era pago movil',
            }), content_type='application/json',
        )
        self.assertEqual(r.status_code, 200, r.content)
        pago.refresh_from_db()
        lote.refresh_from_db()
        self.assertIsNone(pago.lote_pos_id)
        self.assertEqual(lote.monto_bruto_usd, Decimal('0'))
        # Ya es un cobro normal: suma al saldo del banco de una vez.
        self.assertEqual(self.saldo_banco('Banesco')['saldo_disponible'], Decimal('50.000000'))

    def test_si_el_lote_ya_se_cerro_primero_se_reabre(self):
        pago_movil = VGMetodoPago.objects.create(nombre='Pago movil test', moneda='VES', cuenta_bancaria='Banesco')
        pago = self.pago('50')
        lote = self.cerrar(pago.lote_pos)
        pago.refresh_from_db()
        self.assertIn('Mover cobro', lotes_pos.validar_cambio_metodo_pago(pago))
        lotes_pos.reabrir_lote(lote, self.admin, 'Cobro con metodo equivocado')
        pago.refresh_from_db()
        self.assertIsNone(lotes_pos.validar_cambio_metodo_pago(pago))
        pago.metodo_pago = pago_movil
        pago.save(update_fields=['metodo_pago'])
        lotes_pos.aplicar_cambio_metodo_pago(pago, self.admin)
        pago.refresh_from_db()
        self.assertIsNone(pago.lote_pos_id)

    def test_quitar_la_marca_de_punto_de_venta_no_duplica_saldo_ni_flujo(self):
        lote = self.acreditar(self.cerrar(self.pago('100').lote_pos))
        self.assertEqual(self.saldo_banco('Banesco')['saldo_disponible'], Decimal('100.000000'))

        self.client.force_login(self.admin)
        r = self.post_metodos(action='marcar_punto_venta', id=self.pos.id, es_punto_venta=False)
        self.assertEqual(r.status_code, 200, r.content)

        # El cobro vuelve a contar como cobro normal: el saldo sigue en 100, no 200.
        self.assertEqual(self.saldo_banco('Banesco')['saldo_disponible'], Decimal('100.000000'))
        flujo = flujo_bancario_mensual(self.hoy.year, self.hoy.month, 'Banesco')
        self.assertEqual(flujo['total_entrada'], Decimal('100.000000'))

    def test_no_se_quita_la_marca_con_lotes_sin_acreditar(self):
        self.pago('100')
        self.client.force_login(self.admin)
        self.assertEqual(self.post_metodos(action='marcar_punto_venta', id=self.pos.id, es_punto_venta=False).status_code, 400)

    def test_marcar_un_metodo_por_error_y_desmarcarlo_deja_los_saldos_como_estaban(self):
        efectivo = VGMetodoPago.objects.create(nombre='Pago movil test', moneda='VES', cuenta_bancaria='Mercantil')
        self.pago('70', metodo=efectivo)
        antes = self.saldo_banco('Mercantil')['saldo_disponible']
        self.assertEqual(antes, Decimal('70.000000'))

        self.client.force_login(self.admin)
        self.post_metodos(action='marcar_punto_venta', id=efectivo.id, es_punto_venta=True)
        # Hoy el cobro paso al lote abierto: deja de estar disponible hasta acreditar.
        self.assertEqual(self.saldo_banco('Mercantil')['saldo_disponible'], Decimal('0'))
        lote = VGLotePOS.objects.get(metodo_pago=efectivo, estado='abierto')
        self.acreditar(self.cerrar(lote))
        self.assertEqual(self.saldo_banco('Mercantil')['saldo_disponible'], antes)
        self.assertEqual(self.post_metodos(action='marcar_punto_venta', id=efectivo.id, es_punto_venta=False).status_code, 200)
        self.assertEqual(self.saldo_banco('Mercantil')['saldo_disponible'], antes)


class MoverCobroDeLoteCerradoTests(LotesPOSBase):
    """Se dan cuenta al final del dia de que un cobro no va en el lote cerrado, y el metodo ya tiene otro lote abierto."""

    def escenario(self):
        correcto = self.pago('30')
        equivocado = self.pago('20')
        lote_a = self.cerrar(correcto.lote_pos)          # el punto cerro con ambos cobros adentro
        nuevo = self.pago('10')                          # y siguio cobrando: lote B abierto
        lote_b = nuevo.lote_pos
        self.assertNotEqual(lote_a.pk, lote_b.pk)
        return lote_a, lote_b, equivocado

    def test_pasa_al_lote_abierto_sin_reabrir_el_cerrado(self):
        lote_a, lote_b, pago = self.escenario()
        self.assertEqual(lote_a.monto_bruto_usd, Decimal('50.000000'))

        # Reabrir no se puede mientras haya otro lote abierto...
        with self.assertRaises(lotes_pos.LoteError):
            lotes_pos.reabrir_lote(lote_a, self.admin, 'x')
        # ...pero mover el cobro si.
        args = (self.admin, lote_a.id, 'pago', pago.id, lote_b.id)
        previa = lotes_pos.previsualizar_traslado(*args)
        lotes_pos.confirmar_traslado(*args, 'Se cobro despues del cierre del punto', previa['firma'])

        lote_a.refresh_from_db()
        lote_b.refresh_from_db()
        pago.refresh_from_db()
        self.assertEqual(lote_a.estado, 'cerrado')
        self.assertEqual(lote_a.monto_bruto_usd, Decimal('30.000000'))
        self.assertEqual(lote_a.monto_bruto_sistema_bs, Decimal('3000.00'))
        self.assertEqual(pago.lote_pos_id, lote_b.pk)
        self.assertEqual(lote_b.monto_bruto_usd, Decimal('30.000000'))
        self.assertIn('Se cobro despues del cierre', lote_a.notas)
        self.assertIn('Se cobro despues del cierre', lote_b.notas)
        # Sigue sin acreditar: nada suma al saldo todavia.
        self.assertEqual(self.saldo_banco('Banesco')['saldo_disponible'], Decimal('0'))
        self.assertEqual(self.saldo_banco('Banesco')['por_acreditar_usd'], Decimal('60.000000'))  # A: 30 + B: 10 + 20 movidos

    def test_cambia_la_cuenta_y_suma_al_saldo_si_el_destino_no_es_punto(self):
        lote_a, _lote_b, pago = self.escenario()
        pago_movil = VGMetodoPago.objects.create(nombre='Pago movil test', moneda='VES', cuenta_bancaria='Banesco')
        lotes_pos.mover_pago_de_lote(pago, self.admin, 'Era pago movil', pago_movil)
        pago.refresh_from_db()
        lote_a.refresh_from_db()
        self.assertIsNone(pago.lote_pos_id)
        self.assertEqual(pago.metodo_pago_id, pago_movil.id)
        self.assertEqual(lote_a.monto_bruto_usd, Decimal('30.000000'))
        self.assertEqual(self.saldo_banco('Banesco')['saldo_disponible'], Decimal('20.000000'))
        from sevens.models import VGCorreccionMetodoPago
        self.assertTrue(VGCorreccionMetodoPago.objects.filter(tipo='pago', registro_id=pago.id, motivo='Era pago movil').exists())

    def test_un_lote_que_se_queda_sin_cobros_se_anula(self):
        pago = self.pago('20')
        lote = self.cerrar(pago.lote_pos)
        args = (self.admin, lote.id, 'pago', pago.id, 'nuevo')
        previa = lotes_pos.previsualizar_traslado(*args)
        lotes_pos.confirmar_traslado(*args, 'Todo el lote era un error', previa['firma'])
        lote.refresh_from_db()
        self.assertEqual(lote.estado, 'anulado')
        self.assertEqual(VGLotePOS.objects.get(metodo_pago=self.pos, estado='abierto').monto_bruto_usd, Decimal('20.000000'))

    def test_reglas_motivo_y_estado(self):
        lote_a, lote_b, pago = self.escenario()
        with self.assertRaises(lotes_pos.LoteError):
            lotes_pos.mover_pago_de_lote(pago, self.admin, '')
        # La acción anterior ya no permite saltarse la firma del traslado.
        abierto = lote_b.pagos.first()
        with self.assertRaises(lotes_pos.LoteError):
            lotes_pos.mover_pago_de_lote(abierto, self.admin, 'x')
        # Acreditado: primero se revierte.
        self.acreditar(lote_a)
        with self.assertRaises(lotes_pos.LoteError):
            lotes_pos.mover_pago_de_lote(pago, self.admin, 'x')

    def test_endpoint_solo_administrador(self):
        lote_a, lote_b, pago = self.escenario()

        def post(**payload):
            return self.client.post('/api/admin/lotes-pos/', data=json.dumps(payload), content_type='application/json')

        self.client.force_login(self.cajera)
        self.assertEqual(post(action='mover_pago', lote_id=lote_a.id, pago_id=pago.id, motivo='x').status_code, 401)
        self.client.force_login(self.admin)
        self.assertEqual(post(action='mover_pago', lote_id=lote_a.id, pago_id=pago.id, motivo='x').status_code, 400)
        datos = dict(lote_id=lote_a.id, tipo_registro='pago', pago_id=pago.id, destino_id=lote_b.id)
        previa = post(action='previsualizar_traslado', **datos).json()['previa']
        r = post(action='confirmar_traslado', **datos, firma=previa['firma'], motivo='Fuera del lote cerrado')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['lote']['monto_usd'], '30.000000')
        # Un cobro que no es de ese lote se rechaza.
        self.assertEqual(post(action='mover_pago', lote_id=lote_a.id, pago_id=lote_b.pagos.first().id, motivo='x').status_code, 400)


# ---------------------------------------------------------------------------
# Notas de credito de proveedor sobre facturas de compra
# ---------------------------------------------------------------------------
class NotaCreditoCompraTests(TestCase):
    def setUp(self):
        from sevens.models import VGAbonoCompra  # noqa: F401
        admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        cajera_role, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        self.admin = VGUsuario.objects.create_superuser(
            username='nc_admin', password='claveAdmin123', cedula='92000001', email='nc_admin@sevens.test', id_role=admin_role,
        )
        self.cajera = VGUsuario.objects.create_user(
            username='nc_cajera', password='claveCajera123', cedula='92000002', email='nc_cajera@sevens.test', id_role=cajera_role,
        )
        self.metodo = VGMetodoPago.objects.create(nombre='Efectivo NC test', moneda='USD', es_efectivo=True)
        self.client.force_login(self.admin)

    def compra(self, total='100', abonado='0', moneda='USD', total_bs=None, tasa='100.0000'):
        from sevens.models import VGAbonoCompra
        total = Decimal(total)
        abonado = Decimal(abonado)
        compra = VGCompra.objects.create(
            proveedor_nombre='Proveedor NC', numero_factura_proveedor='F-1', estado='recibido',
            total=total, saldo_pendiente=total - abonado, estado_pago='pendiente' if abonado == 0 else 'abonada_parcial',
            tasa_cambio_referencia=Decimal(tasa), moneda_origen=moneda,
            total_bs_factura=Decimal(total_bs) if total_bs else None,
        )
        if abonado:
            VGAbonoCompra.objects.create(compra=compra, monto=abonado, metodo_pago=self.metodo, tasa_cambio_referencia=Decimal(tasa))
        return compra

    def nota(self, compra, **payload):
        payload.setdefault('motivo', 'La administradora cargó mal el monto')
        return self.client.post(
            f'/api/admin/compras/{compra.id}/notas-credito/', data=json.dumps(payload), content_type='application/json',
        )

    def test_baja_el_total_y_el_saldo_y_conserva_el_total_original(self):
        compra = self.compra('100', abonado='30')
        r = self.nota(compra, monto='20', numero_documento_proveedor='NC-998')
        self.assertEqual(r.status_code, 201, r.content)
        compra.refresh_from_db()
        self.assertEqual(compra.total, Decimal('80.000000'))
        self.assertEqual(compra.saldo_pendiente, Decimal('50.000000'))
        self.assertEqual(compra.estado_pago, 'abonada_parcial')
        datos = r.json()['compra']
        self.assertEqual(datos['total_original'], '100.000000')
        self.assertEqual(datos['monto_notas_credito'], '20.000000')
        self.assertEqual(datos['notas_credito'][0]['codigo'], 'NCC-000001')
        self.assertEqual(datos['notas_credito'][0]['numero_documento_proveedor'], 'NC-998')
        # Los abonos ya hechos no se tocan.
        self.assertEqual(compra.abonos.count(), 1)

    def test_no_puede_superar_lo_que_aun_se_debe(self):
        compra = self.compra('100', abonado='30')
        r = self.nota(compra, monto='70.50')
        self.assertEqual(r.status_code, 400)
        self.assertIn('no puede ser mayor', r.json()['message'])
        compra.refresh_from_db()
        self.assertEqual(compra.total, Decimal('100.000000'))

    def test_una_factura_saldada_no_admite_nota_de_credito(self):
        compra = self.compra('100', abonado='100')
        compra.estado_pago = 'pagada'
        compra.save()
        self.assertEqual(self.nota(compra, monto='5').status_code, 409)

    def test_si_la_nota_salda_la_deuda_el_total_queda_en_lo_abonado(self):
        compra = self.compra('100', abonado='30')
        r = self.nota(compra, monto='70')
        self.assertEqual(r.status_code, 201, r.content)
        compra.refresh_from_db()
        self.assertEqual(compra.saldo_pendiente, Decimal('0'))
        self.assertEqual(compra.total, Decimal('30.000000'))
        self.assertEqual(compra.estado_pago, 'pagada')

    def test_motivo_y_monto_son_obligatorios_y_solo_una_moneda(self):
        compra = self.compra('100')
        self.assertEqual(self.nota(compra, monto='5', motivo='').status_code, 400)
        self.assertEqual(self.nota(compra).status_code, 400)  # sin monto
        self.assertEqual(self.nota(compra, monto='5', monto_bs='500').status_code, 400)
        self.assertEqual(self.nota(compra, monto='-5').status_code, 400)

    def test_factura_en_bolivares_rebaja_el_monto_exacto_en_bs(self):
        compra = self.compra('100', moneda='VES', total_bs='10000.00', tasa='100.0000')
        r = self.nota(compra, monto_bs='2500')
        self.assertEqual(r.status_code, 201, r.content)
        compra.refresh_from_db()
        self.assertEqual(compra.total, Decimal('75.000000'))
        self.assertEqual(compra.total_bs_factura, Decimal('7500.00'))
        datos = r.json()['compra']
        self.assertEqual(datos['total_bs'], '7500.00')
        self.assertEqual(datos['saldo_pendiente_bs'], '7500.00')

    def test_nota_que_salda_una_factura_en_bs_no_deja_centimos_fantasma(self):
        compra = self.compra('100', abonado='40', moneda='VES', total_bs='10000.00', tasa='100.0000')
        r = self.nota(compra, monto_bs='6000')
        self.assertEqual(r.status_code, 201, r.content)
        compra.refresh_from_db()
        self.assertEqual(compra.estado_pago, 'pagada')
        self.assertEqual(compra.total_bs_factura, Decimal('4000.00'))
        self.assertEqual(r.json()['compra']['saldo_pendiente_bs'], '0.00')

    def test_anular_devuelve_el_monto_al_total_y_al_saldo(self):
        compra = self.compra('100', abonado='30', moneda='VES', total_bs='10000.00', tasa='100.0000')
        nota_id = self.nota(compra, monto_bs='2000').json()['nota_credito']['id']
        compra.refresh_from_db()
        self.assertEqual(compra.saldo_pendiente, Decimal('50.000000'))

        url = f'/api/admin/compras/notas-credito/{nota_id}/anular/'
        post = lambda **p: self.client.post(url, data=json.dumps(p), content_type='application/json')  # noqa: E731
        self.assertEqual(post(motivo='').status_code, 400)
        r = post(motivo='Se registró en la factura equivocada')
        self.assertEqual(r.status_code, 200, r.content)
        compra.refresh_from_db()
        self.assertEqual(compra.total, Decimal('100.000000'))
        self.assertEqual(compra.saldo_pendiente, Decimal('70.000000'))
        self.assertEqual(compra.total_bs_factura, Decimal('10000.00'))
        self.assertEqual(r.json()['compra']['monto_notas_credito'], '0')
        self.assertEqual(post(motivo='otra vez').status_code, 409)

    def test_anular_una_nota_que_habia_saldado_la_factura_la_reabre(self):
        compra = self.compra('100', abonado='30')
        nota_id = self.nota(compra, monto='70').json()['nota_credito']['id']
        self.client.post(
            f'/api/admin/compras/notas-credito/{nota_id}/anular/', data=json.dumps({'motivo': 'Error'}), content_type='application/json',
        )
        compra.refresh_from_db()
        self.assertEqual(compra.estado_pago, 'abonada_parcial')
        self.assertEqual(compra.saldo_pendiente, Decimal('70.000000'))

    def test_dos_notas_acumulan_y_cada_una_tiene_su_numero(self):
        compra = self.compra('100')
        self.nota(compra, monto='10')
        r = self.nota(compra, monto='15')
        compra.refresh_from_db()
        self.assertEqual(compra.total, Decimal('75.000000'))
        self.assertEqual(r.json()['nota_credito']['codigo'], 'NCC-000002')
        listado = self.client.get(f'/api/admin/compras/{compra.id}/notas-credito/').json()
        self.assertEqual(len(listado['notas_credito']), 2)

    def test_solo_administrador(self):
        compra = self.compra('100')
        self.client.force_login(self.cajera)
        self.assertEqual(self.nota(compra, monto='5').status_code, 401)

    def test_la_cuenta_por_pagar_muestra_el_total_rebajado(self):
        compra = self.compra('100')
        self.nota(compra, monto='25')
        data = self.client.get('/api/cuentas-por-pagar/').json()
        fila = next(item for item in data['compras'] if item['tipo'] == 'compra' and item['id'] == compra.id)
        self.assertEqual(fila['total'], '75.000000')
        self.assertEqual(fila['total_original'], '100.000000')

    def test_reporte_por_rango_con_totales_y_proveedor(self):
        a = self.compra('100')
        b = self.compra('200', moneda='VES', total_bs='20000.00', tasa='100.0000')
        self.nota(a, monto='10')
        nota_b = self.nota(b, monto_bs='5000').json()['nota_credito']
        anulada = self.nota(a, monto='30').json()['nota_credito']
        self.client.post(
            f"/api/admin/compras/notas-credito/{anulada['id']}/anular/", data=json.dumps({'motivo': 'Error'}), content_type='application/json',
        )

        hoy = timezone.localdate().isoformat()
        data = self.client.get(f'/api/admin/reportes/notas-credito-compra/?desde={hoy}&hasta={hoy}').json()
        self.assertTrue(data['ok'])
        self.assertEqual(data['cantidad_vigentes'], 2)
        self.assertEqual(Decimal(data['total_usd']), Decimal('60.000000'))      # 10 + 50 (Bs 5.000 a tasa 100)
        self.assertEqual(Decimal(data['total_bs']), Decimal('6000.00'))          # 1.000 (10 x 100) + 5.000
        self.assertEqual(len(data['notas']), 3)                                  # la anulada se lista pero no suma
        self.assertEqual(len(data['por_proveedor']), 1)
        self.assertEqual(data['por_proveedor'][0]['cantidad'], 2)
        self.assertEqual(next(n for n in data['notas'] if n['id'] == nota_b['id'])['monto_bs'], '5000.00')

        solo_anuladas = self.client.get(f'/api/admin/reportes/notas-credito-compra/?desde={hoy}&hasta={hoy}&estado=anulada').json()
        self.assertEqual([n['estado'] for n in solo_anuladas['notas']], ['anulada'])
        self.assertEqual(Decimal(solo_anuladas['total_usd']), Decimal('0'))

        vacio = self.client.get('/api/admin/reportes/notas-credito-compra/?desde=2020-01-01&hasta=2020-01-31').json()
        self.assertEqual(vacio['notas'], [])

    def test_reporte_solo_administrador_y_valida_fechas(self):
        self.assertEqual(self.client.get('/api/admin/reportes/notas-credito-compra/?desde=2026-02-01&hasta=2026-01-01').status_code, 400)
        self.client.force_login(self.cajera)
        self.assertEqual(self.client.get('/api/admin/reportes/notas-credito-compra/').status_code, 401)


# ---------------------------------------------------------------------------
# Abono a una factura de compra con la tasa propia de quien paga
# ---------------------------------------------------------------------------
class AbonoCompraTasaPropiaTests(TestCase):
    def setUp(self):
        admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.admin = VGUsuario.objects.create_superuser(
            username='tp_admin', password='claveAdmin123', cedula='93000001', email='tp_admin@sevens.test', id_role=admin_role,
        )
        self.metodo = VGMetodoPago.objects.create(nombre='Banco VES tasa propia', moneda='VES')
        self.client.force_login(self.admin)

    def compra(self, total='100', tasa='480.0000', total_bs='48000.00', moneda='VES'):
        total = Decimal(total)
        return VGCompra.objects.create(
            proveedor_nombre='Proveedor tasa propia', numero_factura_proveedor='TP-1', estado='recibido',
            total=total, saldo_pendiente=total, estado_pago='pendiente',
            tasa_cambio_referencia=Decimal(tasa), moneda_origen=moneda,
            total_bs_factura=Decimal(total_bs) if total_bs else None,
        )

    def abonar(self, compra, **payload):
        payload.setdefault('metodo_pago_id', self.metodo.id)
        return self.client.post(
            f'/api/admin/compras/{compra.id}/abonos/', data=json.dumps(payload), content_type='application/json',
        )

    def test_en_dolares_con_tasa_propia_los_bs_son_monto_por_esa_tasa(self):
        compra = self.compra()
        r = self.abonar(compra, monto='50', tasa_cambio='482.5')
        self.assertEqual(r.status_code, 201, r.content)
        abono = r.json()['abono']
        self.assertEqual(abono['tasa_cambio_referencia'], '482.5000')
        self.assertTrue(abono['tasa_manual'])
        self.assertEqual(abono['monto_bs'], '24125.00')
        # La deuda en dolares baja solo por los dolares.
        compra.refresh_from_db()
        self.assertEqual(compra.saldo_pendiente, Decimal('50.000000'))
        self.assertEqual(compra.estado_pago, 'abonada_parcial')

    def test_en_bolivares_con_tasa_propia_descuenta_bs_entre_la_tasa(self):
        compra = self.compra()
        r = self.abonar(compra, monto_bs='24100', tasa_cambio='482')
        self.assertEqual(r.status_code, 201, r.content)
        compra.refresh_from_db()
        self.assertEqual(compra.saldo_pendiente, Decimal('50.000000'))
        self.assertEqual(r.json()['abono']['monto_bs'], '24100.00')

    def test_sin_tasa_se_comporta_como_siempre(self):
        compra = self.compra()
        # En bolivares sin tasa: la de la factura, como antes.
        r = self.abonar(compra, monto_bs='4800')
        self.assertEqual(r.status_code, 201, r.content)
        abono = r.json()['abono']
        self.assertFalse(abono['tasa_manual'])
        self.assertEqual(Decimal(abono['tasa_cambio_referencia']), Decimal('480.0000'))
        # En dolares sin tasa: la del BCV de hoy (no se marca como tasa propia).
        r = self.abonar(compra, monto='5')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertFalse(r.json()['abono']['tasa_manual'])

    def test_tasa_invalida_se_rechaza(self):
        compra = self.compra()
        self.assertEqual(self.abonar(compra, monto='10', tasa_cambio='0').status_code, 400)
        self.assertEqual(self.abonar(compra, monto='10', tasa_cambio='abc').status_code, 400)
        self.assertEqual(compra.abonos.count(), 0)

    def test_una_tasa_mas_alta_no_perdona_dolares_que_aun_se_deben(self):
        # 99.80 a 482 son 48.103,60 Bs: mas que los 48.000 de la factura. Sin cuidado, el
        # "perdon de residuo" compararia Bs contra Bs y cerraria una factura con $0.20 vivos.
        compra = self.compra()
        r = self.abonar(compra, monto='99.80', tasa_cambio='482')
        self.assertEqual(r.status_code, 201, r.content)
        compra.refresh_from_db()
        self.assertEqual(compra.saldo_pendiente, Decimal('0.200000'))
        self.assertEqual(compra.estado_pago, 'abonada_parcial')

    def test_total_y_saldo_en_bs_separan_lo_pagado_de_lo_que_falta(self):
        compra = self.compra()
        datos = self.abonar(compra, monto='50', tasa_cambio='482').json()['compra']
        # Lo pagado son los Bs que salieron del banco; lo que falta, $50 a la tasa de la factura.
        self.assertEqual(datos['saldo_pendiente_bs'], '24000.00')
        self.assertEqual(datos['total_bs'], '48100.00')

    def test_saldada_a_tasa_propia_el_total_en_bs_es_lo_que_salio_del_banco(self):
        compra = self.compra()
        datos = self.abonar(compra, monto='100', tasa_cambio='482').json()['compra']
        compra.refresh_from_db()
        self.assertEqual(compra.estado_pago, 'pagada')
        self.assertEqual(datos['total_bs'], '48200.00')
        self.assertEqual(datos['saldo_pendiente_bs'], '0.00')

    def test_los_bs_pagados_no_cambian_cuando_se_mueve_el_bcv(self):
        from datetime import timedelta
        from django.utils import timezone
        from sevens.models.restaurant import VGTasaCambio
        # Factura en dolares: lo que falta sigue al BCV de hoy, pero lo ya pagado queda fijo.
        compra = self.compra(moneda='USD', total_bs=None)
        VGTasaCambio.objects.update_or_create(fecha=timezone.localdate(), defaults={'tasa': Decimal('480')})
        self.abonar(compra, monto='60', tasa_cambio='482')
        antes = self.client.get(f'/api/admin/compras/{compra.id}/').json()['compra']
        abono_antes = antes['abonos'][0]
        # El BCV sube mucho al dia siguiente.
        VGTasaCambio.objects.update_or_create(fecha=timezone.localdate() + timedelta(days=1), defaults={'tasa': Decimal('900')})
        despues = self.client.get(f'/api/admin/compras/{compra.id}/').json()['compra']
        abono_despues = despues['abonos'][0]
        self.assertEqual(abono_antes['monto_bs'], '28920.00')
        self.assertEqual(abono_despues['monto_bs'], '28920.00')
        self.assertEqual(abono_despues['tasa_cambio_referencia'], '482.0000')
        # Saldada despues, el total en Bs es exactamente lo que salio del banco.
        self.abonar(compra, monto='40', tasa_cambio='490')
        VGTasaCambio.objects.update_or_create(fecha=timezone.localdate() + timedelta(days=1), defaults={'tasa': Decimal('1500')})
        final = self.client.get(f'/api/admin/compras/{compra.id}/').json()['compra']
        self.assertEqual(final['estado_pago'], 'pagada')
        self.assertEqual(final['total_bs'], '48520.00')  # 28.920 + 19.600


class AbonoGastoTasaPropiaTests(TestCase):
    def setUp(self):
        admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.admin = VGUsuario.objects.create_superuser(
            username='tg_admin', password='claveAdmin123', cedula='93000011', email='tg_admin@varagrill.test', id_role=admin_role,
        )
        self.metodo = VGMetodoPago.objects.create(nombre='Banco VES gasto tasa propia', moneda='VES')
        self.categoria = VGCategoriaGasto.objects.create(nombre='Gasto tasa propia test')
        _set_tasa_actual('480.0000')
        self.client.force_login(self.admin)

    def gasto(self, moneda='VES'):
        return VGGasto.objects.create(
            categoria=self.categoria,
            descripcion='Gasto pendiente tasa propia',
            monto=Decimal('100'),
            saldo_pendiente=Decimal('100'),
            estado_pago='pendiente',
            fecha_gasto=timezone.localdate(),
            tasa_cambio_referencia=Decimal('480.0000'),
            moneda_origen=moneda,
        )

    def abonar(self, gasto, **payload):
        payload.setdefault('metodo_pago_id', self.metodo.id)
        return self.client.post(
            f'/api/admin/gastos/{gasto.id}/abonos/', data=json.dumps(payload), content_type='application/json',
        )

    def test_en_dolares_con_tasa_propia_guarda_los_bs_pagados(self):
        gasto = self.gasto(moneda='USD')
        response = self.abonar(gasto, monto='50', tasa_cambio='482.5')
        self.assertEqual(response.status_code, 201, response.content)
        abono = response.json()['abono']
        self.assertEqual(abono['tasa_cambio_referencia'], '482.5000')
        self.assertTrue(abono['tasa_manual'])
        self.assertEqual(abono['monto_bs'], '24125.00')

    def test_en_bolivares_con_tasa_propia_convierte_a_dolares_con_esa_tasa(self):
        gasto = self.gasto()
        response = self.abonar(gasto, monto_bs='24100', tasa_cambio='482')
        self.assertEqual(response.status_code, 201, response.content)
        gasto.refresh_from_db()
        self.assertEqual(gasto.saldo_pendiente, Decimal('50.000000'))
        self.assertTrue(response.json()['abono']['tasa_manual'])
        self.assertEqual(response.json()['abono']['monto_bs'], '24100.00')
        self.assertEqual(response.json()['gasto']['saldo_pendiente_bs'], '24000.00')
        self.assertEqual(response.json()['gasto']['total_bs'], '48100.00')

    def test_tasa_invalida_se_rechaza(self):
        gasto = self.gasto()
        self.assertEqual(self.abonar(gasto, monto='10', tasa_cambio='0').status_code, 400)
        self.assertEqual(self.abonar(gasto, monto='10', tasa_cambio='abc').status_code, 400)
        self.assertEqual(gasto.abonos.count(), 0)

    def test_sin_tasa_manual_conserva_la_tasa_habitual(self):
        gasto = self.gasto()
        response = self.abonar(gasto, monto_bs='4800')
        self.assertEqual(response.status_code, 201, response.content)
        abono = response.json()['abono']
        self.assertFalse(abono['tasa_manual'])
        self.assertEqual(abono['tasa_cambio_referencia'], '480.0000')
        self.assertEqual(abono['monto'], '10.000000')


# ---------------------------------------------------------------------------
# Reporte de margen de ganancia por producto (en vivo)
# ---------------------------------------------------------------------------
class MargenProductosReporteTests(TestCase):
    def setUp(self):
        from sevens.models import VGCategoriaProducto, VGConfiguracionCosteo, VGIngrediente, VGProducto, VGRecetaProducto
        admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        cajera_role, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        self.admin = VGUsuario.objects.create_superuser(
            username='mp_admin', password='claveAdmin123', cedula='94000001', email='mp_admin@sevens.test', id_role=admin_role,
        )
        self.cajera = VGUsuario.objects.create_user(
            username='mp_cajera', password='claveCajera123', cedula='94000002', email='mp_cajera@sevens.test', id_role=cajera_role,
        )
        config = VGConfiguracionCosteo.obtener_config()
        config.rendimiento_receta_pct = Decimal('50')
        config.margen_ganancia_defecto_pct = Decimal('60')
        config.save()
        self.categoria = VGCategoriaProducto.objects.create(nombre='Entradas MP test')
        self.ingrediente = VGIngrediente.objects.create(nombre='Maiz MP test', unidad_medida='g', costo_unitario='0.98')
        self.producto = VGProducto.objects.create(nombre='Maiz Dorado MP test', categoria=self.categoria, precio_venta='4.00')
        VGRecetaProducto.objects.create(producto=self.producto, ingrediente=self.ingrediente, cantidad_requerida='1')
        self.client.force_login(self.admin)

    def fila(self, producto=None):
        r = self.client.get('/api/admin/reportes/margen-productos/')
        self.assertEqual(r.status_code, 200, r.content)
        producto = producto or self.producto
        return next(f for f in r.json()['productos'] if f['producto_id'] == producto.id)

    def test_calcula_las_columnas_del_reporte(self):
        f = self.fila()
        self.assertEqual(Decimal(f['costo_receta']), Decimal('0.98'))
        self.assertEqual(Decimal(f['margen_produccion_pct']), Decimal('50'))
        self.assertEqual(Decimal(f['costo_a_tomar']), Decimal('1.47'))
        self.assertEqual(Decimal(f['margen_ganancia_pct']), Decimal('60'))
        self.assertFalse(f['margen_ganancia_propio'])
        self.assertEqual(Decimal(f['precio_sugerido']), Decimal('2.35'))   # 1.47 x 1.6 = 2.352
        self.assertEqual(Decimal(f['precio_real']), Decimal('4.00'))
        self.assertEqual(Decimal(f['ganancia']), Decimal('2.53'))          # 4 - 1.47
        self.assertEqual(Decimal(f['ganancia_pct']), Decimal('172.11'))    # 2.53 / 1.47
        self.assertTrue(f['tiene_receta'])

    def test_el_margen_propio_del_producto_manda_sobre_el_defecto(self):
        self.producto.margen_ganancia_pct = Decimal('100')
        self.producto.save()
        f = self.fila()
        self.assertTrue(f['margen_ganancia_propio'])
        self.assertEqual(Decimal(f['margen_ganancia_pct']), Decimal('100'))
        self.assertEqual(Decimal(f['precio_sugerido']), Decimal('2.94'))   # 1.47 x 2

    def test_si_cambia_el_costo_del_ingrediente_cambia_la_fila(self):
        self.ingrediente.costo_unitario = Decimal('1.40')
        self.ingrediente.save()
        f = self.fila()
        self.assertEqual(Decimal(f['costo_receta']), Decimal('1.40'))
        self.assertEqual(Decimal(f['costo_a_tomar']), Decimal('2.10'))
        self.assertEqual(Decimal(f['precio_sugerido']), Decimal('3.36'))
        self.assertEqual(Decimal(f['ganancia']), Decimal('1.90'))

    def test_si_cambia_la_cantidad_de_la_receta_cambia_la_fila(self):
        componente = self.producto.receta.first()
        componente.cantidad_requerida = Decimal('2')
        componente.save()
        self.assertEqual(Decimal(self.fila()['costo_receta']), Decimal('1.96'))

    def test_el_margen_de_produccion_tambien_aplica_a_productos_ligados_a_una_subreceta(self):
        from sevens.models import VGPreparacion, VGProducto, VGRecetaPreparacion
        sub = VGPreparacion.objects.create(nombre='Salsa MP test', rendimiento_cantidad='1000', rendimiento_unidad='g')
        VGRecetaPreparacion.objects.create(preparacion=sub, ingrediente=self.ingrediente, cantidad_requerida='1')
        ligado = VGProducto.objects.create(nombre='Salsa vendida MP test', categoria=self.categoria, precio_venta='3.00', subreceta_vinculada=sub)
        f = self.fila(ligado)
        self.assertEqual(Decimal(f['margen_produccion_pct']), Decimal('50'))
        self.assertEqual(Decimal(f['costo_receta']), Decimal('0.98'))
        self.assertEqual(Decimal(f['costo_a_tomar']), Decimal('1.47'))
        # Si cambia el ingrediente de esa subreceta, cambia tambien.
        self.ingrediente.costo_unitario = Decimal('2')
        self.ingrediente.save()
        self.assertEqual(Decimal(self.fila(ligado)['costo_a_tomar']), Decimal('3.00'))

    def test_subir_o_bajar_el_margen_de_produccion_mueve_el_costo_a_tomar(self):
        from sevens.models import VGConfiguracionCosteo
        config = VGConfiguracionCosteo.obtener_config()
        for pct, esperado in (('100', '1.96'), ('20', '1.176'), ('0', '0.98')):
            config.rendimiento_receta_pct = Decimal(pct)
            config.save()
            f = self.fila()
            self.assertEqual(Decimal(f['margen_produccion_pct']), Decimal(pct))
            self.assertEqual(Decimal(f['costo_receta']), Decimal('0.98'))   # el costo puro no se mueve
            self.assertEqual(Decimal(f['costo_a_tomar']).quantize(Decimal('0.001')), Decimal(esperado))

    def test_producto_sin_receta_se_marca_y_no_inventa_porcentaje(self):
        from sevens.models import VGProducto
        vacio = VGProducto.objects.create(nombre='Sin receta MP test', categoria=self.categoria, precio_venta='5.00')
        f = self.fila(vacio)
        self.assertFalse(f['tiene_receta'])
        self.assertEqual(Decimal(f['costo_a_tomar']), Decimal('0'))
        self.assertIsNone(f['ganancia_pct'])

    def test_la_lista_de_productos_trae_el_costo_de_receta_en_vivo(self):
        from sevens.models import VGConfiguracionCosteo, VGPreparacion, VGProducto, VGRecetaPreparacion
        # El margen de produccion NO entra en esta columna: es el costo de la receta.
        self.assertEqual(VGConfiguracionCosteo.obtener_config().rendimiento_receta_pct, Decimal('50'))
        sub = VGPreparacion.objects.create(nombre='Salsa lista MP test', rendimiento_cantidad='1000', rendimiento_unidad='g')
        VGRecetaPreparacion.objects.create(preparacion=sub, ingrediente=self.ingrediente, cantidad_requerida='1')
        ligado = VGProducto.objects.create(nombre='Con subreceta lista MP test', categoria=self.categoria, precio_venta='3.00', subreceta_vinculada=sub)
        vacio = VGProducto.objects.create(nombre='Sin nada lista MP test', categoria=self.categoria, precio_venta='5.00')
        cero_ing = type(self.ingrediente).objects.create(nombre='Agua MP test', unidad_medida='g', costo_unitario='0')
        en_cero = VGProducto.objects.create(nombre='Receta en cero lista MP test', categoria=self.categoria, precio_venta='2.00')
        type(self.producto.receta.first()).objects.create(producto=en_cero, ingrediente=cero_ing, cantidad_requerida='1')

        def filas():
            r = self.client.get('/api/admin/productos/')
            self.assertEqual(r.status_code, 200, r.content)
            return {p['id']: p for p in r.json()['products']}

        f = filas()
        self.assertTrue(f[self.producto.id]['tiene_receta'])
        self.assertEqual(Decimal(f[self.producto.id]['costo_receta']), Decimal('0.98'))
        self.assertEqual(Decimal(f[self.producto.id]['costo_con_margen_produccion']), Decimal('1.47'))   # 0.98 x 1.5
        self.assertTrue(f[ligado.id]['tiene_receta'])
        self.assertEqual(Decimal(f[ligado.id]['costo_receta']), Decimal('0.98'))
        self.assertEqual(Decimal(f[ligado.id]['costo_con_margen_produccion']), Decimal('1.47'))   # tambien los de subreceta
        self.assertFalse(f[vacio.id]['tiene_receta'])
        self.assertEqual(Decimal(f[vacio.id]['costo_receta']), Decimal('0'))
        self.assertTrue(f[en_cero.id]['tiene_receta'])
        self.assertEqual(Decimal(f[en_cero.id]['costo_receta']), Decimal('0'))
        # En vivo: si cambia el ingrediente, cambia la lista.
        self.ingrediente.costo_unitario = Decimal('1.20')
        self.ingrediente.save()
        f = filas()
        self.assertEqual(Decimal(f[self.producto.id]['costo_receta']), Decimal('1.20'))
        self.assertEqual(Decimal(f[ligado.id]['costo_receta']), Decimal('1.20'))
        self.assertEqual(Decimal(f[self.producto.id]['costo_con_margen_produccion']), Decimal('1.80'))
        # Y si cambia el margen de produccion, cambia la segunda columna pero no la primera.
        config = VGConfiguracionCosteo.obtener_config()
        config.rendimiento_receta_pct = Decimal('10')
        config.save()
        f = filas()
        self.assertEqual(Decimal(f[self.producto.id]['costo_receta']), Decimal('1.20'))
        self.assertEqual(Decimal(f[self.producto.id]['costo_con_margen_produccion']), Decimal('1.32'))

    def test_senala_los_ingredientes_sin_costo_aunque_esten_dentro_de_una_subreceta(self):
        from sevens.models import VGIngrediente, VGPreparacion, VGProducto, VGRecetaPreparacion, VGRecetaProducto
        sin_precio = VGIngrediente.objects.create(nombre='Platano sin precio MP test', unidad_medida='g', costo_unitario='0')
        sin_precio_2 = VGIngrediente.objects.create(nombre='Sal sin precio MP test', unidad_medida='g', costo_unitario='0')
        interna = VGPreparacion.objects.create(nombre='Interna MP test', rendimiento_cantidad='1000', rendimiento_unidad='g')
        VGRecetaPreparacion.objects.create(preparacion=interna, ingrediente=sin_precio_2, cantidad_requerida='1')
        sub = VGPreparacion.objects.create(nombre='Externa MP test', rendimiento_cantidad='1000', rendimiento_unidad='g')
        VGRecetaPreparacion.objects.create(preparacion=sub, ingrediente=sin_precio, cantidad_requerida='1')
        VGRecetaPreparacion.objects.create(preparacion=sub, ingrediente=self.ingrediente, cantidad_requerida='1')
        VGRecetaPreparacion.objects.create(preparacion=sub, sub_preparacion=interna, cantidad_requerida='1')
        ligado = VGProducto.objects.create(nombre='Con faltantes MP test', categoria=self.categoria, precio_venta='3.00', subreceta_vinculada=sub)
        directo = VGProducto.objects.create(nombre='Directo sin precio MP test', categoria=self.categoria, precio_venta='2.00')
        VGRecetaProducto.objects.create(producto=directo, ingrediente=sin_precio, cantidad_requerida='5')

        f = self.fila(ligado)
        self.assertEqual(f['ingredientes_sin_costo'], ['Platano sin precio MP test', 'Sal sin precio MP test'])
        # El costo mostrado es solo el de lo que si tiene precio (0.98 del maiz).
        self.assertEqual(Decimal(f['costo_receta']), Decimal('0.98'))
        self.assertEqual(self.fila(directo)['ingredientes_sin_costo'], ['Platano sin precio MP test'])
        # Un producto completo no trae avisos.
        self.assertEqual(self.fila()['ingredientes_sin_costo'], [])
        # Y la lista de productos trae el mismo aviso.
        r = self.client.get('/api/admin/productos/')
        self.assertEqual(r.status_code, 200, r.content)
        por_id = {p['id']: p for p in r.json()['products']}
        self.assertEqual(por_id[directo.id]['ingredientes_sin_costo'], ['Platano sin precio MP test'])
        self.assertEqual(por_id[self.producto.id]['ingredientes_sin_costo'], [])

    def test_no_incluye_la_categoria_recetas(self):
        from sevens.models import VGCategoriaProducto, VGProducto
        recetas = VGCategoriaProducto.objects.create(nombre='Recetas')
        receta = VGProducto.objects.create(nombre='Receta maestra MP test', categoria=recetas, precio_venta='0')
        r = self.client.get('/api/admin/reportes/margen-productos/')
        self.assertEqual(r.status_code, 200, r.content)
        ids = {f['producto_id'] for f in r.json()['productos']}
        self.assertNotIn(receta.id, ids)
        self.assertIn(self.producto.id, ids)
        self.assertNotIn('Recetas', {f['categoria'] for f in r.json()['productos']})

    def test_solo_administradores_y_solo_lectura(self):
        self.assertEqual(self.client.post('/api/admin/reportes/margen-productos/').status_code, 405)
        self.client.force_login(self.cajera)
        self.assertEqual(self.client.get('/api/admin/reportes/margen-productos/').status_code, 401)


# ---------------------------------------------------------------------------
# Reporte DETALLADO de margen de ganancia (venta por venta): costo + margen de produccion y totales
# ---------------------------------------------------------------------------
class MargenDetalladoReporteTests(TestCase):
    def setUp(self):
        from sevens.models import VGCategoriaProducto, VGConfiguracionCosteo, VGIngrediente, VGPreparacion, VGProducto, VGRecetaPreparacion, VGRecetaProducto
        admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.admin = VGUsuario.objects.create_superuser(
            username='md_admin', password='claveAdmin123', cedula='95000001', email='md_admin@sevens.test', id_role=admin_role,
        )
        config = VGConfiguracionCosteo.obtener_config()
        config.rendimiento_receta_pct = Decimal('50')
        config.save()
        categoria = VGCategoriaProducto.objects.create(nombre='Cat MD test')
        self.ingrediente = VGIngrediente.objects.create(nombre='Maiz MD test', unidad_medida='g', costo_unitario='0.98')
        self.receta_producto = VGProducto.objects.create(nombre='Plato con receta MD test', categoria=categoria, precio_venta='4.00')
        VGRecetaProducto.objects.create(producto=self.receta_producto, ingrediente=self.ingrediente, cantidad_requerida='1')
        sub = VGPreparacion.objects.create(nombre='Subreceta MD test', rendimiento_cantidad='1000', rendimiento_unidad='g')
        VGRecetaPreparacion.objects.create(preparacion=sub, ingrediente=self.ingrediente, cantidad_requerida='1')
        self.sub_producto = VGProducto.objects.create(
            nombre='Plato con subreceta MD test', categoria=categoria, precio_venta='4.00', subreceta_vinculada=sub,
        )
        self.client.force_login(self.admin)
        self.metodo = VGMetodoPago.objects.create(nombre='Efectivo MD', moneda='USD', es_efectivo=True)
        _set_tasa_actual('100.0000')  # sin salir a internet a buscar la tasa del BCV

    def venta(self, producto, cantidad=1, costo=None, margen=None, precio='4.00', estado_nota='pagada', saldo='0'):
        """
        Una venta cobrada: el pedido ya esta 'pagado' y tiene su nota de entrega. El reporte solo cuenta las
        notas pagadas o abonadas (`estado_nota` y `saldo` permiten probar las pendientes, anuladas y a medias).
        """
        total = Decimal(precio) * cantidad
        pedido = VGPedido.objects.create(usuario=self.admin, tipo_pedido='local', estado='pagado', subtotal=total, total=total)
        detalle = VGDetallePedido.objects.create(
            pedido=pedido, producto=producto, cantidad=cantidad, precio_unitario=precio, estado='entregado',
            costo_unitario_venta=Decimal(costo) if costo is not None else None,
            margen_produccion_pct_venta=Decimal(margen) if margen is not None else None,
        )
        nota = VGNotaEntrega.objects.create(
            metodo_pago=self.metodo, total=total, saldo_pendiente=Decimal(saldo), estado=estado_nota,
            tasa_cambio_referencia=Decimal('100.0000'),
        )
        nota.pedidos.set([pedido])
        detalle.nota = nota
        return detalle

    def reporte(self, desde=None, hasta=None):
        hoy = timezone.localdate().isoformat()
        r = self.client.get(f'/api/admin/reportes/margen-ganancia/?desde={desde or hoy}&hasta={hasta or hoy}')
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def fila(self, data, producto):
        seccion = next(s for s in data['secciones'] if s['producto_id'] == producto.id)
        return seccion['filas'][0]

    def test_venta_de_receta_con_margen_congelado_separa_el_costo_puro(self):
        # El costo guardado (1.47) ya trae el 50% sumado: el costo puro es 0.98.
        self.venta(self.receta_producto, cantidad=2, costo='1.47', margen='50')
        f = self.fila(self.reporte(), self.receta_producto)
        self.assertEqual(Decimal(f['costo_unitario']), Decimal('0.98'))
        self.assertEqual(Decimal(f['costo']), Decimal('1.96'))
        self.assertEqual(Decimal(f['costo_con_margen']), Decimal('2.94'))
        self.assertEqual(Decimal(f['ganancia_monto']), Decimal('5.06'))      # 8.00 - 2.94
        self.assertFalse(f['margen_estimado'])
        self.assertFalse(f['costo_estimado'])

    def test_venta_de_subreceta_no_trae_margen_dentro_y_se_le_suma(self):
        self.venta(self.sub_producto, costo='0.98', margen='50')
        f = self.fila(self.reporte(), self.sub_producto)
        self.assertEqual(Decimal(f['costo_unitario']), Decimal('0.98'))
        self.assertEqual(Decimal(f['costo_con_margen']), Decimal('1.47'))
        self.assertEqual(Decimal(f['ganancia_monto']), Decimal('2.53'))

    def test_el_margen_congelado_no_cambia_si_despues_cambia_la_configuracion(self):
        from sevens.models import VGConfiguracionCosteo
        self.venta(self.receta_producto, costo='1.47', margen='50')
        config = VGConfiguracionCosteo.obtener_config()
        config.rendimiento_receta_pct = Decimal('200')
        config.save()
        f = self.fila(self.reporte(), self.receta_producto)
        self.assertEqual(Decimal(f['costo_con_margen']), Decimal('1.47'))
        self.assertFalse(f['margen_estimado'])

    def test_venta_vieja_sin_margen_guardado_usa_el_de_hoy_y_se_marca(self):
        self.venta(self.receta_producto, costo='1.00', margen=None)
        f = self.fila(self.reporte(), self.receta_producto)
        self.assertEqual(Decimal(f['costo_unitario']), Decimal('1.00'))
        self.assertEqual(Decimal(f['costo_con_margen']), Decimal('1.50'))
        self.assertTrue(f['margen_estimado'])
        self.assertFalse(f['costo_estimado'])

    def test_venta_sin_costo_congelado_se_estima_con_el_costo_puro_de_hoy(self):
        self.venta(self.receta_producto, costo=None, margen=None)
        f = self.fila(self.reporte(), self.receta_producto)
        self.assertEqual(Decimal(f['costo_unitario']), Decimal('0.98'))
        self.assertEqual(Decimal(f['costo_con_margen']), Decimal('1.47'))
        self.assertTrue(f['costo_estimado'])
        self.assertTrue(f['margen_estimado'])

    def test_los_totales_suman_todas_las_ventas_aunque_el_plato_se_repita(self):
        self.venta(self.receta_producto, cantidad=1, costo='1.47', margen='50')
        self.venta(self.receta_producto, cantidad=2, costo='1.47', margen='50')
        self.venta(self.sub_producto, cantidad=1, costo='0.98', margen='50')
        data = self.reporte()
        t = data['totales']
        self.assertEqual(data['total_lineas'], 3)
        self.assertEqual(Decimal(t['ingreso_total']), Decimal('16.00'))            # 4 + 8 + 4
        self.assertEqual(Decimal(t['costo_total']), Decimal('3.92'))               # 0.98 x 4 unidades
        self.assertEqual(Decimal(t['costo_con_margen_total']), Decimal('5.88'))    # 1.47 x 4 unidades
        self.assertEqual(Decimal(t['ganancia_monto']), Decimal('10.12'))           # 16 - 5.88
        seccion = next(s for s in data['secciones'] if s['producto_id'] == self.receta_producto.id)
        self.assertEqual(seccion['total_lineas'], 2)
        self.assertEqual(Decimal(seccion['total_costo_con_margen']), Decimal('4.41'))   # 3 platos x 1.47

    def test_respeta_las_fechas_elegidas(self):
        detalle = self.venta(self.receta_producto, costo='1.47', margen='50')
        ayer = timezone.now() - timedelta(days=3)
        VGNotaEntrega.objects.filter(pk=detalle.nota.pk).update(fecha_emision=ayer)
        hoy = timezone.localdate()
        self.assertEqual(self.reporte()['total_lineas'], 0)
        rango = self.reporte(desde=(hoy - timedelta(days=5)).isoformat(), hasta=hoy.isoformat())
        self.assertEqual(rango['total_lineas'], 1)

    def test_al_cobrar_se_congela_el_margen_de_produccion_de_ese_dia(self):
        from sevens.api_views import _load_preparation_cost_map, _snapshot_costo_venta_detalles
        from sevens.models import VGConfiguracionCosteo, VGIngrediente
        detalle = self.venta(self.receta_producto, costo=None, margen=None)
        ingredient_costs = {i.id: i.costo_unitario for i in VGIngrediente.objects.all()}
        _snapshot_costo_venta_detalles(detalle.pedido, ingredient_costs, _load_preparation_cost_map())
        detalle.refresh_from_db()
        self.assertEqual(detalle.costo_unitario_venta, Decimal('1.4700'))
        self.assertEqual(detalle.margen_produccion_pct_venta, Decimal('50.00'))
        # Y al volver a leer el reporte, el costo puro se recupera sin contar el margen dos veces.
        f = self.fila(self.reporte(), self.receta_producto)
        self.assertEqual(Decimal(f['costo_unitario']), Decimal('0.98'))
        self.assertEqual(Decimal(f['costo_con_margen']), Decimal('1.47'))
        self.assertFalse(f['margen_estimado'])


    # --- solo ventas cobradas, igual que el estado de resultados -------------------------------------------------

    def test_una_nota_pendiente_de_pago_no_cuenta_hasta_que_se_abona(self):
        self.venta(self.receta_producto, cantidad=2, costo='1.47', margen='50', estado_nota='pendiente_pago', saldo='8.00')
        data = self.reporte()
        self.assertEqual(data['total_lineas'], 0)
        self.assertEqual(Decimal(data['totales']['costo_con_margen_total']), Decimal('0'))

    def test_una_nota_anulada_no_cuenta(self):
        self.venta(self.receta_producto, costo='1.47', margen='50', estado_nota='anulada')
        self.assertEqual(self.reporte()['total_lineas'], 0)

    def test_una_nota_abonada_a_medias_cuenta_la_parte_cobrada(self):
        # 2 platos a 4.00 = 8.00; se abonaron 4.00 (la mitad): entra la mitad del ingreso, del costo y de las unidades.
        detalle = self.venta(
            self.receta_producto, cantidad=2, costo='1.47', margen='50', estado_nota='abonada_parcial', saldo='4.00',
        )
        data = self.reporte()
        f = self.fila(data, self.receta_producto)
        self.assertTrue(f['cobro_parcial'])
        self.assertEqual(Decimal(f['fraccion_cobrada']), Decimal('0.5'))
        self.assertEqual(Decimal(f['ingreso']), Decimal('4.00'))
        self.assertEqual(Decimal(f['costo']), Decimal('0.98'))                 # 0.98 x 2 x 0.5
        self.assertEqual(Decimal(f['costo_con_margen']), Decimal('1.47'))     # 1.47 x 2 x 0.5
        self.assertEqual(Decimal(f['costo_unitario']), Decimal('0.98'))       # el costo de UN plato no se toca
        self.assertEqual(f['nota_entrega_id'], detalle.nota.id)
        seccion = data['secciones'][0]
        self.assertEqual(Decimal(seccion['total_unidades']), Decimal('1.00'))
        self.assertEqual(Decimal(data['totales']['ingreso_total']), Decimal('4.00'))
        self.assertEqual(Decimal(data['totales']['ganancia_monto']), Decimal('2.53'))   # 4.00 - 1.47

    def test_una_nota_pagada_cuenta_completa(self):
        self.venta(self.receta_producto, cantidad=2, costo='1.47', margen='50')
        f = self.fila(self.reporte(), self.receta_producto)
        self.assertFalse(f['cobro_parcial'])
        self.assertEqual(Decimal(f['fraccion_cobrada']), Decimal('1'))
        self.assertEqual(Decimal(f['costo_con_margen']), Decimal('2.94'))

    def test_el_rango_se_filtra_por_la_fecha_de_emision_de_la_nota(self):
        # El pedido se hizo ayer pero la nota se emitio hoy: cuenta hoy, igual que en el estado de resultados.
        detalle = self.venta(self.receta_producto, costo='1.47', margen='50')
        VGPedido.objects.filter(pk=detalle.pedido_id).update(fecha_creacion=timezone.now() - timedelta(days=3))
        self.assertEqual(self.reporte()['total_lineas'], 1)

    def test_el_costo_total_coincide_con_el_estado_de_resultados(self):
        # Con notas pagadas, pendientes y abonadas a medias, las dos pantallas dan el mismo costo de ventas.
        self.venta(self.receta_producto, cantidad=3, costo='1.47', margen='50')
        self.venta(self.sub_producto, cantidad=1, costo='0.98', margen='50')
        self.venta(self.receta_producto, cantidad=2, costo='1.47', margen='50', estado_nota='pendiente_pago', saldo='8.00')
        self.venta(self.receta_producto, cantidad=2, costo='1.47', margen='50', estado_nota='abonada_parcial', saldo='4.00')
        self.venta(self.sub_producto, cantidad=1, costo='0.98', margen='50', estado_nota='anulada')
        hoy = timezone.localdate().isoformat()
        estado = self.client.get(f'/api/admin/reportes/estado-resultados/?desde={hoy}&hasta={hoy}').json()
        margen = self.reporte()
        self.assertEqual(estado['costo_ventas'], margen['totales']['costo_con_margen_total'])
        # 3 platos (4.41) + subreceta (1.47) + la mitad de 2 platos (1.47) = 7.35
        self.assertEqual(estado['costo_ventas'], '7.35')


class ReporteInventarioPdfTests(TestCase):
    URL = '/api/admin/reportes/inventario-pdf/'

    def setUp(self):
        admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        cajera_role, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        self.admin = VGUsuario.objects.create_superuser(
            username='pdf_admin', password='claveAdmin123', cedula='95000001', email='pdf_admin@sevens.test', id_role=admin_role,
        )
        self.cajera = VGUsuario.objects.create_user(
            username='pdf_cajera', password='claveCajera123', cedula='95000002', email='pdf_cajera@sevens.test', id_role=cajera_role,
        )

    def test_solo_administradores_pueden_descargarlo(self):
        self.assertEqual(self.client.get(self.URL).status_code, 401)
        self.client.force_login(self.cajera)
        self.assertEqual(self.client.get(self.URL).status_code, 401)

    def test_responde_un_pdf_descargable(self):
        from sevens.models import VGIngrediente
        VGIngrediente.objects.create(nombre='Carne PDF test', unidad_medida='g', stock_actual='1500', costo_unitario='0.0068')
        self.client.force_login(self.admin)
        r = self.client.get(self.URL)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r['Content-Type'], 'application/pdf')
        self.assertIn('attachment; filename="inventario-actual-', r['Content-Disposition'])
        self.assertTrue(r.content.startswith(b'%PDF'))

    def test_un_inventario_vacio_tambien_genera_pdf(self):
        from sevens.models import VGIngrediente
        VGIngrediente.objects.all().delete()
        self.client.force_login(self.admin)
        r = self.client.get(self.URL)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b'%PDF'))

    def test_usa_el_costo_efectivo_y_no_omite_ingredientes_por_su_numero(self):
        from unittest import mock
        from sevens.models import VGIngrediente, VGCategoriaIngrediente
        categoria = VGCategoriaIngrediente.objects.create(nombre="Insumos PDF")
        # costo_unitario desincronizado (0.5) pero el envase dice 10 / 1000 = 0.01 por gramo
        VGIngrediente.objects.create(
            categoria=categoria, nombre='Harina PDF test', unidad_medida='g', stock_actual='2000', costo_unitario='0.5',
            contenido_envase='1000', peso_real='1000', precio_compra='10.00',
        )
        VGIngrediente.objects.create(id=285, categoria=categoria, nombre='Queso PDF test', unidad_medida='g', stock_actual='1', costo_unitario='1')
        self.client.force_login(self.admin)
        with mock.patch('sevens.reportes_pdf_views.generar_pdf_inventario', return_value=b'%PDF-falso') as generar:
            r = self.client.get(self.URL)
        self.assertEqual(r.status_code, 200)
        enviados = {i['nombre']: i for i in generar.call_args.args[0]}
        self.assertIn('Queso PDF test', enviados)  # el id 285 estaba oculto antes
        self.assertEqual(Decimal(enviados['Harina PDF test']['costo_unitario']), Decimal('0.01'))

    def test_calcula_valor_total_orden_y_total_del_inventario(self):
        from sevens.pdf_reportes import armar_filas_inventario
        filas, total = armar_filas_inventario([
            {'nombre': 'zanahoria', 'unidad_medida': 'g', 'stock_actual': Decimal('100'), 'costo_unitario': Decimal('0.00125')},
            {'nombre': 'Aceite', 'unidad_medida': 'ml', 'stock_actual': Decimal('6000'), 'costo_unitario': Decimal('0.0065')},
            {'nombre': '7UP', 'unidad_medida': 'unidad', 'stock_actual': Decimal('48'), 'costo_unitario': Decimal('0.58')},
        ])
        self.assertEqual([f['nombre'] for f in filas], ['7UP', 'Aceite', 'zanahoria'])
        self.assertEqual([f['unidad'] for f in filas], ['Unidad', 'Mililitros', 'Gramos'])
        self.assertEqual([f['valor_total'] for f in filas], [Decimal('27.84'), Decimal('39.00'), Decimal('0.13')])
        self.assertEqual(total, Decimal('66.97'))

    def test_formato_de_numeros_como_el_resto_del_sistema(self):
        from sevens.pdf_reportes import formatear_numero
        self.assertEqual(formatear_numero(Decimal('1234.5')), '1.234,50')
        self.assertEqual(formatear_numero(Decimal('0.0068'), 2, 6), '0,0068')
        self.assertEqual(formatear_numero(Decimal('0.58'), 2, 6), '0,58')
        self.assertEqual(formatear_numero(Decimal('0'), 2, 6), '0,00')
        self.assertEqual(formatear_numero(Decimal('1022819.95'), 0, 2), '1.022.819,95')
        self.assertEqual(formatear_numero(Decimal('6000'), 0, 2), '6.000')
        self.assertEqual(formatear_numero(Decimal('-3239.27')), '-3.239,27')


class BaseReportesPdfTests(TestCase):
    """Lo comun a todos los reportes PDF (pdf_reportes/base.py y las ayudas de reportes_pdf_views.py)."""

    def columnas(self):
        from sevens.pdf_reportes import Columna
        return [Columna('Concepto', 0.6), Columna('Monto ($)', 0.4, 'derecha')]

    def test_genera_pdf_vertical_y_horizontal(self):
        from sevens.pdf_reportes import generar_pdf_tabla
        filas = [['Alquiler', '500,00'], ['Luz', '120,50']]
        vertical = generar_pdf_tabla(titulo='Gastos', columnas=self.columnas(), filas=filas)
        horizontal = generar_pdf_tabla(titulo='Gastos', columnas=self.columnas(), filas=filas, orientacion='horizontal')
        self.assertTrue(vertical.startswith(b'%PDF'))
        self.assertTrue(horizontal.startswith(b'%PDF'))
        # A4 vertical es 595 x 842 pt; apaisado es 842 x 595.
        self.assertIn(b'/MediaBox [ 0 0 595.2', vertical)
        self.assertIn(b'/MediaBox [ 0 0 841.8', horizontal)

    def test_acepta_resumen_total_subtitulo_y_textos_con_simbolos(self):
        from sevens.pdf_reportes import escapar, generar_pdf_tabla
        pdf = generar_pdf_tabla(
            titulo='Gastos <del mes> & más',
            subtitulo='Del 01/10/2026 al 08/10/2026',
            columnas=self.columnas(),
            filas=[['Pan & Queso <extra>', '10,00']],
            resumen=(f'<b>1</b> gasto de {escapar("Café & Té")}', 'Total: <b>$ 10,00</b>'),
            fila_total=['Total', '$ 10,00'],
        )
        self.assertTrue(pdf.startswith(b'%PDF'))

    def test_una_tabla_vacia_tambien_genera_pdf(self):
        from sevens.pdf_reportes import generar_pdf_tabla
        pdf = generar_pdf_tabla(titulo='Vacio', columnas=self.columnas(), filas=[], fila_total=['Total', '$ 0,00'])
        self.assertTrue(pdf.startswith(b'%PDF'))

    def test_una_tabla_larga_ocupa_varias_paginas(self):
        from sevens.pdf_reportes import generar_pdf_tabla
        pdf = generar_pdf_tabla(titulo='Largo', columnas=self.columnas(), filas=[[f'Fila {i}', '1,00'] for i in range(200)])
        import re
        self.assertGreater(len(re.findall(rb'/Type /Page(?!s)', pdf)), 3)

    def test_rechaza_descripciones_incorrectas(self):
        from sevens.pdf_reportes import Columna, generar_pdf_tabla
        with self.assertRaises(ValueError):
            generar_pdf_tabla(titulo='X', columnas=[Columna('A', 0.5), Columna('B', 0.2)], filas=[])  # no suman 1
        with self.assertRaises(ValueError):
            generar_pdf_tabla(titulo='X', columnas=self.columnas(), filas=[['solo una celda']])
        with self.assertRaises(ValueError):
            generar_pdf_tabla(titulo='X', columnas=self.columnas(), filas=[], orientacion='diagonal')
        with self.assertRaises(ValueError):
            generar_pdf_tabla(titulo='X', columnas=[Columna('A', 1, 'arriba')], filas=[])

    def test_responder_pdf_arma_el_nombre_y_evita_el_cache(self):
        import datetime
        from sevens.reportes_pdf_views import responder_pdf
        r = responder_pdf(b'%PDF-x', 'gastos', datetime.date(2026, 10, 8))
        self.assertEqual(r['Content-Type'], 'application/pdf')
        self.assertEqual(r['Content-Disposition'], 'attachment; filename="gastos-2026-10-08.pdf"')
        self.assertEqual(r['Cache-Control'], 'no-store')

    def test_pdf_solo_admin_rechaza_metodos_que_no_son_get(self):
        admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        admin = VGUsuario.objects.create_superuser(
            username='base_pdf_admin', password='claveAdmin123', cedula='95000003', email='base_pdf_admin@sevens.test', id_role=admin_role,
        )
        self.client.force_login(admin)
        self.assertEqual(self.client.post('/api/admin/reportes/inventario-pdf/').status_code, 405)


class ReporteGastosPdfTests(TestCase):
    URL = '/api/admin/reportes/gastos-pdf/'

    def setUp(self):
        from datetime import date
        from sevens.models import VGAbonoGasto, VGCategoriaGasto, VGGasto, VGMetodoPago
        admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        cajera_role, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        self.admin = VGUsuario.objects.create_superuser(
            username='gpdf_admin', password='claveAdmin123', cedula='95000011', email='gpdf_admin@sevens.test', id_role=admin_role,
        )
        self.cajera = VGUsuario.objects.create_user(
            username='gpdf_cajera', password='claveCajera123', cedula='95000012', email='gpdf_cajera@sevens.test', id_role=cajera_role,
        )
        _set_tasa_actual('900.0000')
        self.nomina = VGCategoriaGasto.objects.create(nombre='Nomina PDF test')
        self.servicios = VGCategoriaGasto.objects.create(nombre='Servicios PDF test')
        self.metodo = VGMetodoPago.objects.create(nombre='Banco PDF test', moneda='VES')

        # $100 pagados con un abono a tasa 800 -> Bs 80.000 congelados (aunque hoy la tasa sea 900)
        self.pagado_usd = VGGasto.objects.create(
            categoria=self.nomina, descripcion='Quincena 1', monto=Decimal('100'), saldo_pendiente=0, estado_pago='pagado',
            fecha_gasto=date(2026, 9, 5), tasa_cambio_referencia=Decimal('800.0000'),
        )
        VGAbonoGasto.objects.create(gasto=self.pagado_usd, monto=Decimal('100'), metodo_pago=self.metodo, tasa_cambio_referencia=Decimal('800.0000'))
        # Gasto cargado en bolivares: Bs 20.000 a tasa 800 = $25
        self.en_bs = VGGasto.objects.create(
            categoria=self.servicios, descripcion='Internet', monto=Decimal('25'), saldo_pendiente=0, estado_pago='pagado',
            fecha_gasto=date(2026, 9, 20), tasa_cambio_referencia=Decimal('800.0000'), moneda_origen='VES',
        )
        VGAbonoGasto.objects.create(gasto=self.en_bs, monto=Decimal('25'), metodo_pago=self.metodo, tasa_cambio_referencia=Decimal('800.0000'))
        # Fuera del rango de septiembre
        self.octubre = VGGasto.objects.create(
            categoria=self.nomina, descripcion='De octubre', monto=Decimal('50'), saldo_pendiente=50,
            fecha_gasto=date(2026, 10, 2), tasa_cambio_referencia=Decimal('900.0000'),
        )

    def descargar(self, desde='2026-09-01', hasta='2026-09-30'):
        from unittest import mock
        self.client.force_login(self.admin)
        with mock.patch('sevens.reportes_pdf_views.generar_pdf_gastos', return_value=b'%PDF-falso') as generar:
            r = self.client.get(f'{self.URL}?fecha_desde={desde}&fecha_hasta={hasta}')
        return r, generar

    def test_solo_administradores_pueden_descargarlo(self):
        self.assertEqual(self.client.get(self.URL).status_code, 401)
        self.client.force_login(self.cajera)
        self.assertEqual(self.client.get(self.URL).status_code, 401)

    def test_rechaza_un_rango_invertido(self):
        self.client.force_login(self.admin)
        r = self.client.get(f'{self.URL}?fecha_desde=2026-09-30&fecha_hasta=2026-09-01')
        self.assertEqual(r.status_code, 400)
        self.assertIn('fecha inicial', r.json()['message'])

    def test_responde_un_pdf_real_con_el_rango_en_el_nombre(self):
        self.client.force_login(self.admin)
        r = self.client.get(f'{self.URL}?fecha_desde=2026-09-01&fecha_hasta=2026-09-30')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r['Content-Type'], 'application/pdf')
        self.assertEqual(r['Content-Disposition'], 'attachment; filename="gastos-2026-09-01-al-2026-09-30.pdf"')
        self.assertTrue(r.content.startswith(b'%PDF'))

    def test_un_rango_sin_gastos_tambien_genera_pdf(self):
        self.client.force_login(self.admin)
        r = self.client.get(f'{self.URL}?fecha_desde=2025-01-01&fecha_hasta=2025-01-31')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b'%PDF'))

    def test_incluye_solo_los_gastos_del_rango_con_los_montos_de_la_pantalla(self):
        r, generar = self.descargar()
        self.assertEqual(r.status_code, 200)
        gastos, desde, hasta = generar.call_args.args[:3]
        por_descripcion = {g['descripcion']: g for g in gastos}
        self.assertEqual(set(por_descripcion), {'Quincena 1', 'Internet'})
        self.assertEqual((str(desde), str(hasta)), ('2026-09-01', '2026-09-30'))
        # Bs congelados con la tasa del abono (800), no con la de hoy (900)
        self.assertEqual(Decimal(por_descripcion['Quincena 1']['total_bs']), Decimal('80000.00'))
        self.assertEqual(Decimal(por_descripcion['Internet']['total_bs']), Decimal('20000.00'))

    def test_agrupa_por_categoria_con_totales_en_bs_y_dolares(self):
        from datetime import date
        from sevens.pdf_reportes import armar_bloques_gastos
        gastos = [
            {'id': 3, 'categoria_nombre': 'Servicios', 'descripcion': 'Luz', 'estado_pago': 'pagado', 'fecha_gasto': date(2026, 9, 9),
             'monto': '10', 'total_bs': '8000.00', 'moneda_origen': 'USD', 'tasa_cambio_referencia': '800.0000'},
            {'id': 2, 'categoria_nombre': 'nomina', 'descripcion': 'Quincena 2', 'estado_pago': 'pagado', 'fecha_gasto': date(2026, 9, 20),
             'monto': '100', 'total_bs': '82000.00', 'moneda_origen': 'USD', 'tasa_cambio_referencia': '820.0000'},
            {'id': 1, 'categoria_nombre': 'nomina', 'descripcion': 'Quincena 1', 'estado_pago': 'pagado', 'fecha_gasto': date(2026, 9, 5),
             'monto': '100', 'total_bs': '80000.00', 'moneda_origen': 'USD', 'tasa_cambio_referencia': '800.0000'},
        ]
        bloques = armar_bloques_gastos(gastos)
        self.assertEqual([b['categoria'] for b in bloques], ['nomina', 'Servicios'])
        nomina = bloques[0]
        # dentro de la categoria, por fecha
        self.assertEqual([f['descripcion'] for f in nomina['filas']], ['Quincena 1', 'Quincena 2'])
        self.assertEqual(nomina['total_bs'], Decimal('162000.00'))
        self.assertEqual(nomina['total_usd'], Decimal('200.00'))
        self.assertEqual(bloques[1]['total_bs'], Decimal('8000.00'))

    def test_la_tasa_es_la_del_gasto_y_marca_los_que_no_estan_pagados(self):
        from datetime import date
        from sevens.pdf_reportes import armar_bloques_gastos
        from sevens.pdf_reportes.gastos import tasa_del_gasto
        # En dolares: tasa = bolivares / dolares (promedio ponderado si hubo abonos con tasas distintas)
        usd = {'monto': '100', 'total_bs': '81000.00', 'moneda_origen': 'USD', 'tasa_cambio_referencia': '800.0000'}
        self.assertEqual(tasa_del_gasto(usd), Decimal('810'))
        # En bolivares conserva la tasa del dia en que se registro
        ves = {'monto': '25', 'total_bs': '20000.00', 'moneda_origen': 'VES', 'tasa_cambio_referencia': '800.0000'}
        self.assertEqual(tasa_del_gasto(ves), Decimal('800.0000'))
        bloques = armar_bloques_gastos([
            {'id': 1, 'categoria_nombre': 'Aseo', 'descripcion': 'Jabon', 'estado_pago': 'pendiente', 'fecha_gasto': date(2026, 9, 8),
             'monto': '5', 'total_bs': '4500.00', 'moneda_origen': 'USD', 'tasa_cambio_referencia': '800.0000'},
            {'id': 2, 'categoria_nombre': 'Aseo', 'descripcion': 'Cloro', 'estado_pago': 'abonada_parcial', 'fecha_gasto': date(2026, 9, 9),
             'monto': '5', 'total_bs': '4500.00', 'moneda_origen': 'USD', 'tasa_cambio_referencia': '800.0000'},
        ])
        self.assertEqual([f['descripcion'] for f in bloques[0]['filas']], ['Jabon (pendiente)', 'Cloro (abonado parcial)'])

    def test_un_gasto_sin_tasa_no_suma_en_bs_pero_si_en_dolares(self):
        from datetime import date
        from sevens.pdf_reportes import armar_bloques_gastos
        bloque = armar_bloques_gastos([
            {'id': 1, 'categoria_nombre': 'Aseo', 'descripcion': 'Sin tasa', 'estado_pago': 'pagado', 'fecha_gasto': date(2026, 9, 8),
             'monto': '5', 'total_bs': None, 'moneda_origen': 'USD', 'tasa_cambio_referencia': None},
            {'id': 2, 'categoria_nombre': 'Aseo', 'descripcion': 'Con tasa', 'estado_pago': 'pagado', 'fecha_gasto': date(2026, 9, 9),
             'monto': '10', 'total_bs': '8000.00', 'moneda_origen': 'USD', 'tasa_cambio_referencia': '800.0000'},
        ])[0]
        self.assertEqual(bloque['sin_tasa'], 1)
        self.assertEqual(bloque['total_bs'], Decimal('8000.00'))
        self.assertEqual(bloque['total_usd'], Decimal('15.00'))


class TasaCuentaPrefacturaTests(TestCase):
    """
    La nota de entrega (y la factura) heredan la tasa de la pre-factura que se le dio al cliente mientras
    siga vigente y dentro de la ventana (60 min), aunque la tasa BCV cambie en el medio. Ver tasa_cuenta.py.
    """

    def setUp(self):
        from sevens.models import VGPreFactura
        self.VGPreFactura = VGPreFactura
        cajera_role, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        self.user = VGUsuario.objects.create_user(
            username='tc_cajera', password='claveCajera123', cedula='96000001', email='tc_cajera@sevens.test', id_role=cajera_role,
        )
        self.client.force_login(self.user)
        self.category = VGCategoriaProducto.objects.create(nombre='Platos TC')
        self.plato = VGProducto.objects.create(nombre='Plato TC', categoria=self.category, precio_venta='10.00', disponible=True)
        self.efectivo = VGMetodoPago.objects.create(nombre='Efectivo TC', moneda='USD', es_efectivo=True)
        self.banco_bs = VGMetodoPago.objects.create(nombre='Banco Bs TC', moneda='VES')
        _set_tasa_actual('100.0000')

    def pedido(self, total='10.00'):
        pedido = VGPedido.objects.create(usuario=self.user, tipo_pedido='local', estado='entregado', subtotal=total, total=total)
        VGDetallePedido.objects.create(pedido=pedido, producto=self.plato, cantidad=1, precio_unitario=total, estado='entregado')
        return pedido

    def prefactura(self, pedidos, **extra):
        r = self.client.post('/api/prefacturas/', data=json.dumps({'pedido_ids': [p.id for p in pedidos], **extra}), content_type='application/json')
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()

    def cobrar(self, pedidos, **extra):
        r = self.client.post('/api/pedidos/cobro/', data=json.dumps({
            'pedido_ids': [p.id for p in pedidos], 'metodo_pago_id': self.efectivo.id,
            'cliente_cedula': '96000111', 'cliente_nombre': 'Cliente TC', **extra,
        }), content_type='application/json')
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()['nota_entrega']

    def tasa_de_la_nota(self, nota):
        from sevens.models import VGNotaEntrega
        return VGNotaEntrega.objects.get(pk=nota['id']).tasa_cambio_referencia

    def envejecer(self, prefactura_id, minutos):
        from datetime import timedelta
        pasado = timezone.now() - timedelta(minutes=minutos)
        self.VGPreFactura.objects.filter(pk=prefactura_id).update(tasa_fijada_en=pasado, fecha_emision=pasado)

    def test_la_nota_conserva_la_tasa_de_la_prefactura_aunque_la_tasa_suba(self):
        pedido = self.pedido()
        pf = self.prefactura([pedido])['prefactura']
        _set_tasa_actual('120.0000')
        nota = self.cobrar([pedido])
        self.assertEqual(self.tasa_de_la_nota(nota), Decimal('100.0000'))
        self.assertEqual(nota['tasa_origen'], 'prefactura')
        self.assertEqual(nota['tasa_prefactura'], pf['codigo'])
        self.assertEqual(nota['tasa_cambio_referencia'], '100.0000')

    def test_la_nota_conserva_la_tasa_de_la_prefactura_aunque_la_tasa_baje(self):
        pedido = self.pedido()
        self.prefactura([pedido])
        _set_tasa_actual('80.0000')
        self.assertEqual(self.tasa_de_la_nota(self.cobrar([pedido])), Decimal('100.0000'))

    def test_pasada_la_ventana_se_usa_la_tasa_actual_y_se_avisa(self):
        pedido = self.pedido()
        pf = self.prefactura([pedido])['prefactura']
        self.envejecer(pf['id'], 61)
        _set_tasa_actual('120.0000')
        nota = self.cobrar([pedido])
        self.assertEqual(self.tasa_de_la_nota(nota), Decimal('120.0000'))
        self.assertEqual(nota['tasa_origen'], 'actual')
        self.assertTrue(nota['tasa_prefactura_vencida'])

    def test_dentro_de_la_ventana_todavia_vale(self):
        pedido = self.pedido()
        pf = self.prefactura([pedido])['prefactura']
        self.envejecer(pf['id'], 59)
        _set_tasa_actual('120.0000')
        self.assertEqual(self.tasa_de_la_nota(self.cobrar([pedido])), Decimal('100.0000'))

    def test_sin_prefactura_se_usa_la_tasa_actual_como_siempre(self):
        pedido = self.pedido()
        _set_tasa_actual('120.0000')
        nota = self.cobrar([pedido])
        self.assertEqual(self.tasa_de_la_nota(nota), Decimal('120.0000'))
        self.assertEqual(nota['tasa_origen'], 'actual')
        self.assertFalse(nota['tasa_prefactura_vencida'])

    def test_una_prefactura_anulada_se_ignora(self):
        pedido = self.pedido()
        pf = self.prefactura([pedido])['prefactura']
        self.assertEqual(self.client.post(f'/api/prefacturas/{pf["id"]}/anular/').status_code, 200)
        _set_tasa_actual('120.0000')
        self.assertEqual(self.tasa_de_la_nota(self.cobrar([pedido])), Decimal('120.0000'))

    def test_si_la_prefactura_cubre_solo_una_parte_de_lo_que_se_cobra_no_aplica(self):
        a, b = self.pedido(), self.pedido()
        self.prefactura([a])
        _set_tasa_actual('120.0000')
        self.assertEqual(self.tasa_de_la_nota(self.cobrar([a, b])), Decimal('120.0000'))

    def test_si_la_prefactura_cubre_mas_de_lo_que_se_cobra_si_aplica(self):
        a, b = self.pedido(), self.pedido()
        self.prefactura([a, b])
        _set_tasa_actual('120.0000')
        self.assertEqual(self.tasa_de_la_nota(self.cobrar([a])), Decimal('100.0000'))

    def test_la_cajera_puede_elegir_cobrar_a_la_tasa_actual(self):
        pedido = self.pedido()
        self.prefactura([pedido])
        _set_tasa_actual('120.0000')
        nota = self.cobrar([pedido], usar_tasa_actual=True)
        self.assertEqual(self.tasa_de_la_nota(nota), Decimal('120.0000'))
        self.assertEqual(nota['tasa_origen'], 'actual')

    def test_generar_la_prefactura_dos_veces_conserva_la_tasa_de_la_primera(self):
        pedido = self.pedido()
        primera = self.prefactura([pedido])
        _set_tasa_actual('120.0000')
        segunda = self.prefactura([pedido])
        self.assertFalse(primera['tasa_reutilizada'])
        self.assertTrue(segunda['tasa_reutilizada'])
        self.assertEqual(segunda['prefactura']['tasa_cambio_referencia'], '100.0000')
        self.assertNotEqual(primera['prefactura']['id'], segunda['prefactura']['id'])
        self.assertEqual(
            self.VGPreFactura.objects.get(pk=primera['prefactura']['id']).tasa_fijada_en,
            self.VGPreFactura.objects.get(pk=segunda['prefactura']['id']).tasa_fijada_en,
        )

    def test_renovar_la_tasa_congela_la_de_hoy_y_la_nota_usa_la_mas_reciente(self):
        pedido = self.pedido()
        self.prefactura([pedido])
        _set_tasa_actual('110.0000')
        renovada = self.prefactura([pedido], renovar_tasa=True)
        self.assertFalse(renovada['tasa_reutilizada'])
        self.assertEqual(renovada['prefactura']['tasa_cambio_referencia'], '110.0000')
        _set_tasa_actual('130.0000')
        self.assertEqual(self.tasa_de_la_nota(self.cobrar([pedido])), Decimal('110.0000'))

    def test_reimprimir_no_estira_la_tasa_vieja_mas_alla_de_la_ventana(self):
        pedido = self.pedido()
        primera = self.prefactura([pedido])['prefactura']
        self.envejecer(primera['id'], 50)
        segunda = self.prefactura([pedido])
        self.assertTrue(segunda['tasa_reutilizada'])
        # la copia hereda la hora de congelado de la primera: a los 61 min ya no vale ninguna de las dos
        self.envejecer(primera['id'], 61)
        self.envejecer(segunda['prefactura']['id'], 61)
        _set_tasa_actual('120.0000')
        tercera = self.prefactura([pedido])
        self.assertFalse(tercera['tasa_reutilizada'])
        self.assertEqual(tercera['prefactura']['tasa_cambio_referencia'], '120.0000')

    def test_el_abono_en_bolivares_saldando_la_nota_cuadra_con_lo_que_se_cotizo(self):
        from sevens.models import VGNotaEntrega, VGPago
        pedido = self.pedido('10.00')
        self.prefactura([pedido])          # el cliente ve $10 = Bs 1.000 a tasa 100
        _set_tasa_actual('120.0000')       # la tasa sube mientras espera
        nota = self.cobrar([pedido])
        r = self.client.post(
            f'/api/notas-entrega/{nota["id"]}/abonos/',
            data=json.dumps({'monto': '1000.00', 'metodo_pago_id': self.banco_bs.id, 'referencia': 'REF-TC-1'}),
            content_type='application/json',
        )
        self.assertEqual(r.status_code, 201, r.content)
        nota_db = VGNotaEntrega.objects.get(pk=nota['id'])
        self.assertEqual(nota_db.estado, 'pagada')
        self.assertEqual(nota_db.saldo_pendiente, Decimal('0'))
        pago = VGPago.objects.get(nota_entrega=nota_db)
        self.assertEqual(pago.tasa_cambio_referencia, Decimal('100.0000'))
        self.assertEqual((pago.monto * pago.tasa_cambio_referencia).quantize(Decimal('0.01')), Decimal('1000.00'))

    def test_el_listado_de_cobro_trae_las_prefacturas_con_tasa_vigente(self):
        pedido = self.pedido()
        pf = self.prefactura([pedido])['prefactura']
        r = self.client.get('/api/pedidos/cobro/')
        self.assertEqual(r.status_code, 200)
        vigentes = r.json()['prefacturas_tasa_vigente']
        self.assertEqual(len(vigentes), 1)
        self.assertEqual(vigentes[0]['codigo'], pf['codigo'])
        self.assertEqual(Decimal(vigentes[0]['tasa']), Decimal('100.0000'))
        self.assertEqual(vigentes[0]['pedido_ids'], [pedido.id])
        self.assertIn(vigentes[0]['minutos_restantes'], (59, 60))
        self.envejecer(pf['id'], 61)
        self.assertEqual(self.client.get('/api/pedidos/cobro/').json()['prefacturas_tasa_vigente'], [])

    def test_convertir_la_prefactura_en_factura_conserva_su_tasa(self):
        pedido = self.pedido()
        pf = self.prefactura([pedido])['prefactura']
        _set_tasa_actual('120.0000')
        r = self.client.post(f'/api/prefacturas/{pf["id"]}/convertir/')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['factura']['tasa_cambio_referencia'], '100.0000')

    def test_convertir_una_prefactura_vencida_usa_la_tasa_actual(self):
        pedido = self.pedido()
        pf = self.prefactura([pedido])['prefactura']
        self.envejecer(pf['id'], 61)
        _set_tasa_actual('120.0000')
        r = self.client.post(f'/api/prefacturas/{pf["id"]}/convertir/')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['factura']['tasa_cambio_referencia'], '120.0000')


class ReporteFacturadoPdfTests(TestCase):
    URL = '/api/admin/reportes/facturado-pdf/'

    def setUp(self):
        from datetime import datetime
        from sevens.models import VGMetodoPago, VGNotaEntrega, VGPago
        admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        cajera_role, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        self.admin = VGUsuario.objects.create_superuser(
            username='fpdf_admin', password='claveAdmin123', cedula='95000021', email='fpdf_admin@sevens.test', id_role=admin_role,
        )
        self.cajera = VGUsuario.objects.create_user(
            username='fpdf_cajera', password='claveCajera123', cedula='95000022', email='fpdf_cajera@sevens.test', id_role=cajera_role,
        )
        self.efectivo = VGMetodoPago.objects.create(nombre='Efectivo PDF test', moneda='USD', es_efectivo=True)
        self.banco = VGMetodoPago.objects.create(nombre='Pago movil PDF test', moneda='VES', cuenta_bancaria='Banesco')

        def nota(total, estado, saldo, dia, hora):
            creada = VGNotaEntrega.objects.create(
                metodo_pago=self.efectivo, total=Decimal(total), saldo_pendiente=Decimal(saldo),
                estado=estado, tasa_cambio_referencia=Decimal('100.0000'),
            )
            # fecha_emision es auto_now_add: se mueve de dia con update().
            fecha = timezone.make_aware(datetime(2026, 9, dia, hora, 30))
            VGNotaEntrega.objects.filter(pk=creada.pk).update(fecha_emision=fecha)
            return creada

        def pago(nota_entrega, metodo, monto, referencia=''):
            return VGPago.objects.create(
                nota_entrega=nota_entrega, monto=Decimal(monto), metodo_pago=metodo, estado='completado',
                tasa_cambio_referencia=Decimal('100.0000'), referencia=referencia, creado_por=self.admin,
            )

        # Dia 10: una pagada en dos abonos (efectivo + pago movil) y una sin pagar
        self.pagada = nota('30.00', 'pagada', '0', 10, 12)
        pago(self.pagada, self.efectivo, '10.00')
        pago(self.pagada, self.banco, '20.00', referencia='REF-998877')
        self.pendiente = nota('12.50', 'pendiente_pago', '12.50', 10, 19)
        # Dia 11: una anulada (el cuadre de caja tambien la suma al facturado)
        self.anulada = nota('40.00', 'anulada', '0', 11, 13)
        # Fuera del rango que se consulta
        self.fuera = nota('99.00', 'pagada', '0', 20, 9)

    def pedir(self, desde='2026-09-10', hasta='2026-09-11', usuario=None):
        from unittest import mock
        self.client.force_login(usuario or self.admin)
        with mock.patch('sevens.reportes_pdf_views.generar_pdf_facturado', return_value=b'%PDF-falso') as generar:
            r = self.client.get(f'{self.URL}?desde={desde}&hasta={hasta}')
        return r, generar

    def test_lo_pueden_descargar_administradores_y_cajeras(self):
        self.assertEqual(self.client.get(self.URL).status_code, 401)
        for usuario in (self.admin, self.cajera):
            r, _ = self.pedir(usuario=usuario)
            self.assertEqual(r.status_code, 200, usuario.username)

    def test_solo_acepta_get(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.post(self.URL).status_code, 405)

    def test_rechaza_rango_invertido_y_rango_demasiado_largo(self):
        self.client.force_login(self.admin)
        invertido = self.client.get(f'{self.URL}?desde=2026-09-11&hasta=2026-09-10')
        self.assertEqual(invertido.status_code, 400)
        largo = self.client.get(f'{self.URL}?desde=2026-01-01&hasta=2026-09-10')
        self.assertEqual(largo.status_code, 400)
        self.assertIn('92', largo.json()['message'])
        basura = self.client.get(f'{self.URL}?fecha=no-es-fecha')
        self.assertEqual(basura.status_code, 400)

    def test_nombre_del_archivo_para_un_dia_y_para_un_rango(self):
        self.client.force_login(self.admin)
        dia = self.client.get(f'{self.URL}?fecha=2026-09-10')
        self.assertEqual(dia['Content-Disposition'], 'attachment; filename="facturado-2026-09-10.pdf"')
        rango = self.client.get(f'{self.URL}?desde=2026-09-10&hasta=2026-09-11')
        self.assertEqual(rango['Content-Disposition'], 'attachment; filename="facturado-2026-09-10-al-2026-09-11.pdf"')
        for r in (dia, rango):
            self.assertEqual(r['Content-Type'], 'application/pdf')
            self.assertTrue(r.content.startswith(b'%PDF'))

    def test_un_dia_sin_notas_tambien_genera_pdf(self):
        self.client.force_login(self.admin)
        r = self.client.get(f'{self.URL}?fecha=2025-01-01')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b'%PDF'))

    def test_incluye_solo_las_notas_del_rango_y_su_total_es_el_del_cuadre(self):
        r, generar = self.pedir()
        self.assertEqual(r.status_code, 200)
        notas, desde, hasta = generar.call_args.args[:3]
        self.assertEqual({n['id'] for n in notas}, {self.pagada.id, self.pendiente.id, self.anulada.id})
        self.assertEqual((str(desde), str(hasta)), ('2026-09-10', '2026-09-11'))

        # El total que imprime el PDF es el "Facturado" que muestra el cuadre por rango.
        cuadre = self.client.get('/api/admin/reportes/cuadre-caja-rango/?desde=2026-09-10&hasta=2026-09-11').json()
        total_pdf = sum((Decimal(n['total']) for n in notas), Decimal('0'))
        self.assertEqual(total_pdf, Decimal(cuadre['resumen_ventas']['total_vendido']))
        self.assertEqual(total_pdf, Decimal('82.50'))

    def test_arma_un_bloque_por_dia_con_una_fila_por_abono(self):
        from sevens.pdf_reportes import armar_dias_facturado
        r, generar = self.pedir()
        notas = generar.call_args.args[0]
        dias = armar_dias_facturado(notas)

        self.assertEqual([str(d['fecha']) for d in dias], ['2026-09-10', '2026-09-11'])
        dia10, dia11 = dias
        # la pagada en dos abonos ocupa dos filas, la pendiente una
        self.assertEqual(len(dia10['filas']), 3)
        self.assertEqual(dia10['cantidad'], 2)
        self.assertEqual(dia10['total'], Decimal('42.50'))
        primera, segunda, pendiente = dia10['filas']
        self.assertTrue(primera[0].endswith('(abono 1 de 2)'))
        self.assertEqual(segunda[0], 'Abono 2 de 2')
        self.assertEqual(primera[1], '12:30')
        self.assertEqual(primera[3], '30,00')
        self.assertEqual(primera[4], 'Pagada')
        self.assertEqual(primera[5], 'Efectivo PDF test ($)')
        self.assertEqual(primera[8], '10,00')
        self.assertEqual(primera[9], '—')  # en dolares no hay tasa
        self.assertEqual(primera[10], '—')
        # el abono en bolivares trae banco, referencia y los Bs con la tasa del pago (20 x 100)
        self.assertEqual(segunda[5], 'Pago movil PDF test (Bs)')
        self.assertEqual(segunda[6], 'Banesco')
        self.assertEqual(segunda[7], 'REF-998877')
        self.assertEqual(segunda[9], '100,00')
        self.assertEqual(segunda[10], '2.000,00')
        # sin pagos: estado Pendiente y guiones
        self.assertEqual(pendiente[4], 'Pendiente')
        self.assertEqual(pendiente[5:], ['—', '—', '—', '—', '—', '—'])
        # la anulada se muestra como tal y cuenta en el total del dia
        self.assertEqual(dia11['filas'][0][4], 'Anulada')
        self.assertEqual((dia11['anuladas'], dia11['total_anuladas'], dia11['total']), (1, Decimal('40.00'), Decimal('40.00')))

    def test_la_hora_se_agrupa_en_hora_local_no_en_utc(self):
        from datetime import datetime
        from sevens.models import VGNotaEntrega
        # 10:30 pm en Caracas ya es el dia siguiente en UTC: tiene que seguir en el dia 12.
        tarde = VGNotaEntrega.objects.create(
            metodo_pago=self.efectivo, total=Decimal('5.00'), saldo_pendiente=Decimal('5.00'),
            estado='pendiente_pago', tasa_cambio_referencia=Decimal('100.0000'),
        )
        VGNotaEntrega.objects.filter(pk=tarde.pk).update(
            fecha_emision=timezone.make_aware(datetime(2026, 9, 12, 22, 30)),
        )
        r, generar = self.pedir(desde='2026-09-12', hasta='2026-09-12')
        notas = generar.call_args.args[0]
        self.assertEqual([n['id'] for n in notas], [tarde.id])
        self.assertEqual(str(notas[0]['fecha_emision'].date()), '2026-09-12')


class ReporteCuentasPorPagarPdfTests(TestCase):
    URL = '/api/admin/reportes/cuentas-por-pagar-pdf/'

    def setUp(self):
        from datetime import date, datetime
        from sevens.models import VGAbonoCompra, VGCategoriaGasto, VGCompra, VGGasto, VGMetodoPago
        admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        cajera_role, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        self.admin = VGUsuario.objects.create_superuser(
            username='cxp_admin', password='claveAdmin123', cedula='95000031', email='cxp_admin@sevens.test', id_role=admin_role,
        )
        self.cajera = VGUsuario.objects.create_user(
            username='cxp_cajera', password='claveCajera123', cedula='95000032', email='cxp_cajera@sevens.test', id_role=cajera_role,
        )
        _set_tasa_actual('900.0000')
        self.metodo = VGMetodoPago.objects.create(nombre='Banco CxP PDF test', moneda='VES')
        servicios = VGCategoriaGasto.objects.create(nombre='Servicios CxP test')

        def compra(proveedor, total, saldo, estado_pago, fecha_factura, pagada_el=None):
            creada = VGCompra.objects.create(
                proveedor_nombre=proveedor, numero_factura_proveedor=f'F-{proveedor[-1]}', estado='recibido',
                total=Decimal(total), saldo_pendiente=Decimal(saldo), estado_pago=estado_pago,
                tasa_cambio_referencia=Decimal('800.0000'), moneda_origen='VES',
                total_bs_factura=Decimal(total) * Decimal('800'), fecha_factura=fecha_factura,
            )
            if pagada_el:
                VGCompra.objects.filter(pk=creada.pk).update(fecha_actualizacion=timezone.make_aware(datetime(*pagada_el, 10, 0)))
            return creada

        def gasto(descripcion, monto, estado_pago, fecha_gasto, pagado_el=None):
            creado = VGGasto.objects.create(
                categoria=servicios, descripcion=descripcion, monto=Decimal(monto),
                saldo_pendiente=Decimal('0') if estado_pago == 'pagado' else Decimal(monto),
                estado_pago=estado_pago, fecha_gasto=fecha_gasto, tasa_cambio_referencia=Decimal('800.0000'),
            )
            if pagado_el:
                VGGasto.objects.filter(pk=creado.pk).update(fecha_actualizacion=timezone.make_aware(datetime(*pagado_el, 10, 0)))
            return creado

        self.lote_a = compra('Prov A', '100', '100', 'pendiente', date(2026, 9, 5))
        self.lote_b = compra('Prov B', '200', '50', 'abonada_parcial', date(2026, 9, 20))
        VGAbonoCompra.objects.create(
            compra=self.lote_b, monto=Decimal('150'), metodo_pago=self.metodo, tasa_cambio_referencia=Decimal('800.0000'),
        )
        # facturado en agosto pero pagado en septiembre
        self.lote_c = compra('Prov C', '80', '0', 'pagada', date(2026, 8, 10), pagada_el=(2026, 9, 15))
        self.gasto_d = gasto('Luz septiembre', '30', 'pendiente', date(2026, 9, 12))
        self.gasto_e = gasto('Agua agosto', '25', 'pagado', date(2026, 8, 30), pagado_el=(2026, 9, 2))
        self.gasto_f = gasto('Luz octubre', '40', 'pendiente', date(2026, 10, 2))

    def pedir(self, **filtros):
        from unittest import mock
        self.client.force_login(self.admin)
        consulta = '&'.join(f'{k}={v}' for k, v in filtros.items())
        with mock.patch('sevens.reportes_pdf_views.generar_pdf_cuentas_por_pagar', return_value=b'%PDF-falso') as generar:
            r = self.client.get(f'{self.URL}?{consulta}')
        return r, generar

    def ids(self, generar):
        return {(c['tipo'], c['id']) for c in generar.call_args.args[0]}

    def lote(self, c):
        return ('compra', c.id)

    def gasto(self, g):
        return ('gasto', g.id)

    def test_solo_administradores(self):
        self.assertEqual(self.client.get(self.URL).status_code, 401)
        self.client.force_login(self.cajera)
        self.assertEqual(self.client.get(self.URL).status_code, 401)

    def test_rechaza_filtros_invalidos(self):
        self.client.force_login(self.admin)
        for consulta in ('tipo=otro', 'estado=otro', 'desde=nada', 'desde=2026-09-30&hasta=2026-09-01'):
            self.assertEqual(self.client.get(f'{self.URL}?{consulta}').status_code, 400, consulta)

    def test_por_defecto_trae_lo_pendiente_de_lotes_y_gastos(self):
        r, generar = self.pedir()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(
            self.ids(generar),
            {self.lote(self.lote_a), self.lote(self.lote_b), self.gasto(self.gasto_d), self.gasto(self.gasto_f)},
        )

    def test_pagadas_se_filtran_por_la_fecha_en_que_se_pagaron(self):
        r, generar = self.pedir(estado='pagadas', desde='2026-09-01', hasta='2026-09-30')
        self.assertEqual(self.ids(generar), {self.lote(self.lote_c), self.gasto(self.gasto_e)})
        # facturadas en agosto, pero pagadas en septiembre: no entran en un rango de agosto
        r, generar = self.pedir(estado='pagadas', desde='2026-08-01', hasta='2026-08-31')
        self.assertEqual(self.ids(generar), set())

    def test_pendientes_se_filtran_por_la_fecha_de_la_cuenta(self):
        r, generar = self.pedir(estado='pendientes', desde='2026-09-01', hasta='2026-09-30')
        self.assertEqual(
            self.ids(generar), {self.lote(self.lote_a), self.lote(self.lote_b), self.gasto(self.gasto_d)},
        )

    def test_un_solo_extremo_del_rango_tambien_filtra(self):
        r, generar = self.pedir(estado='pendientes', desde='2026-09-15')
        self.assertEqual(self.ids(generar), {self.lote(self.lote_b), self.gasto(self.gasto_f)})
        r, generar = self.pedir(estado='pendientes', hasta='2026-09-10')
        self.assertEqual(self.ids(generar), {self.lote(self.lote_a)})

    def test_filtra_por_tipo(self):
        r, generar = self.pedir(tipo='compra')
        self.assertEqual({t for t, _ in self.ids(generar)}, {'compra'})
        self.assertEqual(len(self.ids(generar)), 2)
        r, generar = self.pedir(tipo='gasto')
        self.assertEqual(self.ids(generar), {self.gasto(self.gasto_d), self.gasto(self.gasto_f)})

    def test_todos_junta_pendientes_y_pagadas_del_rango(self):
        r, generar = self.pedir(estado='todos', desde='2026-09-01', hasta='2026-09-30')
        self.assertEqual(
            self.ids(generar),
            {
                self.lote(self.lote_a), self.lote(self.lote_b), self.lote(self.lote_c),
                self.gasto(self.gasto_d), self.gasto(self.gasto_e),
            },
        )

    def test_los_montos_son_los_de_la_pantalla(self):
        r, generar = self.pedir(tipo='compra', estado='pendientes')
        por_id = {c['id']: c for c in generar.call_args.args[0]}
        b = por_id[self.lote_b.id]
        pantalla = next(
            c for c in self.client.get('/api/cuentas-por-pagar/').json()['compras']
            if c['tipo'] == 'compra' and c['id'] == self.lote_b.id
        )
        self.assertEqual((b['total'], b['saldo'], b['total_bs'], b['saldo_bs']),
                         (pantalla['total'], pantalla['saldo_pendiente'], pantalla['total_bs'], pantalla['saldo_pendiente_bs']))
        self.assertEqual(b['estado'], 'abonada_parcial')
        self.assertEqual(Decimal(b['saldo']), Decimal('50'))
        self.assertEqual(Decimal(b['saldo_bs']), Decimal('40000.00'))  # 50 x 800

    def test_nombre_del_archivo_segun_los_filtros(self):
        self.client.force_login(self.admin)
        for consulta, esperado in (
            ('estado=pagadas&tipo=gasto&desde=2026-09-01&hasta=2026-09-30', 'cuentas-por-pagar-pagadas-gastos-2026-09-01-al-2026-09-30.pdf'),
            ('estado=todos&tipo=compra&desde=2026-09-01', 'cuentas-por-pagar-todas-lotes-desde-2026-09-01.pdf'),
        ):
            r = self.client.get(f'{self.URL}?{consulta}')
            self.assertEqual(r['Content-Disposition'], f'attachment; filename="{esperado}"')
            self.assertTrue(r.content.startswith(b'%PDF'))

    def test_arma_un_bloque_por_tipo_con_totales_que_cuadran(self):
        from datetime import date
        from sevens.pdf_reportes import armar_bloques_cuentas
        base = {'estado': 'pendiente', 'fecha_pago': None, 'detalle': ''}
        cuentas = [
            {**base, 'tipo': 'gasto', 'id': 7, 'titulo': 'Aseo', 'fecha': date(2026, 9, 9), 'total': '10.004', 'total_bs': '9000.00', 'saldo': '10.004', 'saldo_bs': '9000.00'},
            {**base, 'tipo': 'compra', 'id': 2, 'titulo': 'Prov', 'fecha': date(2026, 9, 20), 'total': '20.005', 'total_bs': '18000.00', 'saldo': '5.00', 'saldo_bs': '4500.00'},
            {**base, 'tipo': 'compra', 'id': 1, 'titulo': 'Prov', 'fecha': date(2026, 9, 5), 'total': '10', 'total_bs': None, 'saldo': '10', 'saldo_bs': None},
        ]
        bloques = armar_bloques_cuentas(cuentas)
        self.assertEqual([b['tipo'] for b in bloques], ['compra', 'gasto'])
        lotes = bloques[0]
        # ordenados por fecha; el total suma los montos ya redondeados a 2 decimales
        self.assertEqual([f[0] for f in lotes['filas']], ['#1', '#2'])
        self.assertEqual(lotes['total'], Decimal('30.01'))
        self.assertEqual(lotes['saldo'], Decimal('15.00'))
        # la cuenta sin tasa no suma en Bs y queda marcada
        self.assertEqual(lotes['total_bs'], Decimal('18000.00'))
        self.assertEqual(lotes['sin_tasa'], 1)
        self.assertEqual(lotes['filas'][0][6], '—')

    def test_responde_un_pdf_real_aunque_no_haya_cuentas(self):
        self.client.force_login(self.admin)
        for consulta in ('', 'estado=todos', 'estado=pagadas&desde=2025-01-01&hasta=2025-01-31'):
            r = self.client.get(f'{self.URL}?{consulta}')
            self.assertEqual(r.status_code, 200, consulta)
            self.assertEqual(r['Content-Type'], 'application/pdf')
            self.assertTrue(r.content.startswith(b'%PDF'), consulta)


class ReporteCuentasPorCobrarPdfTests(TestCase):
    URL = '/api/admin/reportes/cuentas-por-cobrar-pdf/'

    def setUp(self):
        from datetime import datetime
        from sevens.models import VGCliente, VGMetodoPago, VGNotaEntrega, VGPago
        admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        cajera_role, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        self.admin = VGUsuario.objects.create_superuser(
            username='cxc_admin', password='claveAdmin123', cedula='95000041', email='cxc_admin@sevens.test', id_role=admin_role,
        )
        self.cajera = VGUsuario.objects.create_user(
            username='cxc_cajera', password='claveCajera123', cedula='95000042', email='cxc_cajera@sevens.test', id_role=cajera_role,
        )
        _set_tasa_actual('900.0000')
        self.metodo = VGMetodoPago.objects.create(nombre='Efectivo CxC PDF test', moneda='USD', es_efectivo=True)
        self.maria = VGCliente.objects.create(nombre='Maria', apellido='Gomez', tipo_documento='V', numero_documento='11111111')
        self.pedro = VGCliente.objects.create(nombre='Pedro', apellido='Perez', tipo_documento='V', numero_documento='22222222')

        def nota(cliente, total, saldo, estado, dia):
            creada = VGNotaEntrega.objects.create(
                cliente=cliente, metodo_pago=self.metodo, total=Decimal(total), saldo_pendiente=Decimal(saldo),
                estado=estado, moneda='VES', tasa_cambio_referencia=Decimal('800.0000'),
            )
            # fecha_emision es auto_now_add: se mueve de fecha con update().
            fecha = timezone.make_aware(datetime(*dia, 12, 0))
            VGNotaEntrega.objects.filter(pk=creada.pk).update(fecha_emision=fecha)
            return creada

        self.pend_maria = nota(self.maria, '50.00', '50.00', 'pendiente_pago', (2026, 9, 5))
        self.abon_maria = nota(self.maria, '40.00', '10.00', 'abonada_parcial', (2026, 9, 20))
        self.pend_sin = nota(None, '15.00', '15.00', 'pendiente_pago', (2026, 9, 25))
        self.pagada_pedro = nota(self.pedro, '30.00', '0', 'pagada', (2026, 9, 10))
        pago = VGPago.objects.create(
            nota_entrega=self.pagada_pedro, monto=Decimal('30.00'), metodo_pago=self.metodo, estado='completado',
            creado_por=self.admin,
        )
        VGPago.objects.filter(pk=pago.pk).update(fecha_pago=timezone.make_aware(datetime(2026, 9, 11, 9, 0)))
        # anulada: nunca es una cuenta por cobrar, aunque conserve saldo
        self.anulada = nota(self.pedro, '20.00', '20.00', 'anulada', (2026, 9, 12))
        self.octubre = nota(self.pedro, '12.00', '12.00', 'pendiente_pago', (2026, 10, 2))

    def pedir(self, **filtros):
        from unittest import mock
        self.client.force_login(self.admin)
        consulta = '&'.join(f'{k}={v}' for k, v in filtros.items())
        with mock.patch('sevens.reportes_pdf_views.generar_pdf_cuentas_por_cobrar', return_value=b'%PDF-falso') as generar:
            r = self.client.get(f'{self.URL}?{consulta}')
        return r, generar

    def ids(self, generar):
        return {n['id'] for n in generar.call_args.args[0]}

    def test_lo_pueden_descargar_administradores_y_cajeras(self):
        self.assertEqual(self.client.get(self.URL).status_code, 401)
        for usuario in (self.admin, self.cajera):
            self.client.force_login(usuario)
            self.assertEqual(self.client.get(self.URL).status_code, 200, usuario.username)

    def test_rechaza_filtros_invalidos(self):
        self.client.force_login(self.admin)
        for consulta in ('estado=otro', 'desde=nada', 'desde=2026-09-30&hasta=2026-09-01'):
            self.assertEqual(self.client.get(f'{self.URL}?{consulta}').status_code, 400, consulta)

    def test_por_defecto_trae_solo_lo_pendiente_y_nunca_las_anuladas(self):
        r, generar = self.pedir()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(
            self.ids(generar),
            {self.pend_maria.id, self.abon_maria.id, self.pend_sin.id, self.octubre.id},
        )

    def test_pagadas_y_todas(self):
        r, generar = self.pedir(estado='pagadas')
        self.assertEqual(self.ids(generar), {self.pagada_pedro.id})
        r, generar = self.pedir(estado='todas')
        self.assertEqual(
            self.ids(generar),
            {self.pend_maria.id, self.abon_maria.id, self.pend_sin.id, self.octubre.id, self.pagada_pedro.id},
        )

    def test_filtra_por_rango_de_fecha_de_emision(self):
        r, generar = self.pedir(desde='2026-09-01', hasta='2026-09-30')
        self.assertEqual(self.ids(generar), {self.pend_maria.id, self.abon_maria.id, self.pend_sin.id})
        r, generar = self.pedir(desde='2026-09-15')
        self.assertEqual(self.ids(generar), {self.abon_maria.id, self.pend_sin.id, self.octubre.id})

    def test_filtra_por_cliente(self):
        for texto in ('maria', 'GOMEZ', 'maria%20gomez'):
            r, generar = self.pedir(estado='todas', cliente=texto)
            self.assertEqual(self.ids(generar), {self.pend_maria.id, self.abon_maria.id}, texto)
        r, generar = self.pedir(estado='todas', cliente='nadie')
        self.assertEqual(self.ids(generar), set())

    def test_el_saldo_en_bs_es_el_de_la_pantalla_con_la_tasa_de_cobro_de_hoy(self):
        r, generar = self.pedir()
        por_id = {n['id']: n for n in generar.call_args.args[0]}
        fiado = por_id[self.pend_maria.id]
        pantalla = self.client.get(f'/api/notas-entrega/{self.pend_maria.id}/').json()['nota_entrega']
        # nota de un dia anterior: se cobra a la tasa BCV de hoy (900), no a la congelada (800)
        self.assertEqual(Decimal(fiado['tasa']), Decimal('900.0000'))
        self.assertEqual(Decimal(fiado['saldo_bs']), Decimal('45000.00'))
        self.assertEqual((fiado['tasa'], fiado['saldo_bs']), (pantalla['tasa_cobro_vigente'], pantalla['saldo_pendiente_bs_vigente']))
        self.assertGreater(fiado['dias'], 0)
        self.assertEqual(fiado['cliente'], 'Maria Gomez')
        self.assertEqual(por_id[self.pend_sin.id]['cliente'], '')

    def test_una_pagada_trae_la_fecha_de_pago_y_no_tiene_saldo(self):
        r, generar = self.pedir(estado='pagadas')
        pagada = generar.call_args.args[0][0]
        self.assertEqual(str(pagada['fecha_pago']), '2026-09-11')
        self.assertEqual(Decimal(pagada['saldo']), Decimal('0'))
        self.assertIsNone(pagada['dias'])
        self.assertIsNone(pagada['saldo_bs'])

    def test_agrupa_por_cliente_con_sin_cliente_al_final_y_totales_que_cuadran(self):
        from datetime import date
        from sevens.pdf_reportes import armar_bloques_clientes
        base = {'estado': 'pendiente_pago', 'fecha_pago': None, 'dias': 3}
        notas = [
            {**base, 'id': 3, 'codigo': 'C', 'cliente': '', 'fecha': date(2026, 9, 3), 'total': '10.004', 'saldo': '10.004', 'tasa': '900', 'saldo_bs': '9000.00'},
            # dos clientes distintos con el mismo nombre no se mezclan (se agrupa por id)
            {**base, 'id': 2, 'codigo': 'B', 'cliente_id': 8, 'cliente': 'Ana Lopez', 'fecha': date(2026, 9, 9), 'total': '20.005', 'saldo': '5.00', 'tasa': '900', 'saldo_bs': '4500.00'},
            {**base, 'id': 1, 'codigo': 'A', 'cliente_id': 5, 'cliente': 'Ana Lopez', 'fecha': date(2026, 9, 1), 'total': '10', 'saldo': '10', 'tasa': None, 'saldo_bs': None},
            {**base, 'id': 4, 'codigo': 'D', 'cliente': 'Zoe', 'fecha': date(2026, 9, 2), 'total': '1', 'saldo': '1', 'tasa': '900', 'saldo_bs': '900.00'},
        ]
        bloques = armar_bloques_clientes(notas)
        self.assertEqual([b['cliente'] for b in bloques], ['Ana Lopez', 'Ana Lopez', 'Zoe', 'Sin cliente'])
        self.assertEqual([b['filas'][0][0] for b in bloques], ['A', 'B', 'D', 'C'])
        ana = bloques[0]
        self.assertEqual(ana['saldo'], Decimal('10.00'))
        self.assertEqual(ana['sin_tasa'], 1)  # tiene saldo y no tiene tasa: no suma en Bs
        self.assertEqual(ana['saldo_bs'], Decimal('0'))
        self.assertEqual(ana['filas'][0][7], '—')
        sin = bloques[-1]
        self.assertEqual(sin['total'], Decimal('10.00'))
        self.assertEqual(sin['filas'][0][7], '900,00')

    def test_responde_un_pdf_real_con_el_nombre_segun_los_filtros(self):
        self.client.force_login(self.admin)
        r = self.client.get(f'{self.URL}?estado=todas&desde=2026-09-01&hasta=2026-09-30')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r['Content-Type'], 'application/pdf')
        self.assertEqual(r['Content-Disposition'], 'attachment; filename="cuentas-por-cobrar-todas-2026-09-01-al-2026-09-30.pdf"')
        self.assertTrue(r.content.startswith(b'%PDF'))
        vacio = self.client.get(f'{self.URL}?cliente=nadie')
        self.assertEqual(vacio.status_code, 200)
        self.assertTrue(vacio.content.startswith(b'%PDF'))


class DeliveryZonasInicialesTests(TestCase):
    def test_la_migracion_deja_las_tres_zonas_inactivas_y_sin_precio(self):
        from sevens.models import VGZonaDelivery
        zonas = {z.nombre: z for z in VGZonaDelivery.objects.all()}
        self.assertEqual(set(zonas), {'Cerca', 'Media', 'Lejos'})
        for zona in zonas.values():
            self.assertFalse(zona.activo)
            self.assertEqual(zona.tarifa, Decimal('0'))


class DeliveryCargoTests(TestCase):
    """
    El delivery se cobra como un cargo propio del pedido (no como producto ni ingrediente), con tres
    tarifas por zona que el administrador configura y que la cajera puede cambiar. Ver delivery.py.
    """

    def setUp(self):
        from sevens.models import VGZonaDelivery
        admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        cajera_role, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        mesero_role, _ = VGRol.objects.get_or_create(nombre_role='Mesero')
        self.admin = VGUsuario.objects.create_superuser(
            username='dl_admin', password='claveAdmin123', cedula='97000001', email='dl_admin@sevens.test', id_role=admin_role,
        )
        self.cajera = VGUsuario.objects.create_user(
            username='dl_cajera', password='claveCajera123', cedula='97000002', email='dl_cajera@sevens.test', id_role=cajera_role,
        )
        self.mesero = VGUsuario.objects.create_user(
            username='dl_mesero', password='claveMesero123', cedula='97000003', email='dl_mesero@sevens.test', id_role=mesero_role,
        )
        categoria = VGCategoriaProducto.objects.create(nombre='Platos DL', no_requiere_cocina=True)
        self.plato = VGProducto.objects.create(nombre='Plato DL', categoria=categoria, precio_venta='10.00', costo_estimado='4.00', disponible=True)
        self.efectivo = VGMetodoPago.objects.create(nombre='Efectivo DL', moneda='USD', es_efectivo=True)
        _set_tasa_actual('100.0000')
        # La migracion deja Cerca/Media/Lejos inactivas y en 0: el admin les pone precio y las activa.
        VGZonaDelivery.objects.filter(nombre='Cerca').update(tarifa=Decimal('1.00'), activo=True)
        VGZonaDelivery.objects.filter(nombre='Media').update(tarifa=Decimal('2.00'), activo=True)
        self.cerca = VGZonaDelivery.objects.get(nombre='Cerca')
        self.media = VGZonaDelivery.objects.get(nombre='Media')
        self.lejos = VGZonaDelivery.objects.get(nombre='Lejos')  # sigue inactiva

    def post(self, url, payload=None, usuario=None):
        self.client.force_login(usuario or self.cajera)
        return self.client.post(url, data=json.dumps(payload or {}), content_type='application/json')

    def crear(self, usuario=None, tipo='delivery', **extra):
        payload = {
            'tipo_pedido': tipo, 'cliente_nombre': 'Cliente DL',
            'items': [{'product_id': self.plato.id, 'cantidad': 2}],
            **extra,
        }
        return self.post('/api/pedidos/', payload, usuario)

    def pedido(self, respuesta):
        self.assertEqual(respuesta.status_code, 201, respuesta.content)
        return VGPedido.objects.get(pk=respuesta.json()['pedido']['id'])

    # --- registrar el pedido -------------------------------------------------------------------
    def test_con_zona_cobra_la_tarifa_y_la_suma_al_total(self):
        pedido = self.pedido(self.crear(zona_delivery_id=self.media.id))
        self.assertEqual(pedido.subtotal, Decimal('20.00'))
        self.assertEqual(pedido.cargo_delivery, Decimal('2.00'))
        self.assertEqual(pedido.total, Decimal('22.00'))
        self.assertEqual((pedido.zona_delivery_id, pedido.zona_delivery_nombre, pedido.tarifa_delivery), (self.media.id, 'Media', Decimal('2.00')))

    def test_la_cajera_puede_cambiar_el_monto_y_queda_la_tarifa_original(self):
        pedido = self.pedido(self.crear(zona_delivery_id=self.media.id, cargo_delivery='1.50'))
        self.assertEqual(pedido.cargo_delivery, Decimal('1.50'))
        self.assertEqual(pedido.total, Decimal('21.50'))
        self.assertEqual(pedido.tarifa_delivery, Decimal('2.00'))

    def test_la_cajera_puede_poner_un_monto_sin_zona_incluso_cero(self):
        pedido = self.pedido(self.crear(cargo_delivery='3.25'))
        self.assertEqual((pedido.cargo_delivery, pedido.total, pedido.zona_delivery_id), (Decimal('3.25'), Decimal('23.25'), None))
        gratis = self.pedido(self.crear(zona_delivery_id=self.media.id, cargo_delivery='0'))
        self.assertEqual((gratis.cargo_delivery, gratis.total), (Decimal('0.00'), Decimal('20.00')))

    def test_un_mesero_solo_puede_mandar_la_tarifa_de_la_zona(self):
        r = self.crear(usuario=self.mesero, zona_delivery_id=self.media.id, cargo_delivery='0.50')
        self.assertEqual(r.status_code, 400)
        self.assertIn('caja o administracion', r.json()['message'])
        ok = self.pedido(self.crear(usuario=self.mesero, zona_delivery_id=self.media.id, cargo_delivery='2.00'))
        self.assertEqual(ok.cargo_delivery, Decimal('2.00'))

    def test_un_pedido_que_no_es_delivery_nunca_cobra_envio(self):
        pedido = self.pedido(self.crear(tipo='llevar', zona_delivery_id=self.media.id, cargo_delivery='5'))
        self.assertEqual((pedido.cargo_delivery, pedido.total, pedido.zona_delivery_id), (Decimal('0.00'), Decimal('20.00'), None))

    def test_una_ronda_agregada_al_delivery_no_repite_el_cargo(self):
        original = self.pedido(self.crear(zona_delivery_id=self.media.id))
        ronda = self.pedido(self.crear(zona_delivery_id=self.media.id, grupo_pedido_id=original.id))
        self.assertEqual((ronda.cargo_delivery, ronda.total), (Decimal('0.00'), Decimal('20.00')))
        self.assertEqual(original.cargo_delivery, Decimal('2.00'))

    def test_rechaza_zonas_inactivas_inexistentes_y_montos_invalidos(self):
        for extra in ({'zona_delivery_id': self.lejos.id}, {'zona_delivery_id': 999999}, {'zona_delivery_id': 'abc'},
                      {'cargo_delivery': '-1'}, {'cargo_delivery': 'mucho'}):
            r = self.crear(**extra)
            self.assertEqual(r.status_code, 400, extra)

    def test_delivery_sin_zona_ni_monto_no_cobra_envio_como_antes(self):
        pedido = self.pedido(self.crear())
        self.assertEqual((pedido.cargo_delivery, pedido.total), (Decimal('0.00'), Decimal('20.00')))

    # --- editar / quitar items ------------------------------------------------------------------
    def test_editar_el_pedido_conserva_el_cargo_y_cambiar_a_llevar_lo_quita(self):
        pedido = self.pedido(self.crear(zona_delivery_id=self.media.id))
        # un pedido de categoria sin cocina nace 'entregado'; se fuerza 'pendiente' para poder editarlo
        VGPedido.objects.filter(pk=pedido.pk).update(estado='pendiente')
        base = {'tipo_pedido': 'delivery', 'cliente_nombre': 'Cliente DL', 'items': [{'product_id': self.plato.id, 'cantidad': 3}]}
        r = self.post(f'/api/pedidos/{pedido.id}/actualizar/', base)
        self.assertEqual(r.status_code, 200, r.content)
        pedido.refresh_from_db()
        self.assertEqual((pedido.subtotal, pedido.cargo_delivery, pedido.total), (Decimal('30.00'), Decimal('2.00'), Decimal('32.00')))
        VGPedido.objects.filter(pk=pedido.pk).update(estado='pendiente')
        r = self.post(f'/api/pedidos/{pedido.id}/actualizar/', {**base, 'tipo_pedido': 'llevar'})
        self.assertEqual(r.status_code, 200, r.content)
        pedido.refresh_from_db()
        self.assertEqual((pedido.cargo_delivery, pedido.total, pedido.zona_delivery_id), (Decimal('0.00'), Decimal('30.00'), None))

    def test_quitar_un_item_no_pierde_el_cargo(self):
        r = self.post('/api/pedidos/', {
            'tipo_pedido': 'delivery', 'cliente_nombre': 'Cliente DL', 'zona_delivery_id': self.media.id,
            'items': [{'product_id': self.plato.id, 'cantidad': 1}, {'product_id': self.plato.id, 'cantidad': 1, 'notas': 'otro'}],
        })
        pedido = self.pedido(r)
        self.assertEqual(pedido.total, Decimal('22.00'))
        detalle = pedido.detalles.first()
        r = self.post(f'/api/pedidos/{pedido.id}/items/{detalle.id}/eliminar/', {'motivo': 'se equivoco'})
        self.assertIn(r.status_code, (200, 201), r.content)
        pedido.refresh_from_db()
        self.assertEqual((pedido.subtotal, pedido.total), (Decimal('10.00'), Decimal('12.00')))

    # --- cambiar el cargo ya registrado ---------------------------------------------------------
    def test_caja_puede_cambiar_el_cargo_de_un_pedido_ya_registrado(self):
        pedido = self.pedido(self.crear(zona_delivery_id=self.media.id))
        r = self.post(f'/api/pedidos/{pedido.id}/delivery/', {'cargo_delivery': '1'})
        self.assertEqual(r.status_code, 200, r.content)
        pedido.refresh_from_db()
        self.assertEqual((pedido.cargo_delivery, pedido.total, pedido.zona_delivery_nombre, pedido.tarifa_delivery),
                         (Decimal('1.00'), Decimal('21.00'), 'Media', Decimal('2.00')))
        r = self.post(f'/api/pedidos/{pedido.id}/delivery/', {'zona_delivery_id': self.cerca.id})
        pedido.refresh_from_db()
        self.assertEqual((pedido.cargo_delivery, pedido.total, pedido.zona_delivery_nombre), (Decimal('1.00'), Decimal('21.00'), 'Cerca'))

    def test_cambiar_el_cargo_valida_permiso_tipo_estado_y_ronda(self):
        pedido = self.pedido(self.crear(zona_delivery_id=self.media.id))
        self.assertEqual(self.post(f'/api/pedidos/{pedido.id}/delivery/', {'cargo_delivery': '1'}, self.mesero).status_code, 401)
        self.assertEqual(self.post(f'/api/pedidos/{pedido.id}/delivery/', {}).status_code, 400)
        self.assertEqual(self.post(f'/api/pedidos/{pedido.id}/delivery/', {'cargo_delivery': '-3'}).status_code, 400)
        ronda = self.pedido(self.crear(grupo_pedido_id=pedido.id))
        self.assertEqual(self.post(f'/api/pedidos/{ronda.id}/delivery/', {'cargo_delivery': '1'}).status_code, 400)
        llevar = self.pedido(self.crear(tipo='llevar'))
        self.assertEqual(self.post(f'/api/pedidos/{llevar.id}/delivery/', {'cargo_delivery': '1'}).status_code, 400)
        VGPedido.objects.filter(pk=pedido.pk).update(estado='pagado')
        self.assertEqual(self.post(f'/api/pedidos/{pedido.id}/delivery/', {'cargo_delivery': '1'}).status_code, 409)

    # --- cobro, nota, cuenta del cliente y ticket ----------------------------------------------
    def test_la_nota_de_entrega_incluye_el_delivery_como_linea_aparte(self):
        from sevens.impresion_lpd import _build_recibo_bytes
        pedido = self.pedido(self.crear(zona_delivery_id=self.media.id))
        r = self.post('/api/pedidos/cobro/', {
            'pedido_ids': [pedido.id], 'metodo_pago_id': self.efectivo.id,
            'cliente_cedula': '97000111', 'cliente_nombre': 'Cliente DL',
        })
        self.assertEqual(r.status_code, 201, r.content)
        nota = r.json()['nota_entrega']
        self.assertEqual(Decimal(nota['total']), Decimal('22.00'))

        detalle = self.client.get(f'/api/notas-entrega/{nota["id"]}/').json()['nota_entrega']
        self.assertEqual(Decimal(detalle['cargo_delivery']), Decimal('2.00'))
        self.assertEqual(detalle['zona_delivery'], 'Media')
        # no es un item: la lista de productos de la nota no lo trae
        self.assertEqual({item['producto'] for item in detalle['items']}, {'Plato DL'})

        # el ticket suma: Subtotal 20 + Delivery (Media) 2 = TOTAL 22
        pedido.refresh_from_db()
        ticket = _build_recibo_bytes([pedido], self.efectivo, 'REF', Decimal('22.00'), Decimal('100.0000'), titulo='NOTA DE ENTREGA', codigo='X')
        texto = ticket.decode('cp1252', errors='replace')
        self.assertIn('Delivery (Media): $2.00', texto)
        self.assertIn('Subtotal: $20.00', texto)
        self.assertIn('TOTAL: $22.00', texto)

    def test_la_cuenta_del_cliente_trae_el_delivery_como_linea(self):
        pedido = self.pedido(self.crear(zona_delivery_id=self.media.id))
        r = self.post('/api/prefacturas/', {'pedido_ids': [pedido.id]})
        self.assertEqual(r.status_code, 201, r.content)
        prefactura = r.json()['prefactura']
        lineas = {linea['descripcion']: linea for linea in prefactura['lineas']}
        self.assertIn('Delivery (Media)', lineas)
        self.assertEqual(Decimal(lineas['Delivery (Media)']['precio_unitario']), Decimal('2.00'))
        # los precios incluyen IVA: la cuenta del cliente suma lo mismo que el total del pedido (20 + 2 de delivery)
        self.assertEqual(Decimal(prefactura['total']), Decimal('22.00'))

    def test_el_delivery_no_aparece_en_cocina(self):
        pedido = self.pedido(self.crear(zona_delivery_id=self.media.id))
        pedido.refresh_from_db()
        self.assertEqual([d.producto.nombre for d in pedido.detalles.all()], ['Plato DL'])

    # --- zonas ----------------------------------------------------------------------------------
    def test_las_zonas_activas_las_ve_cualquier_usuario_con_sesion(self):
        self.client.logout()
        self.assertEqual(self.client.get('/api/delivery/zonas/').status_code, 401)
        self.client.force_login(self.mesero)
        r = self.client.get('/api/delivery/zonas/').json()
        self.assertEqual([z['nombre'] for z in r['zonas']], ['Cerca', 'Media'])
        self.assertFalse(r['puede_cambiar_monto'])
        self.client.force_login(self.cajera)
        self.assertTrue(self.client.get('/api/delivery/zonas/').json()['puede_cambiar_monto'])
        # solo el admin ve las inactivas
        self.assertEqual(len(self.client.get('/api/delivery/zonas/?todas=1').json()['zonas']), 2)
        self.client.force_login(self.admin)
        self.assertEqual(len(self.client.get('/api/delivery/zonas/?todas=1').json()['zonas']), 3)

    def test_el_admin_crea_edita_y_activa_zonas(self):
        r = self.post('/api/delivery/zonas/', {'action': 'update', 'id': self.lejos.id, 'nombre': 'Lejos', 'tarifa': '3.5'}, self.cajera)
        self.assertEqual(r.status_code, 401)
        r = self.post('/api/delivery/zonas/', {'action': 'update', 'id': self.lejos.id, 'nombre': 'Lejos', 'tarifa': '3.5'}, self.admin)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['zona']['tarifa'], '3.50')
        r = self.post('/api/delivery/zonas/', {'action': 'toggle', 'id': self.lejos.id}, self.admin)
        self.assertTrue(r.json()['zona']['activo'])
        r = self.post('/api/delivery/zonas/', {'action': 'create', 'nombre': 'Centro', 'tarifa': '0.75'}, self.admin)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.post('/api/delivery/zonas/', {'action': 'create', 'nombre': 'centro', 'tarifa': '1'}, self.admin).status_code, 400)
        self.assertEqual(self.post('/api/delivery/zonas/', {'action': 'create', 'nombre': 'Otra', 'tarifa': '-1'}, self.admin).status_code, 400)
        self.assertEqual(self.post('/api/delivery/zonas/', {'action': 'create', 'nombre': ' ', 'tarifa': '1'}, self.admin).status_code, 400)

    def test_cambiar_la_tarifa_no_toca_los_pedidos_ya_registrados(self):
        pedido = self.pedido(self.crear(zona_delivery_id=self.media.id))
        self.post('/api/delivery/zonas/', {'action': 'update', 'id': self.media.id, 'nombre': 'Intermedia', 'tarifa': '9'}, self.admin)
        pedido.refresh_from_db()
        self.assertEqual((pedido.cargo_delivery, pedido.zona_delivery_nombre, pedido.total), (Decimal('2.00'), 'Media', Decimal('22.00')))


class EstadoResultadosCostoDeVentasTests(TestCase):
    """
    Estado de resultados: ventas − costo de lo vendido = utilidad bruta; utilidad bruta − gastos = utilidad
    neta. Las compras a proveedores (lotes) no suman. Ver reporte_estado_resultados_view.
    """

    URL = '/api/admin/reportes/estado-resultados/'

    def setUp(self):
        admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.admin = VGUsuario.objects.create_superuser(
            username='er_admin', password='claveAdmin123', cedula='98000001', email='er_admin@sevens.test', id_role=admin_role,
        )
        self.client.force_login(self.admin)
        self.hoy = timezone.localdate()
        self.categoria = VGCategoriaProducto.objects.create(nombre='Platos ER')
        self.plato = VGProducto.objects.create(nombre='Plato ER', categoria=self.categoria, precio_venta='10.00', disponible=True)
        self.metodo = VGMetodoPago.objects.create(nombre='Efectivo ER', moneda='USD', es_efectivo=True)
        _set_tasa_actual('100.0000')

    def venta(self, cantidad=2, precio='10.00', costo='4.00', margen=None, estado='pagada', saldo='0', total=None, tasa='100.0000'):
        """Una nota de entrega con un pedido de `cantidad` platos; `costo` es el costo congelado al cobrar."""
        subtotal = Decimal(precio) * cantidad
        pedido = VGPedido.objects.create(
            usuario=self.admin, tipo_pedido='llevar', estado='pagado', subtotal=subtotal, total=subtotal,
        )
        VGDetallePedido.objects.create(
            pedido=pedido, producto=self.plato, cantidad=cantidad, precio_unitario=Decimal(precio), estado='entregado',
            costo_unitario_venta=Decimal(costo) if costo is not None else None,
            margen_produccion_pct_venta=Decimal(margen) if margen is not None else None,
        )
        nota = VGNotaEntrega.objects.create(
            metodo_pago=self.metodo, total=Decimal(total) if total is not None else subtotal, saldo_pendiente=Decimal(saldo),
            estado=estado, tasa_cambio_referencia=Decimal(tasa),
        )
        nota.pedidos.set([pedido])
        return nota

    def reporte(self):
        r = self.client.get(f'{self.URL}?desde={self.hoy.isoformat()}&hasta={self.hoy.isoformat()}')
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def test_ventas_menos_costo_da_la_utilidad_bruta_y_menos_gastos_la_neta(self):
        self.venta(cantidad=2, precio='10.00', costo='4.00')   # vende 20, cuesta 8
        self.venta(cantidad=1, precio='30.00', costo='12.50')  # vende 30, cuesta 12.50
        categoria = VGCategoriaGasto.objects.create(nombre='Servicios ER')
        VGGasto.objects.create(
            categoria=categoria, descripcion='Luz', monto=Decimal('15.00'), saldo_pendiente=0, estado_pago='pagado',
            fecha_gasto=self.hoy, tasa_cambio_referencia=Decimal('100.0000'),
        )
        data = self.reporte()
        self.assertEqual(data['ventas_total'], '50.00')
        self.assertEqual(data['costo_ventas'], '20.50')
        self.assertEqual(data['utilidad_bruta'], '29.50')
        self.assertEqual(data['utilidad_bruta_pct'], '59.00')
        self.assertEqual(data['gastos_total'], '15.00')
        self.assertEqual(data['utilidad_neta'], '14.50')
        self.assertEqual(data['utilidad_neta_pct'], '29.00')
        self.assertEqual(data['costo_lineas_estimadas'], 0)
        # en bolivares: venta y costo a la tasa de esa misma venta
        self.assertEqual(data['costo_ventas_bs'], '2050.00')
        self.assertEqual(data['utilidad_bruta_bs'], '2950.00')
        self.assertEqual(data['utilidad_neta_bs'], '1450.00')

    def test_las_compras_a_proveedores_no_suman_ni_aparecen_en_el_desglose(self):
        from sevens.models import VGAbonoCompra, VGCompra
        compra = VGCompra.objects.create(
            proveedor_nombre='Proveedor ER', estado='recibido', total=Decimal('500'), saldo_pendiente=Decimal('0'),
            estado_pago='pagada', tasa_cambio_referencia=Decimal('100.0000'), moneda_origen='USD',
        )
        VGAbonoCompra.objects.create(
            compra=compra, monto=Decimal('500'), metodo_pago=self.metodo, tasa_cambio_referencia=Decimal('100.0000'),
        )
        self.venta(cantidad=1, precio='10.00', costo='4.00')
        data = self.reporte()
        self.assertEqual(data['gastos_total'], '0.00')
        self.assertEqual(data['gastos_por_categoria'], [])
        self.assertEqual(data['utilidad_neta'], '6.00')

    def test_una_nota_abonada_a_medias_cuenta_la_misma_fraccion_de_la_venta_y_del_costo(self):
        # vende 40, cobro 10 (25%): vende 10 y su costo es el 25% de 16
        self.venta(cantidad=2, precio='20.00', costo='8.00', estado='abonada_parcial', saldo='30.00')
        data = self.reporte()
        self.assertEqual(data['ventas_total'], '10.00')
        self.assertEqual(data['costo_ventas'], '4.00')
        self.assertEqual(data['utilidad_bruta'], '6.00')

    def test_las_notas_pendientes_y_anuladas_no_suman_ni_venta_ni_costo(self):
        self.venta(estado='pendiente_pago', saldo='20.00')
        self.venta(estado='anulada', saldo='0')
        data = self.reporte()
        self.assertEqual((data['ventas_total'], data['costo_ventas'], data['utilidad_bruta']), ('0.00', '0.00', '0.00'))

    def test_el_costo_congelado_con_margen_de_produccion_no_se_suma_dos_veces(self):
        # receta: el costo congelado (11) ya trae el 10% de margen; costo puro 10, con margen 11
        self.venta(cantidad=1, precio='20.00', costo='11.00', margen='10.00')
        self.assertEqual(self.reporte()['costo_ventas'], '11.00')

    def test_una_venta_sin_costo_congelado_usa_el_costo_actual_y_queda_marcada_como_estimada(self):
        self.venta(cantidad=1, precio='20.00', costo=None)
        data = self.reporte()
        self.assertEqual(data['costo_lineas_estimadas'], 1)
        self.assertEqual(data['ventas_total'], '20.00')

    def test_el_costo_coincide_con_el_reporte_de_margen_por_plato(self):
        self.venta(cantidad=3, precio='10.00', costo='4.00', margen='10.00')
        self.venta(cantidad=1, precio='25.00', costo='9.90')
        estado = self.reporte()
        r = self.client.get(f'/api/admin/reportes/margen-ganancia/?desde={self.hoy.isoformat()}&hasta={self.hoy.isoformat()}')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(estado['costo_ventas'], r.json()['totales']['costo_con_margen_total'])

    def test_avisa_de_los_productos_vendidos_sin_costo_configurado(self):
        # costo congelado 0: es el plato sin receta ni ingredientes anclados (el caso de las ventas viejas)
        self.venta(cantidad=2, precio='10.00', costo='0.00')   # vende 20, costo 0
        self.venta(cantidad=1, precio='30.00', costo='12.50')  # con costo: no entra al aviso
        data = self.reporte()
        aviso = data['ventas_sin_costo']
        self.assertEqual(aviso['total'], '20.00')
        self.assertEqual(aviso['pct_de_ventas'], '40.00')
        self.assertEqual(len(aviso['productos']), 1)
        fila = aviso['productos'][0]
        self.assertEqual(fila['producto_id'], self.plato.id)
        self.assertEqual(fila['nombre'], 'Plato ER')
        self.assertEqual(fila['motivo'], 'sin_receta')
        self.assertEqual(fila['unidades'], '2.00')
        self.assertEqual(fila['ventas'], '20.00')

    def test_sin_ventas_sin_costo_el_aviso_viene_vacio(self):
        self.venta(cantidad=1, precio='10.00', costo='4.00')
        aviso = self.reporte()['ventas_sin_costo']
        self.assertEqual(aviso, {'total': '0.00', 'pct_de_ventas': '0.00', 'productos': []})

    def test_el_aviso_cuenta_solo_la_parte_cobrada_de_una_nota_abonada(self):
        # vende 40, cobro 10 (25%): de esa venta sin costo, 10 cuentan
        self.venta(cantidad=2, precio='20.00', costo='0.00', estado='abonada_parcial', saldo='30.00')
        aviso = self.reporte()['ventas_sin_costo']
        self.assertEqual(aviso['total'], '10.00')
        self.assertEqual(aviso['pct_de_ventas'], '100.00')

    def test_distingue_el_producto_con_receta_cuyo_costo_es_cero(self):
        from sevens.models import VGIngrediente, VGRecetaProducto
        ingrediente = VGIngrediente.objects.create(
            nombre='Ingrediente ER', unidad_medida='g', stock_actual=Decimal('1000'), costo_unitario=Decimal('0'),
        )
        VGRecetaProducto.objects.create(producto=self.plato, ingrediente=ingrediente, cantidad_requerida=Decimal('100'))
        self.venta(cantidad=1, precio='10.00', costo='0.00')
        fila = self.reporte()['ventas_sin_costo']['productos'][0]
        self.assertEqual(fila['motivo'], 'costo_cero')

    def test_el_cargo_de_delivery_no_cuenta_como_venta_sin_costo(self):
        # nota de 15: 10 del plato (con costo) + 5 de delivery (no es un producto)
        self.venta(cantidad=1, precio='10.00', costo='4.00', total='15.00')
        data = self.reporte()
        self.assertEqual(data['ventas_total'], '15.00')
        self.assertEqual(data['ventas_sin_costo']['productos'], [])


class ReporteMargenPorPlatoPdfTests(TestCase):
    """PDF del margen de ganancia por plato (el detallado): mismos numeros que la pantalla, agrupado por plato."""

    URL = '/api/admin/reportes/margen-por-plato-pdf/'
    URL_PANTALLA = '/api/admin/reportes/margen-ganancia/'

    def setUp(self):
        admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        cajera_role, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        self.admin = VGUsuario.objects.create_superuser(
            username='mpdf_admin', password='claveAdmin123', cedula='96000001', email='mpdf_admin@sevens.test', id_role=admin_role,
        )
        self.cajera = VGUsuario.objects.create_user(
            username='mpdf_cajera', password='claveCajera123', cedula='96000002', email='mpdf_cajera@sevens.test', id_role=cajera_role,
        )
        self.hoy = timezone.localdate().isoformat()
        categoria = VGCategoriaProducto.objects.create(nombre='Platos MPDF')
        self.arepa = VGProducto.objects.create(nombre='Arepa MPDF', categoria=categoria, precio_venta='10.00', disponible=True)
        self.pizza = VGProducto.objects.create(nombre='Pizza MPDF', categoria=categoria, precio_venta='30.00', disponible=True)
        self.venta(self.arepa, cantidad=2, precio='10.00', costo='4.00')   # vende 20, cuesta 8
        self.venta(self.arepa, cantidad=1, precio='10.00', costo='4.00')   # vende 10, cuesta 4
        self.venta(self.pizza, cantidad=1, precio='30.00', costo='12.50')  # vende 30, cuesta 12.50

    def venta(self, producto, cantidad, precio, costo):
        subtotal = Decimal(precio) * cantidad
        pedido = VGPedido.objects.create(usuario=self.admin, tipo_pedido='llevar', estado='pagado', subtotal=subtotal, total=subtotal)
        VGDetallePedido.objects.create(
            pedido=pedido, producto=producto, cantidad=cantidad, precio_unitario=Decimal(precio), estado='entregado',
            costo_unitario_venta=Decimal(costo), margen_produccion_pct_venta=Decimal('0'),
        )
        # El reporte solo cuenta ventas cobradas: el pedido tiene su nota de entrega pagada.
        metodo, _ = VGMetodoPago.objects.get_or_create(nombre='Efectivo MPDF', defaults={'moneda': 'USD', 'es_efectivo': True})
        nota = VGNotaEntrega.objects.create(
            metodo_pago=metodo, total=subtotal, saldo_pendiente=Decimal('0'), estado='pagada',
            tasa_cambio_referencia=Decimal('100.0000'),
        )
        nota.pedidos.set([pedido])

    def pedir(self, usuario=None, **params):
        from unittest import mock
        self.client.force_login(usuario or self.admin)
        params.setdefault('desde', self.hoy)
        params.setdefault('hasta', self.hoy)
        with mock.patch('sevens.reportes_pdf_views.generar_pdf_margen_por_plato', return_value=b'%PDF-falso') as generar:
            r = self.client.get(self.URL, params)
        return r, generar

    def test_solo_lo_descarga_un_administrador_y_solo_por_get(self):
        self.assertEqual(self.client.get(self.URL).status_code, 401)
        r, _ = self.pedir(usuario=self.cajera)
        self.assertEqual(r.status_code, 401)
        r, _ = self.pedir()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.client.post(self.URL).status_code, 405)

    def test_rechaza_rango_invertido_rango_largo_y_plato_invalido(self):
        for params in (
            {'desde': '2026-09-11', 'hasta': '2026-09-10'},
            {'desde': '2026-01-01', 'hasta': '2026-12-31'},
            {'desde': 'no-es-fecha', 'hasta': '2026-09-10'},
            {'producto_id': 'abc'},
        ):
            r, generar = self.pedir(**params)
            self.assertEqual(r.status_code, 400, params)
            generar.assert_not_called()

    def test_un_plato_sin_ventas_en_el_rango_da_404(self):
        otro = VGProducto.objects.create(nombre='Sin ventas MPDF', categoria=self.arepa.categoria, precio_venta='5.00', disponible=True)
        r, generar = self.pedir(producto_id=otro.id)
        self.assertEqual(r.status_code, 404)
        generar.assert_not_called()

    def test_el_pdf_lleva_los_mismos_totales_y_secciones_que_la_pantalla(self):
        self.client.force_login(self.admin)
        pantalla = self.client.get(self.URL_PANTALLA, {'desde': self.hoy, 'hasta': self.hoy}).json()
        r, generar = self.pedir()
        self.assertEqual(r.status_code, 200)
        secciones, totales, total_lineas, desde, hasta = generar.call_args.args
        self.assertEqual(secciones, pantalla['secciones'])
        self.assertEqual(totales, pantalla['totales'])
        self.assertEqual(total_lineas, pantalla['total_lineas'])
        self.assertEqual(totales['ingreso_total'], '60.00')
        self.assertEqual(totales['costo_con_margen_total'], '24.50')
        self.assertEqual(totales['ganancia_monto'], '35.50')
        self.assertEqual({s['nombre'] for s in secciones}, {'Arepa MPDF', 'Pizza MPDF'})

    def test_con_producto_id_solo_va_ese_plato_con_sus_propios_totales(self):
        r, generar = self.pedir(producto_id=self.arepa.id)
        self.assertEqual(r.status_code, 200)
        secciones, totales, total_lineas, _desde, _hasta = generar.call_args.args
        self.assertEqual([s['nombre'] for s in secciones], ['Arepa MPDF'])
        self.assertEqual(total_lineas, 2)
        self.assertEqual(totales['ingreso_total'], '30.00')
        self.assertEqual(totales['costo_con_margen_total'], '12.00')
        self.assertEqual(totales['ganancia_monto'], '18.00')

    def test_genera_un_pdf_de_verdad_con_nombre_de_archivo_del_rango(self):
        self.client.force_login(self.admin)
        r = self.client.get(self.URL, {'desde': self.hoy, 'hasta': self.hoy})
        self.assertEqual(r.status_code, 200, r.content[:200])
        self.assertEqual(r['Content-Type'], 'application/pdf')
        self.assertTrue(r.content.startswith(b'%PDF'))
        self.assertIn('margen-por-plato', r['Content-Disposition'])

    def test_los_platos_con_muchas_ventas_se_parten_en_bloques_con_su_nombre(self):
        from sevens.pdf_reportes.margen_por_plato import FILAS_POR_BLOQUE, armar_secciones_margen_por_plato
        cantidad = FILAS_POR_BLOQUE * 2 + 5
        fila = {
            'detalle_id': 1, 'pedido_id': 7, 'nota_entrega_codigo': None, 'fecha_hora': '2026-10-01T12:00:00-04:00',
            'cantidad': '1', 'peso_gramos': None, 'unidad': 'unidad', 'ingreso': '10.00', 'costo': '4.00',
            'costo_con_margen': '4.00', 'ganancia_monto': '6.00', 'ganancia_pct': '60.00',
            'costo_estimado': False, 'margen_estimado': False,
        }
        seccion = {
            'producto_id': 1, 'nombre': 'Plato largo', 'categoria': 'Platos', 'filas': [dict(fila) for _ in range(cantidad)],
            'total_unidades': str(cantidad), 'total_kg': '0', 'total_ingreso': '10.00', 'total_costo': '4.00',
            'total_costo_con_margen': '4.00', 'total_ganancia_monto': '6.00', 'total_ganancia_pct': '60.00',
            'total_lineas': cantidad, 'tiene_costo_estimado': False, 'tiene_margen_estimado': False,
        }
        totales = {
            'ingreso_total': '10.00', 'costo_total': '4.00', 'costo_con_margen_total': '4.00',
            'ganancia_monto': '6.00', 'ganancia_pct': '60.00',
        }
        bloques = armar_secciones_margen_por_plato([seccion], totales)[1:]  # el primero es el resumen
        self.assertEqual(len(bloques), 3)
        self.assertEqual([b.titulo for b in bloques], ['Plato largo', 'Plato largo (continúa)', 'Plato largo (continúa)'])
        self.assertEqual(sum(len(b.filas) for b in bloques), cantidad)
        self.assertEqual([b.fila_total is not None for b in bloques], [False, False, True])


class CasheaFlujoTests(TestCase):
    """
    Cashea: la nota se cobra en dos partes (inicial real + financiado con la
    cuenta Cashea), el financiado no cuenta como disponible y la liquidación
    semanal (depósito en Bs a la tasa del día) lo mueve al banco con la
    comisión como gasto aparte.
    """

    def setUp(self):
        self.admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.admin = VGUsuario.objects.create_superuser(
            username='cashea_admin', password='claveAdmin123', cedula='90000077',
            email='cashea_admin@sevens.test', id_role=self.admin_role,
        )
        self.client.force_login(self.admin)
        self.efectivo, _ = VGMetodoPago.objects.get_or_create(
            nombre='Efectivo USD', defaults={'es_efectivo': True, 'moneda': 'USD'},
        )
        self.cashea = VGMetodoPago.objects.create(nombre='Cashea', moneda='USD', es_cashea=True)
        self.banesco = VGMetodoPago.objects.create(nombre='Banesco Bs', moneda='VES', cuenta_bancaria='Banesco')
        categoria = VGCategoriaProducto.objects.create(nombre='Cat cashea')
        self.producto = VGProducto.objects.create(
            nombre='Plato cashea', categoria=categoria, precio_venta='20.00', disponible=True,
        )
        _set_tasa_actual(250)

    def _post(self, url, cuerpo):
        return self.client.post(url, data=json.dumps(cuerpo), content_type='application/json')

    def _nota(self, precio='20.00', cedula='12345678'):
        pedido = VGPedido.objects.create(
            usuario=self.admin, tipo_pedido='local', estado='entregado', subtotal='0', total='0',
        )
        VGDetallePedido.objects.create(
            pedido=pedido, producto=self.producto, cantidad=1, precio_unitario=precio, estado='entregado',
        )
        VGPedido.objects.filter(pk=pedido.pk).update(subtotal=precio, total=precio)
        r = self._post('/api/pedidos/cobro/', {
            'pedido_ids': [pedido.id], 'cliente_cedula': cedula, 'cliente_nombre': 'Ana',
        })
        self.assertEqual(r.status_code, 201, r.content)
        return VGNotaEntrega.objects.order_by('-id').first()

    def _abonar(self, nota, metodo, monto, referencia=''):
        return self._post(f'/api/notas-entrega/{nota.id}/abonos/', {
            'monto': str(monto), 'metodo_pago_id': metodo.id, 'referencia': referencia,
        })

    def _cobrar_con_cashea(self, nota, inicial, financiado, orden):
        r = self._abonar(nota, self.efectivo, inicial)
        self.assertEqual(r.status_code, 201, r.content)
        r = self._abonar(nota, self.cashea, financiado, orden)
        self.assertEqual(r.status_code, 201, r.content)
        return r

    def test_cobro_en_dos_partes_deja_nota_pagada_y_cashea_no_es_disponible(self):
        from sevens.reportes import disponibilidad_por_cuenta
        nota = self._nota('20.00')
        r = self._abonar(nota, self.efectivo, '8')
        self.assertEqual(r.status_code, 201, r.content)

        # Orden de Cashea obligatoria y numérica.
        self.assertEqual(self._abonar(nota, self.cashea, '12').status_code, 400)
        self.assertEqual(self._abonar(nota, self.cashea, '12', 'abc').status_code, 400)
        # Mezclar efectivo con Cashea NO es un cambio de cuenta: no pide confirmación.
        r = self._abonar(nota, self.cashea, '12', '209485647')
        self.assertEqual(r.status_code, 201, r.content)
        data = r.json()
        self.assertEqual(data['nota_entrega']['estado'], 'pagada')
        self.assertEqual(Decimal(data['nota_entrega']['saldo_pendiente']), Decimal('0'))
        self.assertEqual(data['nota_entrega']['cashea_pendiente_usd'], '12.00')
        self.assertTrue(data['pago']['es_cashea'])
        self.assertIsNone(data['pago']['liquidacion_cashea'])

        # La misma orden no puede cobrarse dos veces.
        otra = self._nota('20.00', cedula='999')
        self._abonar(otra, self.efectivo, '8')
        r = self._abonar(otra, self.cashea, '12', '209485647')
        self.assertEqual(r.status_code, 400)

        cuentas, _bancos = disponibilidad_por_cuenta(timezone.localdate())
        por_id = {cuenta['id']: cuenta for cuenta in cuentas}
        self.assertEqual(por_id[self.efectivo.id]['saldo_disponible'], Decimal('16.000000'))
        self.assertTrue(por_id[self.cashea.id]['es_cashea'])
        self.assertEqual(por_id[self.cashea.id]['saldo_disponible'], Decimal('12.000000'))

        reporte = self.client.get('/api/admin/reportes/disponibilidad-cuentas/').json()
        self.assertEqual(Decimal(reporte['total_disponible']), Decimal('16'))
        self.assertEqual(Decimal(reporte['por_cobrar_cashea']), Decimal('12'))

    def _semana(self):
        """Una 'semana' que incluye hoy: los cobros del test se hacen hoy."""
        hoy = timezone.localdate()
        return {
            'periodo_desde': (hoy - timedelta(days=6)).isoformat(),
            'periodo_hasta': hoy.isoformat(),
        }

    def test_liquidacion_semanal_mueve_a_banco_y_comision_es_gasto(self):
        from sevens.models import VGLiquidacionCashea
        from sevens.reportes import disponibilidad_por_cuenta
        n1 = self._nota('20.00', cedula='111')
        n2 = self._nota('30.00', cedula='222')
        self._cobrar_con_cashea(n1, '8', '12', '209000001')
        self._cobrar_con_cashea(n2, '12', '18', '209000002')

        pendientes = self.client.get('/api/admin/cashea/pendientes/').json()
        self.assertEqual(pendientes['cantidad'], 2)
        self.assertEqual(pendientes['por_cobrar_usd'], '30.00')

        # Reporte de Cashea de la semana: financio 30, paga 27.60 (comision 2.40),
        # depositado en Bs a la tasa del dia que uso Cashea (260).
        deposito = Decimal('27.60') * Decimal('260')
        cuerpo = {
            **self._semana(),
            'cuenta_destino_id': self.banesco.id, 'deposito_bs': str(deposito),
            'monto_financiado_reporte': '30.00', 'total_pagar_usd': '27.60', 'referencia': 'DEP-1',
        }
        r = self._post('/api/admin/cashea/liquidaciones/', cuerpo)
        self.assertEqual(r.status_code, 201, r.content)
        liq = r.json()['liquidacion']
        self.assertEqual(liq['codigo'], 'CAS-000001')
        self.assertEqual(liq['neto_usd'], '27.60')
        self.assertEqual(liq['comision_usd'], '2.40')
        # La tasa que uso Cashea queda implicita: Bs depositados / total en USD.
        self.assertEqual(Decimal(liq['tasa_cambio']), Decimal('260.0000'))
        self.assertEqual(liq['periodo_desde'], cuerpo['periodo_desde'])

        cuentas, _ = disponibilidad_por_cuenta(timezone.localdate())
        por_id = {cuenta['id']: cuenta for cuenta in cuentas}
        # Por cobrar a Cashea queda en cero y el banco recibe EXACTAMENTE los Bs depositados.
        self.assertEqual(por_id[self.cashea.id]['saldo_disponible'], Decimal('0'))
        self.assertEqual(por_id[self.banesco.id]['saldo_disponible_bs'], deposito.quantize(Decimal('0.01')))
        self.assertEqual(por_id[self.banesco.id]['saldo_disponible'], Decimal('27.60'))

        # La comisión es un gasto aparte, pagado con la cuenta Cashea.
        gasto = VGLiquidacionCashea.objects.get().gasto
        self.assertEqual(gasto.categoria.nombre, 'Comisión Cashea')
        self.assertEqual(gasto.monto, Decimal('2.400000'))
        self.assertEqual(gasto.estado_pago, 'pagado')

        # Ya liquidados: no vuelven a salir como pendientes ni se pueden liquidar de nuevo.
        self.assertEqual(self.client.get('/api/admin/cashea/pendientes/').json()['cantidad'], 0)
        r = self._post('/api/admin/cashea/liquidaciones/', cuerpo)
        self.assertEqual(r.status_code, 400)

    def test_el_total_de_sevens_debe_coincidir_con_el_reporte_de_cashea(self):
        from sevens.models import VGLiquidacionCashea
        n1 = self._nota('20.00', cedula='111')
        n2 = self._nota('30.00', cedula='222')
        self._cobrar_con_cashea(n1, '8', '12', '209000001')
        self._cobrar_con_cashea(n2, '12', '18', '209000002')
        url = '/api/admin/cashea/liquidaciones/'
        base = {
            **self._semana(), 'cuenta_destino_id': self.banesco.id,
            'deposito_bs': '7176.00', 'total_pagar_usd': '27.60',
        }
        # El reporte dice 31 y Sevens suma 30: falta una orden, no se registra nada.
        r = self._post(url, {**base, 'monto_financiado_reporte': '31.00'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('No cuadra', r.json()['message'])
        self.assertEqual(r.json()['diferencia_usd'], '1.00')
        self.assertEqual(VGLiquidacionCashea.objects.count(), 0)
        self.assertEqual(self.client.get('/api/admin/cashea/pendientes/').json()['cantidad'], 2)

        # Una semana distinta (sin cobros) no encuentra nada que liquidar.
        r = self._post(url, {
            **base, 'monto_financiado_reporte': '30.00',
            'periodo_desde': '2020-01-06', 'periodo_hasta': '2020-01-12',
        })
        self.assertEqual(r.status_code, 400)

        # El periodo y los dos totales del reporte son obligatorios.
        self.assertEqual(self._post(url, {**base, 'monto_financiado_reporte': '30.00', 'periodo_desde': ''}).status_code, 400)
        self.assertEqual(self._post(url, {**base}).status_code, 400)
        self.assertEqual(
            self._post(url, {**base, 'monto_financiado_reporte': '30.00', 'total_pagar_usd': ''}).status_code, 400,
        )

        # Cuadra: se puede pagar un dia cualquiera de la semana siguiente.
        manana = (timezone.localdate() + timedelta(days=3)).isoformat()
        r = self._post(url, {**base, 'monto_financiado_reporte': '30.00', 'fecha_deposito': manana})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['liquidacion']['fecha_deposito'], manana)

    def test_liquidacion_rechaza_pago_mayor_y_se_puede_anular(self):
        from sevens.models import VGGasto, VGTransferenciaCuenta
        from sevens.reportes import disponibilidad_por_cuenta
        nota = self._nota('20.00')
        self._cobrar_con_cashea(nota, '8', '12', '209000009')
        url = '/api/admin/cashea/liquidaciones/'
        base = {**self._semana(), 'monto_financiado_reporte': '12.00'}

        # Cashea no puede pagar mas de lo que financio.
        r = self._post(url, {**base, 'cuenta_destino_id': self.banesco.id, 'deposito_bs': '3250', 'total_pagar_usd': '13.00'})
        self.assertEqual(r.status_code, 400)
        # La cuenta destino debe ser en Bs.
        r = self._post(url, {**base, 'cuenta_destino_id': self.efectivo.id, 'deposito_bs': '2750', 'total_pagar_usd': '11.00'})
        self.assertEqual(r.status_code, 400)

        r = self._post(url, {**base, 'cuenta_destino_id': self.banesco.id, 'deposito_bs': '2750', 'total_pagar_usd': '11.00'})
        self.assertEqual(r.status_code, 201, r.content)
        liq_id = r.json()['liquidacion']['id']

        r = self._post(url, {'action': 'anular', 'id': liq_id})
        self.assertEqual(r.status_code, 400)  # el motivo es obligatorio
        r = self._post(url, {'action': 'anular', 'id': liq_id, 'motivo': 'Bs mal digitados'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(VGTransferenciaCuenta.objects.count(), 0)
        self.assertEqual(VGGasto.objects.count(), 0)
        cuentas, _ = disponibilidad_por_cuenta(timezone.localdate())
        por_id = {cuenta['id']: cuenta for cuenta in cuentas}
        self.assertEqual(por_id[self.cashea.id]['saldo_disponible'], Decimal('12.000000'))
        self.assertEqual(por_id[self.banesco.id]['saldo_disponible'], Decimal('0'))
        self.assertEqual(self.client.get('/api/admin/cashea/pendientes/').json()['cantidad'], 1)

    def test_los_pendientes_muestran_la_deuda_en_bs_a_la_tasa_de_registro_y_a_la_actual(self):
        nota = self._nota('20.00')
        self._cobrar_con_cashea(nota, '8', '12', '209000007')
        # Despues del cobro sube la tasa: la deuda sigue en $12 pero vale mas Bs hoy.
        _set_tasa_actual(300)
        r = self.client.get('/api/admin/cashea/pendientes/').json()
        item = r['pendientes'][0]
        self.assertEqual(Decimal(item['tasa_registro']), Decimal('250'))
        self.assertEqual(Decimal(item['monto_bs_registro']), Decimal('3000.00'))
        self.assertEqual(Decimal(item['tasa_actual']), Decimal('300'))
        self.assertEqual(Decimal(item['monto_bs_actual']), Decimal('3600.00'))
        self.assertEqual(Decimal(r['por_cobrar_bs_registro']), Decimal('3000.00'))
        self.assertEqual(Decimal(r['por_cobrar_bs_actual']), Decimal('3600.00'))
        self.assertEqual(r['por_cobrar_usd'], '12.00')

    def test_pdf_de_lo_que_nos_debe_cashea(self):
        from sevens.pdf_reportes import armar_filas_cashea
        url = '/api/admin/reportes/cashea-por-cobrar-pdf/'
        nota = self._nota('20.00')
        self._cobrar_con_cashea(nota, '8', '12', '209000011')
        _set_tasa_actual(300)

        # Las filas del PDF son las mismas de la pantalla: tasa de registro, Bs a esa tasa,
        # tasa actual y lo que deberia pagar a la tasa actual, con sus totales.
        filas = self.client.get('/api/admin/cashea/pendientes/').json()['pendientes']
        textos, totales = armar_filas_cashea(filas)
        self.assertEqual(len(textos), 1)
        self.assertEqual(textos[0][0], '209000011')
        self.assertEqual(textos[0][4:], ['12,00', '250,0000', '3.000,00', '300,0000', '3.600,00'])
        self.assertEqual(totales['usd'], Decimal('12.00'))
        self.assertEqual(totales['bs_registro'], Decimal('3000.00'))
        self.assertEqual(totales['bs_actual'], Decimal('3600.00'))

        r = self.client.get(url)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r['Content-Type'], 'application/pdf')
        self.assertTrue(r.content.startswith(b'%PDF'))
        self.assertIn('cashea-por-cobrar-', r['Content-Disposition'])

        hoy = timezone.localdate()
        r = self.client.get(f'{url}?desde={hoy.isoformat()}&hasta={hoy.isoformat()}')
        self.assertEqual(r.status_code, 200)
        self.assertIn(f'{hoy:%Y-%m-%d}-al-{hoy:%Y-%m-%d}', r['Content-Disposition'])
        # Un rango sin cobros igual genera el PDF (con el mensaje de vacio).
        r = self.client.get(f'{url}?desde=2020-01-01&hasta=2020-01-07')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b'%PDF'))

        self.assertEqual(self.client.get(f'{url}?desde=2026-10-10&hasta=2026-10-01').status_code, 400)
        self.assertEqual(self.client.get(f'{url}?desde=no-es-fecha').status_code, 400)

    def test_el_pdf_de_cashea_es_solo_para_administradores(self):
        cajera_role, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        cajera = VGUsuario.objects.create_user(
            username='cashea_cajera', password='claveCajera123', cedula='90000079',
            email='cashea_cajera@sevens.test', id_role=cajera_role,
        )
        self.client.force_login(cajera)
        self.assertEqual(self.client.get('/api/admin/reportes/cashea-por-cobrar-pdf/').status_code, 401)

    def test_marcar_cuenta_cashea_y_bloqueo_de_transferencias_manuales(self):
        # Solo una cuenta Cashea, en USD, que no sea efectivo.
        otro = VGMetodoPago.objects.create(nombre='Otra USD', moneda='USD')
        r = self._post('/api/admin/metodos-pago/', {'action': 'marcar_cashea', 'id': otro.id, 'es_cashea': True})
        self.assertEqual(r.status_code, 400)
        r = self._post('/api/admin/metodos-pago/', {'action': 'marcar_cashea', 'id': self.banesco.id, 'es_cashea': True})
        self.assertEqual(r.status_code, 400)

        r = self._post('/api/admin/transferencias-cuentas/', {
            'cuenta_origen_id': self.cashea.id, 'cuenta_destino_id': self.banesco.id,
            'monto_origen': '10', 'monto_destino': '2500', 'tasa_cambio': '250', 'concepto': 'x',
        })
        self.assertEqual(r.status_code, 400)


class CasheaCobroUnificadoTests(TestCase):
    """
    La cajera elige el método donde cayó la inicial (en Bs o en $) y teclea la
    orden de Cashea: el resto de la nota se registra solo contra Cashea, en
    dólares, en el mismo cobro.
    """

    def setUp(self):
        self.admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.admin = VGUsuario.objects.create_superuser(
            username='cashea_unif', password='claveAdmin123', cedula='90000078',
            email='cashea_unif@sevens.test', id_role=self.admin_role,
        )
        self.client.force_login(self.admin)
        self.efectivo, _ = VGMetodoPago.objects.get_or_create(
            nombre='Efectivo USD', defaults={'es_efectivo': True, 'moneda': 'USD'},
        )
        self.cashea = VGMetodoPago.objects.create(nombre='Cashea', moneda='USD', es_cashea=True)
        self.pagomovil = VGMetodoPago.objects.create(nombre='Pago movil Cashea', moneda='VES', cuenta_bancaria='Banesco')
        categoria = VGCategoriaProducto.objects.create(nombre='Cat cashea unif')
        self.producto = VGProducto.objects.create(
            nombre='Plato cashea unif', categoria=categoria, precio_venta='20.00', disponible=True,
        )
        _set_tasa_actual(250)

    def _post(self, url, cuerpo):
        return self.client.post(url, data=json.dumps(cuerpo), content_type='application/json')

    def _nota(self, precio='20.00'):
        pedido = VGPedido.objects.create(
            usuario=self.admin, tipo_pedido='local', estado='entregado', subtotal='0', total='0',
        )
        VGDetallePedido.objects.create(
            pedido=pedido, producto=self.producto, cantidad=1, precio_unitario=precio, estado='entregado',
        )
        VGPedido.objects.filter(pk=pedido.pk).update(subtotal=precio, total=precio)
        r = self._post('/api/pedidos/cobro/', {
            'pedido_ids': [pedido.id], 'cliente_cedula': '12345678', 'cliente_nombre': 'Ana',
        })
        self.assertEqual(r.status_code, 201, r.content)
        return VGNotaEntrega.objects.order_by('-id').first()

    def _cobrar(self, nota, **cuerpo):
        return self._post(f'/api/notas-entrega/{nota.id}/abonos/', cuerpo)

    def test_inicial_en_bolivares_y_el_resto_va_a_cashea_en_dolares(self):
        from sevens.reportes import disponibilidad_por_cuenta
        nota = self._nota('20.00')
        # 1.000 Bs a 250 = $4 de inicial por pago movil; Cashea financia los $16 restantes.
        r = self._cobrar(
            nota, monto='1000', metodo_pago_id=self.pagomovil.id, referencia='PM-123', cashea_orden='209555001',
        )
        self.assertEqual(r.status_code, 201, r.content)
        data = r.json()
        self.assertEqual(data['nota_entrega']['estado'], 'pagada')
        self.assertEqual(Decimal(data['nota_entrega']['saldo_pendiente']), Decimal('0'))
        self.assertEqual(Decimal(data['pago']['monto']), Decimal('4'))
        self.assertEqual(data['pago']['moneda'], 'VES')
        self.assertEqual(Decimal(data['pago_cashea']['monto']), Decimal('16'))
        self.assertEqual(data['pago_cashea']['moneda'], 'USD')
        self.assertEqual(data['pago_cashea']['referencia'], '209555001')
        self.assertEqual(data['nota_entrega']['cashea_pendiente_usd'], '16.00')

        # Dos cobros con su propia nota de cobro, en orden.
        pagos = list(VGPago.objects.filter(nota_entrega=nota).order_by('numero_cobro'))
        self.assertEqual([p.metodo_pago_id for p in pagos], [self.pagomovil.id, self.cashea.id])
        self.assertEqual(pagos[0].saldo_posterior, Decimal('16'))
        self.assertEqual(pagos[1].saldo_posterior, Decimal('0'))

        cuentas, _ = disponibilidad_por_cuenta(timezone.localdate())
        por_id = {c['id']: c for c in cuentas}
        self.assertEqual(por_id[self.pagomovil.id]['saldo_disponible_bs'], Decimal('1000.00'))
        self.assertEqual(por_id[self.cashea.id]['saldo_disponible'], Decimal('16.000000'))

    def test_sin_inicial_todo_el_saldo_va_a_cashea(self):
        nota = self._nota('20.00')
        r = self._cobrar(nota, cashea_orden='209555002')
        self.assertEqual(r.status_code, 201, r.content)
        data = r.json()
        self.assertEqual(data['nota_entrega']['estado'], 'pagada')
        self.assertEqual(Decimal(data['pago']['monto']), Decimal('20'))
        self.assertTrue(data['pago']['es_cashea'])
        self.assertIsNone(data['pago_cashea']['liquidacion_cashea'])
        self.assertEqual(VGPago.objects.filter(nota_entrega=nota).count(), 1)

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
            'autorizador_username': self.admin.username, 'autorizador_password': 'claveAdmin123',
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
        respuesta = self._post(f'/api/notas-entrega/{nota.id}/abonos/{pago_id}/anular/', {
            'autorizador_username': self.admin.username, 'autorizador_password': 'claveAdmin123',
        })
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
        respuesta = self._post(f'/api/notas-entrega/{nota.id}/abonos/{pago_id}/anular/', {
            'autorizador_username': self.admin.username, 'autorizador_password': 'claveAdmin123',
        })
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
        pago_id = cobro.json()['pago_cashea']['id']
        respuesta = self._post(f'/api/notas-entrega/{nota.id}/abonos/{pago_id}/anular/', {
            'autorizador_username': self.admin.username, 'autorizador_password': 'claveAdmin123',
        })
        self.assertEqual(respuesta.status_code, 200, respuesta.content)
        self.assertEqual(cashea_por_cobrar_total()['cantidad'], 0)
        self.assertEqual(VGLiquidacionCashea.objects.get().estado, 'registrada')
        cuentas, _ = disponibilidad_por_cuenta(timezone.localdate())
        por_id = {cuenta['id']: cuenta for cuenta in cuentas}
        self.assertEqual(por_id[self.pagomovil.id]['saldo_disponible_bs'], Decimal('3750.00'))
        # Cashea descontará lo ya liquidado en una liquidación posterior.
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

    def test_validaciones_no_dejan_cobros_a_medias(self):
        nota = self._nota('20.00')
        # La inicial cubre todo: se rechaza y no se crea nada.
        r = self._cobrar(nota, monto='20', metodo_pago_id=self.efectivo.id, cashea_orden='209555003')
        self.assertEqual(r.status_code, 400)
        # Orden no numérica.
        r = self._cobrar(nota, monto='5', metodo_pago_id=self.efectivo.id, cashea_orden='AB12')
        self.assertEqual(r.status_code, 400)
        # La inicial no puede cobrarse con la propia cuenta Cashea.
        r = self._cobrar(nota, monto='5', metodo_pago_id=self.cashea.id, referencia='1', cashea_orden='209555003')
        self.assertEqual(r.status_code, 400)
        # Inicial por un método que no es efectivo exige referencia.
        r = self._cobrar(nota, monto='500', metodo_pago_id=self.pagomovil.id, cashea_orden='209555003')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(VGPago.objects.filter(nota_entrega=nota).count(), 0)
        nota.refresh_from_db()
        self.assertEqual(nota.saldo_pendiente, Decimal('20'))

        # La misma orden no se repite en otra nota.
        r = self._cobrar(nota, monto='5', metodo_pago_id=self.efectivo.id, cashea_orden='209555003')
        self.assertEqual(r.status_code, 201, r.content)
        otra = self._nota('20.00')
        r = self._cobrar(otra, monto='5', metodo_pago_id=self.efectivo.id, cashea_orden='209555003')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(VGPago.objects.filter(nota_entrega=otra).count(), 0)

    def test_sin_cuenta_cashea_activa_se_rechaza(self):
        VGMetodoPago.objects.filter(pk=self.cashea.pk).update(activo=False)
        nota = self._nota('20.00')
        r = self._cobrar(nota, monto='5', metodo_pago_id=self.efectivo.id, cashea_orden='209555004')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(VGPago.objects.filter(nota_entrega=nota).count(), 0)


class TicketGraficoCajaTests(TestCase):
    """Los tickets de caja salen como imagen (logo + tipografía) con respaldo en texto."""

    def _ticket(self):
        from sevens.ticket_grafico import Ticket
        ticket = Ticket()
        ticket.logo()
        ticket.centro('SEVEN', negrita=True, grande=True)
        ticket.centro('NOTA DE ENTREGA', negrita=True)
        ticket.separador()
        ticket.campo('Cliente:', 'María Fernanda Rodríguez')
        ticket.item('1x Hamburguesa Sevens Doble Carne con papas', '$9.50')
        ticket.detalle('  - sin cebolla')
        ticket.fila('Subtotal:', '$9.50')
        ticket.total_dual('$9.50', 'Bs. 8.329,58')
        return ticket

    def test_el_ticket_grafico_es_un_raster_escpos_del_ancho_configurado(self):
        from sevens.ticket_grafico import ancho_ticket
        datos = self._ticket().to_raster_bytes()
        self.assertTrue(datos.startswith(b'\x1b@'))
        self.assertIn(b'\x1dv0\x00', datos)
        self.assertTrue(datos.endswith(b'\x1dV\x00'))
        ancho = ancho_ticket()
        self.assertEqual(ancho % 8, 0)
        # cada franja GS v 0 declara el ancho en bytes (xL xH) justo tras el encabezado
        posicion = datos.index(b'\x1dv0\x00') + 4
        self.assertEqual(int.from_bytes(datos[posicion:posicion + 2], 'little'), ancho // 8)
        # el raster pesa mucho más que el mismo ticket en texto
        self.assertGreater(len(datos), len(self._ticket().to_text_bytes()) * 10)

    def test_la_imagen_tiene_tinta_y_el_texto_plano_conserva_el_contenido(self):
        imagen = self._ticket().to_image()
        self.assertEqual(imagen.size[0] % 8, 0)
        self.assertLess(min(imagen.getdata()), 50)  # hay pixeles negros (logo y letras)
        lineas = self._ticket().texto_plano()
        self.assertIn('Cliente: María Fernanda', ' '.join(lineas))
        self.assertIn('TOTAL: $9.50', lineas)

    def test_si_falla_el_dibujo_se_imprime_en_texto(self):
        from sevens.ticket_grafico import Ticket
        with patch.object(Ticket, 'to_raster_bytes', side_effect=OSError('sin fuentes')):
            datos = self._ticket().to_bytes()
        self.assertEqual(datos, self._ticket().to_text_bytes())
        self.assertNotIn(b'\x1dv0', datos)

    def test_la_nota_de_entrega_lleva_los_datos_de_la_empresa_bajo_el_logo(self):
        from types import SimpleNamespace
        from sevens.impresion_lpd import _ticket_recibo
        datos = SimpleNamespace(razon_social='SEVENS C.A.', rif='J-12345678-9', domicilio_fiscal='AV PRINCIPAL LOCAL 1', telefono='0412-0000000')
        ticket = _ticket_recibo([], None, None, Decimal('10.00'), Decimal('100'), codigo='1', moneda='USD',
                                total_ambas_monedas=True, datos_fiscales=datos)
        texto = ticket.texto_plano()
        self.assertEqual(ticket.ops[0], ('logo',))
        self.assertEqual(texto[:5], ['SEVEN', 'SEVENS C.A.', 'RIF: J-12345678-9', 'AV PRINCIPAL LOCAL 1', 'Tel: 0412-0000000'])
        # sin datos fiscales cargados el encabezado queda como siempre
        self.assertEqual(_ticket_recibo([], None, None, Decimal('1'), None, moneda='USD').texto_plano()[0], 'SEVEN')

    def test_se_puede_apagar_el_ticket_grafico_por_configuracion(self):
        with self.settings(TICKET_CAJA_GRAFICO=False):
            datos = self._ticket().to_bytes()
        self.assertNotIn(b'\x1dv0', datos)


class CategoriasInventarioTests(TestCase):
    """Categorias del inventario: crear/renombrar, clasificar ingredientes y filtrar/imprimir por categoria."""

    CATEGORIAS = '/api/admin/categorias-inventario/'
    CATALOGO = '/api/admin/catalogo/'
    PDF = '/api/admin/reportes/inventario-pdf/'

    def setUp(self):
        from sevens.models import VGIngrediente
        admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        cajera_role, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        self.admin = VGUsuario.objects.create_superuser(
            username='cat_admin', password='claveAdmin123', cedula='95000031',
            email='cat_admin@sevens.test', id_role=admin_role,
        )
        self.cajera = VGUsuario.objects.create_user(
            username='cat_cajera', password='claveCajera123', cedula='95000032',
            email='cat_cajera@sevens.test', id_role=cajera_role,
        )
        self.client.force_login(self.admin)
        self.sal = VGIngrediente.objects.create(nombre='Sal CAT', unidad_medida='g', stock_actual='1000', costo_unitario='0.002')
        self.pollo = VGIngrediente.objects.create(nombre='Pollo CAT', unidad_medida='g', stock_actual='5000', costo_unitario='0.008')
        self.bolsa = VGIngrediente.objects.create(nombre='Bolsa CAT', unidad_medida='unidad', stock_actual='200', costo_unitario='0.05')

    def _post(self, url, cuerpo):
        return self.client.post(url, data=json.dumps(cuerpo), content_type='application/json')

    def _crear(self, nombre):
        r = self._post(self.CATEGORIAS, {'action': 'create', 'nombre': nombre})
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()['categoria']['id']

    def test_crear_renombrar_y_desactivar_una_categoria(self):
        condimentos = self._crear('Condimentos')
        # Nombre vacio o repetido (sin importar mayusculas) se rechaza.
        self.assertEqual(self._post(self.CATEGORIAS, {'action': 'create', 'nombre': '  '}).status_code, 400)
        self.assertEqual(self._post(self.CATEGORIAS, {'action': 'create', 'nombre': 'condimentos'}).status_code, 400)

        carnes = self._crear('Carnes')
        # Renombrar a un nombre que ya existe: rechazado; a uno libre: ok.
        r = self._post(self.CATEGORIAS, {'action': 'update', 'id': carnes, 'nombre': 'Condimentos'})
        self.assertEqual(r.status_code, 400)
        r = self._post(self.CATEGORIAS, {'action': 'update', 'id': carnes, 'nombre': 'Carnes y pollo'})
        self.assertEqual(r.status_code, 200, r.content)
        r = self._post(self.CATEGORIAS, {'action': 'update', 'id': condimentos, 'activo': False})
        self.assertEqual(r.status_code, 200)

        listado = self.client.get(self.CATEGORIAS).json()
        por_nombre = {c['nombre']: c for c in listado['categorias']}
        self.assertEqual(set(por_nombre), {'Condimentos', 'Carnes y pollo'})
        self.assertFalse(por_nombre['Condimentos']['activo'])
        self.assertEqual(listado['sin_categoria'], 3)

    def test_solo_administradores_gestionan_categorias(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.CATEGORIAS).status_code, 401)
        self.client.force_login(self.cajera)
        self.assertEqual(self.client.get(self.CATEGORIAS).status_code, 401)
        self.assertEqual(self._post(self.CATEGORIAS, {'action': 'create', 'nombre': 'X'}).status_code, 401)

    def test_clasificar_ingredientes_uno_a_uno_y_en_lote(self):
        from sevens.models import VGIngrediente
        condimentos = self._crear('Condimentos')
        empaques = self._crear('Bolsas y cajas')

        # Editar un ingrediente: sin la clave categoria_id queda como estaba; con ella cambia o se limpia.
        base = {'tipo': 'actualizar_ingrediente', 'id': self.sal.id, 'nombre': 'Sal CAT', 'unidad': 'g'}
        r = self._post(self.CATALOGO, {**base, 'categoria_id': condimentos})
        self.assertEqual(r.status_code, 200, r.content)
        self.sal.refresh_from_db()
        self.assertEqual(self.sal.categoria_id, condimentos)
        r = self._post(self.CATALOGO, base)
        self.assertEqual(r.status_code, 200, r.content)
        self.sal.refresh_from_db()
        self.assertEqual(self.sal.categoria_id, condimentos)
        r = self._post(self.CATALOGO, {**base, 'categoria_id': ''})
        self.assertEqual(r.status_code, 200, r.content)
        self.sal.refresh_from_db()
        self.assertIsNone(self.sal.categoria_id)
        self.assertEqual(self._post(self.CATALOGO, {**base, 'categoria_id': 99999}).status_code, 400)

        # En lote: varios a la vez, y una categoria desactivada no se puede asignar.
        r = self._post(self.CATALOGO, {'tipo': 'asignar_categoria', 'ids': [self.sal.id, self.bolsa.id], 'categoria_id': empaques})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['actualizados'], 2)
        self.assertEqual(VGIngrediente.objects.filter(categoria_id=empaques).count(), 2)
        self.assertEqual(self._post(self.CATALOGO, {'tipo': 'asignar_categoria', 'ids': [], 'categoria_id': empaques}).status_code, 400)
        self._post(self.CATEGORIAS, {'action': 'update', 'id': condimentos, 'activo': False})
        r = self._post(self.CATALOGO, {'tipo': 'asignar_categoria', 'ids': [self.pollo.id], 'categoria_id': condimentos})
        self.assertEqual(r.status_code, 400)
        # Dejarlos sin categoria.
        r = self._post(self.CATALOGO, {'tipo': 'asignar_categoria', 'ids': [self.sal.id], 'categoria_id': ''})
        self.assertEqual(r.status_code, 200)
        self.sal.refresh_from_db()
        self.assertIsNone(self.sal.categoria_id)

    def test_el_catalogo_trae_la_categoria_de_cada_ingrediente(self):
        carnes = self._crear('Carnes')
        self._post(self.CATALOGO, {'tipo': 'asignar_categoria', 'ids': [self.pollo.id], 'categoria_id': carnes})
        data = self.client.get(self.CATALOGO).json()
        por_nombre = {item['nombre']: item for item in data['inventory']}
        self.assertEqual(por_nombre['Pollo CAT']['categoria'], carnes)
        self.assertEqual(por_nombre['Pollo CAT']['categoria_nombre'], 'Carnes')
        self.assertEqual(por_nombre['Sal CAT']['categoria_nombre'], '')
        self.assertIn('Carnes', [c['nombre'] for c in data['categorias_inventario']])

    def test_crear_ingrediente_con_categoria(self):
        from sevens.models import VGIngrediente
        cajas = self._crear('Cajas')
        r = self._post(self.CATALOGO, {
            'tipo': 'crear_ingrediente', 'nombre': 'Caja pizza CAT', 'unidad': 'unidad',
            'contenido_envase': '50', 'peso_real': '50', 'precio_compra': '25', 'categoria_id': cajas,
        })
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(VGIngrediente.objects.get(nombre='Caja pizza CAT').categoria_id, cajas)

    def test_el_pdf_se_filtra_e_imprime_por_categoria(self):
        from unittest import mock
        carnes = self._crear('Carnes')
        empaques = self._crear('Empaques')
        self._post(self.CATALOGO, {'tipo': 'asignar_categoria', 'ids': [self.pollo.id], 'categoria_id': carnes})
        self._post(self.CATALOGO, {'tipo': 'asignar_categoria', 'ids': [self.bolsa.id], 'categoria_id': empaques})

        def pedir(**params):
            consulta = '&'.join(f'{k}={v}' for k, v in params.items())
            with mock.patch('sevens.reportes_pdf_views.generar_pdf_inventario', return_value=b'%PDF-falso') as generar:
                r = self.client.get(f'{self.PDF}?{consulta}')
            return r, generar

        r, generar = pedir(categoria_id=carnes)
        self.assertEqual(r.status_code, 200)
        self.assertEqual([i['nombre'] for i in generar.call_args.args[0]], ['Pollo CAT'])
        self.assertEqual(generar.call_args.kwargs['categoria_nombre'], 'Carnes')
        self.assertIn('inventario-carnes-', r['Content-Disposition'])

        r, generar = pedir(categoria_id='sin')
        self.assertEqual(r.status_code, 400)
        generar.assert_not_called()

        r, generar = pedir(categoria_id='con')
        self.assertEqual(r.status_code, 200)
        self.assertCountEqual([i['nombre'] for i in generar.call_args.args[0]], ['Pollo CAT', 'Bolsa CAT'])
        self.assertIsNone(generar.call_args.kwargs['categoria_nombre'])
        self.assertIn('inventario-con-categoria-', r['Content-Disposition'])

        r, generar = pedir()
        self.assertCountEqual([i['nombre'] for i in generar.call_args.args[0]], ['Pollo CAT', 'Bolsa CAT'])
        self.assertIsNone(generar.call_args.kwargs['categoria_nombre'])

        self.assertEqual(self.client.get(f'{self.PDF}?categoria_id=99999').status_code, 400)

        # Sin filtro y con categorias: un PDF real por bloques; con filtro, tabla de esa categoria.
        for url in (self.PDF, f'{self.PDF}?categoria_id={carnes}', f'{self.PDF}?categoria_id=con'):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200)
            self.assertTrue(r.content.startswith(b'%PDF'))

    def test_el_catalogo_y_las_categorias_no_exigen_token_csrf(self):
        # El frontend de estas pantallas no manda X-CSRFToken: ambas vistas son csrf_exempt, como el
        # resto del panel. El cliente de pruebas normal no hace este chequeo, por eso se fuerza aca.
        from django.test import Client
        cliente = Client(enforce_csrf_checks=True)
        cliente.force_login(self.admin)
        cuerpo = json.dumps({'tipo': 'asignar_categoria', 'ids': [self.sal.id], 'categoria_id': ''})
        r = cliente.post(self.CATALOGO, data=cuerpo, content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        r = cliente.post(self.CATEGORIAS, data=json.dumps({'action': 'create', 'nombre': 'Sin token'}),
                         content_type='application/json')
        self.assertEqual(r.status_code, 201, r.content)

    def test_el_pdf_por_bloques_agrupa_con_subtotales(self):
        from sevens.pdf_reportes import armar_filas_inventario
        filas, total = armar_filas_inventario([
            {'nombre': 'Pollo', 'unidad_medida': 'g', 'stock_actual': Decimal('1000'), 'costo_unitario': Decimal('0.008'),
             'categoria_nombre': 'Carnes'},
            {'nombre': 'Sal', 'unidad_medida': 'g', 'stock_actual': Decimal('500'), 'costo_unitario': Decimal('0.002')},
        ])
        self.assertEqual([f['categoria'] for f in filas], ['Carnes', ''])
        self.assertEqual(total, Decimal('9.00'))


class ActivosUtensiliosTests(TestCase):
    """Utensilios y equipos: aparte de los ingredientes, con movimientos de cantidad y comprobante de entrega."""

    ACTIVOS = '/api/admin/activos/'
    CATEGORIAS = '/api/admin/categorias-activos/'
    GENERAL = '/api/admin/inventario-general/'
    PDF_GENERAL = '/api/admin/reportes/inventario-general-pdf/'

    def setUp(self):
        from sevens.models import VGIngrediente
        admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        cajera_role, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        self.admin = VGUsuario.objects.create_superuser(
            username='act_admin', password='claveAdmin123', cedula='95000041',
            email='act_admin@sevens.test', id_role=admin_role,
        )
        self.cajera = VGUsuario.objects.create_user(
            username='act_cajera', password='claveCajera123', cedula='95000042',
            email='act_cajera@sevens.test', id_role=cajera_role,
        )
        self.client.force_login(self.admin)
        self.sal = VGIngrediente.objects.create(
            nombre='Sal ACT', unidad_medida='g', stock_actual='1000', costo_unitario='0.002',
        )

    def _post(self, url, cuerpo):
        return self.client.post(url, data=json.dumps(cuerpo), content_type='application/json')

    def _categoria(self, nombre):
        r = self._post(self.CATEGORIAS, {'action': 'create', 'nombre': nombre})
        self.assertEqual(r.status_code, 201, r.content)
        return next(c['id'] for c in r.json()['categorias'] if c['nombre'] == nombre)

    def _crear(self, nombre, **extra):
        cuerpo = {'action': 'create', 'nombre': nombre, 'tipo': 'equipo', 'cantidad': 0, **extra}
        r = self._post(self.ACTIVOS, cuerpo)
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()['activo']

    def _mover(self, activo_id, tipo, cantidad, **extra):
        return self._post(self.ACTIVOS, {'action': 'movimiento', 'id': activo_id, 'tipo': tipo, 'cantidad': cantidad, **extra})

    # --- artículos -------------------------------------------------------------------------
    def test_crear_modificar_y_eliminar_un_articulo(self):
        from sevens.models import VGActivo, VGMovimientoActivo
        uniformes = self._categoria('Uniformes')
        franela = self._crear(
            'Franela M', tipo='dotacion', categoria_id=uniformes, cantidad=10, cantidad_minima=3,
            ubicacion='Almacén', valor_unitario='4.50', proveedor='Textiles X',
        )
        self.assertEqual(franela['cantidad'], 10)
        self.assertEqual(franela['valor_total'], '45.00')
        # La existencia inicial queda como una entrada con su motivo.
        mov = VGMovimientoActivo.objects.get()
        self.assertEqual((mov.tipo, mov.delta, mov.cantidad_resultante), ('entrada', 10, 10))

        # Nombre repetido (sin importar mayúsculas), estado o tipo inválidos y valor negativo se rechazan.
        self.assertEqual(self._post(self.ACTIVOS, {'action': 'create', 'nombre': 'franela m'}).status_code, 400)
        self.assertEqual(self._post(self.ACTIVOS, {'action': 'create', 'nombre': 'X', 'estado': 'roto'}).status_code, 400)
        self.assertEqual(self._post(self.ACTIVOS, {'action': 'create', 'nombre': 'X', 'tipo': 'otro'}).status_code, 400)
        self.assertEqual(self._post(self.ACTIVOS, {'action': 'create', 'nombre': 'X', 'valor_unitario': '-1'}).status_code, 400)

        # Modificar NO cambia la cantidad (eso solo lo hacen los movimientos).
        r = self._post(self.ACTIVOS, {
            'action': 'update', 'id': franela['id'], 'nombre': 'Franela M roja', 'tipo': 'dotacion',
            'estado': 'regular', 'cantidad': 999, 'ubicacion': 'Caja',
        })
        self.assertEqual(r.status_code, 200, r.content)
        activo = VGActivo.objects.get(pk=franela['id'])
        self.assertEqual((activo.nombre, activo.estado, activo.ubicacion, activo.cantidad), ('Franela M roja', 'regular', 'Caja', 10))

        r = self._post(self.ACTIVOS, {'action': 'delete', 'id': franela['id']})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(VGActivo.objects.count(), 0)
        self.assertEqual(VGMovimientoActivo.objects.count(), 0)

    def test_solo_administradores_y_sin_token_csrf(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.ACTIVOS).status_code, 401)
        self.client.force_login(self.cajera)
        self.assertEqual(self.client.get(self.ACTIVOS).status_code, 401)
        self.assertEqual(self.client.get(self.CATEGORIAS).status_code, 401)
        self.assertEqual(self.client.get(self.GENERAL).status_code, 401)
        self.assertEqual(self._post(self.ACTIVOS, {'action': 'create', 'nombre': 'X'}).status_code, 401)

        from django.test import Client
        cliente = Client(enforce_csrf_checks=True)
        cliente.force_login(self.admin)
        r = cliente.post(self.ACTIVOS, data=json.dumps({'action': 'create', 'nombre': 'Sin token'}), content_type='application/json')
        self.assertEqual(r.status_code, 201, r.content)

    # --- movimientos -------------------------------------------------------------------------
    def test_entrega_a_empleado_descuenta_y_genera_comprobante(self):
        franela = self._crear('Franela L', tipo='dotacion', cantidad=5)
        # Sin receptor no se puede entregar; tampoco más de lo que hay.
        self.assertEqual(self._mover(franela['id'], 'entrega', 2).status_code, 400)
        self.assertEqual(self._mover(franela['id'], 'entrega', 6, receptor='Ana').status_code, 400)
        self.assertEqual(self._mover(franela['id'], 'entrega', 0, receptor='Ana').status_code, 400)

        r = self._mover(franela['id'], 'entrega', 2, receptor='  Ana   Pérez ', motivo='Dotación inicial')
        self.assertEqual(r.status_code, 201, r.content)
        data = r.json()
        self.assertEqual(data['activo']['cantidad'], 3)
        self.assertEqual(data['movimiento']['receptor'], 'Ana Pérez')
        self.assertEqual(data['movimiento']['comprobante'], 'ENT-000001')
        r = self._mover(franela['id'], 'entrega', 1, receptor='Luis')
        self.assertEqual(r.json()['movimiento']['comprobante'], 'ENT-000002')

        historial = self.client.get(f'{self.ACTIVOS}?movimientos_de={franela["id"]}').json()
        self.assertEqual([m['tipo'] for m in historial['movimientos']], ['entrega', 'entrega', 'entrada'])
        self.assertEqual(historial['activo']['cantidad'], 2)

    def test_baja_entrada_y_ajuste_de_conteo(self):
        plato = self._crear('Plato hondo', cantidad=20)
        # La baja pide motivo; la entrada suma; el ajuste fija la existencia contada.
        self.assertEqual(self._mover(plato['id'], 'baja', 3).status_code, 400)
        r = self._mover(plato['id'], 'baja', 3, motivo='Se rompieron en el lavado')
        self.assertEqual(r.json()['activo']['cantidad'], 17)
        r = self._mover(plato['id'], 'entrada', 10, motivo='Compra nueva')
        self.assertEqual(r.json()['activo']['cantidad'], 27)
        self.assertEqual(self._mover(plato['id'], 'ajuste', 27, motivo='Conteo').status_code, 400)  # no cambia nada
        self.assertEqual(self._mover(plato['id'], 'ajuste', 25).status_code, 400)  # falta el motivo
        r = self._mover(plato['id'], 'ajuste', 25, motivo='Conteo de fin de mes')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual((r.json()['activo']['cantidad'], r.json()['movimiento']['delta']), (25, -2))
        self.assertEqual(self._mover(plato['id'], 'baja', 26, motivo='x').status_code, 400)  # más de lo que hay
        self.assertEqual(self._mover(plato['id'], 'otro', 1).status_code, 400)

    def test_listado_filtros_y_alerta_de_minimo(self):
        uniformes = self._categoria('Uniformes')
        cocina = self._categoria('Cocina')
        self._crear('Franela S', tipo='dotacion', categoria_id=uniformes, cantidad=2, cantidad_minima=5, ubicacion='Almacén')
        self._crear('Nevera vertical', tipo='equipo', categoria_id=cocina, cantidad=1, ubicacion='Cocina', serial='NV-123')
        self._crear('Mesa suelta', tipo='equipo', cantidad=4)

        def listar(**params):
            consulta = '&'.join(f'{k}={v}' for k, v in params.items())
            return self.client.get(f'{self.ACTIVOS}?{consulta}').json()

        todo = listar()
        self.assertEqual(todo['resumen']['articulos'], 3)
        self.assertEqual(todo['resumen']['unidades'], 7)
        self.assertEqual(todo['resumen']['bajo_minimo'], 1)
        self.assertEqual([a['nombre'] for a in listar(tipo='dotacion')['activos']], ['Franela S'])
        self.assertEqual([a['nombre'] for a in listar(categoria_id=cocina)['activos']], ['Nevera vertical'])
        self.assertEqual([a['nombre'] for a in listar(categoria_id='sin')['activos']], ['Mesa suelta'])
        self.assertEqual([a['nombre'] for a in listar(q='nv-123')['activos']], ['Nevera vertical'])
        self.assertEqual([a['nombre'] for a in listar(ubicacion='almacén')['activos']], ['Franela S'])
        self.assertTrue(next(a for a in todo['activos'] if a['nombre'] == 'Franela S')['bajo_minimo'])
        self.assertEqual(set(todo['ubicaciones']), {'Almacén', 'Cocina'})

    # --- categorías ---------------------------------------------------------------------------
    def test_categorias_de_utensilios(self):
        cocina = self._categoria('Cocina')
        self.assertEqual(self._post(self.CATEGORIAS, {'action': 'create', 'nombre': 'cocina'}).status_code, 400)
        self.assertEqual(self._post(self.CATEGORIAS, {'action': 'create', 'nombre': ' '}).status_code, 400)
        r = self._post(self.CATEGORIAS, {'action': 'update', 'id': cocina, 'nombre': 'Equipos de cocina'})
        self.assertEqual(r.status_code, 200)
        self._crear('Nevera', categoria_id=cocina)
        # Con artículos no se puede eliminar; vacía, sí.
        self.assertEqual(self._post(self.CATEGORIAS, {'action': 'delete', 'id': cocina}).status_code, 400)
        vacia = self._categoria('Vacía')
        r = self._post(self.CATEGORIAS, {'action': 'delete', 'id': vacia})
        self.assertEqual(r.status_code, 200)
        listado = self.client.get(self.CATEGORIAS).json()
        self.assertEqual([c['nombre'] for c in listado['categorias']], ['Equipos de cocina'])
        self.assertEqual(listado['categorias'][0]['articulos'], 1)

    # --- aislamiento de los ingredientes y del estado de resultados -------------------------
    def test_los_utensilios_no_tocan_ingredientes_ni_estado_de_resultados(self):
        from sevens.models import VGIngrediente
        url_er = '/api/admin/reportes/estado-resultados/?desde=2026-01-01&hasta=2026-12-31'
        antes_er = self.client.get(url_er).json()
        antes_cat = self.client.get('/api/admin/catalogo/').json()

        nevera = self._crear('Nevera grande', cantidad=2, valor_unitario='800.00')
        franela = self._crear('Franela XL', tipo='dotacion', cantidad=10, valor_unitario='5.00')
        self._mover(franela['id'], 'entrega', 4, receptor='Ana')
        self._mover(nevera['id'], 'baja', 1, motivo='Se dañó el compresor')

        self.assertEqual(self.client.get(url_er).json(), antes_er)
        despues_cat = self.client.get('/api/admin/catalogo/').json()
        self.assertEqual(despues_cat['inventory'], antes_cat['inventory'])
        self.assertEqual(VGIngrediente.objects.count(), 1)
        self.sal.refresh_from_db()
        self.assertEqual(self.sal.stock_actual, Decimal('1000.00'))
        # El inventario de ingredientes (PDF/catalogo) no lista utensilios.
        nombres = {item['nombre'] for item in despues_cat['inventory']}
        self.assertNotIn('Nevera grande', nombres)

    # --- vista combinada y PDF -----------------------------------------------------------------
    def test_inventario_general_junto_o_separado_y_por_categoria(self):
        from sevens.models import VGCategoriaIngrediente
        condimentos = VGCategoriaIngrediente.objects.create(nombre='Condimentos ACT')
        self.sal.categoria = condimentos
        self.sal.save()
        cocina = self._categoria('Cocina')
        self._crear('Nevera', categoria_id=cocina, cantidad=2, valor_unitario='500')
        self._crear('Mesa', cantidad=3, valor_unitario='50')

        def pedir(**params):
            consulta = '&'.join(f'{k}={v}' for k, v in params.items())
            return self.client.get(f'{self.GENERAL}?{consulta}').json()

        todo = pedir()
        self.assertEqual([f['nombre'] for f in todo['ingredientes']], ['Sal ACT'])
        self.assertEqual({f['nombre'] for f in todo['utensilios']}, {'Nevera', 'Mesa'})
        self.assertEqual(todo['resumen']['valor_utensilios'], '1150.00')
        self.assertEqual(todo['resumen']['valor_ingredientes'], '2.00')  # 1000 g x 0.002

        self.assertEqual(pedir(tipo='ingredientes')['utensilios'], [])
        self.assertEqual(pedir(tipo='utensilios')['ingredientes'], [])
        # Una categoria de ingredientes deja fuera a los utensilios, y al reves.
        por_ing = pedir(categoria=f'i:{condimentos.id}')
        self.assertEqual((len(por_ing['ingredientes']), len(por_ing['utensilios'])), (1, 0))
        por_act = pedir(categoria=f'a:{cocina}')
        self.assertEqual(([f['nombre'] for f in por_act['utensilios']], por_act['ingredientes']), (['Nevera'], []))
        self.assertEqual([f['nombre'] for f in pedir(categoria='sin')['utensilios']], ['Mesa'])
        self.assertEqual([f['nombre'] for f in pedir(q='nevera')['utensilios']], ['Nevera'])

    def test_los_pdf_del_inventario_general_y_el_comprobante(self):
        franela = self._crear('Franela PDF', tipo='dotacion', cantidad=5, valor_unitario='4.00')
        self._crear('Mesa PDF', cantidad=2, valor_unitario='60')
        entrega = self._mover(franela['id'], 'entrega', 2, receptor='Ana Pérez', motivo='Dotación').json()['movimiento']
        baja = self._mover(franela['id'], 'baja', 1, motivo='Se perdió').json()['movimiento']

        for tipo, nombre in (('todo', 'inventario-general'), ('ingredientes', 'inventario-ingredientes'), ('utensilios', 'utensilios-y-equipos')):
            r = self.client.get(f'{self.PDF_GENERAL}?tipo={tipo}')
            self.assertEqual(r.status_code, 200, tipo)
            self.assertTrue(r.content.startswith(b'%PDF'))
            self.assertIn(f'filename="{nombre}-', r['Content-Disposition'])
        self.assertEqual(self.client.get(f'{self.PDF_GENERAL}?tipo=otro').status_code, 400)
        self.assertEqual(self.client.get(f'{self.PDF_GENERAL}?categoria=a:99999').status_code, 400)

        r = self.client.get(f'/api/admin/activos/entregas/{entrega["id"]}/comprobante-pdf/')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b'%PDF'))
        self.assertIn('comprobante-ENT-000001', r['Content-Disposition'])
        # Solo las entregas tienen comprobante.
        self.assertEqual(self.client.get(f'/api/admin/activos/entregas/{baja["id"]}/comprobante-pdf/').status_code, 404)
        self.client.force_login(self.cajera)
        self.assertEqual(self.client.get(f'/api/admin/activos/entregas/{entrega["id"]}/comprobante-pdf/').status_code, 401)

    def test_el_pdf_general_no_mezcla_los_totales(self):
        from sevens.pdf_reportes import generar_pdf_inventario_general
        ingredientes = [{'origen': 'ingrediente', 'nombre': 'Sal', 'categoria': 'Condimentos', 'cantidad': Decimal('1000'),
                         'unidad': 'g', 'valor_total': Decimal('2.00')}]
        utensilios = [{'origen': 'utensilio', 'nombre': 'Nevera', 'categoria': '', 'cantidad': 2, 'unidad': 'unidad',
                       'ubicacion': 'Cocina', 'estado': 'Bueno', 'valor_unitario': Decimal('500'),
                       'valor_total': Decimal('1000.00')}]
        for tipo in ('todo', 'ingredientes', 'utensilios'):
            self.assertTrue(generar_pdf_inventario_general(ingredientes, utensilios, tipo=tipo).startswith(b'%PDF'))
        # Sin datos tambien genera el documento.
        self.assertTrue(generar_pdf_inventario_general([], [], tipo='todo').startswith(b'%PDF'))


class InventarioMovimientosTests(TestCase):
    """Movimientos del inventario: ingredientes y utensilios, resumen que cuadra con el stock y PDF."""

    URL = '/api/admin/inventario-movimientos/'
    PDF = '/api/admin/reportes/inventario-movimientos-pdf/'

    def setUp(self):
        from sevens.models import VGIngrediente, VGMovimientoInventario
        admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        cajera_role, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        self.admin = VGUsuario.objects.create_superuser(
            username='mov_admin', password='claveAdmin123', cedula='95000051',
            email='mov_admin@sevens.test', id_role=admin_role,
        )
        self.cajera = VGUsuario.objects.create_user(
            username='mov_cajera', password='claveCajera123', cedula='95000052',
            email='mov_cajera@sevens.test', id_role=cajera_role,
        )
        self.client.force_login(self.admin)
        self.hoy = timezone.localdate()

        # Ingrediente con stock actual 800 g: 1000 de compra, -300 de venta y +100 de ajuste.
        self.harina = VGIngrediente.objects.create(nombre='Harina MOV', unidad_medida='g', stock_actual='800', costo_unitario='0.01')
        for tipo, cantidad, motivo in (('entrada', '1000', 'Compra registrada #1'), ('salida', '300', 'Venta — Pedido #5'), ('ajuste', '100', 'Ajuste de inventario #2')):
            VGMovimientoInventario.objects.create(
                ingrediente=self.harina, tipo_movimiento=tipo, cantidad=cantidad, motivo=motivo, creado_por=self.admin,
            )

    def _post(self, cuerpo):
        return self.client.post('/api/admin/activos/', data=json.dumps(cuerpo), content_type='application/json')

    def _utensilio(self):
        r = self._post({'action': 'create', 'nombre': 'Franela MOV', 'tipo': 'dotacion', 'cantidad': 10})
        activo = r.json()['activo']
        self._post({'action': 'movimiento', 'id': activo['id'], 'tipo': 'entrega', 'cantidad': 2, 'receptor': 'Ana'})
        self._post({'action': 'movimiento', 'id': activo['id'], 'tipo': 'baja', 'cantidad': 1, 'motivo': 'Se perdió'})
        self._post({'action': 'movimiento', 'id': activo['id'], 'tipo': 'ajuste', 'cantidad': 6, 'motivo': 'Conteo'})
        return activo['id']

    def _consultar(self, **params):
        base = {'desde': self.hoy.isoformat(), 'hasta': self.hoy.isoformat()}
        consulta = '&'.join(f'{k}={v}' for k, v in {**base, **params}.items())
        return self.client.get(f'{self.URL}?{consulta}')

    def test_el_resumen_cuadra_con_el_stock_actual_de_ingredientes_y_utensilios(self):
        self._utensilio()
        data = self._consultar().json()
        por_nombre = {f['nombre']: f for f in data['resumen']}

        harina = por_nombre['Harina MOV']
        # Inicial 0 + 1000 entrada - 300 salida + 100 ajuste = 800 (el stock actual).
        self.assertEqual((harina['inicial'], harina['entradas'], harina['salidas'], harina['ajustes'], harina['final'], harina['actual']),
                         ('0', '1000', '300', '100', '800', '800'))

        franela = por_nombre['Franela MOV']
        # 10 de existencia inicial (entrada) - 2 entregadas - 1 baja, y un conteo que lo deja en 6 (ajuste -1).
        self.assertEqual(franela['origen'], 'utensilio')
        self.assertEqual((franela['entradas'], franela['salidas'], franela['bajas'], franela['ajustes'], franela['final'], franela['actual']),
                         ('10', '2', '1', '-1', '6', '6'))
        self.assertEqual(Decimal(franela['inicial']) + Decimal(franela['entradas']) - Decimal(franela['salidas'])
                         - Decimal(franela['bajas']) + Decimal(franela['ajustes']), Decimal(franela['final']))
        self.assertEqual(data['totales']['utensilio']['articulos'], 1)

    def test_las_existencias_se_calculan_hacia_atras_con_los_movimientos_de_otras_fechas(self):
        from datetime import timedelta
        from sevens.models import VGMovimientoInventario
        # Un movimiento anterior al rango (ayer) y uno posterior (mañana): el inicial incluye el pasado y el final excluye el futuro.
        ayer = timezone.now() - timedelta(days=1)
        VGMovimientoInventario.objects.filter(ingrediente=self.harina, tipo_movimiento='entrada').update(fecha_movimiento=ayer)
        manana = timezone.now() + timedelta(days=1)
        futuro = VGMovimientoInventario.objects.create(
            ingrediente=self.harina, tipo_movimiento='salida', cantidad='50', motivo='Venta futura', creado_por=self.admin,
        )
        VGMovimientoInventario.objects.filter(pk=futuro.pk).update(fecha_movimiento=manana)
        self.harina.stock_actual = Decimal('750')  # 800 - 50 de la venta de mañana
        self.harina.save()

        fila = {f['nombre']: f for f in self._consultar().json()['resumen']}['Harina MOV']
        # En el rango de hoy: -300 de salida y +100 de ajuste. Final de hoy = 750 + 50 = 800; inicial = 800 + 300 - 100 = 1000.
        self.assertEqual((fila['inicial'], fila['salidas'], fila['ajustes'], fila['final'], fila['actual']),
                         ('1000', '300', '100', '800', '750'))

    def test_detalle_filtros_y_paginacion(self):
        self._utensilio()
        data = self._consultar().json()
        # 3 de ingrediente + (entrada inicial, entrega, baja, ajuste) = 7
        self.assertEqual(data['total_movimientos'], 7)
        tipos = {(m['articulo'], m['tipo']) for m in data['movimientos']}
        self.assertIn(('Harina MOV', 'salida'), tipos)
        self.assertIn(('Franela MOV', 'entrega'), tipos)
        entrega = next(m for m in data['movimientos'] if m['tipo'] == 'entrega')
        self.assertEqual((entrega['delta'], entrega['receptor'], entrega['comprobante']), ('-2', 'Ana', 'ENT-000001'))
        salida = next(m for m in data['movimientos'] if m['tipo'] == 'salida')
        self.assertEqual(salida['delta'], '-300')  # las salidas de ingredientes se muestran en negativo

        self.assertEqual({m['articulo'] for m in self._consultar(origen='ingredientes').json()['movimientos']}, {'Harina MOV'})
        self.assertEqual({m['articulo'] for m in self._consultar(origen='utensilios').json()['movimientos']}, {'Franela MOV'})
        self.assertEqual([m['tipo'] for m in self._consultar(tipo='baja').json()['movimientos']], ['baja'])
        self.assertEqual({m['articulo'] for m in self._consultar(tipo='salida').json()['movimientos']}, {'Harina MOV'})
        self.assertEqual([m['articulo'] for m in self._consultar(receptor='ana').json()['movimientos']], ['Franela MOV'])
        self.assertEqual({m['articulo'] for m in self._consultar(q='harina').json()['movimientos']}, {'Harina MOV'})
        # Con un filtro de tipo el resumen sigue sumando TODOS los movimientos del articulo (cuadra igual).
        filtrado = {f['nombre']: f for f in self._consultar(tipo='entrada').json()['resumen']}['Harina MOV']
        self.assertEqual((filtrado['salidas'], filtrado['final']), ('300', '800'))

        pagina = self._consultar().json()
        self.assertEqual((pagina['pagina'], pagina['paginas']), (1, 1))

    def test_validaciones_y_permisos(self):
        self.assertEqual(self._consultar(origen='otro').status_code, 400)
        self.assertEqual(self._consultar(tipo='raro').status_code, 400)
        self.assertEqual(self.client.get(f'{self.URL}?desde=2026-10-10&hasta=2026-10-01').status_code, 400)
        self.assertEqual(self.client.get(f'{self.URL}?desde=no').status_code, 400)
        self.client.force_login(self.cajera)
        self.assertEqual(self._consultar().status_code, 401)
        self.assertEqual(self.client.get(self.PDF).status_code, 401)

    def test_el_pdf_de_movimientos(self):
        self._utensilio()
        desde = self.hoy.isoformat()
        r = self.client.get(f'{self.PDF}?desde={desde}&hasta={desde}')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r['Content-Type'], 'application/pdf')
        self.assertTrue(r.content.startswith(b'%PDF'))
        self.assertIn(f'movimientos-inventario-{desde}-al-{desde}', r['Content-Disposition'])
        r = self.client.get(f'{self.PDF}?desde={desde}&hasta={desde}&origen=utensilios&tipo=entrega')
        self.assertEqual(r.status_code, 200)
        # Un rango sin movimientos igual genera el documento.
        self.assertTrue(self.client.get(f'{self.PDF}?desde=2020-01-01&hasta=2020-01-07').content.startswith(b'%PDF'))
        self.assertEqual(self.client.get(f'{self.PDF}?origen=otro').status_code, 400)

    def test_el_detalle_del_pdf_se_recorta_pero_el_resumen_no(self):
        from sevens.pdf_reportes import generar_pdf_inventario_movimientos
        from sevens.pdf_reportes.inventario_movimientos import MAX_FILAS_DETALLE
        from datetime import datetime
        resumen = [{'origen': 'ingrediente', 'nombre': 'Harina', 'inicial': Decimal('0'), 'entradas': Decimal('10'),
                    'salidas': Decimal('0'), 'bajas': Decimal('0'), 'ajustes': Decimal('0'), 'final': Decimal('10'),
                    'actual': Decimal('10')}]
        detalle = [{'fecha': datetime(2026, 10, 1, 9, 0), 'articulo': 'Harina', 'tipo': 'entrada', 'delta': Decimal('1'),
                    'motivo': 'x', 'receptor': '', 'registrado_por': 'a', 'comprobante': ''}] * (MAX_FILAS_DETALLE + 5)
        pdf = generar_pdf_inventario_movimientos(
            resumen, detalle, MAX_FILAS_DETALLE + 5, self.hoy, self.hoy,
        )
        self.assertTrue(pdf.startswith(b'%PDF'))


class StockDeIngredienteNoSeEditaAManoTests(TestCase):
    """El stock de un ingrediente solo cambia por movimientos (compras, ventas, ajustes), nunca editandolo a mano."""

    CATALOGO = '/api/admin/catalogo/'

    def setUp(self):
        admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.admin = VGUsuario.objects.create_superuser(
            username='stk_admin', password='claveAdmin123', cedula='95000061',
            email='stk_admin@sevens.test', id_role=admin_role,
        )
        self.client.force_login(self.admin)
        self.harina = VGIngrediente.objects.create(
            nombre='Harina STK', unidad_medida='g', stock_actual='800', stock_minimo='100', costo_unitario='0.01',
        )

    def _post(self, cuerpo):
        return self.client.post(self.CATALOGO, data=json.dumps(cuerpo), content_type='application/json')

    def _actualizar(self, **extra):
        return self._post({'tipo': 'actualizar_ingrediente', 'id': self.harina.id, 'nombre': 'Harina STK', 'unidad': 'g', **extra})

    def test_un_cambio_de_stock_a_mano_se_rechaza_y_no_toca_nada(self):
        r = self._actualizar(stock_actual='5000')
        self.assertEqual(r.status_code, 400)
        self.assertIn('no se cambia a mano', r.json()['message'])
        self.harina.refresh_from_db()
        self.assertEqual(self.harina.stock_actual, Decimal('800'))
        self.assertEqual(self.harina.movimientos.count(), 0)

    def test_editar_los_demas_datos_sigue_funcionando_y_no_mueve_el_stock(self):
        # Sin la clave de stock, o enviando el mismo valor que ya hay (una pantalla vieja), se guarda lo demas.
        r = self._actualizar(nombre='Harina STK', stock_minimo='150', proveedor='Molinos X')
        self.assertEqual(r.status_code, 200, r.content)
        r = self._actualizar(stock_actual='800.00', stock_minimo='200', proveedor='Molinos X')
        self.assertEqual(r.status_code, 200, r.content)
        self.harina.refresh_from_db()
        self.assertEqual((self.harina.stock_actual, self.harina.stock_minimo), (Decimal('800'), Decimal('200')))
        self.assertEqual(self.harina.ultimo_proveedor, 'Molinos X')
        self.assertEqual(self.harina.movimientos.count(), 0)

    def test_un_stock_enviado_invalido_se_rechaza(self):
        self.assertEqual(self._actualizar(stock_actual='abc').status_code, 400)

    def test_el_stock_inicial_al_crear_deja_su_movimiento(self):
        r = self._post({
            'tipo': 'crear_ingrediente', 'nombre': 'Azucar STK', 'unidad': 'g', 'stock_actual': '2500',
            'contenido_envase': '1000', 'peso_real': '1000', 'precio_compra': '3',
        })
        self.assertEqual(r.status_code, 201, r.content)
        azucar = VGIngrediente.objects.get(nombre='Azucar STK')
        mov = azucar.movimientos.get()
        self.assertEqual((mov.tipo_movimiento, mov.cantidad, mov.creado_por_id), ('entrada', Decimal('2500'), self.admin.id))
        self.assertIn('Existencia inicial', mov.motivo)

        # Sin stock inicial no hay movimiento que registrar.
        r = self._post({
            'tipo': 'crear_ingrediente', 'nombre': 'Sal STK', 'unidad': 'g', 'stock_actual': '0',
            'contenido_envase': '1000', 'peso_real': '1000', 'precio_compra': '1',
        })
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(VGIngrediente.objects.get(nombre='Sal STK').movimientos.count(), 0)


class ComidaEmpleadosTests(TestCase):
    """Comida de empleados: descuenta del inventario sin vender ni facturar, y se puede anular."""

    URL = '/api/admin/comida-empleados/'

    def setUp(self):
        from datetime import timedelta
        from sevens.models import VGPreparacion, VGRecetaPreparacion
        admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        contador_role, _ = VGRol.objects.get_or_create(nombre_role='Contador')
        cajera_role, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        self.admin = VGUsuario.objects.create_superuser(
            username='ce_admin', password='claveAdmin123', cedula='98100001', email='ce_admin@sevens.test', id_role=admin_role,
        )
        self.contador = VGUsuario.objects.create_user(
            username='ce_contador', password='claveConta123', cedula='98100002', email='ce_contador@sevens.test', id_role=contador_role,
        )
        self.cajera = VGUsuario.objects.create_user(
            username='ce_cajera', password='claveCajera123', cedula='98100003', email='ce_cajera@sevens.test', id_role=cajera_role,
        )
        self.hoy = timezone.localdate()
        self.ayer = self.hoy - timedelta(days=1)
        _set_tasa_actual('100.0000')  # sin salir a internet a buscar la tasa del BCV

        self.arroz = VGIngrediente.objects.create(nombre='Arroz CE', unidad_medida='g', stock_actual=Decimal('1000'), costo_unitario=Decimal('0.01'))
        self.pollo = VGIngrediente.objects.create(nombre='Pollo CE', unidad_medida='g', stock_actual=Decimal('500'), costo_unitario=Decimal('0.02'))
        self.sal = VGIngrediente.objects.create(nombre='Sal CE', unidad_medida='g', stock_actual=Decimal('100'), costo_unitario=Decimal('0.01'))

        categoria = VGCategoriaProducto.objects.create(nombre='Recetas')
        self.receta = VGProducto.objects.create(
            nombre='Arroz con pollo CE', categoria=categoria, precio_venta='0', disponible=False, apta_comida_empleados=True,
        )
        VGRecetaProducto.objects.create(producto=self.receta, ingrediente=self.arroz, cantidad_requerida=Decimal('100'))
        VGRecetaProducto.objects.create(producto=self.receta, ingrediente=self.pollo, cantidad_requerida=Decimal('150'))
        self.receta_no_apta = VGProducto.objects.create(
            nombre='Receta de la carta CE', categoria=categoria, precio_venta='0', disponible=False, apta_comida_empleados=False,
        )
        VGRecetaProducto.objects.create(producto=self.receta_no_apta, ingrediente=self.arroz, cantidad_requerida=Decimal('10'))

        # subreceta: un lote de 1000 g lleva 600 g de arroz y 40 g de sal
        self.subreceta = VGPreparacion.objects.create(nombre='Arroz base CE', rendimiento_cantidad=Decimal('1000'), rendimiento_unidad='g')
        VGRecetaPreparacion.objects.create(preparacion=self.subreceta, ingrediente=self.arroz, cantidad_requerida=Decimal('600'))
        VGRecetaPreparacion.objects.create(preparacion=self.subreceta, ingrediente=self.sal, cantidad_requerida=Decimal('40'))
        # receta que lleva 200 g de esa subreceta por porcion
        self.receta_anidada = VGProducto.objects.create(
            nombre='Plato con arroz base CE', categoria=categoria, precio_venta='0', disponible=False, apta_comida_empleados=True,
        )
        VGRecetaProducto.objects.create(producto=self.receta_anidada, preparacion=self.subreceta, cantidad_requerida=Decimal('200'))

    def post(self, ruta='', usuario=None, **cuerpo):
        self.client.force_login(usuario or self.admin)
        return self.client.post(self.URL + ruta, data=json.dumps(cuerpo), content_type='application/json')

    def get(self, ruta='', usuario=None, **params):
        self.client.force_login(usuario or self.admin)
        return self.client.get(self.URL + ruta, params)

    def stock(self, ingrediente):
        ingrediente.refresh_from_db()
        return ingrediente.stock_actual

    def test_solo_administradores_y_contadores(self):
        self.assertEqual(self.client.get(self.URL).status_code, 401)
        self.assertEqual(self.get(usuario=self.cajera).status_code, 401)
        self.assertEqual(self.get(usuario=self.contador).status_code, 200)
        self.assertEqual(self.get(usuario=self.admin).status_code, 200)

    def test_opciones_solo_recetas_marcadas_y_todas_las_subrecetas_e_ingredientes(self):
        data = self.get('opciones/').json()
        self.assertEqual({r['nombre'] for r in data['recetas']}, {'Arroz con pollo CE', 'Plato con arroz base CE'})
        self.assertEqual([s['nombre'] for s in data['subrecetas']], ['Arroz base CE'])
        self.assertTrue({'Arroz CE', 'Pollo CE', 'Sal CE'} <= {i['nombre'] for i in data['ingredientes']})
        self.assertTrue(data['puede_fecha_pasada'])
        self.assertFalse(self.get('opciones/', usuario=self.contador).json()['puede_fecha_pasada'])

    def test_previsualizar_no_toca_el_stock_y_avisa_si_no_alcanza(self):
        r = self.post('previsualizar/', tipo='receta', origen_id=self.receta.id, cantidad='4')
        self.assertEqual(r.status_code, 200, r.content)
        data = r.json()
        por_nombre = {l['nombre']: l for l in data['lineas']}
        self.assertEqual(Decimal(por_nombre['Arroz CE']['cantidad']), Decimal('400'))
        self.assertEqual(Decimal(por_nombre['Pollo CE']['cantidad']), Decimal('600'))
        self.assertEqual(Decimal(por_nombre['Pollo CE']['stock_despues']), Decimal('-100'))
        self.assertEqual(data['sin_stock'], ['Pollo CE'])
        self.assertEqual(Decimal(data['costo_total']), Decimal('16.00'))  # 400 x 0.01 + 600 x 0.02
        self.assertEqual(self.stock(self.pollo), Decimal('500'))
        from sevens.models import VGComidaEmpleados
        self.assertEqual(VGComidaEmpleados.objects.count(), 0)

    def test_registrar_una_receta_descuenta_el_inventario_y_deja_los_movimientos(self):
        from sevens.models import VGComidaEmpleados, VGMovimientoInventario
        r = self.post(tipo='receta', origen_id=self.receta.id, cantidad='3', turno='almuerzo', nota='Almuerzo del personal')
        self.assertEqual(r.status_code, 201, r.content)
        comida = r.json()['comida']
        self.assertEqual(comida['estado'], 'registrada')
        self.assertEqual(comida['turno_label'], 'Almuerzo')
        self.assertEqual(Decimal(comida['costo_total']), Decimal('12.00'))  # 300 x 0.01 + 450 x 0.02
        self.assertEqual(self.stock(self.arroz), Decimal('700'))
        self.assertEqual(self.stock(self.pollo), Decimal('50'))
        movimientos = VGMovimientoInventario.objects.filter(id_referencia=comida['id'], tipo_movimiento='salida')
        self.assertEqual(movimientos.count(), 2)
        self.assertTrue(all(m.motivo.startswith('Comida de empleados') for m in movimientos))
        self.assertEqual(VGComidaEmpleados.objects.get(pk=comida['id']).detalles.count(), 2)

    def test_si_no_alcanza_pide_confirmacion_y_con_ella_deja_el_stock_en_negativo(self):
        r = self.post(tipo='receta', origen_id=self.receta.id, cantidad='4')
        self.assertEqual(r.status_code, 409, r.content)
        self.assertEqual(r.json()['code'], 'stock_insuficiente')
        self.assertEqual(r.json()['sin_stock'], ['Pollo CE'])
        self.assertEqual(self.stock(self.pollo), Decimal('500'))
        r = self.post(tipo='receta', origen_id=self.receta.id, cantidad='4', confirmar_stock_insuficiente=True)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.stock(self.pollo), Decimal('-100'))

    def test_una_subreceta_se_descuenta_segun_su_rendimiento(self):
        r = self.post(tipo='subreceta', origen_id=self.subreceta.id, cantidad='500')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['comida']['unidad'], 'g')
        self.assertEqual(self.stock(self.arroz), Decimal('700'))  # 500 g es medio lote: 300 g de arroz
        self.assertEqual(self.stock(self.sal), Decimal('80'))     # y 20 g de sal

    def test_una_receta_con_subreceta_anidada_descuenta_hasta_el_ingrediente_crudo(self):
        r = self.post(tipo='receta', origen_id=self.receta_anidada.id, cantidad='5')
        self.assertEqual(r.status_code, 201, r.content)
        # 5 porciones x 200 g de subreceta = 1000 g = un lote: 600 g de arroz y 40 g de sal
        self.assertEqual(self.stock(self.arroz), Decimal('400'))
        self.assertEqual(self.stock(self.sal), Decimal('60'))

    def test_un_ingrediente_suelto(self):
        r = self.post(tipo='ingrediente', origen_id=self.arroz.id, cantidad='250')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['comida']['unidad'], 'g')
        self.assertEqual(self.stock(self.arroz), Decimal('750'))

    def test_validaciones_de_lo_que_se_elige(self):
        self.assertEqual(self.post(tipo='receta', origen_id=self.receta_no_apta.id, cantidad='2').status_code, 400)
        self.assertEqual(self.post(tipo='receta', origen_id=99999999, cantidad='2').status_code, 400)
        self.assertEqual(self.post(tipo='ingrediente', origen_id=self.arroz.id, cantidad='0').status_code, 400)
        self.assertEqual(self.post(tipo='ingrediente', origen_id=self.arroz.id, cantidad='abc').status_code, 400)
        self.assertEqual(self.post(tipo='otra-cosa', origen_id=1, cantidad='1').status_code, 400)
        self.assertEqual(self.stock(self.arroz), Decimal('1000'))

    def test_la_fecha_pasada_solo_la_registra_un_administrador(self):
        from datetime import timedelta
        from sevens.models import VGMovimientoInventario
        r = self.post(usuario=self.contador, tipo='ingrediente', origen_id=self.arroz.id, cantidad='10', fecha=self.ayer.isoformat())
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.post(tipo='ingrediente', origen_id=self.arroz.id, cantidad='10', fecha=(self.hoy + timedelta(days=30)).isoformat()).status_code, 400)
        r = self.post(tipo='ingrediente', origen_id=self.arroz.id, cantidad='10', fecha=self.ayer.isoformat())
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['comida']['fecha'], self.ayer.isoformat())
        mov = VGMovimientoInventario.objects.get(id_referencia=r.json()['comida']['id'])
        self.assertEqual(timezone.localtime(mov.fecha_movimiento).date(), self.ayer)
        # el contador si registra la de hoy
        self.assertEqual(self.post(usuario=self.contador, tipo='ingrediente', origen_id=self.arroz.id, cantidad='10').status_code, 201)

    def test_avisa_si_ya_hay_una_comida_ese_dia_y_turno_pero_deja_registrar_varias(self):
        self.post(tipo='ingrediente', origen_id=self.arroz.id, cantidad='10', turno='almuerzo')
        previa = self.post('previsualizar/', tipo='ingrediente', origen_id=self.arroz.id, cantidad='10', turno='almuerzo').json()
        self.assertEqual(len(previa['ya_registradas']), 1)
        otro_turno = self.post('previsualizar/', tipo='ingrediente', origen_id=self.arroz.id, cantidad='10', turno='cena').json()
        self.assertEqual(otro_turno['ya_registradas'], [])
        self.assertEqual(self.post(tipo='ingrediente', origen_id=self.arroz.id, cantidad='10', turno='almuerzo').status_code, 201)

    def test_anular_repone_exactamente_lo_descontado(self):
        from sevens.models import VGMovimientoInventario
        comida = self.post(tipo='receta', origen_id=self.receta.id, cantidad='3').json()['comida']
        self.assertEqual(self.post(f'{comida["id"]}/anular/', usuario=self.contador, motivo='Error').status_code, 403)
        self.assertEqual(self.post(f'{comida["id"]}/anular/', motivo='').status_code, 400)
        r = self.post(f'{comida["id"]}/anular/', motivo='Se registró por error')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['comida']['estado'], 'anulada')
        self.assertEqual(self.stock(self.arroz), Decimal('1000'))
        self.assertEqual(self.stock(self.pollo), Decimal('500'))
        self.assertEqual(VGMovimientoInventario.objects.filter(id_referencia=comida['id'], tipo_movimiento='entrada').count(), 2)
        self.assertEqual(self.post(f'{comida["id"]}/anular/', motivo='otra vez').status_code, 400)

    def test_el_historial_suma_solo_las_registradas(self):
        a = self.post(tipo='ingrediente', origen_id=self.arroz.id, cantidad='100').json()['comida']  # 1.00
        b = self.post(tipo='ingrediente', origen_id=self.pollo.id, cantidad='100').json()['comida']  # 2.00
        self.post(f'{b["id"]}/anular/', motivo='prueba')
        data = self.get(desde=self.hoy.isoformat(), hasta=self.hoy.isoformat()).json()
        self.assertEqual({c['id']: c['estado'] for c in data['comidas']}, {a['id']: 'registrada', b['id']: 'anulada'})
        self.assertEqual(data['total_registradas'], 1)
        self.assertEqual(Decimal(data['costo_total']), Decimal('1.00'))
        detalle = self.get(f'{a["id"]}/').json()['comida']
        self.assertEqual([l['nombre'] for l in detalle['lineas']], ['Arroz CE'])

    def test_el_estado_de_resultados_resta_la_alimentacion_del_personal(self):
        self.post(tipo='receta', origen_id=self.receta.id, cantidad='3')  # costo 12.00
        self.client.force_login(self.admin)
        r = self.client.get('/api/admin/reportes/estado-resultados/', {'desde': self.hoy.isoformat(), 'hasta': self.hoy.isoformat()})
        self.assertEqual(r.status_code, 200, r.content)
        data = r.json()
        self.assertEqual(data['comida_empleados']['total'], '12.00')
        self.assertEqual(data['comida_empleados']['cantidad'], 1)
        self.assertEqual(data['utilidad_neta'], '-12.00')

    def test_el_check_de_la_receta_se_guarda_y_se_conserva_al_editar(self):
        self.client.force_login(self.admin)
        cuerpo = {
            'action': 'create', 'nombre': 'Sopa CE', 'descripcion': '',
            'componentes': [{'tipo': 'ingrediente', 'referencia_id': self.sal.id, 'cantidad': '5'}],
            'apta_comida_empleados': True,
        }
        r = self.client.post('/api/admin/recetas/', data=json.dumps(cuerpo), content_type='application/json')
        self.assertEqual(r.status_code, 201, r.content)
        receta = r.json()['recipe']
        self.assertTrue(receta['apta_comida_empleados'])
        cuerpo.update({'action': 'update', 'id': receta['id']})
        cuerpo.pop('apta_comida_empleados')  # si no lo manda, conserva el valor
        r = self.client.post('/api/admin/recetas/', data=json.dumps(cuerpo), content_type='application/json')
        self.assertTrue(r.json()['recipe']['apta_comida_empleados'])
        cuerpo['apta_comida_empleados'] = False
        r = self.client.post('/api/admin/recetas/', data=json.dumps(cuerpo), content_type='application/json')
        self.assertFalse(r.json()['recipe']['apta_comida_empleados'])


class ComandaNoImpresaTests(TestCase):
    """Si una impresora no responde, el pedido igual queda registrado pero la respuesta avisa que la comanda NO salió."""

    COCINA = '192.168.1.246'
    PARRILLA = '192.168.1.200'

    def setUp(self):
        mesero_role, _ = VGRol.objects.get_or_create(nombre_role='Mesero')
        self.user = VGUsuario.objects.create_user(
            username='mesero_imp', password='claveMesero123', cedula='96000001', email='mesero_imp@test.test', id_role=mesero_role,
        )
        self.client.force_login(self.user)
        self.cat_cocina = VGCategoriaProducto.objects.create(nombre='Cocina IMP', ip_impresora=self.COCINA, puerto_impresora=9100)
        self.cat_parrilla = VGCategoriaProducto.objects.create(nombre='Parrilla IMP', ip_impresora=self.PARRILLA, puerto_impresora=9100)
        self.plato = VGProducto.objects.create(nombre='Plato IMP', categoria=self.cat_cocina, precio_venta='10.00', disponible=True)
        self.carne = VGProducto.objects.create(nombre='Carne IMP', categoria=self.cat_parrilla, precio_venta='12.00', disponible=True)
        self.conexiones = []
        self.caidas = set()

        def conectar(direccion, timeout=None):
            host = direccion[0]
            self.conexiones.append(host)
            if host in self.caidas:
                raise ConnectionRefusedError('rechazada')
            return MagicMock()

        patcher = patch('sevens.impresion_termica.socket.create_connection', side_effect=conectar)
        patcher.start()
        self.addCleanup(patcher.stop)
        sleep_patcher = patch('sevens.impresion_termica.time.sleep')
        sleep_patcher.start()
        self.addCleanup(sleep_patcher.stop)

    def _pedido(self, estado='pendiente'):
        pedido = VGPedido.objects.create(
            usuario=self.user, tipo_pedido='llevar', estado=estado, subtotal='22.00', total='22.00',
        )
        self.detalle_plato = VGDetallePedido.objects.create(pedido=pedido, producto=self.plato, cantidad=1, precio_unitario='10.00', estado='pendiente')
        self.detalle_carne = VGDetallePedido.objects.create(pedido=pedido, producto=self.carne, cantidad=1, precio_unitario='12.00', estado='pendiente')
        return pedido

    def _estado(self, pedido, estado='en_preparacion'):
        return self.client.post(
            f'/api/pedidos/{pedido.id}/estado/', data=json.dumps({'estado': estado}), content_type='application/json',
        )

    def test_si_todo_imprime_la_respuesta_lo_dice(self):
        pedido = self._pedido()
        r = self._estado(pedido)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['impresion'], {'ok': True, 'fallidas': []})
        self.assertEqual(sorted(self.conexiones), [self.PARRILLA, self.COCINA])

    def test_si_una_impresora_falla_el_pedido_queda_registrado_y_la_respuesta_avisa(self):
        self.caidas = {self.COCINA}
        pedido = self._pedido()
        r = self._estado(pedido)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()['ok'])
        pedido.refresh_from_db()
        self.assertEqual(pedido.estado, 'en_preparacion')
        impresion = r.json()['impresion']
        self.assertFalse(impresion['ok'])
        self.assertEqual(len(impresion['fallidas']), 1)
        falla = impresion['fallidas'][0]
        self.assertEqual(falla['nombre'], 'Cocina IMP')
        self.assertEqual(falla['destino'], f'{self.COCINA}:9100')
        self.assertIn('rechazó', falla['motivo'])

    def test_una_categoria_sin_ip_no_cuenta_como_fallo(self):
        VGCategoriaProducto.objects.all().update(ip_impresora='')
        pedido = self._pedido()
        r = self._estado(pedido)
        self.assertEqual(r.json()['impresion'], {'ok': True, 'fallidas': []})
        self.assertEqual(self.conexiones, [])

    def test_un_cambio_de_estado_que_no_imprime_no_trae_aviso(self):
        pedido = self._pedido(estado='pendiente')
        r = self._estado(pedido, 'cancelado')
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.json()['impresion'])
        self.assertEqual(self.conexiones, [])

    def test_reimprimir_la_comanda_devuelve_502_con_la_impresora_que_fallo(self):
        pedido = self._pedido(estado='en_preparacion')
        self.caidas = {self.PARRILLA}
        r = self.client.post(f'/api/pedidos/{pedido.id}/reimprimir-comanda/')
        self.assertEqual(r.status_code, 502)
        self.assertFalse(r.json()['ok'])
        self.assertIn('Parrilla IMP', r.json()['message'])
        self.assertEqual([f['nombre'] for f in r.json()['impresion']['fallidas']], ['Parrilla IMP'])

    def test_reintentar_con_destinos_solo_reenvia_a_las_que_fallaron(self):
        pedido = self._pedido(estado='en_preparacion')
        self.caidas = {self.PARRILLA}
        self.client.post(f'/api/pedidos/{pedido.id}/reimprimir-comanda/')
        self.caidas = set()
        self.conexiones.clear()
        r = self.client.post(
            f'/api/pedidos/{pedido.id}/reimprimir-comanda/',
            data=json.dumps({'destinos': [f'{self.PARRILLA}:9100']}), content_type='application/json',
        )
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()['ok'])
        self.assertEqual(self.conexiones, [self.PARRILLA])  # la cocina no recibe un duplicado

    def test_reimprimir_un_renglon_devuelve_502_si_la_impresora_no_responde(self):
        pedido = self._pedido(estado='en_preparacion')
        pedido.fecha_inicio_preparacion = timezone.now()
        pedido.save(update_fields=['fecha_inicio_preparacion'])
        self.caidas = {self.PARRILLA}
        r = self.client.post(f'/api/pedidos/{pedido.id}/items/{self.detalle_carne.id}/reimprimir/')
        self.assertEqual(r.status_code, 502)
        self.assertIn('Parrilla IMP', r.json()['message'])


class CobroSinPermisoTests(TestCase):
    """/api/pedidos/cobro/: sin sesion 401, con sesion pero sin permiso (mesero) 403, cajera y admin 200."""

    URL = '/api/pedidos/cobro/'

    def _usuario(self, rol, cedula):
        role, _ = VGRol.objects.get_or_create(nombre_role=rol)
        return VGUsuario.objects.create_user(
            username=f'cobro_{rol.lower()}', password='claveCobro123', cedula=cedula,
            email=f'cobro_{rol.lower()}@sevens.test', id_role=role,
        )

    def test_sin_sesion_es_401(self):
        self.assertEqual(self.client.get(self.URL).status_code, 401)

    def test_un_mesero_recibe_403_no_401(self):
        self.client.force_login(self._usuario('Mesero', '95000001'))
        r = self.client.get(self.URL)
        self.assertEqual(r.status_code, 403)
        self.assertFalse(r.json()['ok'])

    def test_cajera_y_administrador_pueden_consultar(self):
        for rol, cedula in (('Cajera', '95000002'), ('Administrador', '95000003')):
            self.client.force_login(self._usuario(rol, cedula))
            r = self.client.get(self.URL)
            self.assertEqual(r.status_code, 200, rol)
            self.assertTrue(r.json()['ok'])


from sevens.models import VGMovimientoBancario  # noqa: E402


# ---------------------------------------------------------------------------
# Conciliacion bancaria por movimiento (extracto del banco vs. registros del sistema)
# ---------------------------------------------------------------------------
def _xlsx_bytes(hojas):
    """Un .xlsx minimo: hojas = [(nombre, [[celda, ...], ...])]; str -> texto, int/float/Decimal -> numero."""
    import io
    import zipfile
    from xml.sax.saxutils import escape

    def col(i):
        return chr(ord('A') + i)

    libro, rels, tipos, hojas_xml = [], [], [], []
    for n, (nombre, filas) in enumerate(hojas, start=1):
        libro.append(f'<sheet name="{escape(nombre)}" sheetId="{n}" r:id="rId{n}"/>')
        rels.append(f'<Relationship Id="rId{n}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{n}.xml"/>')
        tipos.append(f'<Override PartName="/xl/worksheets/sheet{n}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>')
        xml_filas = []
        for r, fila in enumerate(filas, start=1):
            celdas = []
            for c, valor in enumerate(fila):
                ref = f'{col(c)}{r}'
                if valor is None:
                    continue
                if isinstance(valor, (int, float, Decimal)):
                    celdas.append(f'<c r="{ref}"><v>{valor}</v></c>')
                else:
                    celdas.append(f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(valor))}</t></is></c>')
            xml_filas.append(f'<row r="{r}">{"".join(celdas)}</row>')
        hojas_xml.append(f'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{"".join(xml_filas)}</sheetData></worksheet>')
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as z:
        z.writestr('[Content_Types].xml', '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="xml" ContentType="application/xml"/>' + ''.join(tipos) + '</Types>')
        z.writestr('xl/workbook.xml', '<?xml version="1.0"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>' + ''.join(libro) + '</sheets></workbook>')
        z.writestr('xl/_rels/workbook.xml.rels', '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + ''.join(rels) + '</Relationships>')
        for n, xml in enumerate(hojas_xml, start=1):
            z.writestr(f'xl/worksheets/sheet{n}.xml', xml)
    return buffer.getvalue()


ENCABEZADO_BANCO = ['Fecha', 'Referencia', 'Descripción', 'Tipo', 'Monto', 'Saldo', 'Observacion']


class BancoExcelParserTests(TestCase):
    """Lector del extracto del banco: el formato real del Banco Plaza (texto en formato español, una hoja por día)."""

    def parsear(self, hojas, nombre='extracto.xlsx'):
        from sevens.banco_excel import parsear_extracto
        return parsear_extracto(_xlsx_bytes(hojas), nombre)

    def test_lee_el_formato_del_banco_plaza_con_varias_hojas_y_columnas_sueltas(self):
        r = self.parsear([
            ('01oct26-', [
                ENCABEZADO_BANCO + [None, 'Gastos ', -169089.35],
                ['01/10/2026 23:20:08', '000038526', 'COMPRA MAESTRO', 'Débito', '-36.828,00', '828.169,56', 'gasolina planta electrica'],
                ['01/10/2026 23:09:48', '045613614', 'TRF BANESC V020657311 HAMADE D', 'Crédito', '25.346,92', '864.997,56', 'pago movil entrada negocio'],
            ]),
            ('02oct26', [
                ['Fecha', 'Referencia', 'Descripción', 'Tipo', 'Monto', 'Saldo', 'observacion '],
                ['02/10/2026 08:00:35', '940100612', 'POS MAE 88013794 001 0061 0110', 'Crédito', '100.074,03', '928.243,59', None],
                ['02/10/2026 08:30:00', '548488258', 'DOM POS DGL 88013794 0001 0110', 'Débito', '-2.599,68', '1.006.010,40', 'comision'],
            ]),
            ('19oct', [[None, None]]),
        ])
        movs = r['movimientos']
        self.assertEqual(len(movs), 4)
        self.assertEqual(r['errores'], [])
        self.assertEqual(r['hojas_omitidas'], [])  # una hoja vacia no cuenta como omitida
        primero = movs[0]
        self.assertEqual(primero['tipo'], 'debito')
        self.assertEqual(primero['monto'], Decimal('36828.00'))        # el monto siempre queda positivo
        self.assertEqual(primero['saldo'], Decimal('828169.56'))
        self.assertEqual(primero['fecha'], datetime(2026, 10, 1, 23, 20, 8))
        self.assertEqual(primero['observacion'], 'gasolina planta electrica')
        self.assertEqual([m['clase'] for m in movs], ['compra_tarjeta', 'transferencia_recibida', 'pos', 'comision'])
        self.assertEqual(movs[2]['observacion'], '')

    def test_acepta_numeros_y_fechas_de_excel_y_csv(self):
        r = self.parsear([('hoja', [
            ['Fecha', 'Monto', 'Descripcion'],
            [46296.5, -1234.5, 'TDY ENVIO A BNC 4125486135'],
        ])])
        m = r['movimientos'][0]
        self.assertEqual(m['monto'], Decimal('1234.5'))
        self.assertEqual(m['tipo'], 'debito')                          # sin columna Tipo manda el signo
        self.assertEqual(m['clase'], 'pago_movil_enviado')
        self.assertEqual(m['fecha'].date(), date(2026, 10, 1))

        from sevens.banco_excel import parsear_extracto
        csv = 'Fecha;Referencia;Descripcion;Tipo;Monto\n01/10/2026 10:00:00;123;TDY RECIB DE VZLA 4245940617;Credito;1.733,12\n'
        m = parsear_extracto(csv.encode('utf-8'), 'extracto.csv')['movimientos'][0]
        self.assertEqual((m['tipo'], m['monto'], m['clase']), ('credito', Decimal('1733.12'), 'pago_movil_recibido'))

    def test_una_transferencia_y_su_comision_comparten_referencia_y_no_se_toman_por_repetidas(self):
        r = self.parsear([('d', [
            ENCABEZADO_BANCO,
            ['01/10/2026 11:05:53', '019331385', 'TRF PROVIN V020040168 ALFREDO', 'Débito', '-50.150,00', '749.560,69', ''],
            ['01/10/2026 11:05:53', '019331385', 'COM TRF 019331385', 'Débito', '-150,45', '799.710,69', ''],
            ['01/10/2026 11:05:53', '019331385', 'COM TRF 019331385', 'Débito', '-150,45', '799.710,69', ''],
        ])])
        self.assertEqual(len(r['movimientos']), 2)
        self.assertEqual(r['repetidas_en_archivo'], 1)
        self.assertEqual({m['clase'] for m in r['movimientos']}, {'transferencia_enviada', 'comision'})

    def test_reporta_las_filas_ilegibles_y_los_archivos_invalidos(self):
        r = self.parsear([('d', [
            ENCABEZADO_BANCO,
            ['no es fecha', '1', 'X', 'Débito', '-10,00', '5,00', ''],
            ['01/10/2026 10:00:00', '2', 'Y', 'Débito', 'abc', '5,00', ''],
            ['01/10/2026 10:00:00', '3', 'Z', 'Crédito', '10,00', '15,00', ''],
        ])])
        self.assertEqual(len(r['movimientos']), 1)
        self.assertEqual([e['fila'] for e in r['errores']], [2, 3])

        from sevens.banco_excel import ExtractoInvalido, parsear_extracto
        with self.assertRaises(ExtractoInvalido):
            parsear_extracto(b'esto no es un excel', 'x.xlsx')
        with self.assertRaises(ExtractoInvalido):
            parsear_extracto(_xlsx_bytes([('d', [['Nombre', 'Cantidad'], ['a', 1]])]), 'x.xlsx')

    def test_los_saltos_del_saldo_avisan_que_puede_faltar_una_linea(self):
        completo = [
            ENCABEZADO_BANCO,
            ['01/10/2026 10:00:00', '1', 'A', 'Crédito', '100,00', '1.100,00', ''],
            ['01/10/2026 11:00:00', '2', 'B', 'Débito', '-50,00', '1.050,00', ''],
            ['01/10/2026 12:00:00', '3', 'C', 'Crédito', '25,00', '1.075,00', ''],
        ]
        self.assertEqual(self.parsear([('d', completo)])['saltos_saldo'], 0)
        con_hueco = [completo[0], completo[1], completo[3]]  # falta la fila B
        self.assertEqual(self.parsear([('d', con_hueco)])['saltos_saldo'], 1)


class ConciliacionBancariaMotorTests(TestCase):
    """Cruce de movimientos del banco contra pagos, gastos, compras y comisiones del sistema."""

    CUENTA = 'Banco Prueba'

    def setUp(self):
        from sevens.models import VGAbonoCompra, VGAbonoGasto, VGCategoriaGasto, VGCompra, VGExtractoBancario, VGGasto, VGLotePOS, VGMetodoPago, VGMovimientoBancario
        self.M = SimpleNamespace(
            AbonoCompra=VGAbonoCompra, AbonoGasto=VGAbonoGasto, Compra=VGCompra, Extracto=VGExtractoBancario,
            Gasto=VGGasto, Lote=VGLotePOS, Mov=VGMovimientoBancario,
        )
        rol, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.admin = VGUsuario.objects.create_superuser(
            username='conc_admin', password='claveConc123', cedula='94000001', email='conc@test.test', id_role=rol,
        )
        # Dos espacios sobrantes a proposito: asi vienen de la base real ("Banco plaza natural   ").
        self.pm = VGMetodoPago.objects.create(nombre='PM Prueba', moneda='VES', cuenta_bancaria='Banco Prueba  ')
        self.pos = VGMetodoPago.objects.create(nombre='POS Prueba', moneda='VES', cuenta_bancaria='Banco Prueba', es_punto_venta=True)
        self.cat = VGCategoriaGasto.objects.get_or_create(nombre='Servicios')[0]
        self.cat_comision = VGCategoriaGasto.objects.get_or_create(nombre='comision')[0]
        self.extracto = VGExtractoBancario.objects.create(cuenta_bancaria=self.CUENTA)
        self.n = 0

    # ---- ayudantes
    def dt(self, dia, hora=12):
        return timezone.make_aware(datetime(2026, 10, dia, hora, 0))

    def mov(self, tipo, monto, ref='', desc='', dia=5, clase=None, obs=''):
        from sevens.banco_excel import clasificar
        self.n += 1
        return self.M.Mov.objects.create(
            extracto=self.extracto, cuenta_bancaria=self.CUENTA, fecha=self.dt(dia), referencia=ref,
            descripcion=desc, tipo=tipo, monto=Decimal(monto), observacion=obs,
            clase=clase or clasificar(desc, tipo), huella=f'h{self.n}',
        )

    def pago(self, bs, ref='', dia=5, metodo=None):
        pedido = VGPedido.objects.create(usuario=self.admin, tipo_pedido='llevar', estado='pagado', subtotal=Decimal('1'), total=Decimal('1'))
        p = VGPago.objects.create(
            pedido=pedido, monto=Decimal(bs) / Decimal('100'), metodo_pago=metodo or self.pm, estado='completado',
            tasa_cambio_referencia=Decimal('100'), referencia=ref,
        )
        VGPago.objects.filter(pk=p.pk).update(fecha_pago=self.dt(dia))
        return p

    def gasto(self, bs, comprobante='', descripcion='Flete', dia=5, categoria=None, proveedor=''):
        g = self.M.Gasto.objects.create(
            categoria=categoria or self.cat, descripcion=descripcion, proveedor_nombre=proveedor, numero_comprobante=comprobante,
            monto=Decimal(bs) / Decimal('100'), saldo_pendiente=0, estado_pago='pagado',
            fecha_gasto=date(2026, 10, dia), tasa_cambio_referencia=Decimal('100'),
        )
        a = self.M.AbonoGasto.objects.create(gasto=g, monto=g.monto, metodo_pago=self.pm, tasa_cambio_referencia=Decimal('100'))
        self.M.AbonoGasto.objects.filter(pk=a.pk).update(fecha_pago=self.dt(dia), fecha_abono=self.dt(dia).date())
        return g, a

    def conciliar(self, desde=1, hasta=31):
        from sevens import conciliacion_bancaria as motor
        return motor.conciliar(self.CUENTA, date(2026, 10, desde), date(2026, 10, hasta), self.admin)

    # ---- importacion
    def test_importar_omite_lo_ya_cargado_aunque_los_archivos_se_solapen(self):
        from sevens import conciliacion_bancaria as motor
        from sevens.banco_excel import parsear_extracto
        dia1 = ['01/10/2026 10:00:00', '1', 'COMPRA MAESTRO', 'Débito', '-100,00', '900,00', '']
        dia2 = ['02/10/2026 10:00:00', '2', 'COMPRA MAESTRO', 'Débito', '-50,00', '850,00', '']
        primero = parsear_extracto(_xlsx_bytes([('d', [ENCABEZADO_BANCO, dia1])]), 'dia1.xlsx')
        mes = parsear_extracto(_xlsx_bytes([('d', [ENCABEZADO_BANCO, dia1, dia2])]), 'mes.xlsx')
        e1 = motor.importar_extracto('Banco Prueba ', primero, 'dia1.xlsx', self.admin)
        e2 = motor.importar_extracto(self.CUENTA, mes, 'mes.xlsx', self.admin)
        self.assertEqual((e1.movimientos_nuevos, e2.movimientos_nuevos, e2.duplicados_omitidos), (1, 1, 1))
        self.assertEqual(self.M.Mov.objects.filter(cuenta_bancaria=self.CUENTA).count(), 2)

    def test_una_cuenta_en_dolares_no_se_puede_conciliar_todavia(self):
        from sevens import conciliacion_bancaria as motor
        VGMetodoPago.objects.create(nombre='Zelle Prueba', moneda='USD', cuenta_bancaria='Banco USD')
        cuentas = {c['nombre']: c for c in motor.cuentas_disponibles()}
        self.assertTrue(cuentas['Banco Prueba']['soportada'])
        self.assertFalse(cuentas['Banco USD']['soportada'])
        with self.assertRaises(motor.CuentaNoSoportada):
            motor.conciliar('Banco USD', date(2026, 10, 1), date(2026, 10, 31), self.admin)

    # ---- creditos
    def test_credito_con_sufijo_de_referencia_y_monto_casi_igual_se_concilia_solo(self):
        m = self.mov('credito', '5000.00', ref='000123456', desc='TDY RECIB DE VZLA 4245940617')
        p = self.pago('5000.90', ref='3456')  # 90 centimos de diferencia por el redondeo de la tasa
        self.assertEqual(self.conciliar()['conciliado'], 1)
        m.refresh_from_db()
        v = m.vinculos.get()
        self.assertEqual((m.estado, v.estado, v.metodo, v.origen_tipo, v.origen_id), ('conciliado', 'confirmado', 'referencia', 'pago', p.id))
        self.assertEqual(v.diferencia, Decimal('0.90'))

    def test_credito_con_monto_exacto_sin_referencia_se_sugiere_y_se_confirma_a_mano(self):
        from sevens import conciliacion_bancaria as motor
        m = self.mov('credito', '1234.50', ref='999', desc='TDY RECIB DE VZLA 4245940617')
        p = self.pago('1234.50', ref='')
        self.assertEqual(self.conciliar()['por_revisar'], 1)
        m.refresh_from_db()
        v = m.vinculos.get()
        self.assertEqual((m.estado, v.estado, v.metodo), ('por_revisar', 'sugerido', 'monto_fecha'))
        motor.confirmar_vinculo(v, self.admin)
        m.refresh_from_db()
        self.assertEqual(m.estado, 'conciliado')
        # el mismo pago no puede conciliar otro movimiento
        otro = self.mov('credito', '1234.50', ref='888', desc='TDY RECIB DE VZLA 4141111111', dia=6)
        self.assertEqual(self.conciliar()['sin_coincidencia'], 1)
        otro.refresh_from_db()
        self.assertEqual(otro.estado, 'sin_coincidencia')
        self.assertEqual(p.id, v.origen_id)

    def test_credito_sin_ningun_registro_queda_sin_coincidencia(self):
        m = self.mov('credito', '777.00', ref='1', desc='TRF BANESC V020657311 HAMADE D')
        self.pago('99999.00', ref='5555')
        self.assertEqual(self.conciliar(), {'sin_coincidencia': 1})
        m.refresh_from_db()
        self.assertEqual(m.estado, 'sin_coincidencia')

    # ---- debitos
    def test_debito_con_la_referencia_del_comprobante_del_gasto_se_concilia_solo(self):
        m = self.mov('debito', '5000.00', ref='000025559', desc='TRF PROVIN V020040168 ALFREDO')
        g, a = self.gasto('5000.00', comprobante='000025559')
        self.assertEqual(self.conciliar()['conciliado'], 1)
        v = m.vinculos.get()
        self.assertEqual((v.origen_tipo, v.origen_id, v.metodo, v.estado), ('abono_gasto', a.id, 'referencia', 'confirmado'))

    def test_referencia_que_coincide_con_un_monto_muy_distinto_avisa_de_un_posible_error_de_captura(self):
        m = self.mov('debito', '737185.40', ref='000025559', desc='TRF B.PLUS J506500175')
        self.gasto('32643.80', comprobante='000025559')
        self.assertEqual(self.conciliar()['por_revisar'], 1)
        v = m.vinculos.get()
        self.assertEqual((v.estado, v.puntaje), ('sugerido', 60))
        self.assertIn('difiere', v.nota)

    def test_debito_sin_referencia_se_sugiere_por_monto_y_nombre_del_proveedor(self):
        c = self.M.Compra.objects.create(proveedor_nombre='Despacho Alfredo', estado='recibido', total=Decimal('80'), saldo_pendiente=0)
        a = self.M.AbonoCompra.objects.create(compra=c, monto=Decimal('80'), metodo_pago=self.pm, tasa_cambio_referencia=Decimal('100'))
        self.M.AbonoCompra.objects.filter(pk=a.pk).update(fecha_pago=self.dt(5), fecha_abono=self.dt(5).date())
        m = self.mov('debito', '8000.00', ref='555', desc='TRF VZLA V030067809 X', obs='Despacho alfredo')
        self.assertEqual(self.conciliar()['por_revisar'], 1)
        v = m.vinculos.get()
        self.assertEqual((v.origen_tipo, v.origen_id, v.metodo, v.puntaje), ('abono_compra', a.id, 'monto_fecha', 90))

    def test_un_registro_solo_se_sugiere_a_un_movimiento(self):
        a = self.mov('debito', '3000.00', ref='1', desc='COMPRA MAESTRO', dia=5)
        b = self.mov('debito', '3000.00', ref='2', desc='COMPRA MAESTRO', dia=5)
        self.gasto('3000.00', descripcion='Hielo')
        self.assertEqual(self.conciliar(), {'por_revisar': 1, 'sin_coincidencia': 1})
        self.assertEqual(sorted(m.estado for m in self.M.Mov.objects.all()), ['por_revisar', 'sin_coincidencia'])

    def test_rechazar_una_sugerencia_no_la_vuelve_a_proponer(self):
        from sevens import conciliacion_bancaria as motor
        m = self.mov('debito', '3000.00', ref='1', desc='COMPRA MAESTRO')
        self.gasto('3000.00', descripcion='Hielo')
        self.conciliar()
        motor.rechazar_vinculo(m.vinculos.get(estado='sugerido'), self.admin)
        m.refresh_from_db()
        self.assertEqual(m.estado, 'sin_coincidencia')
        self.assertFalse(m.vinculos.filter(estado='sugerido').exists())
        self.conciliar()  # correrlo otra vez tampoco lo reabre
        m.refresh_from_db()
        self.assertEqual(m.estado, 'sin_coincidencia')

    def test_elegir_a_mano_un_candidato_y_ver_los_candidatos(self):
        from sevens import conciliacion_bancaria as motor
        m = self.mov('debito', '4000.00', ref='1', desc='COMPRA MAESTRO', dia=5)
        g, a = self.gasto('4300.00', descripcion='Carbon', dia=6)  # monto parecido (7%) pero no lo bastante para sugerirlo solo
        self.conciliar()
        self.assertEqual(self.M.Mov.objects.get(pk=m.pk).estado, 'sin_coincidencia')
        candidatos = motor.candidatos_para(m)
        self.assertEqual([(c.tipo, c.id) for c, _ in candidatos], [('abono_gasto', a.id)])
        motor.vincular_manual(m, 'abono_gasto', a.id, self.admin)
        m.refresh_from_db()
        v = m.vinculos.get()
        self.assertEqual((m.estado, v.estado, v.metodo), ('conciliado', 'confirmado', 'manual'))
        with self.assertRaises(motor.AccionInvalida):
            motor.vincular_manual(self.mov('debito', '4000.00', ref='2', desc='COMPRA MAESTRO', dia=6), 'abono_gasto', a.id, self.admin)

    def test_ignorar_pide_motivo_y_reabrir_lo_devuelve_al_cruce(self):
        from sevens import conciliacion_bancaria as motor
        m = self.mov('debito', '123.00', ref='1', desc='OTRO CARGO')
        with self.assertRaises(motor.AccionInvalida):
            motor.ignorar_movimiento(m, '  ', self.admin)
        motor.ignorar_movimiento(m, 'Cargo del banco ya contabilizado', self.admin)
        self.assertEqual(self.conciliar(), {})  # lo ignorado no se cruza
        motor.reabrir_movimiento(m, self.admin)
        m.refresh_from_db()
        self.assertEqual(m.estado, 'sin_coincidencia')

    def test_confirmar_probables_en_bloque_solo_toma_las_sugerencias_sin_dudas(self):
        from sevens import conciliacion_bancaria as motor
        limpio = self.mov('debito', '3000.00', ref='1', desc='COMPRA MAESTRO')
        self.gasto('3000.00', descripcion='Hielo')
        dudoso = self.mov('debito', '9000.00', ref='2', desc='COMPRA MAESTRO')
        self.gasto('9000.00', descripcion='Aceite A')
        self.gasto('9000.00', descripcion='Aceite B')  # dos registros con el mismo monto: hay que elegir
        self.conciliar()
        self.assertEqual(motor.confirmar_probables(self.CUENTA, date(2026, 10, 1), date(2026, 10, 31), self.admin), 1)
        limpio.refresh_from_db()
        dudoso.refresh_from_db()
        self.assertEqual((limpio.estado, dudoso.estado), ('conciliado', 'por_revisar'))

    # ---- un movimiento que paga varios registros (compra + gasto en una sola transferencia)
    def abono_compra(self, bs, referencia='', proveedor='Representaciones Andover', dia=5):
        c = self.M.Compra.objects.create(proveedor_nombre=proveedor, estado='recibido', total=Decimal(bs) / Decimal('100'), saldo_pendiente=0)
        a = self.M.AbonoCompra.objects.create(
            compra=c, monto=c.total, metodo_pago=self.pm, referencia=referencia, tasa_cambio_referencia=Decimal('100'),
        )
        self.M.AbonoCompra.objects.filter(pk=a.pk).update(fecha_pago=self.dt(dia), fecha_abono=self.dt(dia).date())
        return c, a

    def test_una_transferencia_que_paga_una_compra_y_un_gasto_con_la_misma_referencia_se_concilia_sola(self):
        from sevens import conciliacion_bancaria as motor
        m = self.mov('debito', '1041173.16', ref='090819857', desc='TRF MERCAN J300969665 REPRESEN')
        g, ag = self.gasto('316484.27', comprobante='90819857', descripcion='pitillos-papel de aluminio')
        c, ac = self.abono_compra('724688.89', referencia='090819857')
        self.assertEqual(self.conciliar(), {'conciliado': 1})
        m.refresh_from_db()
        vinculos = list(m.vinculos.order_by('id'))
        self.assertEqual(m.estado, 'conciliado')
        self.assertEqual(
            sorted((v.origen_tipo, v.origen_id, v.estado, v.metodo) for v in vinculos),
            sorted([('abono_gasto', ag.id, 'confirmado', 'referencia'), ('abono_compra', ac.id, 'confirmado', 'referencia')]),
        )
        self.assertEqual(sum(v.monto_sistema for v in vinculos), Decimal('1041173.16'))
        self.assertIn('Pago dividido en 2 registros', vinculos[0].nota)
        # ninguno de los dos queda como "en el sistema, no en el banco"
        self.assertEqual(motor.registros_sin_movimiento(self.CUENTA, date(2026, 10, 1), date(2026, 10, 31)), [])

    def test_con_la_misma_referencia_pero_una_suma_que_no_cuadra_no_se_une_sola(self):
        m = self.mov('debito', '1041173.16', ref='090819857', desc='TRF MERCAN J300969665 REPRESEN')
        self.gasto('316484.27', comprobante='90819857')
        self.abono_compra('500000.00', referencia='090819857')
        self.conciliar()
        m.refresh_from_db()
        self.assertNotEqual(m.estado, 'conciliado')
        self.assertEqual(m.vinculos.filter(estado='confirmado').count(), 0)

    def test_vincular_varios_a_mano_y_deshacerlo(self):
        from sevens import conciliacion_bancaria as motor
        m = self.mov('debito', '1000.00', ref='77', desc='TRF PROVEEDOR')
        g, ag = self.gasto('400.00', descripcion='Flete', dia=6)
        c, ac = self.abono_compra('600.00', dia=6)
        otro_g, otro_a = self.gasto('50.00', descripcion='Otro', dia=6)
        motor.vincular_varios(m, [('abono_gasto', ag.id), ('abono_compra', ac.id)], self.admin)
        m.refresh_from_db()
        self.assertEqual(m.estado, 'conciliado')
        self.assertEqual(m.vinculos.filter(estado='confirmado', metodo='manual').count(), 2)
        self.assertNotIn('Difiere', m.vinculos.order_by('id').first().nota)
        # lo vinculado no se puede usar en otro movimiento, ni agregar a un movimiento ya conciliado
        otro_mov = self.mov('debito', '400.00', ref='78', desc='COMPRA MAESTRO', dia=6)
        with self.assertRaises(motor.AccionInvalida):
            motor.vincular_varios(otro_mov, [('abono_gasto', ag.id)], self.admin)
        with self.assertRaises(motor.AccionInvalida):
            motor.vincular_varios(m, [('abono_gasto', otro_a.id)], self.admin)
        motor.reabrir_movimiento(m, self.admin)
        m.refresh_from_db()
        self.assertFalse(m.vinculos.filter(estado='confirmado').exists())
        self.assertNotEqual(m.estado, 'conciliado')

    def test_vincular_varios_anota_la_diferencia_si_la_suma_no_es_el_monto_del_banco(self):
        from sevens import conciliacion_bancaria as motor
        m = self.mov('debito', '1000.00', ref='77', desc='TRF PROVEEDOR')
        g, ag = self.gasto('400.00', dia=6)
        c, ac = self.abono_compra('550.00', dia=6)
        motor.vincular_varios(m, [('abono_gasto', ag.id), ('abono_compra', ac.id)], self.admin)
        primero = m.vinculos.order_by('id').first()
        self.assertEqual(primero.diferencia, Decimal('-50.00'))
        self.assertIn('Difiere del banco en Bs 50.00', primero.nota)

    def test_vincular_varios_sin_registros_o_con_uno_inexistente_falla(self):
        from sevens import conciliacion_bancaria as motor
        m = self.mov('debito', '1000.00', ref='77', desc='TRF PROVEEDOR')
        with self.assertRaises(motor.AccionInvalida):
            motor.vincular_varios(m, [], self.admin)
        with self.assertRaises(motor.AccionInvalida):
            motor.vincular_varios(m, [('abono_gasto', 999999)], self.admin)

    def test_candidatos_todos_incluye_registros_de_monto_muy_distinto_con_la_misma_referencia_primero(self):
        from sevens import conciliacion_bancaria as motor
        m = self.mov('debito', '1000.00', ref='90819857', desc='TRF PROVEEDOR')
        g, ag = self.gasto('400.00', descripcion='Flete', dia=5)
        c, ac = self.abono_compra('100.00', dia=5, referencia='90819857')
        normales = [(x.tipo, x.id) for x, _ in motor.candidatos_para(m)]
        todos = [(x.tipo, x.id) for x, _ in motor.candidatos_para(m, todos=True)]
        self.assertNotIn(('abono_gasto', ag.id), normales)
        self.assertEqual(set(todos), {('abono_gasto', ag.id), ('abono_compra', ac.id)})
        self.assertEqual(todos[0], ('abono_compra', ac.id))

    # ---- comisiones, POS, reverso
    def test_las_comisiones_del_dia_se_comparan_en_suma_contra_el_gasto_de_comision(self):
        a = self.mov('debito', '10.00', ref='1', desc='COM TRF 019331385')
        b = self.mov('debito', '15.50', ref='2', desc='TDY COM.P2P BNC 4125486135')
        self.gasto('25.50', descripcion='comision bancaria', categoria=self.cat_comision)
        self.assertEqual(self.conciliar(), {'conciliado': 2})
        for m in (a, b):
            m.refresh_from_db()
            v = m.vinculos.get()
            self.assertEqual((m.estado, v.metodo, v.estado), ('conciliado', 'comision_dia', 'confirmado'))

    def test_comisiones_cuya_suma_no_coincide_van_a_revision_y_sin_gasto_quedan_sin_coincidencia(self):
        a = self.mov('debito', '10.00', ref='1', desc='COM TRF 019331385', dia=5)
        self.gasto('30.00', descripcion='comision bancaria', categoria=self.cat_comision, dia=5)
        b = self.mov('debito', '12.00', ref='2', desc='DOM POS DGL 88013794', dia=6)  # ese dia no hay gasto
        self.assertEqual(self.conciliar(), {'por_revisar': 1, 'sin_coincidencia': 1})
        a.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual((a.estado, b.estado), ('por_revisar', 'sin_coincidencia'))
        self.assertIn('difiere', a.vinculos.get().nota)

    def test_el_pos_no_se_vincula_pero_se_compara_por_dia_de_acreditacion(self):
        from sevens import conciliacion_bancaria as motor
        m = self.mov('credito', '990.00', ref='940100562', desc='POS MAE 88013794 001 0056 3009', dia=7)
        self.M.Lote.objects.create(
            numero=1, metodo_pago=self.pos, fecha_operacion=date(2026, 10, 6), estado='acreditado',
            fecha_abono_real=date(2026, 10, 7), monto_bruto_sistema_bs=Decimal('1000.00'),
        )
        self.assertEqual(self.conciliar(), {'pos': 1})
        m.refresh_from_db()
        self.assertEqual(m.estado, 'pendiente')
        fila = motor.resumen_pos(self.CUENTA, date(2026, 10, 1), date(2026, 10, 31))[0]
        self.assertEqual((fila['banco'], fila['sistema'], fila['diferencia'], fila['porcentaje']),
                         (Decimal('990.00'), Decimal('1000.00'), Decimal('-10.00'), Decimal('-1.00')))

    def test_registros_del_sistema_que_no_estan_en_el_banco(self):
        from sevens import conciliacion_bancaria as motor
        self.mov('credito', '500.00', ref='4444', desc='TDY RECIB DE VZLA 4245940617')
        conciliado = self.pago('500.00', ref='4444')
        faltante = self.pago('777.00', ref='5555', dia=6)
        self.conciliar()
        filas = motor.registros_sin_movimiento(self.CUENTA, date(2026, 10, 1), date(2026, 10, 31))
        self.assertEqual([(f['sentido'], f['candidato'].id) for f in filas], [('credito', faltante.id)])
        self.assertNotIn(conciliado.id, [f['candidato'].id for f in filas])


class ConciliacionBancariaViewsTests(TestCase):
    """Permisos (solo administrador y contador), importacion por API, acciones y PDF."""

    BASE = '/api/admin/conciliacion-bancaria/'

    def setUp(self):
        for nombre in ('Administrador', 'Contador', 'Mesero', 'Cajera'):
            VGRol.objects.get_or_create(nombre_role=nombre)
        crear = lambda user, rol, ced: VGUsuario.objects.create_user(
            username=user, password='claveConc123', cedula=ced, email=f'{user}@test.test', id_role=VGRol.objects.get(nombre_role=rol),
        )
        self.admin = crear('vc_admin', 'Administrador', '93000001')
        self.contador = crear('vc_contador', 'Contador', '93000002')
        self.mesero = crear('vc_mesero', 'Mesero', '93000003')
        self.cajera = crear('vc_cajera', 'Cajera', '93000004')
        VGMetodoPago.objects.create(nombre='PM Vista', moneda='VES', cuenta_bancaria='Banco Vista')
        self.archivo = _xlsx_bytes([('01oct', [
            ENCABEZADO_BANCO,
            ['01/10/2026 10:00:00', '000111222', 'COMPRA MAESTRO', 'Débito', '-100,00', '900,00', 'hielo'],
            ['01/10/2026 11:00:00', '000111333', 'TDY RECIB DE VZLA 4245940617', 'Crédito', '250,00', '1.150,00', ''],
        ])])

    def subir(self, accion, usuario=None, cuenta='Banco Vista'):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.client.force_login(usuario or self.admin)
        return self.client.post(self.BASE + 'importar/', {
            'action': accion, 'cuenta': cuenta, 'archivo': SimpleUploadedFile('banco.xlsx', self.archivo),
        })

    def test_solo_administrador_y_contador_pueden_entrar(self):
        urls = [self.BASE + 'cuentas/', self.BASE + 'movimientos/?cuenta=Banco Vista&desde=2026-10-01&hasta=2026-10-31']
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 401)             # sin sesion
        for usuario in (self.mesero, self.cajera):
            self.client.force_login(usuario)
            for url in urls:
                self.assertEqual(self.client.get(url).status_code, 403, usuario.username)
            self.assertEqual(self.subir('preview', usuario).status_code, 403)
        for usuario in (self.admin, self.contador):
            self.client.force_login(usuario)
            self.assertEqual(self.client.get(urls[0]).status_code, 200, usuario.username)

    def test_la_vista_previa_no_guarda_y_la_confirmacion_si_y_no_duplica_al_repetir(self):
        r = self.subir('preview')
        self.assertEqual(r.status_code, 200, r.content)
        resumen = r.json()['resumen']
        self.assertEqual((resumen['leidos'], resumen['nuevos'], resumen['ya_cargados']), (2, 2, 0))
        self.assertEqual((resumen['debitos'], resumen['creditos']), ('100.00', '250.00'))
        self.assertEqual(VGMovimientoBancario.objects.count(), 0)

        r = self.subir('confirm')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(VGMovimientoBancario.objects.count(), 2)

        resumen = self.subir('preview').json()['resumen']
        self.assertEqual((resumen['nuevos'], resumen['ya_cargados']), (0, 2))
        self.subir('confirm')
        self.assertEqual(VGMovimientoBancario.objects.count(), 2)

    def test_cuenta_o_archivo_invalidos_dan_400(self):
        self.assertEqual(self.subir('preview', cuenta='No existe').status_code, 400)
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.client.force_login(self.admin)
        r = self.client.post(self.BASE + 'importar/', {'action': 'preview', 'cuenta': 'Banco Vista', 'archivo': SimpleUploadedFile('x.xlsx', b'basura')})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.client.post(self.BASE + 'importar/', {'action': 'preview', 'cuenta': 'Banco Vista'}).status_code, 400)

    def test_listar_movimientos_ignorar_y_reabrir_por_api(self):
        self.subir('confirm')
        url = self.BASE + 'movimientos/?cuenta=Banco Vista&desde=2026-10-01&hasta=2026-10-31'
        data = self.client.get(url).json()
        self.assertEqual(data['resumen']['total'], 2)
        self.assertEqual(data['resumen']['estados']['sin_coincidencia']['cantidad'], 2)
        mov = data['movimientos'][0]
        self.assertEqual((mov['clase'], mov['tipo'], mov['monto']), ('compra_tarjeta', 'debito', '100.00'))

        accion = self.BASE + f'movimientos/{mov["id"]}/accion/'
        r = self.client.post(accion, data=json.dumps({'accion': 'ignorar', 'motivo': ''}), content_type='application/json')
        self.assertEqual(r.status_code, 400)
        r = self.client.post(accion, data=json.dumps({'accion': 'ignorar', 'motivo': 'Cargo ya registrado'}), content_type='application/json')
        self.assertEqual(r.json()['movimiento']['estado'], 'ignorado')
        r = self.client.post(accion, data=json.dumps({'accion': 'reabrir'}), content_type='application/json')
        self.assertEqual(r.json()['movimiento']['estado'], 'sin_coincidencia')
        self.assertEqual(self.client.post(accion, data=json.dumps({'accion': 'volar'}), content_type='application/json').status_code, 400)
        mesero_url = self.BASE + 'movimientos/999999/accion/'
        self.assertEqual(self.client.post(mesero_url, data='{}', content_type='application/json').status_code, 404)

    def test_elegir_varios_registros_para_un_solo_movimiento_por_api(self):
        from decimal import Decimal as D
        from sevens.models import VGAbonoCompra, VGAbonoGasto, VGCategoriaGasto, VGCompra, VGGasto
        self.subir('confirm')
        metodo = VGMetodoPago.objects.get(nombre='PM Vista')
        debito = VGMovimientoBancario.objects.get(tipo='debito')  # Bs 100,00 del dia 01/10
        tasa = D('100')
        g = VGGasto.objects.create(
            categoria=VGCategoriaGasto.objects.get_or_create(nombre='Servicios')[0], descripcion='Hielo', monto=D('0.40'),
            saldo_pendiente=0, estado_pago='pagado', fecha_gasto=date(2026, 10, 1), tasa_cambio_referencia=tasa,
        )
        ag = VGAbonoGasto.objects.create(gasto=g, monto=g.monto, metodo_pago=metodo, tasa_cambio_referencia=tasa, fecha_abono=date(2026, 10, 1))
        c = VGCompra.objects.create(proveedor_nombre='Prov', estado='recibido', total=D('0.60'), saldo_pendiente=0)
        ac = VGAbonoCompra.objects.create(compra=c, monto=c.total, metodo_pago=metodo, tasa_cambio_referencia=tasa, fecha_abono=date(2026, 10, 1))
        self.client.force_login(self.admin)
        url = self.BASE + f'movimientos/{debito.id}/accion/'
        r = self.client.post(url, data=json.dumps({'accion': 'elegir', 'registros': 'basura'}), content_type='application/json')
        self.assertEqual(r.status_code, 400)
        r = self.client.post(url, data=json.dumps({'accion': 'elegir', 'registros': [
            {'tipo': 'abono_gasto', 'origen_id': ag.id}, {'tipo': 'abono_compra', 'origen_id': ac.id},
        ]}), content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        mov = r.json()['movimiento']
        self.assertEqual(mov['estado'], 'conciliado')
        self.assertEqual(sorted(v['origen_tipo'] for v in mov['vinculos']), ['abono_compra', 'abono_gasto'])
        r = self.client.get(self.BASE + f'movimientos/{debito.id}/candidatos/?todos=1')
        self.assertEqual(r.status_code, 200)

    def test_el_pdf_lo_descargan_solo_administrador_y_contador(self):
        self.subir('confirm')
        url = self.BASE + 'pdf/?cuenta=Banco Vista&desde=2026-10-01&hasta=2026-10-31'
        for usuario in (self.admin, self.contador):
            self.client.force_login(usuario)
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, usuario.username)
            self.assertEqual(r['Content-Type'], 'application/pdf')
            self.assertTrue(r.content.startswith(b'%PDF'))
        self.client.force_login(self.mesero)
        self.assertIn(self.client.get(url).status_code, (401, 403))
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self.BASE + 'pdf/?cuenta=Banco Vista&desde=2026-10-31&hasta=2026-10-01').status_code, 400)


class ConciliacionCierreDiarioTests(TestCase):
    """Cierre diario de la conciliacion: la constancia de que el dia se reviso, con su foto de numeros y su bloqueo."""

    CUENTA = 'Banco Cierre'

    def setUp(self):
        from sevens import conciliacion_bancaria as motor
        from sevens.models import VGCierreConciliacion, VGExtractoBancario
        self.motor = motor
        self.Cierre = VGCierreConciliacion
        rol, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.admin = VGUsuario.objects.create_superuser(
            username='cierre_admin', password='claveCierre123', cedula='92000001', email='cierre@test.test', id_role=rol,
        )
        VGMetodoPago.objects.create(nombre='PM Cierre', moneda='VES', cuenta_bancaria='Banco Cierre')
        self.extracto = VGExtractoBancario.objects.create(cuenta_bancaria=self.CUENTA)
        self.n = 0

    def mov(self, dia, tipo='credito', monto='100.00', saldo=None, estado='conciliado', desc='TDY RECIB DE VZLA 4245940617', hora=12, clase=None):
        from sevens.banco_excel import clasificar
        self.n += 1
        return VGMovimientoBancario.objects.create(
            extracto=self.extracto, cuenta_bancaria=self.CUENTA,
            fecha=timezone.make_aware(datetime(2026, 10, dia, hora, self.n % 60)), referencia=str(self.n), descripcion=desc,
            tipo=tipo, monto=Decimal(monto), saldo=Decimal(saldo) if saldo is not None else None,
            clase=clase or clasificar(desc, tipo), huella=f'c{self.n}', estado=estado,
        )

    def cerrar(self, dia, nota='', usuario=None):
        return self.motor.cerrar_dia(self.CUENTA, date(2026, 10, dia), nota, usuario or self.admin)

    # ---- reglas para cerrar
    def test_un_dia_con_movimientos_sin_resolver_no_se_puede_cerrar(self):
        self.mov(5, estado='conciliado')
        self.mov(5, estado='sin_coincidencia')
        self.mov(5, estado='por_revisar')
        with self.assertRaises(self.motor.AccionInvalida) as ctx:
            self.cerrar(5)
        self.assertIn('1 por revisar', str(ctx.exception))
        self.assertIn('1 sin coincidencia', str(ctx.exception))
        self.assertFalse(self.Cierre.objects.exists())

    def test_cierre_guarda_la_foto_del_dia_con_el_saldo_de_la_cadena(self):
        # las filas del archivo no vienen en orden: el saldo final sale de la cadena, no de la ultima fila
        self.mov(5, 'debito', '50.00', saldo='1050.00', desc='COMPRA MAESTRO')
        self.mov(5, 'credito', '25.00', saldo='1075.00')
        self.mov(5, 'credito', '100.00', saldo='1100.00', estado='conciliado')
        ignorado = self.mov(5, 'debito', '5.00', saldo='1070.00', estado='ignorado', desc='OTRO CARGO')
        VGMovimientoBancario.objects.filter(pk=ignorado.pk).update(saldo=Decimal('1070.00'))
        # cadena: 1000 -> +100 -> 1100 -> -50 -> 1050 -> +25 -> 1075 -> -5 -> 1070
        c = self.cerrar(5, usuario=self.admin)
        self.assertEqual((c.estado, c.movimientos_total, c.conciliados, c.ignorados), ('vigente', 4, 3, 1))
        self.assertEqual((c.creditos, c.debitos), (Decimal('125.00'), Decimal('55.00')))
        self.assertEqual((c.saldo_final_banco, c.saldo_inicial_banco), (Decimal('1070.00'), Decimal('1000.00')))
        self.assertEqual((c.saltos_saldo, c.creado_por), (0, self.admin))

    def test_el_pos_pendiente_no_impide_cerrar_el_dia(self):
        self.mov(5, estado='pendiente', desc='POS MAE 88013794 001 0056 3009', monto='990.00')
        c = self.cerrar(5)
        self.assertEqual((c.pendientes_pos, c.pos_banco), (1, Decimal('990.00')))

    def test_un_dia_sin_movimientos_solo_se_cierra_con_nota_y_no_se_cierra_el_futuro_ni_dos_veces(self):
        with self.assertRaises(self.motor.AccionInvalida):
            self.cerrar(5)
        c = self.cerrar(5, nota='Feriado, el banco no tuvo movimientos')
        self.assertEqual((c.movimientos_total, c.nota), (0, 'Feriado, el banco no tuvo movimientos'))
        with self.assertRaises(self.motor.AccionInvalida):
            self.cerrar(5, nota='otra vez')
        futuro = timezone.localdate() + timedelta(days=3)
        with self.assertRaises(self.motor.AccionInvalida):
            self.motor.cerrar_dia(self.CUENTA, futuro, 'x', self.admin)

    # ---- un dia cerrado queda bloqueado
    def test_un_dia_cerrado_no_admite_cambios_ni_cruces_ni_lineas_nuevas(self):
        from sevens.banco_excel import parsear_extracto
        m = self.mov(5, estado='sin_coincidencia')
        self.motor.ignorar_movimiento(m, 'Cargo del banco', self.admin)
        self.cerrar(5)
        for accion in (
            lambda: self.motor.ignorar_movimiento(m, 'otro motivo', self.admin),
            lambda: self.motor.reabrir_movimiento(m, self.admin),
        ):
            with self.assertRaises(self.motor.AccionInvalida):
                accion()
        self.assertEqual(self.motor.conciliar(self.CUENTA, date(2026, 10, 1), date(2026, 10, 31), self.admin), {})

        # una linea nueva de ese dia en un archivo posterior NO se importa; las de otros dias si
        archivo = parsear_extracto(_xlsx_bytes([('d', [
            ENCABEZADO_BANCO,
            ['05/10/2026 18:00:00', '777', 'COMPRA MAESTRO', 'Débito', '-10,00', '90,00', ''],
            ['06/10/2026 18:00:00', '778', 'COMPRA MAESTRO', 'Débito', '-20,00', '70,00', ''],
        ])]), 'x.xlsx')
        self.assertEqual(self.motor.movimientos_en_dias_cerrados(self.CUENTA, archivo)['cantidad'], 1)
        extracto = self.motor.importar_extracto(self.CUENTA, archivo, 'x.xlsx', self.admin)
        self.assertEqual((extracto.movimientos_nuevos, extracto.omitidos_dia_cerrado), (1, 1))
        self.assertFalse(VGMovimientoBancario.objects.filter(referencia='777').exists())

    def test_reabrir_deja_historial_y_permite_volver_a_cerrar(self):
        c1 = self.cerrar(5, nota='Sin movimientos')
        with self.assertRaises(self.motor.AccionInvalida):
            self.motor.reabrir_cierre(c1, '  ', self.admin)
        self.motor.reabrir_cierre(c1, 'Faltaba una línea del banco', self.admin)
        c1.refresh_from_db()
        self.assertEqual((c1.estado, c1.reabierto_por, c1.motivo_reapertura), ('reabierto', self.admin, 'Faltaba una línea del banco'))
        self.assertIsNotNone(c1.fecha_reapertura)
        c2 = self.cerrar(5, nota='Ahora sí')
        self.assertEqual(self.Cierre.objects.filter(fecha=date(2026, 10, 5)).count(), 2)
        self.assertEqual(self.Cierre.objects.filter(fecha=date(2026, 10, 5), estado='vigente').get(), c2)
        with self.assertRaises(self.motor.AccionInvalida):
            self.motor.reabrir_cierre(c1, 'ya estaba reabierto', self.admin)

    # ---- continuidad del saldo entre dias
    def test_si_el_saldo_no_encadena_con_el_dia_anterior_hace_falta_una_nota(self):
        self.mov(5, 'credito', '100.00', saldo='1100.00')      # dia 5: abre en 1000, cierra en 1100
        self.cerrar(5)
        self.mov(6, 'debito', '50.00', saldo='1000.00', desc='COMPRA MAESTRO')   # abre en 1050: no cuadra con 1100
        with self.assertRaises(self.motor.AccionInvalida) as ctx:
            self.cerrar(6)
        self.assertIn('no encadena', str(ctx.exception))
        c = self.cerrar(6, nota='Falta una línea de Bs 50 en el archivo del banco')
        dias, resumen = self.motor.listar_cierres(self.CUENTA, date(2026, 10, 5), date(2026, 10, 6))
        self.assertEqual([d['continuidad'] for d in dias], [None, False])
        self.assertEqual((resumen['cerrados'], resumen['discontinuidades'], resumen['completo']), (2, 1, False))
        self.assertEqual(c.saldo_inicial_banco, Decimal('1050.00'))

    def test_dias_que_encadenan_dan_continuidad_y_el_periodo_queda_completo(self):
        self.mov(5, 'credito', '100.00', saldo='1100.00')
        self.mov(6, 'debito', '50.00', saldo='1050.00', desc='COMPRA MAESTRO')
        self.cerrar(5)
        self.cerrar(6)
        dias, resumen = self.motor.listar_cierres(self.CUENTA, date(2026, 10, 5), date(2026, 10, 6))
        self.assertEqual([d['continuidad'] for d in dias], [None, True])
        self.assertTrue(resumen['completo'])
        self.assertEqual((resumen['creditos_cerrados'], resumen['debitos_cerrados']), (Decimal('100.00'), Decimal('50.00')))

    def test_listar_cierres_distingue_cerrado_pendiente_listo_y_sin_movimientos(self):
        self.mov(5)                                  # listo para cerrar
        self.mov(6, estado='sin_coincidencia')       # pendiente
        self.mov(7)                                  # se cierra
        self.cerrar(7)
        dias, resumen = self.motor.listar_cierres(self.CUENTA, date(2026, 10, 5), date(2026, 10, 8))
        self.assertEqual([d['estado'] for d in dias], ['listo', 'pendiente', 'cerrado', 'sin_movimientos'])
        self.assertEqual((resumen['cerrados'], resumen['pendientes'], resumen['listos'], resumen['sin_movimientos']), (1, 1, 1, 1))
        self.assertFalse(resumen['completo'])


class ConciliacionCierreDiarioViewsTests(TestCase):
    """API de cierres: solo administrador y contador, exige confirmar la revision y bloquea los dias cerrados."""

    BASE = '/api/admin/conciliacion-bancaria/'

    def setUp(self):
        for nombre in ('Administrador', 'Contador', 'Mesero'):
            VGRol.objects.get_or_create(nombre_role=nombre)
        crear = lambda user, rol, ced: VGUsuario.objects.create_user(
            username=user, password='claveCierre123', cedula=ced, email=f'{user}@test.test', id_role=VGRol.objects.get(nombre_role=rol),
        )
        self.contador = crear('cv_contador', 'Contador', '91000001')
        self.mesero = crear('cv_mesero', 'Mesero', '91000002')
        VGMetodoPago.objects.create(nombre='PM Cierre V', moneda='VES', cuenta_bancaria='Banco Cierre V')
        from sevens.models import VGExtractoBancario
        extracto = VGExtractoBancario.objects.create(cuenta_bancaria='Banco Cierre V')
        self.mov = VGMovimientoBancario.objects.create(
            extracto=extracto, cuenta_bancaria='Banco Cierre V', fecha=timezone.make_aware(datetime(2026, 10, 5, 12, 0)),
            referencia='1', descripcion='COMPRA MAESTRO', tipo='debito', monto=Decimal('40.00'), saldo=Decimal('960.00'),
            clase='compra_tarjeta', huella='v1', estado='sin_coincidencia',
        )

    def post(self, ruta, cuerpo):
        return self.client.post(self.BASE + ruta, data=json.dumps(cuerpo), content_type='application/json')

    def test_solo_administrador_y_contador(self):
        url = self.BASE + 'cierres/?cuenta=Banco Cierre V&desde=2026-10-05&hasta=2026-10-05'
        self.assertEqual(self.client.get(url).status_code, 401)
        self.client.force_login(self.mesero)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.post('cierres/cerrar/', {}).status_code, 403)
        self.client.force_login(self.contador)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_cerrar_exige_confirmar_resolver_los_pendientes_y_luego_bloquea_el_dia(self):
        self.client.force_login(self.contador)
        base = {'cuenta': 'Banco Cierre V', 'fecha': '2026-10-05', 'nota': ''}
        self.assertEqual(self.post('cierres/cerrar/', base).status_code, 400)                  # falta confirmar la revision
        r = self.post('cierres/cerrar/', {**base, 'confirmo': True})
        self.assertEqual(r.status_code, 400)                                                    # queda uno sin coincidencia
        self.assertIn('sin coincidencia', r.json()['message'])

        accion = self.BASE + f'movimientos/{self.mov.id}/accion/'
        r = self.client.post(accion, data=json.dumps({'accion': 'ignorar', 'motivo': 'Cargo ya contabilizado'}), content_type='application/json')
        self.assertEqual(r.status_code, 200)
        r = self.post('cierres/cerrar/', {**base, 'confirmo': True})
        self.assertEqual(r.status_code, 201, r.content)
        dia = r.json()['dia']
        self.assertEqual((dia['estado'], dia['cierre']['movimientos_total'], dia['cierre']['saldo_final_banco']), ('cerrado', 1, '960.00'))
        self.assertEqual(dia['cierre']['cerrado_por'], 'cv_contador')

        # el movimiento ahora esta bloqueado
        r = self.client.post(accion, data=json.dumps({'accion': 'reabrir'}), content_type='application/json')
        self.assertEqual(r.status_code, 400)
        movs = self.client.get(self.BASE + 'movimientos/?cuenta=Banco Cierre V&desde=2026-10-01&hasta=2026-10-31').json()['movimientos']
        self.assertTrue(movs[0]['dia_cerrado'])

        # reabrir el cierre (con motivo) lo desbloquea
        cierre_id = dia['cierre']['id']
        self.assertEqual(self.post(f'cierres/{cierre_id}/reabrir/', {'motivo': ''}).status_code, 400)
        r = self.post(f'cierres/{cierre_id}/reabrir/', {'motivo': 'Falta una línea'})
        self.assertEqual((r.status_code, r.json()['dia']['estado']), (200, 'listo'))
        r = self.client.post(accion, data=json.dumps({'accion': 'reabrir'}), content_type='application/json')
        self.assertEqual(r.status_code, 200)

    def test_el_listado_de_cierres_y_el_pdf_incluyen_el_estado_de_cada_dia(self):
        self.client.force_login(self.contador)
        data = self.client.get(self.BASE + 'cierres/?cuenta=Banco Cierre V&desde=2026-10-05&hasta=2026-10-06').json()
        self.assertEqual([d['estado'] for d in data['dias']], ['pendiente', 'sin_movimientos'])
        self.assertEqual((data['resumen']['dias'], data['resumen']['cerrados'], data['resumen']['completo']), (2, 0, False))
        r = self.client.get(self.BASE + 'pdf/?cuenta=Banco Cierre V&desde=2026-10-05&hasta=2026-10-06&conciliados=0')
        self.assertEqual((r.status_code, r.content[:4]), (200, b'%PDF'))


class InhabilitarGastoTests(TestCase):
    """Inhabilitar un gasto: el dinero vuelve al banco, con motivo obligatorio, advertencias y auditoria."""

    def setUp(self):
        from sevens.models import VGAbonoGasto, VGCategoriaGasto, VGGasto
        rol, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        VGRol.objects.get_or_create(nombre_role='Cajera')
        self.admin = VGUsuario.objects.create_superuser(
            username='inh_admin', password='claveInh123', cedula='96000001', email='inh@test.test', id_role=rol,
        )
        self.client.force_login(self.admin)
        _set_tasa_actual('100.0000')
        self.metodo = VGMetodoPago.objects.create(nombre='Transf Inh', moneda='VES', cuenta_bancaria='Banco Inh')
        self.cat = VGCategoriaGasto.objects.get_or_create(nombre='Servicios')[0]
        self.hoy = timezone.localdate()
        # gasto de $100 pagado en Bs (tasa 100) = Bs 10.000 que salieron del banco
        self.gasto = VGGasto.objects.create(
            categoria=self.cat, descripcion='Luz de octubre', monto=Decimal('100'), saldo_pendiente=0,
            estado_pago='pagado', fecha_gasto=self.hoy, tasa_cambio_referencia=Decimal('100'),
        )
        self.abono = VGAbonoGasto.objects.create(
            gasto=self.gasto, monto=Decimal('100'), metodo_pago=self.metodo, tasa_cambio_referencia=Decimal('100'),
        )

    def url(self, gasto=None):
        return f'/api/admin/gastos/{(gasto or self.gasto).id}/inhabilitar/'

    def post(self, cuerpo, gasto=None):
        return self.client.post(self.url(gasto), data=json.dumps(cuerpo), content_type='application/json')

    def saldo_bs(self):
        from sevens.reportes import disponibilidad_por_cuenta
        _cuentas, bancos = disponibilidad_por_cuenta(self.hoy)
        return next(b for b in bancos if b['nombre'] == 'Banco Inh')['saldo_disponible_bs']

    def test_inhabilitar_hace_subir_el_banco_y_deja_la_auditoria(self):
        from sevens.models import VGInhabilitacionGasto
        self.assertEqual(self.saldo_bs(), Decimal('-10000.00'))

        # la vista previa dice que el dinero vuelve y no toca nada
        previa = self.client.get(self.url()).json()
        self.assertEqual(previa['accion'], 'inhabilitar')
        self.assertEqual([a['codigo'] for a in previa['advertencias']], ['devuelve_al_banco'])
        self.assertIn('Banco Inh: Bs 10.000,00', previa['advertencias'][0]['detalle'])
        self.assertEqual(previa['bloqueos'], [])
        self.assertEqual(self.saldo_bs(), Decimal('-10000.00'))

        # sin motivo: 400; con motivo pero sin aceptar la advertencia: 409 y no cambia nada
        self.assertEqual(self.post({'accion': 'inhabilitar', 'motivo': 'corto', 'aceptadas': ['devuelve_al_banco']}).status_code, 400)
        r = self.post({'accion': 'inhabilitar', 'motivo': 'Se cargo dos veces por error'})
        self.assertEqual(r.status_code, 409)
        self.assertTrue(r.json()['requiere_confirmacion'])
        self.assertEqual([a['codigo'] for a in r.json()['advertencias']], ['devuelve_al_banco'])
        self.assertEqual(self.saldo_bs(), Decimal('-10000.00'))
        self.assertEqual(VGInhabilitacionGasto.objects.count(), 0)

        r = self.post({'accion': 'inhabilitar', 'motivo': 'Se cargo dos veces por error', 'aceptadas': ['devuelve_al_banco']})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()['gasto']['inhabilitado'])
        self.gasto.refresh_from_db()
        self.assertTrue(self.gasto.inhabilitado)
        self.assertEqual(self.saldo_bs(), Decimal('0.00'))           # el banco subio lo que habia salido

        auditoria = VGInhabilitacionGasto.objects.get()
        self.assertEqual((auditoria.accion, auditoria.motivo, auditoria.creado_por), ('inhabilitado', 'Se cargo dos veces por error', self.admin))
        self.assertEqual(auditoria.monto_usd_afectado, Decimal('100.00'))
        self.assertEqual(auditoria.efecto_cuentas[0]['cuenta'], 'Banco Inh')
        self.assertEqual(auditoria.efecto_cuentas[0]['bs'], '10000.00')
        self.assertEqual([a['codigo'] for a in auditoria.advertencias_aceptadas], ['devuelve_al_banco'])

        # no se puede inhabilitar dos veces
        r = self.post({'accion': 'inhabilitar', 'motivo': 'Otra vez por si acaso', 'aceptadas': ['devuelve_al_banco']})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()['bloqueos'][0]['codigo'], 'ya_inhabilitado')

    def test_rehabilitar_vuelve_a_sacar_el_dinero_del_banco(self):
        from sevens.models import VGInhabilitacionGasto
        self.post({'accion': 'inhabilitar', 'motivo': 'Se cargo dos veces por error', 'aceptadas': ['devuelve_al_banco']})
        self.assertEqual(self.saldo_bs(), Decimal('0.00'))
        previa = self.client.get(self.url()).json()      # ya inhabilitado: la vista previa es de rehabilitar
        self.assertEqual((previa['accion'], previa['advertencias'][0]['codigo']), ('rehabilitar', 'vuelve_a_salir'))
        r = self.post({'accion': 'rehabilitar', 'motivo': 'Resulto que si era un gasto real', 'aceptadas': ['vuelve_a_salir']})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.saldo_bs(), Decimal('-10000.00'))
        self.assertEqual(
            list(VGInhabilitacionGasto.objects.order_by('id').values_list('accion', flat=True)), ['inhabilitado', 'rehabilitado'],
        )

    def test_un_gasto_inhabilitado_no_suma_ni_se_puede_pagar_ni_editar(self):
        self.post({'accion': 'inhabilitar', 'motivo': 'Se cargo dos veces por error', 'aceptadas': ['devuelve_al_banco']})
        lista = self.client.get('/api/admin/gastos/').json()
        fila = next(g for g in lista['gastos'] if g['id'] == self.gasto.id)
        self.assertTrue(fila['inhabilitado'])
        self.assertEqual(fila['inhabilitacion']['motivo'], 'Se cargo dos veces por error')
        self.assertEqual(Decimal(lista['total_general']), Decimal('0'))
        self.assertEqual(self.client.get('/api/admin/gastos/?inhabilitados=ocultar').json()['gastos'], [])
        # no sale en cuentas por pagar ni en el estado de resultados
        from sevens.models import VGGasto
        pendiente = VGGasto.objects.create(
            categoria=self.cat, descripcion='Pendiente', monto=Decimal('5'), saldo_pendiente=Decimal('5'),
            estado_pago='pendiente', fecha_gasto=self.hoy, tasa_cambio_referencia=Decimal('100'),
        )
        self.post({'accion': 'inhabilitar', 'motivo': 'No era un gasto del negocio', 'aceptadas': ['sin_pagos']}, gasto=pendiente)
        por_pagar = self.client.get('/api/cuentas-por-pagar/').json()['compras']
        self.assertNotIn(pendiente.id, [c['id'] for c in por_pagar if c['tipo'] == 'gasto'])
        # ni abonarlo ni editarlo
        r = self.client.post(
            f'/api/admin/gastos/{pendiente.id}/abonos/',
            data=json.dumps({'monto': '1', 'metodo_pago_id': self.metodo.id}), content_type='application/json',
        )
        self.assertEqual(r.status_code, 409)
        r = self.client.post(
            f'/api/admin/gastos/{self.gasto.id}/', data=json.dumps({'action': 'editar', 'motivo': 'x', 'monto': '50'}),
            content_type='application/json',
        )
        self.assertEqual(r.status_code, 409)

    def test_un_gasto_de_un_mes_anterior_pide_aceptar_el_cambio_de_periodo(self):
        from sevens.models import VGGasto
        viejo = VGGasto.objects.create(
            categoria=self.cat, descripcion='Alquiler del mes pasado', monto=Decimal('50'), saldo_pendiente=Decimal('50'),
            estado_pago='pendiente', fecha_gasto=self.hoy.replace(day=1) - timedelta(days=3), tasa_cambio_referencia=Decimal('100'),
        )
        codigos = [a['codigo'] for a in self.client.get(self.url(viejo)).json()['advertencias']]
        self.assertEqual(sorted(codigos), ['periodo_pasado', 'sin_pagos'])
        r = self.post({'accion': 'inhabilitar', 'motivo': 'Ese alquiler no corresponde', 'aceptadas': ['sin_pagos']}, gasto=viejo)
        self.assertEqual(r.status_code, 409)
        self.assertEqual([a['codigo'] for a in r.json()['advertencias']], ['periodo_pasado'])

    def test_la_comision_de_una_liquidacion_de_cashea_no_se_puede_inhabilitar(self):
        from sevens.models import VGLiquidacionCashea
        destino = VGMetodoPago.objects.create(nombre='Destino Cashea', moneda='VES', cuenta_bancaria='Banco Dest')
        VGLiquidacionCashea.objects.create(
            numero=1, fecha_deposito=self.hoy, cuenta_cashea=self.metodo, cuenta_destino=destino, tasa_cambio=Decimal('100'),
            deposito_bs=Decimal('900'), monto_financiado_usd=Decimal('10'), neto_usd=Decimal('9'), comision_usd=Decimal('1'),
            gasto=self.gasto,
        )
        previa = self.client.get(self.url()).json()
        self.assertEqual([b['codigo'] for b in previa['bloqueos']], ['liquidacion_cashea'])
        r = self.post({'accion': 'inhabilitar', 'motivo': 'Intento sobre la comision de Cashea', 'aceptadas': ['devuelve_al_banco']})
        self.assertEqual(r.status_code, 409)
        self.gasto.refresh_from_db()
        self.assertFalse(self.gasto.inhabilitado)

    def test_solo_el_administrador_puede_inhabilitar(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url()).status_code, 401)
        self.assertEqual(self.post({'accion': 'inhabilitar', 'motivo': 'Intento sin sesion'}).status_code, 401)
        cajera = VGUsuario.objects.create_user(
            username='inh_cajera', password='claveInh123', cedula='96000002', email='inhc@test.test',
            id_role=VGRol.objects.get(nombre_role='Cajera'),
        )
        self.client.force_login(cajera)
        self.assertEqual(self.post({'accion': 'inhabilitar', 'motivo': 'Intento de la cajera'}).status_code, 401)
        self.gasto.refresh_from_db()
        self.assertFalse(self.gasto.inhabilitado)

    # ---- conciliacion bancaria
    def _movimiento_conciliado(self, dia=None):
        from sevens import conciliacion_bancaria as motor
        from sevens.models import VGExtractoBancario, VGMovimientoBancario
        dia = dia or self.hoy
        extracto = VGExtractoBancario.objects.create(cuenta_bancaria='Banco Inh')
        mov = VGMovimientoBancario.objects.create(
            extracto=extracto, cuenta_bancaria='Banco Inh', fecha=timezone.make_aware(datetime.combine(dia, datetime.min.time().replace(hour=12))),
            referencia='123456', descripcion='TRF PROVEEDOR', tipo='debito', monto=Decimal('10000.00'), clase='transferencia_enviada',
            huella='inh1',
        )
        motor.vincular_manual(mov, 'abono_gasto', self.abono.id, self.admin)
        mov.refresh_from_db()
        self.assertEqual(mov.estado, 'conciliado')
        return mov

    def test_inhabilitar_un_gasto_conciliado_deshace_el_vinculo_y_lo_audita(self):
        from sevens.models import VGConciliacionMovimiento, VGInhabilitacionGasto
        mov = self._movimiento_conciliado()
        previa = self.client.get(self.url()).json()
        self.assertEqual([a['codigo'] for a in previa['advertencias']], ['devuelve_al_banco', 'conciliado'])
        r = self.post({
            'accion': 'inhabilitar', 'motivo': 'Era un pago duplicado del banco', 'aceptadas': ['devuelve_al_banco', 'conciliado'],
        })
        self.assertEqual(r.status_code, 200, r.content)
        mov.refresh_from_db()
        self.assertFalse(VGConciliacionMovimiento.objects.filter(movimiento=mov, estado='confirmado').exists())
        self.assertNotEqual(mov.estado, 'conciliado')
        deshechos = VGInhabilitacionGasto.objects.get().vinculos_deshechos
        self.assertEqual([d['movimiento_id'] for d in deshechos], [mov.id])
        # el pago inhabilitado ya no aparece como candidato ni como "en el sistema, no en el banco"
        from sevens import conciliacion_bancaria as motor
        self.assertEqual(motor.registros_sin_movimiento('Banco Inh', self.hoy, self.hoy), [])

    def test_si_el_dia_del_movimiento_esta_cerrado_bloquea(self):
        from sevens.models import VGCierreConciliacion
        self._movimiento_conciliado()
        VGCierreConciliacion.objects.create(cuenta_bancaria='Banco Inh', fecha=self.hoy, estado='vigente')
        previa = self.client.get(self.url()).json()
        self.assertEqual([b['codigo'] for b in previa['bloqueos']], ['dia_conciliacion_cerrado'])
        r = self.post({
            'accion': 'inhabilitar', 'motivo': 'Era un pago duplicado del banco', 'aceptadas': ['devuelve_al_banco', 'conciliado'],
        })
        self.assertEqual(r.status_code, 409)
        self.gasto.refresh_from_db()
        self.assertFalse(self.gasto.inhabilitado)


class ServiciosAdicionalesTests(TestCase):
    """Servicios adicionales: catalogo del administrador/contador, varios por pedido, sin IVA, sin costo (entrada neta)."""

    def setUp(self):
        from sevens.models import VGServicioAdicional
        roles = {n: VGRol.objects.get_or_create(nombre_role=n)[0] for n in ('Administrador', 'Contador', 'Cajera', 'Mesero')}
        crear = lambda user, rol, ced: VGUsuario.objects.create_user(
            username=user, password='claveSrv123', cedula=ced, email=f'{user}@sevens.test', id_role=roles[rol],
        )
        self.admin = crear('sv_admin', 'Administrador', '98000001')
        self.contador = crear('sv_contador', 'Contador', '98000002')
        self.cajera = crear('sv_cajera', 'Cajera', '98000003')
        self.mesero = crear('sv_mesero', 'Mesero', '98000004')
        categoria = VGCategoriaProducto.objects.create(nombre='Platos SV', no_requiere_cocina=True)
        self.plato = VGProducto.objects.create(nombre='Plato SV', categoria=categoria, precio_venta='10.00', costo_estimado='4.00', disponible=True)
        self.efectivo = VGMetodoPago.objects.create(nombre='Efectivo SV', moneda='USD', es_efectivo=True)
        _set_tasa_actual('100.0000')
        self.torta = VGServicioAdicional.objects.create(nombre='Torta de cumpleaños', precio=Decimal('15.00'))
        self.descorche = VGServicioAdicional.objects.create(nombre='Descorche', precio=Decimal('5.50'))

    def post(self, url, payload=None, usuario=None):
        self.client.force_login(usuario or self.cajera)
        return self.client.post(url, data=json.dumps(payload or {}), content_type='application/json')

    def crear_pedido(self, servicios=None, usuario=None, **extra):
        payload = {'tipo_pedido': 'llevar', 'cliente_nombre': 'Cliente SV', 'items': [{'product_id': self.plato.id, 'cantidad': 2}], **extra}
        if servicios is not None:
            payload['servicios'] = servicios
        return self.post('/api/pedidos/', payload, usuario)

    def pedido(self, respuesta):
        self.assertEqual(respuesta.status_code, 201, respuesta.content)
        return VGPedido.objects.get(pk=respuesta.json()['pedido']['id'])

    # ---- catalogo
    def test_solo_administrador_o_contador_crean_y_editan_el_catalogo(self):
        cuerpo = {'nombre': 'Decoración de mesa', 'precio': '20', 'descripcion': 'Globos y flores'}
        for usuario in (self.cajera, self.mesero):
            self.assertEqual(self.post('/api/servicios-adicionales/', cuerpo, usuario).status_code, 401)
        r = self.post('/api/servicios-adicionales/', cuerpo, self.contador)
        self.assertEqual(r.status_code, 201, r.content)
        nuevo = r.json()['servicio']
        self.assertEqual((nuevo['nombre'], nuevo['precio'], nuevo['activo']), ('Decoración de mesa', '20.00', True))
        # nombre repetido o precio invalido
        self.assertEqual(self.post('/api/servicios-adicionales/', {'nombre': 'descorche', 'precio': '1'}, self.admin).status_code, 400)
        self.assertEqual(self.post('/api/servicios-adicionales/', {'nombre': 'Otro', 'precio': '-3'}, self.admin).status_code, 400)
        self.assertEqual(self.post('/api/servicios-adicionales/', {'nombre': '', 'precio': '3'}, self.admin).status_code, 400)
        # editar: solo admin/contador; no se puede con otro rol
        url = f'/api/servicios-adicionales/{nuevo["id"]}/'
        self.assertEqual(self.post(url, {'precio': '25'}, self.cajera).status_code, 401)
        r = self.post(url, {'precio': '25.50', 'activo': False}, self.admin)
        self.assertEqual((r.json()['servicio']['precio'], r.json()['servicio']['activo']), ('25.50', False))

    def test_cualquier_rol_ve_solo_los_activos_y_el_admin_puede_ver_todos(self):
        from sevens.models import VGServicioAdicional
        VGServicioAdicional.objects.filter(pk=self.descorche.pk).update(activo=False)
        self.client.force_login(self.mesero)
        nombres = [s['nombre'] for s in self.client.get('/api/servicios-adicionales/').json()['servicios']]
        self.assertEqual(nombres, ['Torta de cumpleaños'])
        self.assertEqual(len(self.client.get('/api/servicios-adicionales/?todos=1').json()['servicios']), 1)  # el mesero no ve inactivos
        self.client.force_login(self.admin)
        self.assertEqual(len(self.client.get('/api/servicios-adicionales/?todos=1').json()['servicios']), 2)
        self.client.logout()
        self.assertEqual(self.client.get('/api/servicios-adicionales/').status_code, 401)

    # ---- en el pedido
    def test_un_pedido_lleva_varios_servicios_y_el_mismo_mas_de_una_vez_sumados_al_total_sin_iva(self):
        pedido = self.pedido(self.crear_pedido(
            servicios=[{'servicio_id': self.torta.id, 'cantidad': 1}, {'servicio_id': self.descorche.id, 'cantidad': 2},
                       {'servicio_id': self.descorche.id, 'cantidad': 1}],
            usuario=self.mesero,   # cualquier rol puede ponerlos
        ))
        lineas = {l.nombre: (l.cantidad, l.precio_unitario, l.subtotal) for l in pedido.servicios.all()}
        self.assertEqual(lineas, {'Torta de cumpleaños': (1, Decimal('15.00'), Decimal('15.00')), 'Descorche': (3, Decimal('5.50'), Decimal('16.50'))})
        self.assertEqual((pedido.subtotal, pedido.cargo_servicios, pedido.total), (Decimal('20.00'), Decimal('31.50'), Decimal('51.50')))

    def test_servicio_inactivo_inexistente_o_con_cantidad_invalida_se_rechaza(self):
        from sevens.models import VGServicioAdicional
        VGServicioAdicional.objects.filter(pk=self.descorche.pk).update(activo=False)
        for servicios in ([{'servicio_id': self.descorche.id, 'cantidad': 1}], [{'servicio_id': 99999, 'cantidad': 1}],
                          [{'servicio_id': self.torta.id, 'cantidad': 0}], [{'servicio_id': self.torta.id, 'cantidad': 500}], 'hola'):
            self.assertEqual(self.crear_pedido(servicios=servicios).status_code, 400, servicios)
        self.assertEqual(VGPedido.objects.count(), 0)

    def test_cambiar_el_precio_del_catalogo_no_toca_lo_ya_cobrado(self):
        pedido = self.pedido(self.crear_pedido(servicios=[{'servicio_id': self.torta.id, 'cantidad': 1}]))
        self.post(f'/api/servicios-adicionales/{self.torta.id}/', {'precio': '99', 'activo': False}, self.admin)
        pedido.refresh_from_db()
        self.assertEqual((pedido.cargo_servicios, pedido.total), (Decimal('15.00'), Decimal('35.00')))
        # al editar el pedido conservando el servicio (ya inactivo y con otro precio) se mantiene el precio original
        r = self.post(f'/api/pedidos/{pedido.id}/servicios/', {'servicios': [{'servicio_id': self.torta.id, 'cantidad': 2}]})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['pedido']['cargo_servicios'], '30.00')

    def test_agregar_cambiar_y_quitar_servicios_de_un_pedido_ya_creado(self):
        pedido = self.pedido(self.crear_pedido())
        url = f'/api/pedidos/{pedido.id}/servicios/'
        r = self.post(url, {'servicios': [{'servicio_id': self.torta.id, 'cantidad': 1}, {'servicio_id': self.descorche.id, 'cantidad': 2}]}, self.mesero)
        self.assertEqual((r.status_code, r.json()['pedido']['total']), (200, '46.00'))
        r = self.post(url, {'servicios': [{'servicio_id': self.descorche.id, 'cantidad': 1}]})
        self.assertEqual(r.json()['pedido']['total'], '25.50')
        r = self.post(url, {'servicios': []})
        self.assertEqual((r.json()['pedido']['total'], r.json()['pedido']['servicios']), ('20.00', []))
        VGPedido.objects.filter(pk=pedido.pk).update(estado='pagado')
        self.assertEqual(self.post(url, {'servicios': [{'servicio_id': self.torta.id, 'cantidad': 1}]}).status_code, 409)

    def test_editar_el_pedido_sin_mandar_servicios_conserva_los_que_tiene(self):
        pedido = self.pedido(self.crear_pedido(servicios=[{'servicio_id': self.torta.id, 'cantidad': 1}]))
        VGPedido.objects.filter(pk=pedido.pk).update(estado='pendiente')
        r = self.post(f'/api/pedidos/{pedido.id}/actualizar/', {
            'tipo_pedido': 'llevar', 'cliente_nombre': 'Cliente SV', 'items': [{'product_id': self.plato.id, 'cantidad': 3}],
        })
        self.assertEqual(r.status_code, 200, r.content)
        pedido.refresh_from_db()
        self.assertEqual((pedido.subtotal, pedido.cargo_servicios, pedido.total), (Decimal('30.00'), Decimal('15.00'), Decimal('45.00')))

    # ---- cobro, cuenta, nota, ticket y reportes
    def test_la_cuenta_la_nota_y_el_ticket_traen_los_servicios_y_la_factura_no_les_pone_iva(self):
        from sevens.impresion_lpd import _ticket_recibo
        pedido = self.pedido(self.crear_pedido(servicios=[{'servicio_id': self.torta.id, 'cantidad': 2}]))
        # cuenta del cliente: los servicios son lineas propias, sin IVA, y suma lo mismo que el pedido
        r = self.post('/api/prefacturas/', {'pedido_ids': [pedido.id]})
        self.assertEqual(r.status_code, 201, r.content)
        prefactura = r.json()['prefactura']
        lineas = {l['descripcion']: l for l in prefactura['lineas']}
        self.assertEqual((Decimal(lineas['Torta de cumpleaños']['cantidad']), Decimal(lineas['Torta de cumpleaños']['subtotal'])), (Decimal('2'), Decimal('30.00')))
        self.assertEqual(Decimal(lineas['Torta de cumpleaños']['porcentaje_iva']), Decimal('0'))
        self.assertEqual(Decimal(lineas['Torta de cumpleaños']['monto_iva']), Decimal('0'))
        self.assertEqual(Decimal(prefactura['total']), Decimal('50.00'))
        # nota de entrega: el cobro incluye los servicios y los lista
        r = self.post('/api/pedidos/cobro/', {
            'pedido_ids': [pedido.id], 'metodo_pago_id': self.efectivo.id, 'cliente_cedula': '98111222', 'cliente_nombre': 'Cliente SV',
        })
        self.assertEqual(r.status_code, 201, r.content)
        nota = r.json()['nota_entrega']
        self.assertEqual(Decimal(nota['total']), Decimal('50.00'))
        detalle = self.client.get(f'/api/notas-entrega/{nota["id"]}/').json()['nota_entrega']
        self.assertEqual((detalle['cargo_servicios'], [(s['nombre'], s['cantidad']) for s in detalle['servicios']]), ('30.00', [('Torta de cumpleaños', 2)]))
        # ticket: lista los servicios y los suma aparte del subtotal
        pedido.refresh_from_db()
        texto = _ticket_recibo([pedido], self.efectivo, 'REF', Decimal('50.00'), Decimal('100'), codigo='X').texto_plano()
        self.assertIn('SERVICIOS ADICIONALES', texto)
        self.assertIn('Subtotal: $20.00', texto)
        self.assertIn('Servicios: $30.00', texto)
        self.assertIn('TOTAL: $50.00', texto)

    def test_los_tickets_traen_los_bs_de_cada_producto_y_servicio(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from sevens.impresion_lpd import _ticket_documento_venta, _ticket_nota_cobro, _ticket_recibo
        pedido = self.pedido(self.crear_pedido(servicios=[{'servicio_id': self.torta.id, 'cantidad': 2}]))
        pedido.refresh_from_db()

        # nota de entrega (dolares + bolivares): cada renglon con su Bs debajo; el plato suma $20 y la torta $30
        texto = _ticket_recibo([pedido], None, None, Decimal('50.00'), Decimal('100'), codigo='X',
                               moneda='USD', total_ambas_monedas=True).texto_plano()
        self.assertIn('  $20.00', texto)
        self.assertIn('  Bs. 2.000,00', texto)
        self.assertIn('  $30.00', texto)
        self.assertIn('  Bs. 3.000,00', texto)
        # sin ambas monedas (recibo en una sola moneda) no se agregan Bs por linea
        sin = _ticket_recibo([pedido], self.efectivo, 'REF', Decimal('50.00'), Decimal('100'), codigo='X').texto_plano()
        self.assertNotIn('  Bs. 2.000,00', sin)

        # nota de cobro: lista lo que se cobra, cada producto en $ y en Bs, aunque el abono sea en dolares
        pedidos = MagicMock(**{'select_related.return_value.prefetch_related.return_value.all.return_value': [pedido]})
        nota = SimpleNamespace(codigo='00000012', total=Decimal('50.00'), cliente=None, tasa_cambio_referencia=Decimal('100'), pedidos=pedidos)
        pago = SimpleNamespace(
            id=1, numero_cobro=7, nota_entrega=nota, metodo_pago=SimpleNamespace(nombre='Zelle', moneda='USD'),
            tasa_cambio_referencia=Decimal('100'), monto=Decimal('50.00'), referencia=None, saldo_posterior=Decimal('0'),
            fecha_pago=timezone.now(), creado_por=None,
        )
        texto = _ticket_nota_cobro(pago).texto_plano()
        self.assertIn('DETALLE DE LA NOTA', texto)
        self.assertIn('  Bs. 2.000,00', texto)
        self.assertIn('  Bs. 3.000,00', texto)
        self.assertIn('MONTO COBRADO: $50.00', texto)

        # cuenta del cliente: el Bs va en su propia linea bajo el monto; los renglones de $0 no llevan Bs
        lineas = [
            SimpleNamespace(cantidad=Decimal('2'), descripcion='Pork Belly', subtotal=Decimal('10.00'), precio_unitario=Decimal('5.00')),
            SimpleNamespace(cantidad=Decimal('1'), descripcion='Guarnicion', subtotal=Decimal('0'), precio_unitario=Decimal('0')),
        ]
        ticket = _ticket_documento_venta('CUENTA', 'PF-1', None, lineas, Decimal('10'), Decimal('0'), Decimal('10'), 'USD',
                                         Decimal('100'), None, mostrar_iva=False, mostrar_ambas_monedas=True)
        texto = ticket.texto_plano()
        self.assertEqual(texto.count('  Bs. 1.000,00'), 1)
        self.assertNotIn('  Bs. 0,00', texto)

    def test_el_descuento_rebaja_el_total_con_los_servicios_y_el_estado_de_resultados_los_cuenta_como_entrada_neta(self):
        # pedido de 2 platos ($20) + torta ($15) = $35; descuento manual a $28 en el cobro (20 % menos)
        pedido = self.pedido(self.crear_pedido(servicios=[{'servicio_id': self.torta.id, 'cantidad': 1}]))
        r = self.post('/api/pedidos/cobro/', {
            'pedido_ids': [pedido.id], 'metodo_pago_id': self.efectivo.id, 'cliente_cedula': '98111222', 'cliente_nombre': 'Cliente SV',
            'monto_cobrar': '28.00', 'descuento_motivo': 'Cliente frecuente',
        })
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(Decimal(r.json()['nota_entrega']['total']), Decimal('28.00'))
        nota = VGNotaEntrega.objects.get(pk=r.json()['nota_entrega']['id'])
        VGNotaEntrega.objects.filter(pk=nota.pk).update(estado='pagada', saldo_pendiente=0)
        self.client.force_login(self.admin)
        hoy = timezone.localdate().isoformat()
        data = self.client.get(f'/api/admin/reportes/estado-resultados/?desde={hoy}&hasta={hoy}').json()
        self.assertEqual(Decimal(data['ventas_total']), Decimal('28.00'))
        servicios = data['servicios_adicionales']
        # la torta ($15) se reconoce con el mismo descuento de la nota (28/35 = 80 %): $12.00, sin costo
        self.assertEqual((servicios['total'], [(i['nombre'], i['cantidad'], i['total']) for i in servicios['items']]),
                         ('12.00', [('Torta de cumpleaños', 1, '12.00')]))


class CasheaMejorasPruebasTests(TestCase):
    """
    Mejoras salidas de la prueba con 5 agentes: orden de Cashea con largo comprobado,
    corrección de cobros con Cashea sin liquidar, y Cashea visible como «por cobrar»
    (no como dinero recibido) en el cuadre y en cuentas por cobrar.
    """

    def setUp(self):
        self.admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.cajera_role, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        self.admin = VGUsuario.objects.create_superuser(
            username='cashea_mej_admin', password='claveAdmin123', cedula='90000090',
            email='cashea_mej_admin@sevens.test', id_role=self.admin_role,
        )
        self.cajera = VGUsuario.objects.create_user(
            username='cashea_mej_cajera', password='claveCajera123', cedula='90000091',
            email='cashea_mej_cajera@sevens.test', id_role=self.cajera_role,
        )
        self.client.force_login(self.admin)
        self.efectivo, _ = VGMetodoPago.objects.get_or_create(
            nombre='Efectivo USD', defaults={'es_efectivo': True, 'moneda': 'USD'},
        )
        self.cashea = VGMetodoPago.objects.create(nombre='Cashea', moneda='USD', es_cashea=True)
        self.pagomovil = VGMetodoPago.objects.create(nombre='Pago movil mej', moneda='VES', cuenta_bancaria='Banesco')
        self.banesco = VGMetodoPago.objects.create(nombre='Banesco Bs mej', moneda='VES', cuenta_bancaria='Banesco')
        categoria = VGCategoriaProducto.objects.create(nombre='Cat cashea mej')
        self.producto = VGProducto.objects.create(
            nombre='Plato cashea mej', categoria=categoria, precio_venta='20.00', disponible=True,
        )
        _set_tasa_actual(250)

    def _post(self, url, cuerpo, cliente=None):
        return (cliente or self.client).post(url, data=json.dumps(cuerpo), content_type='application/json')

    def _nota(self, precio='20.00'):
        pedido = VGPedido.objects.create(
            usuario=self.admin, tipo_pedido='local', estado='entregado', subtotal='0', total='0',
        )
        VGDetallePedido.objects.create(
            pedido=pedido, producto=self.producto, cantidad=1, precio_unitario=precio, estado='entregado',
        )
        VGPedido.objects.filter(pk=pedido.pk).update(subtotal=precio, total=precio)
        r = self._post('/api/pedidos/cobro/', {
            'pedido_ids': [pedido.id], 'cliente_cedula': '12345678', 'cliente_nombre': 'Ana',
        })
        self.assertEqual(r.status_code, 201, r.content)
        return VGNotaEntrega.objects.order_by('-id').first()

    def _cobrar(self, nota, **cuerpo):
        return self._post(f'/api/notas-entrega/{nota.id}/abonos/', cuerpo)

    def _corregir(self, nota, cliente=None, **cuerpo):
        return self._post(f'/api/notas-entrega/{nota.id}/cashea/corregir/', cuerpo, cliente=cliente)

    def _cliente_cajera(self):
        from django.test import Client
        cliente = Client()
        cliente.force_login(self.cajera)
        return cliente

    # ------------------------------------------------------------ orden de Cashea
    def test_una_orden_con_otro_largo_pide_confirmacion(self):
        nota = self._nota('20.00')
        r = self._cobrar(nota, monto='4', metodo_pago_id=self.efectivo.id, cashea_orden='2096001')
        self.assertEqual(r.status_code, 409, r.content)
        self.assertTrue(r.json()['requiere_confirmacion_orden'])
        self.assertIn('7 dígitos', r.json()['message'])
        self.assertEqual(VGPago.objects.count(), 0)

        r = self._cobrar(
            nota, monto='4', metodo_pago_id=self.efectivo.id, cashea_orden='2096001', confirmar_orden_atipica=True,
        )
        self.assertEqual(r.status_code, 201, r.content)

    def test_el_largo_habitual_se_puede_cambiar_o_desactivar(self):
        from django.test import override_settings
        nota = self._nota('20.00')
        with override_settings(CASHEA_ORDEN_DIGITOS=0):
            r = self._cobrar(nota, monto='4', metodo_pago_id=self.efectivo.id, cashea_orden='12')
        self.assertEqual(r.status_code, 201, r.content)

    def test_los_metodos_de_pago_informan_el_largo_habitual(self):
        r = self.client.get('/api/metodos-pago/')
        self.assertEqual(r.json()['cashea_orden_digitos'], 9)

    # ------------------------------------------------------------ corregir un cobro
    def _nota_con_cashea(self, orden='209600101', inicial='8'):
        nota = self._nota('20.00')
        r = self._cobrar(nota, monto=inicial, metodo_pago_id=self.efectivo.id, cashea_orden=orden)
        self.assertEqual(r.status_code, 201, r.content)
        return nota

    def test_corregir_solo_la_orden_lo_puede_hacer_la_cajera(self):
        nota = self._nota_con_cashea('209600101')
        cajera = self._cliente_cajera()
        r = self._corregir(
            nota, cliente=cajera, cashea_orden='209600102', monto='8', metodo_pago_id=self.efectivo.id,
            motivo='Se tecleó mal',
        )
        self.assertEqual(r.status_code, 200, r.content)
        pago = VGPago.objects.get(nota_entrega=nota, metodo_pago=self.cashea)
        self.assertEqual(pago.referencia, '209600102')
        self.assertEqual(pago.estado, 'completado')
        self.assertIn('Orden corregida de 209600101 a 209600102', pago.nota_correccion)
        self.assertIn('Se tecleó mal', pago.nota_correccion)
        # Nada más cambió: mismos cobros y mismo saldo.
        self.assertEqual(VGPago.objects.filter(nota_entrega=nota, estado='completado').count(), 2)
        pagos = {p['id']: p for p in r.json()['nota_entrega']['pagos']}
        self.assertEqual(pagos[pago.id]['referencia'], '209600102')

    def test_corregir_sin_motivo_o_sin_cambios_se_rechaza(self):
        nota = self._nota_con_cashea('209600101')
        r = self._corregir(nota, cashea_orden='209600102', monto='8', metodo_pago_id=self.efectivo.id, motivo='')
        self.assertEqual(r.status_code, 400)
        r = self._corregir(nota, cashea_orden='209600101', monto='8', metodo_pago_id=self.efectivo.id, motivo='nada')
        self.assertEqual(r.status_code, 400)
        self.assertIn('nada que corregir', r.json()['message'])

    def test_la_orden_corregida_no_puede_ser_de_otro_cobro_ni_tener_otro_largo(self):
        otra = self._nota_con_cashea('209600103')
        nota = self._nota_con_cashea('209600101')
        r = self._corregir(nota, cashea_orden='209600103', monto='8', metodo_pago_id=self.efectivo.id, motivo='Motivo uno')
        self.assertEqual(r.status_code, 400)
        self.assertIn('Ya hay un cobro', r.json()['message'])
        r = self._corregir(nota, cashea_orden='2096', monto='8', metodo_pago_id=self.efectivo.id, motivo='Motivo dos')
        self.assertEqual(r.status_code, 409)
        self.assertTrue(r.json()['requiere_confirmacion_orden'])
        r = self._corregir(
            nota, cashea_orden='2096', monto='8', metodo_pago_id=self.efectivo.id, motivo='Motivo tres', confirmar_orden_atipica=True,
        )
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(VGPago.objects.get(nota_entrega=otra, metodo_pago=self.cashea).referencia, '209600103')

    def test_cambiar_la_inicial_solo_lo_puede_hacer_una_administradora(self):
        nota = self._nota_con_cashea('209600101', inicial='8')
        r = self._corregir(
            nota, cliente=self._cliente_cajera(), cashea_orden='209600101', monto='10',
            metodo_pago_id=self.efectivo.id, motivo='Era 10',
        )
        self.assertEqual(r.status_code, 403, r.content)
        self.assertEqual(VGPago.objects.filter(estado='anulado').count(), 0)

    def test_corregir_la_inicial_anula_los_cobros_viejos_y_registra_los_nuevos(self):
        from sevens.reportes import cashea_por_cobrar_total
        nota = self._nota_con_cashea('209600101', inicial='8')
        viejos = list(VGPago.objects.filter(nota_entrega=nota).order_by('id'))
        self.assertEqual(cashea_por_cobrar_total()['total_usd'], Decimal('12.00'))

        r = self._corregir(
            nota, cashea_orden='209600101', monto='10', metodo_pago_id=self.efectivo.id, motivo='La inicial era 10',
        )
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIn('Cobro corregido', r.json()['message'])

        for pago in viejos:
            pago.refresh_from_db()
            self.assertEqual(pago.estado, 'anulado')
            self.assertIn('La inicial era 10', pago.nota_correccion)
        vigentes = list(VGPago.objects.filter(nota_entrega=nota, estado='completado').order_by('id'))
        self.assertEqual([(p.metodo_pago_id, p.monto) for p in vigentes],
                         [(self.efectivo.id, Decimal('10')), (self.cashea.id, Decimal('10'))])
        self.assertEqual(vigentes[1].referencia, '209600101')
        self.assertIn('Reemplaza los cobros', vigentes[0].nota_correccion)
        # Números de cobro nuevos (no se reutilizan los anulados).
        self.assertTrue(all(v.numero_cobro > max(p.numero_cobro for p in viejos) for v in vigentes))

        nota.refresh_from_db()
        self.assertEqual((nota.estado, nota.saldo_pendiente), ('pagada', Decimal('0')))
        # Cashea debe ahora 10, no 12 ni 22: lo viejo no se cuenta.
        self.assertEqual(cashea_por_cobrar_total()['total_usd'], Decimal('10.00'))

    def test_corregir_con_inicial_en_bolivares_y_pasar_a_sin_inicial(self):
        nota = self._nota_con_cashea('209600101', inicial='8')
        # La inicial pasa a pagarse en Bs (1.000 Bs a 250 = $4).
        r = self._corregir(
            nota, cashea_orden='209600101', monto='1000', metodo_pago_id=self.pagomovil.id, referencia='PM-9',
            motivo='Pagó por pago móvil',
        )
        self.assertEqual(r.status_code, 200, r.content)
        vigentes = list(VGPago.objects.filter(nota_entrega=nota, estado='completado').order_by('id'))
        self.assertEqual([(p.metodo_pago_id, p.monto, p.referencia) for p in vigentes],
                         [(self.pagomovil.id, Decimal('4'), 'PM-9'), (self.cashea.id, Decimal('16'), '209600101')])
        # Y después se quita la inicial: todo va a Cashea.
        r = self._corregir(nota, cashea_orden='209600101', monto='', motivo='No dio inicial')
        self.assertEqual(r.status_code, 200, r.content)
        vigentes = list(VGPago.objects.filter(nota_entrega=nota, estado='completado'))
        self.assertEqual([(p.metodo_pago_id, p.monto) for p in vigentes], [(self.cashea.id, Decimal('20'))])

    def test_una_correccion_invalida_no_cambia_nada(self):
        nota = self._nota_con_cashea('209600101', inicial='8')
        antes = list(VGPago.objects.filter(nota_entrega=nota).values_list('id', 'estado', 'monto'))
        # La inicial cubriría toda la nota: no es válida con Cashea.
        r = self._corregir(nota, cashea_orden='209600101', monto='20', metodo_pago_id=self.efectivo.id, motivo='Prueba')
        self.assertEqual(r.status_code, 400, r.content)
        despues = list(VGPago.objects.filter(nota_entrega=nota).values_list('id', 'estado', 'monto'))
        self.assertEqual(antes, despues)
        nota.refresh_from_db()
        self.assertEqual((nota.estado, nota.saldo_pendiente), ('pagada', Decimal('0')))

    def test_un_cobro_ya_liquidado_no_se_corrige(self):
        from sevens.models import VGLiquidacionCashea
        nota = self._nota_con_cashea('209600101', inicial='8')
        hoy = timezone.localdate()
        r = self._post('/api/admin/cashea/liquidaciones/', {
            'periodo_desde': hoy.isoformat(), 'periodo_hasta': hoy.isoformat(), 'fecha_deposito': hoy.isoformat(),
            'cuenta_destino_id': self.banesco.id, 'deposito_bs': '2760.00',
            'monto_financiado_reporte': '12.00', 'total_pagar_usd': '11.04',
        })
        self.assertEqual(r.status_code, 201, r.content)
        r = self._corregir(nota, cashea_orden='209600109', monto='8', metodo_pago_id=self.efectivo.id, motivo='Tarde')
        self.assertEqual(r.status_code, 409, r.content)
        self.assertIn('anula esa liquidación', r.json()['message'])
        self.assertEqual(VGLiquidacionCashea.objects.count(), 1)

    def test_una_nota_sin_cashea_no_se_corrige(self):
        nota = self._nota('20.00')
        r = self._corregir(nota, cashea_orden='209600101', monto='8', metodo_pago_id=self.efectivo.id, motivo='Sin cashea')
        self.assertEqual(r.status_code, 404)

    # ------------------------------------------------------------ Cashea es «por cobrar»
    def test_el_cuadre_separa_lo_que_financia_cashea_del_dinero_recibido(self):
        nota = self._nota_con_cashea('209600101', inicial='8')
        hoy = timezone.localdate().isoformat()
        data = self.client.get(f'/api/admin/reportes/cuadre-caja/?fecha={hoy}').json()
        desglose = data['desglose_caja']
        self.assertEqual(desglose['cashea']['total_usd'], '12.000000')
        # Los $8 en efectivo no incluyen lo de Cashea, y «digital» queda en cero.
        self.assertEqual(desglose['usd_fisico']['total_usd'], '8.000000')
        self.assertEqual(desglose['usd_digital']['total_usd'], '0')
        self.assertEqual(data['cashea_por_cobrar'], {'total_usd': '12.00', 'cantidad': 1})
        por_metodo = {m['nombre']: m for m in data['totales_por_metodo']}
        self.assertTrue(por_metodo['Cashea']['es_cashea'])
        self.assertFalse(por_metodo['Efectivo USD']['es_cashea'])
        # El total general sigue siendo lo vendido (8 + 12).
        self.assertEqual(Decimal(data['total_general']), Decimal('20'))

        rango = self.client.get(f'/api/admin/reportes/cuadre-caja-rango/?desde={hoy}&hasta={hoy}').json()
        self.assertEqual(rango['desglose_caja']['cashea']['total_usd'], '12.000000')
        self.assertEqual(rango['desglose_caja']['usd_digital']['total_usd'], '0')
        self.assertEqual(rango['cashea_por_cobrar']['total_usd'], '12.00')

    def test_cuentas_por_cobrar_muestra_lo_que_debe_cashea(self):
        self._nota_con_cashea('209600101', inicial='8')
        data = self.client.get('/api/cuentas-por-cobrar/').json()
        self.assertEqual(data['ordenes_cobro'], [])
        self.assertEqual(data['cashea_por_cobrar'], {'total_usd': '12.00', 'cantidad': 1})
        # La cajera también lo ve en su pantalla de cobro.
        data = self._cliente_cajera().get('/api/cuentas-por-cobrar/').json()
        self.assertEqual(data['cashea_por_cobrar']['total_usd'], '12.00')

        hoy = timezone.localdate().isoformat()
        data = self.client.get(f'/api/admin/reportes/cuentas-por-cobrar/?desde={hoy}&hasta={hoy}').json()
        self.assertEqual(data['notas'], [])
        self.assertEqual(data['cashea_por_cobrar'], {'total_usd': '12.00', 'cantidad': 1})


class DisponibilidadDolaresATasaActualTests(TestCase):
    """Cuentas en Bs: los dolares son los Bs reales entre la tasa de hoy, no la suma historica de dolares."""

    def setUp(self):
        _set_tasa_actual('100.0000')
        self.hoy = timezone.localdate()
        self.bs = VGMetodoPago.objects.create(nombre='Transf Tasa', moneda='VES', cuenta_bancaria='Banco Tasa')
        self.usd = VGMetodoPago.objects.create(nombre='Zelle Tasa', moneda='USD', cuenta_bancaria='Banco Zelle')
        cat = VGCategoriaGasto.objects.get_or_create(nombre='Servicios')[0]
        # gasto de $100 pagado en Bs a tasa 80 = Bs 8.000 que salieron; hoy la tasa es 100
        gasto = VGGasto.objects.create(
            categoria=cat, descripcion='Luz', monto=Decimal('100'), saldo_pendiente=0,
            estado_pago='pagado', fecha_gasto=self.hoy, tasa_cambio_referencia=Decimal('80'),
        )
        for metodo in (self.bs, self.usd):
            VGAbonoGasto.objects.create(
                gasto=gasto, monto=Decimal('100'), metodo_pago=metodo,
                tasa_cambio_referencia=Decimal('80') if metodo.moneda == 'VES' else None,
            )

    def banco(self, nombre):
        from sevens.reportes import disponibilidad_por_cuenta
        _cuentas, bancos = disponibilidad_por_cuenta(self.hoy)
        return next(b for b in bancos if b['nombre'] == nombre)

    def test_cuenta_en_bs_convierte_los_bs_reales_con_la_tasa_de_hoy(self):
        banco = self.banco('Banco Tasa')
        self.assertEqual(banco['saldo_disponible_bs'], Decimal('-8000'))
        self.assertEqual(banco['saldo_disponible'], Decimal('-100.000000'))      # historico, sin tocar
        self.assertEqual(banco['saldo_usd_tasa_actual'], Decimal('-80'))          # -8000 Bs / 100
        self.assertEqual(banco['diferencia_cambiaria_usd'], Decimal('20'))

    def test_cuenta_en_usd_no_cambia(self):
        banco = self.banco('Banco Zelle')
        self.assertEqual(banco['saldo_usd_tasa_actual'], banco['saldo_disponible'])
        self.assertEqual(banco['diferencia_cambiaria_usd'], Decimal('0'))

    def test_reporte_expone_los_dolares_a_tasa_actual_y_el_total(self):
        admin_rol, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        admin = VGUsuario.objects.create_superuser(
            username='disp_admin', password='claveDisp123', cedula='96000002', email='disp@sevens.test', id_role=admin_rol,
        )
        self.client.force_login(admin)
        data = self.client.get(f'/api/admin/reportes/disponibilidad-cuentas/?fecha={self.hoy.isoformat()}').json()
        banco = next(b for b in data['bancos'] if b['nombre'] == 'Banco Tasa')
        self.assertEqual(Decimal(banco['saldo_usd_tasa_actual']), Decimal('-80'))
        self.assertEqual(banco['saldo_disponible_bs'], '-8000.00')
        self.assertEqual(Decimal(data['total_disponible']), Decimal('-180'))       # -80 (Bs) + -100 (USD)


class AnularCompraTests(TestCase):
    """Anular una factura de compra: el stock vuelve a como estaba, con motivo, advertencias y auditoria."""

    def setUp(self):
        rol, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.admin = VGUsuario.objects.create_superuser(
            username='anu_admin', password='claveAnu123', cedula='96000010', email='anu@test.test', id_role=rol,
        )
        self.client.force_login(self.admin)
        _set_tasa_actual('100.0000')
        self.hoy = timezone.localdate()
        self.metodo = VGMetodoPago.objects.create(nombre='Transf Anu', moneda='VES', cuenta_bancaria='Banco Anu')
        # Carbon: tenia 2 kg (2000 g); una factura vieja trae otros 2 kg a $0.002/g y la que se anula trae 10 kg a $0.003/g.
        self.carbon = VGIngrediente.objects.create(
            nombre='Carbon', unidad_medida='g', stock_actual=Decimal('2000'), costo_unitario=Decimal('0.002'),
        )
        self.compra_vieja = self.cargar('Proveedor viejo', 2000, '0.002', total='4')
        self.compra = self.cargar('Proveedor Carbon', 10000, '0.003', total='30')

    def cargar(self, proveedor, cantidad, costo, total):
        """Una factura como la deja admin_compra_borrador_confirmar_view: suma stock, fija costo y mueve el inventario."""
        from sevens.models import VGDetalleCompra, VGMovimientoInventario
        compra = VGCompra.objects.create(
            proveedor_nombre=proveedor, estado='recibido', total=Decimal(total), saldo_pendiente=Decimal(total),
            tasa_cambio_referencia=Decimal('100'), creado_por=self.admin,
        )
        self.carbon.refresh_from_db()
        VGDetalleCompra.objects.create(compra=compra, ingrediente=self.carbon, cantidad=Decimal(cantidad), costo_unitario=Decimal(costo))
        self.carbon.stock_actual += Decimal(cantidad)
        self.carbon.costo_unitario = Decimal(costo)
        self.carbon.save()
        VGMovimientoInventario.objects.create(
            ingrediente=self.carbon, tipo_movimiento='entrada', cantidad=Decimal(cantidad), compra=compra, creado_por=self.admin,
        )
        return compra

    def url(self, compra=None):
        return f'/api/admin/compras/{(compra or self.compra).id}/anular/'

    def post(self, cuerpo, compra=None):
        return self.client.post(self.url(compra), data=json.dumps(cuerpo), content_type='application/json')

    def anular(self, compra=None, motivo='Se cargo la factura equivocada'):
        previa = self.client.get(self.url(compra)).json()
        return self.post({'motivo': motivo, 'aceptadas': [a['codigo'] for a in previa['advertencias']]}, compra)

    def test_anular_devuelve_el_stock_a_como_estaba(self):
        from sevens.models import VGAnulacionCompra, VGMovimientoInventario
        self.carbon.refresh_from_db()
        self.assertEqual(self.carbon.stock_actual, Decimal('14000'))    # 2000 + 2000 (vieja) + 10000

        previa = self.client.get(self.url()).json()
        self.assertEqual(previa['stock'][0]['stock_antes'], '14000.00')
        self.assertEqual(previa['stock'][0]['stock_despues'], '4000.00')
        codigos = [a['codigo'] for a in previa['advertencias']]
        self.assertIn('revierte_stock', codigos)
        self.assertIn('deuda_cancelada', codigos)
        self.assertNotIn('restaura_costo', codigos)      # el costo no se toca
        self.carbon.refresh_from_db()
        self.assertEqual(self.carbon.stock_actual, Decimal('14000'))    # la vista previa no toca nada

        r = self.anular()
        self.assertEqual(r.status_code, 200, r.content)
        self.carbon.refresh_from_db()
        self.assertEqual(self.carbon.stock_actual, Decimal('4000'))
        self.assertEqual(self.carbon.costo_unitario, Decimal('0.003000'))   # el costo no se toca
        self.compra.refresh_from_db()
        self.assertEqual(self.compra.estado, 'cancelado')
        mov = VGMovimientoInventario.objects.get(compra=self.compra, tipo_movimiento='salida')
        self.assertEqual((mov.cantidad, mov.ingrediente_id), (Decimal('10000'), self.carbon.id))
        registro = VGAnulacionCompra.objects.get(compra=self.compra)
        self.assertEqual(registro.motivo, 'Se cargo la factura equivocada')
        self.assertEqual(registro.stock_revertido[0]['stock_despues'], '4000.00')
        self.assertEqual(registro.creado_por_id, self.admin.id)
        self.assertEqual(r.json()['compra']['anulacion']['motivo'], 'Se cargo la factura equivocada')

    def test_sin_motivo_o_sin_aceptar_las_advertencias_no_cambia_nada(self):
        self.assertEqual(self.post({'motivo': 'corto', 'aceptadas': ['revierte_stock']}).status_code, 400)
        r = self.post({'motivo': 'Se cargo la factura equivocada'})
        self.assertEqual(r.status_code, 409)
        self.assertTrue(r.json()['requiere_confirmacion'])
        self.carbon.refresh_from_db()
        self.compra.refresh_from_db()
        self.assertEqual((self.carbon.stock_actual, self.compra.estado), (Decimal('14000'), 'recibido'))

    def test_si_ya_se_consumio_queda_negativo_y_lo_advierte(self):
        self.carbon.stock_actual = Decimal('3000')       # se consumieron 11 kg desde la carga
        self.carbon.save()
        previa = self.client.get(self.url()).json()
        self.assertIn('stock_negativo', [a['codigo'] for a in previa['advertencias']])
        self.assertEqual(self.post({'motivo': 'Se cargo la factura equivocada', 'aceptadas': ['revierte_stock']}).status_code, 409)
        self.assertEqual(self.anular().status_code, 200)
        self.carbon.refresh_from_db()
        self.assertEqual(self.carbon.stock_actual, Decimal('-7000'))

    def test_una_factura_ya_anulada_no_se_anula_dos_veces_ni_admite_abonos(self):
        self.assertEqual(self.anular().status_code, 200)
        self.assertEqual(self.client.get(self.url()).json()['bloqueos'][0]['codigo'], 'ya_anulada')
        self.assertEqual(self.post({'motivo': 'Se cargo la factura equivocada', 'aceptadas': []}).status_code, 409)
        self.carbon.refresh_from_db()
        self.assertEqual(self.carbon.stock_actual, Decimal('4000'))     # no se resta dos veces
        r = self.client.post(
            f'/api/admin/compras/{self.compra.id}/abonos/', data=json.dumps({'monto': '5', 'metodo_pago_id': self.metodo.id}),
            content_type='application/json',
        )
        self.assertEqual(r.status_code, 409)

    def test_los_pagos_ya_hechos_vuelven_al_banco_y_la_factura_sale_de_cuentas_por_pagar(self):
        from sevens.models import VGAbonoCompra
        from sevens.reportes import disponibilidad_por_cuenta

        def saldo_bs():
            _cuentas, bancos = disponibilidad_por_cuenta(self.hoy)
            return next(b for b in bancos if b['nombre'] == 'Banco Anu')['saldo_disponible_bs']

        VGAbonoCompra.objects.create(
            compra=self.compra, monto=Decimal('10'), metodo_pago=self.metodo, tasa_cambio_referencia=Decimal('100'),
        )
        self.assertEqual(saldo_bs(), Decimal('-1000'))
        ids = [c['id'] for c in self.client.get('/api/cuentas-por-pagar/').json()['compras'] if c['tipo'] == 'compra']
        self.assertIn(self.compra.id, ids)

        previa = self.client.get(self.url()).json()
        self.assertIn('devuelve_al_banco', [a['codigo'] for a in previa['advertencias']])
        self.assertEqual(previa['efecto_cuentas'][0]['cuenta'], 'Banco Anu')
        self.assertEqual(self.anular().status_code, 200)

        self.assertEqual(saldo_bs(), Decimal('0'))     # el dinero vuelve
        ids = [c['id'] for c in self.client.get('/api/cuentas-por-pagar/').json()['compras'] if c['tipo'] == 'compra']
        self.assertNotIn(self.compra.id, ids)
        self.assertIn(self.compra_vieja.id, ids)


class LoteActualizaCostoIngredienteTests(TestCase):
    """Cargar un lote manual cambia el costo que ven los reportes y las recetas, no solo el costo guardado."""

    def setUp(self):
        rol, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.admin = VGUsuario.objects.create_superuser(
            username='lote_admin', password='claveLote123', cedula='96000030', email='lote@test.test', id_role=rol,
        )
        self.client.force_login(self.admin)
        _set_tasa_actual('100.0000')

    def post(self, url, cuerpo):
        return self.client.post(url, data=json.dumps(cuerpo), content_type='application/json')

    def cargar_lote(self, lineas, total='100'):
        for linea in lineas:
            r = self.post('/api/admin/compras/borrador/agregar/', linea)
            self.assertEqual(r.status_code, 201, r.content)
        r = self.post('/api/admin/compras/borrador/confirmar/', {'proveedor_nombre': 'Proveedor lote', 'total_a_pagar': total})
        self.assertEqual(r.status_code, 201, r.content)

    def costo_en_reportes(self, ingrediente):
        from sevens.api_views import _costo_unitario_efectivo
        ingrediente.refresh_from_db()
        return _costo_unitario_efectivo(ingrediente.costo_unitario, ingrediente.precio_compra, ingrediente.peso_real)

    def test_con_envase_y_peso_real_el_costo_de_los_reportes_sigue_a_la_compra(self):
        # envase de 1000 g que rinde 850 g utiles, comprado antes a $10 el envase
        carne = VGIngrediente.objects.create(
            nombre='Carne lote', unidad_medida='g', stock_actual=Decimal('0'), costo_unitario=Decimal('0.011765'),
            contenido_envase=Decimal('1000'), peso_real=Decimal('850'), precio_compra=Decimal('10'),
        )
        self.assertEqual(self.costo_en_reportes(carne), Decimal('0.011765'))

        # ahora 5000 g por $60: 4250 g utiles -> $0.014118 el gramo util
        self.cargar_lote([{'ingrediente_id': carne.id, 'cantidad': '5000', 'precio_total': '60'}])
        carne.refresh_from_db()
        self.assertEqual(carne.costo_unitario, Decimal('0.014118'))
        self.assertEqual(carne.precio_compra, Decimal('12.00'))        # $12 por cada envase de 1000 g
        self.assertEqual(carne.stock_actual, Decimal('5000'))
        # los reportes y recetas usan precio_compra / peso_real: ya NO siguen en el costo viejo
        self.assertEqual(self.costo_en_reportes(carne), Decimal('0.014118'))

    def test_un_ingrediente_por_unidad_no_se_ajusta_por_el_contenido_del_envase(self):
        # La Polar Light: se mide por unidad (lata), con el envase cargado como 355 ml y peso real 1.
        lata = VGIngrediente.objects.create(
            nombre='Polar lata lote', unidad_medida='unidad', stock_actual=Decimal('41'), costo_unitario=Decimal('1'),
            contenido_envase=Decimal('355'), peso_real=Decimal('1'), precio_compra=Decimal('1'),
        )
        self.cargar_lote([{'ingrediente_id': lata.id, 'cantidad': '20', 'precio_total': '25'}], total='25')
        lata.refresh_from_db()
        self.assertEqual(lata.costo_unitario, Decimal('1.250000'))       # 25 / 20 latas, no 443.75
        self.assertEqual(lata.precio_compra, Decimal('1.25'))
        self.assertEqual(self.costo_en_reportes(lata), Decimal('1.250000'))
        self.assertEqual(lata.stock_actual, Decimal('61'))

    def test_un_ingrediente_nuevo_sin_peso_real_usa_precio_entre_cantidad(self):
        self.cargar_lote([{'nombre': 'Aji nuevo lote', 'unidad': 'g', 'cantidad': '2000', 'precio_total': '10'}])
        aji = VGIngrediente.objects.get(nombre='Aji nuevo lote')
        self.assertEqual(aji.costo_unitario, Decimal('0.005000'))
        self.assertIsNone(aji.precio_compra)            # no se inventan envase ni peso que nadie cargo
        self.assertEqual(self.costo_en_reportes(aji), Decimal('0.005000'))

    def test_el_mismo_ingrediente_en_dos_lineas_suma_las_dos_y_deja_el_costo_de_la_ultima(self):
        sal = VGIngrediente.objects.create(nombre='Sal lote', unidad_medida='g', stock_actual=Decimal('100'), costo_unitario=Decimal('0.001'))
        self.cargar_lote([
            {'ingrediente_id': sal.id, 'cantidad': '1000', 'precio_total': '2'},
            {'ingrediente_id': sal.id, 'cantidad': '500', 'precio_total': '3'},
        ])
        sal.refresh_from_db()
        self.assertEqual(sal.stock_actual, Decimal('1600'))             # 100 + 1000 + 500
        self.assertEqual(sal.costo_unitario, Decimal('0.006000'))       # la ultima linea: 3 / 500


class AlertasCostosIngredientesTests(TestCase):
    """Cada cambio de costo de un ingrediente queda en el historial y, si pasa el umbral, genera una alerta."""

    def setUp(self):
        from sevens.models import VGConfiguracionCosteo
        rol, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        VGRol.objects.get_or_create(nombre_role='Cajera')
        self.admin = VGUsuario.objects.create_superuser(
            username='alc_admin', password='claveAlc123', cedula='96000040', email='alc@test.test', id_role=rol,
        )
        self.client.force_login(self.admin)
        _set_tasa_actual('100.0000')
        config = VGConfiguracionCosteo.obtener_config()
        config.alerta_variacion_costo_pct = Decimal('30')
        config.save()
        self.pollo = VGIngrediente.objects.create(
            nombre='Pollo alerta', unidad_medida='g', stock_actual=Decimal('1000'), costo_unitario=Decimal('0.004'),
        )
        categoria = VGCategoriaProducto.objects.create(nombre='Platos alerta')
        self.plato = VGProducto.objects.create(nombre='Churrasco alerta', categoria=categoria, precio_venta=Decimal('13'))
        VGRecetaProducto.objects.create(producto=self.plato, ingrediente=self.pollo, cantidad_requerida=Decimal('300'))

    def post(self, url, cuerpo):
        return self.client.post(url, data=json.dumps(cuerpo), content_type='application/json')

    def historial(self, ingrediente=None):
        from sevens.models import VGHistorialCostoIngrediente
        return list(VGHistorialCostoIngrediente.objects.filter(ingrediente=ingrediente or self.pollo).order_by('id'))

    def editar_costo(self, costo):
        r = self.post('/api/admin/catalogo/', {
            'tipo': 'actualizar_ingrediente', 'id': self.pollo.id, 'nombre': self.pollo.nombre, 'unidad': 'g', 'costo_unitario': costo,
        })
        self.assertEqual(r.status_code, 200, r.content)

    def test_un_ingrediente_nuevo_deja_su_primer_costo_sin_alerta(self):
        filas = self.historial()
        self.assertEqual(len(filas), 1)
        self.assertEqual((filas[0].costo_anterior, filas[0].costo_nuevo, filas[0].es_alerta), (Decimal('0'), Decimal('0.004000'), False))
        self.assertIsNone(filas[0].variacion_pct)
        # un ingrediente creado sin costo no deja nada
        vacio = VGIngrediente.objects.create(nombre='Agua alerta', unidad_medida='ml', costo_unitario=Decimal('0'))
        self.assertEqual(self.historial(vacio), [])

    def test_un_cambio_grande_por_edicion_es_alerta_y_uno_chico_solo_historial(self):
        self.editar_costo('0.005')                    # +25 %: bajo el umbral de 30
        self.editar_costo('0.0125')                   # +150 %
        _inicial, chico, grande = self.historial()
        self.assertEqual((chico.variacion_pct, chico.es_alerta, chico.origen), (Decimal('25.00'), False, 'Edición del ingrediente'))
        self.assertEqual((grande.variacion_pct, grande.es_alerta, grande.revisada), (Decimal('150.00'), True, False))
        self.assertEqual(grande.creado_por_id, self.admin.id)
        self.assertEqual(grande.costo_anterior, Decimal('0.005000'))

    def test_una_baja_fuerte_tambien_es_alerta_y_el_mismo_costo_no_deja_fila(self):
        self.editar_costo('0.004')                    # igual: no hay cambio
        self.assertEqual(len(self.historial()), 1)
        self.editar_costo('0.001')                    # -75 %
        self.assertEqual((self.historial()[-1].variacion_pct, self.historial()[-1].es_alerta), (Decimal('-75.00'), True))

    def test_guardar_solo_el_stock_no_registra_ni_consulta_el_costo(self):
        self.pollo.stock_actual = Decimal('500')
        with self.assertNumQueries(1):
            self.pollo.save(update_fields=['stock_actual'])
        self.assertEqual(len(self.historial()), 1)

    def test_el_lote_manual_queda_con_su_origen_y_su_compra(self):
        r = self.post('/api/admin/compras/borrador/agregar/', {'ingrediente_id': self.pollo.id, 'cantidad': '1000', 'precio_total': '40'})
        self.assertEqual(r.status_code, 201, r.content)
        r = self.post('/api/admin/compras/borrador/confirmar/', {'proveedor_nombre': 'Proveedor alerta', 'total_a_pagar': '40'})
        self.assertEqual(r.status_code, 201, r.content)
        fila = self.historial()[-1]
        self.assertEqual((fila.origen, fila.costo_nuevo, fila.es_alerta), ('Carga de lote manual', Decimal('0.040000'), True))     # x10
        self.assertEqual(fila.compra_id, r.json()['compra']['id'])

    def test_el_borrador_avisa_antes_de_confirmar(self):
        r = self.post('/api/admin/compras/borrador/agregar/', {'ingrediente_id': self.pollo.id, 'cantidad': '1000', 'precio_total': '40'})
        linea = r.json()['borrador']['detalles'][0]
        self.assertEqual((linea['costo_actual'], linea['costo_final'], linea['variacion_pct'], linea['alerta_variacion']),
                         ('0.004000', '0.040000', '900.00', True))
        r = self.post('/api/admin/compras/borrador/agregar/', {'ingrediente_id': self.pollo.id, 'cantidad': '1000', 'precio_total': '4.2'})
        self.assertFalse(r.json()['borrador']['detalles'][1]['alerta_variacion'])             # +5 %

    def test_la_lista_de_alertas_trae_las_recetas_afectadas_y_se_puede_revisar(self):
        from sevens.models import VGPreparacion, VGRecetaPreparacion
        # un plato que usa el pollo a traves de una subreceta tambien se ve afectado
        sub = VGPreparacion.objects.create(nombre='Marinado alerta', rendimiento_cantidad='1000', rendimiento_unidad='g')
        VGRecetaPreparacion.objects.create(preparacion=sub, ingrediente=self.pollo, cantidad_requerida='500')
        indirecto = VGProducto.objects.create(
            nombre='Plato con marinado alerta', categoria=self.plato.categoria, precio_venta=Decimal('9'), subreceta_vinculada=sub,
        )
        self.editar_costo('0.04')                     # x10
        datos = self.client.get('/api/admin/alertas-costos/').json()
        self.assertEqual((datos['ok'], datos['umbral_pct'], datos['pendientes'], len(datos['items'])), (True, '30.00', 1, 1))
        alerta = datos['items'][0]
        self.assertEqual((alerta['ingrediente']['nombre'], alerta['costo_anterior'], alerta['costo_nuevo']), ('Pollo alerta', '0.004000', '0.040000'))
        recetas = {r['nombre']: (r['costo_antes'], r['costo_despues']) for r in alerta['recetas_afectadas']}
        self.assertEqual(recetas['Churrasco alerta'], ('1.20', '12.00'))                      # 300 g
        self.assertIn('Plato con marinado alerta', recetas)                                    # por la subreceta
        self.assertNotIn('Recetas', [r['nombre'] for r in alerta['recetas_afectadas']])

        r = self.post(f'/api/admin/alertas-costos/{alerta["id"]}/revisar/', {'nota': 'Era un error, ya lo corregi'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()['pendientes'], r.json()['alerta']['revisada'], r.json()['alerta']['nota_revision']), (0, True, 'Era un error, ya lo corregi'))
        self.assertEqual(self.post(f'/api/admin/alertas-costos/{alerta["id"]}/revisar/', {}).status_code, 409)
        self.assertEqual(self.client.get('/api/admin/alertas-costos/').json()['items'], [])
        self.assertEqual(len(self.client.get('/api/admin/alertas-costos/?estado=revisadas').json()['items']), 1)
        historial = self.client.get(f'/api/admin/alertas-costos/?vista=historial&ingrediente_id={self.pollo.id}').json()['items']
        self.assertEqual(len(historial), 2)                                                    # alta + el cambio

    def test_solo_un_administrador_ve_las_alertas(self):
        cajera_rol, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        cajera = VGUsuario.objects.create_user(username='alc_cajera', password='claveCaj123', cedula='96000041', email='alcc@test.test', id_role=cajera_rol)
        self.client.force_login(cajera)
        self.assertEqual(self.client.get('/api/admin/alertas-costos/').status_code, 401)

    def test_el_umbral_se_configura(self):
        self.assertEqual(self.client.get('/api/admin/configuracion-costeo/').json()['alerta_variacion_costo_pct'], '30.00')
        r = self.post('/api/admin/configuracion-costeo/', {'rendimiento_receta_pct': '0', 'margen_ganancia_defecto_pct': '50', 'alerta_variacion_costo_pct': '10'})
        self.assertEqual(r.status_code, 200, r.content)
        self.editar_costo('0.0045')                   # +12.5 %: ahora si pasa el umbral de 10
        self.assertTrue(self.historial()[-1].es_alerta)
        self.assertEqual(self.post('/api/admin/configuracion-costeo/', {'rendimiento_receta_pct': '0', 'margen_ganancia_defecto_pct': '50', 'alerta_variacion_costo_pct': '-5'}).status_code, 400)


class FechasRealesTests(TestCase):
    """
    Fecha real elegida al registrar un gasto, una compra o un abono (fechas_registro.py) y su correccion con
    auditoria (correcciones_fecha_views.py): el momento exacto del registro no cambia, pero la caja, el banco y
    la conciliacion cuentan la fecha elegida.
    """

    def setUp(self):
        from sevens.models import VGCategoriaGasto
        rol, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        cajera_rol, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        self.admin = VGUsuario.objects.create_superuser(
            username='fr_admin', password='claveFr123', cedula='96000050', email='fr@test.test', id_role=rol,
        )
        self.cajera = VGUsuario.objects.create_user(
            username='fr_cajera', password='claveFr123', cedula='96000051', email='frc@test.test', id_role=cajera_rol,
        )
        self.client.force_login(self.admin)
        _set_tasa_actual('100.0000')
        self.hoy = timezone.localdate()
        self.ayer = self.hoy - timedelta(days=1)
        self.anteayer = self.hoy - timedelta(days=2)
        self.efectivo = VGMetodoPago.objects.create(nombre='Efectivo FR', moneda='USD', es_efectivo=True)
        self.banco = VGMetodoPago.objects.create(nombre='Pago movil FR', moneda='VES', cuenta_bancaria='Banco FR')
        self.categoria = VGCategoriaGasto.objects.create(nombre='Servicios FR')

    def post(self, url, cuerpo):
        return self.client.post(url, data=json.dumps(cuerpo), content_type='application/json')

    def crear_gasto(self, fecha=None, pagado=True, metodo=None, monto='40', **extra):
        cuerpo = {
            'categoria_id': self.categoria.id, 'descripcion': 'Luz FR', 'monto': monto,
            'pagado_de_una_vez': pagado, **extra,
        }
        if fecha is not None:
            cuerpo['fecha_gasto'] = fecha.isoformat()
        if pagado:
            cuerpo['metodo_pago_id'] = (metodo or self.efectivo).id
        return self.post('/api/admin/gastos/', cuerpo)

    def crear_compra(self, total='100'):
        compra = VGCompra.objects.create(
            proveedor_nombre='Proveedor FR', estado='recibido', total=Decimal(total), saldo_pendiente=Decimal(total),
            tasa_cambio_referencia=Decimal('100.0000'), fecha_factura=self.ayer,
        )
        return compra

    def test_un_gasto_pagado_cargado_hoy_con_fecha_de_ayer_cuenta_en_la_caja_de_ayer(self):
        from sevens.reportes import gastos_efectivo_dia
        r = self.crear_gasto(fecha=self.ayer)
        self.assertEqual(r.status_code, 201, r.content)
        abono = VGAbonoGasto.objects.get()
        self.assertEqual(abono.fecha_abono, self.ayer)
        # el momento exacto del registro sigue siendo ahora
        self.assertEqual(timezone.localtime(abono.fecha_pago).date(), self.hoy)
        self.assertEqual(r.json()['gasto']['abonos'][0]['fecha_abono'], self.ayer.isoformat())
        self.assertEqual(gastos_efectivo_dia(self.ayer), Decimal('40'))
        self.assertEqual(gastos_efectivo_dia(self.hoy), Decimal('0'))

    def test_sin_fecha_el_gasto_y_su_pago_son_de_hoy(self):
        r = self.crear_gasto()
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(VGGasto.objects.get().fecha_gasto, self.hoy)
        self.assertEqual(VGAbonoGasto.objects.get().fecha_abono, self.hoy)

    def test_una_fecha_futura_o_invalida_se_rechaza(self):
        manana = self.hoy + timedelta(days=1)
        self.assertEqual(self.crear_gasto(fecha=manana).status_code, 400)
        self.assertEqual(self.crear_gasto(fecha_gasto='no-es-fecha').status_code, 400)
        self.assertFalse(VGGasto.objects.exists())

    def test_abono_posterior_de_un_gasto_pendiente_lleva_su_propia_fecha(self):
        self.crear_gasto(fecha=self.anteayer, pagado=False)
        gasto = VGGasto.objects.get()
        url = f'/api/admin/gastos/{gasto.id}/abonos/'
        r = self.post(url, {'monto': '10', 'metodo_pago_id': self.efectivo.id, 'fecha_abono': self.ayer.isoformat()})
        self.assertEqual(r.status_code, 201, r.content)
        r = self.post(url, {'monto': '5', 'metodo_pago_id': self.efectivo.id})  # sin fecha: hoy
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(sorted(a.fecha_abono for a in gasto.abonos.all()), [self.ayer, self.hoy])
        manana = (self.hoy + timedelta(days=1)).isoformat()
        r = self.post(url, {'monto': '5', 'metodo_pago_id': self.efectivo.id, 'fecha_abono': manana})
        self.assertEqual(r.status_code, 400)

    def test_pagar_en_efectivo_en_un_dia_con_la_caja_cerrada_pide_confirmacion(self):
        from sevens.models import VGCierreCaja
        VGCierreCaja.objects.create(fecha=self.ayer)
        r = self.crear_gasto(fecha=self.ayer)
        self.assertEqual(r.status_code, 409, r.content)
        self.assertTrue(r.json()['requiere_confirmacion'])
        codigos = [a['codigo'] for a in r.json()['advertencias']]
        self.assertEqual(codigos, [f'caja_cerrada_{self.ayer.isoformat()}'])
        self.assertFalse(VGGasto.objects.exists())
        r = self.crear_gasto(fecha=self.ayer, aceptadas=codigos)
        self.assertEqual(r.status_code, 201, r.content)

    def test_pagar_a_una_cuenta_con_conciliacion_cerrada_pide_confirmacion(self):
        from sevens.models import VGCierreConciliacion
        VGCierreConciliacion.objects.create(cuenta_bancaria='Banco FR', fecha=self.ayer, estado='vigente')
        r = self.crear_gasto(fecha=self.ayer, metodo=self.banco)
        self.assertEqual(r.status_code, 409, r.content)
        self.assertEqual([a['codigo'] for a in r.json()['advertencias']], [f'conciliacion_cerrada_{self.ayer.isoformat()}'])

    def test_abono_de_compra_con_fecha_elegida(self):
        compra = self.crear_compra()
        r = self.post(
            f'/api/admin/compras/{compra.id}/abonos/',
            {'monto': '30', 'metodo_pago_id': self.efectivo.id, 'fecha_abono': self.ayer.isoformat()},
        )
        self.assertEqual(r.status_code, 201, r.content)
        abono = VGAbonoCompra.objects.get()
        self.assertEqual(abono.fecha_abono, self.ayer)
        self.assertEqual(r.json()['abono']['fecha_abono'], self.ayer.isoformat())

    def test_el_flujo_bancario_agrupa_los_pagos_por_su_fecha_real(self):
        from sevens.reportes import detalle_flujo_banco_dia
        gasto = self.crear_gasto(fecha=self.ayer, metodo=self.banco, monto='25')
        self.assertEqual(gasto.status_code, 201, gasto.content)
        compra = self.crear_compra()
        r = self.post(f'/api/admin/compras/{compra.id}/abonos/', {
            'monto': '10', 'metodo_pago_id': self.banco.id, 'fecha_abono': self.anteayer.isoformat(),
        })
        self.assertEqual(r.status_code, 201, r.content)

        def salidas(dia):
            filas = detalle_flujo_banco_dia(dia.year, dia.month, dia.day, 'salida', [self.banco.id])
            return [fila['documento_codigo'].split(' ')[0] for fila in filas]

        # ambos se cargaron hoy, pero salieron del banco en la fecha que se eligio
        self.assertEqual(salidas(self.ayer), ['Gasto'])
        self.assertEqual(salidas(self.anteayer), ['Lote'])
        self.assertEqual(salidas(self.hoy), [])

    def test_confirmar_el_borrador_de_compra_usa_la_fecha_elegida(self):
        ingrediente = VGIngrediente.objects.create(nombre='Harina FR', unidad_medida='g', stock_actual=Decimal('0'), costo_unitario=Decimal('0.01'))
        r = self.post('/api/admin/compras/borrador/agregar/', {'ingrediente_id': ingrediente.id, 'cantidad': '100', 'precio_total': '10'})
        self.assertEqual(r.status_code, 201, r.content)
        r = self.post('/api/admin/compras/borrador/confirmar/', {
            'proveedor_nombre': 'Proveedor FR', 'total_a_pagar': '10', 'fecha_factura': self.ayer.isoformat(),
        })
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(VGCompra.objects.get().fecha_factura, self.ayer)

    def test_una_compra_sin_fecha_queda_con_la_de_hoy_y_una_futura_se_rechaza(self):
        ingrediente = VGIngrediente.objects.create(nombre='Sal FR', unidad_medida='g', stock_actual=Decimal('0'), costo_unitario=Decimal('0.01'))
        self.post('/api/admin/compras/borrador/agregar/', {'ingrediente_id': ingrediente.id, 'cantidad': '100', 'precio_total': '10'})
        manana = (self.hoy + timedelta(days=1)).isoformat()
        r = self.post('/api/admin/compras/borrador/confirmar/', {'proveedor_nombre': 'P', 'total_a_pagar': '10', 'fecha_factura': manana})
        self.assertEqual(r.status_code, 400)
        r = self.post('/api/admin/compras/borrador/confirmar/', {'proveedor_nombre': 'P', 'total_a_pagar': '10'})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(VGCompra.objects.get().fecha_factura, self.hoy)

    def test_corregir_la_fecha_del_gasto_mueve_su_pago_del_mismo_dia(self):
        self.crear_gasto(fecha=self.ayer)
        gasto = VGGasto.objects.get()
        r = self.post(f'/api/admin/gastos/{gasto.id}/', {'action': 'editar', 'fecha_gasto': self.anteayer.isoformat(), 'motivo': 'Fecha equivocada'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(VGAbonoGasto.objects.get().fecha_abono, self.anteayer)

    # ---- seccion "Corregir fechas" ---------------------------------------------------------------------------
    URL = '/api/admin/correcciones-fecha/'

    def corregir(self, tipo, objeto_id, fecha, motivo='Se registro con la fecha equivocada', **extra):
        return self.post(self.URL, {'tipo': tipo, 'objeto_id': objeto_id, 'fecha_nueva': fecha.isoformat(), 'motivo': motivo, **extra})

    def corregir_ok(self, tipo, objeto_id, fecha, **extra):
        # Igual que la interfaz: si el servidor pide confirmar advertencias, las acepta y reenvia.
        r = self.corregir(tipo, objeto_id, fecha, **extra)
        if r.status_code == 409 and r.json().get('requiere_confirmacion'):
            r = self.corregir(tipo, objeto_id, fecha, aceptadas=[a['codigo'] for a in r.json()['advertencias']], **extra)
        return r

    def test_corregir_la_fecha_de_un_abono_de_gasto_con_auditoria(self):
        from sevens.models import VGCorreccionFecha
        self.crear_gasto(fecha=self.hoy)
        abono = VGAbonoGasto.objects.get()
        momento = abono.fecha_pago
        r = self.corregir_ok('abono_gasto', abono.id, self.ayer)
        self.assertEqual(r.status_code, 200, r.content)
        abono.refresh_from_db()
        self.assertEqual(abono.fecha_abono, self.ayer)
        self.assertEqual(abono.fecha_pago, momento)  # el momento exacto del registro no se toca
        correccion = VGCorreccionFecha.objects.get()
        self.assertEqual((correccion.tipo, correccion.objeto_id, correccion.fecha_anterior, correccion.fecha_nueva), ('abono_gasto', abono.id, self.hoy, self.ayer))
        self.assertEqual((correccion.motivo, correccion.creado_por_id, correccion.gasto_id), ('Se registro con la fecha equivocada', self.admin.id, abono.gasto_id))
        from sevens.reportes import gastos_efectivo_dia
        self.assertEqual((gastos_efectivo_dia(self.ayer), gastos_efectivo_dia(self.hoy)), (Decimal('40'), Decimal('0')))

    def test_corregir_exige_motivo_fecha_valida_y_distinta(self):
        self.crear_gasto(fecha=self.hoy)
        abono = VGAbonoGasto.objects.get()
        self.assertEqual(self.corregir('abono_gasto', abono.id, self.ayer, motivo='corto').status_code, 400)
        self.assertEqual(self.corregir('abono_gasto', abono.id, self.hoy).status_code, 400)
        self.assertEqual(self.corregir('abono_gasto', abono.id, self.hoy + timedelta(days=1)).status_code, 400)
        self.assertEqual(self.post(self.URL, {'tipo': 'abono_gasto', 'objeto_id': abono.id, 'motivo': 'Motivo suficiente'}).status_code, 400)
        self.assertEqual(self.post(self.URL, {'tipo': 'otra', 'objeto_id': 1, 'fecha_nueva': self.ayer.isoformat(), 'motivo': 'Motivo suficiente'}).status_code, 400)
        self.assertEqual(self.corregir('abono_gasto', 999999, self.ayer).status_code, 404)
        abono.refresh_from_db()
        self.assertEqual(abono.fecha_abono, self.hoy)

    def test_corregir_a_un_dia_con_caja_cerrada_exige_aceptar_la_advertencia(self):
        from sevens.models import VGCierreCaja, VGCorreccionFecha
        self.crear_gasto(fecha=self.hoy)
        abono = VGAbonoGasto.objects.get()
        VGCierreCaja.objects.create(fecha=self.ayer)
        r = self.corregir('abono_gasto', abono.id, self.ayer)
        self.assertEqual(r.status_code, 409, r.content)
        self.assertTrue(r.json()['requiere_confirmacion'])
        codigos = [a['codigo'] for a in r.json()['advertencias']]
        self.assertIn(f'caja_cerrada_{self.ayer.isoformat()}', codigos)
        abono.refresh_from_db()
        self.assertEqual(abono.fecha_abono, self.hoy)
        self.assertFalse(VGCorreccionFecha.objects.exists())
        r = self.corregir('abono_gasto', abono.id, self.ayer, aceptadas=codigos)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(VGCorreccionFecha.objects.get().advertencias_aceptadas, codigos)

    def test_corregir_avisa_si_cambia_de_mes_o_queda_antes_del_gasto(self):
        self.crear_gasto(fecha=self.hoy)
        abono = VGAbonoGasto.objects.get()
        anterior = self.hoy - timedelta(days=45)
        r = self.corregir('abono_gasto', abono.id, anterior)
        self.assertEqual(r.status_code, 409)
        codigos = {a['codigo'] for a in r.json()['advertencias']}
        self.assertEqual(codigos, {'cambia_periodo', 'pago_antes_del_documento'})

    def test_corregir_la_fecha_de_un_abono_de_compra_y_de_la_compra(self):
        compra = self.crear_compra()
        self.post(f'/api/admin/compras/{compra.id}/abonos/', {'monto': '30', 'metodo_pago_id': self.efectivo.id})
        abono = VGAbonoCompra.objects.get()
        r = self.corregir_ok('abono_compra', abono.id, self.ayer)
        self.assertEqual(r.status_code, 200, r.content)
        abono.refresh_from_db()
        self.assertEqual(abono.fecha_abono, self.ayer)
        # la compra: la nueva fecha queda despues del primer pago -> advierte
        r = self.corregir('compra', compra.id, self.hoy)
        self.assertEqual(r.status_code, 409, r.content)
        self.assertIn('compra_despues_de_pagos', [a['codigo'] for a in r.json()['advertencias']])
        r = self.corregir_ok('compra', compra.id, self.anteayer)
        self.assertEqual(r.status_code, 200, r.content)
        compra.refresh_from_db()
        self.assertEqual(compra.fecha_factura, self.anteayer)

    def test_no_se_corrige_un_pago_de_un_gasto_inhabilitado_ni_de_una_compra_anulada(self):
        self.crear_gasto(fecha=self.hoy)
        abono = VGAbonoGasto.objects.get()
        VGGasto.objects.update(inhabilitado=True)
        self.assertEqual(self.corregir('abono_gasto', abono.id, self.ayer).status_code, 409)
        compra = self.crear_compra()
        self.post(f'/api/admin/compras/{compra.id}/abonos/', {'monto': '30', 'metodo_pago_id': self.efectivo.id})
        VGCompra.objects.update(estado='cancelado')
        self.assertEqual(self.corregir('abono_compra', VGAbonoCompra.objects.get().id, self.ayer).status_code, 409)
        self.assertEqual(self.corregir('compra', compra.id, self.anteayer).status_code, 409)

    def test_el_listado_y_el_historial(self):
        self.crear_gasto(fecha=self.ayer)
        compra = self.crear_compra()
        self.post(f'/api/admin/compras/{compra.id}/abonos/', {'monto': '30', 'metodo_pago_id': self.efectivo.id})
        desde = self.anteayer.isoformat()

        def listar(**params):
            return self.client.get(self.URL, {'desde': desde, 'hasta': self.hoy.isoformat(), **params}).json()

        gastos = listar(tipo='abono_gasto')
        self.assertEqual([i['fecha'] for i in gastos['items']], [self.ayer.isoformat()])
        self.assertTrue(gastos['items'][0]['editable'])
        self.assertEqual(len(listar(tipo='abono_gasto', q='luz')['items']), 1)
        self.assertEqual(len(listar(tipo='abono_gasto', q='nada')['items']), 0)
        self.assertEqual(len(listar(tipo='abono_compra')['items']), 1)
        self.assertEqual(len(listar(tipo='compra')['items']), 1)
        self.assertEqual(listar(tipo='historial')['items'], [])
        self.corregir_ok('abono_gasto', VGAbonoGasto.objects.get().id, self.anteayer)
        historial = listar(tipo='historial')['items']
        self.assertEqual(len(historial), 1)
        self.assertEqual((historial[0]['fecha_anterior'], historial[0]['fecha_nueva']), (self.ayer.isoformat(), self.anteayer.isoformat()))
        self.assertEqual(listar(tipo='abono_gasto')['items'][0]['correcciones'], 1)
        self.assertEqual(self.client.get(self.URL, {'tipo': 'otra'}).status_code, 400)
        self.assertEqual(self.client.get(self.URL, {'desde': 'x'}).status_code, 400)

    def test_solo_un_administrador(self):
        self.client.force_login(self.cajera)
        self.assertEqual(self.client.get(self.URL).status_code, 401)
        self.assertEqual(self.corregir('abono_gasto', 1, self.ayer).status_code, 401)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.put(self.URL).status_code, 405)


class AlertaCuentasPorCobrarTests(TestCase):
    """La tarjeta "Cuentas por cobrar" de Contabilidad avisa solo de lo que sigue en estado pendiente."""

    URL = '/api/cuentas-por-cobrar/'

    def setUp(self):
        admin_rol, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        cajera_rol, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        mesero_rol, _ = VGRol.objects.get_or_create(nombre_role='Mesero')
        self.admin = VGUsuario.objects.create_superuser(
            username='ac_admin', password='claveAc123', cedula='96000060', email='ac@test.test', id_role=admin_rol,
        )
        self.cajera = VGUsuario.objects.create_user(
            username='ac_cajera', password='claveAc123', cedula='96000061', email='acc@test.test', id_role=cajera_rol,
        )
        self.mesero = VGUsuario.objects.create_user(
            username='ac_mesero', password='claveAc123', cedula='96000062', email='acm@test.test', id_role=mesero_rol,
        )
        self.metodo = VGMetodoPago.objects.create(nombre='Efectivo AC', moneda='USD', es_efectivo=True)

    def nota(self, estado, saldo='10'):
        return VGNotaEntrega.objects.create(
            metodo_pago=self.metodo, total=Decimal('10'), saldo_pendiente=Decimal(saldo), estado=estado,
            tasa_cambio_referencia=Decimal('100.0000'),
        )

    def test_cuenta_solo_las_notas_pendientes_de_pago(self):
        self.nota('pendiente_pago')
        self.nota('pendiente_pago')
        self.nota('abonada_parcial', saldo='4')   # ya tiene un cobro en curso
        self.nota('pagada', saldo='0')
        self.nota('anulada', saldo='0')
        self.client.force_login(self.admin)
        data = self.client.get(self.URL).json()
        self.assertTrue(data['ok'])
        self.assertEqual(data['notas_entrega_pendientes'], 2)

    def test_sin_notas_pendientes_el_conteo_es_cero(self):
        self.nota('pagada', saldo='0')
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self.URL).json()['notas_entrega_pendientes'], 0)

    def test_la_cajera_tambien_lo_ve_y_un_mesero_no(self):
        self.nota('pendiente_pago')
        self.client.force_login(self.cajera)
        self.assertEqual(self.client.get(self.URL).json()['notas_entrega_pendientes'], 1)
        self.client.force_login(self.mesero)
        self.assertEqual(self.client.get(self.URL).status_code, 401)


class CategoriasDeProductosTests(TestCase):
    """Crear, renombrar, desactivar y eliminar las categorias del menu; desactivar las oculta a los meseros."""

    URL = '/api/admin/categorias-productos/'

    def setUp(self):
        admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        mesero_role, _ = VGRol.objects.get_or_create(nombre_role='Mesero')
        self.admin = VGUsuario.objects.create_superuser(
            username='catprod_admin', password='claveAdmin123', cedula='93000001',
            email='catprod_admin@sevens.test', id_role=admin_role,
        )
        self.mesero = VGUsuario.objects.create_user(
            username='catprod_mesero', password='claveMesero123', cedula='93000002',
            email='catprod_mesero@sevens.test', id_role=mesero_role,
        )
        self.client.force_login(self.admin)

    def _post(self, cuerpo):
        return self.client.post(self.URL, data=json.dumps(cuerpo), content_type='application/json')

    def _nombres(self, r):
        return [c['nombre'] for c in r.json()['categorias']]

    def test_crear_y_listar_sin_la_categoria_interna_de_recetas(self):
        VGCategoriaProducto.objects.create(nombre='Recetas')
        r = self._post({'action': 'create', 'nombre': '  Pizzas   artesanales ', 'descripcion': 'Al horno de leña'})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self._nombres(r), ['Pizzas artesanales'])
        creada = r.json()['categorias'][0]
        self.assertEqual((creada['activa'], creada['productos'], creada['protegida'], creada['descripcion']),
                         (True, 0, False, 'Al horno de leña'))
        self.assertEqual(self._nombres(self.client.get(self.URL)), ['Pizzas artesanales'])

    def test_no_se_repite_ni_se_crea_la_interna(self):
        self._post({'action': 'create', 'nombre': 'Bebidas'})
        self.assertEqual(self._post({'action': 'create', 'nombre': 'bebidas'}).status_code, 400)
        self.assertEqual(self._post({'action': 'create', 'nombre': 'Recetas'}).status_code, 400)
        self.assertEqual(self._post({'action': 'create', 'nombre': '   '}).status_code, 400)
        self.assertEqual(VGCategoriaProducto.objects.filter(nombre__iexact='bebidas').count(), 1)

    def test_renombrar_y_cambiar_descripcion(self):
        cat = VGCategoriaProducto.objects.create(nombre='Postres')
        r = self._post({'action': 'update', 'id': cat.id, 'nombre': 'Dulces', 'descripcion': 'Para cerrar'})
        self.assertEqual(r.status_code, 200, r.content)
        cat.refresh_from_db()
        self.assertEqual((cat.nombre, cat.descripcion), ('Dulces', 'Para cerrar'))
        otra = VGCategoriaProducto.objects.create(nombre='Entradas')
        r = self._post({'action': 'update', 'id': otra.id, 'nombre': 'dulces'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('Ya existe', r.json()['message'])

    def test_las_categorias_que_el_sistema_busca_por_nombre_no_se_renombran_ni_eliminan(self):
        otros = VGCategoriaProducto.objects.create(nombre='Otros')
        r = self._post({'action': 'update', 'id': otros.id, 'nombre': 'Varios'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('no se puede renombrar', r.json()['message'])
        r = self._post({'action': 'delete', 'id': otros.id})
        self.assertEqual(r.status_code, 400)
        self.assertTrue(VGCategoriaProducto.objects.filter(pk=otros.pk).exists())
        # Desactivarla si se puede, y guardar el mismo nombre no cuenta como renombrar.
        r = self._post({'action': 'update', 'id': otros.id, 'nombre': 'Otros', 'activa': False})
        self.assertEqual(r.status_code, 200, r.content)

    def test_eliminar_solo_si_no_tiene_productos(self):
        con_productos = VGCategoriaProducto.objects.create(nombre='Platos')
        VGProducto.objects.create(nombre='Parrilla', categoria=con_productos, precio_venta='20.00')
        vacia = VGCategoriaProducto.objects.create(nombre='Vacia')
        r = self._post({'action': 'delete', 'id': con_productos.id})
        self.assertEqual(r.status_code, 400)
        self.assertIn('1 producto', r.json()['message'])
        self.assertTrue(VGCategoriaProducto.objects.filter(pk=con_productos.pk).exists())
        r = self._post({'action': 'delete', 'id': vacia.id})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(VGCategoriaProducto.objects.filter(pk=vacia.pk).exists())

    def test_los_conteos_de_productos(self):
        cat = VGCategoriaProducto.objects.create(nombre='Bebidas')
        VGProducto.objects.create(nombre='Jugo', categoria=cat, precio_venta='3.00')
        VGProducto.objects.create(nombre='Agotado', categoria=cat, precio_venta='3.00', disponible=False)
        fila = self.client.get(self.URL).json()['categorias'][0]
        self.assertEqual((fila['productos'], fila['productos_disponibles']), (2, 1))

    def test_desactivar_oculta_la_categoria_a_los_meseros_pero_no_a_la_administracion(self):
        from sevens.models import VGPromocion, VGRecomendacionChef
        cat = VGCategoriaProducto.objects.create(nombre='Pizzas')
        otra = VGCategoriaProducto.objects.create(nombre='Platos')
        pizza = VGProducto.objects.create(nombre='Pizza', categoria=cat, precio_venta='12.00')
        plato = VGProducto.objects.create(nombre='Plato', categoria=otra, precio_venta='15.00')
        hoy = timezone.localdate()
        for producto in (pizza, plato):
            VGPromocion.objects.create(
                titulo=f'Promo {producto.nombre}', producto=producto, valor_descuento='10', fecha_inicio=hoy, fecha_fin=hoy,
            )
            VGRecomendacionChef.objects.create(producto=producto, fecha=hoy)

        def visibles():
            self.client.force_login(self.mesero)
            productos = {p['nombre']: p['categoria_activa'] for p in self.client.get('/api/productos/').json()}
            promos = [p['producto_nombre'] for p in self.client.get('/api/promociones/').json()['promotions']]
            recs = [r['producto_nombre'] for r in self.client.get('/api/recomendaciones-chef/').json()['recommendations']]
            self.client.force_login(self.admin)
            return productos, sorted(promos), sorted(recs)

        productos, promos, recs = visibles()
        self.assertEqual(productos, {'Pizza': True, 'Plato': True})
        self.assertEqual((promos, recs), (['Pizza', 'Plato'], ['Pizza', 'Plato']))

        r = self._post({'action': 'update', 'id': cat.id, 'activa': False})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIn('los meseros ya no la ven', r.json()['message'])
        productos, promos, recs = visibles()
        # El producto sigue en la lista (para pedidos viejos), marcado como de categoria inactiva.
        self.assertEqual(productos, {'Pizza': False, 'Plato': True})
        self.assertEqual((promos, recs), (['Plato'], ['Plato']))
        # La administracion sigue viendo la categoria y su producto.
        self.assertIn('Pizzas', self._nombres(self.client.get(self.URL)))
        self.assertTrue(VGProducto.objects.filter(pk=pizza.pk, disponible=True).exists())

        self._post({'action': 'update', 'id': cat.id, 'activa': True})
        self.assertEqual(visibles()[0], {'Pizza': True, 'Plato': True})

    def test_solo_la_administracion_gestiona_las_categorias(self):
        self.client.force_login(self.mesero)
        self.assertEqual(self.client.get(self.URL).status_code, 401)
        self.assertEqual(self._post({'action': 'create', 'nombre': 'Intrusa'}).status_code, 401)
        self.assertFalse(VGCategoriaProducto.objects.filter(nombre='Intrusa').exists())


class AlertaStockMinimoTests(TestCase):
    """Alerta diaria de stock minimo por Telegram: que ingredientes entran, una vez al dia, reintentos y servidor apagado."""

    TOKEN = '123:SECRETO'

    def setUp(self):
        import os
        from unittest import mock
        from sevens.models import VGIngrediente
        patcher = mock.patch.dict(os.environ, {
            'TELEGRAM_BOT_TOKEN': self.TOKEN, 'TELEGRAM_CHAT_IDS': '111,222', 'TELEGRAM_ALERTA_STOCK_HORA': '8',
            # WhatsApp apagado por defecto: el .env de quien corre las pruebas no debe mandar nada real.
            'WHATSAPP_PHONE_NUMBER_ID': '', 'WHATSAPP_ACCESS_TOKEN': '', 'WHATSAPP_TO_PHONES': '',
        })
        patcher.start()
        self.addCleanup(patcher.stop)
        self.pollo = VGIngrediente.objects.create(
            nombre='Pollo AST', unidad_medida='g', stock_actual='800', stock_minimo='2000', costo_unitario='0.01',
        )
        self.enviados = []

    def _enviar(self, token, chat, texto):
        self.enviados.append((chat, texto))

    def _a(self, dia, hora, minuto=0):
        return timezone.make_aware(datetime(2026, 11, dia, hora, minuto))

    def test_solo_entran_los_que_tienen_minimo_definido_y_estan_en_el_o_por_debajo(self):
        from sevens import alertas_stock
        from sevens.models import VGIngrediente
        VGIngrediente.objects.create(nombre='Sal AST', unidad_medida='g', stock_actual='500', stock_minimo='500', costo_unitario='0.002')
        VGIngrediente.objects.create(nombre='Arroz AST', unidad_medida='g', stock_actual='900', stock_minimo='500', costo_unitario='0.002')
        VGIngrediente.objects.create(nombre='Sin minimo AST', unidad_medida='g', stock_actual='0', stock_minimo='0', costo_unitario='0.002')
        VGIngrediente.objects.create(nombre='Negativo AST', unidad_medida='unidad', stock_actual='-1', stock_minimo='5', costo_unitario='1')
        VGIngrediente.objects.create(id=285, nombre='Queso AST', unidad_medida='g', stock_actual='1', stock_minimo='9', costo_unitario='1')
        nombres = [i['nombre'] for i in alertas_stock.ingredientes_en_minimo()]
        self.assertEqual(nombres, ['Negativo AST', 'Pollo AST', 'Queso AST', 'Sal AST'])

    def test_el_mensaje_trae_cada_ingrediente_con_su_stock_y_su_minimo(self):
        from sevens import alertas_stock
        texto = alertas_stock.armar_mensaje(alertas_stock.ingredientes_en_minimo(), date(2026, 11, 17))
        self.assertIn('17/11/2026', texto)
        self.assertIn('1 ingrediente en su mínimo', texto)
        self.assertIn('• Pollo AST: 800 g (mínimo 2.000 g)', texto)
        self.assertNotIn('No hay registro del aviso de ayer', texto)

    def test_se_envia_una_sola_vez_al_dia_a_todos_los_chats_y_queda_registrado(self):
        from sevens import alertas_stock
        from sevens.models import VGEjecucionAlertaStock
        r = alertas_stock.ejecutar(ahora=self._a(17, 9), enviar=self._enviar)
        self.assertEqual(r['resultado'], 'enviado')
        self.assertEqual([c for c, _ in self.enviados], ['111', '222'])
        # Las corridas de las horas siguientes no repiten el aviso.
        for hora in (10, 11, 23):
            self.assertEqual(alertas_stock.ejecutar(ahora=self._a(17, hora), enviar=self._enviar)['resultado'], 'ya_enviado')
        self.assertEqual(len(self.enviados), 2)
        registro = VGEjecucionAlertaStock.objects.get(fecha=date(2026, 11, 17))
        self.assertEqual((registro.estado, registro.intentos, registro.cantidad_ingredientes), ('enviado', 1, 1))
        self.assertIsNotNone(registro.completado_en)
        # Al dia siguiente toca de nuevo, aunque el ingrediente siga igual.
        self.assertEqual(alertas_stock.ejecutar(ahora=self._a(18, 9), enviar=self._enviar)['resultado'], 'enviado')
        self.assertEqual(len(self.enviados), 4)

    def test_antes_de_la_hora_de_inicio_no_envia_ni_registra(self):
        from sevens import alertas_stock
        from sevens.models import VGEjecucionAlertaStock
        r = alertas_stock.ejecutar(ahora=self._a(17, 7, 59), enviar=self._enviar)
        self.assertEqual(r['resultado'], 'fuera_de_horario')
        self.assertEqual(self.enviados, [])
        self.assertFalse(VGEjecucionAlertaStock.objects.exists())

    def test_servidor_apagado_se_pone_al_dia_en_la_primera_corrida_del_dia(self):
        from sevens import alertas_stock
        # Nadie corrio de 8 a 15 h (servidor apagado): la primera corrida al prenderlo lo envia.
        r = alertas_stock.ejecutar(ahora=self._a(17, 15, 2), enviar=self._enviar)
        self.assertEqual(r['resultado'], 'enviado')
        self.assertEqual(len(self.enviados), 2)

    def test_si_falla_se_registra_el_error_sin_el_token_y_se_reintenta_en_la_hora_siguiente(self):
        from sevens import alertas_stock
        from sevens.models import VGEjecucionAlertaStock

        def caido(token, chat, texto):
            raise RuntimeError(f'sin internet https://api.telegram.org/bot{token}/sendMessage')

        r = alertas_stock.ejecutar(ahora=self._a(17, 9), enviar=caido)
        self.assertEqual(r['resultado'], 'fallido')
        registro = VGEjecucionAlertaStock.objects.get(fecha=date(2026, 11, 17))
        self.assertEqual((registro.estado, registro.intentos), ('fallido', 1))
        self.assertIn('sin internet', registro.ultimo_error)
        self.assertNotIn('SECRETO', registro.ultimo_error)

        r = alertas_stock.ejecutar(ahora=self._a(17, 10), enviar=self._enviar)
        self.assertEqual(r['resultado'], 'enviado')
        registro.refresh_from_db()
        self.assertEqual((registro.estado, registro.intentos, registro.ultimo_error), ('enviado', 2, ''))

    def test_si_un_chat_falla_al_reintentar_solo_se_manda_a_los_que_faltan(self):
        from sevens import alertas_stock

        def solo_111(token, chat, texto):
            if chat == '222':
                raise RuntimeError('chat no encontrado')
            self.enviados.append((chat, texto))

        self.assertEqual(alertas_stock.ejecutar(ahora=self._a(17, 9), enviar=solo_111)['resultado'], 'fallido')
        self.assertEqual([c for c, _ in self.enviados], ['111'])
        self.assertEqual(alertas_stock.ejecutar(ahora=self._a(17, 10), enviar=self._enviar)['resultado'], 'enviado')
        # El 111 no recibe el aviso por segunda vez.
        self.assertEqual([c for c, _ in self.enviados], ['111', '222'])

    def test_sin_ingredientes_en_su_minimo_no_manda_nada_pero_deja_el_dia_registrado(self):
        from sevens import alertas_stock
        from sevens.models import VGEjecucionAlertaStock
        self.pollo.stock_actual = '5000'
        self.pollo.save()
        self.assertEqual(alertas_stock.ejecutar(ahora=self._a(17, 9), enviar=self._enviar)['resultado'], 'sin_alertas')
        self.assertEqual(alertas_stock.ejecutar(ahora=self._a(17, 10), enviar=self._enviar)['resultado'], 'ya_enviado')
        self.assertEqual(self.enviados, [])
        self.assertEqual(VGEjecucionAlertaStock.objects.get(fecha=date(2026, 11, 17)).estado, 'sin_alertas')

    def test_sin_configurar_telegram_queda_como_fallido_con_el_motivo(self):
        import os
        from unittest import mock
        from sevens import alertas_stock
        with mock.patch.dict(os.environ, {'TELEGRAM_BOT_TOKEN': '', 'TELEGRAM_CHAT_IDS': ''}):
            r = alertas_stock.ejecutar(ahora=self._a(17, 9), enviar=self._enviar)
        self.assertEqual(r['resultado'], 'fallido')
        self.assertIn('no está configurado', r['error'])
        self.assertEqual(self.enviados, [])

    def test_avisa_si_falta_el_registro_de_ayer(self):
        from sevens import alertas_stock
        alertas_stock.ejecutar(ahora=self._a(14, 9), enviar=self._enviar)
        self.enviados.clear()
        # El servidor estuvo apagado del 15 al 16: el aviso del 17 lo menciona.
        alertas_stock.ejecutar(ahora=self._a(17, 9), enviar=self._enviar)
        self.assertIn('No hay registro del aviso de ayer', self.enviados[0][1])
        self.enviados.clear()
        # Al dia siguiente ya hay registro de ayer: sin la nota.
        alertas_stock.ejecutar(ahora=self._a(18, 9), enviar=self._enviar)
        self.assertNotIn('No hay registro del aviso de ayer', self.enviados[0][1])

    def test_un_mensaje_largo_se_parte_para_el_limite_de_telegram(self):
        from sevens.telegram_alertas import partir_mensaje
        texto = '\n'.join(f'• Ingrediente numero {i}: 10 g (mínimo 20 g)' for i in range(300))
        partes = partir_mensaje(texto, limite=500)
        self.assertGreater(len(partes), 1)
        self.assertTrue(all(len(p) <= 500 for p in partes))
        self.assertEqual('\n'.join(partes), texto)

    def test_el_comando_envia_por_telegram_y_estado_muestra_el_dia(self):
        import io
        from django.core.management import call_command
        from unittest import mock
        from sevens.models import VGEjecucionAlertaStock
        respuesta = mock.Mock(ok=True)
        with mock.patch('sevens.telegram_alertas.requests.post', return_value=respuesta) as post, \
                mock.patch('sevens.alertas_stock.timezone.now', return_value=self._a(17, 9)):
            salida = io.StringIO()
            call_command('alertas_stock_minimo', stdout=salida)
        self.assertEqual(post.call_count, 2)
        self.assertIn('Aviso enviado', salida.getvalue())
        self.assertEqual(post.call_args.kwargs['json']['chat_id'], '222')
        self.assertIn('Pollo AST', post.call_args.kwargs['json']['text'])
        salida = io.StringIO()
        call_command('alertas_stock_minimo', '--estado', stdout=salida)
        self.assertIn('Enviado', salida.getvalue())
        self.assertEqual(VGEjecucionAlertaStock.objects.count(), 1)

    def test_el_comando_falla_con_error_cuando_telegram_rechaza_el_envio(self):
        import io
        from django.core.management import call_command
        from django.core.management.base import CommandError
        from unittest import mock
        respuesta = mock.Mock(ok=False, status_code=401, text='Unauthorized')
        respuesta.json.return_value = {'description': 'Unauthorized'}
        with mock.patch('sevens.telegram_alertas.requests.post', return_value=respuesta), \
                mock.patch('sevens.alertas_stock.timezone.now', return_value=self._a(17, 9)):
            with self.assertRaises(CommandError) as ctx:
                call_command('alertas_stock_minimo', stdout=io.StringIO())
        self.assertIn('Unauthorized', str(ctx.exception))


class AlertaStockWhatsAppTests(TestCase):
    """Alerta de stock minimo por WhatsApp (plantilla de Meta): lista en una linea, envio, errores y reintentos."""

    TOKEN_TG = '123:SECRETO'
    TOKEN_WA = 'EAAG-TOKEN-WA'

    def setUp(self):
        import os
        from unittest import mock
        from sevens.models import VGIngrediente
        patcher = mock.patch.dict(os.environ, {
            'TELEGRAM_BOT_TOKEN': '', 'TELEGRAM_CHAT_IDS': '', 'TELEGRAM_ALERTA_STOCK_HORA': '8',
            'WHATSAPP_PHONE_NUMBER_ID': '1234567890', 'WHATSAPP_ACCESS_TOKEN': self.TOKEN_WA,
            'WHATSAPP_TO_PHONES': '+58 412-123 4567, 584141112233', 'WHATSAPP_TEMPLATE_STOCK': '', 'WHATSAPP_TEMPLATE_LANG': '',
        })
        patcher.start()
        self.addCleanup(patcher.stop)
        VGIngrediente.objects.create(
            nombre='Pollo AWA', unidad_medida='g', stock_actual='800', stock_minimo='2000', costo_unitario='0.01',
        )
        self.telegram = []
        self.whatsapp = []

    def _telegram(self, token, chat, texto):
        self.telegram.append(chat)

    def _whatsapp(self, config, numero, fecha, ingredientes):
        self.whatsapp.append((numero, fecha, ingredientes))

    def _a(self, dia, hora, minuto=0):
        return timezone.make_aware(datetime(2026, 11, dia, hora, minuto))

    def test_los_numeros_se_limpian_a_solo_digitos_con_codigo_de_pais(self):
        from sevens.whatsapp_alertas import configuracion
        config = configuracion()
        self.assertEqual(config.numeros, ['584121234567', '584141112233'])
        self.assertEqual((config.plantilla, config.idioma), ('alerta_stock_minimo', 'es'))
        self.assertTrue(config.completa)

    def test_la_lista_va_en_una_sola_linea_con_stock_y_minimo(self):
        from sevens import alertas_stock
        from sevens.models import VGIngrediente
        VGIngrediente.objects.create(nombre='Sal\nfina  AWA', unidad_medida='g', stock_actual='500', stock_minimo='500', costo_unitario='0.002')
        resumen = alertas_stock.armar_resumen_whatsapp(alertas_stock.ingredientes_en_minimo())
        self.assertEqual(resumen, 'Pollo AWA: 800 g (mín. 2.000 g) | Sal fina AWA: 500 g (mín. 500 g)')
        self.assertNotIn('\n', resumen)

    def test_si_no_caben_todos_termina_con_cuantos_faltan_sin_pasar_el_limite(self):
        from sevens import alertas_stock
        ingredientes = [
            {'nombre': f'Ingrediente numero {i}', 'unidad_medida': 'g', 'stock_actual': '10', 'stock_minimo': '20'}
            for i in range(100)
        ]
        resumen = alertas_stock.armar_resumen_whatsapp(ingredientes, limite=200)
        self.assertLessEqual(len(resumen), 200)
        self.assertRegex(resumen, r' \| y \d+ más$')
        mostrados = resumen.count(' | ')  # separadores = ingredientes mostrados (el ultimo separa el 'y N mas')
        self.assertEqual(int(resumen.rsplit('y ', 1)[1].split(' ')[0]), 100 - mostrados)

    def test_envia_la_plantilla_con_las_variables_con_nombre(self):
        from unittest import mock
        from sevens.whatsapp_alertas import configuracion, enviar_plantilla
        with mock.patch('sevens.whatsapp_alertas.requests.post', return_value=mock.Mock(ok=True)) as post:
            enviar_plantilla(configuracion(), '584121234567', '19/11/2026', 'Pollo: 800 g\n(mín. 2.000 g)')
        self.assertEqual(post.call_args.args[0], 'https://graph.facebook.com/v23.0/1234567890/messages')
        self.assertEqual(post.call_args.kwargs['headers']['Authorization'], f'Bearer {self.TOKEN_WA}')
        carga = post.call_args.kwargs['json']
        self.assertEqual((carga['to'], carga['type']), ('584121234567', 'template'))
        self.assertEqual(carga['template']['name'], 'alerta_stock_minimo')
        self.assertEqual(carga['template']['language'], {'code': 'es'})
        self.assertEqual(carga['template']['components'][0]['parameters'], [
            {'type': 'text', 'parameter_name': 'fecha', 'text': '19/11/2026'},
            {'type': 'text', 'parameter_name': 'ingredientes', 'text': 'Pollo: 800 g (mín. 2.000 g)'},
        ])

    def test_un_error_de_meta_se_explica_y_no_muestra_el_token(self):
        from unittest import mock
        from sevens.whatsapp_alertas import configuracion, enviar_plantilla
        respuesta = mock.Mock(ok=False, status_code=400, text='')
        respuesta.json.return_value = {'error': {'message': f'Bad token {self.TOKEN_WA}', 'code': 131030}}
        with mock.patch('sevens.whatsapp_alertas.requests.post', return_value=respuesta):
            with self.assertRaises(RuntimeError) as ctx:
                enviar_plantilla(configuracion(), '584121234567', '19/11/2026', 'x')
        mensaje = str(ctx.exception)
        self.assertIn('400', mensaje)
        self.assertIn('131030', mensaje)
        self.assertIn('lista de destinatarios', mensaje)
        self.assertNotIn(self.TOKEN_WA, mensaje)

    def test_solo_whatsapp_configurado_envia_a_cada_numero_y_queda_registrado(self):
        from sevens import alertas_stock
        from sevens.models import VGEjecucionAlertaStock
        r = alertas_stock.ejecutar(ahora=self._a(17, 9), enviar=self._telegram, enviar_whatsapp=self._whatsapp)
        self.assertEqual(r['resultado'], 'enviado')
        self.assertEqual(self.telegram, [])
        self.assertEqual([n for n, _, _ in self.whatsapp], ['584121234567', '584141112233'])
        self.assertEqual(self.whatsapp[0][1:], ('17/11/2026', 'Pollo AWA: 800 g (mín. 2.000 g)'))
        self.assertEqual(VGEjecucionAlertaStock.objects.get(fecha=date(2026, 11, 17)).chats_enviados, 'wa:584121234567,wa:584141112233')
        # Una sola vez al dia.
        self.assertEqual(alertas_stock.ejecutar(ahora=self._a(17, 10), enviar=self._telegram, enviar_whatsapp=self._whatsapp)['resultado'], 'ya_enviado')
        self.assertEqual(len(self.whatsapp), 2)

    def test_con_los_dos_canales_si_falla_un_numero_solo_se_reintenta_ese(self):
        import os
        from unittest import mock
        from sevens import alertas_stock

        def whatsapp_con_uno_caido(config, numero, fecha, ingredientes):
            if numero == '584141112233':
                raise RuntimeError(f'sin internet {config.token}')
            self.whatsapp.append((numero, fecha, ingredientes))

        with mock.patch.dict(os.environ, {'TELEGRAM_BOT_TOKEN': self.TOKEN_TG, 'TELEGRAM_CHAT_IDS': '111'}):
            r = alertas_stock.ejecutar(ahora=self._a(17, 9), enviar=self._telegram, enviar_whatsapp=whatsapp_con_uno_caido)
            self.assertEqual(r['resultado'], 'fallido')
            self.assertIn('wa:584141112233', r['error'])
            self.assertNotIn(self.TOKEN_WA, r['error'])
            r = alertas_stock.ejecutar(ahora=self._a(17, 10), enviar=self._telegram, enviar_whatsapp=self._whatsapp)
        self.assertEqual(r['resultado'], 'enviado')
        # Telegram y el primer numero no reciben el aviso por segunda vez.
        self.assertEqual(self.telegram, ['111'])
        self.assertEqual([n for n, _, _ in self.whatsapp], ['584121234567', '584141112233'])

    def test_si_no_hay_ningun_canal_queda_fallido_con_el_motivo(self):
        import os
        from unittest import mock
        from sevens import alertas_stock
        with mock.patch.dict(os.environ, {'WHATSAPP_ACCESS_TOKEN': ''}):
            r = alertas_stock.ejecutar(ahora=self._a(17, 9), enviar=self._telegram, enviar_whatsapp=self._whatsapp)
        self.assertEqual(r['resultado'], 'fallido')
        self.assertIn('no está configurado', r['error'])
        self.assertEqual(self.whatsapp, [])

    def test_el_comando_prueba_y_simula_con_whatsapp(self):
        import io
        from django.core.management import call_command
        from unittest import mock
        with mock.patch('sevens.whatsapp_alertas.requests.post', return_value=mock.Mock(ok=True)) as post:
            salida = io.StringIO()
            call_command('alertas_stock_minimo', '--probar', stdout=salida)
        self.assertEqual(post.call_count, 2)
        self.assertIn('WhatsApp 584121234567: enviado', salida.getvalue())
        self.assertIn('PRUEBA', post.call_args.kwargs['json']['template']['components'][0]['parameters'][1]['text'])
        salida = io.StringIO()
        call_command('alertas_stock_minimo', '--simular', stdout=salida)
        self.assertIn('ingredientes: Pollo AWA: 800 g (mín. 2.000 g)', salida.getvalue())


class MermaIngredientesTests(TestCase):
    """
    Descuento de merma: un ingrediente con peso real menor al envase y el interruptor encendido descuenta del
    inventario lo que de verdad se consume (receta x envase / peso real). El costo no se toca.
    """

    URL = '/api/admin/merma-ingredientes/'

    def setUp(self):
        self.admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        self.cajera_role, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        self.admin = VGUsuario.objects.create_superuser(
            username='merma_admin', password='claveAdmin123', cedula='97000001',
            email='merma_admin@sevens.test', id_role=self.admin_role,
        )
        self.cajera = VGUsuario.objects.create_user(
            username='merma_cajera', password='claveCajera123', cedula='97000002',
            email='merma_cajera@sevens.test', id_role=self.cajera_role,
        )
        self.categoria = VGCategoriaProducto.objects.create(nombre='Platos MM')
        self.metodo_pago, _ = VGMetodoPago.objects.get_or_create(nombre='Efectivo', defaults={'es_efectivo': True})
        # Envase de 1000 g del que solo se aprovechan 500 g: cada gramo de receta consume 2 g del inventario.
        self.aguacate = VGIngrediente.objects.create(
            nombre='Aguacate MM', unidad_medida='g', stock_actual='100000', costo_unitario='0.004',
            contenido_envase='1000', peso_real='500', precio_compra='2.00',
        )
        self.aguacate.refresh_from_db()  # valores como Decimal, igual que cuando lo carga el sistema

    def _plato_con(self, ingrediente, cantidad, nombre='Plato MM'):
        plato = VGProducto.objects.create(nombre=nombre, categoria=self.categoria, precio_venta='5.00', disponible=True)
        VGRecetaProducto.objects.create(producto=plato, ingrediente=ingrediente, cantidad_requerida=cantidad)
        return plato

    def _pedido(self, plato, cantidad=1):
        pedido = VGPedido.objects.create(
            usuario=self.cajera, tipo_pedido='local', estado='entregado', subtotal='5.00', total='5.00',
        )
        VGDetallePedido.objects.create(
            pedido=pedido, producto=plato, cantidad=cantidad, precio_unitario='5.00', estado='entregado',
        )
        return pedido

    def _cobrar(self, pedido):
        self.client.force_login(self.cajera)
        return self.client.post(
            '/api/pedidos/cobro/',
            data=json.dumps({'pedido_ids': [pedido.id], 'cliente_cedula': '12345678', 'cliente_nombre': 'Cliente Prueba'}),
            content_type='application/json',
        )

    def _encender(self, *ingredientes):
        VGIngrediente.objects.filter(pk__in=[i.pk for i in ingredientes]).update(descuenta_merma=True)

    # --- el descuento al cobrar ---------------------------------------------------------------------------------

    def test_apagado_descuenta_lo_que_dice_la_receta_como_siempre(self):
        pedido = self._pedido(self._plato_con(self.aguacate, '500.000'))
        self.assertEqual(self._cobrar(pedido).status_code, 201)
        self.aguacate.refresh_from_db()
        self.assertEqual(self.aguacate.stock_actual, Decimal('99500.00'))

    def test_encendido_descuenta_receta_por_envase_entre_peso_real(self):
        self._encender(self.aguacate)
        pedido = self._pedido(self._plato_con(self.aguacate, '500.000'))
        self.assertEqual(self._cobrar(pedido).status_code, 201)
        self.aguacate.refresh_from_db()
        # 500 g de receta -> 1000 g del inventario (500 g aprovechados + 500 g de merma).
        self.assertEqual(self.aguacate.stock_actual, Decimal('99000.00'))
        movimiento = VGMovimientoInventario.objects.get(ingrediente=self.aguacate, id_referencia=pedido.id)
        self.assertEqual(movimiento.cantidad, Decimal('1000.00'))
        self.assertIn('incluye 500 g de merma', movimiento.motivo)

    def test_encendido_multiplica_por_la_cantidad_de_platos(self):
        self._encender(self.aguacate)
        pedido = self._pedido(self._plato_con(self.aguacate, '90.000'), cantidad=3)
        self.assertEqual(self._cobrar(pedido).status_code, 201)
        self.aguacate.refresh_from_db()
        # 90 g x 3 platos = 270 g de receta -> 540 g del inventario.
        self.assertEqual(self.aguacate.stock_actual, Decimal('99460.00'))

    def test_encendido_tambien_aplica_dentro_de_una_subreceta_prorrateada(self):
        from sevens.models import VGPreparacion, VGRecetaPreparacion
        self._encender(self.aguacate)
        salsa = VGPreparacion.objects.create(nombre='Salsa MM', rendimiento_cantidad=Decimal('1000'), rendimiento_unidad='g')
        VGRecetaPreparacion.objects.create(preparacion=salsa, ingrediente=self.aguacate, cantidad_requerida=Decimal('270'))
        plato = VGProducto.objects.create(nombre='Plato salsa MM', categoria=self.categoria, precio_venta='5.00', disponible=True)
        VGRecetaProducto.objects.create(producto=plato, preparacion=salsa, cantidad_requerida=Decimal('200'))
        pedido = self._pedido(plato)
        self.assertEqual(self._cobrar(pedido).status_code, 201)
        self.aguacate.refresh_from_db()
        # 200 g de salsa de un lote de 1000 g -> 54 g de aguacate de receta -> 108 g del inventario.
        self.assertEqual(self.aguacate.stock_actual, Decimal('99892.00'))

    def test_el_costo_de_la_venta_no_cambia_con_el_interruptor(self):
        from sevens.models import VGDetallePedido
        costos = {}
        for encendido in (False, True):
            VGIngrediente.objects.filter(pk=self.aguacate.pk).update(descuenta_merma=encendido, stock_actual='100000')
            pedido = self._pedido(self._plato_con(self.aguacate, '500.000', nombre=f'Plato costo {encendido}'))
            self.assertEqual(self._cobrar(pedido).status_code, 201)
            detalle = VGDetallePedido.objects.get(pedido=pedido)
            costos[encendido] = detalle.costo_unitario_venta
        self.assertGreater(costos[False], 0)
        self.assertEqual(costos[False], costos[True])

    def test_no_aplica_a_ingredientes_por_unidad_ni_sin_merma(self):
        lata = VGIngrediente.objects.create(
            nombre='Lata MM', unidad_medida='unidad', stock_actual='100', costo_unitario='1',
            contenido_envase='355', peso_real='300', descuenta_merma=True,
        )
        sal = VGIngrediente.objects.create(
            nombre='Sal MM', unidad_medida='g', stock_actual='1000', costo_unitario='0.002',
            contenido_envase='1000', peso_real='1000', descuenta_merma=True,
        )
        sin_peso = VGIngrediente.objects.create(
            nombre='Sin peso MM', unidad_medida='g', stock_actual='1000', costo_unitario='0.002', descuenta_merma=True,
        )
        plato = VGProducto.objects.create(nombre='Plato varios MM', categoria=self.categoria, precio_venta='5.00', disponible=True)
        for ingrediente, cantidad in ((lata, '2'), (sal, '100'), (sin_peso, '100')):
            VGRecetaProducto.objects.create(producto=plato, ingrediente=ingrediente, cantidad_requerida=cantidad)
        self.assertEqual(self._cobrar(self._pedido(plato)).status_code, 201)
        for ingrediente, esperado in ((lata, '98'), (sal, '900'), (sin_peso, '900')):
            ingrediente.refresh_from_db()
            self.assertEqual(ingrediente.stock_actual, Decimal(esperado))

    def test_helper_devuelve_la_merma_por_ingrediente(self):
        from sevens.api_views import _aplicar_merma_a_necesidades, _texto_merma
        self._encender(self.aguacate)
        sal = VGIngrediente.objects.create(nombre='Sal H MM', unidad_medida='g', stock_actual='10', costo_unitario='0.002')
        ajustadas, merma = _aplicar_merma_a_necesidades({self.aguacate.id: Decimal('500'), sal.id: Decimal('30')})
        self.assertEqual(ajustadas, {self.aguacate.id: Decimal('1000'), sal.id: Decimal('30')})
        self.assertEqual(merma, {self.aguacate.id: Decimal('500')})
        self.assertEqual(_texto_merma(Decimal('500'), 'g'), ' (incluye 500 g de merma)')
        self.assertEqual(_texto_merma(Decimal('415.384615'), 'g'), ' (incluye 415.38 g de merma)')
        self.assertEqual(_texto_merma(Decimal('0'), 'g'), '')
        self.assertEqual(_texto_merma(None, 'g'), '')

    # --- factura y comida de empleados ---------------------------------------------------------------------------

    def test_la_factura_tambien_descuenta_la_merma(self):
        from django.db import transaction
        from sevens.facturacion_views import _emitir_factura
        from sevens.models import VGCliente
        self._encender(self.aguacate)
        _set_tasa_actual('100.0000')
        pedido = self._pedido(self._plato_con(self.aguacate, '500.000'))
        cliente = VGCliente.objects.create(tipo_documento='V', numero_documento='99000222', nombre='Cliente', apellido='Factura')
        with transaction.atomic():
            _emitir_factura([pedido], cliente, self.admin)
        self.aguacate.refresh_from_db()
        self.assertEqual(self.aguacate.stock_actual, Decimal('99000.00'))
        movimiento = VGMovimientoInventario.objects.get(ingrediente=self.aguacate, id_referencia=pedido.id)
        self.assertIn('incluye 500 g de merma', movimiento.motivo)

    def _comida(self, tipo, origen_id, cantidad):
        self.client.force_login(self.admin)
        return self.client.post(
            '/api/admin/comida-empleados/',
            data=json.dumps({'tipo': tipo, 'origen_id': origen_id, 'cantidad': cantidad}),
            content_type='application/json',
        )

    def test_comida_de_empleados_con_receta_descuenta_la_merma_pero_cuesta_lo_mismo(self):
        _set_tasa_actual('100.0000')
        receta_cat = VGCategoriaProducto.objects.get_or_create(nombre='Recetas')[0]
        receta = VGProducto.objects.create(
            nombre='Ensalada MM', categoria=receta_cat, precio_venta='0', disponible=False, apta_comida_empleados=True,
        )
        VGRecetaProducto.objects.create(producto=receta, ingrediente=self.aguacate, cantidad_requerida=Decimal('100'))
        costos = []
        for encendido in (False, True):
            VGIngrediente.objects.filter(pk=self.aguacate.pk).update(descuenta_merma=encendido, stock_actual='100000')
            respuesta = self._comida('receta', receta.id, '2')
            self.assertEqual(respuesta.status_code, 201, respuesta.content)
            costos.append(Decimal(respuesta.json()['comida']['costo_total']))
            self.aguacate.refresh_from_db()
            # 100 g x 2 porciones = 200 g de receta; encendido consume 400 g del inventario.
            self.assertEqual(self.aguacate.stock_actual, Decimal('99600.00') if encendido else Decimal('99800.00'))
        # El costo es el de 200 g aprovechables: 200 x (2.00 / 500) = 0.80, con o sin interruptor.
        self.assertEqual(costos, [Decimal('0.80'), Decimal('0.80')])

    def test_comida_de_empleados_con_un_ingrediente_directo_no_aplica_merma(self):
        _set_tasa_actual('100.0000')
        self._encender(self.aguacate)
        respuesta = self._comida('ingrediente', self.aguacate.id, '300')
        self.assertEqual(respuesta.status_code, 201, respuesta.content)
        self.aguacate.refresh_from_db()
        # Lo que se saca del stock se descuenta tal cual: ya es cantidad de inventario, no de receta.
        self.assertEqual(self.aguacate.stock_actual, Decimal('99700.00'))

    # --- la pantalla --------------------------------------------------------------------------------------------

    def test_solo_el_administrador_entra_a_la_pantalla(self):
        self.assertEqual(self.client.get(self.URL).status_code, 401)
        self.client.force_login(self.cajera)
        self.assertEqual(self.client.get(self.URL).status_code, 401)
        self.assertEqual(self.client.post(
            self.URL, data=json.dumps({'action': 'actualizar', 'ids': [self.aguacate.id], 'descuenta_merma': True}),
            content_type='application/json',
        ).status_code, 401)
        self.aguacate.refresh_from_db()
        self.assertFalse(self.aguacate.descuenta_merma)

    def test_el_listado_trae_solo_los_que_tienen_merma_con_su_factor_y_sus_usos(self):
        VGIngrediente.objects.create(
            nombre='Sal L MM', unidad_medida='g', stock_actual='10', costo_unitario='0.002',
            contenido_envase='1000', peso_real='1000',
        )
        VGIngrediente.objects.create(
            nombre='Lata L MM', unidad_medida='unidad', stock_actual='10', costo_unitario='1',
            contenido_envase='355', peso_real='300',
        )
        self._plato_con(self.aguacate, '90.000', nombre='Guacamole MM')
        self.client.force_login(self.admin)
        datos = self.client.get(self.URL).json()
        self.assertTrue(datos['ok'])
        self.assertEqual([i['nombre'] for i in datos['ingredientes']], ['Aguacate MM'])
        fila = datos['ingredientes'][0]
        self.assertEqual((fila['merma_pct'], fila['factor'], fila['descuenta_merma'], fila['aplica']), ('50.0', '2.00', False, False))
        self.assertEqual(fila['usos_total'], 1)
        self.assertEqual(fila['usos'][0], {'tipo': 'receta', 'nombre': 'Guacamole MM', 'cantidad': '90'})
        self.assertEqual(datos['resumen'], {'con_merma': 1, 'activos': 0})

    def test_encender_y_apagar_desde_la_pantalla(self):
        self.client.force_login(self.admin)
        cuerpo = {'action': 'actualizar', 'ids': [self.aguacate.id], 'descuenta_merma': True}
        respuesta = self.client.post(self.URL, data=json.dumps(cuerpo), content_type='application/json')
        self.assertEqual(respuesta.status_code, 200, respuesta.content)
        datos = respuesta.json()
        self.assertEqual(datos['cambiados'], 1)
        self.assertTrue(datos['ingredientes'][0]['aplica'])
        self.assertEqual(datos['resumen']['activos'], 1)
        self.aguacate.refresh_from_db()
        self.assertTrue(self.aguacate.descuenta_merma)
        # Repetir no cambia nada.
        self.assertEqual(self.client.post(self.URL, data=json.dumps(cuerpo), content_type='application/json').json()['cambiados'], 0)
        cuerpo['descuenta_merma'] = False
        self.assertEqual(self.client.post(self.URL, data=json.dumps(cuerpo), content_type='application/json').json()['cambiados'], 1)
        self.aguacate.refresh_from_db()
        self.assertFalse(self.aguacate.descuenta_merma)

    def test_no_se_puede_encender_un_ingrediente_sin_merma(self):
        sal = VGIngrediente.objects.create(
            nombre='Sal E MM', unidad_medida='g', stock_actual='10', costo_unitario='0.002',
            contenido_envase='1000', peso_real='1000',
        )
        self.client.force_login(self.admin)
        respuesta = self.client.post(
            self.URL, data=json.dumps({'action': 'actualizar', 'ids': [sal.id, self.aguacate.id], 'descuenta_merma': True}),
            content_type='application/json',
        )
        self.assertEqual(respuesta.status_code, 400)
        self.assertIn('Sal E MM', respuesta.json()['message'])
        self.aguacate.refresh_from_db()
        self.assertFalse(self.aguacate.descuenta_merma)  # no se aplico nada a medias

    def test_un_ingrediente_encendido_que_perdio_la_merma_sigue_en_la_lista_para_poder_apagarlo(self):
        self._encender(self.aguacate)
        VGIngrediente.objects.filter(pk=self.aguacate.pk).update(peso_real='1000')
        self.client.force_login(self.admin)
        fila = self.client.get(self.URL).json()['ingredientes'][0]
        self.assertTrue(fila['descuenta_merma'])
        self.assertFalse(fila['aplica'])
        # Y ya no descuenta nada de mas al vender.
        pedido = self._pedido(self._plato_con(self.aguacate, '500.000'))
        self.assertEqual(self._cobrar(pedido).status_code, 201)
        self.aguacate.refresh_from_db()
        self.assertEqual(self.aguacate.stock_actual, Decimal('99500.00'))

    def test_validaciones_de_la_peticion(self):
        self.client.force_login(self.admin)

        def enviar(cuerpo):
            return self.client.post(self.URL, data=json.dumps(cuerpo), content_type='application/json')

        self.assertEqual(enviar({'action': 'otra'}).status_code, 400)
        self.assertEqual(enviar({'action': 'actualizar', 'ids': [self.aguacate.id]}).status_code, 400)
        self.assertEqual(enviar({'action': 'actualizar', 'ids': [], 'descuenta_merma': True}).status_code, 400)
        self.assertEqual(enviar({'action': 'actualizar', 'ids': ['x'], 'descuenta_merma': True}).status_code, 400)
        self.assertEqual(enviar({'action': 'actualizar', 'ids': [999999], 'descuenta_merma': True}).status_code, 400)


class StockMinimoPantallaTests(TestCase):
    """Inventario -> Stock minimo: el mismo reporte del aviso de Telegram, con lo que falta y el estado de cada uno."""

    URL = '/api/admin/stock-minimo/'

    def setUp(self):
        admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        cajera_role, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        self.admin = VGUsuario.objects.create_superuser(
            username='sm_admin', password='claveAdmin123', cedula='96500001', email='sm_admin@sevens.test', id_role=admin_role,
        )
        self.cajera = VGUsuario.objects.create_user(
            username='sm_cajera', password='claveCajera123', cedula='96500002', email='sm_cajera@sevens.test', id_role=cajera_role,
        )
        self.client.force_login(self.admin)

    def _ingrediente(self, nombre, stock, minimo, unidad='g', **extra):
        from sevens.models import VGIngrediente
        return VGIngrediente.objects.create(
            nombre=nombre, unidad_medida=unidad, stock_actual=stock, stock_minimo=minimo, costo_unitario='0.01', **extra,
        )

    def test_solo_el_administrador_lo_ve_y_solo_por_get(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.URL).status_code, 401)
        self.client.force_login(self.cajera)
        self.assertEqual(self.client.get(self.URL).status_code, 401)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self.URL).status_code, 200)
        self.assertEqual(self.client.post(self.URL).status_code, 405)

    def test_trae_los_mismos_ingredientes_que_el_aviso_de_telegram_en_el_mismo_orden(self):
        from sevens import alertas_stock
        self._ingrediente('Sal SM', '500', '500')            # justo en el minimo
        self._ingrediente('Pollo SM', '800', '2000')         # por debajo
        self._ingrediente('Arroz SM', '900', '500')          # por encima: no entra
        self._ingrediente('Sin minimo SM', '0', '0')         # sin minimo definido: no entra
        self._ingrediente('Negativo SM', '-1', '5', unidad='unidad')
        self._ingrediente('Queso SM', '1', '9', id=285)      # ningun ingrediente se oculta por su numero
        datos = self.client.get(self.URL).json()
        self.assertTrue(datos['ok'])
        nombres = [i['nombre'] for i in datos['ingredientes']]
        self.assertEqual(nombres, ['Negativo SM', 'Pollo SM', 'Queso SM', 'Sal SM'])
        self.assertEqual(nombres, [i['nombre'] for i in alertas_stock.ingredientes_en_minimo()])

    def test_calcula_lo_que_falta_y_el_estado_de_cada_ingrediente(self):
        self._ingrediente('Pollo SM', '800', '2000', categoria=None)
        self._ingrediente('Sal SM', '500', '500')
        self._ingrediente('Agotado SM', '0', '100')
        self._ingrediente('Negativo SM', '-40', '100')
        por_nombre = {i['nombre']: i for i in self.client.get(self.URL).json()['ingredientes']}
        self.assertEqual((por_nombre['Pollo SM']['estado'], por_nombre['Pollo SM']['faltante']), ('bajo', '1200.00'))
        self.assertEqual((por_nombre['Sal SM']['estado'], por_nombre['Sal SM']['faltante']), ('en_minimo', '0.00'))
        self.assertEqual((por_nombre['Agotado SM']['estado'], por_nombre['Agotado SM']['faltante']), ('sin_stock', '100.00'))
        # En negativo falta lo que haga falta para llegar al minimo: el minimo mas lo que se debe.
        self.assertEqual((por_nombre['Negativo SM']['estado'], por_nombre['Negativo SM']['faltante']), ('sin_stock', '140.00'))
        self.assertEqual(por_nombre['Pollo SM']['unidad'], 'g')

    def test_el_resumen_cuenta_cada_estado_y_trae_la_categoria(self):
        from sevens.models import VGCategoriaIngrediente
        carnes = VGCategoriaIngrediente.objects.create(nombre='Carnes SM')
        self._ingrediente('Pollo SM', '800', '2000', categoria=carnes)
        self._ingrediente('Sal SM', '500', '500')
        self._ingrediente('Agotado SM', '0', '100')
        datos = self.client.get(self.URL).json()
        self.assertEqual(datos['resumen'], {'total': 3, 'sin_stock': 1, 'bajo': 1, 'en_minimo': 1})
        pollo = next(i for i in datos['ingredientes'] if i['nombre'] == 'Pollo SM')
        self.assertEqual(pollo['categoria'], 'Carnes SM')
        self.assertEqual(next(i for i in datos['ingredientes'] if i['nombre'] == 'Sal SM')['categoria'], '')

    def test_sin_ingredientes_en_su_minimo_la_lista_viene_vacia(self):
        self._ingrediente('Arroz SM', '900', '500')
        datos = self.client.get(self.URL).json()
        self.assertEqual(datos['ingredientes'], [])
        self.assertEqual(datos['resumen']['total'], 0)

    def test_informa_como_le_fue_al_aviso_de_telegram(self):
        from datetime import timedelta
        from sevens.models import VGEjecucionAlertaStock
        hoy = timezone.localdate()
        self.assertIsNone(self.client.get(self.URL).json()['ultimo_aviso'])

        VGEjecucionAlertaStock.objects.create(fecha=hoy - timedelta(days=1), estado='enviado', cantidad_ingredientes=2, intentos=1)
        aviso = self.client.get(self.URL).json()['ultimo_aviso']
        self.assertEqual((aviso['estado'], aviso['es_de_hoy']), ('enviado', False))

        VGEjecucionAlertaStock.objects.create(
            fecha=hoy, estado='fallido', cantidad_ingredientes=3, intentos=2, ultimo_error='sin internet',
        )
        aviso = self.client.get(self.URL).json()['ultimo_aviso']
        self.assertEqual((aviso['estado'], aviso['es_de_hoy'], aviso['intentos']), ('fallido', True, 2))
        self.assertEqual(aviso['ultimo_error'], 'sin internet')
        self.assertEqual(aviso['estado_label'], 'Fallido')

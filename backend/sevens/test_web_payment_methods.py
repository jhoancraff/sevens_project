import json

from django.test import TestCase
from sevens.models import VGMetodoPagoWeb, VGRol, VGUsuario


class WebPaymentMethodsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        admin_role, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        cashier_role, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        cls.admin = VGUsuario.objects.create_user(username='web-pay-admin', email='web-pay-admin@example.test', cedula='00000211', id_role=admin_role)
        cls.cashier = VGUsuario.objects.create_user(username='web-pay-cashier', email='web-pay-cashier@example.test', cedula='00000212', id_role=cashier_role)

    def method_data(self):
        return {'nombre': 'Pago móvil prueba', 'tipo': 'pago_movil', 'moneda': 'VES', 'titular': 'Restaurante de prueba',
            'banco': 'Banco de prueba', 'documento': 'J-00000000-0', 'telefono': '04000000000', 'activo': True}

    def test_admin_manages_and_cashier_only_selects(self):
        url='/api/solicitudes-web/metodos-pago/'
        self.client.force_login(self.admin)
        response=self.client.post(url, self.method_data(), content_type='application/json')
        self.assertEqual(response.status_code,201,response.content)
        method=response.json()['metodo']
        detail=f"{url}{method['id']}/"
        self.assertEqual(method['documento'],'J-00000000-0')
        self.assertTrue(self.client.get('/api/solicitudes-web/').json()['puede_gestionar_metodos_pago'])
        self.client.force_login(self.cashier)
        self.assertEqual(self.client.get(url).json()['metodos_pago'][0]['id'],method['id'])
        self.assertFalse(self.client.get('/api/solicitudes-web/').json()['puede_gestionar_metodos_pago'])
        self.assertEqual(self.client.put(detail, self.method_data(), content_type='application/json').status_code,403)
        self.assertEqual(self.client.post(url,self.method_data(),content_type='application/json').status_code,403)
        self.assertEqual(self.client.delete(detail).status_code,403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.put(detail,{**self.method_data(),'nombre':'Actualizado','activo':False},content_type='application/json').status_code,200)
        self.assertEqual(self.client.get(url).json()['metodos_pago'][0]['nombre'],'Actualizado')
        self.client.force_login(self.cashier)
        self.assertEqual(self.client.get(url).json()['metodos_pago'],[])
        self.client.force_login(self.admin)
        self.assertEqual(self.client.delete(detail).status_code,200)
        self.assertFalse(VGMetodoPagoWeb.objects.exists())

    def test_private_and_validation(self):
        url='/api/solicitudes-web/metodos-pago/'
        self.assertEqual(self.client.get(url).status_code,403)
        self.client.force_login(self.admin)
        for invalid in ({'telefono':''},{'moneda':'USD'},{'banco':''},{'tipo':'inválido'}):
            r=self.client.post(url,{**self.method_data(),**invalid},content_type='application/json')
            self.assertEqual(r.status_code,400,r.content)
        self.assertFalse(VGMetodoPagoWeb.objects.exists())
        self.assertEqual(self.client.post(url,self.method_data(),content_type='application/json').status_code,201)
        self.client.logout()
        self.assertNotIn('metodos_pago',self.client.get('/api/web/menu/').json())
        self.assertEqual(self.client.get('/api/solicitudes-web/').status_code,403)

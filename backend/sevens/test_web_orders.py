import json
from uuid import uuid4
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from django.test import Client
from unittest.mock import patch
from django.test import TestCase
from sevens.models import VGCategoriaProducto, VGProducto, VGGrupoOpcionProducto, VGRol, VGUsuario, VGPedido, VGSolicitudWeb, VGMesa

class WebOrderTests(TestCase):
    def setUp(self):
        self.tasa_patch = patch('sevens.web_order_views.obtener_tasa_actual', return_value=SimpleNamespace(tasa=Decimal('950.7704'), fecha=date(2026, 12, 31)))
        self.tasa = self.tasa_patch.start()
        self.addCleanup(self.tasa_patch.stop)
    @classmethod
    def setUpTestData(cls):
        c=VGCategoriaProducto.objects.create(nombre='ESPECIALIDAD DE LA CASA',arma_plato_automatico=True)
        g=VGCategoriaProducto.objects.create(nombre='Guarniciones')
        d=VGCategoriaProducto.objects.create(nombre='Desechables',no_requiere_cocina=True)
        cls.meat=VGProducto.objects.create(nombre='Carne en vara',categoria=c,precio_venta=39,costo_estimado=10,venta_por_peso=True)
        cls.chicken=VGProducto.objects.create(nombre='MEDIO POLLO',categoria=c,precio_venta=11,costo_estimado=3)
        cls.side=VGProducto.objects.create(nombre='Yuca',categoria=g,precio_venta=2,costo_estimado=1)
        cls.pack=VGProducto.objects.create(nombre='Caja',categoria=d,precio_venta='0.50',costo_estimado='0.20')
        cls.group=VGGrupoOpcionProducto.objects.create(producto=cls.meat,nombre='Guarniciones',categoria_opciones=g,maximo_selecciones=2,peso_minimo_selecciones_gramos=750,maximo_selecciones_desde_peso=4,obligatorio=False)
        cls.chicken_group=VGGrupoOpcionProducto.objects.create(producto=cls.chicken,nombre='Guarniciones',categoria_opciones=g,maximo_selecciones=2,obligatorio=False)
        rol,_=VGRol.objects.get_or_create(nombre_role='Cajera')
        cls.cashier=VGUsuario.objects.create_user(username='web-caja',email='web-caja@example.test',cedula='00000111',id_role=rol)
        cls.table,_=VGMesa.objects.get_or_create(numero=99,defaults={"capacidad":4})
    def payload(self,tipo='llevar'):
        return {'solicitud_id':str(uuid4()),'nombre':'Persona','apellido':'Demo','cedula':'00000000','telefono':'0000000000','tipo_pedido':tipo,'direccion':'Prueba' if tipo=='delivery' else '', 'notas':'','subtotal_esperado':'29.25','items':[{'product_id':self.meat.id,'cantidad':1,'peso_gramos':750,'opciones':[{'grupo_id':self.group.id,'producto_id':self.side.id}]*4}]}
    def post(self,url,payload):
        return self.client.post(url,json.dumps(payload),content_type='application/json')
    def test_catalog_only_public_and_options(self):
        r=self.client.get('/api/web/menu/');self.assertEqual(r.status_code,200)
        rows={p['id']:p for p in r.json()['productos']}
        self.assertIn(self.meat.id,rows);self.assertNotIn(self.pack.id,rows);self.assertNotIn(self.side.id,rows)
        self.assertEqual(rows[self.meat.id]['grupos'][0]['maximo_desde'],4)
        self.assertEqual(rows[self.chicken.id]['grupos'][0]['maximo'],2)
    def test_pending_idempotent_and_authorization(self):
        p=self.payload();r=self.post('/api/web/solicitudes/',p);self.assertEqual(r.status_code,201,r.content)
        ref=r.json()['referencia'];r2=self.post('/api/web/solicitudes/',p);self.assertEqual(r2.json()['referencia'],ref);self.assertEqual(VGSolicitudWeb.objects.count(),1);self.assertFalse(VGPedido.objects.exists())
        self.assertEqual(self.client.get('/api/solicitudes-web/').status_code,403)
        p['nombre']='Otro';self.assertEqual(self.post('/api/web/solicitudes/',p).status_code,409)
    def test_server_prices_and_no_packs_public(self):
        p=self.payload();p['subtotal_esperado']='1.00';self.assertEqual(self.post('/api/web/solicitudes/',p).status_code,409)
        p=self.payload();p['items'][0]={'product_id':self.pack.id,'cantidad':1};self.assertEqual(self.post('/api/web/solicitudes/',p).status_code,400)
        p=self.payload();p['items'][0]['peso_gramos']=749;self.assertEqual(self.post('/api/web/solicitudes/',p).status_code,400)
        p=self.payload();p['items']=[{'product_id':self.chicken.id,'cantidad':1,'opciones':[]}];p['subtotal_esperado']='11.00';self.assertEqual(self.post('/api/web/solicitudes/',p).status_code,400)
    @patch('sevens.api_views._notify_cocina_event')
    def test_quote_and_convert_once(self,notify):
        r=self.post('/api/web/solicitudes/',self.payload());self.assertEqual(r.status_code,201,r.content)
        s=VGSolicitudWeb.objects.get();self.client.force_login(self.cashier);url=f'/api/solicitudes-web/{s.id}/'
        r=self.post(url,{'accion':'cotizar','empaques':[{'product_id':self.pack.id,'cantidad':2}],'cargo_delivery':'0'})
        self.assertEqual(r.status_code,200,r.content);self.assertEqual(r.json()['solicitud']['cotizacion']['total'],'30.25');self.assertFalse(VGPedido.objects.exists())
        quote=r.json()['solicitud']['cotizacion']
        self.assertEqual(quote['total_bs'],'28760.80')
        self.assertEqual(quote['tasa_bcv'],'950.7704')
        self.assertEqual(self.post(url,{'accion':'aceptar','cliente_confirmo':False}).status_code,400)
        r=self.post(url,{'accion':'aceptar','cliente_confirmo':True});self.assertEqual(r.status_code,200,r.content)
        r2=self.post(url,{'accion':'aceptar','cliente_confirmo':True});self.assertEqual(r2.status_code,200)
        self.assertEqual(VGPedido.objects.count(),1);self.assertEqual(str(VGPedido.objects.get().total),'30.25')
    def test_local_final_no_pack_or_delivery(self):
        r=self.post('/api/web/solicitudes/',self.payload('local'));self.assertTrue(r.json()['precio_final'])
        self.client.force_login(self.cashier);s=VGSolicitudWeb.objects.get();url=f'/api/solicitudes-web/{s.id}/'
        self.assertEqual(self.post(url,{'accion':'cotizar','empaques':[{'product_id':self.pack.id,'cantidad':1}]}).status_code,400)
        r=self.post(url,{'accion':'cotizar','empaques':[],'cargo_delivery':'0','mesa_id':self.table.id})
        self.assertEqual(r.status_code,200,r.content);self.assertEqual(r.json()['solicitud']['cotizacion']['total'],'29.25')



    def test_quote_with_csrf_same_origin_and_bcv_change(self):
        self.assertEqual(self.post('/api/web/solicitudes/',self.payload()).status_code,201)
        s=VGSolicitudWeb.objects.get()
        client=Client(enforce_csrf_checks=True)
        client.force_login(self.cashier)
        origin='http://127.0.0.1:3000'
        host='127.0.0.1:3000'
        from django.test import override_settings
        with override_settings(ALLOWED_HOSTS=['127.0.0.1'], CSRF_TRUSTED_ORIGINS=[]):
            self.assertEqual(client.get('/api/solicitudes-web/',HTTP_HOST=host).status_code,200)
            token=client.cookies['csrftoken'].value
            url=f'/api/solicitudes-web/{s.id}/'
            payload={'accion':'cotizar','empaques':[{'product_id':self.pack.id,'cantidad':2}],'cargo_delivery':'0'}
            r=client.post(url,json.dumps(payload),content_type='application/json',HTTP_HOST=host,HTTP_ORIGIN=origin,HTTP_X_CSRFTOKEN=token)
            self.assertEqual(r.status_code,200,r.content)
            self.assertEqual(r.json()['solicitud']['cotizacion']['total_bs'],'28760.80')
            self.tasa.return_value.tasa=Decimal('951.0000')
            r=client.post(url,json.dumps({'accion':'aceptar','cliente_confirmo':True}),content_type='application/json',HTTP_HOST=host,HTTP_ORIGIN=origin,HTTP_X_CSRFTOKEN=token)
            self.assertEqual(r.status_code,409,r.content)
            self.assertFalse(VGPedido.objects.exists())

    def test_unavailable_bcv_does_not_invent_an_exchange_rate(self):
        self.assertEqual(self.post('/api/web/solicitudes/',self.payload()).status_code,201)
        s=VGSolicitudWeb.objects.get()
        self.client.force_login(self.cashier)
        self.tasa.return_value=None
        r=self.post(f'/api/solicitudes-web/{s.id}/',{'accion':'cotizar','sin_empaques':True})
        self.assertEqual(r.status_code,400,r.content)
        self.assertIn('BCV',r.json()['message'])
        s.refresh_from_db()
        self.assertEqual(s.estado,'pendiente')

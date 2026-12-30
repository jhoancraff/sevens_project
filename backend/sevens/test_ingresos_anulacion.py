from decimal import Decimal
from unittest.mock import patch

from django.core.cache import cache
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from .models import VGIngresoExtra, VGMetodoPago, VGRol, VGUsuario
from .reportes import disponibilidad_por_cuenta
from .conciliacion_bancaria import AccionInvalida, _exigir_ingreso_vigente


class AnulacionIngresosTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.superusuario = VGUsuario.objects.create_superuser(username='autoriza', cedula='autoriza', password='ClavePrueba123')
        rol, _ = VGRol.objects.get_or_create(nombre_role='Administrador')
        cls.usuario = VGUsuario.objects.create_user(username='operador', cedula='operador', password='ClavePrueba123', id_role=rol)
        cls.staff = VGUsuario.objects.create_user(username='staff', cedula='staff', password='ClavePrueba123', is_staff=True)
        cls.caja = VGMetodoPago.objects.create(nombre='Efectivo prueba anulación', moneda='USD', es_efectivo=True)

    def setUp(self):
        cache.clear()
        tasa = patch('sevens.reportes.tasa_para_fecha', return_value=Decimal('100'))
        tasa.start()
        self.addCleanup(tasa.stop)
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.usuario)
        self.historial = '/api/admin/ingresos-no-facturados/'
        self.client.get(self.historial)
        self.csrf = self.client.cookies['csrftoken'].value
        self.ingreso = VGIngresoExtra.objects.create(tipo='ingreso_no_facturado', monto=Decimal('25'), metodo_pago=self.caja, creado_por=self.usuario)
        self.url = reverse('ingreso-parcial-anular', args=[self.ingreso.pk])

    def post(self, **datos):
        return self.client.post(self.url, {'username': 'autoriza', 'password': 'ClavePrueba123', 'motivo': 'Registro duplicado', **datos}, content_type='application/json', HTTP_X_CSRFTOKEN=self.csrf)

    def test_superusuario_autoriza_sin_cambiar_sesion_y_conserva_auditoria(self):
        antes = next(fila['saldo_disponible'] for fila in disponibilidad_por_cuenta(timezone.localdate())[0] if fila['id'] == self.caja.pk)
        self.assertEqual(self.post().status_code, 200)
        self.ingreso.refresh_from_db()
        self.assertEqual(self.ingreso.anulado_por, self.superusuario)
        self.assertEqual(self.ingreso.anulacion_solicitada_por, self.usuario)
        self.assertEqual(self.ingreso.actualizado_por, self.superusuario)
        self.assertEqual(self.ingreso.creado_por, self.usuario)
        self.assertEqual(str(self.client.session['_auth_user_id']), str(self.usuario.pk))
        despues = next(fila['saldo_disponible'] for fila in disponibilidad_por_cuenta(timezone.localdate())[0] if fila['id'] == self.caja.pk)
        self.assertEqual(despues, antes - Decimal('25'))
        fila = self.client.get(self.historial).json()
        self.assertEqual(Decimal(fila['total']), 0)
        self.assertEqual(fila['ingresos'][0]['anulado_por'], 'autoriza')
        self.assertEqual(fila['ingresos'][0]['anulacion_solicitada_por'], 'operador')
        fecha = self.ingreso.fecha_anulacion
        self.assertEqual(self.post(motivo='Segundo intento').status_code, 200)
        self.ingreso.refresh_from_db()
        self.assertEqual(self.ingreso.fecha_anulacion, fecha)
        self.assertEqual(self.ingreso.motivo_anulacion, 'Registro duplicado')
        with self.assertRaises(AccionInvalida):
            _exigir_ingreso_vigente(self.ingreso.pk)

    def test_rechaza_claves_incorrectas_staff_e_inactivos(self):
        for datos in ({'password': 'incorrecta'}, {'username': 'operador'}, {'username': 'staff'}):
            self.assertEqual(self.post(**datos).status_code, 403)
        self.superusuario.is_active = False
        self.superusuario.save(update_fields=['is_active'])
        self.assertEqual(self.post().status_code, 403)
        self.ingreso.refresh_from_db()
        self.assertIsNone(self.ingreso.fecha_anulacion)

    def test_limita_intentos_y_exige_csrf(self):
        self.assertEqual(self.client.post(self.url, {}, content_type='application/json').status_code, 403)
        for _ in range(5):
            self.assertEqual(self.post(password='incorrecta').status_code, 403)
        self.assertEqual(self.post().status_code, 429)

    def test_motivo_obligatorio_no_anula_propinas(self):
        self.assertEqual(self.post(motivo=' ').status_code, 400)
        self.ingreso.tipo = 'propina'
        self.ingreso.save(update_fields=['tipo'])
        self.assertEqual(self.post().status_code, 404)

    def test_cierre_impide_anulacion(self):
        from .models import VGCierreCaja
        VGCierreCaja.objects.create(fecha=timezone.localdate(), efectivo_esperado=25, efectivo_contado_final=25, diferencia=0)
        self.assertEqual(self.post().status_code, 409)
        self.ingreso.refresh_from_db()
        self.assertIsNone(self.ingreso.fecha_anulacion)

    def test_credencial_obligatoria_incluso_para_superusuario(self):
        self.client.force_login(self.superusuario)
        self.assertEqual(self.post(password='').status_code, 400)
        anonimo = Client()
        self.assertEqual(anonimo.post(self.url, {}, content_type='application/json').status_code, 401)

    def test_banco_excluye_anulados_y_protege_conciliacion(self):
        from .models import VGConciliacionMovimiento, VGExtractoBancario, VGMovimientoBancario, VGCierreConciliacion
        from .conciliacion_bancaria import _cargar_pool, confirmar_vinculo
        from .reportes import detalle_flujo_banco_dia
        banco = VGMetodoPago.objects.create(nombre='Banco ingresos', moneda='VES', cuenta_bancaria='Banco ingresos')
        self.ingreso.metodo_pago = banco
        self.ingreso.tasa_cambio_referencia = Decimal('100')
        self.ingreso.save()
        hoy = timezone.localdate()
        self.assertEqual(len(_cargar_pool('Banco ingresos', hoy, hoy, True)), 1)
        self.assertEqual(len(detalle_flujo_banco_dia(hoy.year, hoy.month, hoy.day, 'entrada', [banco.pk])), 1)
        extracto = VGExtractoBancario.objects.create(cuenta_bancaria='Banco ingresos')
        mov = VGMovimientoBancario.objects.create(extracto=extracto, cuenta_bancaria='Banco ingresos', fecha=timezone.now(), tipo='credito', monto='2500', clase='otro_credito', huella='ingreso-prueba', estado='conciliado')
        vinculo = VGConciliacionMovimiento.objects.create(movimiento=mov, origen_tipo='ingreso_extra', origen_id=self.ingreso.pk, metodo='referencia', estado='confirmado')
        self.assertEqual(self.post().status_code, 409)
        vinculo.estado = 'sugerido'
        vinculo.save()
        cierre = VGCierreConciliacion.objects.create(cuenta_bancaria='Banco ingresos', fecha=hoy)
        self.assertEqual(self.post().status_code, 409)
        cierre.delete()
        self.assertEqual(self.post().status_code, 200)
        vinculo.refresh_from_db()
        mov.refresh_from_db()
        self.assertEqual((vinculo.estado, mov.estado), ('rechazado', 'pendiente'))
        self.assertEqual(_cargar_pool('Banco ingresos', hoy, hoy, True), [])
        self.assertEqual(detalle_flujo_banco_dia(hoy.year, hoy.month, hoy.day, 'entrada', [banco.pk]), [])
        filas, _ = disponibilidad_por_cuenta(hoy)
        self.assertEqual(next(f['saldo_disponible'] for f in filas if f['id'] == banco.pk), 0)
        vinculo.estado = 'sugerido'
        with self.assertRaises(AccionInvalida):
            confirmar_vinculo(vinculo, self.superusuario)

    def test_rechaza_cualquier_lote_pos_sin_alterar_el_ingreso(self):
        from .models import VGLotePOS
        pos = VGMetodoPago.objects.create(nombre='Punto ingresos', moneda='VES', es_punto_venta=True)
        lote = VGLotePOS.objects.create(numero=9001, metodo_pago=pos, fecha_operacion=timezone.localdate())
        self.ingreso.metodo_pago = pos
        self.ingreso.lote_pos = lote
        self.ingreso.save()
        for estado in ('abierto', 'cerrado', 'acreditado', 'anulado'):
            with self.subTest(estado=estado):
                lote.estado = estado
                lote.save(update_fields=['estado'])
                respuesta = self.post()
                self.assertEqual(respuesta.status_code, 409, respuesta.content)
                self.assertIn('lote POS', respuesta.json()['message'])
        self.ingreso.refresh_from_db()
        self.assertIsNone(self.ingreso.fecha_anulacion)

    def test_valida_motivo_y_credenciales_antes_de_autorizar(self):
        for datos in (
            {'motivo': 'x' * 501}, {'motivo': 'nulo\0'}, {'motivo': None},
            {'motivo': []}, {'username': []}, {'password': None}, {'username': ' '},
        ):
            with self.subTest(campos=list(datos)):
                self.assertEqual(self.post(**datos).status_code, 400)
        for cuerpo in ('[]', 'null', '{'):
            self.assertEqual(self.client.post(
                self.url, cuerpo, content_type='application/json', HTTP_X_CSRFTOKEN=self.csrf,
            ).status_code, 400)
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.ingreso.refresh_from_db()
        self.assertIsNone(self.ingreso.fecha_anulacion)

    def test_caja_y_contador_pueden_solicitar_y_mesero_no(self):
        for indice, nombre_rol in enumerate(('Cajera', 'Contador', 'Mesero'), start=1):
            with self.subTest(rol=nombre_rol):
                rol, _ = VGRol.objects.get_or_create(nombre_role=nombre_rol)
                usuario = VGUsuario.objects.create_user(username=f'solicita_{indice}', cedula=f'solicita_{indice}', id_role=rol)
                self.client.force_login(usuario)
                ingreso = VGIngresoExtra.objects.create(tipo='ingreso_no_facturado', monto=25, metodo_pago=self.caja)
                self.url = reverse('ingreso-parcial-anular', args=[ingreso.pk])
                respuesta = self.post()
                self.assertEqual(respuesta.status_code, 403 if nombre_rol == 'Mesero' else 200, respuesta.content)
                ingreso.refresh_from_db()
                self.assertEqual(ingreso.anulacion_solicitada_por, None if nombre_rol == 'Mesero' else usuario)

    def test_el_limite_no_se_reinicia_al_cambiar_el_usuario_autorizador(self):
        for indice in range(5):
            self.assertEqual(self.post(username=f'no_existe_{indice}').status_code, 403)
        self.assertEqual(self.post().status_code, 429)
        cache.delete(f'anular-ingreso:intentos:{self.usuario.pk}')
        self.assertEqual(self.post().status_code, 200)

    def test_la_anulacion_no_facturada_no_se_mezcla_con_el_cuadre_de_propinas(self):
        self.assertEqual(self.post().status_code, 200)
        respuesta = self.client.get('/api/admin/reportes/cuadre-caja/')
        self.assertEqual(respuesta.status_code, 200, respuesta.content)
        self.assertEqual(respuesta.json()['anulaciones_extra'], [])

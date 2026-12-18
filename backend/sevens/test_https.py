from django.conf import settings
from django.http import JsonResponse
from django.test import Client, TestCase, override_settings
from django.urls import path
from django.views.decorators.csrf import ensure_csrf_cookie
from .models import VGUsuario, VGRol


@ensure_csrf_cookie
def formulario(request):
    return JsonResponse({'secure': request.is_secure()})


urlpatterns = [path('formulario/', formulario)]


@override_settings(ALLOWED_HOSTS=['192.168.7.24', 'testserver'])
class HttpsTests(TestCase):
    def test_login_y_sesion_detras_de_nginx(self):
        rol, _ = VGRol.objects.get_or_create(nombre_role='Mesero')
        VGUsuario.objects.create_user(username='https_prueba', password='Prueba123!',
                                      cedula='991081', email='https@test.local', id_role=rol)
        cliente = Client(enforce_csrf_checks=True)
        respuesta = cliente.post('/api/auth/login/', {'username': 'https_prueba', 'password': 'Prueba123!'},
                                 HTTP_HOST='192.168.7.24', HTTP_X_FORWARDED_PROTO='https')
        self.assertEqual(respuesta.status_code, 200)
        self.assertTrue(cliente.get('/api/auth/status/', HTTP_HOST='192.168.7.24',
                                    HTTP_X_FORWARDED_PROTO='https').json()['authenticated'])

    @override_settings(ROOT_URLCONF=__name__)
    def test_csrf_acepta_origen_https_y_rechaza_ajeno(self):
        self.assertEqual(settings.SECURE_PROXY_SSL_HEADER, ('HTTP_X_FORWARDED_PROTO', 'https'))
        cliente = Client(enforce_csrf_checks=True)
        cabeceras = {'HTTP_HOST': '192.168.7.24', 'HTTP_X_FORWARDED_PROTO': 'https'}
        self.assertTrue(cliente.get('/formulario/', **cabeceras).json()['secure'])
        token = cliente.cookies['csrftoken'].value
        self.assertEqual(cliente.post('/formulario/', HTTP_ORIGIN='https://192.168.7.24',
                                      HTTP_X_CSRFTOKEN=token, **cabeceras).status_code, 200)
        self.assertEqual(cliente.post('/formulario/', HTTP_ORIGIN='https://otro.local',
                                      HTTP_X_CSRFTOKEN=token, **cabeceras).status_code, 403)
        self.assertEqual(cliente.post('/formulario/', HTTP_ORIGIN='https://192.168.7.24',
                                      **cabeceras).status_code, 403)
        self.assertFalse(cliente.get('/formulario/', HTTP_X_FORWARDED_PROTO='http').json()['secure'])

    @override_settings(ROOT_URLCONF=__name__, CSRF_COOKIE_SECURE=True)
    def test_cookie_segura_cuando_se_activa(self):
        respuesta = self.client.get('/formulario/', HTTP_X_FORWARDED_PROTO='https')
        self.assertTrue(respuesta.cookies['csrftoken']['secure'])

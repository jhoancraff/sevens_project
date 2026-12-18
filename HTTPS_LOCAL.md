# HTTPS local de Sevens

## Configuración del servidor

Nginx termina TLS y debe sobrescribir el encabezado en las ubicaciones de API y admin.

```nginx
proxy_set_header X-Forwarded-Proto $scheme;
```

Django reconoce ese encabezado mediante `SECURE_PROXY_SSL_HEADER`.
Gunicorn debe escuchar en `127.0.0.1:8000`, sin acceso directo desde la red.
En `backend/.env`, incluir `192.168.7.24` en `ALLOWED_HOSTS`, conservando los
otros hosts utilizados. No es necesario añadir orígenes CSRF cuando frontend y
API usan la misma dirección HTTPS.

El despliegue de este cambio no necesita migraciones ni instalar paquetes.
Compilar el frontend y reiniciar Gunicorn con el procedimiento habitual.
La configuración activa de Nginx y los certificados se administran en el
servidor. No guardar claves privadas en Git.

## Transición de los equipos

El acceso HTTP y el entorno de pruebas siguen disponibles. Por esa razón, las
cookies exclusivas de HTTPS permanecen desactivadas por defecto. Cuando todos
los equipos de producción usen HTTPS, configurar en el servicio de producción:

```ini
SESSION_COOKIE_SECURE=true
CSRF_COOKIE_SECURE=true
```

Estas variables también pueden definirse en el .env. Si producción y pruebas
comparten ese archivo, el servicio de pruebas que sigue en HTTP debe sobrescribir
ambas variables con `false`. Reiniciar los servicios afectados después.
No activar redirección HTTPS global en Django mientras pruebas siga en HTTP.

## Comprobación en una tablet

1. Instalar únicamente el certificado público de la autoridad local como CA.
2. Abrir `https://192.168.7.24` sin advertencias de certificado.
3. Probar inicio de sesión y una operación habitual del sistema.
4. Si Chrome ofrece instalación, el botón muestra «Instalar app».
5. Si no la ofrece, «Cómo instalar Sevens» explica los pasos y la diferencia
   entre una app instalada y un acceso directo.
6. Abrir desde el nuevo ícono y comprobar la ausencia de la barra de direcciones.
7. Probar acceso al servidor local con Internet desconectado, manteniendo el Wi-Fi.

Las pruebas automatizadas simulan el protocolo y los eventos de instalación.
La confianza del certificado y el resultado de instalación deben comprobarse en
cada modelo de dispositivo. Las barras de estado y navegación de Android pueden
seguir visibles. La primera instalación puede necesitar Internet según Chrome
y los servicios de instalación disponibles en el dispositivo.

## Fuentes

- [Django detrás de un proxy HTTPS](https://docs.djangoproject.com/en/5.2/ref/settings/#secure-proxy-ssl-header)
- [Evento de instalación del navegador](https://developer.mozilla.org/en-US/docs/Web/API/BeforeInstallPromptEvent)

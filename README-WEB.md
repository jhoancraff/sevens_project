# Integración carta digital de Seven
La landing **Lading-Page-Seven** y el sistema Seven son repositorios separados. Django conserva el catálogo y las reglas de venta; nunca se exponen los modelos de contabilidad, recetas, costos o clientes al público.

## Configuración y pruebas
- Aplicar las migraciones `0104_solicitudes_web` y `0105_metodos_pago_web` solo después de revisar y respaldar la base; ejecutar `python manage.py test sevens.test_web_orders sevens.test_web_payment_methods` en una base de prueba.
- `SEVEN_WEB_CATEGORIES`: lista de categorías públicas separadas por |; por defecto menú de restaurante, extras vendibles y carnes al vacío. No publica guarniciones (se eligen como opciones), recetas, desechables, carbón o bebidas alcohólicas. Revisar categorías y productos con administración antes de habilitar pedidos reales.
- `SEVEN_WEB_BUSINESS_PHONE` (por defecto 584226446455, de la carta suministrada).
- La landing pública debe apuntar solo a `/api/web/menu/`, `/api/web/productos/<id>/imagen/` y `/api/web/solicitudes/`. Caja usa /api/solicitudes-web/ desde el sistema privado. Usar proxy mismo origen, TLS, rate limit por IP real y protección de spam antes de publicar. No habilitar CORS abierto. Configurar ALLOWED_HOSTS con el dominio público cuando se compre.
- Las solicitudes no son órdenes de cocina ni reservan stock al recibirlas. Caja escoge los empaques (productos existentes, categoría DESECHABLES), el cargo de delivery y mesa según modalidad; cotiza, contacta y confirma al cliente, luego convierte una sola vez usando el flujo normal de Seven. Revisar reglas de consumo de empaques y tratamiento contable/fiscal con el responsable. No generar transacciones de prueba en datos reales.
- Política de privacidad: nombre, apellido, cédula y teléfono solo para caja y el pedido; dirección solo delivery. No poner cédula en WhatsApp. Definir retención y roles antes de publicar.

## WhatsApp
1. Botón público: enlace wa.me al número de negocio con referencia y subtotal; el cliente pulsa Enviar. No duplica la solicitud.
2. Bandeja privada: la cotización calcula el total USD y Bs con la tasa BCV registrada; administración registra métodos activos y la cajera selecciona uno para copiar el mensaje con el pedido, ambos totales y datos de pago. El nombre del titular y la tasa se omiten del mensaje, sin alterar los datos guardados. La API de métodos de pago requiere sesión; solo administración puede modificarlos. El envío es manual.
3. Alerta automática opcional (desactivada por defecto). En Meta Business crear/obtener aprobación de una plantilla de utilidad con tres variables y configurar:
   `WHATSAPP_WEB_ALERTS_ENABLED=true`, `WHATSAPP_WEB_TEMPLATE_NAME=seven_nueva_solicitud`, `WHATSAPP_WEB_TEMPLATE_LANG=es`, `WHATSAPP_WEB_TO_PHONE=<número destinatario de caja autorizado>`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_API_VERSION=<versión soportada>` (credenciales solo en backend).
   Texto sugerido: “Nueva solicitud Seven {{1}}. Modalidad: {{2}}. Subtotal de productos: USD {{3}}. Abre Solicitudes web en Seven para revisarla.” Validar que remitente y destinatario sean números compatibles y que el destinatario haya autorizado alertas. Si Meta falla, la solicitud sigue en bandeja. No se envía nada hasta activar las variables y aprobar la plantilla.


## Servidor
Usar la guía `deploy/DESPLIEGUE.md` del repositorio Lading-Page-Seven. El host público se sirve por Nginx local en el puerto 8082 (no el 8080 ya ocupado por pruebas), con Cloudflare Tunnel dedicado y acceso únicamente a las tres rutas públicas. Antes de usar `desplegar.sh --sin-pull`, aplicar ambas migraciones con `entorno.sh` en pruebas y producción después de respaldar la base. Registrar los datos de pago reales desde la cuenta administrativa en producción; no migrar datos de la laptop.

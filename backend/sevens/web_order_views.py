"""Frontera pública reducida para la carta digital de Seven. La caja conserva el control."""
import hashlib
import json
import logging
import os
import re
from collections import Counter
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from uuid import UUID

import requests
from django.core.cache import cache
from django.db import transaction
from django.http import Http404, JsonResponse
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from .api_views import (_active_promotions_by_product, _build_order_lines, _compute_discounted_price,
    _parse_order_payload, _validador_venta_productos, product_image_view, crear_pedido_desde_datos)
from .auth_helpers import _is_admin_user, _is_cajera_user
from .delivery import resolver_cargo_delivery, CargoDeliveryInvalido
from .models import VGProducto, VGSolicitudWeb, VGMesa
from .serializers import ProductoSerializer
from .tasa_cambio import obtener_tasa_actual
from .web_payment_views import payment_methods_for

logger = logging.getLogger(__name__)
CENT = Decimal('0.01')
DEFAULT_CATEGORIES = ('ESPECIALIDAD DE LA CASA','PLATOS PRINCIPALES','BURGER COLLECTION',
    'ENTRADAS','SOPAS Y TRADICIONES','DESAYUNOS','ENSALADAS FRESCAS','AREPAS','EMPANADA',
    'SANDWICH','CAJITA FELIZ','POSTRES','BEBIDAS CALIENTES','BEBIDAS FRIAS','BEBIDAS GASEOSAS',
    'JUGOS','AGUA','ADICIONALES','ADICIONALES PARRILLA','CARNES AL VACIO')
INTERNAL_CATEGORIES = {'recetas','guarniciones','desechables','otros','acompañantes tradicionales','bebidas alcoholicas','bebidas alcohólicas','carbon'}
PACK_CATEGORY = 'desechables'
BUSINESS_PHONE = '584226446455'

def response(payload, status=200):
    r = JsonResponse(payload, status=status)
    r['Cache-Control'] = 'no-store, private'
    return r

def bad(message, status=400):
    return response({'ok': False, 'message': message}, status)

def category_names():
    configured = os.getenv('SEVEN_WEB_CATEGORIES')
    values = configured.split('|') if configured else DEFAULT_CATEGORIES
    return {v.strip().casefold() for v in values if v.strip()} - INTERNAL_CATEGORIES

def public_product(p):
    return p.disponible and p.categoria.activa and p.precio_venta > 0 and p.categoria.nombre.strip().casefold() in category_names()

def product_queryset():
    return VGProducto.objects.filter(disponible=True).select_related('categoria').prefetch_related(
        'receta','receta_vinculada__receta__ingrediente','receta_vinculada__receta__preparacion',
        'subreceta_vinculada__componentes__ingrediente','subreceta_vinculada__componentes__sub_preparacion',
        'grupos_opciones__categoria_opciones','grupos_opciones__opciones__preparacion','grupos_opciones__raciones_por_tamano')

def min_weight(p):
    return 250 if p.categoria.nombre.casefold() in {'especialidad de la casa','carnes al vacio'} else 10

def groups_payload(p, pool):
    result = []
    for g in p.grupos_opciones.all():
        dynamic = bool(g.categoria_opciones_id)
        ids = g.ids_productos_configurados() if dynamic else set()
        if dynamic:
            options = [{'producto_id': q.id, 'nombre': q.nombre, 'precio_adicional':'0.00'}
                       for q in pool.get(g.categoria_opciones_id, []) if q.id != p.id and (not ids or q.id in ids)]
        else:
            options = [{'preparacion_id': o.preparacion_id, 'nombre':o.preparacion.nombre,
                        'precio_adicional':str(o.precio_adicional)} for o in g.opciones.all()]
        chicken = p.nombre.casefold() in {'pollo completo','medio pollo','promoción de pollo asado'}
        required = bool(chicken and dynamic) or (bool(g.obligatorio) and not dynamic)
        result.append({'id':g.id,'nombre':g.nombre,'dinamico':dynamic,'obligatorio':required,
            'seleccion_multiple':bool(g.seleccion_multiple) or dynamic,'maximo':g.maximo_selecciones if dynamic else (None if g.seleccion_multiple else 1),
            'peso_desde':g.peso_minimo_selecciones_gramos,'maximo_desde':g.maximo_selecciones_desde_peso,'opciones':options})
    return result

@require_GET
def menu_view(request):
    products = list(product_queryset().order_by('categoria__nombre','nombre','id'))
    pool = {}
    for p in products: pool.setdefault(p.categoria_id, []).append(p)
    active = [p for p in products if public_product(p)]
    validate = _validador_venta_productos()
    promotions = _active_promotions_by_product([p.id for p in active])
    rows = []
    for p in active:
        if validate(p): continue
        promo = promotions.get(p.id)
        price = _compute_discounted_price(p.precio_venta, promo) if promo else p.precio_venta
        if price <= 0: continue
        groups = groups_payload(p,pool)
        if any(g['obligatorio'] and not g['opciones'] for g in groups): continue
        rows.append({'id':p.id,'nombre':p.nombre,'descripcion':p.descripcion,'categoria':p.categoria.nombre,
            'precio':str(price.quantize(CENT)),'precio_original':str(p.precio_venta),'venta_por_peso':p.venta_por_peso,
            'peso_minimo':min_weight(p) if p.venta_por_peso else None,
            'imagen':f'/api/web/productos/{p.id}/imagen/?v={int(p.fecha_actualizacion.timestamp())}' if p.imagen_url else '',
            'grupos':groups})
    return response({'productos':rows,'whatsapp':os.getenv('SEVEN_WEB_BUSINESS_PHONE',BUSINESS_PHONE)})

@require_GET
def imagen_view(request, product_id):
    p = VGProducto.objects.select_related('categoria').filter(pk=product_id).first()
    if not p or not public_product(p): raise Http404()
    return product_image_view(request, product_id)

def load_data(request):
    if request.content_type != 'application/json' or len(request.body) > 32768:
        raise ValueError('La solicitud debe ser JSON y no superar 32 KB.')
    try: data=json.loads(request.body)
    except (ValueError, UnicodeError): raise ValueError('JSON inválido.')
    if not isinstance(data,dict): raise ValueError('Solicitud inválida.')
    return data

def integer(value, low, high):
    if isinstance(value,bool) or not re.fullmatch(r'[0-9]+',str(value)): raise ValueError('Cantidad inválida.')
    number=int(value)
    if not low <= number <= high: raise ValueError('Cantidad fuera del rango.')
    return number

def bounded(data,key,limit,required=False):
    value=data.get(key,'')
    if not isinstance(value,str): raise ValueError(f'{key}: debe ser texto.')
    value=value.strip()
    if len(value)>limit or (required and not value): raise ValueError(f'Revisa el campo {key}.')
    return value

def normalize_items(data):
    rows=data.get('items')
    if not isinstance(rows,list) or not 1<=len(rows)<=40: raise ValueError('Selecciona entre 1 y 40 platos.')
    normalized=[]
    products={p.id:p for p in product_queryset().filter(id__in=[integer(i.get('product_id'),1,2**63-1) for i in rows if isinstance(i,dict)])}
    for index, i in enumerate(rows,1):
        if not isinstance(i,dict): raise ValueError('Producto inválido.')
        pid=integer(i.get('product_id'),1,2**63-1)
        p=products.get(pid)
        if not p or not public_product(p): raise ValueError('Un producto ya no está disponible en la carta.')
        qty=integer(i.get('cantidad',1),1,20)
        if p.venta_por_peso or p.grupos_opciones.all():
            if qty != 1: raise ValueError('Personaliza cada plato individualmente.')
        grams=integer(i.get('peso_gramos'),min_weight(p),10000) if p.venta_por_peso else None
        raw=i.get('opciones',[])
        if not isinstance(raw,list) or len(raw)>30: raise ValueError('Opciones inválidas.')
        opts=[]
        for op in raw:
            if not isinstance(op,dict): raise ValueError('Opción inválida.')
            group=integer(op.get('grupo_id'),1,2**63-1)
            obj={'grupo_id':group}
            if ('producto_id' in op)==('preparacion_id' in op): raise ValueError('Opción inválida.')
            key='producto_id' if 'producto_id' in op else 'preparacion_id'
            obj[key]=integer(op[key],1,2**63-1);opts.append(obj)
        counts=Counter(o['grupo_id'] for o in opts)
        for g in p.grupos_opciones.all():
            if (p.nombre.casefold() in {'pollo completo','medio pollo','promoción de pollo asado'} and g.categoria_opciones_id
                and counts[g.id] != g.limite_selecciones(grams)):
                raise ValueError(f'Elige todas las guarniciones incluidas de {p.nombre}.')
        normalized.append({'product_id':pid,'cantidad':qty,'peso_gramos':grams,'opciones':opts,
            'notas':bounded(i,'notas',200),'grupo_armado': index if p.categoria.arma_plato_automatico or opts else None})
    return normalized

def build_quote(items, tipo, mesa_id=None):
    parsed,error=_parse_order_payload({'items':items,'tipo_pedido':tipo,'mesa_id':mesa_id})
    if error: raise ValueError(error)
    built, subtotal=_build_order_lines(parsed['parsed_lines'],parsed['products_map'],parsed['preparaciones_map'])
    detail=[]
    for row in built:
        p=row['producto']; factor=(row['peso_gramos']/Decimal('1000')) if row['peso_gramos'] else Decimal(1)
        line=(row['precio_unitario']*factor*row['cantidad']).quantize(CENT)
        line+=sum((o['precio_unitario'] for o in row['opciones']),Decimal(0))
        detail.append({'product_id':p.id,'nombre':p.nombre,'cantidad':row['cantidad'],'peso_gramos':str(row['peso_gramos']) if row['peso_gramos'] else None,
            'precio_unitario':str(row['precio_unitario']),'subtotal':str(line),'notas':row['notas'],
            'opciones':[{'nombre':(o['producto'] or o['preparacion']).nombre,'grupo':o['grupo_nombre']} for o in row['opciones']]})
    return subtotal.quantize(CENT),detail

def public_receipt(s):
    return {'referencia':s.referencia,'estado':s.estado,'precio_final':s.tipo_pedido=='local',
            'subtotal':str(s.subtotal),'tipo_pedido':s.tipo_pedido,'whatsapp':os.getenv('SEVEN_WEB_BUSINESS_PHONE',BUSINESS_PHONE)}

def send_new_alert(s):
    """Solo se activa con plantilla aprobada de Meta y credenciales de servidor."""
    if os.getenv('WHATSAPP_WEB_ALERTS_ENABLED','').lower() not in {'true','1','yes'}: return
    sender=os.getenv('WHATSAPP_PHONE_NUMBER_ID','');token=os.getenv('WHATSAPP_ACCESS_TOKEN','')
    template=os.getenv('WHATSAPP_WEB_TEMPLATE_NAME','');recipient=os.getenv('WHATSAPP_WEB_TO_PHONE','')
    if not all((sender,token,template,recipient)): return
    try:
        requests.post(f'https://graph.facebook.com/{os.getenv("WHATSAPP_API_VERSION","v23.0")}/{sender}/messages',headers={'Authorization':f'Bearer {token}'},
            json={'messaging_product':'whatsapp','to':recipient,'type':'template','template':{'name':template,'language':{'code':os.getenv('WHATSAPP_WEB_TEMPLATE_LANG','es')},
            'components':[{'type':'body','parameters':[{'type':'text','text':s.referencia},{'type':'text','text':s.tipo_pedido},{'type':'text','text':str(s.subtotal)}]}]}},timeout=8).raise_for_status()
    except requests.RequestException:
        logger.warning('No se pudo enviar alerta de solicitud web %s; sigue en bandeja.',s.referencia)

@csrf_exempt
@require_POST
def solicitud_view(request):
    try:
        data=load_data(request); key=UUID(str(data.get('solicitud_id')))
        tipo=bounded(data,'tipo_pedido',10,True)
        if tipo not in {'local','llevar','delivery'}: raise ValueError('Elige una modalidad válida.')
        nombre=bounded(data,'nombre',80,True); apellido=bounded(data,'apellido',80,True)
        cedula=bounded(data,'cedula',18,True); telefono=bounded(data,'telefono',25,True)
        if len(nombre)+len(apellido)>149: raise ValueError('Nombre y apellido demasiado largos.')
        if not re.fullmatch(r'[VEve]?[0-9]{5,10}',cedula): raise ValueError('Número de cédula inválido.')
        if not re.fullmatch(r'[+0-9 ()-]+',telefono) or not 7<=len(re.sub(r'\D','',telefono))<=15: raise ValueError('Número de teléfono inválido.')
        direccion=bounded(data,'direccion',250,tipo=='delivery') if tipo=='delivery' else ''
        notas=bounded(data,'notas',500)
        # Huella normalizada de la petición; permite reintentos, no modificaciones bajo el mismo UUID.
        fp=hashlib.sha256(json.dumps({k:v for k,v in data.items() if k!='solicitud_id'},sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        existing=VGSolicitudWeb.objects.filter(solicitud=key).first()
        if existing:
            if existing.huella!=fp: return bad('Este identificador ya corresponde a otra solicitud.',409)
            return response({'ok':True,**public_receipt(existing)})
        # Límite básico adicional; en producción aplicar limit_req por IP real en Nginx/Cloudflare.
        ip=request.META.get('REMOTE_ADDR','unknown')
        rate='seven-web-'+hashlib.sha256(ip.encode()).hexdigest()
        if cache.add(rate,1,60) is False:
            try: n=cache.incr(rate)
            except ValueError: n=1
            if n>60: return bad('Demasiadas solicitudes. Intenta en un minuto.',429)
        items=normalize_items(data)
        subtotal,detail=build_quote(items,tipo)
        expected=Decimal(str(data.get('subtotal_esperado')))
        if not expected.is_finite() or expected.quantize(CENT)!=subtotal:
            return bad('Cambió algún precio. Revisa la carta y vuelve a confirmar.',409)
        with transaction.atomic():
            s,created=VGSolicitudWeb.objects.get_or_create(solicitud=key,defaults={'huella':fp,'cliente_nombre':nombre,'cliente_apellido':apellido,
                'cliente_cedula':cedula.upper(),'cliente_telefono':telefono,'tipo_pedido':tipo,'direccion':direccion,'notas':notas,
                'items':items,'detalle':detail,'subtotal':subtotal})
            if s.huella!=fp: return bad('Este identificador ya corresponde a otra solicitud.',409)
            if created: transaction.on_commit(lambda:send_new_alert(s),robust=True)
        return response({'ok':True,**public_receipt(s)},201 if created else 200)
    except ValueError as exc: return bad(str(exc)[:250])
    except (InvalidOperation,TypeError,OverflowError): return bad('Revisa los datos, cantidades, opciones y precios del pedido.')
    except Exception:
        logger.exception('Error al recibir solicitud web')
        return bad('No pudimos registrar tu solicitud. Inténtalo de nuevo con el mismo pedido.',503)

def staff(request):
    return _is_admin_user(request.user) or _is_cajera_user(request.user)

def staff_row(s):
    return {**public_receipt(s),'id':s.id,'nombre':s.cliente_nombre,'apellido':s.cliente_apellido,'cedula':s.cliente_cedula,
        'telefono':s.cliente_telefono,'direccion':s.direccion,'notas':s.notas,'detalle':s.detalle,'cotizacion':s.cotizacion,
        'pedido_id':s.pedido_id,'fecha':s.fecha_creacion.isoformat()}

@ensure_csrf_cookie
@require_GET
def bandeja_view(request):
    if not staff(request): return bad('No tienes permiso.',403)
    if request.GET.get('count')=='1': return response({'pendientes':VGSolicitudWeb.objects.filter(estado='pendiente').count()})
    rows=VGSolicitudWeb.objects.filter(estado__in=['pendiente','cotizada']).order_by('fecha_creacion')[:100]
    packs=VGProducto.objects.filter(disponible=True,categoria__activa=True,categoria__nombre__iexact=PACK_CATEGORY,precio_venta__gt=0).order_by('nombre')
    mesas=VGMesa.objects.order_by('numero').values('id','numero','estado')
    return response({'solicitudes':[staff_row(s) for s in rows],'empaques':[{'id':p.id,'nombre':p.nombre,'precio':str(p.precio_venta)} for p in packs],
        'mesas':list(mesas),'pendientes':VGSolicitudWeb.objects.filter(estado='pendiente').count(),**payment_methods_for(request.user)})

def quote_for(s,data,actor):
    packs=data.get('empaques',[])
    if not isinstance(packs,list) or len(packs)>40: raise ValueError('Empaques inválidos.')
    if s.tipo_pedido=='local' and packs: raise ValueError('Consumo en restaurante no lleva empaques.')
    if s.tipo_pedido!='local' and not packs and data.get('sin_empaques') is not True: raise ValueError('Indica empaques o confirma que no requiere ninguno.')
    pack_items=[]
    for p in packs:
        pid=integer(p.get('product_id'),1,2**63-1);qty=integer(p.get('cantidad'),1,100)
        if not VGProducto.objects.filter(pk=pid,disponible=True,categoria__activa=True,categoria__nombre__iexact=PACK_CATEGORY,venta_por_peso=False).exists():
            raise ValueError('Empaque no disponible.')
        pack_items.append({'product_id':pid,'cantidad':qty,'opciones':[],'notas':''})
    subtotal,detail=build_quote(s.items+pack_items,s.tipo_pedido,data.get('mesa_id'))
    cargo=resolver_cargo_delivery({'cargo_delivery':data.get('cargo_delivery','0')},s.tipo_pedido,actor)['cargo_delivery']
    if s.tipo_pedido!='delivery' and Decimal(str(data.get('cargo_delivery','0')) or '0') != 0: raise ValueError('No aplica delivery.')
    total = (subtotal + cargo).quantize(CENT)
    tasa = obtener_tasa_actual()
    if tasa is None or not tasa.tasa.is_finite() or tasa.tasa <= 0:
        raise ValueError('La tasa BCV no está disponible. Actualiza la tasa en Seven y vuelve a cotizar.')
    total_bs = (total * tasa.tasa).quantize(CENT, rounding=ROUND_HALF_UP)
    return {'empaques':packs,'sin_empaques':data.get('sin_empaques') is True,'cargo_delivery':str(cargo),
        'mesa_id':data.get('mesa_id') if s.tipo_pedido=='local' else None,'detalle':detail,'total':str(total),
        'total_bs':str(total_bs),'tasa_bcv':str(tasa.tasa),'fecha_tasa_bcv':tasa.fecha.isoformat(),
        'subtotal':str(subtotal),'items':s.items+pack_items}

class ChangedQuote(Exception): pass

@require_POST
def gestionar_view(request, solicitud_id):
    if not staff(request): return bad('No tienes permiso.',403)
    try:
        data=load_data(request);action=data.get('accion')
        with transaction.atomic():
            s=VGSolicitudWeb.objects.select_for_update().filter(pk=solicitud_id).first()
            if not s: return bad('Solicitud no encontrada.',404)
            if s.estado=='aceptada': return response({'ok':True,'solicitud':staff_row(s)}) if action=='aceptar' else bad('Ya existe un pedido.',409)
            if s.estado=='rechazada': return bad('Solicitud rechazada.',409)
            if action=='rechazar':
                s.estado='rechazada'
            elif action=='cotizar':
                s.cotizacion=quote_for(s,data,request.user);s.estado='cotizada'
            elif action=='aceptar':
                if s.estado!='cotizada' or data.get('cliente_confirmo') is not True: return bad('Primero cotiza y confirma con el cliente.')
                quote=quote_for(s,s.cotizacion,request.user)
                if quote!=s.cotizacion: return bad('La cotización cambió. Vuelve a cotizar y confirmar.',409)
                if s.tipo_pedido=='local' and not quote['mesa_id']: return bad('Selecciona la mesa antes de aceptar.')
                payload={'tipo_pedido':s.tipo_pedido,'mesa_id':quote['mesa_id'],'items':quote['items'],'cliente_nombre':f'{s.cliente_nombre} {s.cliente_apellido}',
                    'cliente_cedula':s.cliente_cedula,'cliente_telefono':s.cliente_telefono,
                    'notas':f'{s.referencia}: {s.notas}'+(f' | Dirección: {s.direccion}' if s.direccion else ''),'cargo_delivery':quote['cargo_delivery']}
                result=crear_pedido_desde_datos(request,payload,notificar_al_confirmar=True)
                if result.status_code!=201: return result
                order=json.loads(result.content)['pedido']
                if Decimal(order['total'])!=Decimal(quote['total']): raise ChangedQuote()
                s.pedido_id=order['id'];s.estado='aceptada'
            else: return bad('Acción inválida.')
            s.gestionado_por=request.user;s.save()
        return response({'ok':True,'solicitud':staff_row(s)})
    except ChangedQuote: return bad('El precio cambió. Vuelve a cotizar.',409)
    except (ValueError,InvalidOperation,TypeError,AttributeError,CargoDeliveryInvalido) as exc: return bad(str(exc)[:250])

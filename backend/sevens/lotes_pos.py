"""
Lotes de punto de venta (POS): el dinero cobrado por punto de venta (debito/
credito) no suma al saldo de la cuenta el dia del cobro. Los cobros se agrupan en
lotes —como el cierre de lote de la maquina fisica— y el saldo sube cuando el
personal revisa el punto/banco y, si el lote cayo, toca "Acreditar".

Sin parametros: no hay hora de corte, dias de abono, comisiones, retenciones ni
calendario de feriados. Acreditar suma el monto que el sistema registro (USD y Bs
con la tasa congelada de cada cobro), tal cual, con fecha de abono = hoy.

  abierto  -> recibe cada cobro POS del metodo (hay UNO por metodo)
  cerrado  -> la cajera cerro el lote (o se autoclausuro al cerrar la caja)
  acreditado -> un clic: suma al saldo de la cuenta
  anulado  -> descartado con motivo

Contabilidad LIGERA: la cuenta transitoria "POS por cobrar" es un saldo CALCULADO
(reportes.pos_por_cobrar_transitorio) — lotes abierto/cerrado. TODO FASE 7: el
motor de partida doble (asiento de acreditacion Banco / POS por cobrar).

Todo cambio de estado corre en transaction.atomic con select_for_update y es
idempotente: repetir una accion sobre un lote que ya la tiene aplicada se rechaza,
nunca duplica montos.
"""
import json
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from .auth_helpers import _is_admin_user
from .models import VGCorreccionMetodoPago, VGCorrelativoFiscal, VGIngresoExtra, VGLotePOS, VGMetodoPago, VGPago, VGTrasladoLotePOS
from .tasa_cambio import tasa_cambio_para_registro

SEIS_DECIMALES = Decimal('0.000001')
CENTIMOS = Decimal('0.01')

ESTADOS_NO_ACREDITADOS = ('abierto', 'cerrado')
SERIE_LOTE_POS = 'LOTE_POS'


class LoteError(Exception):
    """Regla de negocio incumplida al operar un lote; el mensaje es apto para mostrar al usuario."""


# ---------------------------------------------------------------------------
# Montos de un lote
# ---------------------------------------------------------------------------
def _tasa_para_fecha(fecha):
    from .reportes import tasa_para_fecha  # import tardio: reportes importa este modulo
    return tasa_para_fecha(fecha)


def _tasa_de_pago(pago):
    """Tasa con la que se cobro ese pago (la propia, la de su documento, o la del dia)."""
    return (
        pago.tasa_cambio_referencia
        or (pago.nota_entrega.tasa_cambio_referencia if pago.nota_entrega_id else None)
        or (pago.factura.tasa_cambio_referencia if pago.factura_id else None)
        or _tasa_para_fecha(timezone.localtime(pago.fecha_pago).date())
    )


def _pagos_vigentes(lote):
    return lote.pagos.filter(estado='completado').select_related('nota_entrega', 'factura')


def monto_bs_pago(pago):
    if pago.monto_bs_original is not None:
        return pago.monto_bs_original
    tasa = _tasa_de_pago(pago)
    return (pago.monto * tasa).quantize(CENTIMOS) if tasa else None


def monto_bs_ingreso_extra(ingreso):
    tasa = ingreso.tasa_cambio_referencia or _tasa_para_fecha(timezone.localtime(ingreso.fecha_creacion).date())
    return (ingreso.monto * tasa).quantize(CENTIMOS) if tasa else None


def _tiene_cobros(lote):
    return lote.pagos.filter(estado='completado').exists() or lote.ingresos_extra.vigentes().exists()


def _totales_vigentes(lote):
    """Suma sin escribir, compartida por el cierre, la vista previa y la verificación."""
    cantidad = 0
    bruto_usd = Decimal('0')
    bruto_bs = Decimal('0')
    for pago in _pagos_vigentes(lote):
        cantidad += 1
        bruto_usd += pago.monto
        bruto_bs += monto_bs_pago(pago) or Decimal('0')
    for ingreso in lote.ingresos_extra.vigentes():
        cantidad += 1
        bruto_usd += ingreso.monto
        bruto_bs += monto_bs_ingreso_extra(ingreso) or Decimal('0')
    return bruto_bs.quantize(CENTIMOS), bruto_usd.quantize(SEIS_DECIMALES), cantidad


def recalcular_lote(lote, forzar=False):
    """Los cierres quedan congelados salvo correcciones administrativas."""
    if lote.estado != 'abierto' and not forzar:
        return lote
    lote.monto_bruto_sistema_bs, lote.monto_bruto_usd, _ = _totales_vigentes(lote)
    lote.save(update_fields=['monto_bruto_usd', 'monto_bruto_sistema_bs', 'fecha_actualizacion'])
    return lote


# ---------------------------------------------------------------------------
# Lote abierto y asignacion de cobros
# ---------------------------------------------------------------------------
def obtener_o_crear_lote_abierto(metodo, usuario=None, *, exigir_nuevo=False):
    """
    El lote 'abierto' del metodo (hay UNO por metodo — constraint
    un_lote_abierto_por_metodo), creandolo si no existe. Dos cajeros cobrando
    a la vez pueden intentar crearlo juntos: el segundo choca con la constraint
    y simplemente recoge el que gano.
    """
    for _ in range(3):
        with transaction.atomic():
            lote = (
                VGLotePOS.objects.select_for_update(of=('self',)).select_related('metodo_pago')
                .filter(metodo_pago=metodo, estado='abierto').first()
            )
            if lote is not None:
                if exigir_nuevo:
                    raise LoteError('Ya existe un lote abierto. Actualiza la vista previa.')
                return lote
            try:
                with transaction.atomic():
                    return VGLotePOS.objects.create(
                        numero=VGCorrelativoFiscal.siguiente(SERIE_LOTE_POS),
                        metodo_pago=metodo,
                        cuenta_bancaria=metodo.cuenta_bancaria,
                        fecha_operacion=timezone.localdate(),
                        moneda=metodo.moneda,
                        creado_por=usuario,
                        actualizado_por=usuario,
                    )
            except IntegrityError:
                continue
    raise LoteError('No se pudo abrir el lote POS; intenta de nuevo.')


def asignar_pago_a_lote(pago, usuario=None):
    """
    Si el metodo del pago es punto de venta, lo mete al lote abierto del metodo
    (creandolo si hace falta) y deja el lote al dia. No hace nada con metodos
    que no son POS. Se llama justo despues de crear el VGPago.
    """
    return _asignar_a_lote(pago, usuario)


def asignar_ingreso_extra_a_lote(ingreso, usuario=None):
    if ingreso.tipo in ('propina', 'pago_extra'):
        return _asignar_a_lote(ingreso, usuario)
    return None


def _asignar_a_lote(registro, usuario):
    metodo = registro.metodo_pago
    if not metodo.es_punto_venta:
        return None
    with transaction.atomic():
        lote = obtener_o_crear_lote_abierto(metodo, usuario)
        registro.lote_pos = lote
        registro.save(update_fields=['lote_pos'])
        recalcular_lote(lote)
    return lote


def pago_anulado(pago):
    """Un cobro POS se anulo (devolucion/reembolso): si su lote sigue abierto, se recalcula la sumatoria."""
    if pago.lote_pos_id:
        recalcular_lote(VGLotePOS.objects.select_related('metodo_pago').get(pk=pago.lote_pos_id))


def ajustar_lote_por_anulacion(pago, usuario):
    """Quita solo el cobro anulado del lote, incluso si ya fue acreditado."""
    if not pago.lote_pos_id:
        return
    lote = VGLotePOS.objects.select_for_update().get(pk=pago.lote_pos_id)
    if lote.estado == 'abierto':
        recalcular_lote(lote)
        return
    if lote.estado not in ('cerrado', 'acreditado'):
        return

    monto_bs = monto_bs_pago(pago)
    lote.monto_bruto_usd -= pago.monto
    lote.monto_bruto_sistema_bs -= monto_bs or Decimal('0')
    if lote.estado == 'cerrado' and lote.monto_bruto_usd == 0 and not _tiene_cobros(lote):
        lote.estado = 'anulado'
    texto_bs = f' / Bs {monto_bs:.2f}' if monto_bs is not None else ''
    _anotar(lote, f'[{_sello()}] Cobro #{pago.id} anulado por {_etiqueta_usuario(usuario)}: ${pago.monto}{texto_bs}.')
    lote.actualizado_por = usuario
    lote.save(update_fields=['monto_bruto_usd', 'monto_bruto_sistema_bs', 'estado', 'notas',
                             'actualizado_por', 'fecha_actualizacion'])


def validar_cambio_metodo_pago(pago):
    """
    Mensaje de error si el cobro NO puede cambiar de cuenta porque ya forma parte
    de un lote POS cerrado/acreditado; None si se puede. Un lote ABIERTO si admite el cambio.
    """
    if pago.lote_pos_id:
        lotes = VGLotePOS.objects.all()
        if transaction.get_connection().in_atomic_block:
            lotes = lotes.select_for_update()
        lote = lotes.get(pk=pago.lote_pos_id)
        if lote.estado != 'abierto':
            return (
                f'Este cobro ya esta en el lote POS #{lote.numero} ({lote.get_estado_display().lower()}); '
                'un administrador debe sacarlo con "Mover cobro" en Lotes de punto de venta (detalle del lote).'
            )
    return None


def aplicar_cambio_metodo_pago(pago, usuario=None):
    """Despues de cambiar pago.metodo_pago: lo saca del lote abierto anterior y lo asigna al del metodo nuevo si es POS."""
    with transaction.atomic():
        if pago.lote_pos_id:
            lote_anterior = VGLotePOS.objects.select_for_update().get(pk=pago.lote_pos_id)
            pago.lote_pos = None
            pago.save(update_fields=['lote_pos'])
            recalcular_lote(lote_anterior)
        asignar_pago_a_lote(pago, usuario)


@transaction.atomic
def reubicar_ingreso_extra(ingreso, usuario, motivo, metodo_destino=None, lote_origen=None):
    metodo_destino_id = metodo_destino.pk if metodo_destino else ingreso.metodo_pago_id
    metodos = {
        metodo.pk: metodo
        for metodo in VGMetodoPago.objects.select_for_update()
        .filter(pk__in=[ingreso.metodo_pago_id, metodo_destino_id]).order_by('pk')
    }
    origen = None
    if ingreso.lote_pos_id:
        origen = VGLotePOS.objects.select_for_update().get(pk=ingreso.lote_pos_id)
        if lote_origen is not None:
            if not _is_admin_user(usuario) or origen.pk != lote_origen.pk or metodo_destino_id == ingreso.metodo_pago_id:
                raise LoteError('El cambio de cuenta no es válido.')
            _validar_estado_traslado(origen)
        elif origen.estado != 'abierto':
            raise LoteError(f'El ingreso pertenece al lote POS #{origen.numero}. Corrígelo desde el detalle de Lotes de punto de venta.')

    actual = VGIngresoExtra.objects.select_for_update(of=('self',)).select_related('metodo_pago').get(pk=ingreso.pk)
    if actual.fecha_anulacion:
        raise LoteError('El ingreso ya fue anulado.')
    if actual.lote_pos_id != ingreso.lote_pos_id or actual.metodo_pago_id != ingreso.metodo_pago_id:
        raise LoteError('El ingreso cambió de cuenta o de lote. Actualiza e intenta de nuevo.')
    if actual.cierre_turno_id and lote_origen is None and not _is_admin_user(usuario):
        raise LoteError('Solo administración puede cambiar la cuenta de un ingreso con cierre de turno.')

    metodo_anterior = actual.metodo_pago
    metodo_destino = metodos.get(metodo_destino_id)
    if metodo_destino is None:
        raise LoteError('La cuenta elegida ya no existe.')
    if not metodo_destino.activo and metodo_destino.pk != metodo_anterior.pk:
        raise LoteError('La cuenta elegida está desactivada.')
    if metodo_destino.moneda == 'VES' and not actual.tasa_cambio_referencia:
        actual.tasa_cambio_referencia = tasa_cambio_para_registro()
        if metodo_destino.es_punto_venta and not actual.tasa_cambio_referencia:
            raise LoteError('No hay tasa de cambio para registrar este ingreso en punto de venta.')

    actual.metodo_pago = metodo_destino
    actual.lote_pos = None
    actual.save(update_fields=['metodo_pago', 'lote_pos', 'tasa_cambio_referencia'])
    destino = asignar_ingreso_extra_a_lote(actual, usuario)
    if metodo_anterior.pk != metodo_destino.pk:
        VGCorreccionMetodoPago.objects.create(
            tipo='ingreso_extra', registro_id=actual.id,
            metodo_anterior=metodo_anterior, metodo_nuevo=metodo_destino,
            motivo=motivo, creado_por=usuario, actualizado_por=usuario,
        )
    if origen:
        recalcular_lote(origen, forzar=lote_origen is not None)
        if lote_origen is not None:
            _anotar(origen, f'[{_sello()}] Ingreso extra #{actual.id} movido por {_etiqueta_usuario(usuario)}: {motivo}')
            if origen.estado == 'cerrado' and not _tiene_cobros(origen):
                origen.estado = 'anulado'
                _anotar(origen, 'Anulado automáticamente: se quedó sin cobros.')
            origen.actualizado_por = usuario
            origen.save(update_fields=['estado', 'notas', 'actualizado_por', 'fecha_actualizacion'])
            if destino:
                _anotar(destino, f'[{_sello()}] Recibió el ingreso extra #{actual.id} del lote #{origen.numero}: {motivo}')
                destino.save(update_fields=['notas', 'fecha_actualizacion'])


# ---------------------------------------------------------------------------
# Cerrar / acreditar / reabrir / anular
# ---------------------------------------------------------------------------
def _anotar(lote, texto):
    lote.notas = (lote.notas + '\n' if lote.notas else '') + texto


def _etiqueta_usuario(usuario):
    if usuario is None:
        return 'sistema'
    return usuario.get_full_name() or usuario.username


def _sello():
    return timezone.localtime().strftime('%Y-%m-%d %H:%M')


def cerrar_lote(lote, usuario, ahora=None):
    """
    Cierre (parcial) del lote abierto: recalcula el monto desde sus cobros, lo
    congela y pasa a 'cerrado'. El siguiente cobro POS de ese metodo abre un lote
    nuevo automaticamente.
    """
    with transaction.atomic():
        lote = VGLotePOS.objects.select_for_update(of=('self',)).select_related('metodo_pago').get(pk=lote.pk)
        if lote.estado != 'abierto':
            raise LoteError(f'El lote #{lote.numero} ya no esta abierto.')
        if not _tiene_cobros(lote):
            raise LoteError(f'El lote #{lote.numero} no tiene cobros para cerrar.')
        recalcular_lote(lote)
        lote.fecha_cierre = ahora or timezone.now()
        lote.estado = 'cerrado'
        lote.cerrado_por = usuario
        lote.actualizado_por = usuario
        lote.save(update_fields=['fecha_cierre', 'estado', 'cerrado_por', 'actualizado_por', 'fecha_actualizacion'])
        return lote


def autoclausurar_lotes_abiertos(usuario, ahora=None):
    """
    Al cerrar la caja se cierran TODOS los lotes POS que sigan abiertos. Un lote
    abierto sin cobros vigentes (todos anulados) no tiene nada que cerrar: se marca
    'anulado' con una nota. Devuelve los lotes que quedaron 'cerrado'.
    """
    cerrados = []
    with transaction.atomic():
        for lote in VGLotePOS.objects.select_for_update(of=('self',)).select_related('metodo_pago').filter(estado='abierto'):
            if not _tiene_cobros(lote):
                lote.estado = 'anulado'
                _anotar(lote, 'Autoanulado al cerrar la caja: no tenia cobros vigentes.')
                lote.actualizado_por = usuario
                lote.save(update_fields=['estado', 'notas', 'actualizado_por', 'fecha_actualizacion'])
                continue
            cerrados.append(cerrar_lote(lote, usuario, ahora))
    return cerrados


def acreditar_lote(lote, usuario, ahora=None):
    """
    El lote cayo en el banco: suma su monto al saldo de la cuenta (con fecha de
    abono = hoy). Solo desde 'cerrado'. Repetirlo se rechaza, asi un doble clic
    nunca suma dos veces.
    """
    with transaction.atomic():
        lote = VGLotePOS.objects.select_for_update(of=('self',)).select_related('metodo_pago').get(pk=lote.pk)
        if lote.estado == 'acreditado':
            raise LoteError(f'El lote #{lote.numero} ya esta acreditado.')
        if lote.estado != 'cerrado':
            raise LoteError('Solo se puede acreditar un lote cerrado: cierra el lote primero.')
        ahora = ahora or timezone.now()
        lote.estado = 'acreditado'
        lote.fecha_abono_real = timezone.localtime(ahora).date()
        lote.fecha_acreditacion = ahora
        lote.acreditado_por = usuario
        lote.actualizado_por = usuario
        lote.save(update_fields=[
            'estado', 'fecha_abono_real', 'fecha_acreditacion', 'acreditado_por',
            'actualizado_por', 'fecha_actualizacion',
        ])
        return lote


def revertir_acreditacion(lote, usuario, motivo):
    """Deshace una acreditacion hecha por error: el lote vuelve a 'cerrado' (motivo obligatorio, anotado)."""
    motivo = (motivo or '').strip()
    if not motivo:
        raise LoteError('El motivo es obligatorio.')
    with transaction.atomic():
        lote = VGLotePOS.objects.select_for_update().get(pk=lote.pk)
        if lote.estado != 'acreditado':
            raise LoteError('Solo se puede revertir un lote acreditado.')
        _anotar(lote, f'[{_sello()}] Acreditacion revertida por {_etiqueta_usuario(usuario)}: {motivo}')
        lote.estado = 'cerrado'
        lote.fecha_abono_real = None
        lote.fecha_acreditacion = None
        lote.acreditado_por = None
        lote.actualizado_por = usuario
        lote.save(update_fields=[
            'estado', 'fecha_abono_real', 'fecha_acreditacion', 'acreditado_por', 'notas',
            'actualizado_por', 'fecha_actualizacion',
        ])
        return lote


# ---------------------------------------------------------------------------
# Traslados entre lotes del mismo punto
# ---------------------------------------------------------------------------
VISTA_DESACTUALIZADA = 'El movimiento o los lotes cambiaron. Actualiza la vista previa.'


def _puede_abrir_destino(origen, metodo):
    return (
        origen.estado == 'cerrado' and metodo.es_punto_venta
        and (origen.cuenta_bancaria, origen.moneda) == (metodo.cuenta_bancaria, metodo.moneda)
        and not metodo.lotes_pos.filter(estado='abierto').exists()
    )


def destinos_traslado(origen):
    """Independientes del rango y los filtros del listado."""
    metodo = origen.metodo_pago
    if origen.estado not in ESTADOS_NO_ACREDITADOS or not metodo.es_punto_venta:
        return []
    lotes = metodo.lotes_pos.filter(
        estado__in=ESTADOS_NO_ACREDITADOS, cuenta_bancaria=origen.cuenta_bancaria,
        moneda=origen.moneda,
    ).exclude(pk=origen.pk).order_by('-numero')
    opciones = [{
        'id': lote.pk, 'codigo': f'LOTE-{lote.numero:06d}',
        'estado': lote.estado, 'estado_label': lote.get_estado_display(),
        'fecha_operacion': lote.fecha_operacion, 'monto_bs': lote.monto_bruto_sistema_bs,
    } for lote in lotes]
    if _puede_abrir_destino(origen, metodo):
        opciones.append({
            'id': 'nuevo', 'codigo': 'Nuevo lote', 'estado': 'abierto', 'estado_label': 'Abierto',
            'fecha_operacion': timezone.localdate(), 'monto_bs': '0.00',
        })
    return opciones


def _validar_estado_traslado(lote):
    if lote.estado == 'acreditado':
        raise LoteError('Revierte primero la acreditación del lote y actualiza la vista previa.')
    if lote.estado not in ESTADOS_NO_ACREDITADOS:
        raise LoteError('Un lote anulado no puede enviar ni recibir movimientos. Actualiza la vista previa.')


def _saldo_comprobado(lote):
    bs, usd, cantidad = _totales_vigentes(lote)
    if (bs, usd) != (lote.monto_bruto_sistema_bs, lote.monto_bruto_usd):
        raise LoteError(f'El saldo de LOTE-{lote.numero:06d} difiere de sus movimientos. Revisa el lote y actualiza la vista previa.')
    return bs, usd, cantidad


def _version_lote(lote):
    return (lote.pk, lote.estado, lote.fecha_operacion, lote.fecha_actualizacion,
            lote.metodo_pago_id, lote.cuenta_bancaria, lote.moneda)


def _preparar_traslado(usuario, origen_id, tipo_registro, registro_id, destino_id, *, bloquear):
    if not _is_admin_user(usuario):
        raise LoteError('Solo un administrador o contador puede trasladar movimientos.')
    if tipo_registro not in ('pago', 'ingreso_extra'):
        raise LoteError('Tipo de registro inválido.')
    nuevo = destino_id == 'nuevo'
    if destino_id == origen_id:
        raise LoteError('Selecciona otro lote de destino.')

    # Respetar el orden de las anulaciones de pagos y de reubicar_ingreso_extra.
    # Entre dos traslados siempre se bloquean los lotes por clave ascendente.
    pagos = VGPago.objects.select_related('nota_entrega', 'factura')
    extras = VGIngresoExtra.objects.vigentes()
    metodos = VGMetodoPago.objects.all()
    lotes = VGLotePOS.objects.all()
    if bloquear:
        pagos = pagos.select_for_update(of=('self',))
        extras = extras.select_for_update()
        metodos = metodos.select_for_update(of=('self',), no_key=True)
        lotes = lotes.select_for_update()
    es_pago = tipo_registro == 'pago'
    if es_pago:
        registro = pagos.filter(pk=registro_id, lote_pos_id=origen_id).first()
        if not registro or registro.estado != 'completado':
            raise LoteError('El cobro está anulado o ya no pertenece al lote. Actualiza la vista previa.')
    metodo = metodos.filter(lotes_pos__pk=origen_id).first()
    ids = [origen_id] if nuevo else [origen_id, destino_id]
    por_id = {l.pk: l for l in lotes.filter(pk__in=ids).order_by('pk')}
    origen = por_id.get(origen_id)
    destino = por_id.get(destino_id)
    if not origen or not metodo or not metodo.es_punto_venta or origen.metodo_pago_id != metodo.pk:
        raise LoteError('El punto de venta no está disponible.')
    _validar_estado_traslado(origen)
    hoy = timezone.localdate()
    if nuevo:
        if not _puede_abrir_destino(origen, metodo):
            raise LoteError('Ya existe un lote abierto o la cuenta no coincide. Actualiza la vista previa.')
        fecha_destino = hoy
        dest_bs, dest_usd, num_destino = Decimal('0.00'), Decimal('0.000000'), 0
    else:
        if not destino:
            raise LoteError('El lote de destino no existe.')
        _validar_estado_traslado(destino)
        if (destino.metodo_pago_id, destino.cuenta_bancaria, destino.moneda) != (
            origen.metodo_pago_id, origen.cuenta_bancaria, origen.moneda
        ):
            raise LoteError('El punto de venta, la cuenta bancaria y la moneda deben coincidir.')
        fecha_destino = destino.fecha_operacion
        dest_bs, dest_usd, num_destino = _saldo_comprobado(destino)

    if not es_pago:
        registro = extras.filter(pk=registro_id, lote_pos_id=origen_id, tipo__in=('propina', 'pago_extra')).first()
        if not registro:
            raise LoteError('La propina o el pago extra ya no pertenece al lote. Actualiza la vista previa.')
    if registro.metodo_pago_id != metodo.pk:
        raise LoteError('El movimiento no pertenece al punto de venta del lote.')
    bs = monto_bs_pago(registro) if es_pago else monto_bs_ingreso_extra(registro)
    if bs is None:
        raise LoteError('No se puede determinar el importe original en bolívares.')
    usd = registro.monto
    orig_bs, orig_usd, num_origen = _saldo_comprobado(origen)
    if dest_usd + usd >= Decimal('100000000') or dest_bs + bs >= Decimal('10000000000000000'):
        raise LoteError('El saldo resultante excede la capacidad del lote.')
    saldos = {
        'monto_bs': bs, 'monto_usd': usd,
        'origen_antes_bs': orig_bs, 'origen_antes_usd': orig_usd,
        'origen_despues_bs': orig_bs - bs, 'origen_despues_usd': orig_usd - usd,
        'destino_antes_bs': dest_bs, 'destino_antes_usd': dest_usd,
        'destino_despues_bs': dest_bs + bs, 'destino_despues_usd': dest_usd + usd,
    }
    tipo = 'pago' if es_pago else registro.tipo
    anular = num_origen == 1 and origen.estado == 'cerrado'
    avisos = []
    if anular:
        avisos.append('El lote de origen quedará vacío y se anulará automáticamente.')
    if origen.fecha_operacion != fecha_destino:
        avisos.append('Los lotes son de fechas diferentes. Cambiarán los reportes históricos por fecha de operación.')
    elif origen.fecha_operacion < hoy or 'cerrado' in (origen.estado, destino and destino.estado):
        avisos.append('Cambiará el detalle de los cierres y los reportes históricos por lote.')

    # Incluir la versión de ambos lotes aun si un cambio posterior restaura el mismo saldo.
    detalle = (
        (registro.fecha_pago, registro.referencia, registro.numero_cobro, registro.nota_entrega_id,
         registro.factura_id, registro.pedido_id) if es_pago else (registro.fecha_creacion, registro.descripcion)
    )
    version = [usuario.pk, tipo, registro.pk, registro.tasa_cambio_referencia, detalle, hoy,
               _version_lote(origen), _version_lote(destino) if destino else 'nuevo',
               num_origen, num_destino, saldos]
    firma = salted_hmac('sevens.traslado_pos', json.dumps(version, default=str), algorithm='sha256').hexdigest()
    previa = {'firma': firma, 'saldos': saldos, 'avisos': avisos, 'anular_origen': anular, 'tipo': tipo}
    return previa, origen, destino, metodo, registro


def previsualizar_traslado(usuario, origen_id, tipo_registro, registro_id, destino_id):
    return _preparar_traslado(usuario, origen_id, tipo_registro, registro_id, destino_id, bloquear=False)[0]


@transaction.atomic
def confirmar_traslado(usuario, origen_id, tipo_registro, registro_id, destino_id, motivo, firma):
    if not isinstance(motivo, str) or not motivo.strip():
        raise LoteError('El motivo es obligatorio.')
    motivo = motivo.strip()
    previa, origen, destino, metodo, registro = _preparar_traslado(
        usuario, origen_id, tipo_registro, registro_id, destino_id, bloquear=True,
    )
    if not isinstance(firma, str) or not constant_time_compare(firma, previa['firma']):
        raise LoteError(VISTA_DESACTUALIZADA)
    if destino is None:
        destino = obtener_o_crear_lote_abierto(metodo, usuario, exigir_nuevo=True)

    registro.lote_pos = destino
    registro.save(update_fields=['lote_pos'])
    saldos = previa['saldos']
    for nombre, lote in [('origen', origen), ('destino', destino)]:
        recalcular_lote(lote, forzar=True)
        if (lote.monto_bruto_sistema_bs, lote.monto_bruto_usd) != (
            saldos[f'{nombre}_despues_bs'], saldos[f'{nombre}_despues_usd']
        ):
            raise LoteError(VISTA_DESACTUALIZADA)

    historial = VGTrasladoLotePOS.objects.create(
        usuario=usuario, nombre_usuario=_etiqueta_usuario(usuario), tipo=previa['tipo'],
        registro_id=registro.pk, origen=origen, destino=destino, motivo=motivo, **saldos,
    )
    nota = (f'[{_sello()}] Traslado #{historial.pk} por {historial.nombre_usuario}: '
            f'{historial.get_tipo_display()} #{registro.pk} de LOTE-{origen.numero:06d} '
            f'a LOTE-{destino.numero:06d}. Motivo: {motivo}')
    for lote in (origen, destino):
        _anotar(lote, nota)
        if lote == origen and previa['anular_origen']:
            lote.estado = 'anulado'
            _anotar(lote, 'Anulado automáticamente al quedar sin movimientos vigentes.')
        lote.actualizado_por = usuario
        lote.save(update_fields=['estado', 'notas', 'actualizado_por', 'fecha_actualizacion'])
    return historial


def mover_pago_de_lote(pago, usuario, motivo, metodo_destino=None):
    """Corrección de cuenta, separada del traslado entre lotes del mismo punto."""
    if not _is_admin_user(usuario):
        raise LoteError('Solo administración puede cambiar la cuenta desde un lote.')
    motivo = (motivo or '').strip()
    if not motivo:
        raise LoteError('El motivo es obligatorio.')
    with transaction.atomic():
        origen_id = pago.lote_pos_id
        pago = VGPago.objects.select_for_update(of=('self',)).select_related('metodo_pago').get(pk=pago.pk)
        if pago.lote_pos_id != origen_id:
            raise LoteError(VISTA_DESACTUALIZADA)
        if not pago.lote_pos_id:
            raise LoteError('Este cobro no esta en ningun lote.')
        if pago.estado != 'completado':
            raise LoteError('Este cobro esta anulado.')
        origen = VGLotePOS.objects.select_for_update(of=('self',)).select_related('metodo_pago').get(pk=pago.lote_pos_id)
        _validar_estado_traslado(origen)
        metodo_anterior = pago.metodo_pago
        if not metodo_destino or metodo_destino.pk == metodo_anterior.pk:
            raise LoteError('Para mover al mismo punto, elige un lote y confirma la vista previa.')
        if not metodo_destino.activo:
            raise LoteError('La cuenta elegida esta desactivada.')
        VGCorreccionMetodoPago.objects.create(
            tipo='pago', registro_id=pago.id, metodo_anterior=metodo_anterior, metodo_nuevo=metodo_destino,
            motivo=motivo, creado_por=usuario, actualizado_por=usuario,
        )
        pago.metodo_pago = metodo_destino

        destino = None
        if pago.metodo_pago.es_punto_venta:
            destino = obtener_o_crear_lote_abierto(pago.metodo_pago, usuario)
        pago.lote_pos = destino
        pago.save(update_fields=['metodo_pago', 'lote_pos'])

        # El lote cerrado vuelve a sumar solo lo que le queda; si no queda nada, se anula.
        recalcular_lote(origen, forzar=True)
        hacia = (
            f'al lote #{destino.numero}' if destino
            else f'a la cuenta {pago.metodo_pago.nombre} (fuera de lotes)'
        )
        _anotar(origen, f'[{_sello()}] {_etiqueta_usuario(usuario)} saco el cobro #{pago.id} y lo paso {hacia}: {motivo}')
        if origen.estado == 'cerrado' and not _tiene_cobros(origen):
            origen.estado = 'anulado'
            _anotar(origen, 'Anulado automaticamente: se quedo sin cobros.')
        origen.actualizado_por = usuario
        origen.save(update_fields=['estado', 'notas', 'actualizado_por', 'fecha_actualizacion'])
        if destino:
            _anotar(destino, f'[{_sello()}] Recibio el cobro #{pago.id} del lote #{origen.numero}: {motivo}')
            destino.save(update_fields=['notas', 'fecha_actualizacion'])
            recalcular_lote(destino)
        return origen


def reabrir_lote(lote, usuario, motivo):
    """
    Devuelve un lote 'cerrado' a 'abierto' (por ejemplo, se cerro por error). Solo
    si NO esta acreditado, con motivo obligatorio anotado, y solo si el metodo no
    tiene ya otro lote abierto (habria dos).
    """
    motivo = (motivo or '').strip()
    if not motivo:
        raise LoteError('El motivo es obligatorio.')
    with transaction.atomic():
        lote = VGLotePOS.objects.select_for_update(of=('self',)).select_related('metodo_pago').get(pk=lote.pk)
        if lote.estado != 'cerrado':
            raise LoteError('Solo se puede reabrir un lote cerrado que aun no se ha acreditado.')
        if VGLotePOS.objects.filter(metodo_pago=lote.metodo_pago, estado='abierto').exists():
            raise LoteError('Este metodo ya tiene un lote abierto: ciérralo antes de reabrir otro.')
        _anotar(lote, f'[{_sello()}] Reabierto por {_etiqueta_usuario(usuario)}: {motivo}')
        lote.estado = 'abierto'
        lote.fecha_cierre = None
        lote.cerrado_por = None
        lote.actualizado_por = usuario
        lote.save(update_fields=['estado', 'fecha_cierre', 'cerrado_por', 'notas', 'actualizado_por', 'fecha_actualizacion'])
        recalcular_lote(lote)
        return lote


def anular_lote(lote, usuario, motivo):
    """
    Descarta un lote que aun no se acredito (motivo obligatorio anotado). Sus
    cobros no se pierden: pasan al lote abierto actual del metodo (se crea si no
    hay), asi nunca quedan cobros POS sin lote. Un lote ABIERTO solo se puede
    anular si esta vacio.
    """
    motivo = (motivo or '').strip()
    if not motivo:
        raise LoteError('El motivo es obligatorio.')
    with transaction.atomic():
        lote = VGLotePOS.objects.select_for_update(of=('self',)).select_related('metodo_pago').get(pk=lote.pk)
        if lote.estado not in ESTADOS_NO_ACREDITADOS:
            raise LoteError('Un lote acreditado ya no se puede anular: revierte la acreditacion primero.')
        pagos = list(lote.pagos.all())
        tiene_extras = lote.ingresos_extra.vigentes().exists()
        if lote.estado == 'abierto' and (tiene_extras or any(p.estado == 'completado' for p in pagos)):
            raise LoteError('Un lote abierto con cobros no se anula: ciérralo o muévele la cuenta a los cobros.')
        destino = None
        if (pagos or tiene_extras) and lote.estado == 'cerrado':
            lote.estado = 'anulado'  # libera la constraint antes de resolver el lote destino
            lote.save(update_fields=['estado'])
            destino = obtener_o_crear_lote_abierto(lote.metodo_pago, usuario)
            lote.pagos.update(lote_pos=destino)
            lote.ingresos_extra.vigentes().update(lote_pos=destino)
            recalcular_lote(destino)
        _anotar(lote, f'[{_sello()}] Anulado por {_etiqueta_usuario(usuario)}: {motivo}'
                + (f' (cobros movidos al lote #{destino.numero})' if destino else ''))
        lote.estado = 'anulado'
        lote.actualizado_por = usuario
        lote.save(update_fields=['estado', 'notas', 'actualizado_por', 'fecha_actualizacion'])
        return lote


# ---------------------------------------------------------------------------
# Backfill historico
# ---------------------------------------------------------------------------
def backfill_historico_metodo(metodo, usuario=None):
    """
    Cuando un metodo se marca como POS, sus cobros anteriores (sin lote) se agrupan
    en un VGLotePOS por dia para NO alterar los saldos que el usuario ya conoce:
    los dias que ya pasaron quedan 'acreditado' (abono = ese mismo dia, el saldo no
    cambia ni un centimo) y los de hoy entran al lote abierto actual. Idempotente:
    solo toca cobros sin lote. Devuelve cuantos lotes historicos creo.
    """
    hoy = timezone.localdate()
    pagos_por_dia = {}
    for pago in (
        VGPago.objects.filter(metodo_pago=metodo, estado='completado', lote_pos__isnull=True)
        .select_related('nota_entrega', 'factura').order_by('fecha_pago')
    ):
        pagos_por_dia.setdefault(timezone.localtime(pago.fecha_pago).date(), []).append(pago)

    creados = 0
    with transaction.atomic():
        for dia, pagos in sorted(pagos_por_dia.items()):
            if dia >= hoy:
                for pago in pagos:
                    asignar_pago_a_lote(pago, usuario)
                continue
            bruto_usd = sum((p.monto for p in pagos), Decimal('0')).quantize(SEIS_DECIMALES)
            bruto_bs = sum((monto_bs_pago(pago) or Decimal('0') for pago in pagos), Decimal('0'))
            lote = VGLotePOS.objects.create(
                numero=VGCorrelativoFiscal.siguiente(SERIE_LOTE_POS),
                metodo_pago=metodo, cuenta_bancaria=metodo.cuenta_bancaria, fecha_operacion=dia,
                fecha_cierre=pagos[-1].fecha_pago, estado='acreditado', moneda=metodo.moneda,
                monto_bruto_usd=bruto_usd, monto_bruto_sistema_bs=bruto_bs,
                fecha_abono_real=dia, fecha_acreditacion=pagos[-1].fecha_pago,
                notas='Lote generado automaticamente a partir del historico al activar el metodo como punto de venta.',
                creado_por=usuario, actualizado_por=usuario,
            )
            VGPago.objects.filter(pk__in=[p.pk for p in pagos]).update(lote_pos=lote)
            creados += 1
    return creados

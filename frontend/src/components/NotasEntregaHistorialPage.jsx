import { useCallback, useEffect, useRef, useState } from 'react';
import ConfirmModal from './ConfirmModal';
import MoneyInput from './MoneyInput';
import useExchangeRate from '../hooks/useExchangeRate';
import { formatBs, formatBsRaw, formatMontoDocumento } from '../utils/currency';
import { RangoFechas } from './FiltroFechas';

function getCookie(name) {
  const all = `; ${document.cookie}`;
  const parts = all.split(`; ${name}=`);
  if (parts.length === 2) {
    return parts.pop().split(';').shift();
  }
  return '';
}

function hoyISO() {
  const now = new Date();
  const offsetMs = now.getTimezoneOffset() * 60000;
  return new Date(now.getTime() - offsetMs).toISOString().slice(0, 10);
}

function estadoLabel(estado) {
  if (estado === 'pendiente_pago') return 'Pendiente';
  if (estado === 'abonada_parcial') return 'Abonada';
  if (estado === 'pagada') return 'Pagada';
  if (estado === 'anulada') return 'Anulada';
  return estado;
}

// Cuando la cajera no escribe una referencia (pago en efectivo, o el metodo no
// la exige), el backend igual guarda una autogenerada (COBRO-.../ABONO-...)
// para que el pago nunca quede sin referencia — esa no es información útil
// para mostrarle a nadie, así que se filtra acá.
function esReferenciaAutogenerada(referencia) {
  return /^(COBRO|ABONO)-\d{14}-\d+$/.test(referencia || '');
}

const NOTAS_POR_PAGINA = 30;

const formatoNumero = new Intl.NumberFormat('es-VE', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const fmt = (valor) => formatoNumero.format(Number(valor) || 0);

// Lo que implica una inicial para un cobro con Cashea: cuánto es en dólares y cuánto financia Cashea.
function resumenCobroCashea(nota, metodo, montoAbono) {
  const inicialNum = Number(montoAbono) > 0 ? Number(montoAbono) : 0;
  const esBs = metodo ? metodo.moneda === 'VES' : false;
  const tasa = Number(nota.tasa_cobro_vigente) > 0 ? Number(nota.tasa_cobro_vigente) : null;
  const inicialUsd = esBs ? (tasa ? inicialNum / tasa : null) : inicialNum;
  const saldoUsd = Number(nota.saldo_pendiente);
  return { inicialNum, inicialUsd, esBs, tasa, financiaUsd: inicialUsd === null ? null : saldoUsd - inicialUsd };
}

// El monto de la inicial de un cobro ya registrado, en la moneda de su método (Bs o $), como texto limpio.
function montoEnMonedaDelMetodo(pago) {
  if (!pago) {
    return '';
  }
  if (pago.monto_bs != null) {
    return Number(pago.monto_bs).toFixed(2);
  }
  const monto = Number(pago.monto);
  const tasa = Number(pago.tasa_cambio_referencia);
  return (pago.moneda === 'VES' && tasa > 0 ? monto * tasa : monto).toFixed(2);
}

function etiquetaMetodo(metodo) {
  return `${metodo.nombre} (${metodo.moneda === 'VES' ? 'Bs' : '$'})`;
}

function formatFechaHoraLocal(iso) {
  return new Date(iso).toLocaleString('es-VE', {
    day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit',
  });
}

const MOTIVOS_DEVOLUCION = [
  { valor: 'calidad_plato', etiqueta: 'Calidad del plato' },
  { valor: 'error_mesero', etiqueta: 'Error de mesero / toma de pedido' },
  { valor: 'cliente_cambio', etiqueta: 'Cliente cambió de opinión' },
  { valor: 'error_cobro', etiqueta: 'Error en el cobro' },
  { valor: 'otro', etiqueta: 'Otro' },
];

// "Por qué se anuló" (motivo) y "qué pasa con el dinero" (tipo de resolución)
// son preguntas independientes — ver revertir_y_reabrir_pedido en
// devoluciones_views.py. Solo 'reembolso' descuenta del banco/caja.
const TIPOS_RESOLUCION_DEVOLUCION = [
  { valor: 'reembolso', etiqueta: 'Reembolso — se le devuelve el dinero al cliente', ayuda: 'Sale plata del banco/caja. No se reabre ningún pedido.' },
  { valor: 'canje_item', etiqueta: 'Canje de un ítem — solo se cambia un plato', ayuda: 'El resto de la nota sigue igual (no se anula ni se cancela nada más). Solo se marca merma de ese plato y armas su reemplazo.' },
  { valor: 'canje', etiqueta: 'Canje de toda la cuenta — se lleva otros platos por el mismo valor', ayuda: 'Anula la nota completa (todos los platos quedan como merma). Úsalo solo si el cliente devuelve TODO el pedido, no un ítem suelto.' },
  { valor: 'credito_futuro', etiqueta: 'Crédito — queda a favor para una próxima compra', ayuda: 'El dinero se queda, no se reabre nada hoy. Requiere que el pedido tenga un cliente identificado.' },
  { valor: 'ajuste_parcial', etiqueta: 'Ajuste parcial — se baja el monto sin anular nada', ayuda: 'La nota NO se anula: solo se le reduce el total y el saldo pendiente por el monto del ajuste (ej. medio plato dañado, cliente pagó de menos y ya se fue).' },
];

function NotasEntregaHistorialPage({ isMobile, onBack, embedded = false, refreshToken, onArmarCanje }) {
  const tasaCambio = useExchangeRate();

  // Notas viejas en bolívares: solo Bs. Notas sin cobrar: "$X · Bs Y" (la
  // excepción de "una sola moneda por documento"). Notas pagadas: solo $.
  const montoNota = (valorUsd, nota, esSaldo = false) => {
    if (nota.moneda === 'VES') {
      return formatMontoDocumento(valorUsd, 'VES', nota.tasa_cambio_referencia || tasaCambio);
    }
    const usd = `$${Number(valorUsd).toFixed(2)}`;
    if (['pagada', 'anulada'].includes(nota.estado)) {
      return usd;
    }
    const tasa = esSaldo
      ? (nota.tasa_cobro_vigente || nota.tasa_cambio_referencia || tasaCambio)
      : (nota.tasa_cambio_referencia || nota.tasa_cobro_vigente || tasaCambio);
    const bs = formatBs(valorUsd, tasa);
    return bs ? `${usd} · ${bs}` : usd;
  };
  const [desde, setDesde] = useState(hoyISO);
  const [hasta, setHasta] = useState(hoyISO);
  const [notas, setNotas] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [reprintingId, setReprintingId] = useState(null);
  const [reprintingPagoId, setReprintingPagoId] = useState(null);
  const [feedback, setFeedback] = useState('');
  const [feedbackType, setFeedbackType] = useState('success');

  const [selectedNotaId, setSelectedNotaId] = useState(null);
  const [notaDetalle, setNotaDetalle] = useState(null);
  const [loadingDetalle, setLoadingDetalle] = useState(false);
  const [metodosPago, setMetodosPago] = useState([]);
  const [montoAbono, setMontoAbono] = useState('');
  const [metodoAbono, setMetodoAbono] = useState('');
  const [referenciaAbono, setReferenciaAbono] = useState('');
  // Venta con Cashea: la inicial se cobra con un método real y lo que falte de
  // la nota se registra solo contra Cashea (ver nota_entrega_abono_view).
  const [usarCashea, setUsarCashea] = useState(false);
  const [ordenCashea, setOrdenCashea] = useState('');
  const [filtroEstado, setFiltroEstado] = useState('todas');
  const [busquedaCodigo, setBusquedaCodigo] = useState('');
  const [paginaActual, setPaginaActual] = useState(1);
  const [savingAbono, setSavingAbono] = useState(false);
  const [confirmCambioMetodo, setConfirmCambioMetodo] = useState(null); // { metodo_anterior, metodo_nuevo, message }
  // Largo habitual de la orden de Cashea y si esta persona puede cambiar la inicial de un cobro ya registrado.
  const [ordenDigitos, setOrdenDigitos] = useState(0);
  const [puedeCorregirDinero, setPuedeCorregirDinero] = useState(false);
  // Resumen que se confirma antes de registrar un cobro con Cashea.
  const [confirmCobroCashea, setConfirmCobroCashea] = useState(null);
  // Corrección de un cobro con Cashea ya registrado (todavía sin liquidar).
  const [correccion, setCorreccion] = useState(null);
  const [confirmCorreccion, setConfirmCorreccion] = useState(false);
  const [savingCorreccion, setSavingCorreccion] = useState(false);

  const [devolucionOpen, setDevolucionOpen] = useState(false);
  const [devolucionMotivo, setDevolucionMotivo] = useState(MOTIVOS_DEVOLUCION[0].valor);
  const [devolucionTipoResolucion, setDevolucionTipoResolucion] = useState(TIPOS_RESOLUCION_DEVOLUCION[0].valor);
  const [devolucionMontoAjuste, setDevolucionMontoAjuste] = useState('');
  // Saldar el saldo pendiente completo usa documento.saldo_pendiente tal cual
  // (ya en dólares) en vez de convertir un monto en Bs escrito a mano — es la
  // única forma de dejar la nota en exactamente $0.00 sin arrastrar el
  // redondeo de la conversión (reportado 2026-09: un ajuste en Bs dejaba el
  // total un par de bolívares desfasado del monto que el cliente pagó).
  const [devolucionSaldarCompleto, setDevolucionSaldarCompleto] = useState(false);
  const [devolucionItemId, setDevolucionItemId] = useState('');
  const [devolucionDetalle, setDevolucionDetalle] = useState('');
  const [devolucionUser, setDevolucionUser] = useState('');
  const [devolucionPass, setDevolucionPass] = useState('');
  const [devolucionSaving, setDevolucionSaving] = useState(false);
  const [devolucionError, setDevolucionError] = useState('');
  const [anulacionCobro, setAnulacionCobro] = useState(null);
  const [autorizacionCobro, setAutorizacionCobro] = useState({ usuario: '', clave: '' });
  const [anulandoCobro, setAnulandoCobro] = useState(false);
  const [errorAnulacionCobro, setErrorAnulacionCobro] = useState('');
  // Cuando la devolución es un canje, queda pendiente armar el plato de
  // reemplazo (ver onArmarCanje) — se recuerda acá para mostrar el botón
  // justo después de confirmar, sin tener que ir a buscar la NC al reporte.
  const [canjePendiente, setCanjePendiente] = useState(null); // { notaCreditoId, codigo }

  // Ver DETAIL_STICKY_TOP más abajo: mide el placeholder y decide si el panel
  // de detalle/abono pasa a `position: fixed` para seguir el scroll.
  const detailPlaceholderRef = useRef(null);
  const detailPanelRef = useRef(null);
  const lastPanelHeightRef = useRef(200);
  const [detailFixed, setDetailFixed] = useState(false);
  const [detailFixedRect, setDetailFixedRect] = useState({ left: 0, width: 0 });

  const fetchNotas = useCallback(async (desdeBuscado, hastaBuscado) => {
    setLoading(true);
    try {
      const params = new URLSearchParams();
      if (desdeBuscado) {
        params.set('desde', desdeBuscado);
      }
      if (hastaBuscado) {
        params.set('hasta', hastaBuscado);
      }
      const response = await fetch(`/api/notas-entrega/?${params.toString()}`, { credentials: 'include', cache: 'no-store' });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.ok) {
        setError(data.message || 'No se pudieron cargar las notas de entrega.');
        return;
      }
      setNotas(Array.isArray(data.notas_entrega) ? data.notas_entrega : []);
      setError('');
    } catch (requestError) {
      setError('Error de red al cargar las notas de entrega.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchNotas(desde, hasta);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refreshToken]);

  useEffect(() => {
    const loadMetodosPago = async () => {
      try {
        const response = await fetch('/api/metodos-pago/', { credentials: 'include', cache: 'no-store' });
        const data = await response.json().catch(() => ({}));
        if (response.ok && data.ok) {
          setMetodosPago(Array.isArray(data.metodos_pago) ? data.metodos_pago : []);
          setOrdenDigitos(Number(data.cashea_orden_digitos) || 0);
          setPuedeCorregirDinero(Boolean(data.puede_corregir_cashea_dinero));
        }
      } catch (requestError) {
        // El selector queda vacio si falla.
      }
    };
    loadMetodosPago();
  }, []);

  const handleBuscar = (event) => {
    event.preventDefault();
    if (desde && hasta && desde > hasta) {
      setError('"Desde" no puede ser posterior a "Hasta".');
      return;
    }
    fetchNotas(desde, hasta);
  };

  const fetchNotaDetalle = useCallback(async (notaId) => {
    setLoadingDetalle(true);
    try {
      const response = await fetch(`/api/notas-entrega/${notaId}/`, { credentials: 'include', cache: 'no-store' });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.ok) {
        setFeedbackType('error');
        setFeedback(data.message || 'No se pudo cargar el detalle de la nota de entrega.');
        return;
      }
      setNotaDetalle(data.nota_entrega);
    } catch (requestError) {
      setFeedbackType('error');
      setFeedback('Error de red al cargar el detalle de la nota de entrega.');
    } finally {
      setLoadingDetalle(false);
    }
  }, []);

  const handleSelectNota = (nota) => {
    setFeedback('');
    setMontoAbono('');
    setReferenciaAbono('');
    setMetodoAbono('');
    setUsarCashea(false);
    setOrdenCashea('');
    setSelectedNotaId(nota.id);
    fetchNotaDetalle(nota.id);
  };

  const handleReimprimir = async (nota) => {
    setReprintingId(nota.id);
    setFeedback('');
    try {
      const response = await fetch(`/api/notas-entrega/${nota.id}/reimprimir/`, {
        method: 'POST',
        headers: { 'X-CSRFToken': getCookie('csrftoken') || '' },
        credentials: 'include',
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.ok) {
        setFeedbackType('error');
        setFeedback(data.message || 'No se pudo reimprimir la nota de entrega.');
        return;
      }
      setFeedbackType('success');
      setFeedback(data.message || `Nota de entrega ${nota.codigo} reenviada a la impresora.`);
    } catch (requestError) {
      setFeedbackType('error');
      setFeedback('Error de red al reimprimir la nota de entrega.');
    } finally {
      setReprintingId(null);
    }
  };

  const handleReimprimirCobro = async (pago) => {
    if (!selectedNotaId) {
      return;
    }
    setReprintingPagoId(pago.id);
    setFeedback('');
    try {
      const response = await fetch(`/api/notas-entrega/${selectedNotaId}/abonos/${pago.id}/reimprimir/`, {
        method: 'POST',
        headers: { 'X-CSRFToken': getCookie('csrftoken') || '' },
        credentials: 'include',
      });
      const data = await response.json().catch(() => ({}));
      setFeedbackType(response.ok && data.ok ? 'success' : 'error');
      setFeedback(data.message || (response.ok ? 'Nota de cobro reenviada a la impresora.' : 'No se pudo reimprimir la nota de cobro.'));
    } catch (requestError) {
      setFeedbackType('error');
      setFeedback('Error de red al reimprimir la nota de cobro.');
    } finally {
      setReprintingPagoId(null);
    }
  };

  const enviarAbono = async (metodoPagoId, confirmarCambioMetodo = false, ordenAtipica = false) => {
    const response = await fetch(`/api/notas-entrega/${selectedNotaId}/abonos/`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCookie('csrftoken') || '' },
      credentials: 'include',
      body: JSON.stringify({
        monto: montoAbono,
        metodo_pago_id: metodoPagoId,
        referencia: referenciaAbono.trim(),
        confirmar_cambio_metodo: confirmarCambioMetodo,
        ...(usarCashea ? { cashea_orden: ordenCashea.trim(), confirmar_orden_atipica: ordenAtipica } : {}),
      }),
    });
    return { response, data: await response.json().catch(() => ({})) };
  };

  // Mensaje posterior al cobro: número de cobro, monto en la moneda real,
  // saldo restante en esa misma moneda y si salió o no el ticket.
  const describirCobro = (data, cuentaCambiada = false) => {
    const pago = data.pago;
    const esBs = pago.moneda === 'VES' && pago.tasa_cambio_referencia;
    const enMoneda = (usd) => (esBs ? formatBs(usd, pago.tasa_cambio_referencia) : `$${Number(usd).toFixed(2)}`);
    const montoPagado = pago.monto_bs != null ? formatBsRaw(pago.monto_bs) : enMoneda(pago.monto);
    const saldo = Number(pago.saldo_posterior ?? data.nota_entrega.saldo_pendiente);
    const saldoTexto = saldo > 0.005 ? `Saldo pendiente: ${enMoneda(saldo)}.` : 'Nota de entrega saldada.';
    const impresion = data.impreso
      ? 'Nota de cobro impresa.'
      : `No se imprimió${data.motivo_no_impreso ? ` (${data.motivo_no_impreso})` : ''}. Puedes reimprimirla desde la lista de cobros.`;
    if (data.pago_cashea) {
      const cashea = data.pago_cashea;
      const hayInicial = pago.id !== cashea.id;
      const codigos = [hayInicial ? pago.codigo_cobro : null, cashea.codigo_cobro].filter(Boolean).join(' y ');
      const partes = [];
      if (hayInicial) {
        partes.push(`Inicial ${montoPagado} con ${pago.metodo_pago}`);
      }
      partes.push(`Cashea financia $${Number(cashea.monto).toFixed(2)} (orden ${cashea.referencia})`);
      return `Cobro ${codigos} registrado: ${partes.join('. ')}. Nota de entrega saldada. ${impresion}`.replace(/\s+/g, ' ');
    }
    return `Cobro ${pago.codigo_cobro || ''} registrado${cuentaCambiada ? ' (cuenta cambiada)' : ''}: ${montoPagado} con ${pago.metodo_pago}. ${saldoTexto} ${impresion}`.replace(/\s+/g, ' ');
  };

  const aplicarCobroRegistrado = async (data, cuentaCambiada) => {
    setFeedbackType(data.impreso ? 'success' : 'warning');
    setFeedback(describirCobro(data, cuentaCambiada));
    setNotaDetalle(data.nota_entrega);
    setMontoAbono('');
    setReferenciaAbono('');
    setMetodoAbono('');
    setUsarCashea(false);
    setOrdenCashea('');
    await fetchNotas(desde, hasta);
  };

  const handleRegistrarAbono = async (event) => {
    event.preventDefault();
    if (!selectedNotaId) {
      return;
    }
    const metodoPagoId = metodoAbono;
    // Con Cashea la inicial es opcional (0% de inicial): sin monto todo el
    // saldo va a Cashea y no hace falta método.
    const hayInicial = Number(montoAbono) > 0;
    if (usarCashea && !/^\d+$/.test(ordenCashea.trim())) {
      setFeedbackType('error');
      setFeedback('Indica el número de orden de Cashea (solo números).');
      return;
    }
    if (!usarCashea || hayInicial) {
      if (!metodoPagoId) {
        setFeedbackType('error');
        setFeedback(usarCashea
          ? 'Selecciona el método donde cayó la inicial del cliente.'
          : 'Selecciona el método de pago con el que se cobra.');
        return;
      }
      if (!hayInicial) {
        setFeedbackType('error');
        setFeedback('Indica el monto a cobrar.');
        return;
      }
    }
    const metodo = metodosPago.find((item) => item.id === metodoPagoId);
    if (hayInicial && metodo && metodo.moneda === 'VES' && !(Number(notaDetalle?.tasa_cobro_vigente) > 0)) {
      setFeedbackType('error');
      setFeedback('No hay tasa de cambio disponible para cobrar en bolívares.');
      return;
    }
    if (hayInicial && metodo && !metodo.es_efectivo && !referenciaAbono.trim()) {
      setFeedbackType('error');
      setFeedback(`Indica el número de referencia del pago por ${metodo.nombre}.`);
      return;
    }

    // Un cobro con Cashea compromete dinero de varias semanas: se muestra un resumen para confirmar.
    if (usarCashea) {
      const resumen = resumenCobroCashea(notaDetalle, metodo, montoAbono);
      const orden = ordenCashea.trim();
      setConfirmCobroCashea({
        codigo: notaDetalle.codigo,
        totalUsd: Number(notaDetalle.total),
        orden,
        ordenAtipica: ordenDigitos > 0 && orden.length !== ordenDigitos,
        inicialTexto: hayInicial
          ? `${resumen.esBs ? 'Bs ' : '$'}${fmt(resumen.inicialNum)}${resumen.esBs && resumen.inicialUsd !== null ? ` (≈ $${fmt(resumen.inicialUsd)})` : ''} con ${metodo.nombre}${referenciaAbono.trim() ? `, ref. ${referenciaAbono.trim()}` : ''}`
          : 'Sin inicial: todo lo financia Cashea',
        financiaUsd: resumen.financiaUsd,
      });
      return;
    }
    await registrarAbono(metodoPagoId);
  };

  const registrarAbono = async (metodoPagoId, ordenAtipica = false) => {
    setSavingAbono(true);
    setFeedback('');
    try {
      const { response, data } = await enviarAbono(metodoPagoId, false, ordenAtipica);
      if (!response.ok || !data.ok) {
        // Ya hay cobros con otra cuenta: el backend pide confirmación explícita
        // antes de mover la plata (ver nota_entrega_abono_view).
        if (data.requiere_confirmacion) {
          setConfirmCambioMetodo({ metodoPagoId, message: data.message, ordenAtipica });
          return;
        }
        setFeedbackType('error');
        setFeedback(data.message || 'No se pudo registrar el cobro.');
        return;
      }
      await aplicarCobroRegistrado(data, false);
    } catch (requestError) {
      setFeedbackType('error');
      setFeedback('Error de red al registrar el cobro.');
    } finally {
      setSavingAbono(false);
      setConfirmCobroCashea(null);
    }
  };

  const handleConfirmarCambioMetodo = async () => {
    if (!confirmCambioMetodo) {
      return;
    }
    setSavingAbono(true);
    try {
      const { response, data } = await enviarAbono(confirmCambioMetodo.metodoPagoId, true, Boolean(confirmCambioMetodo.ordenAtipica));
      if (!response.ok || !data.ok) {
        setFeedbackType('error');
        setFeedback(data.message || 'No se pudo registrar el cobro.');
        return;
      }
      await aplicarCobroRegistrado(data, true);
    } catch (requestError) {
      setFeedbackType('error');
      setFeedback('Error de red al registrar el cobro.');
    } finally {
      setSavingAbono(false);
      setConfirmCambioMetodo(null);
    }
  };

  const abrirCorreccion = (pagoCashea) => {
    const inicial = pagoCashea.inicial_pago_id
      ? (notaDetalle?.pagos || []).find((pago) => pago.id === pagoCashea.inicial_pago_id) || null
      : null;
    setCorreccion({
      pagoCashea,
      inicial,
      orden: pagoCashea.referencia || '',
      metodoId: inicial ? inicial.metodo_pago_id : '',
      monto: montoEnMonedaDelMetodo(inicial),
      referencia: inicial && !esReferenciaAutogenerada(inicial.referencia) ? inicial.referencia : '',
      motivo: '',
      error: '',
    });
  };

  const actualizarCorreccion = (cambios) => setCorreccion((actual) => ({ ...actual, ...cambios, error: '' }));

  // Qué cambia respecto al cobro que está registrado: solo la orden, o también el dinero de la inicial.
  const cambiosDeLaCorreccion = () => {
    if (!correccion) {
      return { ordenCambia: false, dineroCambia: false };
    }
    const { inicial } = correccion;
    const montoNuevo = Number(correccion.monto) > 0 ? Number(correccion.monto) : 0;
    const hayInicialNueva = montoNuevo > 0;
    let dineroCambia;
    if (Boolean(inicial) !== hayInicialNueva) {
      dineroCambia = true;
    } else if (!inicial) {
      dineroCambia = false;
    } else {
      dineroCambia = Number(correccion.metodoId) !== inicial.metodo_pago_id
        || Math.abs(montoNuevo - Number(montoEnMonedaDelMetodo(inicial))) > 0.01
        || Boolean(correccion.referencia.trim() && correccion.referencia.trim() !== (esReferenciaAutogenerada(inicial.referencia) ? '' : inicial.referencia));
    }
    return { ordenCambia: correccion.orden.trim() !== (correccion.pagoCashea.referencia || ''), dineroCambia };
  };

  const handlePedirConfirmacionCorreccion = (event) => {
    event.preventDefault();
    const orden = correccion.orden.trim();
    if (!/^\d+$/.test(orden)) {
      actualizarCorreccion({ error: 'Indica el número de orden de Cashea (solo números).' });
      return;
    }
    const { ordenCambia, dineroCambia } = cambiosDeLaCorreccion();
    if (!ordenCambia && !dineroCambia) {
      actualizarCorreccion({ error: 'No cambiaste nada: modifica la orden o la inicial.' });
      return;
    }
    const metodoInicial = metodosPago.find((item) => item.id === Number(correccion.metodoId));
    if (Number(correccion.monto) > 0) {
      if (!metodoInicial) {
        actualizarCorreccion({ error: 'Selecciona el método donde cayó la inicial.' });
        return;
      }
      if (!metodoInicial.es_efectivo && !correccion.referencia.trim()) {
        actualizarCorreccion({ error: `Indica el número de referencia del pago por ${metodoInicial.nombre}.` });
        return;
      }
    }
    if (correccion.motivo.trim().length < 3) {
      actualizarCorreccion({ error: 'Indica el motivo de la corrección.' });
      return;
    }
    setConfirmCorreccion(true);
  };

  const handleGuardarCorreccion = async () => {
    const orden = correccion.orden.trim();
    setSavingCorreccion(true);
    try {
      const response = await fetch(`/api/notas-entrega/${selectedNotaId}/cashea/corregir/`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCookie('csrftoken') || '' },
        credentials: 'include',
        body: JSON.stringify({
          cashea_orden: orden,
          monto: Number(correccion.monto) > 0 ? correccion.monto : '',
          metodo_pago_id: correccion.metodoId || '',
          referencia: correccion.referencia.trim(),
          motivo: correccion.motivo.trim(),
          // Ya se le mostró el aviso del largo en la confirmación.
          confirmar_orden_atipica: true,
        }),
      });
      const data = await response.json().catch(() => ({}));
      setConfirmCorreccion(false);
      if (!response.ok || !data.ok) {
        actualizarCorreccion({ error: data.message || 'No se pudo corregir el cobro.' });
        return;
      }
      setCorreccion(null);
      setFeedbackType('success');
      setFeedback(data.message || 'Cobro corregido.');
      if (data.nota_entrega) {
        setNotaDetalle(data.nota_entrega);
      }
      await fetchNotas(desde, hasta);
    } catch (requestError) {
      setConfirmCorreccion(false);
      actualizarCorreccion({ error: 'Error de red al corregir el cobro.' });
    } finally {
      setSavingCorreccion(false);
    }
  };

  const handleAbrirDevolucion = () => {
    setDevolucionMotivo(MOTIVOS_DEVOLUCION[0].valor);
    setDevolucionTipoResolucion(TIPOS_RESOLUCION_DEVOLUCION[0].valor);
    setDevolucionMontoAjuste('');
    setDevolucionSaldarCompleto(false);
    setDevolucionItemId('');
    setDevolucionDetalle('');
    setDevolucionUser('');
    setDevolucionPass('');
    setDevolucionError('');
    setCanjePendiente(null);
    setDevolucionOpen(true);
  };

  const montoCobro = (pago) => pago.monto_bs != null
    ? formatBsRaw(pago.monto_bs)
    : formatMontoDocumento(pago.monto, pago.moneda, pago.tasa_cambio_referencia || tasaCambio);

  const abrirAnulacionCobro = (pago) => {
    const vinculado = notaDetalle.pagos.find(
      (otro) => otro.id === pago.inicial_pago_id || otro.inicial_pago_id === pago.id,
    );
    setAutorizacionCobro({ usuario: '', clave: '' });
    setErrorAnulacionCobro('');
    setAnulacionCobro({ pago, vinculado, notaId: notaDetalle.id });
  };

  const confirmarAnulacionCobro = async () => {
    if (anulandoCobro) return;
    const { notaId, pago } = anulacionCobro;
    setAnulandoCobro(true);
    setErrorAnulacionCobro('');
    try {
      const response = await fetch(`/api/notas-entrega/${notaId}/abonos/${pago.id}/anular/`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCookie('csrftoken') },
        credentials: 'include',
        body: JSON.stringify({
          autorizador_username: autorizacionCobro.usuario.trim(),
          autorizador_password: autorizacionCobro.clave,
        }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.ok) {
        setErrorAnulacionCobro(data.message || 'No se pudo anular el cobro.');
        return;
      }
      setAnulacionCobro(null);
      setAutorizacionCobro({ usuario: '', clave: '' });
      setNotaDetalle(data.nota_entrega);
      setMontoAbono('');
      setReferenciaAbono('');
      setFeedbackType('success');
      setFeedback(data.message);
      await fetchNotas(desde, hasta);
    } catch {
      setErrorAnulacionCobro('Error de red al anular el cobro.');
    } finally {
      setAnulandoCobro(false);
    }
  };

  const handleConfirmarDevolucion = async (event) => {
    event.preventDefault();
    if (!selectedNotaId) {
      return;
    }
    if (!devolucionUser.trim() || !devolucionPass) {
      setDevolucionError('El Gerente/Supervisor debe indicar su usuario y contraseña.');
      return;
    }
    if (devolucionTipoResolucion === 'ajuste_parcial' && !devolucionSaldarCompleto && !(Number(devolucionMontoAjuste) > 0)) {
      setDevolucionError('Indica el monto del ajuste (debe ser mayor a cero) o marca "Saldar completo".');
      return;
    }
    if (devolucionTipoResolucion === 'canje_item' && !devolucionItemId) {
      setDevolucionError('Selecciona el ítem a cambiar.');
      return;
    }
    setDevolucionSaving(true);
    setDevolucionError('');
    try {
      const response = await fetch('/api/devoluciones/', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCookie('csrftoken') || '' },
        credentials: 'include',
        body: JSON.stringify({
          documento_tipo: 'nota_entrega',
          documento_id: selectedNotaId,
          motivo: devolucionMotivo,
          motivo_detalle: devolucionDetalle.trim(),
          tipo_resolucion: devolucionTipoResolucion,
          saldar_completo: ['ajuste_parcial', 'canje_item'].includes(devolucionTipoResolucion) ? devolucionSaldarCompleto : undefined,
          monto_ajuste: ['ajuste_parcial', 'canje_item'].includes(devolucionTipoResolucion) && !devolucionSaldarCompleto
            ? devolucionMontoAjuste
            : undefined,
          detalle_pedido_id: devolucionTipoResolucion === 'canje_item' ? devolucionItemId : undefined,
          autorizador_username: devolucionUser.trim(),
          autorizador_password: devolucionPass,
        }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.ok) {
        setDevolucionError(data.message || 'No se pudo registrar la devolución.');
        return;
      }
      setDevolucionOpen(false);
      setFeedbackType('success');
      const detalleResultado = devolucionTipoResolucion === 'ajuste_parcial'
        ? `nuevo total $${Number(data.documento_nuevo_total).toFixed(2)}, saldo pendiente $${Number(data.documento_nuevo_saldo_pendiente).toFixed(2)}.`
        : devolucionTipoResolucion === 'canje_item'
          ? `nuevo total $${Number(data.documento_nuevo_total).toFixed(2)} — falta armar el plato de cambio.`
          : data.credito_generado
            ? `crédito de $${Number(data.credito_generado.saldo_disponible).toFixed(2)} a favor del cliente.`
            : devolucionTipoResolucion === 'canje'
              ? 'falta armar el plato de cambio.'
              : 'el cliente ya se fue con su reembolso.';
      setFeedback(`${data.message} — ${detalleResultado}`);
      setCanjePendiente(
        ['canje', 'canje_item'].includes(devolucionTipoResolucion)
          ? { notaCreditoId: data.nota_credito.id, codigo: data.nota_credito.codigo }
          : null,
      );
      await fetchNotas(desde, hasta);
      await fetchNotaDetalle(selectedNotaId);
    } catch (requestError) {
      setDevolucionError('Error de red al registrar la devolución.');
    } finally {
      setDevolucionSaving(false);
    }
  };

  const busquedaCodigoTerm = busquedaCodigo.trim().toLowerCase();
  const notasFiltradas = notas.filter((nota) => {
    if (filtroEstado === 'pendientes' && ['pagada', 'anulada'].includes(nota.estado)) return false;
    if (filtroEstado === 'pagadas' && nota.estado !== 'pagada') return false;
    if (busquedaCodigoTerm && !(nota.codigo || '').toLowerCase().includes(busquedaCodigoTerm)) return false;
    return true;
  });

  // 30 tarjetas por página (en vez de todo el historial de una vez) para no
  // obligar a la cajera a hacer scroll infinito buscando una nota — ver
  // totalPaginas/flechas de navegación más abajo.
  const totalPaginas = Math.max(1, Math.ceil(notasFiltradas.length / NOTAS_POR_PAGINA));
  const paginaSegura = Math.min(paginaActual, totalPaginas);
  const notasPagina = notasFiltradas.slice(
    (paginaSegura - 1) * NOTAS_POR_PAGINA,
    paginaSegura * NOTAS_POR_PAGINA,
  );

  useEffect(() => {
    setPaginaActual(1);
  }, [filtroEstado, busquedaCodigo, notas]);

  useEffect(() => {
    const medir = () => {
      if (!detailPlaceholderRef.current) return;
      if (!detailFixed && detailPanelRef.current) {
        lastPanelHeightRef.current = detailPanelRef.current.getBoundingClientRect().height;
      }
      const rect = detailPlaceholderRef.current.getBoundingClientRect();
      setDetailFixed(rect.top < DETAIL_STICKY_TOP);
      setDetailFixedRect({ left: rect.left, width: rect.width });
    };
    medir();
    window.addEventListener('scroll', medir, { passive: true });
    window.addEventListener('resize', medir);
    return () => {
      window.removeEventListener('scroll', medir);
      window.removeEventListener('resize', medir);
    };
    // Se vuelve a medir cuando cambia el contenido del panel (selección de
    // nota, detalle cargado, o la página de la lista) porque eso cambia su
    // alto y, por lo tanto, en qué punto del scroll debería engancharse.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedNotaId, notaDetalle, notasPagina.length, isMobile]);

  return (
    <section style={containerStyle(isMobile, embedded)}>
      {!embedded ? (
        <div style={headerWrapStyle(isMobile)}>
          <div>
            <div style={eyebrowStyle}>Contabilidad</div>
            <h2 style={titleStyle(isMobile)}>Historial de notas de entrega</h2>
          </div>
          <button type="button" onClick={onBack} style={backButtonStyle(isMobile)}>
            Volver
          </button>
        </div>
      ) : (
        <div style={embeddedHeaderStyle}>Historial de notas de entrega · Abonos y reimpresión</div>
      )}

      <form onSubmit={handleBuscar} style={buscadorFormStyle(isMobile)}>
        <RangoFechas
          desde={desde}
          hasta={hasta}
          onChange={(rango) => { setDesde(rango.desde); setHasta(rango.hasta); }}
          max={null}
        />
        <button type="submit" style={secondaryButtonStyle} disabled={loading}>
          {loading ? 'Buscando...' : 'Buscar'}
        </button>
        <label style={dateFieldStyle}>
          <span style={dateLabelStyle}>Estado</span>
          <select
            value={filtroEstado}
            onChange={(event) => setFiltroEstado(event.target.value)}
            style={inputStyle}
            className="admin-dark-select"
          >
            <option value="todas">Todas</option>
            <option value="pendientes">Pendientes</option>
            <option value="pagadas">Pagadas</option>
          </select>
        </label>
        <label style={dateFieldStyle}>
          <span style={dateLabelStyle}>Nº de nota</span>
          <input
            type="text"
            value={busquedaCodigo}
            onChange={(event) => setBusquedaCodigo(event.target.value)}
            placeholder="Ej: 00000064"
            style={inputStyle}
          />
        </label>
      </form>

      {feedback ? <div style={feedbackStyle(feedbackType)}>{feedback}</div> : null}

      {canjePendiente && onArmarCanje ? (
        <div style={feedbackStyle('success')}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <span>{canjePendiente.codigo}: falta armar el plato de cambio para poder entregárselo al cliente.</span>
            <button
              type="button"
              onClick={() => {
                onArmarCanje({ notaCreditoId: canjePendiente.notaCreditoId, cliente: '' });
                setCanjePendiente(null);
              }}
              style={devolucionButtonStyle}
            >
              Armar plato de cambio
            </button>
          </div>
        </div>
      ) : null}

      {loading ? <div style={emptyStateStyle}>Cargando notas de entrega...</div> : null}
      {!loading && error ? <div style={errorStyle}>{error}</div> : null}
      {!loading && !error && notas.length === 0 ? (
        <div style={emptyStateStyle}>No hay notas de entrega registradas en ese rango de fechas.</div>
      ) : null}
      {!loading && !error && notas.length > 0 && notasFiltradas.length === 0 ? (
        <div style={emptyStateStyle}>
          {busquedaCodigoTerm
            ? `No hay ninguna nota de entrega que coincida con "${busquedaCodigo}".`
            : `No hay notas de entrega ${filtroEstado === 'pendientes' ? 'pendientes' : 'pagadas'} en ese rango de fechas.`}
        </div>
      ) : null}

      {!loading && !error && notasFiltradas.length > 0 ? (
        <div style={layoutStyle(isMobile)}>
          <div style={listColumnStyle}>
            <div style={listStyle}>
            {notasPagina.map((nota) => (
              <div key={nota.id} style={notaRowStyle(selectedNotaId === nota.id)}>
                <div style={{ display: 'grid', gap: 2 }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, alignItems: 'center' }}>
                    <span style={{ color: 'var(--vg-text-strong)', fontWeight: 700 }}>Nota de entrega {nota.codigo}</span>
                    <span style={estadoBadgeStyle(nota.estado)}>{estadoLabel(nota.estado)}</span>
                  </div>
                  <div style={{ color: 'var(--vg-f-d2c4c4)', fontSize: 13 }}>
                    {nota.cliente ? `${nota.cliente.nombre_completo} · ` : ''}
                    {new Date(nota.fecha_emision).toLocaleString('es-VE', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })}
                    {' · '}
                    {nota.pedidos.length} pedido(s)
                    {nota.moneda === 'VES' && nota.referencia && !esReferenciaAutogenerada(nota.referencia) ? ` · Ref: ${nota.referencia}` : ''}
                  </div>
                  <div style={{ color: 'var(--vg-f-ffcf7d)', fontWeight: 700 }}>
                    Total: {montoNota(nota.total, nota)}
                  </div>
                  {Number(nota.descuento_monto) > 0 ? (
                    <div style={{ color: 'var(--vg-f-9fd8ff)', fontSize: 12.5 }} title={nota.descuento_motivo}>
                      Descuento aplicado: -${Number(nota.descuento_monto).toFixed(2)} — {nota.descuento_motivo}
                      {nota.creado_por ? ` (${nota.creado_por})` : ''}
                    </div>
                  ) : null}
                  {!['pagada', 'anulada'].includes(nota.estado) ? (
                    <div style={{ color: 'var(--vg-f-ff9b9b)', fontWeight: 700 }}>
                      Saldo: {montoNota(nota.saldo_pendiente, nota, true)}
                    </div>
                  ) : null}
                </div>
                <div style={rowActionsStyle}>
                  <button type="button" onClick={() => handleSelectNota(nota)} style={secondaryButtonStyle}>
                    Ver / Abonar
                  </button>
                  <button
                    type="button"
                    onClick={() => handleReimprimir(nota)}
                    style={secondaryButtonStyle}
                    disabled={reprintingId === nota.id}
                  >
                    {reprintingId === nota.id ? 'Enviando...' : 'Reimprimir'}
                  </button>
                </div>
              </div>
            ))}
            </div>
            {totalPaginas > 1 ? (
              <div style={paginacionBarStyle}>
                <button
                  type="button"
                  onClick={() => setPaginaActual((current) => Math.max(1, current - 1))}
                  disabled={paginaSegura <= 1}
                  style={paginacionBotonStyle(paginaSegura <= 1)}
                >
                  ← Anterior
                </button>
                <span style={paginacionInfoStyle}>
                  Página {paginaSegura} de {totalPaginas} · {notasFiltradas.length} nota(s)
                </span>
                <button
                  type="button"
                  onClick={() => setPaginaActual((current) => Math.min(totalPaginas, current + 1))}
                  disabled={paginaSegura >= totalPaginas}
                  style={paginacionBotonStyle(paginaSegura >= totalPaginas)}
                >
                  Siguiente →
                </button>
              </div>
            ) : null}
          </div>

          <div
            ref={detailPlaceholderRef}
            style={detailFixed ? { minHeight: lastPanelHeightRef.current } : undefined}
          >
          <div
            ref={detailPanelRef}
            style={
              detailFixed
                ? { ...detailPanelStyle, position: 'fixed', top: DETAIL_STICKY_TOP, left: detailFixedRect.left, width: detailFixedRect.width, zIndex: 5 }
                : detailPanelStyle
            }
          >
            {!selectedNotaId ? (
              <div style={emptyStateStyle}>Selecciona una nota de entrega para ver su detalle y registrar un cobro.</div>
            ) : loadingDetalle || !notaDetalle ? (
              <div style={emptyStateStyle}>Cargando nota de entrega...</div>
            ) : (
              <>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                  <span style={{ color: 'var(--vg-f-ffb0b0)', fontWeight: 800, fontSize: 12, textTransform: 'uppercase', letterSpacing: '0.06em' }}>
                    Nota de entrega {notaDetalle.codigo}
                  </span>
                  {notaDetalle.estado !== 'anulada' ? (
                    <button type="button" onClick={handleAbrirDevolucion} style={devolucionButtonStyle}>
                      Anular nota de entrega / devolución
                    </button>
                  ) : (
                    <span style={{ color: 'var(--vg-f-ffb0b0)', fontWeight: 700, fontSize: 13 }} title={notaDetalle.motivo_anulacion}>
                      Anulada — {notaDetalle.motivo_anulacion || 'sin motivo registrado'}
                    </span>
                  )}
                </div>
                <div style={{ color: 'var(--vg-f-d2c4c4)', fontSize: 13 }}>
                  {notaDetalle.cliente ? `${notaDetalle.cliente.nombre_completo}${notaDetalle.cliente.numero_documento ? ` (V-${notaDetalle.cliente.numero_documento})` : ''} · ` : ''}
                  {new Date(notaDetalle.fecha_emision).toLocaleString('es-VE')}
                  {' · '}
                  {notaDetalle.pedidos.length} pedido(s)
                </div>

                <div style={detailTotalsStyle}>
                  {Number(notaDetalle.cargo_delivery) > 0 ? (
                    <span>
                      Incluye delivery{notaDetalle.zona_delivery ? ` (${notaDetalle.zona_delivery})` : ''}:{' '}
                      {montoNota(notaDetalle.cargo_delivery, notaDetalle)}
                    </span>
                  ) : null}
                  <span style={{ fontWeight: 800, color: 'var(--vg-text-strong)' }}>
                    Total: {montoNota(notaDetalle.total, notaDetalle)}
                  </span>
                  <span style={{ fontWeight: 800, color: 'var(--vg-f-ffcf7d)' }}>
                    Saldo pendiente: {notaDetalle.moneda === 'VES' && notaDetalle.saldo_pendiente_bs_vigente
                      ? formatBsRaw(notaDetalle.saldo_pendiente_bs_vigente)
                      : montoNota(notaDetalle.saldo_pendiente, notaDetalle, true)}
                  </span>
                </div>

                {!notaDetalle.es_de_hoy && notaDetalle.moneda !== 'VES' && !['pagada', 'anulada'].includes(notaDetalle.estado) && notaDetalle.tasa_cobro_vigente ? (
                  <div style={fiadoRecalculadoStyle}>
                    Esta nota es de días anteriores: si se cobra en bolívares, el saldo se calcula a la tasa BCV de
                    HOY (Bs {Number(notaDetalle.tasa_cobro_vigente).toFixed(2)}/$), no a la original
                    (Bs {Number(notaDetalle.tasa_cambio_referencia || 0).toFixed(2)}/$); si se cobra en dólares,
                    es el precio original en $.
                  </div>
                ) : null}
                {!notaDetalle.es_de_hoy && notaDetalle.moneda === 'VES' && notaDetalle.estado !== 'pagada' && notaDetalle.estado !== 'anulada' ? (
                  <div style={fiadoRecalculadoStyle}>
                    Esta nota es de días anteriores — el saldo se recalculó a la tasa BCV de HOY
                    (Bs. {Number(notaDetalle.tasa_cobro_vigente || 0).toFixed(2)}/$), no a la tasa con la que se
                    cotizó originalmente (Bs. {Number(notaDetalle.tasa_cambio_referencia || 0).toFixed(2)}/$).
                    Cóbrale a este monto recalculado, no al que aparece impreso en la nota vieja.
                  </div>
                ) : null}

                {Number(notaDetalle.cashea_pendiente_usd) > 0 ? (
                  <div style={fiadoRecalculadoStyle}>
                    Cashea nos debe ${Number(notaDetalle.cashea_pendiente_usd).toFixed(2)} de esta nota. El cliente
                    ya cumplió su parte; ese dinero llega al banco con la liquidación semanal de Cashea.
                  </div>
                ) : null}

                {notaDetalle.pagos.length > 0 ? (
                  <div style={{ display: 'grid', gap: 6 }}>
                    <div style={{ color: 'var(--vg-f-9fe3b0)', fontWeight: 700, fontSize: 12, textTransform: 'uppercase' }}>Cobros registrados</div>
                    {notaDetalle.pagos.map((pago) => (
                      <div key={pago.id} style={cobroRowStyle}>
                        <div style={{ display: 'grid', gap: 2, minWidth: 0 }}>
                          <span style={{ fontWeight: 700, color: 'var(--vg-text-strong)' }}>
                            {pago.codigo_cobro || 'Cobro'} · {pago.metodo_pago}
                          </span>
                          <span style={{ color: 'var(--vg-f-c8bbbb)', fontSize: 12 }}>
                            {formatFechaHoraLocal(pago.fecha_pago)}
                            {pago.referencia && !esReferenciaAutogenerada(pago.referencia)
                              ? ` · ${pago.es_cashea ? 'Orden Cashea' : 'Ref'}: ${pago.referencia}`
                              : ''}
                          </span>
                          {pago.es_cashea ? (
                            <span style={{ fontSize: 12, fontWeight: 700, color: pago.liquidacion_cashea ? 'var(--vg-f-9fe3b0)' : 'var(--vg-f-ffcf7d)' }}>
                              {pago.liquidacion_cashea
                                ? `Cashea ya pagó · liquidación ${pago.liquidacion_cashea}`
                                : 'Por cobrar a Cashea'}
                            </span>
                          ) : null}
                          {pago.nota_correccion ? (
                            <span style={{ fontSize: 11.5, color: 'var(--vg-f-a89999)', lineHeight: 1.4 }} title={pago.nota_correccion}>
                              {pago.nota_correccion.split('\n').slice(-1)[0]}
                            </span>
                          ) : null}
                        </div>
                        <div style={{ display: 'grid', gap: 4, justifyItems: 'end' }}>
                          <span style={{ fontWeight: 700 }}>{montoCobro(pago)}</span>
                          {notaDetalle.estado !== 'anulada' ? (
                            <button
                              type="button"
                              onClick={() => abrirAnulacionCobro(pago)}
                              style={{ ...devolucionButtonStyle, padding: '5px 10px', fontSize: 12 }}
                            >
                              Anular cobro
                            </button>
                          ) : null}
                          {pago.numero_cobro ? (
                            <button
                              type="button"
                              onClick={() => handleReimprimirCobro(pago)}
                              style={{ ...secondaryButtonStyle, padding: '5px 10px', fontSize: 12 }}
                              disabled={reprintingPagoId === pago.id}
                            >
                              {reprintingPagoId === pago.id ? 'Enviando...' : 'Reimprimir'}
                            </button>
                          ) : null}
                          {pago.es_cashea && !pago.liquidacion_cashea && notaDetalle.estado !== 'anulada' ? (
                            <button
                              type="button"
                              onClick={() => abrirCorreccion(pago)}
                              style={{ ...secondaryButtonStyle, padding: '5px 10px', fontSize: 12 }}
                            >
                              Corregir cobro
                            </button>
                          ) : null}
                        </div>
                      </div>
                    ))}
                  </div>
                ) : null}

                {!['pagada', 'anulada'].includes(notaDetalle.estado) ? (
                  <AbonoForm
                    isMobile={isMobile}
                    nota={notaDetalle}
                    metodosPago={metodosPago}
                    metodoAbono={metodoAbono}
                    setMetodoAbono={setMetodoAbono}
                    montoAbono={montoAbono}
                    setMontoAbono={setMontoAbono}
                    referenciaAbono={referenciaAbono}
                    setReferenciaAbono={setReferenciaAbono}
                    usarCashea={usarCashea}
                    setUsarCashea={setUsarCashea}
                    ordenCashea={ordenCashea}
                    setOrdenCashea={setOrdenCashea}
                    ordenDigitos={ordenDigitos}
                    saving={savingAbono}
                    onSubmit={handleRegistrarAbono}
                  />
                ) : (
                  <div style={{ color: 'var(--vg-f-9fe3b0)', fontWeight: 700 }}>
                    {notaDetalle.estado === 'anulada' ? 'Esta nota de entrega esta anulada.' : 'Esta nota de entrega ya esta saldada.'}
                  </div>
                )}
              </>
            )}
          </div>
          </div>
        </div>
      ) : null}

      {devolucionOpen ? (
        <div style={backdropStyle} onClick={devolucionSaving ? undefined : () => setDevolucionOpen(false)}>
          <form role="dialog" aria-modal="true" aria-labelledby="titulo-devolucion-nota"
            onSubmit={handleConfirmarDevolucion}
            style={devolucionCardStyle}
            onClick={(event) => event.stopPropagation()}
          >
            <div id="titulo-devolucion-nota" style={{ color: 'var(--vg-text-strong)', fontSize: 18, fontWeight: 800 }}>
              {devolucionTipoResolucion === 'ajuste_parcial'
                ? 'Ajustar nota cobrada'
                : devolucionTipoResolucion === 'canje_item'
                  ? 'Cambiar un ítem'
                  : '¿Seguro que deseas anular la nota de entrega?'}
            </div>
            <p style={{ margin: 0, color: 'var(--vg-f-d2c3c3)', fontSize: 13, lineHeight: 1.5 }}>
              {devolucionTipoResolucion === 'ajuste_parcial'
                ? `Esto emite una nota de crédito y le baja el total/saldo pendiente a ${notaDetalle?.codigo} sin anularla. Requiere autorización de un Gerente/Supervisor.`
                : devolucionTipoResolucion === 'canje_item'
                  ? `Esto NO anula ${notaDetalle?.codigo} — solo marca merma del ítem elegido y emite una nota de crédito. El resto de la cuenta sigue igual. Requiere autorización de un Gerente/Supervisor.`
                  : `Esto anula ${notaDetalle?.codigo} al 100% y emite una nota de crédito. Requiere autorización de un Gerente/Supervisor.`}
            </p>

            {notaDetalle?.pagos.some((pago) => pago.es_cashea) && devolucionTipoResolucion === 'reembolso' ? (
              <p style={feedbackStyle('warning')}>Se anularán el financiamiento de Cashea y la inicial del cliente.</p>
            ) : null}
            <label style={dateFieldStyle}>
              <span style={dateLabelStyle}>¿Qué pasa con el dinero?</span>
              <select
                value={devolucionTipoResolucion}
                onChange={(event) => setDevolucionTipoResolucion(event.target.value)}
                style={selectStyle}
                className="admin-dark-select"
              >
                {TIPOS_RESOLUCION_DEVOLUCION.map((tipo) => (
                  <option
                    key={tipo.valor}
                    value={tipo.valor}
                    disabled={notaDetalle?.pagos.some((pago) => pago.es_cashea) && ['canje', 'credito_futuro'].includes(tipo.valor)}
                  >
                    {tipo.etiqueta}
                  </option>
                ))}
              </select>
              <span style={{ color: 'var(--vg-f-a89999)', fontSize: 11.5, lineHeight: 1.4 }}>
                {TIPOS_RESOLUCION_DEVOLUCION.find((tipo) => tipo.valor === devolucionTipoResolucion)?.ayuda}
              </span>
            </label>

            {devolucionTipoResolucion === 'ajuste_parcial' ? (
              <>
                <label style={{ ...dateFieldStyle, display: 'flex', flexDirection: 'row', alignItems: 'center', gap: 8 }}>
                  <input
                    type="checkbox"
                    checked={devolucionSaldarCompleto}
                    onChange={(event) => setDevolucionSaldarCompleto(event.target.checked)}
                  />
                  <span style={{ color: 'var(--vg-f-f2e6e6)', fontSize: 13 }}>
                    Saldar el saldo pendiente completo
                    {notaDetalle ? (
                      <> — {notaDetalle.moneda === 'VES' && notaDetalle.saldo_pendiente_bs_vigente
                        ? formatBsRaw(notaDetalle.saldo_pendiente_bs_vigente)
                        : `$${Number(notaDetalle.saldo_pendiente).toFixed(2)}`}</>
                    ) : null}
                  </span>
                </label>
                {devolucionSaldarCompleto ? (
                  <span style={{ color: 'var(--vg-f-a89999)', fontSize: 11.5, marginTop: -4 }}>
                    Deja el saldo en exactamente $0.00 — no hay que calcular ni escribir ningún monto en Bs.
                  </span>
                ) : (
                  <label style={dateFieldStyle}>
                    <span style={dateLabelStyle}>
                      Monto del ajuste ({notaDetalle?.moneda === 'VES' ? 'Bs' : '$'})
                    </span>
                    <input
                      type="number"
                      min="0.01"
                      step="0.01"
                      placeholder={notaDetalle?.moneda === 'VES' ? 'Ej: 8500.00' : 'Ej: 10.00'}
                      value={devolucionMontoAjuste}
                      onChange={(event) => setDevolucionMontoAjuste(event.target.value)}
                      style={inputStyle}
                    />
                    {notaDetalle?.moneda === 'VES' ? (
                      <span style={{ color: 'var(--vg-f-a89999)', fontSize: 11.5 }}>
                        Se convierte a dólares a Bs. {Number(notaDetalle.tasa_cobro_vigente || notaDetalle.tasa_cambio_referencia || 0).toFixed(2)}/$ (la misma tasa que usarías para cobrar el saldo hoy).
                      </span>
                    ) : null}
                  </label>
                )}
              </>
            ) : null}

            {devolucionTipoResolucion === 'canje_item' ? (
              <>
                <label style={dateFieldStyle}>
                  <span style={dateLabelStyle}>¿Qué ítem se cambia?</span>
                  <select
                    value={devolucionItemId}
                    onChange={(event) => setDevolucionItemId(event.target.value)}
                    style={selectStyle}
                    className="admin-dark-select"
                  >
                    <option value="">Selecciona un ítem...</option>
                    {(notaDetalle?.items || []).map((item) => (
                      <option key={item.detalle_id} value={item.detalle_id}>
                        {item.cantidad}x {item.producto} — ${Number(item.subtotal).toFixed(2)} (pedido #{item.pedido_id})
                      </option>
                    ))}
                  </select>
                </label>
                <label style={{ ...dateFieldStyle, display: 'flex', flexDirection: 'row', alignItems: 'center', gap: 8 }}>
                  <input
                    type="checkbox"
                    checked={devolucionSaldarCompleto}
                    onChange={(event) => setDevolucionSaldarCompleto(event.target.checked)}
                  />
                  <span style={{ color: 'var(--vg-f-f2e6e6)', fontSize: 13 }}>
                    Saldar el saldo pendiente completo
                    {notaDetalle ? (
                      <> — {notaDetalle.moneda === 'VES' && notaDetalle.saldo_pendiente_bs_vigente
                        ? formatBsRaw(notaDetalle.saldo_pendiente_bs_vigente)
                        : `$${Number(notaDetalle.saldo_pendiente).toFixed(2)}`}</>
                    ) : null}
                  </span>
                </label>
                {devolucionSaldarCompleto ? (
                  <span style={{ color: 'var(--vg-f-a89999)', fontSize: 11.5, marginTop: -4 }}>
                    Deja el saldo en exactamente $0.00 — no hay que calcular ni escribir ningún monto en Bs.
                  </span>
                ) : (
                  <label style={dateFieldStyle}>
                    <span style={dateLabelStyle}>
                      Monto a descontar si el reemplazo vale menos (opcional, en {notaDetalle?.moneda === 'VES' ? 'Bs' : '$'})
                    </span>
                    <input
                      type="number"
                      min="0"
                      step="0.01"
                      placeholder="Vacío = mismo valor, no cambia el total"
                      value={devolucionMontoAjuste}
                      onChange={(event) => setDevolucionMontoAjuste(event.target.value)}
                      style={inputStyle}
                    />
                    {notaDetalle?.moneda === 'VES' && devolucionMontoAjuste ? (
                      <span style={{ color: 'var(--vg-f-a89999)', fontSize: 11.5 }}>
                        Se convierte a dólares a Bs. {Number(notaDetalle.tasa_cobro_vigente || notaDetalle.tasa_cambio_referencia || 0).toFixed(2)}/$.
                      </span>
                    ) : null}
                  </label>
                )}
              </>
            ) : null}

            <label style={dateFieldStyle}>
              <span style={dateLabelStyle}>Motivo de la devolución</span>
              <select
                value={devolucionMotivo}
                onChange={(event) => setDevolucionMotivo(event.target.value)}
                style={selectStyle}
                className="admin-dark-select"
              >
                {MOTIVOS_DEVOLUCION.map((motivo) => (
                  <option key={motivo.valor} value={motivo.valor}>{motivo.etiqueta}</option>
                ))}
              </select>
            </label>

            <label style={dateFieldStyle}>
              <span style={dateLabelStyle}>Detalle (opcional)</span>
              <textarea
                value={devolucionDetalle}
                onChange={(event) => setDevolucionDetalle(event.target.value)}
                style={{ ...inputStyle, minHeight: 60, resize: 'vertical', fontFamily: 'inherit' }}
                placeholder="Explica brevemente qué pasó..."
              />
            </label>

            <div style={{ borderTop: '1px solid rgba(var(--vg-ink), 0.08)', paddingTop: 10, display: 'grid', gap: 8 }}>
              <span style={{ ...dateLabelStyle, color: 'var(--vg-f-ffcf7d)' }}>Autorización de Gerente/Supervisor</span>
              <input
                type="text"
                placeholder="Usuario del Gerente/Supervisor"
                value={devolucionUser}
                onChange={(event) => setDevolucionUser(event.target.value)}
                style={inputStyle}
                autoComplete="off"
              />
              <input
                type="password"
                placeholder="Contraseña"
                value={devolucionPass}
                onChange={(event) => setDevolucionPass(event.target.value)}
                style={inputStyle}
                autoComplete="off"
              />
            </div>

            {devolucionError ? <div style={feedbackStyle('error')}>{devolucionError}</div> : null}

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10, marginTop: 4 }}>
              <button
                type="button"
                onClick={() => setDevolucionOpen(false)}
                style={secondaryButtonStyle}
                disabled={devolucionSaving}
              >
                Cancelar
              </button>
              <button type="submit" style={devolucionButtonStyle} disabled={devolucionSaving}>
                {devolucionSaving ? 'Procesando...' : ['ajuste_parcial', 'canje_item'].includes(devolucionTipoResolucion)
                  ? 'Confirmar devolución'
                  : 'Sí, anular nota'}
              </button>
            </div>
          </form>
        </div>
      ) : null}

      <ConfirmModal
        open={Boolean(anulacionCobro)}
        title="¿Seguro que deseas anular este cobro?"
        message={anulacionCobro ? (
          <div style={{ display: 'grid', gap: 8 }}>
            <strong>{anulacionCobro.pago.metodo_pago} · {montoCobro(anulacionCobro.pago)}</strong>
            {anulacionCobro.vinculado ? (
              <span>
                También se anulará el cobro vinculado de {anulacionCobro.vinculado.metodo_pago} por {montoCobro(anulacionCobro.vinculado)}.
              </span>
            ) : null}
            <span>El saldo de la nota se recalculará con los cobros que queden vigentes.</span>
          </div>
        ) : ''}
        confirmLabel="Sí, anular cobro"
        busy={anulandoCobro}
        confirmDisabled={!autorizacionCobro.usuario.trim() || !autorizacionCobro.clave}
        onConfirm={confirmarAnulacionCobro}
        onCancel={() => {
          setAnulacionCobro(null);
          setAutorizacionCobro({ usuario: '', clave: '' });
        }}
      >
        {anulacionCobro ? (
          <div style={{ display: 'grid', gap: 8, marginTop: 10 }}>
            <span style={dateLabelStyle}>Autorización de Gerente/Supervisor</span>
            <input
              aria-label="Usuario del Gerente/Supervisor"
              placeholder="Usuario"
              value={autorizacionCobro.usuario}
              onChange={(event) => setAutorizacionCobro({ ...autorizacionCobro, usuario: event.target.value })}
              style={inputStyle}
              autoComplete="off"
            />
            <input
              type="password"
              aria-label="Contraseña del Gerente/Supervisor"
              placeholder="Contraseña"
              value={autorizacionCobro.clave}
              onChange={(event) => setAutorizacionCobro({ ...autorizacionCobro, clave: event.target.value })}
              style={inputStyle}
              autoComplete="off"
            />
            {errorAnulacionCobro ? <div role="alert" style={feedbackStyle('error')}>{errorAnulacionCobro}</div> : null}
          </div>
        ) : null}
      </ConfirmModal>

      <ConfirmModal
        open={Boolean(confirmCobroCashea)}
        title="¿Registrar el cobro con Cashea?"
        message={confirmCobroCashea ? (
          <div style={{ display: 'grid', gap: 8 }}>
            <span>Revisa que los datos estén bien antes de guardar.</span>
            <div style={resumenModalStyle}>
              <span>Nota <strong>{confirmCobroCashea.codigo}</strong> · total <strong>${fmt(confirmCobroCashea.totalUsd)}</strong></span>
              <span>Inicial: <strong>{confirmCobroCashea.inicialTexto}</strong></span>
              <span>Cashea financia: <strong>{confirmCobroCashea.financiaUsd === null ? '—' : `$${fmt(confirmCobroCashea.financiaUsd)}`}</strong></span>
              <span>Número de orden de Cashea: <strong style={{ fontSize: 17, letterSpacing: '0.04em' }}>{confirmCobroCashea.orden}</strong></span>
            </div>
            {confirmCobroCashea.ordenAtipica ? (
              <div style={feedbackStyle('warning')}>
                La orden tiene {confirmCobroCashea.orden.length} dígitos y lo habitual son {ordenDigitos}. Compárala con la que muestra Cashea en el celular del cliente.
              </div>
            ) : null}
          </div>
        ) : ''}
        confirmLabel="Sí, registrar"
        busy={savingAbono}
        onConfirm={() => registrarAbono(metodoAbono, Boolean(confirmCobroCashea?.ordenAtipica))}
        onCancel={() => setConfirmCobroCashea(null)}
      />

      {correccion ? (
        <div style={backdropStyle} onClick={savingCorreccion ? undefined : () => setCorreccion(null)}>
          <form onSubmit={handlePedirConfirmacionCorreccion} style={devolucionCardStyle} onClick={(event) => event.stopPropagation()}>
            <div style={{ color: 'var(--vg-text-strong)', fontSize: 18, fontWeight: 800 }}>Corregir cobro con Cashea</div>
            <p style={{ margin: 0, color: 'var(--vg-f-d2c3c3)', fontSize: 13, lineHeight: 1.5 }}>
              Nota {notaDetalle?.codigo}. Solo se puede corregir mientras Cashea no haya liquidado el cobro. Queda anotado quién lo corrigió y por qué.
            </p>

            <label style={dateFieldStyle}>
              <span style={dateLabelStyle}>Número de orden de Cashea</span>
              <input
                type="text"
                inputMode="numeric"
                value={correccion.orden}
                onChange={(event) => actualizarCorreccion({ orden: event.target.value.replace(/\D/g, '') })}
                style={inputStyle}
              />
              {ordenDigitos > 0 && correccion.orden && correccion.orden.length !== ordenDigitos ? (
                <span style={ayudaAmarillaStyle}>Tiene {correccion.orden.length} dígitos; lo habitual son {ordenDigitos}.</span>
              ) : null}
            </label>

            {puedeCorregirDinero ? (
              <>
                <label style={dateFieldStyle}>
                  <span style={dateLabelStyle}>Método donde cayó la inicial</span>
                  <select
                    value={correccion.metodoId}
                    onChange={(event) => actualizarCorreccion({ metodoId: event.target.value ? Number(event.target.value) : '', monto: '' })}
                    style={selectStyle}
                    className="admin-dark-select"
                  >
                    <option value="">Sin inicial</option>
                    {metodosPago.filter((item) => !item.es_cashea).map((item) => (
                      <option key={item.id} value={item.id}>{etiquetaMetodo(item)}</option>
                    ))}
                  </select>
                  {correccion.metodoId ? <span style={ayudaAmarillaStyle}>Al cambiar de método, vuelve a escribir el monto en su moneda.</span> : null}
                </label>
                {correccion.metodoId ? (
                  <>
                    <label style={dateFieldStyle}>
                      <span style={dateLabelStyle}>
                        Monto de la inicial ({metodosPago.find((item) => item.id === Number(correccion.metodoId))?.moneda === 'VES' ? 'Bs' : '$'})
                      </span>
                      <MoneyInput value={correccion.monto} onChange={(valor) => actualizarCorreccion({ monto: valor })} style={inputStyle} />
                    </label>
                    {!metodosPago.find((item) => item.id === Number(correccion.metodoId))?.es_efectivo ? (
                      <label style={dateFieldStyle}>
                        <span style={dateLabelStyle}>Número de referencia</span>
                        <input
                          type="text"
                          value={correccion.referencia}
                          onChange={(event) => actualizarCorreccion({ referencia: event.target.value })}
                          style={inputStyle}
                        />
                      </label>
                    ) : null}
                  </>
                ) : null}
              </>
            ) : (
              <div style={ayudaAmarillaStyle}>
                Para cambiar el monto o el método de la inicial pídeselo a una administradora. Tú puedes corregir el número de orden.
              </div>
            )}

            <label style={dateFieldStyle}>
              <span style={dateLabelStyle}>Motivo de la corrección</span>
              <input
                type="text"
                value={correccion.motivo}
                onChange={(event) => actualizarCorreccion({ motivo: event.target.value })}
                placeholder="Por ejemplo: se tecleó mal la orden"
                style={inputStyle}
              />
            </label>

            {correccion.error ? <div style={feedbackStyle('error')}>{correccion.error}</div> : null}

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10, marginTop: 4 }}>
              <button type="button" onClick={() => setCorreccion(null)} style={secondaryButtonStyle} disabled={savingCorreccion}>
                Cancelar
              </button>
              <button type="submit" style={devolucionButtonStyle} disabled={savingCorreccion}>
                Guardar corrección
              </button>
            </div>
          </form>
        </div>
      ) : null}

      <ConfirmModal
        open={confirmCorreccion && Boolean(correccion)}
        title="¿Corregir este cobro?"
        message={correccion ? (() => {
          const { ordenCambia, dineroCambia } = cambiosDeLaCorreccion();
          const orden = correccion.orden.trim();
          return (
            <div style={{ display: 'grid', gap: 8 }}>
              {dineroCambia ? (
                <span>
                  Se <strong>anularán los cobros actuales</strong> de Cashea y de la inicial y se registrarán de nuevo con los datos nuevos
                  (saldrán notas de cobro nuevas). El motivo queda anotado.
                </span>
              ) : (
                <span>
                  Solo cambia el número de orden: de <strong>{correccion.pagoCashea.referencia}</strong> a <strong>{orden}</strong>. El motivo queda anotado.
                </span>
              )}
              {ordenCambia && dineroCambia ? <span>La orden pasa de {correccion.pagoCashea.referencia} a <strong>{orden}</strong>.</span> : null}
              {ordenDigitos > 0 && orden.length !== ordenDigitos ? (
                <div style={feedbackStyle('warning')}>La orden tiene {orden.length} dígitos y lo habitual son {ordenDigitos}. Revisa que esté bien escrita.</div>
              ) : null}
            </div>
          );
        })() : ''}
        confirmLabel="Sí, corregir"
        busy={savingCorreccion}
        onConfirm={handleGuardarCorreccion}
        onCancel={() => setConfirmCorreccion(false)}
      />

      <ConfirmModal
        open={Boolean(confirmCambioMetodo)}
        title="¿Cambiar la cuenta de esta nota?"
        message={confirmCambioMetodo?.message || ''}
        confirmLabel="Sí, cambiar cuenta"
        cancelLabel="Cancelar"
        busy={savingAbono}
        onConfirm={handleConfirmarCambioMetodo}
        onCancel={() => setConfirmCambioMetodo(null)}
      />
    </section>
  );
}

function AbonoForm({
  isMobile, nota, metodosPago, metodoAbono, setMetodoAbono, montoAbono, setMontoAbono,
  referenciaAbono, setReferenciaAbono, usarCashea, setUsarCashea, ordenCashea, setOrdenCashea, ordenDigitos,
  saving, onSubmit,
}) {
  // Avisos que acompañan lo que la cajera escribe: monto convertido al cambiar de método y letras quitadas de la orden.
  const [avisoMonto, setAvisoMonto] = useState('');
  const [avisoOrden, setAvisoOrden] = useState('');
  // La cuenta Cashea no se elige como método: se activa con «Pago con Cashea»
  // y registra sola lo que la inicial no cubre.
  const hayCashea = metodosPago.some((item) => item.es_cashea);
  const metodosElegibles = metodosPago.filter((item) => !item.es_cashea);
  const metodo = metodosElegibles.find((item) => item.id === metodoAbono);
  const esBs = metodo ? metodo.moneda === 'VES' : false;
  const tasaVigente = Number(nota.tasa_cobro_vigente) > 0 ? Number(nota.tasa_cobro_vigente) : null;
  const sinTasa = esBs && !tasaVigente;
  const saldoUsd = Number(nota.saldo_pendiente);
  const saldoMostrado = esBs
    ? (nota.saldo_pendiente_bs_vigente ? formatBsRaw(nota.saldo_pendiente_bs_vigente) : '')
    : `$${saldoUsd.toFixed(2)}`;
  const saldoCompleto = esBs ? (nota.saldo_pendiente_bs_vigente || '') : saldoUsd.toFixed(2);

  // Al cambiar de método el monto que ya se escribió NO se borra: si cambia la moneda (de $ a Bs o al revés)
  // se convierte a la tasa vigente, para que la inicial en dólares siga siendo la misma.
  const cambiarMetodo = (valor) => {
    const nuevoId = valor ? Number(valor) : '';
    const nuevo = metodosElegibles.find((item) => item.id === nuevoId);
    const antesBs = esBs;
    const ahoraBs = nuevo ? nuevo.moneda === 'VES' : false;
    setMetodoAbono(nuevoId);
    const escrito = Number(montoAbono);
    if (!(escrito > 0) || antesBs === ahoraBs) {
      setAvisoMonto('');
      return;
    }
    if (!tasaVigente) {
      setMontoAbono('');
      setAvisoMonto('Cambiaste de moneda y no hay tasa para convertir: escribe el monto otra vez.');
      return;
    }
    const convertido = ahoraBs ? escrito * tasaVigente : escrito / tasaVigente;
    setMontoAbono(convertido.toFixed(2));
    setAvisoMonto(
      `Cambió la moneda: ${antesBs ? 'Bs ' : '$'}${fmt(escrito)} ahora son ${ahoraBs ? 'Bs ' : '$'}${fmt(convertido)} a la tasa de Bs ${fmt(tasaVigente)}. Revisa el monto.`,
    );
  };

  // Lo que financia Cashea = saldo - inicial, siempre en dólares.
  const inicialNum = Number(montoAbono) > 0 ? Number(montoAbono) : 0;
  const inicialUsd = esBs ? (tasaVigente ? inicialNum / tasaVigente : null) : inicialNum;
  const financiaCashea = inicialUsd === null ? null : saldoUsd - inicialUsd;
  const inicialCubreTodo = usarCashea && financiaCashea !== null && financiaCashea <= 0.01;

  return (
    <form onSubmit={onSubmit} style={abonoFormStyle}>
      <div style={abonoTitleStyle}>{usarCashea ? 'Registrar cobro con Cashea' : 'Registrar cobro'}</div>

      {hayCashea ? (
        <label style={{ display: 'flex', alignItems: 'center', gap: 10, cursor: 'pointer', fontWeight: 700, color: 'var(--vg-text-strong)' }}>
          <input
            type="checkbox"
            checked={usarCashea}
            onChange={(event) => {
              setUsarCashea(event.target.checked);
              setMontoAbono('');
              setMetodoAbono('');
              setReferenciaAbono('');
              setAvisoMonto('');
              setAvisoOrden('');
            }}
          />
          Pago con Cashea
        </label>
      ) : null}

      {usarCashea ? (
        <label style={dateFieldStyle}>
          <span style={dateLabelStyle}>Número de orden de Cashea</span>
          <input
            type="text"
            inputMode="numeric"
            placeholder="Número de orden que muestra Cashea"
            value={ordenCashea}
            onChange={(event) => {
              const escrito = event.target.value;
              const soloNumeros = escrito.replace(/\D/g, '');
              // Antes las letras se borraban sin avisar: ahora se dice qué pasó.
              setAvisoOrden(escrito !== soloNumeros ? 'La orden de Cashea solo lleva números: se quitaron las letras y símbolos.' : '');
              setOrdenCashea(soloNumeros);
            }}
            style={inputStyle}
          />
          {avisoOrden ? <span style={ayudaAmarillaStyle}>{avisoOrden}</span> : null}
          {!avisoOrden && ordenDigitos > 0 && ordenCashea && ordenCashea.length !== ordenDigitos ? (
            <span style={ayudaAmarillaStyle}>Tiene {ordenCashea.length} dígitos; lo habitual son {ordenDigitos}. Revísala.</span>
          ) : null}
        </label>
      ) : null}

      <label style={dateFieldStyle}>
        <span style={dateLabelStyle}>
          {usarCashea ? 'Método donde cayó la inicial del cliente' : 'Método de pago'}
        </span>
        <select
          value={metodoAbono}
          onChange={(event) => cambiarMetodo(event.target.value)}
          style={selectStyle}
          className="admin-dark-select"
        >
          <option value="">Selecciona un método...</option>
          {metodosElegibles.map((item) => (
            <option key={item.id} value={item.id}>{etiquetaMetodo(item)}</option>
          ))}
        </select>
      </label>

      <div style={saldoBoxStyle}>
        <span style={{ fontSize: 11.5, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--vg-f-ffd8a3)' }}>
          {usarCashea ? 'Saldo de la nota' : 'Saldo a cobrar'} en {esBs ? 'bolívares' : 'dólares'}
        </span>
        <span style={{ fontSize: 22, fontWeight: 800, color: 'var(--vg-text-strong)' }}>{saldoMostrado || '—'}</span>
      </div>

      {sinTasa ? (
        <div style={feedbackStyle('error')}>
          No hay tasa de cambio disponible: no se puede cobrar en bolívares ahora mismo.
        </div>
      ) : null}

      <label style={dateFieldStyle}>
        <span style={dateLabelStyle}>
          {usarCashea ? 'Inicial que paga el cliente' : 'Monto a cobrar'} ({esBs ? 'Bs' : '$'})
          {usarCashea ? ' — déjalo vacío si no hay inicial' : ''}
        </span>
        <div style={{ display: 'flex', gap: 8 }}>
          <MoneyInput
            placeholder={esBs ? 'Monto en Bs' : 'Monto en $'}
            value={montoAbono}
            onChange={(valor) => { setMontoAbono(valor); setAvisoMonto(''); }}
            style={{ ...inputStyle, flex: 1 }}
          />
          {!usarCashea ? (
            <button
              type="button"
              onClick={() => setMontoAbono(saldoCompleto)}
              style={{ ...secondaryButtonStyle, whiteSpace: 'nowrap' }}
              disabled={!metodo || sinTasa || !saldoCompleto}
            >
              Saldo completo
            </button>
          ) : null}
        </div>
      </label>

      {avisoMonto ? <div style={feedbackStyle('warning')}>{avisoMonto}</div> : null}

      {usarCashea ? (
        <div style={saldoBoxStyle}>
          <span style={{ fontSize: 11.5, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--vg-f-ffd8a3)' }}>
            Cashea financia (queda por cobrar en dólares)
          </span>
          <span style={{ fontSize: 22, fontWeight: 800, color: inicialCubreTodo ? 'var(--vg-f-ff9d9d)' : 'var(--vg-text-strong)' }}>
            {financiaCashea === null ? '—' : `$${Math.max(financiaCashea, 0).toFixed(2)}`}
          </span>
        </div>
      ) : null}

      {inicialCubreTodo ? (
        <div style={feedbackStyle('error')}>
          La inicial cubre todo el saldo de la nota: cóbrala sin Cashea.
        </div>
      ) : null}

      {/* Sin `required` nativo: handleRegistrarAbono valida la referencia con un
          mensaje propio (el required nativo bloquea el aviso). */}
      {metodo && !metodo.es_efectivo ? (
        <label style={dateFieldStyle}>
          <span style={dateLabelStyle}>Número de referencia</span>
          <input
            type="text"
            placeholder="Referencia del pago"
            value={referenciaAbono}
            onChange={(event) => setReferenciaAbono(event.target.value)}
            style={inputStyle}
          />
        </label>
      ) : null}

      <button
        type="submit"
        style={{ ...primaryButtonStyle, width: '100%' }}
        disabled={saving || sinTasa || inicialCubreTodo}
      >
        {saving ? 'Registrando...' : (usarCashea ? 'Registrar cobro con Cashea e imprimir' : 'Registrar cobro e imprimir')}
      </button>
    </form>
  );
}

const containerStyle = (isMobile, embedded) => ({
  display: 'grid',
  gap: 16,
  padding: embedded ? 0 : (isMobile ? 4 : 8),
});

const embeddedHeaderStyle = {
  color: 'var(--vg-f-ffb0b0)',
  fontWeight: 800,
  fontSize: 13,
  textTransform: 'uppercase',
  letterSpacing: '0.1em',
};

const headerWrapStyle = (isMobile) => ({
  display: 'flex',
  justifyContent: 'space-between',
  alignItems: isMobile ? 'flex-start' : 'center',
  flexDirection: isMobile ? 'column' : 'row',
  gap: 12,
});

const eyebrowStyle = {
  fontSize: 12,
  letterSpacing: '0.12em',
  textTransform: 'uppercase',
  color: 'var(--vg-f-f7a5a5)',
  marginBottom: 8,
};

const titleStyle = (isMobile) => ({
  margin: 0,
  color: 'var(--vg-text-strong)',
  fontSize: isMobile ? 26 : 32,
  fontWeight: 700,
});

const subtitleStyle = {
  margin: '8px 0 0',
  color: 'var(--vg-f-d2c3c3)',
  lineHeight: 1.6,
  maxWidth: 640,
};

const backButtonStyle = (isMobile) => ({
  border: '1px solid var(--vg-f-ff7373-a340)',
  borderRadius: 999,
  padding: isMobile ? '11px 16px' : '10px 16px',
  background: 'rgba(var(--vg-ink), 0.03)',
  color: 'var(--vg-text-strong)',
  fontWeight: 600,
  cursor: 'pointer',
  width: isMobile ? '100%' : 'auto',
});

const buscadorFormStyle = (isMobile) => ({
  display: 'flex',
  flexDirection: isMobile ? 'column' : 'row',
  alignItems: isMobile ? 'stretch' : 'flex-end',
  flexWrap: 'wrap',
  gap: 8,
});

const dateFieldStyle = {
  display: 'grid',
  gap: 4,
  minWidth: 0,
};

const dateLabelStyle = {
  fontSize: 11,
  fontWeight: 700,
  textTransform: 'uppercase',
  letterSpacing: '0.06em',
  color: 'var(--vg-f-d2c4c4)',
};

const inputStyle = {
  boxSizing: 'border-box',
  width: '100%',
  minWidth: 0,
  maxWidth: '100%',
  borderRadius: 12,
  border: '1px solid rgba(var(--vg-ink), 0.14)',
  background: 'var(--vg-s-161010)',
  padding: '9px 10px',
  color: 'var(--vg-f-fff4f4)',
  fontSize: 13,
};

const secondaryButtonStyle = {
  border: '1px solid var(--vg-f-ffadad-a350)',
  borderRadius: 12,
  padding: '9px 14px',
  background: 'rgba(var(--vg-ink), 0.02)',
  color: 'var(--vg-f-ffe0e0)',
  fontWeight: 600,
  cursor: 'pointer',
};

const emptyStateStyle = {
  minHeight: 80,
  display: 'grid',
  placeItems: 'center',
  borderRadius: 24,
  border: '1px dashed rgba(var(--vg-ink), 0.14)',
  background: 'linear-gradient(180deg, var(--vg-bg-card) 0%, var(--vg-s-080808-a980) 100%)',
  color: 'var(--vg-f-c8bbbb)',
  textAlign: 'center',
  padding: 20,
};

const errorStyle = {
  padding: '12px 14px',
  borderRadius: 16,
  border: '1px solid var(--vg-f-ff9191-a220)',
  background: 'rgba(255, 98, 98, 0.12)',
  color: 'var(--vg-f-ffd8d8)',
};

const feedbackStyle = (feedbackType) => ({
  borderRadius: 12,
  border: feedbackType === 'error'
    ? '1px solid var(--vg-f-df6666-a500)'
    : feedbackType === 'warning' ? '1px solid var(--vg-f-ffc878-a450)' : '1px solid var(--vg-f-52ce7b-a350)',
  background: feedbackType === 'error'
    ? 'var(--vg-s-661d1d-a550)'
    : feedbackType === 'warning' ? 'rgba(120, 80, 20, 0.45)' : 'var(--vg-s-1f5930-a450)',
  color: feedbackType === 'error' ? 'var(--vg-f-ffe2e2)' : feedbackType === 'warning' ? 'var(--vg-f-ffe9c2)' : 'var(--vg-f-dbffe4)',
  padding: '10px 12px',
  fontSize: 13,
});

const layoutStyle = (isMobile) => ({
  display: 'grid',
  gridTemplateColumns: isMobile ? '1fr' : 'minmax(280px, 380px) 1fr',
  gap: 16,
  alignItems: 'start',
});

const listColumnStyle = {
  display: 'grid',
  gap: 10,
  alignContent: 'start',
};

const listStyle = {
  display: 'grid',
  gap: 10,
};

const paginacionBarStyle = {
  display: 'flex',
  justifyContent: 'space-between',
  alignItems: 'center',
  gap: 8,
  flexWrap: 'wrap',
  padding: '8px 2px',
};

const paginacionBotonStyle = (disabled) => ({
  border: '1px solid var(--vg-f-ffadad-a350)',
  borderRadius: 12,
  padding: '7px 12px',
  background: disabled ? 'rgba(var(--vg-ink), 0.02)' : 'rgba(var(--vg-ink), 0.05)',
  color: disabled ? 'var(--vg-f-8a7a7a)' : 'var(--vg-f-ffe0e0)',
  fontWeight: 600,
  fontSize: 13,
  cursor: disabled ? 'not-allowed' : 'pointer',
  opacity: disabled ? 0.6 : 1,
});

const paginacionInfoStyle = {
  color: 'var(--vg-f-c8bbbb)',
  fontSize: 12.5,
  fontWeight: 600,
};

const notaRowStyle = (selected) => ({
  display: 'flex',
  justifyContent: 'space-between',
  alignItems: 'center',
  gap: 12,
  flexWrap: 'wrap',
  padding: '14px 16px',
  borderRadius: 16,
  border: selected ? '1px solid var(--vg-f-ff8282-a600)' : '1px solid rgba(var(--vg-ink), 0.1)',
  background: selected ? 'rgba(255, 90, 90, 0.12)' : 'linear-gradient(180deg, var(--vg-bg-card) 0%, var(--vg-s-080808-a980) 100%)',
});

const rowActionsStyle = {
  display: 'flex',
  flexDirection: 'column',
  gap: 6,
};

const estadoBadgeStyle = (estado) => ({
  padding: '3px 10px',
  borderRadius: 999,
  fontSize: 11,
  fontWeight: 800,
  textTransform: 'uppercase',
  height: 'fit-content',
  background: estado === 'pagada' ? 'rgba(82, 206, 123, 0.16)' : 'rgba(255, 200, 120, 0.16)',
  color: estado === 'pagada' ? 'var(--vg-f-9fe3b0)' : 'var(--vg-f-ffcf7d)',
});

const detailPanelStyle = {
  display: 'grid',
  gap: 12,
  padding: '18px 18px',
  borderRadius: 20,
  background: 'linear-gradient(180deg, var(--vg-bg-card) 0%, var(--vg-s-080808-a980) 100%)',
  border: '1px solid rgba(var(--vg-ink), 0.1)',
  boxShadow: '0 12px 28px rgba(0, 0, 0, calc(0.24 * var(--vg-shadow-k)))',
  minHeight: 200,
  maxHeight: 'calc(100vh - 24px)',
  overflowY: 'auto',
  boxSizing: 'border-box',
};

// El shell general de la app (WelcomeScreen) tiene overflow:hidden en su
// contenedor raíz, lo que rompe `position: sticky` nativo (el navegador lo
// calcula contra ese ancestro, que nunca hace scroll, en vez de contra la
// ventana). Se reimplementa "seguir el scroll" a mano: se mide la posición
// del placeholder y, cuando su borde superior cruza DETAIL_STICKY_TOP, el
// panel pasa a `position: fixed` clavado en ese punto — así no hay que subir
// hasta arriba para abonar una nota seleccionada más abajo en la lista.
const DETAIL_STICKY_TOP = 12;

const lineaRowStyle = {
  display: 'flex',
  justifyContent: 'space-between',
  fontSize: 13,
  color: 'var(--vg-f-e8dede)',
};

const detailTotalsStyle = {
  display: 'flex',
  flexWrap: 'wrap',
  gap: 14,
  paddingTop: 8,
  borderTop: '1px solid rgba(var(--vg-ink), 0.06)',
  color: 'var(--vg-f-d2c4c4)',
  fontSize: 13,
};

const fiadoRecalculadoStyle = {
  padding: '10px 12px',
  borderRadius: 12,
  border: '1px solid var(--vg-f-ffc878-a300)',
  background: 'rgba(255, 200, 120, 0.08)',
  color: 'var(--vg-f-ffd8a3)',
  fontSize: 12.5,
  lineHeight: 1.5,
};

const abonoFormStyle = {
  display: 'grid',
  gridTemplateColumns: '1fr',
  gap: 10,
  paddingTop: 10,
  borderTop: '1px solid rgba(var(--vg-ink), 0.08)',
};

const abonoTitleStyle = {
  color: 'var(--vg-text-strong)',
  fontSize: 16,
  fontWeight: 800,
};

const saldoBoxStyle = {
  display: 'grid',
  gap: 4,
  padding: '12px 14px',
  borderRadius: 14,
  border: '1px solid var(--vg-f-ffc878-a400)',
  background: 'rgba(255, 200, 120, 0.1)',
};

const cobroRowStyle = {
  display: 'flex',
  justifyContent: 'space-between',
  alignItems: 'center',
  gap: 10,
  fontSize: 13,
  color: 'var(--vg-f-e8dede)',
  padding: '8px 10px',
  borderRadius: 12,
  border: '1px solid rgba(var(--vg-ink), 0.08)',
  background: 'rgba(var(--vg-ink), 0.02)',
};

const resumenModalStyle = {
  display: 'grid',
  gap: 4,
  padding: '10px 12px',
  borderRadius: 12,
  background: 'rgba(var(--vg-ink), 0.05)',
  color: 'var(--vg-text-strong)',
  fontSize: 13.5,
};

const ayudaAmarillaStyle = {
  color: 'var(--vg-f-ffcf7d)',
  fontSize: 12,
  lineHeight: 1.4,
};

const selectStyle = {
  ...inputStyle,
  appearance: 'auto',
  colorScheme: 'dark',
  cursor: 'pointer',
};

const primaryButtonStyle = {
  border: 'none',
  borderRadius: 999,
  padding: '10px 16px',
  background: 'linear-gradient(90deg, #1f7a3f 0%, #34d399 100%)',
  color: '#04140a',
  fontWeight: 800,
  cursor: 'pointer',
};

const backdropStyle = {
  position: 'fixed',
  inset: 0,
  background: 'rgba(0, 0, 0, 0.6)',
  display: 'grid',
  placeItems: 'center',
  zIndex: 1000,
  padding: 16,
};

const devolucionCardStyle = {
  width: '100%',
  maxWidth: 420,
  display: 'grid',
  gap: 10,
  borderRadius: 20,
  border: '1px solid var(--vg-f-ff9191-a300)',
  background: 'linear-gradient(180deg, var(--vg-s-1c0c0c-a980) 0%, var(--vg-s-0a0808-a990) 100%)',
  padding: '22px 22px 18px',
  boxShadow: '0 20px 50px rgba(0, 0, 0, calc(0.45 * var(--vg-shadow-k)))',
  maxHeight: 'calc(100vh - 32px)',
  overflowY: 'auto',
  overflowX: 'hidden',
  boxSizing: 'border-box',
};

const devolucionButtonStyle = {
  border: '1px solid var(--vg-f-ff7e7e-a400)',
  borderRadius: 999,
  padding: '10px 16px',
  background: 'rgba(145, 33, 33, 0.35)',
  color: 'var(--vg-f-ffd3d3)',
  fontWeight: 800,
  cursor: 'pointer',
};

export default NotasEntregaHistorialPage;

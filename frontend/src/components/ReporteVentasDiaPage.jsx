import { Fragment, useCallback, useEffect, useMemo, useState } from 'react';
import useMobileBackHandler from '../hooks/useMobileBackHandler';
import { getFechaSeleccionada, getRangoSeleccionado, setFechaSeleccionada } from '../utils/fechaContabilidad';
import BotonDescargarPdf from './BotonDescargarPdf';
import { DiaFecha } from './FiltroFechas';

function todayIso() {
  const now = new Date();
  const offset = now.getTimezoneOffset();
  const local = new Date(now.getTime() - offset * 60000);
  return local.toISOString().slice(0, 10);
}

function formatMonto(value) {
  const number = Number(value || 0);
  return number.toLocaleString('es-VE', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function getCookie(name) {
  const all = `; ${document.cookie}`;
  const parts = all.split(`; ${name}=`);
  if (parts.length === 2) {
    return parts.pop().split(';').shift();
  }
  return '';
}

const ESTADO_LABEL = {
  pendiente_pago: 'Pendiente',
  abonada_parcial: 'Abonada parcial',
  pagada: 'Pagada',
};

const FILAS_POR_PAGINA = 50;

function ReporteVentasDiaPage({ isMobile, onBack, rangoInicio }) {
  // El rango se lee una sola vez al montar (viene del cuadre por rango, ver
  // ReporteCuadreCajaRangoPage) — si esta presente, esta pantalla opera en
  // "modo rango": consulta desde/hasta en vez de un solo dia y no permite
  // corregir la cuenta de un pago (esa correccion necesita un dia puntual).
  const [rango] = useState(() => rangoInicio
    ? (rangoInicio.desde === rangoInicio.hasta ? null : rangoInicio)
    : getRangoSeleccionado());
  const [fecha, setFecha] = useState(() => rangoInicio?.desde || getFechaSeleccionada(todayIso()));
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [message, setMessage] = useState('');
  const [notaSeleccionadaId, setNotaSeleccionadaId] = useState(null);
  const [notaDetalle, setNotaDetalle] = useState(null);
  const [notaDetalleLoading, setNotaDetalleLoading] = useState(false);
  const [notaDetalleError, setNotaDetalleError] = useState('');
  const [editandoPagoId, setEditandoPagoId] = useState(null);
  const [nuevoMetodoId, setNuevoMetodoId] = useState('');
  const [motivoCambio, setMotivoCambio] = useState('');
  const [guardandoCambio, setGuardandoCambio] = useState(false);
  const [errorCambio, setErrorCambio] = useState('');
  const [filtroMetodo, setFiltroMetodo] = useState('');
  const [filtroNota, setFiltroNota] = useState('');
  const [filtroReferencia, setFiltroReferencia] = useState('');
  const [pagina, setPagina] = useState(0);

  const loadReport = useCallback(async (fechaConsultada) => {
    setLoading(true);
    setMessage('');
    try {
      const query = rango ? `desde=${rango.desde}&hasta=${rango.hasta}` : `fecha=${fechaConsultada}`;
      const response = await fetch(`/api/admin/reportes/ventas-dia/?${query}`, {
        credentials: 'include',
        cache: 'no-store',
      });
      const json = await response.json();
      if (!response.ok || !json.ok) {
        throw new Error(json.message || 'No se pudo cargar el detalle de ventas.');
      }
      setData(json);
    } catch (error) {
      setMessage(error.message || 'No se pudo cargar el detalle de ventas.');
      setData(null);
    } finally {
      setLoading(false);
    }
  }, [rango]);

  useEffect(() => {
    loadReport(fecha);
    if (!rango) {
      setFechaSeleccionada(fecha);
    }
  }, [fecha, loadReport, rango]);

  const abrirDetalleNota = async (notaId) => {
    setNotaSeleccionadaId(notaId);
    setNotaDetalle(null);
    setNotaDetalleError('');
    setNotaDetalleLoading(true);
    try {
      const response = await fetch(`/api/admin/reportes/ventas-dia/${notaId}/`, {
        credentials: 'include',
        cache: 'no-store',
      });
      const json = await response.json();
      if (!response.ok || !json.ok) {
        throw new Error(json.message || 'No se pudo cargar el detalle de la nota.');
      }
      setNotaDetalle(json);
    } catch (error) {
      setNotaDetalleError(error.message || 'No se pudo cargar el detalle de la nota.');
    } finally {
      setNotaDetalleLoading(false);
    }
  };

  const notas = data?.notas || [];
  const metodosPago = data?.metodos_pago || [];

  // Filtra sobre las notas ya cargadas (el reporte trae el dia/rango completo
  // de una vez) en vez de volver a pedirle al backend - el volumen tipico de
  // un dia o un rango no lo justifica y evita otro roundtrip por cada letra
  // que el usuario escribe en los filtros.
  const notasFiltradas = useMemo(() => {
    const metodoId = filtroMetodo;
    const numeroNota = filtroNota.trim().toLowerCase();
    const referencia = filtroReferencia.trim().toLowerCase();
    const filtrarPagos = Boolean(metodoId || referencia);

    return notas.reduce((resultado, nota) => {
      if (numeroNota && !(nota.codigo || '').toLowerCase().includes(numeroNota)) {
        return resultado;
      }

      const pagosVisibles = filtrarPagos
        ? nota.pagos.filter((pago) => (
          (!metodoId || String(pago.metodo_pago_id) === metodoId)
          && (!referencia || (pago.referencia || '').toLowerCase().includes(referencia))
        ))
        : nota.pagos;

      if (filtrarPagos && pagosVisibles.length === 0) {
        return resultado;
      }

      resultado.push(filtrarPagos ? { ...nota, pagos: pagosVisibles } : nota);
      return resultado;
    }, []);
  }, [notas, filtroMetodo, filtroNota, filtroReferencia]);

  const totalPaginas = Math.max(1, Math.ceil(notasFiltradas.length / FILAS_POR_PAGINA));
  const paginaActual = Math.min(pagina, totalPaginas - 1);
  const notasPagina = notasFiltradas.slice(paginaActual * FILAS_POR_PAGINA, (paginaActual + 1) * FILAS_POR_PAGINA);
  const hayFiltrosActivos = Boolean(filtroMetodo || filtroNota || filtroReferencia);

  const limpiarFiltros = () => {
    setFiltroMetodo('');
    setFiltroNota('');
    setFiltroReferencia('');
    setPagina(0);
  };

  const empezarCambioMetodo = (pago) => {
    setEditandoPagoId(pago.id);
    setNuevoMetodoId(String(pago.metodo_pago_id));
    setMotivoCambio('');
    setErrorCambio('');
  };

  const cancelarCambioMetodo = () => {
    setEditandoPagoId(null);
    setMotivoCambio('');
    setErrorCambio('');
  };

  const guardarCambioMetodo = async (pago) => {
    if (!motivoCambio.trim()) {
      setErrorCambio('Indica el motivo del cambio.');
      return;
    }
    if (Number(nuevoMetodoId) === pago.metodo_pago_id) {
      setErrorCambio('Selecciona una cuenta distinta a la actual.');
      return;
    }
    setGuardandoCambio(true);
    setErrorCambio('');
    try {
      const response = await fetch('/api/admin/reportes/cuadre-caja/', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCookie('csrftoken') || '' },
        credentials: 'include',
        body: JSON.stringify({
          action: 'cambiar_metodo_pago',
          tipo: 'pago',
          id: pago.id,
          metodo_pago_id: Number(nuevoMetodoId),
          motivo: motivoCambio.trim(),
          fecha,
        }),
      });
      const json = await response.json().catch(() => ({}));
      if (!response.ok || !json.ok) {
        throw new Error(json.message || 'No se pudo cambiar la cuenta de este pago.');
      }
      setEditandoPagoId(null);
      setMotivoCambio('');
      await loadReport(fecha);
    } catch (error) {
      setErrorCambio(error.message || 'No se pudo cambiar la cuenta de este pago.');
    } finally {
      setGuardandoCambio(false);
    }
  };

  return (
    <section style={containerStyle(isMobile)}>
      <div className="no-print" style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 12 }}>
        <button type="button" onClick={onBack} style={backButtonStyle}>
          ← Volver a {rangoInicio ? 'Inicio' : rango ? 'Cuadre de caja por rango' : 'Cuadre de caja'}
        </button>
        {/* PDF de las notas de entrega de este dia (o del rango que viene del cuadre por rango). */}
        <BotonDescargarPdf
          url="/api/admin/reportes/facturado-pdf/"
          params={rango ? { desde: rango.desde, hasta: rango.hasta } : { fecha }}
          onError={setMessage}
        >
          Descargar PDF
        </BotonDescargarPdf>
      </div>

      <div style={headerRowStyle(isMobile)}>
        <div>
          <h2 style={titleStyle(isMobile)}>Ventas {rango ? 'del rango' : 'del día'} — detalle</h2>
        </div>
        {rango ? (
          <div style={dateLabelStyle}>Rango<div style={{ color: 'var(--vg-text-strong)', fontWeight: 700 }}>{rango.desde} al {rango.hasta}</div></div>
        ) : (
          <DiaFecha value={fecha} onChange={setFecha} />
        )}
      </div>

      {message ? <div style={noticeStyle} className="no-print">{message}</div> : null}

      {loading ? <div style={emptyStyle}>Cargando ventas...</div> : null}

      {!loading && data ? (
        <section style={panelStyle}>
          <div style={sectionTitleStyle}>Notas de entrega — {rango ? `${rango.desde} al ${rango.hasta}` : fecha}</div>

          {notas.length > 0 ? (
            <div className="no-print" style={filtrosRowStyle(isMobile)}>
              <label style={dateLabelStyle}>
                Método de pago
                <select
                  value={filtroMetodo}
                  onChange={(event) => { setFiltroMetodo(event.target.value); setPagina(0); }}
                  style={filtroInputStyle}
                >
                  <option value="">Todos</option>
                  {metodosPago.map((metodo) => (
                    <option key={metodo.id} value={String(metodo.id)}>
                      {metodo.nombre} ({metodo.moneda === 'VES' ? 'Bs' : '$'})
                    </option>
                  ))}
                </select>
              </label>
              <label style={dateLabelStyle}>
                Número de nota
                <input
                  type="text"
                  placeholder="Ej. NE-0001"
                  value={filtroNota}
                  onChange={(event) => { setFiltroNota(event.target.value); setPagina(0); }}
                  style={filtroInputStyle}
                />
              </label>
              <label style={dateLabelStyle}>
                Número de referencia
                <input
                  type="text"
                  placeholder="Referencia de pago"
                  value={filtroReferencia}
                  onChange={(event) => { setFiltroReferencia(event.target.value); setPagina(0); }}
                  style={filtroInputStyle}
                />
              </label>
              {hayFiltrosActivos ? (
                <button type="button" onClick={limpiarFiltros} style={limpiarFiltrosButtonStyle}>
                  Limpiar filtros
                </button>
              ) : null}
            </div>
          ) : null}

          {notas.length === 0 ? (
            <div style={emptyStyle}>No se emitió ninguna nota de entrega en este período.</div>
          ) : notasFiltradas.length === 0 ? (
            <div style={emptyStyle}>Ninguna nota coincide con los filtros aplicados.</div>
          ) : (
            <div style={tableWrapStyle}>
              <div style={ventasTableStyle(rango)}>
                <div style={headStyle}>Nota</div>
                <div style={headStyle}>Fecha</div>
                <div style={headStyle}>Cliente</div>
                <div style={headStyle}>Monto ($)</div>
                <div style={headStyle}>Bs pagado</div>
                <div style={headStyle}>Método</div>
                <div style={headStyle}>Banco</div>
                <div style={headStyle}>Referencia</div>
                <div style={headStyle}>Estado</div>
                {!rango ? <div style={headStyle} className="no-print">Cuenta</div> : null}
                {notasPagina.map((nota) => {
                  const pagos = nota.pagos.length > 0 ? nota.pagos : [null];
                  return pagos.map((pago, index) => (
                    <Fragment key={`${nota.id}-${index}`}>
                      <div style={cellStyle}>
                        {index === 0 ? (
                          <button type="button" onClick={() => abrirDetalleNota(nota.id)} style={notaLinkStyle}>
                            {nota.codigo} →
                          </button>
                        ) : nota.codigo}
                        {nota.pagos.length > 1 ? <div style={secondaryAmountStyle}>Abono {index + 1} de {nota.pagos.length}</div> : null}
                      </div>
                      <div style={cellStyle}>
                        {index === 0 ? (
                          <>
                            {new Date(nota.fecha_emision).toLocaleDateString('es-VE')}
                            <div style={secondaryAmountStyle}>{new Date(nota.fecha_emision).toLocaleTimeString('es-VE')}</div>
                          </>
                        ) : '—'}
                      </div>
                      <div style={cellStyle}>{nota.cliente || '—'}</div>
                      <div style={cellStyle}>{index === 0 ? `$${formatMonto(nota.total)}` : '—'}</div>
                      <div style={cellStyle}>{pago && pago.monto_bs !== null ? `Bs. ${formatMonto(pago.monto_bs)}` : '—'}</div>
                      <div style={cellStyle}>
                        {pago ? `${pago.metodo_pago_nombre} (${pago.metodo_pago_moneda === 'VES' ? 'Bs' : '$'})` : '—'}
                        {pago && pago.ultima_correccion ? (
                          <div style={secondaryAmountStyle} title={pago.ultima_correccion.motivo}>
                            Corregido: {pago.ultima_correccion.metodo_anterior} → {pago.ultima_correccion.metodo_nuevo}
                          </div>
                        ) : null}
                      </div>
                      <div style={cellStyle}>{pago && pago.cuenta_bancaria ? pago.cuenta_bancaria : '—'}</div>
                      <div style={cellStyle}>{pago ? pago.referencia : '—'}</div>
                      <div style={cellStyle}>{index === 0 ? (ESTADO_LABEL[nota.estado] || nota.estado) : '—'}</div>
                      {!rango ? (
                        <div style={cellStyle} className="no-print">
                          {pago ? (
                            <button type="button" onClick={() => empezarCambioMetodo(pago)} style={cambiarCuentaButtonStyle}>
                              Cambiar
                            </button>
                          ) : '—'}
                        </div>
                      ) : null}
                      {!rango && pago && editandoPagoId === pago.id ? (
                        <div style={editRowWrapStyle} className="no-print">
                          <span style={{ color: 'var(--vg-f-d2c3c3)', fontSize: 13 }}>
                            Mover el pago de <strong>{pago.metodo_pago_nombre}</strong> a otra cuenta
                          </span>
                          <select
                            value={nuevoMetodoId}
                            onChange={(event) => setNuevoMetodoId(event.target.value)}
                            style={editSelectStyle}
                          >
                            {metodosPago.map((metodo) => (
                              <option key={metodo.id} value={metodo.id}>
                                {metodo.nombre} ({metodo.moneda === 'VES' ? 'Bs' : '$'})
                              </option>
                            ))}
                          </select>
                          <input
                            type="text"
                            placeholder="Motivo del cambio (obligatorio)"
                            value={motivoCambio}
                            onChange={(event) => setMotivoCambio(event.target.value)}
                            style={editInputStyle}
                          />
                          <div style={{ display: 'flex', gap: 8 }}>
                            <button
                              type="button"
                              onClick={() => guardarCambioMetodo(pago)}
                              disabled={guardandoCambio}
                              style={guardarCambioButtonStyle}
                            >
                              {guardandoCambio ? 'Guardando...' : 'Guardar'}
                            </button>
                            <button type="button" onClick={cancelarCambioMetodo} style={cancelarCambioButtonStyle}>
                              Cancelar
                            </button>
                          </div>
                          {errorCambio ? <div style={{ color: 'var(--vg-f-ffb0b0)', fontSize: 12.5 }}>{errorCambio}</div> : null}
                        </div>
                      ) : null}
                    </Fragment>
                  ));
                })}
              </div>
            </div>
          )}

          {notasFiltradas.length > FILAS_POR_PAGINA ? (
            <div className="no-print" style={paginacionRowStyle(isMobile)}>
              <div style={paginacionInfoStyle}>
                Mostrando {paginaActual * FILAS_POR_PAGINA + 1}–{Math.min((paginaActual + 1) * FILAS_POR_PAGINA, notasFiltradas.length)} de {notasFiltradas.length} nota(s)
              </div>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                <button
                  type="button"
                  onClick={() => setPagina((p) => Math.max(0, p - 1))}
                  disabled={paginaActual === 0}
                  style={paginacionButtonStyle(paginaActual === 0)}
                >
                  ← Anteriores
                </button>
                <span style={{ color: 'var(--vg-f-c8bbbb)', fontSize: 12.5 }}>Página {paginaActual + 1} de {totalPaginas}</span>
                <button
                  type="button"
                  onClick={() => setPagina((p) => Math.min(totalPaginas - 1, p + 1))}
                  disabled={paginaActual >= totalPaginas - 1}
                  style={paginacionButtonStyle(paginaActual >= totalPaginas - 1)}
                >
                  Siguientes →
                </button>
              </div>
            </div>
          ) : null}

          <div style={{ fontWeight: 700, color: 'var(--vg-text-strong)' }}>
            Total vendido: ${formatMonto(data.total_vendido)}
          </div>
        </section>
      ) : null}

      {notaSeleccionadaId ? (
        <NotaDetalleModal
          loading={notaDetalleLoading}
          error={notaDetalleError}
          detalle={notaDetalle}
          onClose={() => setNotaSeleccionadaId(null)}
        />
      ) : null}
    </section>
  );
}

function NotaDetalleModal({ loading, error, detalle, onClose }) {
  // Solo se monta mientras hay una nota seleccionada, asi que montado == abierto.
  useMobileBackHandler(true, onClose);
  const [reimprimiendo, setReimprimiendo] = useState(false);
  const [reimprimirMsg, setReimprimirMsg] = useState('');

  const handleReimprimir = async () => {
    if (!detalle) return;
    setReimprimiendo(true);
    setReimprimirMsg('');
    try {
      const response = await fetch(`/api/notas-entrega/${detalle.nota.id}/reimprimir/`, {
        method: 'POST',
        headers: { 'X-CSRFToken': getCookie('csrftoken') || '' },
        credentials: 'include',
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.ok) {
        throw new Error(data.message || 'No se pudo reimprimir la nota de entrega.');
      }
      setReimprimirMsg(data.message || `Nota ${detalle.nota.codigo} reenviada a la impresora.`);
    } catch (requestError) {
      setReimprimirMsg(requestError.message || 'No se pudo reimprimir la nota de entrega.');
    } finally {
      setReimprimiendo(false);
    }
  };

  return (
    <div style={modalBackdropStyle} onClick={onClose}>
      <div style={modalCardStyle} onClick={(event) => event.stopPropagation()}>
        <div style={modalHeaderStyle}>
          <div style={modalTitleStyle}>{detalle ? `Nota ${detalle.nota.codigo}` : 'Detalle de la nota'}</div>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
            {detalle ? (
              <button type="button" onClick={handleReimprimir} disabled={reimprimiendo} style={reimprimirButtonStyle}>
                {reimprimiendo ? 'Enviando...' : 'Reimprimir'}
              </button>
            ) : null}
            <button type="button" onClick={onClose} style={modalCloseButtonStyle}>✕</button>
          </div>
        </div>

        {reimprimirMsg ? <div style={secondaryAmountStyle}>{reimprimirMsg}</div> : null}
        {loading ? <div style={emptyStyle}>Cargando detalle...</div> : null}
        {error ? <div style={noticeStyle}>{error}</div> : null}

        {!loading && detalle ? (
          <>
            <div style={modalMetaGridStyle}>
              <div><span style={modalMetaLabelStyle}>Cliente</span><br />{detalle.nota.cliente || '—'}</div>
              <div><span style={modalMetaLabelStyle}>Mesa</span><br />{detalle.mesas.length ? detalle.mesas.join(', ') : '—'}</div>
              <div><span style={modalMetaLabelStyle}>Mesero</span><br />{detalle.meseros.length ? detalle.meseros.join(', ') : '—'}</div>
              <div><span style={modalMetaLabelStyle}>Estado</span><br />{ESTADO_LABEL[detalle.nota.estado] || detalle.nota.estado}</div>
              <div><span style={modalMetaLabelStyle}>Total</span><br />${formatMonto(detalle.nota.total)}</div>
            </div>

            <div style={modalItemsTitleStyle}>Lo que pidieron</div>
            {detalle.items.length === 0 ? (
              <div style={emptyStyle}>Esta nota no tiene pedidos asociados.</div>
            ) : (
              <div style={modalItemsListStyle}>
                {detalle.items.map((item, index) => (
                  <div key={index} style={modalItemRowStyle}>
                    <div style={modalItemNombreStyle}>
                      {item.venta_por_peso ? `${item.peso_gramos} g` : `${item.cantidad}x`} {item.producto}
                    </div>
                    {(item.adicionales.length > 0 || item.opciones.length > 0) ? (
                      <div style={modalItemExtraStyle}>
                        {[...item.adicionales, ...item.opciones].join(' · ')}
                      </div>
                    ) : null}
                  </div>
                ))}
              </div>
            )}

            {detalle.delivery && Number(detalle.delivery.monto) > 0 ? (
              <div style={modalItemRowStyle}>
                <div style={modalItemNombreStyle}>
                  Delivery{detalle.delivery.zona ? ` (${detalle.delivery.zona})` : ''}: ${formatMonto(detalle.delivery.monto)}
                </div>
                <div style={modalItemExtraStyle}>Ya incluido en el total de la nota.</div>
              </div>
            ) : null}
          </>
        ) : null}
      </div>
    </div>
  );
}

const containerStyle = (isMobile) => ({ display: 'grid', gap: 16, padding: isMobile ? 6 : 10 });
const headerRowStyle = (isMobile) => ({ display: 'flex', justifyContent: 'space-between', alignItems: isMobile ? 'flex-start' : 'center', flexDirection: isMobile ? 'column' : 'row', gap: 12 });
const titleStyle = (isMobile) => ({ margin: 0, color: 'var(--vg-text-strong)', fontSize: isMobile ? 28 : 34 });
const subtitleStyle = { margin: '8px 0 0', color: 'var(--vg-f-d2c3c3)' };
const dateLabelStyle = { display: 'flex', flexDirection: 'column', gap: 6, color: 'var(--vg-f-f2e6e6)', fontSize: 13, fontWeight: 700 };
const filtrosRowStyle = (isMobile) => ({
  display: 'flex', gap: 14, flexWrap: 'wrap', alignItems: isMobile ? 'stretch' : 'flex-end', flexDirection: isMobile ? 'column' : 'row',
});
const filtroInputStyle = { borderRadius: 12, border: '1px solid rgba(var(--vg-ink), 0.14)', background: 'var(--vg-s-161010)', padding: '10px 12px', color: 'var(--vg-text-strong)', minWidth: 180 };
const limpiarFiltrosButtonStyle = { border: '1px solid rgba(var(--vg-ink), 0.16)', borderRadius: 999, padding: '10px 16px', background: 'rgba(var(--vg-ink), 0.05)', color: 'var(--vg-f-ff9d9d)', fontWeight: 700, cursor: 'pointer', fontSize: 13 };
const paginacionRowStyle = (isMobile) => ({
  display: 'flex', justifyContent: 'space-between', alignItems: isMobile ? 'flex-start' : 'center', flexDirection: isMobile ? 'column' : 'row', gap: 10,
});
const paginacionInfoStyle = { color: 'var(--vg-f-c8bbbb)', fontSize: 12.5 };
const paginacionButtonStyle = (disabled) => ({
  border: '1px solid rgba(var(--vg-ink), 0.16)', borderRadius: 999, padding: '8px 14px',
  background: disabled ? 'rgba(var(--vg-ink), 0.02)' : 'rgba(var(--vg-ink), 0.05)',
  color: disabled ? '#7a6f6f' : 'var(--vg-text-strong)', fontWeight: 700, cursor: disabled ? 'default' : 'pointer', fontSize: 12.5,
});
const panelStyle = { display: 'grid', gap: 14, padding: 18, borderRadius: 20, border: '1px solid rgba(var(--vg-ink), 0.1)', background: 'linear-gradient(180deg, var(--vg-bg-card) 0%, var(--vg-s-080808-a980) 100%)' };
const sectionTitleStyle = { color: 'var(--vg-text-strong)', fontSize: 19, fontWeight: 700 };
const emptyStyle = { minHeight: 80, display: 'grid', placeItems: 'center', borderRadius: 14, border: '1px dashed rgba(var(--vg-ink), 0.12)', color: 'var(--vg-f-c8bbbb)' };
const tableWrapStyle = { overflowX: 'auto' };
const ventasTableStyle = (rango) => ({
  display: 'grid',
  gridTemplateColumns: rango
    ? 'minmax(110px,0.8fr) minmax(110px,0.7fr) minmax(120px,1fr) minmax(100px,0.7fr) minmax(120px,0.8fr) minmax(140px,0.9fr) minmax(120px,0.8fr) minmax(140px,1fr) minmax(110px,0.7fr)'
    : 'minmax(110px,0.8fr) minmax(110px,0.7fr) minmax(120px,1fr) minmax(100px,0.7fr) minmax(120px,0.8fr) minmax(140px,0.9fr) minmax(120px,0.8fr) minmax(140px,1fr) minmax(110px,0.7fr) minmax(100px,0.6fr)',
  minWidth: rango ? 1150 : 1250,
  border: '1px solid rgba(var(--vg-ink), 0.08)', borderRadius: 14, overflow: 'hidden',
});
const cambiarCuentaButtonStyle = { border: '1px solid rgba(var(--vg-ink), 0.16)', borderRadius: 999, padding: '5px 12px', background: 'rgba(var(--vg-ink), 0.05)', color: 'var(--vg-f-ff9d9d)', fontWeight: 700, cursor: 'pointer', fontSize: 12 };
const editRowWrapStyle = { gridColumn: '1 / -1', display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 10, padding: '12px 14px', borderTop: '1px solid rgba(var(--vg-ink), 0.08)', background: 'rgba(255,157,157,0.06)' };
const editSelectStyle = { borderRadius: 10, border: '1px solid rgba(var(--vg-ink), 0.16)', background: 'var(--vg-s-161010)', padding: '8px 10px', color: 'var(--vg-text-strong)', fontSize: 13 };
const editInputStyle = { borderRadius: 10, border: '1px solid rgba(var(--vg-ink), 0.16)', background: 'var(--vg-s-161010)', padding: '8px 10px', color: 'var(--vg-text-strong)', fontSize: 13, minWidth: 220, flex: 1 };
const guardarCambioButtonStyle = { border: 'none', borderRadius: 999, padding: '8px 16px', background: 'linear-gradient(90deg, #1d4ed8 0%, #3b82f6 100%)', color: '#fff', fontWeight: 700, cursor: 'pointer', fontSize: 12.5 };
const cancelarCambioButtonStyle = { border: '1px solid rgba(var(--vg-ink), 0.16)', borderRadius: 999, padding: '8px 16px', background: 'rgba(var(--vg-ink), 0.04)', color: 'var(--vg-text-strong)', fontWeight: 700, cursor: 'pointer', fontSize: 12.5 };
const headStyle = { padding: '12px 14px', background: 'rgba(var(--vg-ink), 0.06)', color: 'var(--vg-f-ffb0b0)', fontSize: 12, letterSpacing: '0.1em', textTransform: 'uppercase', fontWeight: 800 };
const cellStyle = { padding: '14px', borderTop: '1px solid rgba(var(--vg-ink), 0.08)', color: 'var(--vg-f-f2e6e6)', display: 'grid', alignContent: 'center' };
const secondaryAmountStyle = { color: 'var(--vg-f-c8bbbb)', fontSize: 12, marginTop: 2 };
const noticeStyle = { padding: '12px 14px', borderRadius: 12, border: '1px solid var(--vg-f-ff9191-a220)', background: 'rgba(255,98,98,0.12)', color: 'var(--vg-f-ffd8d8)' };
const backButtonStyle = { display: 'inline-flex', alignItems: 'center', gap: 6, width: 'fit-content', border: 'none', borderRadius: 999, padding: '11px 18px', background: 'linear-gradient(90deg, #1d4ed8 0%, #3b82f6 100%)', color: '#fff', fontWeight: 700, cursor: 'pointer', boxShadow: '0 8px 20px rgba(37, 99, 235, 0.35)' };
const notaLinkStyle = { border: 'none', background: 'none', color: 'var(--vg-f-ff9d9d)', fontWeight: 700, cursor: 'pointer', padding: 0, fontSize: 'inherit', fontFamily: 'inherit' };

const modalBackdropStyle = { position: 'fixed', inset: 0, zIndex: 1000, background: 'rgba(0,0,0,0.6)', display: 'grid', placeItems: 'center', padding: 16 };
const modalCardStyle = { width: '100%', maxWidth: 560, maxHeight: '85vh', overflowY: 'auto', borderRadius: 20, border: '1px solid var(--vg-f-ff9191-a300)', background: 'linear-gradient(180deg, var(--vg-s-1c0c0c-a980) 0%, var(--vg-s-0a0808-a990) 100%)', padding: '22px 22px 18px', boxShadow: '0 20px 50px rgba(0, 0, 0, calc(0.45 * var(--vg-shadow-k)))', display: 'grid', gap: 14 };
const modalHeaderStyle = { display: 'flex', justifyContent: 'space-between', alignItems: 'center' };
const modalTitleStyle = { color: 'var(--vg-text-strong)', fontSize: 19, fontWeight: 800 };
const modalCloseButtonStyle = { border: 'none', background: 'rgba(var(--vg-ink), 0.08)', color: 'var(--vg-text-strong)', width: 30, height: 30, borderRadius: 999, cursor: 'pointer', fontSize: 14 };
const reimprimirButtonStyle = { border: '1px solid rgba(var(--vg-ink), 0.16)', borderRadius: 999, padding: '6px 14px', background: 'rgba(var(--vg-ink), 0.06)', color: 'var(--vg-text-strong)', fontWeight: 700, cursor: 'pointer', fontSize: 12.5 };
const modalMetaGridStyle = { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(120px, 1fr))', gap: 12, color: 'var(--vg-f-f2e6e6)', fontSize: 14 };
const modalMetaLabelStyle = { color: 'var(--vg-f-ffb0b0)', fontSize: 11, fontWeight: 800, textTransform: 'uppercase', letterSpacing: '0.05em' };
const modalItemsTitleStyle = { color: 'var(--vg-text-strong)', fontSize: 15, fontWeight: 700, borderTop: '1px solid rgba(var(--vg-ink), 0.1)', paddingTop: 12 };
const modalItemsListStyle = { display: 'grid', gap: 10 };
const modalItemRowStyle = { padding: '10px 12px', borderRadius: 12, border: '1px solid rgba(var(--vg-ink), 0.08)', background: 'rgba(var(--vg-ink), 0.03)' };
const modalItemNombreStyle = { color: 'var(--vg-text-strong)', fontWeight: 700, fontSize: 14 };
const modalItemExtraStyle = { color: 'var(--vg-f-c8bbbb)', fontSize: 12.5, marginTop: 4 };

export default ReporteVentasDiaPage;

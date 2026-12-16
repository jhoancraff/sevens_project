import { Fragment, useCallback, useEffect, useMemo, useState } from 'react';
import useMobileBackHandler from '../hooks/useMobileBackHandler';
import { getFechaSeleccionada, getRangoSeleccionado, setFechaSeleccionada } from '../utils/fechaContabilidad';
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

const FILAS_POR_PAGINA = 50;

function ReportePropinasPage({ isMobile, onBack }) {
  // Ver el mismo comentario en ReporteVentasDiaPage: si viene de un cuadre por
  // rango, esta pantalla consulta el rango completo — reusando directamente
  // el endpoint de cuadre-caja-rango (que ya trae ingresos_extra_rango) en
  // vez del de cuadre-caja de un solo dia. Como es de solo lectura por rango,
  // tampoco se permite corregir la cuenta de un registro aca (esa correccion
  // necesita un dia puntual, ver reporte_cuadre_caja_view).
  const [rango] = useState(() => getRangoSeleccionado());
  const [fecha, setFecha] = useState(() => getFechaSeleccionada(todayIso()));
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [message, setMessage] = useState('');
  const [accionModal, setAccionModal] = useState(null);
  const [errorAccion, setErrorAccion] = useState('');
  const [guardando, setGuardando] = useState(false);
  const [filtroTipo, setFiltroTipo] = useState('');
  const [filtroMetodo, setFiltroMetodo] = useState('');
  const [pagina, setPagina] = useState(0);

  const loadReport = useCallback(async (fechaConsultada) => {
    setLoading(true);
    setMessage('');
    try {
      const url = rango
        ? `/api/admin/reportes/cuadre-caja-rango/?desde=${rango.desde}&hasta=${rango.hasta}`
        : `/api/admin/reportes/cuadre-caja/?fecha=${fechaConsultada}`;
      const response = await fetch(url, {
        credentials: 'include',
        cache: 'no-store',
      });
      const json = await response.json();
      if (!response.ok || !json.ok) {
        throw new Error(json.message || 'No se pudo cargar las propinas y excedentes.');
      }
      setData(json);
    } catch (error) {
      setMessage(error.message || 'No se pudo cargar las propinas y excedentes.');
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

  // Igual que en ReporteVentasDiaPage: no se aplica directo desde el <select>,
  // abre un modal que pide el motivo (obligatorio, queda en la auditoria —
  // ver VGCorreccionMetodoPago) y hay que confirmar ahi.
  const abrirCambioMetodo = (id, metodoActualId, metodoActualNombre, metodoNuevoId, metodoNuevoNombre) => {
    setAccionModal({ id, metodoActualId, metodoActualNombre, metodoNuevoId, metodoNuevoNombre });
  };

  const confirmarAccion = async (motivo) => {
    if (!accionModal) {
      return;
    }
    const { id, metodoNuevoId, anular } = accionModal;
    setErrorAccion('');
    setGuardando(true);
    setMessage('');
    try {
      const response = await fetch('/api/admin/reportes/cuadre-caja/', {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          action: anular ? 'anular_ingreso_extra' : 'cambiar_metodo_pago',
          fecha, tipo: 'ingreso_extra', id, metodo_pago_id: anular ? accionModal.metodo_pago_id : metodoNuevoId, motivo,
        }),
      });
      const json = await response.json();
      if (!response.ok || !json.ok) {
        throw new Error(json.message || 'No se pudo guardar la operación.');
      }
      setAccionModal(null);
      await loadReport(fecha);
      setMessage((error) => error || json.message);
    } catch (error) {
      setErrorAccion(error.message || 'No se pudo guardar la operación.');
    } finally {
      setGuardando(false);
    }
  };

  const metodosPago = data?.metodos_pago || [];
  const ingresosExtra = rango ? (data?.ingresos_extra_rango || []) : (data?.ingresos_extra_dia || []);
  const totalIngresosExtra = rango ? data?.total_ingresos_extra_rango : data?.total_ingresos_extra_dia;

  const metodosDisponibles = useMemo(() => (
    Array.from(new Set(ingresosExtra.map((item) => item.metodo_pago_nombre).filter(Boolean))).sort()
  ), [ingresosExtra]);

  const ingresosFiltrados = useMemo(() => {
    if (!filtroTipo && !filtroMetodo) {
      return ingresosExtra;
    }
    return ingresosExtra.filter((item) => {
      if (filtroTipo && item.tipo !== filtroTipo) {
        return false;
      }
      if (filtroMetodo && item.metodo_pago_nombre !== filtroMetodo) {
        return false;
      }
      return true;
    });
  }, [ingresosExtra, filtroTipo, filtroMetodo]);

  const totalPaginas = Math.max(1, Math.ceil(ingresosFiltrados.length / FILAS_POR_PAGINA));
  const paginaActual = Math.min(pagina, totalPaginas - 1);
  const ingresosPagina = ingresosFiltrados.slice(paginaActual * FILAS_POR_PAGINA, (paginaActual + 1) * FILAS_POR_PAGINA);
  const hayFiltrosActivos = Boolean(filtroTipo || filtroMetodo);

  const limpiarFiltros = () => {
    setFiltroTipo('');
    setFiltroMetodo('');
    setPagina(0);
  };

  return (
    <section style={containerStyle(isMobile)}>
      <div className="no-print" style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 12 }}>
        <button type="button" onClick={onBack} style={backButtonStyle}>
          ← Volver a Cuadre de caja{rango ? ' por rango' : ''}
        </button>
        <button type="button" onClick={() => window.print()} style={printButtonStyle}>
          Imprimir / Guardar PDF
        </button>
      </div>

      <div style={headerRowStyle(isMobile)}>
        <div>
          <h2 style={titleStyle(isMobile)}>Propinas y excedentes</h2>
        </div>
        {rango ? (
          <div style={dateLabelStyle}>Rango<div style={{ color: 'var(--vg-text-strong)', fontWeight: 700 }}>{rango.desde} al {rango.hasta}</div></div>
        ) : (
          <DiaFecha value={fecha} onChange={setFecha} />
        )}
      </div>

      {message ? <div style={noticeStyle} className="no-print">{message}</div> : null}

      {loading ? <div style={emptyStyle}>Cargando propinas y excedentes...</div> : null}

      {!loading && data ? (
        <section style={panelStyle}>
          <div style={sectionTitleStyle}>Propinas y pagos extra — {rango ? `${rango.desde} al ${rango.hasta}` : fecha}</div>

          {ingresosExtra.length > 0 ? (
            <div className="no-print" style={filtrosRowStyle(isMobile)}>
              <label style={dateLabelStyle}>
                Tipo
                <select
                  value={filtroTipo}
                  onChange={(event) => { setFiltroTipo(event.target.value); setPagina(0); }}
                  style={filtroInputStyle}
                >
                  <option value="">Todos</option>
                  <option value="propina">Propina</option>
                  <option value="pago_extra">Pago extra</option>
                </select>
              </label>
              <label style={dateLabelStyle}>
                Método de pago
                <select
                  value={filtroMetodo}
                  onChange={(event) => { setFiltroMetodo(event.target.value); setPagina(0); }}
                  style={filtroInputStyle}
                >
                  <option value="">Todos</option>
                  {metodosDisponibles.map((nombre) => (
                    <option key={nombre} value={nombre}>{nombre}</option>
                  ))}
                </select>
              </label>
              {hayFiltrosActivos ? (
                <button type="button" onClick={limpiarFiltros} style={limpiarFiltrosButtonStyle}>
                  Limpiar filtros
                </button>
              ) : null}
            </div>
          ) : null}

          {ingresosExtra.length === 0 ? (
            <div style={emptyStyle}>No se registró ninguna propina ni pago extra en este período.</div>
          ) : ingresosFiltrados.length === 0 ? (
            <div style={emptyStyle}>Ningún registro coincide con los filtros aplicados.</div>
          ) : (
            <div style={tableWrapStyle}>
              <div style={ingresoExtraTableStyle(rango)}>
                <div style={headStyle}>Tipo</div>
                <div style={headStyle}>Monto</div>
                {!rango ? <div style={headStyle}>Cuenta</div> : <div style={headStyle}>Método</div>}
                <div style={headStyle}>Registrado por</div>
                <div style={headStyle}>{rango ? 'Fecha' : 'Hora'}</div>
                <div style={headStyle}>Descripción</div>
                {ingresosPagina.map((item) => (
                  <Fragment key={item.id}>
                    <div style={cellStyle}>
                      {item.tipo_label}
                      {!rango && data.puede_anular_extra && (
                        item.bloqueo_anulacion ? (
                          <small className="no-print" style={{ opacity: 0.75 }}>{item.bloqueo_anulacion}</small>
                        ) : (
                          <button
                            type="button" className="no-print" style={anularStyle}
                            aria-label={`Anular ${item.tipo_label.toLowerCase()} #${item.id}`}
                            onClick={() => setAccionModal({ ...item, anular: true })}
                          >Anular</button>
                        )
                      )}
                    </div>
                    <div style={cellStyle}>
                      {item.moneda === 'VES' && item.tasa_cambio_referencia ? (
                        <>
                          {/* Siempre con la tasa que se congeló al registrar este ingreso —
                              nunca la de hoy: esto es un registro histórico, no debe cambiar
                              de valor cada vez que se refresca el cache del BCV. */}
                          Bs. {formatMonto(Number(item.monto) * Number(item.tasa_cambio_referencia))}
                          <span style={secondaryAmountStyle}> (${formatMonto(item.monto)})</span>
                        </>
                      ) : (
                        <>${formatMonto(item.monto)}</>
                      )}
                    </div>
                    {!rango ? (
                      <div style={cellStyle}>
                        <select
                          value={item.metodo_pago_id}
                          onChange={(event) => {
                            const nuevoId = Number(event.target.value);
                            const nuevo = metodosPago.find((m) => m.id === nuevoId);
                            if (!nuevo || nuevoId === item.metodo_pago_id) return;
                            abrirCambioMetodo(item.id, item.metodo_pago_id, item.metodo_pago_nombre, nuevoId, nuevo.nombre);
                          }}
                          style={cuentaSelectStyle}
                          className="admin-dark-select"
                        >
                          {metodosPago.map((metodo) => (
                            <option key={metodo.id} value={metodo.id}>{metodo.nombre}</option>
                          ))}
                        </select>
                      </div>
                    ) : (
                      <div style={cellStyle}>{item.metodo_pago_nombre}</div>
                    )}
                    <div style={cellStyle}>{item.registrado_por || '—'}</div>
                    <div style={cellStyle}>
                      {rango
                        ? new Date(item.fecha_creacion).toLocaleDateString('es-VE')
                        : new Date(item.fecha_creacion).toLocaleTimeString('es-VE')}
                    </div>
                    <div style={cellStyle}>{item.descripcion || '—'}</div>
                    {!rango && item.ultima_correccion ? (
                      <div style={correccionNotaStyle}>
                        ✎ Corregido de {item.ultima_correccion.metodo_anterior} a {item.ultima_correccion.metodo_nuevo} por{' '}
                        {item.ultima_correccion.corregido_por || '—'}: “{item.ultima_correccion.motivo}”
                      </div>
                    ) : null}
                  </Fragment>
                ))}
              </div>
            </div>
          )}

          {ingresosFiltrados.length > FILAS_POR_PAGINA ? (
            <div className="no-print" style={paginacionRowStyle(isMobile)}>
              <div style={paginacionInfoStyle}>
                Mostrando {paginaActual * FILAS_POR_PAGINA + 1}–{Math.min((paginaActual + 1) * FILAS_POR_PAGINA, ingresosFiltrados.length)} de {ingresosFiltrados.length} registro(s)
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
            Total propinas/extra: ${formatMonto(totalIngresosExtra)}
          </div>
        </section>
      ) : null}

      {!loading && data?.anulaciones_extra?.length > 0 && (
        <details style={panelStyle} className="no-print">
          <summary style={{ cursor: 'pointer' }}>Anulaciones ({data.anulaciones_extra.length}) · Excluidas del total</summary>
          {data.anulaciones_extra.map((item) => (
            <div key={item.id} style={{ ...cellStyle, gap: 5, overflowWrap: 'anywhere' }}>
              <strong>{item.tipo_label} #{item.id} · {montoRegistro(item)} · {item.metodo_pago_nombre}</strong>
              <span>Registro del {new Date(item.fecha_creacion).toLocaleString('es-VE')} por {item.registrado_por || '—'}</span>
              <span>Anulación del {new Date(item.fecha_anulacion).toLocaleString('es-VE')} por {item.anulado_por}</span>
              <span>Motivo: {item.motivo_anulacion}</span>
            </div>
          ))}
        </details>
      )}

      {accionModal ? (
        <AccionIngresoModal
          info={accionModal}
          busy={guardando}
          error={errorAccion}
          onClose={() => { if (!guardando) { setAccionModal(null); setErrorAccion(''); } }}
          onConfirm={confirmarAccion}
        />
      ) : null}
    </section>
  );
}

function montoRegistro(item) {
  return item.moneda === 'VES' && item.tasa_cambio_referencia
    ? `Bs. ${formatMonto(Number(item.monto) * Number(item.tasa_cambio_referencia))}`
    : `$${formatMonto(item.monto)}`;
}

function AccionIngresoModal({ info, busy, error, onClose, onConfirm }) {
  // Solo se monta mientras hay un cambio en curso, así que montado == abierto.
  useMobileBackHandler(true, onClose);
  const [motivo, setMotivo] = useState('');

  return (
    <div style={modalBackdropStyle} onClick={busy ? undefined : onClose}>
      <div role="dialog" aria-modal="true" aria-labelledby="accion-titulo" style={modalCardStyle} onClick={(event) => event.stopPropagation()}>
        <div id="accion-titulo" style={modalTitleStyle}>{info.anular ? `Anular ${info.tipo_label.toLowerCase()} #${info.id}` : 'Cambiar cuenta'}</div>
        {info.anular ? (
          <p style={modalDescStyle}>
            Se descontarán <strong>{montoRegistro(info)}</strong> de {info.metodo_pago_nombre}
            {info.lote_pos_codigo ? ` y del lote ${info.lote_pos_codigo}` : ''}. El registro quedará en el historial de anulaciones.
          </p>
        ) : (
          <p style={modalDescStyle}>
            Vas a mover este registro de <strong>{info.metodoActualNombre}</strong> a{' '}
            <strong>{info.metodoNuevoNombre}</strong>. Queda guardado para auditoría.
          </p>
        )}
        {error && <div role="alert" style={noticeStyle}>{error}</div>}
        <label style={modalFieldLabelStyle}>
          {info.anular ? 'Motivo de la anulación *' : 'Motivo del cambio *'}
          <textarea
            value={motivo}
            onChange={(event) => setMotivo(event.target.value)}
            style={modalTextareaStyle}
            maxLength={info.anular ? 500 : undefined}
            placeholder={info.anular ? 'Ej. Se registró dos veces' : 'Ej. Se registró en efectivo pero llegó por pago móvil'}
            rows={3}
            autoFocus
          />
        </label>
        <div style={modalFooterStyle}>
          <button type="button" onClick={onClose} style={secondaryModalButtonStyle} disabled={busy}>
            Cancelar
          </button>
          <button
            type="button"
            onClick={() => onConfirm(motivo.trim())}
            style={primaryButtonStyle}
            disabled={busy || !motivo.trim()}
          >
            {busy ? 'Guardando...' : info.anular ? 'Confirmar anulación' : 'Confirmar cambio'}
          </button>
        </div>
      </div>
    </div>
  );
}

const anularStyle = { cursor: 'pointer', justifySelf: 'start', marginTop: 6, padding: '6px 12px', borderRadius: 8, color: 'var(--vg-f-ff9191, #ff9191)', border: '1px solid var(--vg-f-ff9191-a300)', background: 'transparent' };
const containerStyle = (isMobile) => ({ display: 'grid', gap: 16, padding: isMobile ? 6 : 10 });
const headerRowStyle = (isMobile) => ({ display: 'flex', justifyContent: 'space-between', alignItems: isMobile ? 'flex-start' : 'center', flexDirection: isMobile ? 'column' : 'row', gap: 12 });
const titleStyle = (isMobile) => ({ margin: 0, color: 'var(--vg-text-strong)', fontSize: isMobile ? 28 : 34 });
const subtitleStyle = { margin: '8px 0 0', color: 'var(--vg-f-d2c3c3)', maxWidth: 640 };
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
const ingresoExtraTableStyle = (rango) => ({
  display: 'grid',
  gridTemplateColumns: 'minmax(100px,0.7fr) minmax(90px,0.6fr) minmax(170px,1fr) minmax(140px,0.9fr) minmax(90px,0.6fr) minmax(160px,1.2fr)',
  minWidth: rango ? 820 : 880,
  border: '1px solid rgba(var(--vg-ink), 0.08)', borderRadius: 14, overflow: 'hidden',
});
const cuentaSelectStyle = { borderRadius: 10, border: '1px solid rgba(var(--vg-ink), 0.2)', background: 'rgba(0,0,0,0.3)', color: 'var(--vg-text-strong)', padding: '6px 8px', fontSize: 13, width: '100%' };
const correccionNotaStyle = { gridColumn: '1 / -1', padding: '2px 14px 10px', fontSize: 11.5, color: 'var(--vg-f-ffcf85)', fontStyle: 'italic' };
const headStyle = { padding: '12px 14px', background: 'rgba(var(--vg-ink), 0.06)', color: 'var(--vg-f-ffb0b0)', fontSize: 12, letterSpacing: '0.1em', textTransform: 'uppercase', fontWeight: 800 };
const cellStyle = { padding: '14px', borderTop: '1px solid rgba(var(--vg-ink), 0.08)', color: 'var(--vg-f-f2e6e6)', display: 'grid', alignContent: 'center' };
const secondaryAmountStyle = { color: 'var(--vg-f-c8bbbb)', fontSize: 12, marginLeft: 6 };
const noticeStyle = { padding: '12px 14px', borderRadius: 12, border: '1px solid var(--vg-f-ff9191-a220)', background: 'rgba(255,98,98,0.12)', color: 'var(--vg-f-ffd8d8)' };
const printButtonStyle = { border: '1px solid rgba(var(--vg-ink), 0.14)', borderRadius: 999, padding: '10px 16px', background: 'rgba(var(--vg-ink), 0.04)', color: 'var(--vg-text-strong)', fontWeight: 700, cursor: 'pointer' };
const backButtonStyle = { display: 'inline-flex', alignItems: 'center', gap: 6, width: 'fit-content', border: 'none', borderRadius: 999, padding: '11px 18px', background: 'linear-gradient(90deg, #1d4ed8 0%, #3b82f6 100%)', color: '#fff', fontWeight: 700, cursor: 'pointer', boxShadow: '0 8px 20px rgba(37, 99, 235, 0.35)' };
const primaryButtonStyle = { border: 'none', borderRadius: 999, padding: '10px 16px', background: 'linear-gradient(90deg, #bf1f1f 0%, var(--vg-accent-primary) 100%)', color: '#fff', fontWeight: 700, cursor: 'pointer' };

const modalBackdropStyle = { position: 'fixed', inset: 0, zIndex: 1000, background: 'rgba(0,0,0,0.6)', display: 'grid', placeItems: 'center', padding: 16 };
const modalCardStyle = { width: '100%', maxWidth: 440, borderRadius: 20, border: '1px solid var(--vg-f-ff9191-a300)', background: 'linear-gradient(180deg, var(--vg-s-1c0c0c-a980) 0%, var(--vg-s-0a0808-a990) 100%)', padding: '22px 22px 18px', boxShadow: '0 20px 50px rgba(0, 0, 0, calc(0.45 * var(--vg-shadow-k)))', display: 'grid', gap: 12 };
const modalTitleStyle = { color: 'var(--vg-text-strong)', fontSize: 19, fontWeight: 800 };
const modalDescStyle = { margin: 0, color: 'var(--vg-f-d2c3c3)', lineHeight: 1.55, fontSize: 13.5 };
const modalFieldLabelStyle = { display: 'grid', gap: 6, color: 'var(--vg-f-e8dede)', fontSize: 13, fontWeight: 700 };
const modalTextareaStyle = { width: '100%', boxSizing: 'border-box', borderRadius: 12, border: '1px solid rgba(var(--vg-ink), 0.14)', background: 'var(--vg-s-161010)', padding: '10px 12px', color: 'var(--vg-f-fff4f4)', fontSize: 14, fontFamily: 'inherit', resize: 'vertical' };
const modalFooterStyle = { display: 'flex', justifyContent: 'flex-end', gap: 10, marginTop: 6, flexWrap: 'wrap' };
const secondaryModalButtonStyle = { border: '1px solid rgba(var(--vg-ink), 0.16)', borderRadius: 999, padding: '10px 16px', background: 'rgba(var(--vg-ink), 0.05)', color: 'var(--vg-text-strong)', fontWeight: 700, cursor: 'pointer' };

export default ReportePropinasPage;

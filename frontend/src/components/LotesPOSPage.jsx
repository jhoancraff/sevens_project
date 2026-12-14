import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Toast from './Toast';
import './LotesPOSPage.css';
import useToast from '../hooks/useToast';
import {
  ESTADO_LOTE_ESTILO,
  formatFecha,
  formatFechaHora,
  formatMonto,
  imprimirLoteEnNavegador,
  postLotePos,
} from '../utils/lotesPos';
import { RangoFechas } from './FiltroFechas';

async function obtenerDetalle(id) {
  const response = await fetch(`/api/admin/lotes-pos/?lote_id=${id}`, { credentials: 'include', cache: 'no-store' });
  const json = await response.json();
  if (!response.ok || !json.ok) throw new Error(json.message || 'No se pudo cargar el detalle del lote.');
  return json.lote;
}

function todayIso() {
  const now = new Date();
  const offset = now.getTimezoneOffset();
  const local = new Date(now.getTime() - offset * 60000);
  return local.toISOString().slice(0, 10);
}

function daysAgoIso(days) {
  const now = new Date();
  now.setDate(now.getDate() - days);
  const local = new Date(now.getTime() - now.getTimezoneOffset() * 60000);
  return local.toISOString().slice(0, 10);
}

const ESTADOS = [
  ['', 'Todos'],
  ['abierto', 'Abiertos'],
  ['cerrado', 'Cerrados (por acreditar)'],
  ['acreditado', 'Acreditados'],
  ['anulado', 'Anulados'],
];

const MOTIVO_TITULOS = {
  reabrir: 'Reabrir lote',
  anular: 'Anular lote',
  revertir: 'Revertir acreditación',
};

const MOTIVO_AYUDA = {
  reabrir: 'El lote vuelve a estar abierto y recibirá cobros de nuevo. Solo se puede si el método no tiene otro lote abierto.',
  anular: 'El lote queda anulado; sus cobros pasan al lote abierto actual del método.',
  revertir: 'El monto se quita del saldo de la cuenta y el lote vuelve a quedar cerrado (por acreditar).',
};

// Lotes de punto de venta (POS): el dinero cobrado por punto de venta no suma al
// saldo de la cuenta hasta que se acredita. Flujo: el lote se cierra (a mano o al
// cerrar la caja); cuando el personal revisa el punto/banco y el lote cayo, toca
// "Acreditar" y el monto suma de una vez a la cuenta.
function LotesPOSPage({ isMobile, onBack }) {
  const [desde, setDesde] = useState(() => daysAgoIso(30));
  const [hasta, setHasta] = useState(todayIso());
  const [estado, setEstado] = useState('');
  const [metodoId, setMetodoId] = useState('');
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [working, setWorking] = useState(false);
  const [modal, setModal] = useState(null); // { modo: 'detalle' | 'reabrir' | 'anular' | 'revertir', lote }
  const { toast, showSuccess, showError, hideToast } = useToast();

  const loadLotes = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const params = new URLSearchParams({ desde, hasta });
      if (estado) params.set('estado', estado);
      if (metodoId) params.set('metodo_pago_id', metodoId);
      const response = await fetch(`/api/admin/lotes-pos/?${params.toString()}`, { credentials: 'include', cache: 'no-store' });
      const json = await response.json();
      if (!response.ok || !json.ok) {
        throw new Error(json.message || 'No se pudieron cargar los lotes.');
      }
      setData(json);
    } catch (requestError) {
      setError(requestError.message || 'No se pudieron cargar los lotes.');
      setData(null);
    } finally {
      setLoading(false);
    }
  }, [desde, hasta, estado, metodoId]);

  useEffect(() => {
    loadLotes();
  }, [loadLotes]);

  const lotes = data?.lotes || [];
  const esAdmin = Boolean(data?.es_admin);

  const porAcreditar = useMemo(() => {
    const pendientes = lotes.filter((lote) => lote.estado === 'abierto' || lote.estado === 'cerrado');
    return {
      cantidad: pendientes.length,
      total: pendientes.reduce((acc, lote) => acc + Number(lote.monto_usd || 0), 0),
    };
  }, [lotes]);

  const ejecutar = async (payload, confirmacion) => {
    if (confirmacion && !window.confirm(confirmacion)) {
      return;
    }
    setWorking(true);
    try {
      const json = await postLotePos(payload);
      showSuccess(json.message || 'Listo.');
      await loadLotes();
    } catch (requestError) {
      showError(requestError.message);
    } finally {
      setWorking(false);
    }
  };

  const cerrarLote = (lote) => ejecutar(
    { action: 'cerrar_lote', lote_id: lote.id },
    `¿Cerrar ${lote.codigo} por Bs ${formatMonto(lote.monto_bs)}? Se imprimirá el detalle de cada cobro para compararlo con el cierre del punto, y los próximos cobros de ${lote.metodo_pago_nombre} abrirán un lote nuevo.`,
  );

  // Reimprime en la impresora de caja el detalle del lote (un renglon por cobro, con su nota de entrega).
  const imprimirLote = (lote) => ejecutar({ action: 'imprimir_lote', lote_id: lote.id });

  // Misma informacion en una hoja para imprimir desde la PC (si la impresora termica no esta disponible).
  const imprimirEnPc = async (lote) => {
    setWorking(true);
    try {
      imprimirLoteEnNavegador(await obtenerDetalle(lote.id));
    } catch (requestError) {
      showError(requestError.message);
    } finally {
      setWorking(false);
    }
  };

  const acreditarLote = (lote) => ejecutar(
    { action: 'acreditar_lote', lote_id: lote.id },
    `¿El ${lote.codigo} ya cayó en el banco? Se sumarán Bs ${formatMonto(lote.monto_bs)} ($${formatMonto(lote.monto_usd)}) al saldo de ${lote.metodo_pago_nombre}.`,
  );

  return (
    <section style={containerStyle(isMobile)}>
      <Toast toast={toast} onClose={hideToast} />

      <div className="no-print">
        <button type="button" onClick={onBack} style={backButtonStyle}>← Volver a Contabilidad</button>
      </div>

      <div>
        <h2 style={titleStyle(isMobile)}>Lotes de punto de venta</h2>
        <p style={subtitleStyle}>
          El dinero cobrado por punto de venta no suma a la cuenta hasta que el lote se acredita. Cierra el lote y, cuando revises el punto
          o el banco y el lote haya caído, toca <strong>Acreditar</strong>: el monto se suma de una vez al saldo.
        </p>
      </div>

      <section style={panelStyle}>
        <div className="no-print" style={filtrosStyle(isMobile)}>
          <RangoFechas
            desde={desde}
            hasta={hasta}
            onChange={(rango) => { setDesde(rango.desde); setHasta(rango.hasta); }}
          />
          <label style={fieldStyle}>Estado
            <select value={estado} onChange={(event) => setEstado(event.target.value)} style={inputStyle} className="admin-dark-select">
              {ESTADOS.map(([valor, etiqueta]) => <option key={valor} value={valor}>{etiqueta}</option>)}
            </select>
          </label>
          <label style={fieldStyle}>Método
            <select value={metodoId} onChange={(event) => setMetodoId(event.target.value)} style={inputStyle} className="admin-dark-select">
              <option value="">Todos</option>
              {(data?.metodos_pos || []).map((metodo) => <option key={metodo.id} value={metodo.id}>{metodo.nombre}</option>)}
            </select>
          </label>
        </div>
        <div style={{ color: 'var(--vg-f-c8bbbb)', fontSize: 13 }}>
          {porAcreditar.cantidad} lote(s) sin acreditar · <strong style={{ color: 'var(--vg-f-ffe3a3)' }}>${formatMonto(porAcreditar.total)}</strong> por acreditar
          <span style={{ color: 'var(--vg-f-a89999)' }}> (los lotes abiertos o cerrados siempre se muestran, sin importar el rango)</span>
        </div>

        {loading ? <div style={emptyStyle}>Cargando lotes...</div> : null}
        {!loading && error ? <div style={noticeStyle}>{error}</div> : null}
        {!loading && !error && lotes.length === 0 ? <div style={emptyStyle}>No hay lotes en este rango.</div> : null}

        {!loading && !error && lotes.length > 0 ? (
          <div style={tableWrapStyle}>
            <div style={tableStyle}>
              <div style={headStyle}>Lote</div>
              <div style={headStyle}>Método</div>
              <div style={headStyle}>Operación</div>
              <div style={headStyle}>Cobros</div>
              <div style={headStyle}>Monto</div>
              <div style={headStyle}>Estado</div>
              <div style={headStyle}>Acciones</div>
              {lotes.map((lote) => (
                <Fragment key={lote.id}>
                  <div style={cellStyle}><strong>{lote.codigo}</strong></div>
                  <div style={cellStyle}>
                    {lote.metodo_pago_nombre}
                    {lote.cuenta_bancaria ? <span style={mutedStyle}>{lote.cuenta_bancaria}</span> : null}
                  </div>
                  <div style={cellStyle}>{formatFecha(lote.fecha_operacion)}</div>
                  <div style={cellStyle}>{lote.num_pagos}</div>
                  <div style={cellStyle}>
                    <strong>Bs {formatMonto(lote.monto_bs)}</strong>
                    <span style={mutedStyle}>${formatMonto(lote.monto_usd)}</span>
                  </div>
                  <div style={cellStyle}>
                    <span style={{ ...badgeStyle, ...(ESTADO_LOTE_ESTILO[lote.estado] || {}) }}>{lote.estado_label}</span>
                    {lote.estado === 'acreditado' ? <span style={mutedStyle}>{formatFecha(lote.fecha_abono)}</span> : null}
                  </div>
                  <div style={cellActionsStyle}>
                    <button type="button" style={miniButtonStyle} onClick={() => setModal({ modo: 'detalle', lote })}>Ver</button>
                    {lote.estado === 'abierto' && lote.num_pagos > 0 ? (
                      <button type="button" style={miniButtonStyle} disabled={working} onClick={() => cerrarLote(lote)}>Cerrar lote</button>
                    ) : null}
                    {lote.estado !== 'anulado' && lote.num_pagos > 0 ? (
                      <button type="button" style={miniButtonStyle} disabled={working} onClick={() => imprimirLote(lote)}>Imprimir</button>
                    ) : null}
                    {lote.estado === 'cerrado' ? (
                      <button type="button" style={miniPrimaryStyle} disabled={working} onClick={() => acreditarLote(lote)}>Acreditar</button>
                    ) : null}
                    {esAdmin && lote.estado === 'cerrado' ? (
                      <>
                        <button type="button" style={miniButtonStyle} onClick={() => setModal({ modo: 'reabrir', lote })}>Reabrir</button>
                        <button type="button" style={miniDangerStyle} onClick={() => setModal({ modo: 'anular', lote })}>Anular</button>
                      </>
                    ) : null}
                    {esAdmin && lote.estado === 'acreditado' ? (
                      <button type="button" style={miniDangerStyle} onClick={() => setModal({ modo: 'revertir', lote })}>Revertir</button>
                    ) : null}
                    {esAdmin && lote.estado === 'abierto' && lote.num_pagos === 0 ? (
                      <button type="button" style={miniDangerStyle} onClick={() => setModal({ modo: 'anular', lote })}>Anular</button>
                    ) : null}
                  </div>
                </Fragment>
              ))}
            </div>
          </div>
        ) : null}
      </section>

      {modal ? (
        <LoteModal
          modo={modal.modo}
          lote={modal.lote}
          onClose={() => setModal(null)}
          esAdmin={esAdmin}
          onPrintLote={imprimirLote}
          onPrintPc={imprimirEnPc}
          onDone={(mensaje) => {
            setModal(null);
            showSuccess(mensaje);
            loadLotes();
          }}
        />
      ) : null}
    </section>
  );
}

// Detalle de un lote (con sus cobros) y las acciones que piden motivo
// (reabrir, anular, revertir una acreditacion).
function LoteModal({ modo, lote: loteInicial, onClose, onDone, onPrintLote, onPrintPc, esAdmin }) {
  const [lote, setLote] = useState(loteInicial);
  const [motivo, setMotivo] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [moviendo, setMoviendo] = useState(null);

  useEffect(() => {
    if (modo !== 'detalle') return undefined;
    let cancelado = false;
    obtenerDetalle(loteInicial.id)
      .then((detalle) => { if (!cancelado) setLote(detalle); })
      .catch((e) => { if (!cancelado) setError(e.message); });
    return () => {
      cancelado = true;
    };
  }, [modo, loteInicial.id]);

  const submit = async (event) => {
    event.preventDefault();
    setError('');
    if (!motivo.trim()) {
      setError('El motivo es obligatorio.');
      return;
    }
    const action = { reabrir: 'reabrir_lote', anular: 'anular_lote', revertir: 'revertir_acreditacion' }[modo];
    setSaving(true);
    try {
      const json = await postLotePos({ action, lote_id: lote.id, motivo });
      onDone(json.message || 'Listo.');
    } catch (requestError) {
      setError(requestError.message);
    } finally {
      setSaving(false);
    }
  };

  if (moviendo) {
    const actualizar = async () => {
      const detalle = await obtenerDetalle(lote.id);
      setLote(detalle);
      const actual = detalle.pagos.find((p) => p.tipo_registro === moviendo.tipo_registro && p.id === moviendo.id);
      if (!actual || actual.estado !== 'completado' || !['cerrado', 'abierto'].includes(detalle.estado)) {
        setMoviendo(null);
        setError('El movimiento ya no está disponible para traslado.');
        return;
      }
      setMoviendo(actual);
    };
    return <MovimientoModal lote={lote} pago={moviendo} onRefresh={actualizar} onCancel={() => setMoviendo(null)} onDone={onDone} />;
  }

  return (
    <div style={backdropStyle} onClick={saving ? undefined : onClose}>
      <div style={modalCardStyle} onClick={(event) => event.stopPropagation()}>
        <div style={modalTitleStyle}>{modo === 'detalle' ? `${lote.codigo} — detalle` : `${MOTIVO_TITULOS[modo]} ${lote.codigo}`}</div>
        <div style={{ color: 'var(--vg-f-c8bbbb)', fontSize: 13 }}>
          {lote.metodo_pago_nombre}{lote.cuenta_bancaria ? ` · ${lote.cuenta_bancaria}` : ''} · operado el {formatFecha(lote.fecha_operacion)} · {lote.num_pagos} cobro(s)
        </div>
        <div style={{ color: 'var(--vg-text-strong)', fontWeight: 800, fontSize: 20 }}>
          Bs {formatMonto(lote.monto_bs)} <span style={{ color: 'var(--vg-f-c8bbbb)', fontSize: 14, fontWeight: 600 }}>· ${formatMonto(lote.monto_usd)}</span>
        </div>

        {modo === 'detalle' ? (
          <div style={{ display: 'grid', gap: 10 }}>
            <div style={{ color: 'var(--vg-f-c8bbbb)', fontSize: 12.5 }}>
              {lote.fecha_cierre ? `Cerrado ${formatFechaHora(lote.fecha_cierre)}${lote.cerrado_por ? ` por ${lote.cerrado_por}` : ''}` : 'Abierto'}
              {lote.estado === 'acreditado' ? ` · Acreditado ${formatFechaHora(lote.fecha_acreditacion)}${lote.acreditado_por ? ` por ${lote.acreditado_por}` : ''}` : ''}
            </div>
            {lote.notas ? <div style={{ color: 'var(--vg-f-d2c3c3)', fontSize: 12.5, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{lote.notas}</div> : null}
            {error ? <div style={noticeStyle}>{error}</div> : null}
            {lote.pagos ? <HistorialTraslados historial={lote.historial_traslados} /> : null}
            {lote.pagos ? (
              <div style={{ display: 'grid', gap: 4 }}>
                <div style={sectionLabelStyle}>Cobros del lote</div>
                {lote.pagos.map((pago) => (
                  <div
                    key={`${pago.tipo_registro || 'pago'}-${pago.id}`}
                    style={{ display: 'flex', justifyContent: 'space-between', gap: 8, fontSize: 13, color: pago.estado === 'anulado' ? 'var(--vg-f-8c7f7f)' : 'var(--vg-f-f2e6e6)', textDecoration: pago.estado === 'anulado' ? 'line-through' : 'none' }}
                  >
                    <span>{pago.origen} · {formatFechaHora(pago.fecha_pago)}{pago.referencia ? ` · ${pago.referencia}` : ''}</span>
                    <span>
                      {pago.monto_bs ? <strong>{`Bs ${formatMonto(pago.monto_bs)}`}</strong> : null}{pago.monto_bs ? ' · ' : ''}${formatMonto(pago.monto_usd)}
                      {esAdmin && ['abierto', 'cerrado'].includes(lote.estado) && pago.estado === 'completado' ? (
                        <button
                          type="button"
                          style={moverButtonStyle}
                          onClick={() => setMoviendo(pago)}
                        >
                          Mover
                        </button>
                      ) : null}
                    </span>
                  </div>
                ))}
              </div>
            ) : null}
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10, flexWrap: 'wrap' }}>
              {lote.estado !== 'anulado' && lote.num_pagos > 0 ? (
                <>
                  <button type="button" onClick={() => onPrintLote(lote)} style={secondaryButtonStyle}>Imprimir en caja</button>
                  <button type="button" onClick={() => onPrintPc(lote)} style={secondaryButtonStyle}>Imprimir en la PC</button>
                </>
              ) : null}
              <button type="button" onClick={onClose} style={secondaryButtonStyle}>Cerrar</button>
            </div>
          </div>
        ) : (
          <form onSubmit={submit} style={{ display: 'grid', gap: 12 }}>
            <div style={{ color: 'var(--vg-f-d2c3c3)', fontSize: 13.5 }}>{MOTIVO_AYUDA[modo]}</div>
            <label style={fieldStyle}>Motivo (obligatorio, queda anotado en el lote)
              <input type="text" value={motivo} onChange={(event) => setMotivo(event.target.value)} style={inputStyle} autoFocus />
            </label>
            {error ? <div style={noticeStyle}>{error}</div> : null}
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10 }}>
              <button type="button" onClick={onClose} disabled={saving} style={secondaryButtonStyle}>Cancelar</button>
              <button type="submit" disabled={saving} style={modo === 'reabrir' ? primaryButtonStyle : dangerButtonStyle}>
                {saving ? 'Guardando...' : MOTIVO_TITULOS[modo]}
              </button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}

function importe(bs, usd) {
  const dolares = Number(usd).toLocaleString('es-VE', { minimumFractionDigits: 2, maximumFractionDigits: 6 });
  return `Bs ${formatMonto(bs)} · $${dolares}`;
}

function SaldosTraslado({ saldos, origen, destino }) {
  return (
    <div style={tableWrapStyle}>
      <table className="pos-saldos">
        <thead>
          <tr style={{ color: 'var(--vg-f-c8bbbb)' }}>
            <th style={{ textAlign: 'left' }}>Lote</th><th>Antes</th><th>Después</th>
          </tr>
        </thead>
        <tbody>
          {[['origen', origen], ['destino', destino]].map(([clave, codigo]) => (
            <tr key={clave}>
              <th scope="row" style={{ textAlign: 'left' }}>{codigo}</th>
              {['antes', 'despues'].map((paso) => (
                <td key={paso} data-etiqueta={paso === 'antes' ? 'Antes' : 'Después'} style={{ fontWeight: paso === 'despues' ? 800 : 400 }}>
                  {importe(saldos[`${clave}_${paso}_bs`], saldos[`${clave}_${paso}_usd`])}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function HistorialTraslados({ historial = [] }) {
  return (
    <details style={{ fontSize: 13, color: 'var(--vg-f-f2e6e6)' }}>
      <summary style={{ cursor: 'pointer', fontWeight: 700 }}>Historial de traslados ({historial.length})</summary>
      {!historial.length ? <p>Este lote todavía no tiene traslados.</p> : null}
      {historial.map((t) => (
        <article key={t.id} style={{ ...moverFormStyle, marginTop: 10 }}>
          <strong>#{t.id} · {t.origen} → {t.destino}</strong>
          <div>{formatFechaHora(t.fecha)} · {t.nombre_usuario}</div>
          <div>{t.tipo_label} #{t.registro_id} · {importe(t.monto_bs, t.monto_usd)}</div>
          <div style={{ overflowWrap: 'anywhere' }}>Motivo del traslado — {t.motivo}</div>
          <SaldosTraslado saldos={t} origen={t.origen} destino={t.destino} />
        </article>
      ))}
    </details>
  );
}

function DestinosTraslado({ lote, destinos, seleccionado, elegir, bloqueado, actualizar }) {
  const nuevo = destinos.find((d) => d.id === 'nuevo');
  const existentes = destinos.filter((d) => d.id !== 'nuevo');
  const abierto = existentes.find((d) => d.estado === 'abierto' || d.estado_label === 'Abierto');
  const cerrados = existentes.filter((d) => d !== abierto);
  const origenAbierto = lote.estado === 'abierto';
  const cerradoElegido = cerrados.includes(seleccionado);

  return (
    <div style={{ display: 'grid', gap: 10, minWidth: 0 }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 }}>
        <span style={sectionLabelStyle}>Lote de destino</span>
        <button type="button" onClick={actualizar} disabled={bloqueado} style={miniButtonStyle}>Actualizar lotes</button>
      </div>
      <div className="pos-opciones-lote">
        <button type="button" disabled={bloqueado || !abierto} aria-pressed={Boolean(abierto && seleccionado === abierto)}
          onClick={() => elegir(String(abierto.id))}>
          <strong>Usar lote abierto</strong>
          {abierto ? (
            <>
              <span>{abierto.codigo} · {formatFecha(abierto.fecha_operacion)}</span>
              <span>Bs {formatMonto(abierto.monto_bs)}</span>
            </>
          ) : <span>{origenAbierto ? 'El lote abierto es el de origen.' : 'No hay un lote abierto compatible.'}</span>}
        </button>
        <button type="button" disabled={bloqueado || !nuevo} aria-pressed={Boolean(nuevo && seleccionado === nuevo)}
          onClick={() => elegir('nuevo')}>
          <strong>Abrir lote nuevo</strong>
          {nuevo ? (
            <>
              <span>{formatFecha(nuevo.fecha_operacion)} · Bs {formatMonto(nuevo.monto_bs)}</span>
              <span>Se abrirá al confirmar el traslado.</span>
            </>
          ) : (
            <span>{abierto || origenAbierto
              ? 'Primero cierra el lote abierto de este punto.'
              : 'No se puede abrir un lote compatible para este punto.'}</span>
          )}
        </button>
      </div>
      {cerrados.length > 0 ? (
        <label style={fieldStyle}>Elegir un lote cerrado
          <select value={cerradoElegido ? seleccionado.id : ''} onChange={(e) => elegir(e.target.value)}
            disabled={bloqueado} style={inputStyle} className="admin-dark-select">
            <option value="">Selecciona un lote cerrado</option>
            {cerrados.map((d) => (
              <option key={d.id} value={d.id}>{d.codigo} · {d.estado_label} · {formatFecha(d.fecha_operacion)} · Bs {formatMonto(d.monto_bs)}</option>
            ))}
          </select>
        </label>
      ) : null}
      {!destinos.length ? <div style={noticeStyle}>No hay destinos compatibles para este punto, cuenta y moneda.</div> : null}
    </div>
  );
}

function MovimientoModal({ lote, pago, onRefresh, onCancel, onDone }) {
  const [cuenta, setCuenta] = useState(false);
  const [metodos, setMetodos] = useState(null);
  const [destino, setDestino] = useState('');
  const [motivo, setMotivo] = useState('');
  const [previa, setPrevia] = useState(null);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const [actualizando, setActualizando] = useState(false);
  const [revision, setRevision] = useState(0);
  const enviando = useRef(false);
  const destinos = lote.destinos || [];
  const seleccionado = destinos.find((d) => String(d.id) === destino);
  const movimiento = useMemo(() => ({
    lote_id: lote.id, pago_id: pago.id, tipo_registro: pago.tipo_registro,
  }), [lote.id, pago.id, pago.tipo_registro]);

  useEffect(() => {
    if (!cuenta || metodos) return undefined;
    let vigente = true;
    fetch('/api/metodos-pago/', { credentials: 'include', cache: 'no-store' })
      .then((response) => response.json())
      .then((json) => {
        if (!json.ok) throw new Error(json.message || 'No se pudieron cargar las cuentas.');
        if (vigente) setMetodos(json.metodos_pago.filter((m) => m.id !== lote.metodo_pago_id));
      })
      .catch((e) => { if (vigente) setError(e.message); });
    return () => { vigente = false; };
  }, [cuenta, metodos, lote.metodo_pago_id]);

  useEffect(() => {
    if (cuenta || !seleccionado) return undefined;
    let vigente = true;
    postLotePos({ action: 'previsualizar_traslado', ...movimiento, destino_id: seleccionado.id })
      .then((json) => { if (vigente) setPrevia(json.previa); })
      .catch((e) => { if (vigente) setError(e.message); });
    return () => { vigente = false; };
  }, [cuenta, seleccionado, movimiento, revision]);

  const elegir = (valor) => {
    if (valor === destino) return;
    setDestino(valor);
    setPrevia(null);
    setError('');
  };
  const actualizar = async () => {
    setActualizando(true);
    setPrevia(null);
    setError('');
    try {
      await onRefresh();
      setRevision((n) => n + 1);
    } catch (e) {
      setError(e.message);
    } finally {
      setActualizando(false);
    }
  };
  const valido = !actualizando && (cuenta ? Boolean(destino) : Boolean(seleccionado && previa?.firma));
  const confirmar = async (event) => {
    event.preventDefault();
    if (enviando.current || !valido || !motivo.trim()) return;
    enviando.current = true;
    setSaving(true);
    setError('');
    try {
      const operacion = cuenta
        ? { action: 'mover_pago', metodo_pago_id: destino }
        : { action: 'confirmar_traslado', destino_id: seleccionado.id, firma: previa.firma };
      const json = await postLotePos({ ...operacion, ...movimiento, motivo: motivo.trim() });
      onDone(json.message);
    } catch (e) {
      setPrevia(null);
      setError(e.message);
    } finally {
      enviando.current = false;
      setSaving(false);
    }
  };

  return (
    <div style={backdropStyle} onClick={saving ? undefined : onCancel}>
      <form className="pos-traslado" role="dialog" aria-modal="true" aria-label="Mover movimiento" style={modalCardStyle}
        onClick={(event) => event.stopPropagation()} onSubmit={confirmar}>
        <div style={modalTitleStyle}>{pago.tipo_label} #{pago.id}{pago.numero_cobro ? ` · ${pago.numero_cobro}` : ''}</div>
        <div style={{ display: 'grid', gap: 5, fontSize: 14, color: 'var(--vg-f-f2e6e6)', overflowWrap: 'anywhere' }}>
          <strong>Origen · {lote.codigo} · {formatFecha(lote.fecha_operacion)}</strong>
          <div>{lote.metodo_pago_nombre}{lote.cuenta_bancaria ? ` · ${lote.cuenta_bancaria}` : ''}</div>
          <div>{pago.tipo_registro === 'pago' ? `${pago.origen} · ` : ''}{formatFechaHora(pago.fecha_pago)}</div>
          {pago.referencia ? <div>{pago.tipo_registro === 'pago' ? 'Referencia' : 'Descripción'} · {pago.referencia}</div> : null}
          <strong style={{ fontSize: 18 }}>{pago.monto_bs == null ? `$${formatMonto(pago.monto_usd)}` : importe(pago.monto_bs, pago.monto_usd)}</strong>
        </div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
          {['Mover a otro lote', 'Cambiar cuenta'].map((texto, i) => (
            <button type="button" key={texto} aria-pressed={cuenta === Boolean(i)} disabled={saving || actualizando}
              style={cuenta === Boolean(i) ? primaryButtonStyle : secondaryButtonStyle}
              onClick={() => { if (cuenta !== Boolean(i)) { setCuenta(Boolean(i)); elegir(''); setMotivo(''); } }}>
              {texto}
            </button>
          ))}
        </div>
        {cuenta ? (
          <>
            <label style={fieldStyle}>Cuenta de destino
              <select value={destino} onChange={(e) => elegir(e.target.value)} disabled={saving} style={inputStyle} className="admin-dark-select">
                <option value="">{metodos ? 'Selecciona otra cuenta' : 'Cargando cuentas…'}</option>
                {(metodos || []).map((m) => <option key={m.id} value={m.id}>{m.nombre}</option>)}
              </select>
            </label>
            <div style={mutedStyle}>Cambia el método de pago y registra una corrección de cuenta. Si el destino no es un punto de venta, el importe pasa al saldo de esa cuenta.</div>
          </>
        ) : (
          <>
            <DestinosTraslado lote={lote} destinos={destinos} seleccionado={seleccionado} elegir={elegir}
              bloqueado={saving || actualizando} actualizar={() => { elegir(''); actualizar(); }} />
            {(actualizando || (seleccionado && !previa && !error)) ? <div role="status">Calculando saldos…</div> : null}
            {previa && seleccionado ? (
              <div style={moverFormStyle}>
                <div className="pos-destino-movil">{seleccionado.estado_label} · {formatFecha(seleccionado.fecha_operacion)}</div>
                <SaldosTraslado saldos={previa.saldos} origen={lote.codigo} destino={seleccionado.codigo} />
                {previa.avisos.map((aviso) => <div key={aviso} style={{ color: 'var(--vg-f-ffe3a3)', fontSize: 13 }}>{aviso}</div>)}
              </div>
            ) : null}
          </>
        )}
        <label style={fieldStyle}>Motivo obligatorio
          <input required value={motivo} onChange={(e) => setMotivo(e.target.value)} style={inputStyle} disabled={saving} />
        </label>
        {error ? (
          <div style={noticeStyle} role="alert">
            {error}
            {!cuenta && seleccionado ? (
              <button type="button" style={miniButtonStyle} disabled={actualizando} onClick={actualizar}>
                Actualizar vista previa
              </button>
            ) : null}
          </div>
        ) : null}
        <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'flex-end', gap: 10 }}>
          <button type="button" onClick={onCancel} disabled={saving} style={secondaryButtonStyle}>Cancelar</button>
          <button type="submit" disabled={saving || !valido || !motivo.trim()} style={primaryButtonStyle}>
            {saving ? 'Guardando…' : cuenta ? 'Confirmar cambio de cuenta' : 'Confirmar traslado'}
          </button>
        </div>
      </form>
    </div>
  );
}

const containerStyle = (isMobile) => ({ display: 'grid', gap: 16, padding: isMobile ? 6 : 10 });
const titleStyle = (isMobile) => ({ margin: 0, color: 'var(--vg-text-strong)', fontSize: isMobile ? 28 : 34 });
const subtitleStyle = { margin: '8px 0 0', color: 'var(--vg-f-d2c3c3)', maxWidth: 720, lineHeight: 1.6 };
const panelStyle = { display: 'grid', gap: 14, padding: 18, borderRadius: 20, border: '1px solid rgba(var(--vg-ink), 0.1)', background: 'linear-gradient(180deg, var(--vg-bg-card) 0%, var(--vg-s-080808-a980) 100%)' };
const emptyStyle = { minHeight: 80, display: 'grid', placeItems: 'center', borderRadius: 14, border: '1px dashed rgba(var(--vg-ink), 0.12)', color: 'var(--vg-f-c8bbbb)' };
const noticeStyle = { padding: '12px 14px', borderRadius: 12, border: '1px solid var(--vg-f-ff9191-a220)', background: 'rgba(255,98,98,0.12)', color: 'var(--vg-f-ffd8d8)' };
const filtrosStyle = (isMobile) => ({ display: 'grid', gridTemplateColumns: isMobile ? '1fr 1fr' : 'repeat(4, minmax(150px, 220px))', gap: 12 });
const fieldStyle = { minWidth: 0, display: 'grid', gap: 6, color: 'var(--vg-f-f2e6e6)', fontSize: 13, fontWeight: 700 };
const inputStyle = { minWidth: 0, borderRadius: 12, border: '1px solid rgba(var(--vg-ink), 0.14)', background: 'var(--vg-s-161010)', padding: '10px 12px', color: 'var(--vg-text-strong)', width: '100%', boxSizing: 'border-box' };
const mutedStyle = { color: 'var(--vg-f-a89999)', fontSize: 12, display: 'block' };
const sectionLabelStyle = { color: 'var(--vg-f-ffb0b0)', fontSize: 11.5, fontWeight: 800, textTransform: 'uppercase', letterSpacing: '0.06em' };
const tableWrapStyle = { overflowX: 'auto' };
const tableStyle = { display: 'grid', gridTemplateColumns: 'minmax(110px,0.7fr) minmax(150px,1fr) minmax(100px,0.6fr) minmax(70px,0.4fr) minmax(140px,0.9fr) minmax(120px,0.7fr) minmax(260px,1.5fr)', minWidth: 950, border: '1px solid rgba(var(--vg-ink), 0.08)', borderRadius: 14, overflow: 'hidden' };
const headStyle = { padding: '12px 14px', background: 'rgba(var(--vg-ink), 0.06)', color: 'var(--vg-f-ffb0b0)', fontSize: 12, letterSpacing: '0.1em', textTransform: 'uppercase', fontWeight: 800 };
const cellStyle = { padding: '12px 14px', borderTop: '1px solid rgba(var(--vg-ink), 0.08)', color: 'var(--vg-f-f2e6e6)', display: 'grid', alignContent: 'center', gap: 2 };
const cellActionsStyle = { ...cellStyle, display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' };
const badgeStyle = { fontSize: 11, fontWeight: 800, padding: '3px 10px', borderRadius: 999, textTransform: 'uppercase', letterSpacing: '0.04em', width: 'fit-content' };
const miniButtonStyle = { border: '1px solid rgba(var(--vg-ink), 0.18)', borderRadius: 999, padding: '6px 12px', background: 'rgba(var(--vg-ink), 0.05)', color: 'var(--vg-text-strong)', fontWeight: 700, cursor: 'pointer', fontSize: 12.5 };
const miniPrimaryStyle = { ...miniButtonStyle, border: 'none', background: 'linear-gradient(90deg, #15803d 0%, #22c55e 100%)', padding: '7px 16px', fontSize: 13 };
const miniDangerStyle = { ...miniButtonStyle, border: '1px solid var(--vg-f-ff7e7e-a400)', background: 'rgba(145,33,33,0.25)', color: 'var(--vg-f-ffd3d3)' };
const secondaryButtonStyle = { border: '1px solid rgba(var(--vg-ink), 0.18)', borderRadius: 999, padding: '10px 18px', background: 'rgba(var(--vg-ink), 0.05)', color: 'var(--vg-text-strong)', fontWeight: 700, cursor: 'pointer' };
const primaryButtonStyle = { border: 'none', borderRadius: 999, padding: '10px 18px', background: 'linear-gradient(90deg, #bf1f1f 0%, var(--vg-accent-primary) 100%)', color: '#fff', fontWeight: 700, cursor: 'pointer' };
const dangerButtonStyle = { border: '1px solid var(--vg-f-ff7e7e-a400)', borderRadius: 999, padding: '10px 18px', background: 'rgba(145,33,33,0.45)', color: 'var(--vg-f-ffd3d3)', fontWeight: 700, cursor: 'pointer' };
const backButtonStyle = { display: 'inline-flex', alignItems: 'center', gap: 6, width: 'fit-content', border: 'none', borderRadius: 999, padding: '11px 18px', background: 'linear-gradient(90deg, #1d4ed8 0%, #3b82f6 100%)', color: '#fff', fontWeight: 700, cursor: 'pointer', boxShadow: '0 8px 20px rgba(37, 99, 235, 0.35)' };
const backdropStyle = { gridTemplateColumns: 'minmax(0, 1fr)', position: 'fixed', inset: 0, background: 'rgba(0, 0, 0, 0.65)', display: 'grid', placeItems: 'center', zIndex: 1000, padding: 16, overflowY: 'auto' };
const modalCardStyle = { gridTemplateColumns: 'minmax(0, 1fr)', minWidth: 0, boxSizing: 'border-box', color: 'var(--vg-text-strong)', width: 'min(640px, 100%)', maxHeight: '92dvh', overflowY: 'auto', display: 'grid', gap: 14, padding: 'clamp(12px, 3.5vw, 22px)', borderRadius: 20, border: '1px solid rgba(var(--vg-ink), 0.14)', background: 'var(--vg-s-140b0b)', boxShadow: '0 30px 80px rgba(0, 0, 0, calc(0.6 * var(--vg-shadow-k)))' };
const moverButtonStyle = { marginLeft: 10, border: '1px solid rgba(var(--vg-ink), 0.18)', borderRadius: 999, padding: '2px 10px', background: 'rgba(var(--vg-ink), 0.05)', color: 'var(--vg-text-strong)', fontWeight: 700, cursor: 'pointer', fontSize: 12 };
const moverFormStyle = { gridTemplateColumns: 'minmax(0, 1fr)', minWidth: 0, display: 'grid', gap: 10, padding: 14, borderRadius: 14, border: '1px solid var(--vg-f-ffcf85-a350)', background: 'rgba(255,207,133,0.05)' };
const modalTitleStyle = { color: 'var(--vg-text-strong)', fontSize: 21, fontWeight: 800 };

export default LotesPOSPage;

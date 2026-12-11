import { useEffect, useRef, useState } from 'react';
import ConfirmModal from './ConfirmModal';
import Toast from './Toast';
import { montoAdelanto, URL_ADELANTOS } from './SelectorAdelantoCompra';
import useToast from '../hooks/useToast';
import { formatearFecha, hoyIso } from '../utils/fechas';

const ESTADOS = { pendiente: 'Pendiente', aplicado: 'Aplicado', anulado: 'Anulado por error', reintegrado: 'Reintegrado' };
const TITULOS = {
  crear: 'Registrar adelanto', editar: 'Modificar adelanto',
  anular: 'Anular por error de registro', reintegrar: 'Registrar reintegro del proveedor',
};
const EVENTOS = {
  registrado: 'Registro', editado: 'Modificación', aplicado: 'Aplicación a factura',
  liberado: 'Liberación', anulado: 'Anulación por error', reintegrado: 'Reintegro',
};

async function solicitar(url, options = {}) {
  const response = await fetch(url, { credentials: 'include', cache: 'no-store', ...options });
  const data = await response.json().catch(() => ({}));
  if (!response.ok || !data.ok) throw new Error(data.message || 'No se pudo completar la operación.');
  return data;
}

export default function AnalystAdelantosCompraPage({ isMobile, onBack }) {
  const [registros, setRegistros] = useState([]);
  const [cuentas, setCuentas] = useState([]);
  const [cargando, setCargando] = useState(true);
  const [filtro, setFiltro] = useState('');
  const [estado, setEstado] = useState('');
  const [edicion, setEdicion] = useState(null);
  const [form, setForm] = useState(null);
  const [modal, setModal] = useState(false);
  const [guardando, setGuardando] = useState(false);
  const [error, setError] = useState('');
  const formulario = useRef(null);
  const { toast, showSuccess, hideToast } = useToast();

  useEffect(() => {
    const controller = new AbortController();
    const options = { signal: controller.signal };
    Promise.all([solicitar(URL_ADELANTOS, options), solicitar('/api/metodos-pago/', options)])
      .then(([lista, metodos]) => {
        setRegistros(lista.adelantos);
        setCuentas(metodos.metodos_pago.filter((m) => !m.es_cashea));
      }).catch((e) => {
        if (!controller.signal.aborted) setError(e.message);
      }).finally(() => {
        if (!controller.signal.aborted) setCargando(false);
      });
    return () => controller.abort();
  }, []);
  useEffect(() => { if (edicion) formulario.current?.scrollIntoView?.({ block: 'nearest' }); }, [edicion]);

  const iniciar = (accion, registro = null) => {
    const reintegro = accion === 'reintegrar';
    setEdicion({ accion, registro });
    setForm({
      proveedor_nombre: registro?.proveedor_nombre || '', observacion: registro?.observacion || '',
      metodo_pago_id: registro && (!reintegro || cuentas.some((m) => m.id === registro.metodo_pago_id)) ? registro.metodo_pago_id : '',
      fecha_pago: reintegro ? hoyIso() : registro?.fecha_pago || hoyIso(),
      importe: registro?.importe || '', referencia: reintegro ? '' : registro?.referencia || '',
      tasa_cambio_referencia: reintegro ? '' : registro?.tasa_cambio_referencia || '', motivo: '',
    });
    setError('');
  };
  const cerrar = () => { setEdicion(null); setForm(null); setModal(false); setError(''); };
  const { accion, registro } = edicion || {};
  const disponibles = accion === 'editar' && !cuentas.some((m) => m.id === registro.metodo_pago_id)
    ? [...cuentas, { id: registro.metodo_pago_id, nombre: registro.metodo_pago, moneda: registro.moneda }] : cuentas;
  const cuenta = disponibles.find((m) => m.id === Number(form?.metodo_pago_id));
  const modificar = (campo, valor) => setForm((actual) => ({
    ...actual, [campo]: valor, ...(campo === 'metodo_pago_id' && { tasa_cambio_referencia: '' }),
  }));
  const guardar = async () => {
    setGuardando(true);
    try {
      const { adelanto } = await solicitar(registro ? URL_ADELANTOS + registro.id + '/' : URL_ADELANTOS, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...form, accion, moneda: cuenta?.moneda }),
      });
      setRegistros((prev) => [adelanto, ...prev.filter((a) => a.id !== adelanto.id)]
        .sort((a, b) => b.fecha_pago.localeCompare(a.fecha_pago) || b.id - a.id));
      showSuccess('Adelanto guardado.');
      cerrar();
    } catch (e) {
      setError(e.message);
      setModal(false);
    } finally {
      setGuardando(false);
    }
  };

  const buscar = filtro.trim().toLowerCase();
  const visibles = registros.filter((a) => (!estado || a.estado === estado) &&
    [a.id, a.proveedor_nombre, a.referencia, a.metodo_pago].some((v) => String(v ?? '').toLowerCase().includes(buscar)));
  const reintegro = accion === 'reintegrar';
  const anular = accion === 'anular';
  const editable = accion === 'crear' || accion === 'editar';
  const mensaje = !form ? '' : anular
    ? 'Se retirará la salida original de ' + montoAdelanto(registro.importe, registro.moneda) + ' en ' + registro.metodo_pago + '.'
    : reintegro
      ? 'Se conservará la salida original y se registrará una entrada de ' + montoAdelanto(form.importe, cuenta?.moneda) + ' en ' + cuenta?.nombre + '.'
      : 'Se registrará el adelanto por ' + montoAdelanto(form.importe, cuenta?.moneda) + ' en ' + cuenta?.nombre + '.';

  return (
    <section style={{ display: 'grid', gap: 14, padding: isMobile ? 6 : 10, color: 'var(--vg-text-strong)' }}>
      <Toast toast={toast} onClose={hideToast} />
      <button type="button" onClick={onBack} style={button}>← Volver</button>
      <header style={encabezado}>
        <h2 style={{ margin: 0 }}>Adelantos a proveedores</h2>
        <button type="button" style={principal} disabled={cargando || guardando} onClick={() => iniciar('crear')}>Registrar adelanto</button>
      </header>
      {error && <p role="alert" style={{ color: 'var(--vg-f-ffd8d8)', margin: 0 }}>{error}</p>}
      {form && (
        <form ref={formulario} style={panel} onSubmit={(e) => { e.preventDefault(); setModal(true); }}>
          <h3 style={{ margin: 0 }}>{TITULOS[accion]}{registro && ' #' + registro.id}</h3>
          {registro && <span>{registro.proveedor_nombre} · Adelanto original {montoAdelanto(registro.importe, registro.moneda)}</span>}
          <div style={campos}>
            {editable && <Campo etiqueta="Proveedor"><input required maxLength={150} style={input} value={form.proveedor_nombre}
              onChange={(e) => modificar('proveedor_nombre', e.target.value)} /></Campo>}
            {!anular && (
              <>
                <Campo etiqueta={reintegro ? 'Cuenta que recibió el reintegro' : 'Cuenta o método de pago'}>
                  <select required style={input} value={form.metodo_pago_id} onChange={(e) => modificar('metodo_pago_id', e.target.value)}>
                    <option value="">Seleccionar cuenta</option>
                    {disponibles.map((m) => <option key={m.id} value={m.id}>{m.nombre} · {m.moneda === 'VES' ? 'Bs' : '$'}</option>)}
                  </select>
                </Campo>
                <Campo etiqueta={reintegro ? 'Fecha del reintegro' : 'Fecha del pago'}>
                  <input required type="date" style={input} value={form.fecha_pago} min={reintegro ? registro.fecha_pago : undefined}
                    max={hoyIso()} onChange={(e) => modificar('fecha_pago', e.target.value)} />
                </Campo>
                <Campo etiqueta={(reintegro ? 'Importe recibido' : 'Importe pagado') + (cuenta ? ' en ' + (cuenta.moneda === 'VES' ? 'Bs' : 'dólares') : '')}>
                  <input required type="number" step="0.01" min="0.01" inputMode="decimal" style={input}
                    value={form.importe} onChange={(e) => modificar('importe', e.target.value)} />
                </Campo>
                {cuenta?.moneda === 'VES' && <Campo etiqueta="Tasa del movimiento (Bs por dólar)">
                  <input type="number" step="0.0001" min="0.0001" style={input} value={form.tasa_cambio_referencia}
                    placeholder="Usar tasa del sistema" onChange={(e) => modificar('tasa_cambio_referencia', e.target.value)} />
                </Campo>}
                <Campo etiqueta="Referencia (opcional)"><input maxLength={100} style={input} value={form.referencia}
                  onChange={(e) => modificar('referencia', e.target.value)} /></Campo>
              </>
            )}
            {editable && <Campo etiqueta="Observación (opcional)"><input style={input} maxLength={255} value={form.observacion}
              onChange={(e) => modificar('observacion', e.target.value)} /></Campo>}
            {accion !== 'crear' && <Campo etiqueta="Motivo"><textarea required maxLength={500} style={input}
              value={form.motivo} onChange={(e) => modificar('motivo', e.target.value)} /></Campo>}
          </div>
          <div style={acciones}>
            <button type="button" style={button} onClick={cerrar}>Cancelar</button>
            <button type="submit" style={principal} disabled={guardando}>{TITULOS[accion]}</button>
          </div>
        </form>
      )}
      <ConfirmModal open={modal} title={TITULOS[accion]} message={mensaje} onCancel={() => setModal(false)}
        onConfirm={guardar} busy={guardando} />
      <div style={campos}>
        <Campo etiqueta="Buscar adelantos"><input type="search" value={filtro} placeholder="Proveedor o referencia"
          style={input} onChange={(e) => setFiltro(e.target.value)} /></Campo>
        <Campo etiqueta="Estado"><select style={input} value={estado} onChange={(e) => setEstado(e.target.value)}>
          <option value="">Todos</option>
          {Object.entries(ESTADOS).map(([v, texto]) => <option key={v} value={v}>{texto}</option>)}
        </select></Campo>
      </div>
      {cargando && <div role="status">Cargando adelantos…</div>}
      {!cargando && !visibles.length && <div>No hay adelantos para esta búsqueda.</div>}
      {visibles.map((a) => (
        <article key={a.id} style={panel}>
          <div style={encabezado}>
            <strong>#{a.id} · {a.proveedor_nombre}</strong>
            <strong>{montoAdelanto(a.importe, a.moneda)} · {ESTADOS[a.estado]}</strong>
          </div>
          <div>{formatearFecha(a.fecha_pago)} · {a.metodo_pago}{a.referencia && ' · Ref. ' + a.referencia}</div>
          {a.observacion && <div>{a.observacion}</div>}
          {a.compra_id && <div>Compra #{a.compra_id} · Aplicado {montoAdelanto(a.importe_aplicado, a.moneda_factura)}
            {a.tasa_aplicacion && ' · Tasa pactada ' + a.tasa_aplicacion + ' Bs por dólar'}</div>}
          {a.reintegro && <div>Reintegro {montoAdelanto(a.reintegro.importe, a.reintegro.moneda)} · {a.reintegro.metodo_pago}
            {' · '}{formatearFecha(a.reintegro.fecha_pago)}</div>}
          {a.estado === 'pendiente' && <div style={acciones}>
            <button type="button" style={button} disabled={guardando} onClick={() => iniciar('editar', a)}>Modificar</button>
            <button type="button" style={button} disabled={guardando} onClick={() => iniciar('anular', a)}>Anular por error</button>
            <button type="button" style={button} disabled={guardando} onClick={() => iniciar('reintegrar', a)}>Registrar reintegro</button>
          </div>}
          {a.historial?.length > 0 && <details>
            <summary>Historial del adelanto</summary>
            <ul>{a.historial.map((evento, index) => <li key={index}>
              {EVENTOS[evento.accion]} · {new Date(evento.fecha).toLocaleString('es-VE')} · {evento.usuario}
              {evento.compra_id && ' · Compra #' + evento.compra_id}
              {evento.motivo && ' · ' + evento.motivo}
              {evento.accion === 'editado' && evento.anterior && (
                <div>Importe anterior {montoAdelanto(evento.anterior.importe, evento.anterior.moneda)} · {evento.anterior.metodo_pago}</div>
              )}
            </li>)}</ul>
          </details>}
        </article>
      ))}
    </section>
  );
}

function Campo({ etiqueta, children }) {
  return <label style={{ display: 'grid', gap: 6, minWidth: 0 }}>{etiqueta}{children}</label>;
}

const acciones = { display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' };
const encabezado = { ...acciones, justifyContent: 'space-between' };
const panel = { display: 'grid', gap: 12, padding: 16, borderRadius: 16, background: 'var(--vg-bg-card)',
  border: '1px solid rgba(var(--vg-ink), 0.14)' };
const campos = { display: 'grid', gap: 12, gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 220px), 1fr))' };
const input = { width: '100%', boxSizing: 'border-box', padding: '10px 12px', borderRadius: 10,
  border: '1px solid rgba(var(--vg-ink), 0.2)', background: 'var(--vg-bg-input)', color: 'var(--vg-text-strong)' };
const button = { width: 'fit-content', padding: '9px 14px', borderRadius: 999, fontWeight: 700, cursor: 'pointer',
  background: 'rgba(var(--vg-ink), 0.08)', border: '1px solid rgba(var(--vg-ink), 0.16)', color: 'var(--vg-text-strong)' };
const principal = { ...button, background: '#1d4ed8', color: '#fff' };

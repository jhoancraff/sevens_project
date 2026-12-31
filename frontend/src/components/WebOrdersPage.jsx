import { useEffect, useRef, useState } from 'react';
import {
  ArrowLeft, Check, CheckCircle2, ChevronDown, Copy, Info, LoaderCircle,
  Minus, Package, Plus, RefreshCw, ShoppingBag, Trash2,
} from 'lucide-react';
import ThemeToggle from './ThemeToggle';
import { CustomerMessageCard, PaymentMethodsManager } from './WebOrderPayments';
import './WebOrdersPage.css';

const money = n => '$' + Number(n || 0).toFixed(2);
const formatBs = n => 'Bs. ' + Number(n).toLocaleString('es-VE', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const formatRate = n => Number(n).toLocaleString('es-VE', { minimumFractionDigits: 2, maximumFractionDigits: 4 });
const mode = t => ({ local: 'Comer en el restaurante', llevar: 'Retiro', delivery: 'Delivery' }[t] || t);
const getCookie = name => document.cookie.split('; ').find(r => r.startsWith(name + '='))?.split('=').slice(1).join('=') || '';
const dateFormat = new Intl.DateTimeFormat('es-VE', {
  day: '2-digit', month: '2-digit', year: 'numeric', hour: 'numeric', minute: '2-digit', second: '2-digit', timeZone: 'America/Caracas', hour12: true,
});
const packQty = value => Math.max(1, Math.min(100, Math.trunc(Number(value) || 1)));

function CopyField({ label, value }) {
  const [feedback, setFeedback] = useState('');
  const timer = useRef();
  useEffect(() => () => clearTimeout(timer.current), []);
  async function copy() {
    clearTimeout(timer.current);
    try {
      await navigator.clipboard.writeText(String(value));
      setFeedback('Copiado');
    } catch {
      // Clipboard is sometimes unavailable on non-secure local network URLs.
      const input = document.createElement('textarea');
      input.value = String(value);
      input.style.cssText = 'position:fixed;opacity:0;pointer-events:none';
      document.body.appendChild(input);
      const focus = document.activeElement;
      input.select();
      try {
        if (!document.execCommand('copy')) throw new Error();
        setFeedback('Copiado');
      } catch {
        setFeedback('No se pudo copiar');
      } finally {
        input.remove();
        focus?.focus();
      }
    }
    timer.current = setTimeout(() => setFeedback(''), 1800);
  }
  return (
    <div className="wo-client-field">
      <dt>{label}</dt>
      <dd>
        <span>{value}</span>
        <button type="button" className={'wo-copy' + (feedback === 'Copiado' ? ' is-copied' : '')}
          onClick={copy} title={'Copiar ' + label.toLowerCase()} aria-label={'Copiar ' + label.toLowerCase()}>
          {feedback === 'Copiado' ? <Check size={15} /> : <Copy size={15} />}
        </button>
      </dd>
      <span className="wo-copy-feedback" role="status">{feedback}</span>
    </div>
  );
}

function PackagingEditor({ packs, selected, none, pack, setPack, onAdd, onQty, onRemove, onNone, busy }) {
  return (
    <section className="wo-packaging">
      <h4><Package size={17} /> Empaques reales de inventario</h4>
      <fieldset disabled={none || busy} className="wo-pack-controls" aria-label="Seleccionar empaques">
        <div className="wo-pack-toolbar">
          <select aria-label="Seleccionar empaque" value={pack} onChange={e => setPack(e.target.value)}>
            <option value="">Seleccionar empaque</option>
            {packs.map(p => <option key={p.id} value={p.id}>{p.nombre} · {money(p.precio)}</option>)}
          </select>
          <button type="button" className="wo-button wo-secondary" disabled={!pack} onClick={onAdd}><Plus size={16} /> Agregar</button>
        </div>
        {selected.length > 0 ? (
          <ul className="wo-pack-list">
            {selected.map(p => {
              const name = packs.find(x => x.id === p.product_id)?.nombre || 'Empaque no disponible';
              return (
                <li key={p.product_id}>
                  <span className="wo-pack-name">{name}</span>
                  <div className="wo-pack-actions">
                    <div className="wo-stepper">
                      <button type="button" aria-label={'Reducir cantidad de ' + name} disabled={p.cantidad <= 1} onClick={() => onQty(p.product_id, p.cantidad - 1)}><Minus size={15} /></button>
                      <input type="number" min="1" max="100" step="1" value={p.cantidad} aria-label={'Cantidad de ' + name} onChange={e => onQty(p.product_id, e.target.value)} />
                      <button type="button" aria-label={'Aumentar cantidad de ' + name} disabled={p.cantidad >= 100} onClick={() => onQty(p.product_id, p.cantidad + 1)}><Plus size={15} /></button>
                    </div>
                    <button type="button" className="wo-remove" aria-label={'Quitar ' + name} onClick={() => onRemove(p.product_id)}><Trash2 size={15} /> Quitar</button>
                  </div>
                </li>
              );
            })}
          </ul>
        ) : <p className="wo-empty-packs">{none ? 'Sin empaques para esta solicitud.' : 'Aún no hay empaques asignados.'}</p>}
      </fieldset>
      <label className="wo-check"><input type="checkbox" checked={none} disabled={busy} onChange={e => onNone(e.target.checked)} /> Confirmo que no requiere empaques</label>
    </section>
  );
}

function QuoteCard({ s, packs, mesas, methods, refresh }) {
  const [expanded, setExpanded] = useState(false);
  const [selected, setSelected] = useState(s.cotizacion?.empaques || []);
  const [none, setNone] = useState(Boolean(s.cotizacion?.sin_empaques));
  const [delivery, setDelivery] = useState(s.cotizacion?.cargo_delivery || '0');
  const [table, setTable] = useState(s.cotizacion?.mesa_id || '');
  const [confirmed, setConfirmed] = useState(false);
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState('');
  const [dirty, setDirty] = useState(false);
  const [pack, setPack] = useState('');
  const local = s.tipo_pedido === 'local', quoted = s.estado === 'cotizada';
  const quote = s.cotizacion || {}, quotedTotal = quote.total ?? s.subtotal;
  const hasRate = quote.total_bs != null && Number(quote.tasa_bcv) > 0;

  function change(fn) {
    fn();
    setDirty(true);
    setConfirmed(false);
  }
  function addPack() {
    change(() => {
      setSelected(prev => prev.some(x => x.product_id === +pack)
        ? prev.map(x => x.product_id === +pack ? { ...x, cantidad: packQty(x.cantidad + 1) } : x)
        : [...prev, { product_id: +pack, cantidad: 1 }]);
      setPack('');
    });
  }
  async function action(accion) {
    setBusy(accion);
    setErr('');
    try {
      const r = await fetch('/api/solicitudes-web/' + s.id + '/', {
        method: 'POST', credentials: 'include',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': decodeURIComponent(getCookie('csrftoken')) },
        body: JSON.stringify({
          accion, empaques: selected, sin_empaques: none,
          cargo_delivery: s.tipo_pedido === 'delivery' ? delivery : '0',
          mesa_id: local ? table : null, cliente_confirmo: confirmed,
        }),
      });
      const d = await r.json().catch(() => null);
      if (!r.ok || !d?.ok) {
        if (r.status === 409) { setDirty(true); setConfirmed(false); }
        throw Error(d?.message || (r.status === 403
          ? 'No se pudo validar tu sesión. Actualiza Seven e inténtalo nuevamente.'
          : 'No se pudo procesar la solicitud. Inténtalo nuevamente.'));
      }
      setDirty(false);
      setConfirmed(false);
      await refresh();
    } catch (e) {
      setErr(e.message);
    } finally {
      setBusy('');
    }
  }

  return (
    <article className="wo-card">
      <header className={'wo-card-header wo-fold-header' + (expanded ? ' is-expanded' : '')}>
        <h3><button type="button" className="wo-fold-toggle" aria-expanded={expanded}
          aria-controls={'wo-order-' + s.id} onClick={() => setExpanded(prev => !prev)}>
          <span>{s.referencia}</span>
          <ChevronDown size={20} aria-hidden="true" />
        </button></h3>
      </header>
      <div className="wo-card-body" id={'wo-order-' + s.id} hidden={!expanded}>
        <div className="wo-order-meta">
          <div><span className="wo-mode">{mode(s.tipo_pedido)}</span><time dateTime={s.fecha}>{dateFormat.format(new Date(s.fecha))}</time></div>
          <span className={'wo-status' + (quoted ? ' is-quoted' : '')}><span />{quoted ? 'Cotizada' : 'Pendiente'}</span>
        </div>
        <section className="wo-section">
          <h4>Datos del cliente</h4>
          <dl className="wo-client-grid">
            <CopyField label="Nombre" value={s.nombre + ' ' + s.apellido} />
            <CopyField label="Cédula" value={s.cedula} />
            <CopyField label="Teléfono" value={s.telefono} />
            {s.direccion && <CopyField label="Dirección" value={s.direccion} />}
          </dl>
          {s.notas && <p className="wo-muted">Nota: {s.notas}</p>}
        </section>
        <section className="wo-section">
          <h4>Detalle del pedido</h4>
          <ul className="wo-order-list">
            {s.detalle.map((i, k) => (
              <li key={k}>
                <div>
                  <span className="wo-item-name">{i.nombre} <span className="wo-muted">· {i.peso_gramos ? i.peso_gramos + ' g' : i.cantidad + ' ud.'}</span></span>
                  {i.opciones?.length > 0 && <small>{i.opciones.map(o => o.nombre).join(', ')}</small>}
                  {i.notas && <small>{i.notas}</small>}
                </div>
                <strong className="wo-money">{money(i.subtotal)}</strong>
              </li>
            ))}
          </ul>
        </section>
        {!local ? (
          <PackagingEditor packs={packs} selected={selected} none={none} pack={pack} setPack={setPack}
            onAdd={addPack} busy={Boolean(busy)}
            onQty={(id, value) => change(() => setSelected(prev => prev.map(x => x.product_id === id ? { ...x, cantidad: packQty(value) } : x)))}
            onRemove={id => change(() => setSelected(prev => prev.filter(x => x.product_id !== id)))}
            onNone={checked => change(() => { setNone(checked); if (checked) { setSelected([]); setPack(''); } })} />
        ) : (
          <label className="wo-field-label">Asignar mesa antes de aceptar
            <select value={table} disabled={Boolean(busy)} onChange={e => change(() => setTable(e.target.value))}>
              <option value="">Elegir mesa</option>
              {mesas.map(m => <option key={m.id} value={m.id}>Mesa {m.numero} · {m.estado}</option>)}
            </select>
          </label>
        )}
        {s.tipo_pedido === 'delivery' && <label className="wo-field-label">Tarifa delivery ($)
          <input type="number" min="0" step="0.01" value={delivery} disabled={Boolean(busy)} onChange={e => change(() => setDelivery(e.target.value))} />
        </label>}
        <div className="wo-summary">
          <div><span>Subtotal solicitado:</span><strong className="wo-money">{money(s.subtotal)}</strong></div>
          <button type="button" className="wo-button wo-primary" disabled={Boolean(busy)} onClick={() => action('cotizar')}>
            {busy === 'cotizar' && <LoaderCircle className="wo-spin" size={16} />}
            {busy === 'cotizar' ? 'Calculando…' : 'Calcular precio final'}
          </button>
        </div>
        {quoted && !dirty && (
          <div className="wo-quote-grid"><section className="wo-quote">
            <div className="wo-final"><h4>Precio final calculado:</h4><div className="wo-final-amounts"><strong className="wo-money">{money(quotedTotal)}</strong>{hasRate && <strong className="wo-money wo-bs">{formatBs(quote.total_bs)}</strong>}</div></div>
            {hasRate ? <small className="wo-quote-line wo-rate"><span>Tasa BCV: {formatRate(quote.tasa_bcv)} Bs/USD</span><span>{quote.fecha_tasa_bcv?.split('-').reverse().join('/')}</span></small> : <p className="wo-notice">Recalcula el precio final para incluir la tasa BCV.</p>}
            {quote.detalle?.filter(i => !s.detalle.some(o => o.product_id === i.product_id)).map((i, k) => <small className="wo-quote-line" key={k}><span>{i.nombre} · {i.cantidad}</span><span>{money(i.subtotal)}</span></small>)}
            {s.tipo_pedido === 'delivery' && <small className="wo-quote-line"><span>Delivery:</span><span>{money(quote.cargo_delivery)}</span></small>}
            <label className="wo-check"><input type="checkbox" checked={confirmed} disabled={Boolean(busy) || !hasRate} onChange={e => setConfirmed(e.target.checked)} /> El cliente confirmó el pedido y el precio final</label>
            <button type="button" className="wo-button wo-primary" disabled={!confirmed || !hasRate || Boolean(busy) || (local && !table)} onClick={() => action('aceptar')}><CheckCircle2 size={18} /> {busy === 'aceptar' ? 'Aceptando…' : 'Aceptar y crear pedido en Seven'}</button>
          </section>
          {hasRate && <CustomerMessageCard order={s} quote={quote} methods={methods} />}
          </div>
        )}
        {quoted && dirty && <p className="wo-notice">Recalcula la cotización después de cambiar empaques, tarifa o mesa.</p>}
        {err && <div className="wo-error" role="alert">{err}</div>}
        <div className="wo-footer">
          <button type="button" className="wo-reject" disabled={Boolean(busy)} onClick={() => {
            if (window.confirm('¿Rechazar esta solicitud web? No se creará pedido.')) action('rechazar');
          }}>{busy === 'rechazar' ? 'Rechazando…' : 'Rechazar solicitud'}</button>
        </div>
      </div>
    </article>
  );
}

export default function WebOrdersPage({ onBack }) {
  const [data, setData] = useState({ solicitudes: [], empaques: [], mesas: [], metodos_pago: [] });
  const [err, setErr] = useState('');
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const requestVersion = useRef(0);
  async function refresh() {
    const version = ++requestVersion.current;
    setRefreshing(true);
    try {
      const r = await fetch('/api/solicitudes-web/', { credentials: 'include', cache: 'no-store' });
      const d = await r.json();
      if (!r.ok) throw Error(d.message || 'No se pudo cargar.');
      if (version !== requestVersion.current) return;
      setData(d);
      setErr('');
    } catch (e) {
      if (version === requestVersion.current) setErr(e.message);
    } finally {
      if (version === requestVersion.current) {
        setLoading(false);
        setRefreshing(false);
      }
    }
  }
  useEffect(() => {
    refresh();
    const t = setInterval(refresh, 12000);
    return () => clearInterval(t);
  }, []);
  return (
    <section className="wo-page">
      <div className="wo-shell">
        <header className="wo-page-header">
          <div>
            <button type="button" className="wo-back" onClick={onBack}><ArrowLeft size={16} /> Volver</button>
            <h2>Solicitudes web <span className="wo-count">{data.solicitudes.length}</span></h2>
          </div>
          <div className="wo-page-actions">
            <ThemeToggle compact />
            <button type="button" className="wo-button wo-secondary wo-refresh" aria-label="Actualizar solicitudes" title="Actualizar solicitudes" disabled={refreshing} onClick={refresh}><RefreshCw className={refreshing ? 'wo-spin' : ''} size={17} /></button>
          </div>
        </header>
        <div className="wo-banner"><Info size={18} /><span>Pedidos recibidos desde la carta digital. No entran a cocina hasta confirmar el precio y aceptar la solicitud.</span></div>
        {data.puede_gestionar_metodos_pago && <PaymentMethodsManager methods={data.metodos_pago || []} refresh={refresh} />}
        {err && <div className="wo-error" role="alert">{err}</div>}
        {loading ? <div className="wo-empty"><LoaderCircle className="wo-spin" size={24} /> Cargando.</div>
          : !data.solicitudes.length ? <div className="wo-empty"><ShoppingBag size={27} /> No hay solicitudes pendientes.</div>
          : data.solicitudes.map(s => <QuoteCard key={s.id} s={s} packs={data.empaques} mesas={data.mesas} methods={data.metodos_pago || []} refresh={refresh} />)}
      </div>
    </section>
  );
}

import { useState, useEffect, useRef } from 'react';
import { Check, Copy, CreditCard, Edit3, MessageCircle, Plus, Trash2, ChevronDown } from 'lucide-react';

const TYPES = [
  ['pago_movil','Pago móvil'], ['transferencia','Transferencia bancaria'],
  ['zelle','Zelle'], ['efectivo','Efectivo'], ['otro','Otro'],
];
const FIELD_LABELS = {
  titular: 'Titular', banco: 'Banco (nombre y código)', documento: 'Cédula / RIF',
  telefono: 'Teléfono', cuenta: 'Número de cuenta', tipo_cuenta: 'Tipo de cuenta', correo: 'Correo',
};
const FIELD_ORDER = ['titular', 'banco', 'documento', 'telefono', 'cuenta', 'tipo_cuenta', 'correo'];
const TYPE_FIELDS = {
  pago_movil: ['titular','banco','documento','telefono'],
  transferencia: ['titular','banco','documento','cuenta','tipo_cuenta'],
  zelle: ['titular','correo','telefono'],
  efectivo: [], otro: FIELD_ORDER,
};
const REQUIRED = {
  pago_movil: ['titular','banco','documento','telefono'],
  transferencia: ['titular','banco','cuenta'],
  zelle: ['titular'],
};
const EMPTY = {
  nombre:'', tipo:'pago_movil', moneda:'VES', titular:'', banco:'', documento:'',
  telefono:'', cuenta:'', tipo_cuenta:'', correo:'', instrucciones:'', activo:true,
};
const money = n => '$' + Number(n || 0).toFixed(2);
const bs = n => 'Bs. ' + Number(n).toLocaleString('es-VE', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const label = t => ({ local: 'Comer en el restaurante', llevar: 'Retiro', delivery: 'Delivery' }[t] || t);
const csrf = () => document.cookie.split('; ').find(r => r.startsWith('csrftoken='))?.split('=').slice(1).join('=') || '';

export function buildCustomerMessage(order, quote, method) {
  if (!method || quote.total_bs == null || !Number(quote.tasa_bcv)) return '';
  const rows = quote.detalle?.length ? quote.detalle : order.detalle;
  const lines = [
    '¡Hola, ' + order.nombre + '!', 'Gracias por elegir *Seven Smoke & Grill*.',
    '', '*Solicitud ' + order.referencia + '*', 'Modalidad: ' + label(order.tipo_pedido),
    '', '*Detalle del pedido*',
  ];
  for (const item of rows) {
    const quantity = item.peso_gramos ? item.peso_gramos + ' g' : item.cantidad + ' ud.';
    lines.push('• ' + item.nombre + ' · ' + quantity + ' — ' + money(item.subtotal));
    if (item.opciones?.length) lines.push('  Guarniciones/opciones: ' + item.opciones.map(o => o.nombre).join(', '));
    if (item.notas) lines.push('  Nota: ' + item.notas);
  }
  if (order.tipo_pedido === 'delivery') lines.push('• Delivery — ' + money(quote.cargo_delivery));
  lines.push('', '*Total: ' + money(quote.total) + ' / ' + bs(quote.total_bs) + '*',
    '',
    '*Método de pago: ' + method.nombre + '*', '*Monto a pagar: ' + (method.moneda === 'VES' ? bs(quote.total_bs) : money(quote.total)) + '*');
  for (const field of FIELD_ORDER.filter(field => field !== 'titular')) {
    if (method[field]) lines.push(({ banco:'Banco', documento:'Cédula/RIF' }[field] || FIELD_LABELS[field]) + ': ' + method[field]);
  }
  if (method.instrucciones) lines.push(method.instrucciones);
  lines.push('', method.tipo === 'efectivo'
    ? 'Por favor, confírmanos tu pedido para continuar.'
    : 'Por favor, envíanos el comprobante de pago y confirma tu pedido para continuar.',
  '¡Gracias por preferirnos!');
  return lines.join('\n');
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const input = document.createElement('textarea');
    input.value = text;
    input.style.cssText = 'position:fixed;opacity:0;pointer-events:none';
    document.body.appendChild(input);
    const focus = document.activeElement;
    input.select();
    try {
      if (!document.execCommand('copy')) throw new Error('No se pudo copiar');
    } finally {
      input.remove();
      focus?.focus();
    }
  }
}

export function CustomerMessageCard({ order, quote, methods = [] }) {
  const [selected, setSelected] = useState('');
  const [feedback, setFeedback] = useState('');
  const timer = useRef();
  useEffect(() => () => clearTimeout(timer.current), []);
  const active = methods.filter(m => m.activo);
  const method = active.find(m => String(m.id) === selected);
  const message = buildCustomerMessage(order, quote, method);
  let phone = String(order.telefono).replace(/\D/g, '');
  if (phone.length === 11 && phone.startsWith('0')) phone = '58' + phone.slice(1);
  async function copy() {
    clearTimeout(timer.current);
    try { await copyText(message); setFeedback('Copiado'); }
    catch { setFeedback('No se pudo copiar. Selecciona el texto manualmente.'); }
    timer.current = setTimeout(() => setFeedback(''), 2200);
  }
  return (
    <section className="wo-message-card">
      <h4><MessageCircle size={17} /> Mensaje al cliente</h4>
      <p className="wo-muted">Selecciona los datos de pago y copia el mensaje listo para enviar.</p>
      <label className="wo-field-label">Método de pago
        <select value={method ? selected : ''} onChange={e => { setSelected(e.target.value); setFeedback(''); }}>
          <option value="">Seleccionar método de pago</option>
          {active.map(m => <option value={String(m.id)} key={m.id}>{m.nombre} · {m.moneda}</option>)}
        </select>
      </label>
      {!active.length && <p className="wo-notice">No hay métodos de pago activos. Administración debe registrar los datos de cobro.</p>}
      {message ? <>
        <textarea className="wo-message-preview" aria-label="Mensaje para copiar" readOnly value={message} rows={13} />
        <div className="wo-message-actions">
          <button type="button" className="wo-button wo-primary" onClick={copy}>{feedback === 'Copiado' ? <Check size={16} /> : <Copy size={16} />}{feedback === 'Copiado' ? 'Copiado' : 'Copiar mensaje'}</button>
          <a className="wo-button wo-secondary wo-whatsapp" href={'https://wa.me/' + phone + '?text=' + encodeURIComponent(message)} target="_blank" rel="noopener noreferrer" aria-label="Contactar cliente por WhatsApp"><MessageCircle size={17} /> WhatsApp</a>
        </div>
        <span role="status" className="wo-copy-status">{feedback}</span>
      </> : <div className="wo-message-placeholder"><MessageCircle size={22} /> Se generará el mensaje al elegir un método.</div>}
    </section>
  );
}

export function PaymentMethodsManager({ methods = [], refresh }) {
  const [open, setOpen] = useState(false);
  const [form, setForm] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  function start(method) {
    setForm(method ? { ...EMPTY, ...method } : { ...EMPTY });
    setError(''); setNotice('');
  }
  function update(field, value) {
    setForm(prev => {
      if (field !== 'tipo') return { ...prev, [field]: value };
      return { ...EMPTY, nombre:prev.nombre, activo:prev.activo, id:prev.id, tipo:value,
        moneda:value === 'zelle' ? 'USD' : 'VES' };
    });
  }
  async function request(method, id, values) {
    setBusy(true); setError(''); setNotice('');
    try {
      const r = await fetch('/api/solicitudes-web/metodos-pago/' + (id ? id + '/' : ''), {
        method, credentials:'include', headers:{ 'Content-Type':'application/json', 'X-CSRFToken':decodeURIComponent(csrf()) },
        ...(values ? { body:JSON.stringify(values) } : {}),
      });
      const result = await r.json().catch(() => null);
      if (!r.ok || !result?.ok) throw Error(result?.message || 'No se pudo actualizar el método de pago.');
      setForm(null);
      setNotice(method === 'DELETE' ? 'Método eliminado.' : 'Método guardado.');
      await refresh();
    } catch (e) { setError(e.message); }
    finally { setBusy(false); }
  }
  return (
    <section className="wo-payment-manager">
      <button type="button" className="wo-payment-heading" onClick={() => setOpen(!open)} aria-expanded={open}>
        <span><CreditCard size={20} /> Métodos de pago <span className="wo-count">{methods.length}</span></span>
        <ChevronDown size={19} className={open ? 'is-open' : ''} />
      </button>
      {open && <div className="wo-payment-content">
        <div className="wo-payment-toolbar"><p className="wo-muted">Configura solo información de cobro que se puede compartir con los clientes.</p>
          <button type="button" className="wo-button wo-secondary" disabled={busy} onClick={() => start()}><Plus size={16} /> Nuevo método</button></div>
        {methods.length ? <ul className="wo-method-list">
          {methods.map(m => <li key={m.id}><div><strong>{m.nombre}</strong><small>{m.tipo_nombre || TYPES.find(([k]) => k === m.tipo)?.[1]} · {m.moneda}{m.banco ? ' · ' + m.banco : ''}</small></div>
            <div className="wo-method-actions"><span className={m.activo ? 'wo-active-label' : 'wo-muted'}>{m.activo ? 'Activo' : 'Inactivo'}</span>
              <button type="button" className="wo-button wo-secondary" disabled={busy} onClick={() => start(m)} aria-label={'Editar ' + m.nombre}><Edit3 size={15} /> Editar</button>
              <button type="button" className="wo-remove" disabled={busy} aria-label={'Eliminar ' + m.nombre} onClick={() => {
                if (window.confirm('¿Eliminar el método "' + m.nombre + '"? Dejará de estar disponible para las solicitudes.')) request('DELETE', m.id);
              }}><Trash2 size={15} /> Eliminar</button></div>
          </li>)}
        </ul> : <p className="wo-muted">Todavía no hay métodos de pago registrados.</p>}
        {form && <form className="wo-method-form" onSubmit={e => { e.preventDefault(); request(form.id ? 'PUT' : 'POST', form.id, form); }}>
          <h4>{form.id ? 'Editar método de pago' : 'Registrar método de pago'}</h4>
          <div className="wo-method-fields">
            <label className="wo-field-label">Nombre del método<input required maxLength={100} placeholder="Ej. Pago móvil del restaurante" value={form.nombre} onChange={e => update('nombre', e.target.value)} /></label>
            <label className="wo-field-label">Tipo de pago<select value={form.tipo} onChange={e => update('tipo', e.target.value)}>{TYPES.map(([key, name]) => <option key={key} value={key}>{name}</option>)}</select></label>
            <label className="wo-field-label">Moneda<select value={form.moneda} disabled={['pago_movil','zelle'].includes(form.tipo)} onChange={e => update('moneda', e.target.value)}><option value="VES">Bolívares (VES)</option><option value="USD">Dólares (USD)</option></select></label>
            {TYPE_FIELDS[form.tipo]?.map(field => <label className="wo-field-label" key={field}>{FIELD_LABELS[field]}
              <input required={REQUIRED[form.tipo]?.includes(field)} type={field === 'correo' ? 'email' : field === 'telefono' ? 'tel' : 'text'} value={form[field]}
                maxLength={{titular:150,banco:120,documento:25,telefono:25,cuenta:60,tipo_cuenta:50,correo:150}[field]} onChange={e => update(field,e.target.value)} /></label>)}
          </div>
          <label className="wo-field-label">Instrucciones adicionales<textarea rows={3} maxLength={400} required={form.tipo === 'otro'} value={form.instrucciones} onChange={e => update('instrucciones',e.target.value)} placeholder="Instrucciones para el cliente (opcional)" /></label>
          <label className="wo-check"><input type="checkbox" checked={form.activo} onChange={e => update('activo',e.target.checked)} /> Método activo</label>
          <div className="wo-message-actions"><button type="submit" className="wo-button wo-primary" disabled={busy}>{busy ? 'Guardando…' : 'Guardar método'}</button>
            <button type="button" className="wo-button wo-secondary" disabled={busy} onClick={() => { setForm(null); setError(''); }}>Cancelar</button></div>
        </form>}
        {error && <div className="wo-error" role="alert">{error}</div>}
        {notice && <p className="wo-copy-status" role="status">{notice}</p>}
      </div>}
    </section>
  );
}

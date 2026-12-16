import { TotalesAjustes } from './ValorAjustes';
import { useEffect, useId, useState } from 'react';
import { RangoFechas, todayIso } from './FiltroFechas';
import BotonDescargarPdf from './BotonDescargarPdf';
import Toast from './Toast';
import useToast from '../hooks/useToast';
import useMobileBackHandler from '../hooks/useMobileBackHandler';

const URL = '/api/admin/inventario-movimientos';
const ORIGENES = [['todo', 'Ingredientes y utensilios'], ['ingredientes', 'Solo ingredientes'], ['utensilios', 'Solo utensilios y equipos']];
const TIPOS = [
  ['', 'Todos los movimientos'], ['entrada', 'Solo entradas'], ['salida', 'Solo salidas'],
  ['entrega', 'Entregas a empleados'], ['baja', 'Solo bajas'], ['ajuste', 'Solo ajustes'],
];
const ORIGENES_CON_DETALLE = new Set(['pedido', 'nota_entrega', 'comida_empleados']);

function formatCantidad(value) {
  const number = Number(value || 0);
  return number.toLocaleString('es-VE', { minimumFractionDigits: 0, maximumFractionDigits: 2 });
}

function formatMonto(value) {
  const number = Number(value || 0);
  return number.toLocaleString('es-VE', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function formatFechaHora(isoString) {
  if (!isoString) return '';
  return new Date(isoString).toLocaleString('es-VE', { day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit' });
}

const ESTADO_NOTA = {
  pagada: 'Pagada',
  abonada_parcial: 'Abonada parcial',
  pendiente_pago: 'Pendiente de pago',
  anulada: 'Anulada',
};

const TIPO_PEDIDO = { local: 'En mesa', llevar: 'Para llevar', delivery: 'Delivery' };



function conSigno(valor) {
  const monto = Number(valor);
  return monto ? (monto > 0 ? '+' : '−') + formatCantidad(Math.abs(monto)) : '0';
}

async function pedirJson(url, signal) {
  const response = await fetch(url, { credentials: 'include', cache: 'no-store', signal });
  const json = await response.json().catch(() => ({}));
  if (!response.ok || !json.ok) throw new Error(json.message || 'No se pudo cargar la información.');
  return json;
}

function useConsulta(url) {
  const [resultado, setResultado] = useState(null);
  useEffect(() => {
    const controller = new AbortController();
    pedirJson(url, controller.signal).then((data) => {
      if (!controller.signal.aborted) setResultado({ url, data });
    }).catch((error) => {
      if (!controller.signal.aborted) setResultado({ url, error: error.message });
    });
    return () => controller.abort();
  }, [url]);
  return resultado?.url === url ? resultado : null;
}

function AnalystInventarioMovimientosPage({ isMobile, onBack }) {
  const { toast, showError, hideToast } = useToast();
  const [filtros, setFiltros] = useState(() => {
    const hoy = todayIso();
    return { desde: hoy, hasta: hoy, origen: 'todo', tipo: '', q: '', receptor: '' };
  });
  const cambiar = (actualizacion) => setFiltros((prev) => ({ ...prev, ...actualizacion }));
  const consulta = new URLSearchParams(Object.entries(filtros).filter(([, valor]) => valor.trim())).toString();
  return (
    <section style={containerStyle(isMobile)}>
      <button type="button" onClick={onBack} style={backButtonStyle}>← Volver a Inventario</button>
      <header style={encabezadoStyle}>
        <h2 style={titleStyle(isMobile)}>Movimiento de inventario</h2>
        <BotonDescargarPdf url="/api/admin/reportes/inventario-movimientos-pdf/" params={filtros} onError={showError} />
      </header>
      <RangoFechas desde={filtros.desde} hasta={filtros.hasta} onChange={cambiar} />
      <div style={filtrosStyle}>
        <input type="search" value={filtros.q} onChange={(e) => cambiar({ q: e.target.value })}
          placeholder="Buscar artículo…" aria-label="Buscar artículo" style={inputStyle} />
        <select value={filtros.tipo} onChange={(e) => cambiar({ tipo: e.target.value })}
          aria-label="Tipo de movimiento" className="admin-dark-select" style={inputStyle}>
          {TIPOS.map(([valor, texto]) => <option key={valor} value={valor}>{texto}</option>)}
        </select>
        <select value={filtros.origen}
          onChange={(e) => cambiar({ origen: e.target.value, receptor: e.target.value === 'ingredientes' ? '' : filtros.receptor })}
          aria-label="Origen del inventario" className="admin-dark-select" style={inputStyle}>
          {ORIGENES.map(([valor, texto]) => <option key={valor} value={valor}>{texto}</option>)}
        </select>
        {filtros.origen !== 'ingredientes' && (
          <input type="search" value={filtros.receptor} onChange={(e) => cambiar({ receptor: e.target.value })}
            placeholder="Buscar quién recibió…" aria-label="Recibió (entregas)" style={inputStyle} />
        )}
      </div>
      <Toast toast={toast} onClose={hideToast} />
      <Articulos key={consulta} consulta={consulta} isMobile={isMobile} showError={showError} />
    </section>
  );
}

function Articulos({ consulta, isMobile, showError }) {
  const resultado = useConsulta(URL + '/?' + consulta + '&solo_resumen=1');
  const [documento, setDocumento] = useState(null);
  if (!resultado) return <div role="status" style={emptyStyle}>Cargando movimientos…</div>;
  if (resultado.error) return <div role="alert" style={noticeStyle}>{resultado.error}</div>;
  const { resumen, total_movimientos: total } = resultado.data;
  if (!resumen.length) return <div style={emptyStyle}>No hay movimientos de inventario para este período.</div>;
  return (
    <>
      <div style={resumenStyle}>
        <strong>{resumen.length}</strong> {resumen.length === 1 ? 'artículo' : 'artículos'} con movimiento
        {' · '}<strong>{total}</strong> {total === 1 ? 'movimiento' : 'movimientos'}
      </div>
      <div style={{ display: 'grid', gap: 10, minWidth: 0 }}>
        {resumen.map((item) => (
          <Tarjeta key={item.origen + '-' + item.id} item={item} consulta={consulta}
            isMobile={isMobile} showError={showError} onOrigen={setDocumento} />
        ))}
      </div>
      <TotalesAjustes totales={resultado.data.totales_ajustes} />
      {documento && <OrigenModal {...documento} onClose={() => setDocumento(null)} />}
    </>
  );
}

function Tarjeta({ item, consulta, isMobile, showError, onOrigen }) {
  const [abierto, setAbierto] = useState(false);
  const titleId = useId();
  const detalleId = useId();
  const utensilio = item.origen === 'utensilio';
  return (
    <article aria-labelledby={titleId} style={{ ...cardStyle, minWidth: 0 }}>
      <div style={cardHeaderStyle(isMobile)}>
        <div style={{ minWidth: 0 }}>
          <div id={titleId} style={nombreStyle}>{item.nombre}</div>
          <div style={mutedStyle}>{utensilio ? 'Utensilio o equipo' : 'Ingrediente'}
            {item.categoria && ' · ' + item.categoria}</div>
          <div style={mutedStyle}>Stock actual {formatCantidad(item.actual)} {item.unidad}</div>
          <div style={mutedStyle}>Período {formatCantidad(item.inicial)} → {formatCantidad(item.final)} {item.unidad}</div>
        </div>
        <div style={cifrasStyle(isMobile)}>
          <Cifra etiqueta="Entradas" valor={conSigno(item.entradas)} color="var(--vg-f-8fffb0)" />
          <Cifra etiqueta={utensilio ? 'Entregas' : 'Salidas'} valor={conSigno(-Number(item.salidas))} color="var(--vg-f-ff9d9d)" />
          {utensilio && <Cifra etiqueta="Bajas" valor={conSigno(-Number(item.bajas))} color="var(--vg-f-ff9d9d)" />}
          <Cifra etiqueta="Ajustes" valor={conSigno(item.ajustes)} />
          <Cifra etiqueta="Neto" valor={conSigno(item.neto) + ' ' + item.unidad}
            color={Number(item.neto) < 0 ? 'var(--vg-f-ff9d9d)' : 'var(--vg-f-8fffb0)'} fuerte />
        </div>
        <button type="button" aria-expanded={abierto} aria-controls={detalleId} style={toggleButtonStyle}
          onClick={() => setAbierto((valor) => !valor)}>
          {abierto ? 'Ocultar' : 'Ver movimientos (' + item.movimientos_filtrados + ')'}
        </button>
      </div>
      <div id={detalleId} hidden={!abierto}>
        {abierto && <Detalle item={item} consulta={consulta} showError={showError} onOrigen={onOrigen} />}
      </div>
    </article>
  );
}

function Detalle({ item, consulta, showError, onOrigen }) {
  const [pagina, setPagina] = useState(1);
  const utensilio = item.origen === 'utensilio';
  const params = new URLSearchParams(consulta);
  params.set('origen', utensilio ? 'utensilios' : 'ingredientes');
  params.set('articulo_id', item.id);
  params.set('pagina', pagina);
  const resultado = useConsulta(URL + '/?' + params);
  if (!resultado) return <div role="status" style={mutedStyle}>Cargando movimientos…</div>;
  if (resultado.error) return <div role="alert" style={noticeStyle}>{resultado.error}</div>;
  const { movimientos, paginas } = resultado.data;
  return (
    <div style={detalleWrapStyle}>
      {movimientos.length === 0 ? <div style={emptyStyle}>No hay movimientos para este artículo.</div> : (
        <div style={tablaScrollStyle}>
          <table aria-label={'Movimientos de ' + item.nombre} style={tablaStyle}>
            <thead>
              <tr>
                <th scope="col" style={thStyle}>Fecha y hora</th>
                <th scope="col" style={thStyle}>Tipo</th>
                <th scope="col" style={thStyle}>Cantidad</th>
                <th scope="col" style={thStyle}>Motivo</th>
                {utensilio && <th scope="col" style={thStyle}>Recibió</th>}
                <th scope="col" style={thStyle}>Usuario</th>
                <th scope="col" style={thStyle}>{utensilio ? 'Comprobante' : 'Origen'}</th>
              </tr>
            </thead>
            <tbody>
              {movimientos.map((mov) => (
                <tr key={mov.movimiento_id}>
                  <td style={tdStyle}>{formatFechaHora(mov.fecha)}</td>
                  <td style={tdStyle}><span style={tipoBadgeStyle(mov.tipo)}>{mov.tipo_label}</span></td>
                  <td style={{ ...tdStyle, whiteSpace: 'nowrap', fontWeight: 700 }}>{conSigno(mov.delta)} {item.unidad}</td>
                  <td style={{ ...tdStyle, minWidth: 160 }}>{mov.motivo || '—'}</td>
                  {utensilio && <td style={tdStyle}>{mov.receptor || '—'}</td>}
                  <td style={tdStyle}>{mov.registrado_por || '—'}</td>
                  <td style={tdStyle}>
                    {utensilio && mov.comprobante ? (
                      <BotonDescargarPdf url={'/api/admin/activos/entregas/' + mov.movimiento_id + '/comprobante-pdf/'}
                        style={linkButtonStyle} onError={showError}>{mov.comprobante}</BotonDescargarPdf>
                    ) : (
                      <OrigenCelda origen={mov.documento}
                        onAbrir={() => onOrigen({ origen: mov.documento, ingrediente: item, movimiento: mov })} />
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {paginas > 1 && <div style={encabezadoStyle}>
        <button type="button" style={toggleButtonStyle} disabled={pagina <= 1} onClick={() => setPagina(pagina - 1)}>← Anterior</button>
        <span style={mutedStyle}>Página {pagina} de {paginas}</span>
        <button type="button" style={toggleButtonStyle} disabled={pagina >= paginas} onClick={() => setPagina(pagina + 1)}>Siguiente →</button>
      </div>}
    </div>
  );
}

function OrigenCelda({ origen, onAbrir }) {
  if (!origen) return '—';
  if (!ORIGENES_CON_DETALLE.has(origen.tipo)) return origen.etiqueta;
  return <button type="button" style={linkButtonStyle} onClick={onAbrir}>{origen.etiqueta}</button>;
}

const encabezadoStyle = { display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 };
const filtrosStyle = { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 190px), 1fr))', gap: 10 };

function Cifra({ etiqueta, valor, color, fuerte = false }) {
  return (
    <div style={{ display: 'grid', gap: 2, textAlign: 'right' }}>
      <span style={{ fontSize: 11, color: 'var(--vg-f-c8bbbb)' }}>{etiqueta}</span>
      <span style={{ fontSize: fuerte ? 15 : 13.5, fontWeight: fuerte ? 800 : 700, color: color || 'var(--vg-text-strong)', whiteSpace: 'nowrap' }}>
        {valor}
      </span>
    </div>
  );
}

function OrigenModal({ origen, ingrediente, movimiento, onClose }) {

  const url = origen.tipo === 'comida_empleados'
    ? '/api/admin/comida-empleados/' + origen.id + '/'
    : URL + '/origen/' + origen.tipo + '/' + origen.id + '/';
  const consulta = useConsulta(url);
  const { comida, nota, pedido, pedidos = pedido ? [pedido] : [] } = consulta?.data || {};
  useMobileBackHandler(true, onClose);

  useEffect(() => {
    const onKeyDown = (event) => {
      if (event.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [onClose]);

  const titulo = origen.etiqueta;

  return (
    <div style={backdropStyle} onClick={onClose} role="presentation">
      <div
        style={modalStyle}
        role="dialog"
        aria-modal="true"
        aria-label={titulo}
        onClick={(event) => event.stopPropagation()}
      >
        <button type="button" onClick={onClose} style={closeButtonStyle} aria-label="Cerrar" autoFocus>×</button>
        <h3 style={modalTitleStyle}>{titulo}</h3>
        <p style={{ ...mutedStyle, margin: 0 }}>
          Movimiento de {ingrediente.nombre}: {movimiento.tipo_label.toLowerCase()} de {formatCantidad(Math.abs(Number(movimiento.delta)))} {ingrediente.unidad}
          {' · '}{formatFechaHora(movimiento.fecha)}
        </p>

        {!consulta ? <div style={mutedStyle}>Cargando...</div> : null}
        {consulta?.error ? <div style={noticeStyle}>{consulta?.error}</div> : null}

        {comida ? (
          <div style={bloqueStyle}>
            <div style={bloqueTituloStyle}>
              {comida.nombre}
              {comida.estado === 'anulada' ? <span style={estadoBadgeStyle('anulada')}> Anulada</span> : null}
            </div>
            <div style={mutedStyle}>
              {comida.tipo_origen_label} · {formatCantidad(comida.cantidad)} {comida.unidad}
              {' · '}{comida.fecha.split('-').reverse().join('/')}
              {comida.turno_label ? ` · ${comida.turno_label}` : ''}
            </div>
            <div style={mutedStyle}>Registrada por {comida.registrada_por || '—'} · costo ${formatMonto(comida.costo_total)}</div>
            {comida.nota ? <div style={mutedStyle}>Nota: {comida.nota}</div> : null}
            {comida.estado === 'anulada' ? (
              <div style={mutedStyle}>Anulada por {comida.anulada_por || '—'}: {comida.motivo_anulacion}</div>
            ) : null}
            <div style={subtituloStyle}>Ingredientes que descontó</div>
            <ul style={listaStyle}>
              {(comida.lineas || []).map((linea) => (
                <li key={linea.ingrediente_id} style={productoFilaStyle}>
                  <span>{linea.nombre}</span>
                  <span style={{ fontWeight: 700, whiteSpace: 'nowrap' }}>{formatCantidad(linea.cantidad)} {linea.unidad}</span>
                </li>
              ))}
            </ul>
          </div>
        ) : null}

        {nota ? (
          <div style={bloqueStyle}>
            <div style={bloqueTituloStyle}>Nota de entrega</div>
            <NotaResumen nota={nota} />
          </div>
        ) : null}

        {pedidos.map((pedido) => (
          <div key={pedido.id} style={bloqueStyle}>
            <div style={bloqueTituloStyle}>
              Pedido #{pedido.id}
              <span style={mutedStyle}>
                {' · '}{TIPO_PEDIDO[pedido.tipo_pedido] || pedido.tipo_pedido}
                {pedido.mesa ? ` · Mesa ${pedido.mesa}` : ''}
                {pedido.cliente ? ` · ${pedido.cliente}` : ''}
                {pedido.mesero ? ` · ${pedido.mesero}` : ''}
              </span>
            </div>
            <div style={{ ...mutedStyle, marginBottom: 6 }}>{formatFechaHora(pedido.fecha_hora)}</div>

            <div style={subtituloStyle}>Productos del pedido</div>
            {pedido.productos.length === 0 ? (
              <div style={mutedStyle}>Este pedido no tiene productos registrados.</div>
            ) : (
              <ul style={listaStyle}>
                {pedido.productos.map((producto, indice) => (
                  <li key={`${producto.producto}-${indice}`} style={productoFilaStyle}>
                    <span>
                      {producto.cantidad} × {producto.producto}
                      {producto.peso_gramos ? ` (${formatCantidad(producto.peso_gramos)} g)` : ''}
                      {producto.notas ? <span style={mutedStyle}> — {producto.notas}</span> : null}
                    </span>
                    <span style={{ fontWeight: 700, whiteSpace: 'nowrap' }}>${formatMonto(producto.subtotal)}</span>
                  </li>
                ))}
                <li style={{ ...productoFilaStyle, fontWeight: 800, borderTop: '1px solid rgba(var(--vg-ink), 0.12)' }}>
                  <span>Total del pedido</span>
                  <span>${formatMonto(pedido.total)}</span>
                </li>
              </ul>
            )}

            <div style={subtituloStyle}>Nota de entrega</div>
            {pedido.notas_entrega.length === 0 && pedido.facturas.length === 0 ? (
              <div style={mutedStyle}>Este pedido no tiene nota de entrega ni factura.</div>
            ) : null}
            {pedido.notas_entrega.map((nota) => <NotaResumen key={nota.id} nota={nota} />)}
            {pedido.facturas.map((factura) => (
              <div key={factura.id} style={notaStyle}>
                <strong>Factura {factura.codigo}</strong>
              </div>
            ))}
          </div>
        ))}
      </div>
    </div>
  );
}

function NotaResumen({ nota }) {
  return (
    <div style={notaStyle}>
      <div style={{ display: 'flex', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
        <strong>Nota de entrega {nota.codigo}</strong>
        <span style={estadoBadgeStyle(nota.estado)}>{ESTADO_NOTA[nota.estado] || nota.estado}</span>
      </div>
      <div style={mutedStyle}>
        {formatFechaHora(nota.fecha_emision)}
        {nota.metodo_pago ? ` · ${nota.metodo_pago}` : ''}
        {' · '}${formatMonto(nota.total)}
      </div>
      {nota.pedidos && nota.pedidos.length > 1 ? (
        <div style={mutedStyle}>
          Esta nota cubre {nota.pedidos.length} pedidos ({nota.pedidos.map((id) => `#${id}`).join(', ')}); su total es el de todos.
        </div>
      ) : null}
      {nota.estado === 'anulada' && nota.motivo_anulacion ? (
        <div style={mutedStyle}>Motivo de anulación: {nota.motivo_anulacion}</div>
      ) : null}
    </div>
  );
}

const containerStyle = (isMobile) => ({ display: 'grid', gap: 14, padding: isMobile ? 6 : 10 });
const backButtonStyle = { display: 'inline-flex', alignItems: 'center', gap: 6, width: 'fit-content', border: 'none', borderRadius: 999, padding: '11px 18px', background: 'linear-gradient(90deg, #1d4ed8 0%, #3b82f6 100%)', color: '#fff', fontWeight: 700, cursor: 'pointer', boxShadow: '0 8px 20px rgba(37, 99, 235, 0.35)' };
const titleStyle = (isMobile) => ({ margin: 0, color: 'var(--vg-text-strong)', fontSize: isMobile ? 26 : 32 });
const mutedStyle = { color: 'var(--vg-f-c8bbbb)', fontSize: 12.5 };
const emptyStyle = { minHeight: 90, display: 'grid', placeItems: 'center', borderRadius: 16, border: '1px dashed rgba(var(--vg-ink), 0.14)', color: 'var(--vg-f-c8bbbb)', textAlign: 'center', padding: 16 };
const noticeStyle = { padding: '12px 14px', borderRadius: 12, border: '1px solid var(--vg-f-ff9191-a220)', background: 'rgba(255, 98, 98, 0.12)', color: 'var(--vg-f-ffd8d8)' };
const inputStyle = { width: '100%', boxSizing: 'border-box', borderRadius: 12, border: '1px solid rgba(var(--vg-ink), 0.16)', background: 'var(--vg-s-161010)', padding: '10px 12px', color: 'var(--vg-text-strong)', fontSize: 14 };
const resumenStyle = { color: 'var(--vg-f-d2c3c3)', fontSize: 14 };
const cardStyle = { borderRadius: 16, border: '1px solid rgba(var(--vg-ink), 0.1)', background: 'linear-gradient(180deg, var(--vg-bg-card) 0%, var(--vg-s-080808-a980) 100%)', padding: 14 };
const cardHeaderStyle = (isMobile) => ({ display: 'flex', flexDirection: isMobile ? 'column' : 'row', alignItems: isMobile ? 'stretch' : 'center', justifyContent: 'space-between', gap: 12 });
const nombreStyle = { color: 'var(--vg-text-strong)', fontWeight: 700, fontSize: 16 };
const cifrasStyle = (isMobile) => ({ display: 'flex', gap: isMobile ? 14 : 22, flexWrap: 'wrap', justifyContent: isMobile ? 'flex-start' : 'flex-end', marginLeft: isMobile ? 0 : 'auto' });
const toggleButtonStyle = { border: '1px solid rgba(var(--vg-ink), 0.16)', borderRadius: 999, padding: '8px 14px', background: 'rgba(var(--vg-ink), 0.05)', color: 'var(--vg-text-strong)', fontWeight: 700, fontSize: 12.5, cursor: 'pointer', whiteSpace: 'nowrap' };
const detalleWrapStyle = { marginTop: 12, paddingTop: 12, borderTop: '1px solid rgba(var(--vg-ink), 0.08)' };
const tablaScrollStyle = { overflowX: 'auto', maxHeight: 460, overflowY: 'auto' };
const tablaStyle = { width: '100%', borderCollapse: 'collapse', fontSize: 13 };
const thStyle = { textAlign: 'left', padding: '8px 10px', color: 'var(--vg-f-c8bbbb)', fontSize: 11.5, fontWeight: 700, borderBottom: '1px solid rgba(var(--vg-ink), 0.12)', position: 'sticky', top: 0, background: 'var(--vg-s-0a0808-a990)' };
const tdStyle = { padding: '8px 10px', borderBottom: '1px solid rgba(var(--vg-ink), 0.06)', color: 'var(--vg-text-strong)', verticalAlign: 'top' };
const linkButtonStyle = { border: 'none', background: 'transparent', padding: 0, color: 'var(--vg-f-bfe0ff)', fontWeight: 700, fontSize: 13, textDecoration: 'underline', cursor: 'pointer', textAlign: 'left' };

const tipoBadgeStyle = (tipo) => ({
  display: 'inline-block', padding: '2px 8px', borderRadius: 999, fontSize: 11, fontWeight: 800,
  color: tipo === 'entrada' ? 'var(--vg-f-8fffb0)' : ['salida', 'entrega', 'baja'].includes(tipo) ? 'var(--vg-f-ff9d9d)' : 'var(--vg-f-ffcf7d)',
  background: tipo === 'entrada' ? 'rgba(70, 200, 120, 0.14)' : ['salida', 'entrega', 'baja'].includes(tipo) ? 'rgba(255, 98, 98, 0.14)' : 'rgba(255, 190, 120, 0.14)',
});

const estadoBadgeStyle = (estado) => ({
  display: 'inline-block', padding: '2px 10px', borderRadius: 999, fontSize: 11, fontWeight: 800,
  color: estado === 'anulada' ? 'var(--vg-f-ffb3b3)' : estado === 'pagada' ? 'var(--vg-f-8fffb0)' : 'var(--vg-f-ffcf7d)',
  background: estado === 'anulada' ? 'rgba(255, 98, 98, 0.14)' : estado === 'pagada' ? 'rgba(70, 200, 120, 0.14)' : 'rgba(255, 190, 120, 0.14)',
});

const backdropStyle = { position: 'fixed', inset: 0, zIndex: 1000, background: 'rgba(0, 0, 0, 0.6)', display: 'grid', placeItems: 'center', padding: 16 };
const modalStyle = { position: 'relative', width: '100%', maxWidth: 560, maxHeight: '88vh', boxSizing: 'border-box', overflowY: 'auto', borderRadius: 20, border: '1px solid var(--vg-f-ff9191-a300)', background: 'linear-gradient(180deg, var(--vg-s-1c0c0c-a980) 0%, var(--vg-s-0a0808-a990) 100%)', padding: '22px 22px 20px', boxShadow: '0 20px 50px rgba(0, 0, 0, calc(0.45 * var(--vg-shadow-k)))', display: 'grid', gap: 12 };
const closeButtonStyle = { position: 'absolute', top: 10, right: 10, width: 32, height: 32, borderRadius: '50%', border: 'none', background: 'rgba(var(--vg-ink), 0.1)', color: 'var(--vg-text-strong)', fontSize: 20, lineHeight: 1, cursor: 'pointer', display: 'grid', placeItems: 'center' };
const modalTitleStyle = { margin: 0, color: 'var(--vg-text-strong)', fontSize: 20, fontWeight: 800, paddingRight: 34 };
const bloqueStyle = { borderRadius: 14, border: '1px solid rgba(var(--vg-ink), 0.1)', background: 'rgba(var(--vg-ink), 0.03)', padding: '12px 14px', display: 'grid', gap: 4 };
const bloqueTituloStyle = { color: 'var(--vg-text-strong)', fontWeight: 800, fontSize: 14.5 };
const subtituloStyle = { marginTop: 8, color: 'var(--vg-f-ffb0b0)', fontSize: 11.5, fontWeight: 800, textTransform: 'uppercase', letterSpacing: '0.06em' };
const listaStyle = { listStyle: 'none', margin: 0, padding: 0, display: 'grid', gap: 2 };
const productoFilaStyle = { display: 'flex', justifyContent: 'space-between', gap: 12, padding: '5px 0', color: 'var(--vg-text-strong)', fontSize: 13.5 };
const notaStyle = { borderRadius: 10, border: '1px solid rgba(var(--vg-ink), 0.1)', background: 'rgba(var(--vg-ink), 0.04)', padding: '8px 10px', display: 'grid', gap: 2, color: 'var(--vg-text-strong)', fontSize: 13.5 };

export default AnalystInventarioMovimientosPage;

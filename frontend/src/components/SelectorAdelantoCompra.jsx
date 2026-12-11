import { useEffect, useState } from 'react';
import { formatearFecha } from '../utils/fechas';

export const URL_ADELANTOS = '/api/admin/compras/adelantos/';
export const nuevaSeleccionAdelanto = () => ({ opcion: '', registro: null, tasa: '' });
const formato = new Intl.NumberFormat('es-VE', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
export const montoAdelanto = (importe, moneda) => (moneda === 'VES' ? 'Bs ' : '$ ') + formato.format(Number(importe));

function unidades(valor, decimales) {
  const texto = String(valor ?? '').trim().replace(',', '.');
  if (!/^(\d+(\.\d*)?|\.\d+)$/.test(texto)) return null;
  const [entero, fraccion = ''] = texto.split('.');
  if (fraccion.length > decimales) return null;
  return BigInt(entero + fraccion.padEnd(decimales, '0'));
}

export function evaluarAdelanto(seleccion, proveedor, moneda, total) {
  const { opcion, registro, tasa } = seleccion;
  if (!opcion) return { error: 'Indica si la compra tiene un adelanto del proveedor.' };
  if (opcion === 'no') return { payload: { tiene_adelanto: false } };
  if (!proveedor.trim()) return { error: 'Escribe el proveedor para buscar sus adelantos.' };
  if (!registro) return { error: 'Selecciona un adelanto pendiente del proveedor.' };
  const cruzada = registro.moneda !== moneda;
  const tasaEntera = cruzada ? unidades(tasa, 4) : null;
  if (cruzada && (!tasaEntera || tasaEntera >= 1000000000000n)) {
    return { error: 'Indica la tasa pactada en Bs por dólar (hasta 4 decimales).', cruzada };
  }
  let aplicado = unidades(registro.importe, 2);
  const bruto = unidades(total, 2);
  if (bruto === null) return { error: 'Indica el total de la factura para calcular el saldo.', cruzada };
  if (cruzada) {
    aplicado = moneda === 'VES' ? (aplicado * tasaEntera + 5000n) / 10000n
      : (aplicado * 10000n + tasaEntera / 2n) / tasaEntera;
  }
  if (aplicado <= 0n || aplicado > bruto) {
    return { error: 'El adelanto debe ser mayor a cero y no puede exceder el total de la factura.', cruzada };
  }
  return {
    cruzada, aplicado: montoAdelanto(Number(aplicado) / 100, moneda),
    saldo: montoAdelanto(Number(bruto - aplicado) / 100, moneda),
    payload: { tiene_adelanto: true, adelanto_id: registro.id, ...(cruzada && { tasa_adelanto: tasa.replace(',', '.') }) },
  };
}

export default function SelectorAdelantoCompra({ seleccion, onChange, proveedor, moneda, total, inputStyle }) {
  const [respuesta, setRespuesta] = useState(null);
  const [busqueda, setBusqueda] = useState('');
  const nombre = proveedor.trim();
  const { opcion, registro, tasa } = seleccion;
  const activo = opcion === 'si' && !!nombre;
  useEffect(() => {
    if (!activo) return undefined;
    const controller = new AbortController();
    const params = new URLSearchParams({ pendientes: '1', proveedor: nombre });
    fetch(URL_ADELANTOS + '?' + params, { credentials: 'include', signal: controller.signal })
      .then(async (response) => {
        const data = await response.json();
        if (!response.ok || !data.ok) throw new Error(data.message);
        if (!controller.signal.aborted) setRespuesta({ nombre, adelantos: data.adelantos });
      }).catch(() => {
        if (!controller.signal.aborted) setRespuesta({ nombre, error: 'No se pudieron cargar los adelantos.' });
      });
    return () => controller.abort();
  }, [activo, nombre]);
  const fuente = respuesta?.nombre === nombre ? respuesta : null;
  const opciones = fuente?.adelantos || [];
  const filtro = busqueda.trim().toLowerCase();
  const visibles = opciones.filter((a) => a.id === registro?.id ||
    [a.id, a.referencia, a.metodo_pago, a.fecha_pago, a.importe].some((v) => String(v ?? '').toLowerCase().includes(filtro)));
  const estimacion = evaluarAdelanto(seleccion, proveedor, moneda, total);
  return (
    <fieldset style={fieldset}>
      <legend>Adelanto del proveedor</legend>
      <label style={campo}>
        ¿Hay un adelanto para esta compra?
        <select value={opcion} style={inputStyle} onChange={(e) => {
          setRespuesta(null);
          setBusqueda('');
          onChange({ ...nuevaSeleccionAdelanto(), opcion: e.target.value });
        }}>
          <option value="">Seleccionar</option>
          <option value="no">Sin adelanto</option>
          <option value="si">Con adelanto</option>
        </select>
      </label>
      {opcion === 'si' && !nombre && <span>Escribe el proveedor para buscar sus adelantos.</span>}
      {activo && (
        <>
          <label style={campo}>Buscar adelanto
            <input type="search" value={busqueda} onChange={(e) => setBusqueda(e.target.value)}
              placeholder="Referencia, fecha o cuenta" style={inputStyle} />
          </label>
          <label style={campo}>Adelanto pendiente
            <select value={registro?.id || ''} disabled={!opciones.length} style={inputStyle} onChange={(e) => onChange({
              opcion, registro: opciones.find((a) => String(a.id) === e.target.value) || null, tasa: '',
            })}>
              <option value="">
                {!fuente ? 'Cargando adelantos…' : fuente.error || (opciones.length ? 'Seleccionar adelanto' : 'Este proveedor no tiene adelantos pendientes')}
              </option>
              {visibles.map((a) => (
                <option key={a.id} value={a.id}>
                  #{a.id} · {montoAdelanto(a.importe, a.moneda)} · {formatearFecha(a.fecha_pago)}
                  {a.referencia && ' · Ref. ' + a.referencia}
                </option>
              ))}
            </select>
          </label>
          {opciones.length > 0 && !visibles.length && <span>No se encontraron adelantos con esa búsqueda.</span>}
          {estimacion.cruzada && (
            <label style={campo}>Tasa pactada con el proveedor (Bs por dólar)
              <input type="number" step="0.0001" min="0.0001" value={tasa} style={inputStyle}
                onChange={(e) => onChange({ ...seleccion, tasa: e.target.value })} />
            </label>
          )}
          {estimacion.saldo && <strong>Adelanto aplicado {estimacion.aplicado} · Saldo pendiente {estimacion.saldo}</strong>}
          {registro && estimacion.error && <span role="status">{estimacion.error}</span>}
        </>
      )}
    </fieldset>
  );
}

const campo = { display: 'grid', gap: 6, minWidth: 0 };
const fieldset = { display: 'grid', gap: 10, minWidth: 0, border: '1px solid rgba(var(--vg-ink), 0.16)',
  borderRadius: 12, margin: '12px 0', padding: 12, color: 'var(--vg-text-strong)' };

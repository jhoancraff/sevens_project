import { useEffect, useRef, useState } from 'react';
import {
  Plus,
  ArrowUpRight,
  ChevronRight,
  ChevronDown,
  ReceiptText,
  CalendarDays,
  PackagePlus,
  Wallet,
  ClipboardList,
  CircleAlert,
  TriangleAlert,
  ShoppingBag,
  Banknote,
  Table2,
  Boxes,
  HandCoins,
  X,
} from 'lucide-react';
import useMobileBackHandler from '../hooks/useMobileBackHandler';
import { limpiarRangoSeleccionado, limpiarFechaSeleccionada } from '../utils/fechaContabilidad';
import './InicioDashboard.css';

const colores = ['#ff5d60', '#ffb85e', '#55d8a4', '#79aaff', '#bd94fa', '#f589c4', '#76ddde'];
const periodos = { hoy: 'Hoy', ayer: 'Ayer', semana: 'Últimos 7 días', mes: 'Este mes' };
const accesos = [
  [PackagePlus, 'Cargar compra', 'admin-ingredients-compras-borrador'],
  [Wallet, 'Registrar gasto', 'gastos-operativos'],
  [Boxes, 'Inventario', 'admin-ingredients'],
  [ClipboardList, 'Cuadre de caja', 'contabilidad-cuadre-caja'],
  [HandCoins, 'Flujo bancario', 'contabilidad-flujo-banco'],
];
const numero = (n, decimales = 2) =>
  Number(n).toLocaleString('es-VE', { minimumFractionDigits: decimales, maximumFractionDigits: decimales });
const usd = (n) => '$' + numero(n);
const promedio = (fila) => (fila.tickets ? Number(fila.ventas) / fila.tickets : 0);
const fechaLocal = (iso) => new Date(iso + 'T12:00:00');

function useResumen(periodo) {
  const [resultado, setResultado] = useState(null);
  const [error, setError] = useState('');
  const [intento, reintentar] = useState(0);
  useEffect(() => {
    setError('');
    const controller = new AbortController();
    let cargando = false;
    const actualizar = async () => {
      if (cargando || document.hidden) return;
      cargando = true;
      try {
        const res = await fetch('/api/admin/reportes/inicio/?periodo=' + periodo, {
          credentials: 'include',
          cache: 'no-store',
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        if (res.status === 403 || res.status === 401) setResultado(null);
        const json = await res.json();
        if (!res.ok || !json.ok || !json.actual) throw new Error();
        if (!controller.signal.aborted) {
          setResultado({ periodo, datos: json });
          setError('');
        }
      } catch {
        if (!controller.signal.aborted) setError('No se pudo actualizar el resumen.');
      } finally {
        cargando = false;
      }
    };
    actualizar();
    const intervalo = setInterval(actualizar, 60000);
    document.addEventListener('visibilitychange', actualizar);
    return () => {
      controller.abort();
      clearInterval(intervalo);
      document.removeEventListener('visibilitychange', actualizar);
    };
  }, [periodo, intento]);
  return {
    datos: resultado?.periodo === periodo ? resultado.datos : null,
    error,
    reintentar: () => reintentar((n) => n + 1),
  };
}

function curva(valores, ancho, alto, maximo) {
  const paso = ancho / Math.max(1, valores.length - 1);
  const y = (i) => alto * (1 - valores[i] / maximo);
  return valores.reduce((d, _, i) => {
    const medio = (i - 0.5) * paso;
    return i
      ? d + ' C' + medio + ' ' + y(i - 1) + ' ' + medio + ' ' + y(i) + ' ' + i * paso + ' ' + y(i)
      : 'M0 ' + y(i);
  }, '');
}

function Indicador({
  icono: Icon,
  titulo,
  valor,
  anterior,
  serie,
  comparacion,
  onClick,
  moneda = false,
  children,
  ayuda,
}) {
  const cambio = anterior ? (valor / anterior - 1) * 100 : null;
  const negativo = cambio < 0;
  return (
    <button className="panel indicador" onClick={onClick} title={ayuda}>
      <span className="etiqueta">
        <Icon />
        {titulo}
      </span>
      <strong>{moneda ? usd(valor) : valor}</strong>
      {children || (
        <>
          <span className={negativo ? 'baja' : 'sube'}>
            {cambio === null ? 'Sin base' : (negativo ? '↘ ' : '↗ ') + numero(Math.abs(cambio), 1) + ' %'}
          </span>{' '}
          <span>{comparacion}</span>
          <svg className="spark" preserveAspectRatio="none" viewBox="0 0 86 43" aria-hidden="true">
            <path
              d={curva(serie, 86, 43, Math.max(1, ...serie))}
              fill="none"
              stroke={negativo ? colores[0] : colores[2]}
              strokeWidth="2.4"
            />
          </svg>
        </>
      )}
    </button>
  );
}

function Grafico({ datos, periodo }) {
  const [punto, setPunto] = useState(null);
  const porHora = datos.actual.serie.length === 24 && datos.desde === datos.hasta;
  const hoy = datos.actual.serie.map((f) => Number(f.ventas));
  const previo = datos.referencia.map((f) => Number(f.ventas));
  const inicio = fechaLocal(datos.desde);
  const dia = inicio.toLocaleDateString('es-VE', { weekday: 'long' });
  const comparar = porHora ? dia[0].toUpperCase() + dia.slice(1) + ' pasado' : 'Período anterior';
  const hora = Number(datos.actualizado.slice(11, 13));
  const primeraVenta = hoy.findIndex((v, i) => v || previo[i]);
  const primero = porHora
    ? Math.max(0, Math.min(10, periodo === 'hoy' ? hora : 23, primeraVenta < 0 ? 10 : primeraVenta) - 1)
    : 0;
  const fin =
    periodo === 'hoy'
      ? Math.max(
          1,
          hora,
          hoy.reduce((ultimo, v, i) => (v ? i : ultimo), 0),
        )
      : hoy.length - 1;
  const valores = hoy.slice(primero, fin + 1);
  const anteriores = previo.slice(primero, fin + 1);
  const pico = Math.max(1, ...valores, ...anteriores);
  const escala = 10 ** Math.floor(Math.log10(pico / 4));
  const maximo = 4 * escala * Math.ceil(pico / 4 / escala);
  const path = curva(valores, 626, 174, maximo);
  const paso = 626 / (valores.length - 1);
  const etiqueta = (i) => {
    if (porHora) return String(primero + i).padStart(2, '0') + ':00';
    const dia = new Date(inicio);
    dia.setDate(dia.getDate() + i);
    return dia.getDate() + '/' + (dia.getMonth() + 1);
  };
  const indice = punto === null ? null : Math.min(punto, valores.length - 1);
  return (
    <article className="panel grafico">
      <h2>
        Ventas por {porHora ? 'hora' : 'día'}
        <small>
          <i />
          {periodos[periodo]} <i className="previo" />
          {comparar}
        </small>
      </h2>
      <svg
        className="lineas"
        viewBox="0 0 694 221"
        role="img"
        aria-label="Comparación de ventas en dólares"
        onMouseLeave={() => setPunto(null)}
      >
        <defs>
          <linearGradient id="inicioArea" x2="0" y2="1">
            <stop stopColor={colores[0]} stopOpacity=".45" />
            <stop offset="1" stopColor={colores[0]} stopOpacity=".02" />
          </linearGradient>
        </defs>
        <g transform="translate(58,12)">
          {[0, 1, 2, 3, 4].map((n) => (
            <g key={n} transform={'translate(0,' + n * 43.5 + ')'}>
              <path d="M0 0 H626" stroke="currentColor" opacity=".16" strokeDasharray="4 4" />
              <text x="-10" y="4" textAnchor="end">
                ${Number(((maximo * (4 - n)) / 4).toFixed(2))}
              </text>
            </g>
          ))}
          <path d={path + ' L626 174 H0 Z'} fill="url(#inicioArea)" />
          <path
            d={curva(anteriores, 626, 174, maximo)}
            fill="none"
            stroke="var(--previo)"
            strokeWidth="2"
            strokeDasharray="6 5"
          />
          <path d={path} stroke={colores[0]} strokeWidth="3.5" fill="none" />
          <circle
            cx="626"
            cy={174 * (1 - valores.at(-1) / maximo)}
            r="5"
            fill={colores[0]}
            stroke="white"
            strokeWidth="2"
          />
          {valores.map((v, i) => (
            <g key={i}>
              {(i === valores.length - 1 ||
                (i % Math.ceil(valores.length / 8) === 0 && (valores.length - 1 - i) * paso >= 100)) && (
                <text x={i * paso} y="201" textAnchor={i === valores.length - 1 ? 'end' : 'middle'}>
                  {etiqueta(i)}
                </text>
              )}
              <rect
                x={Math.max(0, (i - 0.5) * paso)}
                width={i === 0 || i === valores.length - 1 ? paso / 2 : paso}
                height="180"
                fill="transparent"
                onPointerEnter={() => setPunto(i)}
                onClick={() => setPunto(i)}
              />
            </g>
          ))}
          {indice !== null && (
            <g pointerEvents="none">
              <path d={'M' + indice * paso + ' 0 v174'} stroke="currentColor" opacity=".5" />
              <g transform={'translate(' + Math.min(407, Math.max(0, indice * paso - 108)) + ',4)'}>
                <rect
                  width="218"
                  height="62"
                  rx="9"
                  fill="var(--vg-bg-base)"
                  stroke="var(--vg-border-card)"
                />
                <text x="12" y="24">
                  {etiqueta(indice)} · {usd(valores[indice])}
                </text>
                <text x="12" y="46">
                  Antes · {usd(anteriores[indice])}
                </text>
              </g>
            </g>
          )}
        </g>
      </svg>
    </article>
  );
}

function Pagos({ pagos }) {
  const [abierto, setAbierto] = useState(false);
  const dialogo = useRef(null);
  useMobileBackHandler(abierto, () => dialogo.current?.close());
  const total = pagos.reduce((n, p) => n + Number(p.monto), 0);
  const visibles =
    pagos.length > 5
      ? [
          ...pagos.slice(0, 4),
          { nombre: 'Otros', monto: pagos.slice(4).reduce((n, p) => n + Number(p.monto), 0) },
        ]
      : pagos;
  // Repartir los puntos de redondeo entre los métodos con mayor resto.
  const porcentajes = visibles.map((p) => (Number(p.monto) * 100) / total);
  const enteros = porcentajes.map(Math.floor);
  const faltan = 100 - enteros.reduce((suma, valor) => suma + valor, 0);
  porcentajes
    .map((valor, i) => ({ i, resto: valor - enteros[i] }))
    .sort((a, b) => b.resto - a.resto)
    .slice(0, faltan)
    .forEach(({ i }) => {
      enteros[i] += 1;
    });
  let posicion = 0;
  const segmentos = visibles.map((p, i) => {
    const inicio = posicion;
    posicion += porcentajes[i];
    return (
      colores[i] +
      ' ' +
      inicio +
      '% ' +
      (posicion - Math.min(0.4, (posicion - inicio) / 4)) +
      '%, transparent 0 ' +
      posicion +
      '%'
    );
  });
  const abrir = () => {
    dialogo.current.showModal();
    setAbierto(true);
  };
  return (
    <article className="panel">
      <h2>
        <button className="enlaceTitulo" onClick={abrir}>
          Métodos de pago
          <ArrowUpRight />
        </button>
      </h2>
      {total > 0 ? (
        <button className="pay" onClick={abrir} aria-label="Ver importes por método de pago">
          <span className="ring" style={{ background: 'conic-gradient(' + segmentos.join(',') + ')' }}>
            <span>
              <span>{pagos.some((p) => p.financiado) ? 'Total en pagos' : 'Total cobrado'}</span>
              <b>{usd(total)}</b>
            </span>
          </span>
          <span className="legend">
            {visibles.map((p, i) => (
              <span className="etiqueta" key={i}>
                <i style={{ background: colores[i] }} />
                {p.nombre}
                <b>{enteros[i]} %</b>
              </span>
            ))}
          </span>
        </button>
      ) : (
        <p>Sin pagos completados en este período.</p>
      )}
      <dialog ref={dialogo} onClose={() => setAbierto(false)} aria-label="Detalle de pagos">
        <h2>
          Métodos de pago
          <button aria-label="Cerrar" onClick={() => dialogo.current.close()}>
            <X />
          </button>
        </h2>
        <p>
          Pagos completados en el período, incluidos los abonos de ventas anteriores. Se excluyen propinas e
          ingresos extra.
        </p>
        {pagos.map((p, i) => (
          <div className="importe" key={i}>
            {p.nombre}
            {p.financiado ? ' (financiado)' : ''}
            <b>{usd(p.monto)}</b>
          </div>
        ))}
        <div className="importe">
          Total en pagos<b>{usd(total)}</b>
        </div>
      </dialog>
    </article>
  );
}

function stock(fila) {
  const cantidad = Number(fila.stock_actual);
  if (cantidad <= 0) return 'Agotado';
  let unidad = fila.unidad_medida;
  const convertir = cantidad >= 1000 && ['g', 'ml'].includes(unidad);
  if (convertir) unidad = unidad === 'g' ? 'kg' : 'l';
  if (unidad === 'unidad' && cantidad !== 1) unidad = 'unidades';
  return (
    (cantidad === 1 ? 'Queda ' : 'Quedan ') +
    (convertir ? cantidad / 1000 : cantidad).toLocaleString('es-VE', { maximumFractionDigits: 5 }) +
    ' ' +
    unidad
  );
}

function Resumen({ datos, periodo, onNavigate }) {
  const { actual, anterior, mesas, productos, alertas, desde, hasta } = datos;
  const comparacion = periodo === 'hoy' ? 'vs. ayer' : periodo === 'ayer' ? 'vs. anteayer' : 'vs. previo';
  const ventas = () => onNavigate('contabilidad-ventas-dia', { desde, hasta });
  const ocupacion = mesas.total ? Math.round((mesas.ocupadas * 100) / mesas.total) : 0;
  const serie =
    periodo === 'hoy' ? actual.serie.slice(0, Number(datos.actualizado.slice(11, 13)) + 1) : actual.serie;
  return (
    <>
      <section className="stats" aria-label="Indicadores">
        <Indicador
          icono={Banknote}
          titulo={desde === hasta ? 'Ventas del día' : 'Ventas'}
          valor={Number(actual.ventas)}
          anterior={Number(anterior.ventas)}
          serie={serie.map((d) => Number(d.ventas))}
          comparacion={comparacion}
          moneda
          onClick={ventas}
          ayuda="Total de notas emitidas. Ver ventas"
        />
        <Indicador
          icono={ReceiptText}
          titulo="Pedidos"
          valor={actual.pedidos}
          anterior={anterior.pedidos}
          serie={serie.map((d) => d.pedidos)}
          comparacion={comparacion}
          onClick={ventas}
          ayuda="Pedidos distintos incluidos en las notas de entrega"
        />
        <Indicador
          icono={ShoppingBag}
          titulo="Ticket promedio"
          valor={promedio(actual)}
          anterior={promedio(anterior)}
          serie={serie.map(promedio)}
          comparacion={comparacion}
          moneda
          onClick={ventas}
          ayuda="Ventas divididas entre notas emitidas"
        />
        <Indicador
          icono={Table2}
          titulo="Mesas ocupadas"
          valor={mesas.ocupadas + ' de ' + mesas.total}
          onClick={() => onNavigate('mesas-atendidas')}
          ayuda="Mesas con pedidos abiertos hoy"
        >
          <span>
            {ocupacion} % de ocupación{periodo !== 'hoy' ? ' actual' : ''}
          </span>
          <div className="meter" style={{ '--ocupacion': ocupacion + '%' }} />
        </Indicador>
      </section>
      <section className="row">
        <Grafico datos={datos} periodo={periodo} />
        <Pagos pagos={datos.pagos} />
      </section>
      <section className="row">
        <article className="panel">
          <h2>
            Productos más vendidos
            <button className="link" onClick={() => onNavigate('movimiento-productos', { desde, hasta })}>
              Ver reporte <ChevronRight />
            </button>
          </h2>
          {!productos.length && <p>Sin productos vendidos en este período.</p>}
          {productos.map((p, i) => (
            <div className="prod" key={p.producto_id} title="Unidades o porciones de pedidos pagados">
              <span>0{i + 1}</span>
              {p.nombre}
              <div>
                <div style={{ width: (p.unidades / productos[0].unidades) * 100 + '%' }} />
              </div>
              <b>{p.unidades}</b>
            </div>
          ))}
        </article>
        <article className="panel">
          <h2>
            Alertas de inventario
            <button className="link" onClick={() => onNavigate('admin-ingredients-stock-minimo')}>
              Ver inventario <ChevronRight />
            </button>
          </h2>
          {!alertas.length && <p>Sin alertas de stock mínimo.</p>}
          {alertas.map((f) => (
            <button
              className="alert"
              key={f.id}
              onClick={() => onNavigate('admin-ingredients-edit:' + f.id)}
              style={{ '--c': f.stock_actual <= 0 ? 'var(--rojo)' : 'var(--amarillo)' }}
            >
              {f.stock_actual <= 0 ? <CircleAlert /> : <TriangleAlert />}
              {f.nombre}
              <b>{stock(f)}</b>
              <ChevronRight />
            </button>
          ))}
        </article>
      </section>
    </>
  );
}

export default function InicioDashboard({ nombre, tasa, periodo, onPeriodo, onNavigate, onNuevoPedido }) {
  const { datos, error, reintentar } = useResumen(periodo);
  const ahora = datos ? new Date(datos.actualizado.slice(0, 19)) : new Date();
  const fecha = ahora.toLocaleDateString('es-VE', {
    weekday: 'long',
    day: 'numeric',
    month: 'long',
    year: 'numeric',
  });
  const hora = ahora.getHours();
  const saludo = hora < 12 ? 'Buenos días' : hora < 19 ? 'Buenas tardes' : 'Buenas noches';
  const navegar = (vista) => {
    if (vista === 'contabilidad-cuadre-caja') {
      limpiarRangoSeleccionado();
      limpiarFechaSeleccionada();
    }
    onNavigate(vista);
  };
  return (
    <div className="inicio-marco">
      <div id="dashboard">
        <header>
          <div>
            <h1>
              {saludo}, {nombre}
            </h1>
            <div className="info">
              <span>{fecha[0].toUpperCase() + fecha.slice(1)}</span>{' '}
              <div className="estado" aria-live="polite">
                {error ? (
                  <span role="alert">
                    {error}{' '}
                    <button className="link" onClick={reintentar}>
                      Reintentar
                    </button>
                  </span>
                ) : datos ? (
                  <span>
                    <i />
                    Actualizado a las {datos.actualizado.slice(11, 16)}
                  </span>
                ) : (
                  <span>Cargando resumen…</span>
                )}
              </div>
            </div>
          </div>
          <div className="actions">
            {tasa > 0 && <span title="Tasa BCV vigente">Bs. {numero(tasa)}</span>}
            <label className="selector">
              <CalendarDays />
              {periodos[periodo]}
              <ChevronDown />
              <select aria-label="Período" value={periodo} onChange={(e) => onPeriodo(e.target.value)}>
                {Object.entries(periodos).map(([key, text]) => (
                  <option key={key} value={key}>
                    {text}
                  </option>
                ))}
              </select>
            </label>
            <button className="cta" onClick={onNuevoPedido}>
              <Plus />
              Nuevo pedido
            </button>
          </div>
        </header>
        {datos && <Resumen datos={datos} periodo={periodo} onNavigate={onNavigate} />}
        <footer className="accionesInicio">
          <b>Accesos rápidos</b>
          {accesos.map(([Icon, n, v]) => (
            <button key={v} onClick={() => navegar(v)}>
              <Icon />
              {n}
            </button>
          ))}
        </footer>
      </div>
    </div>
  );
}

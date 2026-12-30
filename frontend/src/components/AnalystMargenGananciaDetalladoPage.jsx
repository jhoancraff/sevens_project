import { useCallback, useEffect, useMemo, useState } from 'react';
import BotonDescargarPdf from './BotonDescargarPdf';
import BsAmount from './BsAmount';
import { RangoFechas } from './FiltroFechas';
import useExchangeRate from '../hooks/useExchangeRate';

function toIso(date) {
  const offset = date.getTimezoneOffset();
  const local = new Date(date.getTime() - offset * 60000);
  return local.toISOString().slice(0, 10);
}

function todayIso() {
  return toIso(new Date());
}

function formatMonto(value) {
  const number = Number(value || 0);
  return number.toLocaleString('es-VE', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function formatHora(isoString) {
  if (!isoString) return '';
  const fecha = new Date(isoString);
  return fecha.toLocaleString('es-VE', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
}

function formatCantidadFila(fila) {
  if (fila.unidad === 'kg' && fila.peso_gramos != null) {
    return `${formatMonto(fila.peso_gramos)} g`;
  }
  return `${fila.cantidad} u.`;
}

// Detalle de margen de ganancia POR PLATO, venta por venta (con el costo congelado al cobrar), segun el
// rango de fechas elegido. Se abre desde el boton "Ver detalles de margen de ganancia por plato" de
// AnalystMargenGananciaPage (ruta 'margen-ganancia-detallado' en WelcomeScreen).
function AnalystMargenGananciaDetalladoPage({ isMobile, onBack }) {
  const tasaCambio = useExchangeRate();
  // Por defecto se ve solo el día de hoy — el analista elige el rango si
  // quiere ver más.
  const [desde, setDesde] = useState(todayIso());
  const [hasta, setHasta] = useState(todayIso());
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [busqueda, setBusqueda] = useState('');
  const [isBusquedaFocused, setIsBusquedaFocused] = useState(false);
  const [productoSeleccionado, setProductoSeleccionado] = useState(null);
  const [pdfError, setPdfError] = useState('');

  const loadReport = useCallback(async (desdeConsultado, hastaConsultado) => {
    setLoading(true);
    setError('');
    try {
      const response = await fetch(
        `/api/admin/reportes/margen-ganancia/?desde=${desdeConsultado}&hasta=${hastaConsultado}`,
        { credentials: 'include', cache: 'no-store' },
      );
      const json = await response.json();
      if (!response.ok || !json.ok) {
        throw new Error(json.message || 'No se pudo cargar el reporte de margen de ganancia.');
      }
      setData(json);
    } catch (requestError) {
      setError(requestError.message || 'No se pudo cargar el reporte de margen de ganancia.');
      setData(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadReport(desde, hasta);
  }, [desde, hasta, loadReport]);

  useEffect(() => {
    setBusqueda('');
    setProductoSeleccionado(null);
    setPdfError('');
  }, [desde, hasta]);

  const secciones = data?.secciones || [];
  const resumenVentas = data?.resumen_ventas;

  const query = busqueda.trim().toLowerCase();

  // Hasta 5 coincidencias para el desplegable, mientras se escribe y todavía
  // no se ha seleccionado un plato puntual.
  const coincidencias = useMemo(() => {
    if (!query) return [];
    return secciones.filter((seccion) => seccion.nombre.toLowerCase().includes(query)).slice(0, 5);
  }, [secciones, query]);

  const handleBusquedaChange = (value) => {
    // Escribir invalida la selección anterior — el filtro solo aplica cuando
    // se elige un plato puntual del desplegable, no con el texto libre.
    setBusqueda(value);
    setProductoSeleccionado(null);
  };

  const handleSelectProducto = (seccion) => {
    setProductoSeleccionado({ producto_id: seccion.producto_id, nombre: seccion.nombre });
    setBusqueda(seccion.nombre);
    setIsBusquedaFocused(false);
  };

  const handleQuitarFiltro = () => {
    setProductoSeleccionado(null);
    setBusqueda('');
  };

  // Una sección = un producto (con todas sus ventas individuales) — si hay un
  // plato seleccionado del desplegable, solo se muestra esa sección; si no,
  // se muestran todas.
  const seccionesFiltradas = useMemo(() => {
    if (!productoSeleccionado) return secciones;
    return secciones.filter((seccion) => seccion.producto_id === productoSeleccionado.producto_id);
  }, [secciones, productoSeleccionado]);

  // Totales de lo que se ve (todas las ventas del rango, o las del plato elegido): se suman linea por
  // linea, asi que un plato que se repite cuenta cada vez que se vendio.
  const totalesVisibles = useMemo(() => {
    // Sin filtro de plato se usan los totales del servidor, que suman las ventas sin redondear y redondean una sola
    // vez. Sumar aqui los totales ya redondeados de cada plato arrastraba centavos de diferencia (cada plato redondea
    // a su centavo) y el costo no coincidia con el del Estado de resultados.
    if (!productoSeleccionado && data?.totales) {
      const t = data.totales;
      return {
        lineas: Number(data.total_lineas || 0),
        ingreso: Number(data.resumen_ventas?.ingreso_total ?? t.ingreso_total),
        costo: Number(t.costo_total),
        costoConMargen: Number(t.costo_con_margen_total),
        ganancia: Number(data.resumen_ventas?.ganancia_monto ?? t.ganancia_monto),
        gananciaPct: Number(data.resumen_ventas?.ganancia_pct ?? t.ganancia_pct),
      };
    }
    const acumulado = { lineas: 0, ingreso: 0, costo: 0, costoConMargen: 0 };
    seccionesFiltradas.forEach((seccion) => {
      acumulado.lineas += Number(seccion.total_lineas || 0);
      acumulado.ingreso += Number(seccion.total_ingreso || 0);
      acumulado.costo += Number(seccion.total_costo || 0);
      acumulado.costoConMargen += Number(seccion.total_costo_con_margen || 0);
    });
    const ganancia = acumulado.ingreso - acumulado.costoConMargen;
    return { ...acumulado, ganancia, gananciaPct: acumulado.ingreso > 0 ? (ganancia / acumulado.ingreso) * 100 : 0 };
  }, [seccionesFiltradas, productoSeleccionado, data]);

  return (
    <section style={containerStyle(isMobile)}>
      <div className="no-print" style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 12 }}>
        <button type="button" onClick={onBack} style={backButtonStyle}>
          ← Volver
        </button>
        {/* PDF del rango elegido, agrupado por plato; con un plato elegido en el buscador, solo ese plato. */}
        <BotonDescargarPdf
          url="/api/admin/reportes/margen-por-plato-pdf/"
          params={{ desde, hasta, producto_id: productoSeleccionado?.producto_id }}
          onError={setPdfError}
        >
          {productoSeleccionado ? `Descargar PDF de ${productoSeleccionado.nombre}` : 'Descargar PDF'}
        </BotonDescargarPdf>
      </div>

      <div>
        <h2 style={titleStyle(isMobile)}>Detalles de margen de ganancia por plato</h2>
        <p style={subtitleStyle}>
          Solo ventas cobradas, igual que el Estado de resultados: notas de entrega pagadas o abonadas, por su fecha de
          emisión. Una nota pendiente de pago no entra hasta que se abona, y una abonada a medias cuenta la parte cobrada.
          {' '}Los ingresos de los platos incluyen los descuentos distribuidos proporcionalmente. Los servicios y el delivery se muestran aparte.
        </p>
      </div>

      <RangoFechas
        desde={desde}
        hasta={hasta}
        onChange={(rango) => {
          setDesde(rango.desde);
          setHasta(rango.hasta);
        }}
      />

      {pdfError ? <div style={noticeStyle}>{pdfError}</div> : null}

      {loading ? <div style={emptyStyle}>Cargando reporte...</div> : null}
      {!loading && error ? <div style={noticeStyle}>{error}</div> : null}

      {!loading && !error && data ? (
        <section style={panelStyle}>
          <div style={sectionTitleStyle}>
            {desde === hasta ? `Ventas del ${desde}` : `Ventas del ${desde} al ${hasta}`}
          </div>

          <div style={totalesWrapStyle}>
            <div style={totalesTituloStyle}>
              {productoSeleccionado ? `Totales de ${productoSeleccionado.nombre}` : 'Totales del período'}
            </div>
            <div style={totalesGridStyle(isMobile)}>
              <div style={totalCardStyle}>
                <div style={totalLabelStyle}>Líneas de productos</div>
                <div style={totalValueStyle}>{totalesVisibles.lineas}</div>
              </div>
              <div style={totalCardStyle}>
                <div style={totalLabelStyle}>Ingreso total</div>
                <div style={totalValueStyle}>${formatMonto(totalesVisibles.ingreso)}</div>
              </div>
              <div style={totalCardStyle}>
                <div style={totalLabelStyle}>Costo total</div>
                <div style={totalValueStyle}>${formatMonto(totalesVisibles.costo)}</div>
              </div>
              <div style={totalCardStyle}>
                <div style={totalLabelStyle}>Costo + margen de producción</div>
                <div style={totalValueStyle}>${formatMonto(totalesVisibles.costoConMargen)}</div>
              </div>
              <div style={totalCardStyle}>
                <div style={totalLabelStyle}>Ganancia total</div>
                <div style={{ ...totalValueStyle, color: totalesVisibles.ganancia >= 0 ? 'var(--vg-f-8fffb0)' : 'var(--vg-f-ff9d9d)' }}>
                  ${formatMonto(totalesVisibles.ganancia)}
                </div>
                <div style={{ color: 'var(--vg-f-c8bbbb)', fontSize: 12 }}>{formatMonto(totalesVisibles.gananciaPct)}% del ingreso</div>
              </div>
            </div>
          </div>

          {!productoSeleccionado && resumenVentas ? (
            <div style={desgloseStyle} aria-label="Desglose de ventas del período">
              <div style={totalesTituloStyle}>Conciliación con el estado de resultados</div>
              {[
                ['Productos antes de descuentos', resumenVentas.productos_bruto],
                ['Descuentos en productos', -Number(resumenVentas.descuentos_productos)],
                ['Ingreso neto de productos', resumenVentas.productos_neto],
                ['Servicios adicionales', resumenVentas.servicios_total],
                ['Delivery', resumenVentas.delivery_total],
                ...(Number(resumenVentas.impuestos_total) ? [['Impuestos', resumenVentas.impuestos_total]] : []),
                ...(Number(resumenVentas.propinas_total) ? [['Propinas', resumenVentas.propinas_total]] : []),
                ...(resumenVentas.ajustes_notas?.length ? [['Ajustes de notas', resumenVentas.ajustes_notas_total]] : []),
                ...(Number(resumenVentas.redondeo_total) ? [['Redondeo', resumenVentas.redondeo_total]] : []),
                ['Ventas totales', resumenVentas.ingreso_total],
              ].map(([nombre, importe]) => (
                <div key={nombre} style={desgloseFilaStyle}>
                  <span>{nombre}</span><strong>${formatMonto(importe)}</strong>
                </div>
              ))}
              <div style={subtitleStyle}>Servicios y delivery incluyen su parte del descuento y del cobro recibido.</div>
              {resumenVentas.ajustes_notas?.length ? (
                <details>
                  <summary style={{ cursor: 'pointer' }}>Ver ajustes de {resumenVentas.ajustes_notas.length} nota(s)</summary>
                  <p>Son diferencias entre el total de la nota y sus productos y cargos después de descuentos.</p>
                  {resumenVentas.ajustes_notas.map((ajuste) => (
                    <div key={ajuste.nota_entrega_id} style={desgloseFilaStyle}>
                      <span>Nota {ajuste.nota_entrega_codigo} · {formatHora(ajuste.fecha_hora)}</span>
                      <strong>${formatMonto(ajuste.monto)}</strong>
                    </div>
                  ))}
                </details>
              ) : null}
            </div>
          ) : null}

          <div className="no-print" style={{ ...searchWrapStyle, position: 'relative' }}>
            <input
              type="text"
              value={busqueda}
              onChange={(event) => handleBusquedaChange(event.target.value)}
              onFocus={() => setIsBusquedaFocused(true)}
              onBlur={() => setTimeout(() => setIsBusquedaFocused(false), 150)}
              placeholder="Buscar plato por nombre..."
              style={searchInputStyle}
              autoComplete="off"
            />
            {isBusquedaFocused && query && coincidencias.length > 0 ? (
              <div style={suggestionsPanelStyle}>
                {coincidencias.map((seccion) => (
                  <button
                    key={seccion.producto_id}
                    type="button"
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={() => handleSelectProducto(seccion)}
                    style={suggestionRowStyle}
                  >
                    <span style={{ color: 'var(--vg-text-strong)', fontWeight: 600 }}>{seccion.nombre}</span>
                    <span style={{ color: 'var(--vg-f-e8bcbc)', fontSize: 12 }}>{seccion.categoria}</span>
                  </button>
                ))}
              </div>
            ) : null}
            {productoSeleccionado ? (
              <button type="button" onClick={handleQuitarFiltro} style={quitarFiltroButtonStyle} className="no-print">
                Quitar filtro ×
              </button>
            ) : null}
          </div>

          {seccionesFiltradas.length === 0 ? (
            <div style={emptyStyle}>No hay ventas para este filtro.</div>
          ) : (
            <div style={{ display: 'grid', gap: 22 }}>
              {seccionesFiltradas.map((seccion) => (
                <div key={seccion.producto_id} style={seccionBlockStyle}>
                  <div style={seccionTituloStyle}>
                    {seccion.nombre}
                    <span style={seccionCategoriaStyle}>{seccion.categoria}</span>
                    {seccion.tiene_costo_estimado ? (
                      <span
                        style={estimadoBadgeStyle}
                        title="Alguna venta de este plato es de antes de que se empezara a guardar el costo histórico; se usó el costo actual de la receta para esa fila puntual."
                      >
                        costo estimado en alguna fila
                      </span>
                    ) : null}
                    {seccion.tiene_margen_estimado ? (
                      <span
                        style={estimadoBadgeStyle}
                        title="Alguna venta de este plato es de antes de que se guardara el margen de producción; para esa fila se usó el margen de hoy."
                      >
                        margen estimado en alguna fila
                      </span>
                    ) : null}
                  </div>
                  <div style={tableWrapStyle}>
                    <div style={tableStyle}>
                      <div style={headStyle}>Cantidad</div>
                      <div style={headStyle}>Fecha / hora</div>
                      <div style={headStyle}>Pedido</div>
                      <div style={headStyle}>Nota de entrega</div>
                      <div style={headStyle}>Ingreso neto</div>
                      <div style={headStyle} title="Costo de la receta, subreceta o ingrediente anclado, sin margen de producción">Costo</div>
                      <div style={headStyle} title="Costo + margen de producción vigente cuando se cobró la venta">Costo + margen de producción</div>
                      <div style={headStyle} title="Ingreso menos costo + margen de producción">Ganancia</div>
                      {seccion.filas.map((fila) => (
                        <div key={fila.detalle_id} style={rowFragmentStyle}>
                          <div style={{ ...cellStyle, fontWeight: 700, color: 'var(--vg-f-8fffb0)' }}>{formatCantidadFila(fila)}</div>
                          <div style={cellStyle}>{formatHora(fila.fecha_hora)}</div>
                          <div style={cellStyle}>#{fila.pedido_id}</div>
                          <div style={cellStyle}>
                            {fila.nota_entrega_codigo || '—'}
                            {fila.cobro_parcial ? (
                              <span
                                style={estimadoBadgeInlineStyle}
                                title="Nota abonada a medias: el ingreso, el costo y la cantidad cuentan solo la parte cobrada, igual que en el Estado de resultados."
                              >
                                cobrado {Math.round(Number(fila.fraccion_cobrada) * 100)}%
                              </span>
                            ) : null}
                          </div>
                          <div style={cellStyle}>
                            ${formatMonto(fila.ingreso)}
                            <BsAmount amountUsd={fila.ingreso} tasa={tasaCambio} />
                            {Number(fila.descuento) > 0 ? (
                              <small style={{ color: 'var(--vg-f-c8bbbb)' }}>
                                Antes: ${formatMonto(fila.ingreso_bruto)} · Descuento: ${formatMonto(fila.descuento)}
                              </small>
                            ) : null}
                          </div>
                          <div style={cellStyle}>
                            ${formatMonto(fila.costo)}
                            <BsAmount amountUsd={fila.costo} tasa={tasaCambio} />
                            {fila.costo_estimado ? <span style={estimadoBadgeInlineStyle}>estimado</span> : null}
                          </div>
                          <div style={cellStyle}>
                            ${formatMonto(fila.costo_con_margen)}
                            <BsAmount amountUsd={fila.costo_con_margen} tasa={tasaCambio} />
                            {fila.margen_estimado ? <span style={estimadoBadgeInlineStyle}>margen estimado</span> : null}
                          </div>
                          <div style={{ ...cellStyle, color: Number(fila.ganancia_monto) >= 0 ? 'var(--vg-f-8fffb0)' : 'var(--vg-f-ff9d9d)', fontWeight: 700 }}>
                            ${formatMonto(fila.ganancia_monto)} ({formatMonto(fila.ganancia_pct)}%)
                          </div>
                        </div>
                      ))}
                      <div style={{ ...cellStyle, ...totalCellStyle, fontWeight: 800, color: 'var(--vg-f-8fffb0)' }}>
                        {Number(seccion.total_unidades) > 0 ? `${formatMonto(seccion.total_unidades)} u.` : ''}
                        {Number(seccion.total_unidades) > 0 && Number(seccion.total_kg) > 0 ? ' + ' : ''}
                        {Number(seccion.total_kg) > 0 ? `${formatMonto(seccion.total_kg)} kg` : ''}
                      </div>
                      <div style={{ ...cellStyle, ...totalCellStyle, fontWeight: 800 }}>Total: {seccion.total_lineas} línea(s)</div>
                      <div style={{ ...cellStyle, ...totalCellStyle }} />
                      <div style={{ ...cellStyle, ...totalCellStyle }} />
                      <div style={{ ...cellStyle, ...totalCellStyle, fontWeight: 800 }}>${formatMonto(seccion.total_ingreso)}</div>
                      <div style={{ ...cellStyle, ...totalCellStyle, fontWeight: 800 }}>${formatMonto(seccion.total_costo)}</div>
                      <div style={{ ...cellStyle, ...totalCellStyle, fontWeight: 800 }}>${formatMonto(seccion.total_costo_con_margen)}</div>
                      <div style={{ ...cellStyle, ...totalCellStyle, fontWeight: 800, color: 'var(--vg-f-8fffb0)' }}>
                        ${formatMonto(seccion.total_ganancia_monto)} ({formatMonto(seccion.total_ganancia_pct)}%)
                      </div>
                    </div>
                  </div>
                </div>
              ))}
            </div>
          )}

        </section>
      ) : null}
    </section>
  );
}

const containerStyle = (isMobile) => ({ display: 'grid', gap: 16, padding: isMobile ? 6 : 10 });
const titleStyle = (isMobile) => ({ margin: 0, color: 'var(--vg-text-strong)', fontSize: isMobile ? 28 : 34 });
const subtitleStyle = { margin: '8px 0 0', color: 'var(--vg-f-d2c3c3)', maxWidth: 640, lineHeight: 1.6 };
const panelStyle = { display: 'grid', gap: 14, padding: 18, borderRadius: 20, border: '1px solid rgba(var(--vg-ink), 0.1)', background: 'linear-gradient(180deg, var(--vg-bg-card) 0%, var(--vg-s-080808-a980) 100%)' };
const sectionTitleStyle = { color: 'var(--vg-text-strong)', fontSize: 19, fontWeight: 700 };
const seccionBlockStyle = { display: 'grid', gap: 8 };
const seccionTituloStyle = { display: 'flex', alignItems: 'baseline', gap: 10, flexWrap: 'wrap', color: 'var(--vg-f-ff9d9d)', fontSize: 15, fontWeight: 800 };
const seccionCategoriaStyle = { color: 'var(--vg-f-c8bbbb)', fontSize: 11.5, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em' };
const emptyStyle = { minHeight: 80, display: 'grid', placeItems: 'center', borderRadius: 14, border: '1px dashed rgba(var(--vg-ink), 0.12)', color: 'var(--vg-f-c8bbbb)' };
const tableWrapStyle = { overflowX: 'auto' };
const tableStyle = { display: 'grid', gridTemplateColumns: 'minmax(90px,0.6fr) minmax(140px,0.9fr) minmax(80px,0.5fr) minmax(130px,0.8fr) minmax(120px,0.8fr) minmax(120px,0.9fr) minmax(150px,1fr) minmax(140px,1fr)', minWidth: 1150, border: '1px solid rgba(var(--vg-ink), 0.08)', borderRadius: 14, overflow: 'hidden' };
const headStyle = { padding: '12px 14px', background: 'rgba(var(--vg-ink), 0.06)', color: 'var(--vg-f-ffb0b0)', fontSize: 12, letterSpacing: '0.1em', textTransform: 'uppercase', fontWeight: 800 };
const cellStyle = { padding: '14px', borderTop: '1px solid rgba(var(--vg-ink), 0.08)', color: 'var(--vg-f-f2e6e6)', display: 'grid', alignContent: 'center' };
const totalCellStyle = { background: 'rgba(var(--vg-ink), 0.04)' };
const estimadoBadgeStyle = {
  padding: '2px 8px',
  borderRadius: 999,
  background: 'rgba(255, 200, 120, 0.16)',
  color: 'var(--vg-f-ffcf7d)',
  fontSize: 10.5,
  fontWeight: 800,
  textTransform: 'uppercase',
  letterSpacing: '0.04em',
};
const estimadoBadgeInlineStyle = { ...estimadoBadgeStyle, marginLeft: 6, display: 'inline-block' };
const rowFragmentStyle = { display: 'contents' };
const noticeStyle = { padding: '12px 14px', borderRadius: 12, border: '1px solid var(--vg-f-ff9191-a220)', background: 'rgba(255,98,98,0.12)', color: 'var(--vg-f-ffd8d8)' };
const backButtonStyle = { display: 'inline-flex', alignItems: 'center', gap: 6, width: 'fit-content', border: 'none', borderRadius: 999, padding: '11px 18px', background: 'linear-gradient(90deg, #1d4ed8 0%, #3b82f6 100%)', color: '#fff', fontWeight: 700, cursor: 'pointer', boxShadow: '0 8px 20px rgba(37, 99, 235, 0.35)' };
const searchInputStyle = { width: '100%', boxSizing: 'border-box', borderRadius: 12, border: '1px solid rgba(var(--vg-ink), 0.14)', background: 'var(--vg-s-161010)', padding: '10px 12px', color: 'var(--vg-text-strong)', fontSize: 14 };
const searchWrapStyle = { maxWidth: 420 };
const totalesWrapStyle = { display: 'grid', gap: 10 };
const desgloseStyle = { display: 'grid', gap: 8, padding: 14, borderRadius: 14, border: '1px solid rgba(var(--vg-ink), 0.1)', color: 'var(--vg-text-strong)', maxWidth: 650 };
const desgloseFilaStyle = { display: 'flex', justifyContent: 'space-between', gap: 16, fontSize: 14 };
const totalesTituloStyle = { color: 'var(--vg-f-ffb0b0)', fontSize: 13, fontWeight: 800, textTransform: 'uppercase', letterSpacing: '0.06em' };
const totalesGridStyle = (isMobile) => ({ display: 'grid', gridTemplateColumns: isMobile ? 'repeat(2, minmax(0, 1fr))' : 'repeat(5, minmax(0, 1fr))', gap: 10 });
const totalCardStyle = { display: 'grid', gap: 4, padding: '12px 14px', borderRadius: 14, border: '1px solid rgba(var(--vg-ink), 0.1)', background: 'rgba(var(--vg-ink), 0.04)', alignContent: 'start' };
const totalLabelStyle = { color: 'var(--vg-f-c8bbbb)', fontSize: 11.5, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em' };
const totalValueStyle = { color: 'var(--vg-text-strong)', fontSize: 22, fontWeight: 800 };
const suggestionsPanelStyle = { position: 'absolute', top: '100%', left: 0, right: 0, marginTop: 6, zIndex: 5, borderRadius: 12, border: '1px solid rgba(var(--vg-ink), 0.14)', background: 'var(--vg-s-0a0808-a980)', boxShadow: '0 12px 30px rgba(0, 0, 0, calc(0.4 * var(--vg-shadow-k)))', padding: 8, display: 'grid', gap: 4, maxHeight: 260, overflowY: 'auto' };
const suggestionRowStyle = { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, border: '1px solid rgba(var(--vg-ink), 0.08)', borderRadius: 10, padding: '8px 10px', background: 'rgba(var(--vg-ink), 0.04)', cursor: 'pointer', textAlign: 'left' };
const quitarFiltroButtonStyle = { marginTop: 8, border: '1px solid var(--vg-f-ff9d9d-a350)', borderRadius: 999, padding: '6px 12px', background: 'rgba(145,33,33,0.2)', color: 'var(--vg-f-ff9d9d)', fontWeight: 700, fontSize: 12, cursor: 'pointer' };

export default AnalystMargenGananciaDetalladoPage;

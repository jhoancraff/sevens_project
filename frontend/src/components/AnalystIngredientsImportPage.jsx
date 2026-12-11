import { useMemo, useRef, useState } from 'react';
import ConfirmModal from './ConfirmModal';
import SelectorAdelantoCompra, { evaluarAdelanto, montoAdelanto, nuevaSeleccionAdelanto } from './SelectorAdelantoCompra';
import Toast from './Toast';
import useToast from '../hooks/useToast';
import useConfirmacionesFecha from '../hooks/useConfirmacionesFecha';
import { hoyIso } from '../utils/fechas';
import { calcularCostoNuevo, calcularPrecioCompra, formatearCosto } from '../utils/precioCompra';

const ACCION_LABELS = {
  nuevo: { label: 'Nuevo', color: 'var(--vg-f-8ff0b8)', background: 'rgba(80, 200, 130, 0.18)' },
  actualizar: { label: 'Actualizar', color: 'var(--vg-f-ffcf8a)', background: 'rgba(255, 176, 59, 0.18)' },
  sin_cambios: { label: 'Sin cambios', color: 'var(--vg-f-c8bbbb)', background: 'rgba(var(--vg-ink), 0.08)' },
  ignorado: { label: 'Ignorado', color: 'var(--vg-f-c8bbbb)', background: 'rgba(var(--vg-ink), 0.06)' },
  error: { label: 'Error', color: 'var(--vg-f-ffb0b0)', background: 'rgba(220, 38, 38, 0.2)' },
};

const SELECTABLE_ACCIONES = new Set(['nuevo', 'actualizar']);

// fecha_factura: el dia en que de verdad se hizo la compra (hoy por defecto; se puede cambiar si se cargo con atraso).
const nuevoLote = () => ({ proveedor_nombre: '', numero_factura_proveedor: '', fecha_factura: hoyIso(), adelanto: nuevaSeleccionAdelanto() });

function toNumeroOrNull(value) {
  if (value === '' || value === null || value === undefined) {
    return null;
  }
  const numero = Number(String(value).replace(',', '.'));
  return Number.isFinite(numero) ? numero : null;
}

// Solo para mostrarlo en pantalla con separador de miles (1000 -> "1,000",
// 1000.5 -> "1,000.5") — el valor que se guarda y se manda al backend
// (montoFactura) nunca lleva comas, es el número tal cual lo escribió el
// analista, sin ningún formato.
function formatearConMiles(valorCrudo) {
  if (!valorCrudo) {
    return '';
  }
  const [entero, decimal] = valorCrudo.split('.');
  const enteroConComas = entero.replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  return decimal !== undefined ? `${enteroConComas}.${decimal}` : enteroConComas;
}

function AnalystIngredientsImportPage({ isMobile, onBack }) {
  const fileInputRef = useRef(null);
  const [file, setFile] = useState(null);
  const [rows, setRows] = useState(null);
  // % de variacion del costo (de la configuracion de costeo) a partir del cual se marca la alerta de precio.
  const [umbralAlerta, setUmbralAlerta] = useState('');
  const [lote, setLote] = useState(nuevoLote);
  const [previewing, setPreviewing] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const { toast, showSuccess, showError, hideToast } = useToast();
  // Aviso aparte (arriba a la izquierda) solo para "falta el monto de la
  // factura" — para que no se confunda con los demás avisos (arriba a la
  // derecha) y quede claro que hay que volver a ese campo especificamente.
  const { toast: montoToast, showError: showMontoError, hideToast: hideMontoToast } = useToast();
  const [confirmModalOpen, setConfirmModalOpen] = useState(false);
  const [summary, setSummary] = useState(null);
  // El total a pagar por esta factura ya NO lo calcula el sistema sumando lo
  // que costó cada línea (ver el docstring de _importar_ingredientes en el
  // backend) — el analista escribe a mano exactamente lo que dice la factura
  // física del proveedor, en dólares o en bolívares. Si la escribe en
  // bolívares, ESE monto exacto es lo que queda como deuda con el proveedor
  // (cuenta por pagar), sin recalcularlo con ninguna tasa después, así que
  // pagarla con ese mismo monto en bolívares no deja ningún residuo.
  const [montoFacturaMoneda, setMontoFacturaMoneda] = useState('USD');
  const [montoFactura, setMontoFactura] = useState('');

  const filasConAlerta = useMemo(
    () => (rows || []).filter((row) => row.selected && calcularCostoNuevo(row, umbralAlerta).alerta).length,
    [rows, umbralAlerta],
  );

  const counts = useMemo(() => {
    if (!rows) {
      return null;
    }
    return rows.reduce((acc, row) => {
      acc[row.accion] = (acc[row.accion] || 0) + 1;
      return acc;
    }, {});
  }, [rows]);

  const selectedCount = useMemo(
    () => (rows || []).filter((row) => row.selected).length,
    [rows],
  );

  const montoFacturaTrim = montoFactura.trim();
  const montoFacturaNum = toNumeroOrNull(montoFacturaTrim);
  const montoFacturaValido = montoFacturaTrim !== '' && montoFacturaNum !== null && montoFacturaNum >= 0;

  const handleMontoFacturaChange = (event) => {
    // Le quita las comas de miles que el propio formateo visual pudo haber
    // dejado (o que el analista tecleó) antes de guardar — lo que se guarda
    // en el estado (y se manda al backend) es siempre el número "limpio".
    const sinComas = event.target.value.replace(/,/g, '');
    if (sinComas === '' || /^\d*\.?\d*$/.test(sinComas)) {
      setMontoFactura(sinComas);
    }
  };

  const handleFileChange = (event) => {
    const selected = event.target.files && event.target.files[0] ? event.target.files[0] : null;
    setFile(selected);
    setRows(null);
    setSummary(null);
    setMontoFactura('');
    setMontoFacturaMoneda('USD');
    setLote((c) => ({ ...c, adelanto: nuevaSeleccionAdelanto() }));
  };

  const handlePreview = async () => {
    if (!file) {
      showError('Selecciona primero un archivo .xlsx.');
      return;
    }

    setPreviewing(true);
    try {
      const formData = new FormData();
      formData.append('action', 'preview');
      formData.append('archivo', file);

      const response = await fetch('/api/admin/catalogo/importar/', {
        method: 'POST',
        credentials: 'include',
        body: formData,
      });
      const data = await response.json();
      if (!response.ok || !data.ok) {
        throw new Error(data.message || 'No se pudo leer el archivo.');
      }

      setUmbralAlerta(data.umbral_alerta_pct || '');
      setRows((data.filas || []).map((row) => ({
        ...row,
        precio_total: row.precio_total || '',
        contenido_envase: row.contenido_envase || '',
        peso_real: row.peso_real || '',
        selected: SELECTABLE_ACCIONES.has(row.accion),
      })));
      setSummary(null);
    } catch (error) {
      showError(error.message || 'No se pudo leer el archivo.');
    } finally {
      setPreviewing(false);
    }
  };

  const updateRow = (fila, changes) => {
    setRows((current) => current.map((row) => (row.fila === fila ? { ...row, ...changes } : row)));
  };

  const { confirmarFecha, modales } = useConfirmacionesFecha();

  const aplicacion = evaluarAdelanto(lote.adelanto, lote.proveedor_nombre, montoFacturaMoneda, montoFacturaTrim);

  const handleConfirmClick = async () => {
    const items = (rows || []).filter((row) => row.selected);
    if (items.length === 0) {
      showError('Marca al menos una fila para importar.');
      return;
    }

    if (!montoFacturaValido) {
      hideToast();
      showMontoError('Debes agregar un monto para la factura (usa 0 si es una cortesía sin costo).');
      return;
    }

    if (aplicacion.error) {
      showError(aplicacion.error);
      return;
    }

    if (!lote.fecha_factura) {
      showError('Elige la fecha de la compra.');
      return;
    }
    // Si la fecha no es hoy (ej. se les olvido cargar una compra de ayer) se pide confirmar que fue ese dia.
    if (!(await confirmarFecha(lote.fecha_factura, 'compra'))) {
      return;
    }

    setConfirmModalOpen(true);
  };

  const handleConfirmSubmit = async () => {
    const items = (rows || [])
      .filter((row) => row.selected)
      .map((row) => ({
        nombre: row.nombre, unidad: row.unidad, cantidad: row.cantidad, precio_total: row.precio_total,
        contenido_envase: row.contenido_envase, peso_real: row.peso_real,
      }));

    setConfirming(true);
    try {
      const response = await fetch('/api/admin/catalogo/importar/', {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          action: 'confirm',
          items,
          proveedor_nombre: lote.proveedor_nombre,
          numero_factura_proveedor: lote.numero_factura_proveedor,
          fecha_factura: lote.fecha_factura,
          ...aplicacion.payload,
          ...(montoFacturaMoneda === 'VES' ? { factura_total_bs: montoFacturaTrim } : { factura_total_usd: montoFacturaTrim }),
        }),
      });
      const data = await response.json();
      if (!response.ok || !data.ok) {
        throw new Error(data.message || 'No se pudo completar la importación.');
      }

      setConfirmModalOpen(false);
      setSummary(data);
      showSuccess('Importación completada.');
    } catch (error) {
      showError(error.message || 'No se pudo completar la importación.');
    } finally {
      setConfirming(false);
    }
  };

  const handleReset = () => {
    setFile(null);
    setRows(null);
    setSummary(null);
    setMontoFactura('');
    setMontoFacturaMoneda('USD');
    setLote(nuevoLote());
    if (fileInputRef.current) {
      fileInputRef.current.value = '';
    }
  };

  return (
    <section style={containerStyle(isMobile)}>
      <button type="button" onClick={onBack} style={backButtonStyle}>
        ← Volver al reporte
      </button>

      <div>
        <h2 style={titleStyle(isMobile)}>Importar ingredientes desde Excel</h2>
      </div>

      <Toast toast={toast} onClose={hideToast} />
      {modales}
      <Toast toast={montoToast} onClose={hideMontoToast} position="top-left" />

      <section style={panelStyle}>
        <div style={sectionTitleStyle}>Datos del lote (de dónde viene esta carga)</div>
        <div style={loteFormStyle(isMobile)}>
          <input
            value={lote.proveedor_nombre}
            onChange={(event) => setLote((current) => ({ ...current, proveedor_nombre: event.target.value, adelanto: { ...current.adelanto, registro: null, tasa: '' } }))}
            style={editInputStyle}
            placeholder="Proveedor"
          />
          <input
            value={lote.numero_factura_proveedor}
            onChange={(event) => setLote((current) => ({ ...current, numero_factura_proveedor: event.target.value }))}
            style={editInputStyle}
            placeholder="Número de factura del proveedor"
          />
          <input
            type="date"
            value={lote.fecha_factura}
            max={hoyIso()}
            onChange={(event) => setLote((current) => ({ ...current, fecha_factura: event.target.value }))}
            style={editInputStyle}
            title="Fecha de la compra"
            aria-label="Fecha de la compra"
            required
          />
        </div>

        <div style={uploadRowStyle(isMobile)}>
          <a href="/plantilla_ingredientes.xlsx" download style={templateLinkStyle}>
            ⬇ Descargar plantilla (.xlsx)
          </a>
          <input
            ref={fileInputRef}
            type="file"
            accept=".xlsx"
            onChange={handleFileChange}
            style={fileInputStyle}
          />
          <button type="button" onClick={handlePreview} style={primaryButtonStyle} disabled={!file || previewing}>
            {previewing ? 'Leyendo archivo...' : 'Previsualizar'}
          </button>
          {rows ? (
            <button type="button" onClick={handleReset} style={secondaryButtonStyle}>
              Subir otro archivo
            </button>
          ) : null}
        </div>
      </section>

      {rows && rows.length > 0 ? (
        <section style={panelStyle}>
          <div style={summaryRowStyle}>
            <div style={sectionTitleStyle}>Revisión antes de importar</div>
            <div style={countsRowStyle}>
              {Object.entries(counts || {}).map(([accion, count]) => (
                <span key={accion} style={countBadgeStyle(ACCION_LABELS[accion])}>
                  {count} {ACCION_LABELS[accion]?.label || accion}
                </span>
              ))}
              {filasConAlerta > 0 ? (
                <span
                  style={countBadgeStyle({ color: 'var(--vg-f-ffd9a0)', background: 'rgba(255, 176, 59, 0.18)' })}
                  title={`Filas seleccionadas cuyo costo cambia ${Number(umbralAlerta)}% o más`}
                >
                  ⚠ {filasConAlerta} con variación de costo ≥ {Number(umbralAlerta)}%
                </span>
              ) : null}
            </div>
          </div>

          <div style={tableWrapStyle}>
            <div style={tableStyle}>
              <div style={headStyle}></div>
              <div style={headStyle}>Ingrediente</div>
              <div style={headStyle}>Unidad</div>
              <div style={headStyle}>Cantidad</div>
              <div style={headStyle}>Precio total pagado</div>
              <div style={headStyle}>Peso neto</div>
              <div style={headStyle}>Peso real</div>
              <div style={headStyle} title="Precio de un envase: precio total × peso neto ÷ cantidad (para ingredientes por unidad: precio total ÷ cantidad)">Precio compra (calculado)</div>
              <div style={headStyle} title="Costo por g, ml o unidad que quedaría en reportes y recetas, comparado con el de hoy">Costo unitario nuevo</div>
              <div style={headStyle}>Estado</div>
              <div style={headStyle}>Detalle</div>

              {rows.map((row) => {
                const badge = ACCION_LABELS[row.accion] || ACCION_LABELS.error;
                const canSelect = SELECTABLE_ACCIONES.has(row.accion);
                const precioCompra = calcularPrecioCompra(row);
                const costo = calcularCostoNuevo(row, umbralAlerta);
                return (
                  <>
                    <div key={`sel-${row.fila}`} style={cellStyle}>
                      <input
                        type="checkbox"
                        checked={row.selected}
                        disabled={!canSelect}
                        onChange={(event) => updateRow(row.fila, { selected: event.target.checked })}
                      />
                    </div>
                    <div key={`name-${row.fila}`} style={cellPrimaryStyle}>
                      <div style={{ fontWeight: 700 }}>{row.nombre}</div>
                      <div style={{ fontSize: 11, color: 'var(--vg-f-a89999)' }}>Fila {row.fila}</div>
                    </div>
                    <div key={`unit-${row.fila}`} style={cellStyle}>
                      <input
                        value={row.unidad || ''}
                        onChange={(event) => updateRow(row.fila, { unidad: event.target.value })}
                        style={editInputStyle}
                        placeholder="g, ml, unidad"
                      />
                    </div>
                    <div key={`qty-${row.fila}`} style={cellStyle}>
                      <input
                        value={row.cantidad || ''}
                        onChange={(event) => {
                          const cantidad = event.target.value;
                          const cantidadNum = Number(cantidad.replace(',', '.'));
                          const stockActualNum = row.ingrediente_id ? Number(row.stock_actual) : null;
                          const stockNuevo = stockActualNum !== null && Number.isFinite(cantidadNum) && cantidad.trim() !== ''
                            ? String(stockActualNum + cantidadNum)
                            : '';
                          updateRow(row.fila, { cantidad, stock_nuevo: stockNuevo });
                        }}
                        style={editInputStyle}
                      />
                    </div>
                    <div key={`precio-${row.fila}`} style={cellStyle}>
                      <input
                        value={row.precio_total || ''}
                        onChange={(event) => updateRow(row.fila, { precio_total: event.target.value })}
                        style={editInputStyle}
                        placeholder="Opcional"
                      />
                    </div>
                    <div key={`envase-${row.fila}`} style={cellStyle}>
                      <input
                        value={row.contenido_envase || ''}
                        onChange={(event) => updateRow(row.fila, { contenido_envase: event.target.value })}
                        style={editInputStyle}
                        placeholder="Opcional"
                      />
                    </div>
                    <div key={`peso-real-${row.fila}`} style={cellStyle}>
                      <input
                        value={row.peso_real || ''}
                        onChange={(event) => updateRow(row.fila, { peso_real: event.target.value })}
                        style={editInputStyle}
                        placeholder="Opcional"
                      />
                    </div>
                    <div key={`precio-compra-${row.fila}`} style={cellStyle}>
                      <span
                        style={{ fontWeight: 700, color: precioCompra ? 'var(--vg-f-8fffb0)' : 'var(--vg-f-a89999)' }}
                        title="Se calcula con el precio total, el peso neto y la cantidad"
                      >
                        {precioCompra || '—'}
                      </span>
                    </div>
                    <div key={`costo-${row.fila}`} style={cellStyle}>
                      {costo.costoNuevo === null ? (
                        <span style={{ color: 'var(--vg-f-a89999)' }}>—</span>
                      ) : (
                        <div style={{ display: 'grid', gap: 2 }}>
                          <span style={{ fontWeight: 700 }}>${formatearCosto(costo.costoNuevo)}</span>
                          {costo.costoActual === null || costo.variacion === null ? (
                            <span style={{ fontSize: 11, color: 'var(--vg-f-a89999)' }}>
                              {row.ingrediente_id ? 'sin costo anterior' : 'ingrediente nuevo'}
                            </span>
                          ) : (
                            <>
                              <span style={{ fontSize: 11, color: 'var(--vg-f-a89999)' }}>antes ${formatearCosto(costo.costoActual)}</span>
                              <span
                                style={costo.alerta ? variacionAlertaStyle : variacionNormalStyle(costo.variacion)}
                                title={costo.alerta
                                  ? `El costo cambia ${costo.variacion}%: supera el ${Number(umbralAlerta)}% configurado en el costeo y quedaría como alerta de precio`
                                  : `El costo cambia ${costo.variacion}% (el umbral de alerta es ${Number(umbralAlerta)}%)`}
                              >
                                {costo.variacion > 0 ? '▲' : costo.variacion < 0 ? '▼' : ''} {costo.variacion > 0 ? '+' : ''}{costo.variacion}%
                                {costo.alerta ? ` · supera ${Number(umbralAlerta)}%` : ''}
                              </span>
                            </>
                          )}
                        </div>
                      )}
                    </div>
                    <div key={`state-${row.fila}`} style={cellStyle}>
                      <span style={countBadgeStyle(badge)}>{badge.label}</span>
                    </div>
                    <div key={`detail-${row.fila}`} style={{ ...cellStyle, fontSize: 12, color: 'var(--vg-f-c8bbbb)' }}>
                      {row.ingrediente_id ? <div>Stock actual: {row.stock_actual} {row.unidad_actual}</div> : null}
                      {row.stock_nuevo ? <div style={{ color: 'var(--vg-f-8fffb0)', fontWeight: 700 }}>Nuevo stock: {row.stock_nuevo} {row.unidad_actual}</div> : null}
                      {row.precio_compra_actual ? (
                        <div>Ya tiene: envase {row.contenido_envase_actual}, real {row.peso_real_actual}, precio {row.precio_compra_actual}</div>
                      ) : null}
                      {row.mensaje ? <div>{row.mensaje}</div> : null}
                    </div>
                  </>
                );
              })}
            </div>
          </div>

          <div style={totalEstimadoBoxStyle}>
            <div style={{ color: 'var(--vg-f-c8bbbb)', fontSize: 12.5, textTransform: 'uppercase', letterSpacing: '0.05em', fontWeight: 800 }}>
              Total de la factura
            </div>

            <div style={compararBsRowStyle(isMobile)}>
              <div style={monedaToggleStyle}>
                <button
                  type="button"
                  onClick={() => setMontoFacturaMoneda('USD')}
                  style={monedaToggleButtonStyle(montoFacturaMoneda === 'USD')}
                >
                  Dólares ($)
                </button>
                <button
                  type="button"
                  onClick={() => setMontoFacturaMoneda('VES')}
                  style={monedaToggleButtonStyle(montoFacturaMoneda === 'VES')}
                >
                  Bolívares (Bs)
                </button>
              </div>
              <input
                type="text"
                inputMode="decimal"
                value={formatearConMiles(montoFactura)}
                onChange={handleMontoFacturaChange}
                style={{ ...editInputStyle, maxWidth: 220 }}
                placeholder={montoFacturaMoneda === 'VES' ? 'Total de la factura en Bs' : 'Total de la factura en $'}
                required
              />
            </div>
          </div>

          <SelectorAdelantoCompra seleccion={lote.adelanto} proveedor={lote.proveedor_nombre}
            moneda={montoFacturaMoneda} total={montoFacturaTrim} inputStyle={editInputStyle}
            onChange={(adelanto) => setLote((c) => ({ ...c, adelanto }))} />

          <div style={confirmRowStyle(isMobile)}>
            <div style={{ color: 'var(--vg-f-c8bbbb)', fontSize: 13 }}>{selectedCount} fila(s) seleccionada(s) para importar</div>
            <button
              type="button"
              onClick={handleConfirmClick}
              style={primaryButtonStyle}
              disabled={confirming || selectedCount === 0}
            >
              {confirming ? 'Importando...' : 'Confirmar importación'}
            </button>
          </div>
        </section>
      ) : null}

      <ConfirmModal
        open={confirmModalOpen}
        title="Confirmar importación"
        message={'Factura por ' + montoAdelanto(montoFacturaNum, montoFacturaMoneda)
          + '. Saldo pendiente ' + (aplicacion.saldo || montoAdelanto(montoFacturaNum, montoFacturaMoneda)) + '. ¿Confirmas la importación?'}
        confirmLabel="Sí, confirmar importación"
        cancelLabel="Revisar de nuevo"
        onConfirm={handleConfirmSubmit}
        onCancel={() => setConfirmModalOpen(false)}
        busy={confirming}
      />

      {summary ? (
        <section style={panelStyle}>
          <div style={sectionTitleStyle}>Resultado de la importación</div>
          <div style={countsRowStyle}>
            <span style={countBadgeStyle(ACCION_LABELS.nuevo)}>{summary.creados} creados</span>
            <span style={countBadgeStyle(ACCION_LABELS.actualizar)}>{summary.actualizados} actualizados</span>
            <span style={countBadgeStyle(ACCION_LABELS.ignorado)}>{summary.ignorados} ignorados</span>
            {summary.errores && summary.errores.length > 0 ? (
              <span style={countBadgeStyle(ACCION_LABELS.error)}>{summary.errores.length} con error</span>
            ) : null}
          </div>
          {summary.compra_total ? (
            <div style={{ color: 'var(--vg-f-ffcf7d)', fontWeight: 800, fontSize: 16 }}>
              {summary.compra?.adelanto && 'Adelanto #' + summary.compra.adelanto.id + ' aplicado · '}
              {'Saldo pendiente '}
              {summary.compra?.moneda_origen === 'VES' ? montoAdelanto(summary.compra.saldo_pendiente_bs, 'VES')
                : montoAdelanto(summary.compra?.saldo_pendiente ?? summary.compra_total, 'USD')}
            </div>
          ) : null}
          {summary.errores && summary.errores.length > 0 ? (
            <div style={{ display: 'grid', gap: 4 }}>
              {summary.errores.map((error, index) => (
                <div key={index} style={{ color: 'var(--vg-f-ffb0b0)', fontSize: 13 }}>{error}</div>
              ))}
            </div>
          ) : null}
        </section>
      ) : null}
    </section>
  );
}

const containerStyle = (isMobile) => ({ display: 'grid', gap: 16, padding: isMobile ? 6 : 10 });
const backButtonStyle = { display: 'inline-flex', alignItems: 'center', gap: 6, width: 'fit-content', border: 'none', borderRadius: 999, padding: '11px 18px', background: 'linear-gradient(90deg, #1d4ed8 0%, #3b82f6 100%)', color: '#fff', fontWeight: 700, cursor: 'pointer', boxShadow: '0 8px 20px rgba(37, 99, 235, 0.35)' };
const titleStyle = (isMobile) => ({ margin: 0, color: 'var(--vg-text-strong)', fontSize: isMobile ? 28 : 34 });
const subtitleStyle = { margin: '8px 0 0', color: 'var(--vg-f-d2c3c3)', lineHeight: 1.6, maxWidth: 760 };
const panelStyle = { display: 'grid', gap: 14, padding: 18, borderRadius: 20, border: '1px solid rgba(var(--vg-ink), 0.1)', background: 'linear-gradient(180deg, var(--vg-bg-card) 0%, var(--vg-s-080808-a980) 100%)' };
const sectionTitleStyle = { color: 'var(--vg-text-strong)', fontSize: 17, fontWeight: 700 };

const uploadRowStyle = (isMobile) => ({ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 10, flexDirection: isMobile ? 'column' : 'row' });
const templateLinkStyle = { color: 'var(--vg-f-bfe0ff)', fontWeight: 700, textDecoration: 'none', border: '1px solid var(--vg-f-7dc8ff-a400)', borderRadius: 999, padding: '9px 14px', background: 'rgba(90, 170, 255, 0.08)' };
const fileInputStyle = { color: 'var(--vg-text-strong)', flex: 1, minWidth: 200 };
const hintStyle = { margin: 0, color: 'var(--vg-f-a89999)', fontSize: 12.5 };

const summaryRowStyle = { display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: 10 };
const countsRowStyle = { display: 'flex', flexWrap: 'wrap', gap: 8 };
const countBadgeStyle = (badge) => ({
  display: 'inline-flex', alignItems: 'center', padding: '3px 10px', borderRadius: 999,
  fontSize: 11.5, fontWeight: 800, letterSpacing: '0.02em', textTransform: 'uppercase',
  color: badge ? badge.color : 'var(--vg-text-strong)', background: badge ? badge.background : 'rgba(var(--vg-ink), 0.08)',
});

const loteFormStyle = (isMobile) => ({ display: 'grid', gridTemplateColumns: isMobile ? '1fr' : '1.4fr 1.4fr 1fr', gap: 10 });

const tableWrapStyle = { overflowX: 'auto' };
const tableStyle = { display: 'grid', gridTemplateColumns: '34px minmax(160px, 1.4fr) 100px 90px 100px 100px 100px 110px 150px 110px minmax(160px, 1.4fr)', gap: '10px 12px', alignItems: 'center', minWidth: 1480 };
const variacionAlertaStyle = { fontSize: 11, fontWeight: 800, color: '#ffb3b3', background: 'rgba(255, 92, 92, 0.18)', borderRadius: 8, padding: '2px 6px', width: 'fit-content' };
const variacionNormalStyle = (variacion) => ({ fontSize: 11, fontWeight: 700, color: variacion > 0 ? 'var(--vg-f-ffd9a0)' : 'var(--vg-f-8fffb0)' });
const headStyle = { color: 'var(--vg-f-f0b4b4)', fontSize: 11.5, fontWeight: 800, textTransform: 'uppercase', letterSpacing: '0.05em', padding: '4px 2px', borderBottom: '1px solid rgba(var(--vg-ink), 0.1)' };
const cellStyle = { color: 'var(--vg-text-strong)', fontSize: 13, padding: '6px 2px', borderBottom: '1px solid rgba(var(--vg-ink), 0.06)' };
const cellPrimaryStyle = { ...cellStyle };
const editInputStyle = { width: '100%', boxSizing: 'border-box', borderRadius: 8, border: '1px solid rgba(var(--vg-ink), 0.14)', background: 'var(--vg-s-161010)', padding: '6px 8px', color: 'var(--vg-text-strong)', fontSize: 13 };

const confirmRowStyle = (isMobile) => ({ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10, flexDirection: isMobile ? 'column' : 'row' });
const totalEstimadoBoxStyle = { display: 'grid', gap: 8, padding: '14px 16px', borderRadius: 14, border: '1px solid var(--vg-f-ffb03b-a350)', background: 'rgba(255, 176, 59, 0.08)' };
const compararBsRowStyle = (isMobile) => ({ display: 'flex', flexWrap: 'wrap', gap: 12, marginTop: 4, alignItems: isMobile ? 'stretch' : 'center', flexDirection: isMobile ? 'column' : 'row' });
const monedaToggleStyle = { display: 'flex', gap: 6 };
const monedaToggleButtonStyle = (activo) => ({
  border: activo ? 'none' : '1px solid rgba(255,255,255,0.14)', borderRadius: 8, padding: '9px 12px',
  fontSize: 12.5, fontWeight: 800, cursor: 'pointer',
  background: activo ? 'linear-gradient(90deg, #1f7a3f 0%, #34d399 100%)' : 'rgba(255,255,255,0.04)',
  color: activo ? '#04140a' : '#d2c4c4',
});

const primaryButtonStyle = { border: 'none', borderRadius: 999, padding: '10px 16px', background: 'linear-gradient(90deg, #bf1f1f 0%, var(--vg-accent-primary) 100%)', color: '#fff', fontWeight: 700, cursor: 'pointer' };
const secondaryButtonStyle = { border: '1px solid rgba(var(--vg-ink), 0.14)', borderRadius: 999, padding: '10px 16px', background: 'rgba(var(--vg-ink), 0.04)', color: 'var(--vg-text-strong)', fontWeight: 700, cursor: 'pointer' };

export default AnalystIngredientsImportPage;

import { useEffect, useMemo, useState } from 'react';
import ConfirmModal from './ConfirmModal';
import SelectorAdelantoCompra, { evaluarAdelanto, montoAdelanto, nuevaSeleccionAdelanto } from './SelectorAdelantoCompra';
import Toast from './Toast';
import UnsavedChangesModal from './UnsavedChangesModal';
import useToast from '../hooks/useToast';
import useUnsavedChangesGuard from '../hooks/useUnsavedChangesGuard';
import useConfirmacionesFecha from '../hooks/useConfirmacionesFecha';
import { formatearFecha, hoyIso } from '../utils/fechas';
import { guardarSugeridos, leerSugeridos, limpiarSugeridos } from '../utils/comprasSugeridas';

const emptyItemForm = { nombre: '', unidad: 'g', cantidad: '', precio_total: '' };
// fecha_factura: el dia en que de verdad se hizo la compra (hoy por defecto; se puede cambiar si se cargo con atraso).
const nuevoLote = () => ({ proveedor_nombre: '', numero_factura_proveedor: '', total_a_pagar: '', fecha_factura: hoyIso(), adelanto: nuevaSeleccionAdelanto() });

function toNumeroOrNull(value) {
  if (value === '' || value === null || value === undefined) {
    return null;
  }
  const numero = Number(String(value).replace(',', '.'));
  return Number.isFinite(numero) ? numero : null;
}

function AnalystComprasBorradorPage({ isMobile, onBack }) {
  const [inventory, setInventory] = useState([]);
  const [borrador, setBorrador] = useState({ id: null, detalles: [], total: '0' });
  const [loading, setLoading] = useState(true);
  const [itemForm, setItemForm] = useState(emptyItemForm);
  const [monedaItem, setMonedaItem] = useState('USD');
  const [isNameFocused, setIsNameFocused] = useState(false);
  const [addingItem, setAddingItem] = useState(false);
  const [lote, setLote] = useState(nuevoLote);
  const [monedaTotal, setMonedaTotal] = useState('USD');
  const [confirming, setConfirming] = useState(false);
  const [discarding, setDiscarding] = useState(false);
  const [editingId, setEditingId] = useState(null);
  const [editValue, setEditValue] = useState('');
  const [savingEdit, setSavingEdit] = useState(false);
  const { toast, showSuccess, showError, hideToast } = useToast();
  // Aviso aparte (arriba a la izquierda) solo para "falta el total a pagar" —
  // para que no se confunda con los demás avisos (arriba a la derecha).
  const { toast: montoToast, showError: showMontoError, hideToast: hideMontoToast } = useToast();
  const [confirmModalOpen, setConfirmModalOpen] = useState(false);
  const { confirmarFecha, modales } = useConfirmacionesFecha();
  const [summary, setSummary] = useState(null);
  // Ingredientes por reponer que mando la pantalla de Stock minimo: atajos para llenar la linea (ver comprasSugeridas.js).
  const [sugeridos, setSugeridos] = useState(() => leerSugeridos());
  // El borrador en sí ya queda guardado en el servidor apenas se agrega cada
  // ingrediente (ver el docstring de arriba) — lo único que se perdería si el
  // usuario sale sin darse cuenta es lo que esté a medio escribir: una fila
  // de ingrediente sin confirmar (itemForm) o los datos del proveedor/factura
  // antes de confirmar la carga completa (lote).
  const { guard, isConfirmOpen, confirmLeave, cancelLeave, markClean } = useUnsavedChangesGuard({ itemForm, lote });

  useEffect(() => {
    const loadAll = async () => {
      setLoading(true);
      try {
        const [catalogoRes, borradorRes] = await Promise.all([
          fetch('/api/admin/catalogo/', { credentials: 'include', cache: 'no-store' }),
          fetch('/api/admin/compras/borrador/', { credentials: 'include', cache: 'no-store' }),
        ]);
        const catalogoData = await catalogoRes.json();
        const borradorData = await borradorRes.json();
        if (catalogoRes.ok && catalogoData.ok) {
          setInventory(Array.isArray(catalogoData.inventory) ? catalogoData.inventory : []);
        }
        if (borradorRes.ok && borradorData.ok) {
          setBorrador(borradorData.borrador);
        } else {
          showError(borradorData.message || 'No se pudo cargar el borrador.');
        }
      } catch (error) {
        showError('No se pudo cargar la informacion inicial.');
      } finally {
        setLoading(false);
      }
    };
    loadAll();
  }, []);

  const nameQuery = itemForm.nombre.trim().toLowerCase();

  const nameMatches = useMemo(() => {
    if (!nameQuery) return [];
    return inventory.filter((item) => (item.nombre || '').toLowerCase().includes(nameQuery)).slice(0, 6);
  }, [inventory, nameQuery]);

  const exactMatch = useMemo(
    () => inventory.find((item) => (item.nombre || '').toLowerCase() === nameQuery) || null,
    [inventory, nameQuery],
  );

  // Los que todavia no estan en la compra: al agregar uno, deja de aparecer en la lista.
  const pendientesDeReponer = useMemo(() => {
    const enLaCompra = new Set((borrador.detalles || []).map((detalle) => detalle.ingrediente_id));
    return sugeridos.filter((item) => !enLaCompra.has(item.id));
  }, [sugeridos, borrador.detalles]);

  const usarSugerido = (item) => {
    setItemForm((current) => ({
      ...current,
      nombre: item.nombre,
      cantidad: Number(item.faltante) > 0 ? item.faltante : '',
    }));
  };

  const quitarListaSugerida = () => {
    limpiarSugeridos();
    setSugeridos([]);
  };

  const handleSelectExisting = (item) => {
    setItemForm((current) => ({ ...current, nombre: item.nombre }));
    setIsNameFocused(false);
  };

  const handleAddItem = async (event) => {
    event.preventDefault();
    if (!itemForm.nombre.trim()) {
      showError('Escribe el nombre del ingrediente.');
      return;
    }

    setAddingItem(true);
    try {
      const precioField = monedaItem === 'VES'
        ? { precio_total_bs: itemForm.precio_total }
        : { precio_total: itemForm.precio_total };
      const body = exactMatch
        ? { ingrediente_id: exactMatch.id, cantidad: itemForm.cantidad, ...precioField }
        : { nombre: itemForm.nombre, unidad: itemForm.unidad, cantidad: itemForm.cantidad, ...precioField };

      const response = await fetch('/api/admin/compras/borrador/agregar/', {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const data = await response.json();
      if (!response.ok || !data.ok) {
        throw new Error(data.message || 'No se pudo agregar el ingrediente al borrador.');
      }
      setBorrador(data.borrador);
      const nombreAgregado = itemForm.nombre.trim().toLowerCase();
      setSugeridos((actuales) => {
        const restantes = actuales.filter((item) => item.nombre.trim().toLowerCase() !== nombreAgregado);
        guardarSugeridos(restantes);
        return restantes;
      });
      setItemForm(emptyItemForm);
      markClean({ itemForm: emptyItemForm, lote });
      if (!exactMatch) {
        setInventory((current) => [...current, { id: undefined, nombre: itemForm.nombre }]);
      }
    } catch (error) {
      showError(error.message || 'No se pudo agregar el ingrediente al borrador.');
    } finally {
      setAddingItem(false);
    }
  };

  const handleRemoveItem = async (detalleId) => {
    try {
      const response = await fetch('/api/admin/compras/borrador/quitar/', {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ detalle_id: detalleId }),
      });
      const data = await response.json();
      if (!response.ok || !data.ok) {
        throw new Error(data.message || 'No se pudo quitar esa fila.');
      }
      setBorrador(data.borrador);
    } catch (error) {
      showError(error.message || 'No se pudo quitar esa fila.');
    }
  };

  const handleStartEdit = (detalle) => {
    setEditingId(detalle.id);
    setEditValue(detalle.precio_total_bs || '');
  };

  const handleCancelEdit = () => {
    setEditingId(null);
    setEditValue('');
  };

  const handleSaveEdit = async (detalleId) => {
    setSavingEdit(true);
    try {
      const response = await fetch('/api/admin/compras/borrador/editar/', {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ detalle_id: detalleId, precio_total_bs: editValue }),
      });
      const data = await response.json();
      if (!response.ok || !data.ok) {
        throw new Error(data.message || 'No se pudo actualizar el monto en bolivares.');
      }
      setBorrador(data.borrador);
      setEditingId(null);
      setEditValue('');
    } catch (error) {
      showError(error.message || 'No se pudo actualizar el monto en bolivares.');
    } finally {
      setSavingEdit(false);
    }
  };

  const handleDiscard = async () => {
    if (!window.confirm('Deseas descartar todo el borrador? Se perderan los ingredientes agregados.')) {
      return;
    }
    setDiscarding(true);
    try {
      const response = await fetch('/api/admin/compras/borrador/descartar/', {
        method: 'POST',
        credentials: 'include',
      });
      const data = await response.json();
      if (!response.ok || !data.ok) {
        throw new Error(data.message || 'No se pudo descartar el borrador.');
      }
      setBorrador(data.borrador);
      setSummary(null);
    } catch (error) {
      showError(error.message || 'No se pudo descartar el borrador.');
    } finally {
      setDiscarding(false);
    }
  };

  const totalAPagarTrim = lote.total_a_pagar.trim();
  const totalAPagarNum = toNumeroOrNull(totalAPagarTrim);
  const totalAPagarValido = totalAPagarTrim !== '' && totalAPagarNum !== null && totalAPagarNum >= 0;

  const aplicacion = evaluarAdelanto(lote.adelanto, lote.proveedor_nombre, monedaTotal, totalAPagarTrim);

  const handleConfirmClick = async (event) => {
    event.preventDefault();
    if (!lote.proveedor_nombre.trim()) {
      showError('El proveedor es obligatorio para confirmar la carga.');
      return;
    }
    if (!totalAPagarValido) {
      hideToast();
      showMontoError('Debes agregar un monto para el total a pagar (usa 0 si es una cortesía sin costo).');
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
    setConfirming(true);
    try {
      const { proveedor_nombre, numero_factura_proveedor, fecha_factura, total_a_pagar } = lote;
      const totalField = monedaTotal === 'VES'
        ? { total_a_pagar_bs: total_a_pagar }
        : { total_a_pagar };
      const response = await fetch('/api/admin/compras/borrador/confirmar/', {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ proveedor_nombre, numero_factura_proveedor, fecha_factura, ...totalField, ...aplicacion.payload }),
      });
      const data = await response.json();
      if (!response.ok || !data.ok) {
        throw new Error(data.message || 'No se pudo confirmar la carga.');
      }
      setConfirmModalOpen(false);
      setSummary(data.compra);
      setBorrador({ id: null, detalles: [], total: '0' });
      setLote(nuevoLote());
      setMonedaTotal('USD');
      markClean({ itemForm, lote: nuevoLote() });
      showSuccess(data.message || 'Carga confirmada.');
    } catch (error) {
      showError(error.message || 'No se pudo confirmar la carga.');
    } finally {
      setConfirming(false);
    }
  };

  const hasItems = borrador.detalles && borrador.detalles.length > 0;

  return (
    <section style={containerStyle(isMobile)}>
      <button type="button" onClick={() => guard(onBack)} style={backButtonStyle}>
        ← Volver
      </button>

      <div>
        <h2 style={titleStyle(isMobile)}>Cargar por lote (factura de proveedor)</h2>
      </div>

      <Toast toast={toast} onClose={hideToast} />
      <Toast toast={montoToast} onClose={hideMontoToast} position="top-left" />
      <UnsavedChangesModal open={isConfirmOpen} onConfirm={confirmLeave} onCancel={cancelLeave} />

      {loading ? (
        <div style={emptyStyle}>Cargando...</div>
      ) : (
        <>
          {pendientesDeReponer.length > 0 ? (
            <section style={panelStyle} aria-label="Ingredientes por reponer">
              <div style={sectionTitleStyle}>Por reponer (stock mínimo)</div>
              <p style={hintStyle}>
                Pulsa un ingrediente para llenar su nombre y la cantidad que falta para llegar al mínimo; luego escribe el
                precio pagado. Cada uno sale de esta lista cuando lo agregas a la compra.
              </p>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
                {pendientesDeReponer.map((item) => (
                  <button key={item.id} type="button" onClick={() => usarSugerido(item)} style={sugeridoChipStyle}>
                    {item.nombre}
                    {Number(item.faltante) > 0 ? ` · faltan ${Number(item.faltante).toLocaleString('es-ES', { maximumFractionDigits: 2 })} ${item.unidad}` : ''}
                  </button>
                ))}
                <button type="button" onClick={quitarListaSugerida} style={smallSecondaryButtonStyle}>Quitar lista</button>
              </div>
            </section>
          ) : null}

          <section style={panelStyle}>
            <div style={sectionTitleStyle}>Agregar ingrediente</div>
            <form onSubmit={handleAddItem} style={itemFormStyle(isMobile)}>
              <div style={{ ...fieldStyle, position: 'relative' }}>
                <span style={labelStyle}>Ingrediente</span>
                <input
                  value={itemForm.nombre}
                  onChange={(e) => setItemForm((c) => ({ ...c, nombre: e.target.value }))}
                  onFocus={() => setIsNameFocused(true)}
                  onBlur={() => setTimeout(() => setIsNameFocused(false), 150)}
                  placeholder="Ejemplo: Tomate, Queso blanco..."
                  style={inputStyle}
                  autoComplete="off"
                />
                {isNameFocused && nameQuery && nameMatches.length > 0 ? (
                  <div style={suggestionsPanelStyle}>
                    <div style={suggestionsHintStyle}>Ingredientes existentes:</div>
                    {nameMatches.map((item) => (
                      <button
                        key={item.id}
                        type="button"
                        onMouseDown={(event) => event.preventDefault()}
                        onClick={() => handleSelectExisting(item)}
                        style={suggestionRowStyle}
                      >
                        <span style={{ color: 'var(--vg-text-strong)', fontWeight: 600 }}>{item.nombre}</span>
                        <span style={{ color: 'var(--vg-f-e8bcbc)', fontSize: 12 }}>{item.unidad_medida || ''}</span>
                      </button>
                    ))}
                  </div>
                ) : null}
                {nameQuery && !exactMatch ? (
                  <div style={hintStyle}>No existe todavia — se creara con la unidad que elijas.</div>
                ) : null}
              </div>

              {!exactMatch ? (
                <label style={fieldStyle}>
                  <span style={labelStyle}>Unidad</span>
                  <select value={itemForm.unidad} onChange={(e) => setItemForm((c) => ({ ...c, unidad: e.target.value }))} style={inputStyle}>
                    <option value="g">Gramos (g)</option>
                    <option value="ml">Mililitros (ml)</option>
                    <option value="unidad">Unidad</option>
                  </select>
                </label>
              ) : (
                <div style={fieldStyle}>
                  <span style={labelStyle}>Unidad actual</span>
                  <div style={{ ...inputStyle, display: 'flex', alignItems: 'center', color: 'var(--vg-f-c8bbbb)' }}>{exactMatch.unidad_medida}</div>
                </div>
              )}

              <label style={fieldStyle}>
                <span style={labelStyle}>Cantidad recibida</span>
                <input type="number" step="0.01" min="0" value={itemForm.cantidad} onChange={(e) => setItemForm((c) => ({ ...c, cantidad: e.target.value }))} style={inputStyle} required />
              </label>

              <div style={fieldStyle}>
                <span style={labelStyle}>Precio total pagado</span>
                <div style={monedaToggleStyle}>
                  <button type="button" onClick={() => setMonedaItem('USD')} style={monedaToggleButtonStyle(monedaItem === 'USD')}>$</button>
                  <button type="button" onClick={() => setMonedaItem('VES')} style={monedaToggleButtonStyle(monedaItem === 'VES')}>Bs</button>
                </div>
                <input
                  type="number"
                  step="0.01"
                  min="0"
                  value={itemForm.precio_total}
                  onChange={(e) => setItemForm((c) => ({ ...c, precio_total: e.target.value }))}
                  style={inputStyle}
                  placeholder={monedaItem === 'VES' ? 'Precio total en Bs' : 'Precio total en $'}
                  required
                />
              </div>

              <button type="submit" style={primaryButtonStyle} disabled={addingItem}>
                {addingItem ? 'Agregando...' : 'Agregar al borrador'}
              </button>
            </form>
          </section>

          <section style={panelStyle}>
            <div style={sectionTitleStyle}>Ingredientes en el borrador {hasItems ? `(${borrador.detalles.length})` : ''}</div>
            {!hasItems ? (
              <div style={emptyStyle}>Todavia no has agregado ningun ingrediente.</div>
            ) : (
              <>
                <div style={tableWrapStyle}>
                  <div style={tableStyle}>
                    <div style={headStyle}>Ingrediente</div>
                    <div style={headStyle}>Cantidad</div>
                    <div style={headStyle}>Costo unitario</div>
                    <div style={headStyle}>Precio total</div>
                    <div style={headStyle}></div>
                    {borrador.detalles.map((detalle) => (
                      <>
                        <div key={`name-${detalle.id}`} style={cellPrimaryStyle}>{detalle.ingrediente_nombre}</div>
                        <div key={`qty-${detalle.id}`} style={cellStyle}>{detalle.cantidad} {detalle.unidad_medida}</div>
                        <div key={`cost-${detalle.id}`} style={cellStyle}>
                          ${detalle.costo_final ?? detalle.costo_unitario}
                          {detalle.variacion_pct !== null && detalle.variacion_pct !== undefined && Number(detalle.costo_actual) > 0 ? (
                            <div style={{ fontSize: 11.5, fontWeight: detalle.alerta_variacion ? 800 : 500, color: detalle.alerta_variacion ? 'var(--vg-f-ff9d9d)' : 'var(--vg-f-c8bbbb)' }}>
                              {detalle.alerta_variacion ? '⚠ ' : ''}hoy ${detalle.costo_actual} ({Number(detalle.variacion_pct) > 0 ? '+' : ''}{Number(detalle.variacion_pct).toLocaleString('es-VE', { maximumFractionDigits: 2 })} %)
                            </div>
                          ) : null}
                        </div>
                        <div key={`total-${detalle.id}`} style={cellStyle}>
                          ${Number(detalle.precio_total).toFixed(2)}
                          {detalle.precio_total_bs ? (
                            editingId === detalle.id ? (
                              <div style={{ display: 'flex', gap: 4, marginTop: 4, alignItems: 'center' }}>
                                <span style={{ color: 'var(--vg-f-c8bbbb)', fontSize: 11.5 }}>Bs.</span>
                                <input
                                  type="number"
                                  step="0.01"
                                  min="0"
                                  value={editValue}
                                  onChange={(e) => setEditValue(e.target.value)}
                                  style={{ ...inputStyle, padding: '4px 6px', fontSize: 12, width: 90 }}
                                  autoFocus
                                />
                              </div>
                            ) : (
                              <div style={{ color: 'var(--vg-f-c8bbbb)', fontSize: 11.5 }}>Bs. {detalle.precio_total_bs}</div>
                            )
                          ) : null}
                        </div>
                        <div key={`actions-${detalle.id}`} style={{ ...cellStyle, display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                          {detalle.precio_total_bs ? (
                            editingId === detalle.id ? (
                              <>
                                <button type="button" onClick={() => handleSaveEdit(detalle.id)} style={smallActionButtonStyle} disabled={savingEdit}>
                                  {savingEdit ? '...' : 'Guardar'}
                                </button>
                                <button type="button" onClick={handleCancelEdit} style={smallSecondaryButtonStyle} disabled={savingEdit}>Cancelar</button>
                              </>
                            ) : (
                              <button type="button" onClick={() => handleStartEdit(detalle)} style={smallSecondaryButtonStyle}>Editar Bs</button>
                            )
                          ) : null}
                          <button type="button" onClick={() => handleRemoveItem(detalle.id)} style={dangerButtonStyle}>Quitar</button>
                        </div>
                      </>
                    ))}
                  </div>
                </div>
                <div style={{ color: 'var(--vg-f-ffcf7d)', fontWeight: 800, textAlign: 'right' }}>Total del lote: ${borrador.total}</div>
              </>
            )}
          </section>

          {hasItems ? (
            <section style={panelStyle}>
              <div style={sectionTitleStyle}>Confirmar carga</div>
              <form id="confirmar-compra-manual" onSubmit={handleConfirmClick} style={loteFormStyle(isMobile)}>
                <input
                  value={lote.proveedor_nombre}
                  onChange={(event) => setLote((c) => ({ ...c, proveedor_nombre: event.target.value, adelanto: { ...c.adelanto, registro: null, tasa: '' } }))}
                  style={inputStyle}
                  placeholder="Proveedor"
                  required
                />
                <input
                  value={lote.numero_factura_proveedor}
                  onChange={(event) => setLote((c) => ({ ...c, numero_factura_proveedor: event.target.value }))}
                  style={inputStyle}
                  placeholder="Numero de factura (opcional)"
                />
                <label style={fieldStyle}>
                  <span style={labelStyle}>Fecha de la compra</span>
                  <input
                    type="date"
                    value={lote.fecha_factura}
                    max={hoyIso()}
                    onChange={(event) => setLote((c) => ({ ...c, fecha_factura: event.target.value }))}
                    style={inputStyle}
                    required
                  />
                </label>
              </form>
              <div style={{ ...fieldStyle, maxWidth: 320 }}>
                <span style={labelStyle}>Total de la factura</span>
                <div style={monedaToggleStyle}>
                  <button type="button" onClick={() => setMonedaTotal('USD')} style={monedaToggleButtonStyle(monedaTotal === 'USD')}>$</button>
                  <button type="button" onClick={() => setMonedaTotal('VES')} style={monedaToggleButtonStyle(monedaTotal === 'VES')}>Bs</button>
                </div>
                <input
                  type="number"
                  step="0.01"
                  min="0"
                  value={lote.total_a_pagar}
                  onChange={(event) => setLote((c) => ({ ...c, total_a_pagar: event.target.value }))}
                  style={inputStyle}
                  placeholder={monedaTotal === 'VES' ? 'Total a pagar en Bs' : 'Total a pagar en $'}
                  required
                />
              </div>
              <SelectorAdelantoCompra seleccion={lote.adelanto} proveedor={lote.proveedor_nombre}
                moneda={monedaTotal} total={totalAPagarTrim} inputStyle={inputStyle}
                onChange={(adelanto) => setLote((c) => ({ ...c, adelanto }))} />
                <button type="submit" form="confirmar-compra-manual" style={primaryButtonStyle} disabled={confirming}>
                  {confirming ? 'Confirmando...' : 'Confirmar y generar cuenta por pagar'}
                </button>
              <p style={hintStyle}>Suma de las líneas: ${borrador.total}</p>
              <button type="button" onClick={handleDiscard} style={secondaryButtonStyle} disabled={discarding}>
                {discarding ? 'Descartando...' : 'Descartar borrador'}
              </button>
            </section>
          ) : null}

          {modales}

          <ConfirmModal
            open={confirmModalOpen}
            title="Confirmar carga"
            message={'Factura por ' + montoAdelanto(totalAPagarNum, monedaTotal)
              + '. Saldo pendiente ' + (aplicacion.saldo || montoAdelanto(totalAPagarNum, monedaTotal)) + '. ¿Confirmas la compra?'}
            confirmLabel="Sí, confirmar carga"
            cancelLabel="Revisar de nuevo"
            onConfirm={handleConfirmSubmit}
            onCancel={() => setConfirmModalOpen(false)}
            busy={confirming}
          />

          {summary ? (
            <section style={panelStyle}>
              <div style={sectionTitleStyle}>Compra registrada</div>
              <p style={{ color: 'var(--vg-f-d2c3c3)', margin: 0 }}>
                Lote #{summary.id} · {summary.proveedor_nombre}
                {summary.adelanto && ' · Adelanto #' + summary.adelanto.id + ' aplicado'}
                {' · Saldo pendiente '}
                {summary.moneda_origen === 'VES' ? montoAdelanto(summary.saldo_pendiente_bs, 'VES')
                  : montoAdelanto(summary.saldo_pendiente, 'USD')}
              </p>
            </section>
          ) : null}
        </>
      )}
    </section>
  );
}

const containerStyle = (isMobile) => ({ display: 'grid', gap: 16, padding: isMobile ? 6 : 10 });
const backButtonStyle = { display: 'inline-flex', alignItems: 'center', gap: 6, width: 'fit-content', border: 'none', borderRadius: 999, padding: '11px 18px', background: 'linear-gradient(90deg, #1d4ed8 0%, #3b82f6 100%)', color: '#fff', fontWeight: 700, cursor: 'pointer', boxShadow: '0 8px 20px rgba(37, 99, 235, 0.35)' };
const titleStyle = (isMobile) => ({ margin: 0, color: 'var(--vg-text-strong)', fontSize: isMobile ? 26 : 32 });
const subtitleStyle = { margin: '8px 0 0', color: 'var(--vg-f-d2c3c3)', lineHeight: 1.6, maxWidth: 760 };
const panelStyle = { display: 'grid', gap: 14, padding: 18, borderRadius: 20, border: '1px solid rgba(var(--vg-ink), 0.1)', background: 'linear-gradient(180deg, var(--vg-bg-card) 0%, var(--vg-s-080808-a980) 100%)' };
const sectionTitleStyle = { color: 'var(--vg-text-strong)', fontSize: 17, fontWeight: 700 };
const emptyStyle = { minHeight: 60, display: 'grid', placeItems: 'center', borderRadius: 14, border: '1px dashed rgba(var(--vg-ink), 0.12)', color: 'var(--vg-f-c8bbbb)' };

const itemFormStyle = (isMobile) => ({ display: 'grid', gridTemplateColumns: isMobile ? '1fr' : '1.6fr 1fr 1fr 1fr auto', gap: 10, alignItems: 'end' });
const fieldStyle = { display: 'grid', gap: 6 };
const labelStyle = { color: 'var(--vg-f-f0b4b4)', fontSize: 12.5, fontWeight: 700 };
const inputStyle = { width: '100%', boxSizing: 'border-box', borderRadius: 10, border: '1px solid rgba(var(--vg-ink), 0.14)', background: 'var(--vg-s-161010)', padding: '9px 10px', color: 'var(--vg-text-strong)', fontSize: 13 };
const monedaToggleStyle = { display: 'flex', gap: 6 };
const monedaToggleButtonStyle = (activo) => ({
  flex: 1, border: activo ? 'none' : '1px solid rgba(255,255,255,0.14)', borderRadius: 8, padding: '6px 8px',
  fontSize: 12, fontWeight: 800, cursor: 'pointer',
  background: activo ? 'linear-gradient(90deg, #1f7a3f 0%, #34d399 100%)' : 'rgba(255,255,255,0.04)',
  color: activo ? '#04140a' : '#d2c4c4',
});
const hintStyle = { margin: 0, color: 'var(--vg-f-a89999)', fontSize: 12 };

const suggestionsPanelStyle = { position: 'absolute', top: '100%', left: 0, right: 0, marginTop: 6, zIndex: 5, borderRadius: 12, border: '1px solid rgba(var(--vg-ink), 0.14)', background: 'var(--vg-s-0a0808-a980)', boxShadow: '0 12px 30px rgba(0, 0, 0, calc(0.4 * var(--vg-shadow-k)))', padding: 8, display: 'grid', gap: 4, maxHeight: 220, overflowY: 'auto' };
const suggestionsHintStyle = { color: 'var(--vg-f-e8bcbc)', fontSize: 11, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.06em', padding: '4px 6px' };
const suggestionRowStyle = { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, border: '1px solid rgba(var(--vg-ink), 0.08)', borderRadius: 10, padding: '8px 10px', background: 'rgba(var(--vg-ink), 0.04)', cursor: 'pointer', textAlign: 'left' };

const tableWrapStyle = { overflowX: 'auto' };
const tableStyle = { display: 'grid', gridTemplateColumns: 'minmax(160px,1.4fr) 130px 130px 130px minmax(160px,auto)', gap: '10px 12px', alignItems: 'center', minWidth: 780 };
const headStyle = { color: 'var(--vg-f-f0b4b4)', fontSize: 11.5, fontWeight: 800, textTransform: 'uppercase', letterSpacing: '0.05em', padding: '4px 2px', borderBottom: '1px solid rgba(var(--vg-ink), 0.1)' };
const cellStyle = { color: 'var(--vg-text-strong)', fontSize: 13, padding: '6px 2px', borderBottom: '1px solid rgba(var(--vg-ink), 0.06)' };
const cellPrimaryStyle = { ...cellStyle, fontWeight: 700 };

const loteFormStyle = (isMobile) => ({ display: 'grid', gridTemplateColumns: isMobile ? '1fr' : '1.4fr 1.4fr 1fr', gap: 10, alignItems: 'end' });

const primaryButtonStyle = { border: 'none', borderRadius: 999, padding: '10px 16px', background: 'linear-gradient(90deg, #bf1f1f 0%, var(--vg-accent-primary) 100%)', color: '#fff', fontWeight: 700, cursor: 'pointer' };
const secondaryButtonStyle = { border: '1px solid rgba(var(--vg-ink), 0.14)', borderRadius: 999, padding: '10px 16px', background: 'rgba(var(--vg-ink), 0.04)', color: 'var(--vg-text-strong)', fontWeight: 700, cursor: 'pointer', width: 'fit-content' };
const dangerButtonStyle = { border: '1px solid var(--vg-f-ff7e7e-a400)', borderRadius: 999, padding: '6px 12px', background: 'rgba(145,33,33,0.25)', color: 'var(--vg-f-ffd3d3)', fontWeight: 700, cursor: 'pointer', fontSize: 12 };
const smallActionButtonStyle = { border: 'none', borderRadius: 999, padding: '6px 12px', background: 'linear-gradient(90deg, #1f7a3f 0%, #34d399 100%)', color: '#04140a', fontWeight: 700, cursor: 'pointer', fontSize: 12 };
const sugeridoChipStyle = { border: '1px solid rgba(var(--vg-accent-rgb), 0.35)', borderRadius: 999, padding: '7px 14px', background: 'rgba(var(--vg-accent-rgb), 0.1)', color: 'var(--vg-text-strong)', fontWeight: 700, cursor: 'pointer', fontSize: 13 };
const smallSecondaryButtonStyle = { border: '1px solid rgba(var(--vg-ink), 0.14)', borderRadius: 999, padding: '6px 12px', background: 'rgba(var(--vg-ink), 0.04)', color: 'var(--vg-text-strong)', fontWeight: 700, cursor: 'pointer', fontSize: 12 };

export default AnalystComprasBorradorPage;

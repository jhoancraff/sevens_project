import { useEffect, useMemo, useState } from 'react';
import UnsavedChangesModal from './UnsavedChangesModal';
import Toast from './Toast';
import useUnsavedChangesGuard from '../hooks/useUnsavedChangesGuard';
import useToast from '../hooks/useToast';

const emptyForm = {
  id: '',
  nombre: '',
  unidad: 'g',
  stock_actual: '',
  stock_minimo: '',
  costo_unitario: '',
  contenido_envase: '',
  peso_real: '',
  precio_compra: '',
  ingrediente_crudo_equivalente_id: '',
  rendimiento_ingrediente_crudo: '',
  proveedor: '',
  categoria_id: '',
};

const unidadOptions = [
  { value: 'g', label: 'Gramos (g)' },
  { value: 'ml', label: 'Mililitros (ml)' },
  { value: 'unidad', label: 'Unidad' },
];

function AnalystEditIngredientPage({ isMobile, ingredientId, desdeInicio, onBack }) {
  const [form, setForm] = useState(emptyForm);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [inventory, setInventory] = useState([]);
  const [categorias, setCategorias] = useState([]);
  const { toast, showSuccess, showError, hideToast } = useToast();
  const { guard, isConfirmOpen, confirmLeave, cancelLeave, markClean } = useUnsavedChangesGuard(form);

  useEffect(() => {
    const loadData = async () => {
      setLoading(true);
      try {
        const response = await fetch('/api/admin/catalogo/', {
          credentials: 'include',
          cache: 'no-store',
        });
        const data = await response.json();
        if (!response.ok || !data.ok) {
          throw new Error(data.message || 'No se pudo cargar el ingrediente.');
        }

        const items = data.inventory || [];
        const item = items.find((entry) => String(entry.id) === String(ingredientId));
        if (!item) {
          throw new Error('El ingrediente seleccionado no existe.');
        }
        setInventory(items);
        setCategorias(Array.isArray(data.categorias_inventario) ? data.categorias_inventario : []);

        const loadedForm = {
          id: item.id,
          nombre: item.nombre || '',
          unidad: item.unidad_medida || 'kg',
          stock_actual: item.stock_actual || '0',
          stock_minimo: item.stock_minimo || '0',
          costo_unitario: item.costo_unitario || '0',
          contenido_envase: item.contenido_envase ?? '',
          peso_real: item.peso_real ?? '',
          precio_compra: item.precio_compra ?? '',
          ingrediente_crudo_equivalente_id: item.ingrediente_crudo_equivalente ?? '',
          rendimiento_ingrediente_crudo: item.rendimiento_ingrediente_crudo ?? '',
          proveedor: item.ultimo_proveedor || '',
          categoria_id: item.categoria ?? '',
        };
        setForm(loadedForm);
        markClean(loadedForm);
      } catch (error) {
        showError(error.message || 'No se pudo cargar el ingrediente.');
      } finally {
        setLoading(false);
      }
    };

    loadData();
  }, [ingredientId]);

  const handleChange = (field, value) => {
    setForm((current) => ({ ...current, [field]: value }));
  };

  const costoUnitarioCalculado = useMemo(() => {
    const precio = Number(form.precio_compra);
    const peso = Number(form.peso_real);
    if (!form.precio_compra || !form.peso_real || !Number.isFinite(precio) || !Number.isFinite(peso) || peso <= 0) {
      return null;
    }
    return precio / peso;
  }, [form.precio_compra, form.peso_real]);

  const handleSubmit = async (event) => {
    event.preventDefault();
    setSaving(true);

    try {
      const response = await fetch('/api/admin/catalogo/', {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          tipo: 'actualizar_ingrediente',
          id: form.id,
          nombre: form.nombre,
          unidad: form.unidad,
          stock_minimo: form.stock_minimo,
          costo_unitario: form.costo_unitario,
          contenido_envase: form.contenido_envase || null,
          peso_real: form.peso_real || null,
          precio_compra: form.precio_compra || null,
          ingrediente_crudo_equivalente_id: form.ingrediente_crudo_equivalente_id || null,
          rendimiento_ingrediente_crudo: form.rendimiento_ingrediente_crudo || null,
          proveedor: form.proveedor,
          categoria_id: form.categoria_id || '',
        }),
      });
      const data = await response.json();
      if (!response.ok || !data.ok) {
        throw new Error(data.message || 'No se pudo actualizar el ingrediente.');
      }

      showSuccess(data.message || 'Ingrediente actualizado correctamente.');
      markClean(form);
    } catch (error) {
      showError(error.message || 'No se pudo actualizar el ingrediente.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <section style={containerStyle(isMobile)}>
      <h2 style={titleStyle(isMobile)}>Editar ingrediente</h2>
      <Toast toast={toast} onClose={hideToast} />

      <form onSubmit={handleSubmit} style={panelStyle}>
        {loading ? <div style={emptyStyle}>Cargando ingrediente...</div> : null}
        {!loading ? (
          <>
            <div style={gridStyle(isMobile)}>
              <label style={fieldStyle}><span style={labelStyle}>Nombre</span><input value={form.nombre} onChange={(e) => handleChange('nombre', e.target.value)} style={inputStyle} /></label>
              <label style={fieldStyle}>
                <span style={labelStyle}>Unidad</span>
                <select value={form.unidad} onChange={(e) => handleChange('unidad', e.target.value)} style={inputStyle}>
                  {unidadOptions.map((option) => (
                    <option key={option.value} value={option.value}>{option.label}</option>
                  ))}
                </select>
              </label>
              <label style={fieldStyle}>
                <span style={labelStyle}>Stock actual (no se edita a mano)</span>
                <input type="number" value={form.stock_actual} readOnly disabled style={{ ...inputStyle, opacity: 0.7, cursor: 'not-allowed' }} />
                <span style={{ fontSize: 12, color: 'var(--vg-f-a89999)', lineHeight: 1.4 }}>
                  Para cambiarlo usa «Ajuste de inventario», una compra o una carga por lote, así queda registrado en los movimientos.
                </span>
              </label>
              <label style={fieldStyle}><span style={labelStyle}>Stock minimo</span><input type="number" step="0.001" value={form.stock_minimo} onChange={(e) => handleChange('stock_minimo', e.target.value)} style={inputStyle} /></label>
              <label style={fieldStyle}>
                <span style={labelStyle}>Costo unitario{costoUnitarioCalculado !== null ? ' (calculado)' : ''}</span>
                <input
                  type="text"
                  disabled={costoUnitarioCalculado !== null}
                  value={costoUnitarioCalculado !== null ? costoUnitarioCalculado.toFixed(6) : form.costo_unitario}
                  onChange={(e) => handleChange('costo_unitario', e.target.value)}
                  style={costoUnitarioCalculado !== null ? { ...inputStyle, color: 'var(--vg-f-c8bbbb)', cursor: 'not-allowed' } : inputStyle}
                />
              </label>
              <label style={fieldStyle}><span style={labelStyle}>Proveedor</span><input value={form.proveedor} onChange={(e) => handleChange('proveedor', e.target.value)} style={inputStyle} /></label>
              <label style={fieldStyle}>
            <span style={labelStyle}>Categoría</span>
            <select value={form.categoria_id} onChange={(e) => handleChange('categoria_id', e.target.value)} style={inputStyle}>
              <option value="">Sin categoría</option>
              {categorias
                .filter((categoria) => categoria.activo || String(categoria.id) === String(form.categoria_id))
                .map((categoria) => (
                  <option key={categoria.id} value={categoria.id}>{categoria.nombre}</option>
                ))}
            </select>
          </label>
              <label style={fieldStyle}>
                <span style={labelStyle}>Contenido del envase</span>
                <input type="number" step="0.01" value={form.contenido_envase} onChange={(e) => handleChange('contenido_envase', e.target.value)} style={inputStyle} placeholder="Ej: 1000 (una bolsa de 1kg)" />
              </label>
              <label style={fieldStyle}>
                <span style={labelStyle}>Peso real (utilizable)</span>
                <input type="number" step="0.01" value={form.peso_real} onChange={(e) => handleChange('peso_real', e.target.value)} style={inputStyle} placeholder="Igual al de arriba si no hay pérdida" />
              </label>
              <label style={fieldStyle}>
                <span style={labelStyle}>Precio de compra</span>
                <input type="number" step="0.01" value={form.precio_compra} onChange={(e) => handleChange('precio_compra', e.target.value)} style={inputStyle} placeholder="Lo pagado por ese envase" />
              </label>
              <label style={fieldStyle}>
                <span style={labelStyle}>Ingrediente crudo equivalente</span>
                <select
                  value={form.ingrediente_crudo_equivalente_id}
                  onChange={(e) => handleChange('ingrediente_crudo_equivalente_id', e.target.value)}
                  style={inputStyle}
                >
                  <option value="">No es un empacado / no aplica</option>
                  {inventory
                    .filter((entry) => String(entry.id) !== String(form.id))
                    .map((entry) => (
                      <option key={entry.id} value={entry.id}>{entry.nombre}</option>
                    ))}
                </select>
              </label>
              <label style={fieldStyle}>
                <span style={labelStyle}>Rinde (cantidad de crudo por paquete)</span>
                <input
                  type="number"
                  step="0.01"
                  value={form.rendimiento_ingrediente_crudo}
                  onChange={(e) => handleChange('rendimiento_ingrediente_crudo', e.target.value)}
                  style={inputStyle}
                  placeholder="Ej: 500 (500g de carne cruda por paquete)"
                />
              </label>
            </div>

            <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
              <button type="submit" style={primaryButtonStyle} disabled={saving}>{saving ? 'Guardando...' : 'Guardar cambios'}</button>
              <button type="button" onClick={() => guard(onBack)} style={secondaryButtonStyle}>{desdeInicio ? 'Volver a Inicio' : 'Volver al reporte'}</button>
            </div>
          </>
        ) : null}
      </form>

      <UnsavedChangesModal open={isConfirmOpen} onConfirm={confirmLeave} onCancel={cancelLeave} />
    </section>
  );
}

const containerStyle = (isMobile) => ({ display: 'grid', gap: 16, padding: isMobile ? 6 : 10 });
const titleStyle = (isMobile) => ({ margin: 0, color: 'var(--vg-text-strong)', fontSize: isMobile ? 28 : 34 });
const panelStyle = { display: 'grid', gap: 14, padding: 18, borderRadius: 20, border: '1px solid rgba(var(--vg-ink), 0.1)', background: 'linear-gradient(180deg, var(--vg-bg-card) 0%, var(--vg-s-080808-a980) 100%)' };
const emptyStyle = { minHeight: 80, display: 'grid', placeItems: 'center', borderRadius: 14, border: '1px dashed rgba(var(--vg-ink), 0.12)', color: 'var(--vg-f-c8bbbb)' };
const gridStyle = (isMobile) => ({ display: 'grid', gridTemplateColumns: isMobile ? '1fr' : 'repeat(2, minmax(0, 1fr))', gap: 12 });
const fieldStyle = { display: 'grid', gap: 6 };
const labelStyle = { color: 'var(--vg-f-f0b4b4)', fontSize: 13, fontWeight: 700 };
const inputStyle = { borderRadius: 12, border: '1px solid rgba(var(--vg-ink), 0.14)', background: 'var(--vg-s-161010)', padding: '10px 12px', color: 'var(--vg-text-strong)' };
const noticeStyle = { padding: '12px 14px', borderRadius: 12, border: '1px solid var(--vg-f-ff9191-a220)', background: 'rgba(255,98,98,0.12)', color: 'var(--vg-f-ffd8d8)' };
const helpTextStyle = { gridColumn: '1 / -1', margin: 0, color: 'var(--vg-f-c8bbbb)', fontSize: 12, lineHeight: 1.5 };
const primaryButtonStyle = { border: 'none', borderRadius: 999, padding: '10px 16px', background: 'linear-gradient(90deg, #bf1f1f 0%, var(--vg-accent-primary) 100%)', color: '#fff', fontWeight: 700, cursor: 'pointer' };
const secondaryButtonStyle = { border: '1px solid rgba(var(--vg-ink), 0.14)', borderRadius: 999, padding: '10px 16px', background: 'rgba(var(--vg-ink), 0.04)', color: 'var(--vg-text-strong)', fontWeight: 700, cursor: 'pointer' };

export default AnalystEditIngredientPage;

import { Fragment, useEffect, useState } from 'react';
import Pagination from './Pagination';
import Toast from './Toast';
import useToast from '../hooks/useToast';

const PAGE_SIZE = 50;

function AnalystProductsPage({ isMobile, isAdmin, onBack, onCreateNewProduct, onEditProduct, onProductsChanged }) {
  const [products, setProducts] = useState([]);
  const [categories, setCategories] = useState([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const { toast, showSuccess, showError, hideToast } = useToast();
  const [page, setPage] = useState(0);
  const [searchTerm, setSearchTerm] = useState('');
  const [categoryFilter, setCategoryFilter] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [costFilter, setCostFilter] = useState('');

  const loadProducts = async () => {
    setLoading(true);
    try {
      const response = await fetch('/api/admin/productos/', {
        credentials: 'include',
        cache: 'no-store',
      });
      const data = await response.json();
      if (!response.ok || !data.ok) {
        throw new Error(data.message || 'No se pudo cargar la gestión de productos.');
      }
      setProducts(Array.isArray(data.products) ? data.products : []);
      setCategories(Array.isArray(data.categories) ? data.categories : []);
    } catch (error) {
      showError(error.message || 'No se pudo cargar la gestión de productos.');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (!isAdmin) {
      setLoading(false);
      return;
    }

    loadProducts();
  }, [isAdmin]);

  const handleDelete = async (product) => {
    if (!window.confirm(`¿Deseas eliminar el producto "${product.nombre}"?`)) {
      return;
    }

    setSaving(true);
    try {
      const response = await fetch('/api/admin/productos/', {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: 'delete', id: product.id }),
      });
      const data = await response.json();
      if (!response.ok || !data.ok) {
        throw new Error(data.message || 'No se pudo eliminar el producto.');
      }

      setProducts((current) => current.filter((entry) => entry.id !== product.id));
      showSuccess(data.message || 'Producto eliminado correctamente.');
      if (onProductsChanged) {
        onProductsChanged();
      }
    } catch (error) {
      showError(error.message || 'No se pudo eliminar el producto.');
    } finally {
      setSaving(false);
    }
  };

  if (!isAdmin) {
    return (
      <section style={containerStyle(isMobile)}>
        <div style={badgeStyle}>Productos</div>
        <h2 style={titleStyle(isMobile)}>Acceso restringido</h2>
        <div style={noticeStyle}>Solo el rol Administrador puede entrar a esta sección.</div>
        <button type="button" onClick={onBack} style={backButtonStyle}>
          ← Volver al panel de configuración
        </button>
      </section>
    );
  }

  const availableCount = products.filter((product) => Boolean(product.disponible)).length;

  const normalizedSearch = searchTerm.trim().toLowerCase();
  const filteredProducts = products.filter((product) => {
    if (categoryFilter && String(product.categoria_id ?? '') !== categoryFilter) {
      return false;
    }
    if (statusFilter === 'disponible' && !product.disponible) {
      return false;
    }
    if (statusFilter === 'no-disponible' && product.disponible) {
      return false;
    }
    if (costFilter === 'con-costo' && !tieneCosto(product)) {
      return false;
    }
    if (costFilter === 'sin-costo' && tieneCosto(product)) {
      return false;
    }
    if (!normalizedSearch) {
      return true;
    }
    const haystack = [
      product.nombre,
      product.descripcion,
      product.categoria_nombre,
      product.receta_vinculada_nombre,
      product.subreceta_vinculada_nombre,
    ]
      .filter(Boolean)
      .join(' ')
      .toLowerCase();
    return haystack.includes(normalizedSearch);
  });

  const pageCount = Math.max(1, Math.ceil(filteredProducts.length / PAGE_SIZE));
  const currentPage = Math.min(page, pageCount - 1);
  const pagedProducts = filteredProducts.slice(currentPage * PAGE_SIZE, currentPage * PAGE_SIZE + PAGE_SIZE);

  const handleSearchChange = (value) => {
    setSearchTerm(value);
    setPage(0);
  };

  const handleCategoryFilterChange = (value) => {
    setCategoryFilter(value);
    setPage(0);
  };

  const handleStatusFilterChange = (value) => {
    setStatusFilter(value);
    setPage(0);
  };

  const handleCostFilterChange = (value) => {
    setCostFilter(value);
    setPage(0);
  };

  const clearFilters = () => {
    setSearchTerm('');
    setCategoryFilter('');
    setStatusFilter('');
    setCostFilter('');
    setPage(0);
  };

  const hasActiveFilters = Boolean(searchTerm || categoryFilter || statusFilter || costFilter);

  return (
    <section style={containerStyle(isMobile)}>
      <button type="button" onClick={onBack} style={backButtonStyle}>
        ← Volver al panel de configuración
      </button>

      <div style={badgeStyle}>Productos</div>
      <div style={headerRowStyle(isMobile)}>
        <div>
          <h2 style={titleStyle(isMobile)}>Gestión de productos</h2>
        </div>
        <button type="button" onClick={onCreateNewProduct} style={primaryButtonStyle}>
          Agregar producto nuevo
        </button>
      </div>

      <Toast toast={toast} onClose={hideToast} />

      <div style={summaryGridStyle(isMobile)}>
        <article style={summaryCardStyle}>
          <div style={summaryLabelStyle}>Productos totales</div>
          <div style={summaryValueStyle}>{products.length}</div>
        </article>
        <article style={summaryCardStyle}>
          <div style={summaryLabelStyle}>Disponibles</div>
          <div style={summaryValueStyle}>{availableCount}</div>
        </article>
        <article style={summaryCardStyle}>
          <div style={summaryLabelStyle}>No disponibles</div>
          <div style={summaryValueStyle}>{products.length - availableCount}</div>
        </article>
        <article style={summaryCardStyle}>
          <div style={summaryLabelStyle}>Categorías</div>
          <div style={summaryValueStyle}>{categories.length}</div>
        </article>
      </div>

      <section style={panelStyle}>
        <div style={reportHeaderStyle(isMobile)}>
          <div style={sectionTitleStyle}>Reporte administrativo de productos</div>
        </div>

        {!loading && products.length > 0 ? (
          <div style={filtersRowStyle(isMobile)}>
            <input
              type="text"
              value={searchTerm}
              onChange={(event) => handleSearchChange(event.target.value)}
              placeholder="Buscar por nombre, descripción o categoría..."
              style={searchInputStyle}
            />
            <select
              value={categoryFilter}
              onChange={(event) => handleCategoryFilterChange(event.target.value)}
              style={filterSelectStyle}
            >
              <option value="">Todas las categorías</option>
              {categories.map((category) => (
                <option key={`cat-${category.id}`} value={String(category.id)}>
                  {category.nombre}
                </option>
              ))}
            </select>
            <select
              value={statusFilter}
              onChange={(event) => handleStatusFilterChange(event.target.value)}
              style={filterSelectStyle}
            >
              <option value="">Todos los estados</option>
              <option value="disponible">Disponibles</option>
              <option value="no-disponible">No disponibles</option>
            </select>
            <select
              value={costFilter}
              onChange={(event) => handleCostFilterChange(event.target.value)}
              style={filterSelectStyle}
            >
              <option value="">Todos (con y sin costo)</option>
              <option value="con-costo">Con costo</option>
              <option value="sin-costo">Sin costo</option>
            </select>
            {hasActiveFilters ? (
              <button type="button" onClick={clearFilters} style={secondaryButtonStyle}>
                Limpiar filtros
              </button>
            ) : null}
          </div>
        ) : null}

        {loading ? <div style={emptyStateStyle}>Cargando productos...</div> : null}
        {!loading && products.length === 0 ? <div style={emptyStateStyle}>No hay productos registrados.</div> : null}
        {!loading && products.length > 0 && filteredProducts.length === 0 ? (
          <div style={emptyStateStyle}>Ningún producto coincide con los filtros aplicados.</div>
        ) : null}

        {!loading && filteredProducts.length > 0 ? (
          <div style={tableWrapStyle}>
            <div style={tableStyle}>
              <div style={tableHeadStyle}>Producto</div>
              <div style={tableHeadStyle}>Categoría</div>
              <div style={tableHeadStyle}>Precio</div>
              <div style={tableHeadStyle}>Costo</div>
              <div style={tableHeadStyle} title="Costo de la receta más el margen de producción (mermas)">Costo + margen de producción</div>
              <div style={tableHeadStyle}>Estado</div>
              <div style={tableHeadStyle}>Acciones</div>

              {pagedProducts.map((product) => (
                <Fragment key={product.id}>
                  <div key={`product-${product.id}`} style={tableCellPrimaryStyle}>
                    <div style={nameStyle}>{product.nombre || 'Sin nombre'}</div>
                    <div style={metaStyle}>{product.descripcion || 'Sin descripción'}</div>
                    {product.receta_vinculada_nombre || product.subreceta_vinculada_nombre ? (
                      <div style={linkBadgeStyle}>
                        {product.receta_vinculada_nombre ? `Receta: ${product.receta_vinculada_nombre}` : `Subreceta: ${product.subreceta_vinculada_nombre}`}
                      </div>
                    ) : null}
                  </div>
                  <div key={`category-${product.id}`} style={tableCellStyle}>
                    <span style={pillStyle}>{product.categoria_nombre || 'Sin categoría'}</span>
                  </div>
                  <div key={`price-${product.id}`} style={tableCellStyle}>
                    {formatCurrency(product.precio_venta)}
                    {product.disponible && product.motivo_bloqueo_venta ? (
                      <div style={sinCostoPillStyle}>No se puede comandar: {product.motivo_bloqueo_venta}</div>
                    ) : null}
                  </div>
                  <div key={`cost-${product.id}`} style={tableCellStyle}>
                    {!product.tiene_receta && Number(product.costo_estimado) > 0 ? (
                      <span>{formatCurrency(product.costo_estimado)} · estimado</span>
                    ) : !product.tiene_receta ? (
                      <span style={sinCostoPillStyle} title="Este producto no tiene receta, subreceta ni ingredientes anclados">Sin costo</span>
                    ) : (
                      <>
                        <div style={{ fontWeight: 700 }}>
                          {formatCurrency(product.costo_receta)}
                          {product.venta_por_peso ? <span style={costoUnidadStyle}> /kg</span> : null}
                        </div>
                        {!tieneCosto(product) ? (
                          <span style={sinCostoPillStyle} title="Tiene receta, pero sus ingredientes están en costo 0">Costo en $0</span>
                        ) : null}
                        {product.ingredientes_sin_costo && product.ingredientes_sin_costo.length > 0 ? (
                          <span
                            style={sinCostoPillStyle}
                            title="Ese ingrediente no tiene precio de compra registrado: aporta $0 y el costo del producto queda incompleto."
                          >
                            Falta costo: {product.ingredientes_sin_costo.join(', ')}
                          </span>
                        ) : null}
                      </>
                    )}
                  </div>
                  <div key={`cost-margin-${product.id}`} style={tableCellStyle}>
                    {!product.tiene_receta ? (
                      <span style={{ color: '#7a6f6f' }}>—</span>
                    ) : (
                      <div style={{ fontWeight: 700 }}>
                        {formatCurrency(product.costo_con_margen_produccion)}
                        {product.venta_por_peso ? <span style={costoUnidadStyle}> /kg</span> : null}
                      </div>
                    )}
                  </div>
                  <div key={`status-${product.id}`} style={tableCellStyle}>
                    <span style={statusPillStyle(product.disponible)}>{product.disponible ? 'Disponible' : 'No disponible'}</span>
                  </div>
                  <div key={`actions-${product.id}`} style={tableCellActionStyle}>
                    <button type="button" onClick={() => onEditProduct(product.id)} style={secondaryButtonStyle}>
                      Modificar
                    </button>
                    <button type="button" onClick={() => handleDelete(product)} style={dangerButtonStyle} disabled={saving}>
                      Eliminar
                    </button>
                  </div>
                </Fragment>
              ))}
            </div>
          </div>
        ) : null}

        <Pagination
          page={currentPage}
          pageCount={pageCount}
          totalCount={filteredProducts.length}
          pageSize={PAGE_SIZE}
          isMobile={isMobile}
          onPrev={() => setPage((current) => Math.max(0, current - 1))}
          onNext={() => setPage((current) => Math.min(pageCount - 1, current + 1))}
        />
      </section>

      <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
        <button type="button" onClick={loadProducts} style={secondaryButtonStyle} disabled={loading || saving}>
          Recargar productos
        </button>
      </div>
    </section>
  );
}

// Un producto "tiene costo" cuando tiene receta, subreceta o ingredientes anclados y el costo
// que resulta es mayor que cero (el costo viene calculado en vivo desde el servidor).
function tieneCosto(product) {
  return Boolean(product.tiene_receta) && Number(product.costo_receta) > 0;
}

function formatCurrency(value) {
  const amount = Number(value);
  if (!Number.isFinite(amount)) {
    return '$0.00';
  }
  return new Intl.NumberFormat('es-VE', {
    style: 'currency',
    currency: 'USD',
    minimumFractionDigits: 2,
  }).format(amount);
}

const containerStyle = (isMobile) => ({
  display: 'grid',
  gap: 18,
  padding: isMobile ? 6 : 10,
});

const badgeStyle = {
  display: 'inline-flex',
  width: 'fit-content',
  padding: '7px 12px',
  borderRadius: 999,
  background: 'rgba(255, 163, 163, 0.12)',
  color: 'var(--vg-f-ffb5b5)',
  fontSize: 12,
  fontWeight: 800,
  letterSpacing: '0.12em',
  textTransform: 'uppercase',
};

const titleStyle = (isMobile) => ({
  margin: 0,
  color: 'var(--vg-text-strong)',
  fontSize: isMobile ? 28 : 34,
});

const subtitleStyle = {
  margin: '8px 0 0',
  color: 'var(--vg-f-d2c3c3)',
  lineHeight: 1.6,
  maxWidth: 720,
};

const headerRowStyle = (isMobile) => ({
  display: 'flex',
  justifyContent: 'space-between',
  alignItems: isMobile ? 'flex-start' : 'center',
  gap: 14,
  flexDirection: isMobile ? 'column' : 'row',
});

const summaryGridStyle = (isMobile) => ({
  display: 'grid',
  gridTemplateColumns: isMobile ? 'repeat(2, minmax(0, 1fr))' : 'repeat(4, minmax(0, 1fr))',
  gap: 18,
});

const summaryCardStyle = {
  display: 'grid',
  gap: 10,
  padding: '18px 16px',
  borderRadius: 20,
  border: '1px solid rgba(var(--vg-ink), 0.1)',
  background: 'linear-gradient(180deg, var(--vg-s-1b0a0a-a960) 0%, var(--vg-s-0a0a0a-a980) 100%)',
};

const summaryLabelStyle = {
  color: 'var(--vg-f-f0b1b1)',
  fontSize: 12,
  fontWeight: 800,
  letterSpacing: '0.12em',
  textTransform: 'uppercase',
};

const summaryValueStyle = {
  color: 'var(--vg-text-strong)',
  fontSize: 28,
  fontWeight: 800,
};

const panelStyle = {
  display: 'grid',
  gap: 16,
  padding: '20px 18px',
  borderRadius: 24,
  border: '1px solid rgba(var(--vg-ink), 0.1)',
  background: 'linear-gradient(180deg, var(--vg-bg-card) 0%, var(--vg-s-080808-a980) 100%)',
};

const sectionTitleStyle = {
  color: 'var(--vg-text-strong)',
  fontSize: 20,
  fontWeight: 700,
};

const reportHeaderStyle = (isMobile) => ({
  display: 'flex',
  justifyContent: 'space-between',
  alignItems: isMobile ? 'flex-start' : 'center',
  flexDirection: isMobile ? 'column' : 'row',
  gap: 10,
});

const reportHintStyle = {
  color: 'var(--vg-f-d2c4c4)',
  fontSize: 13,
};

const filtersRowStyle = (isMobile) => ({
  display: 'flex',
  flexDirection: isMobile ? 'column' : 'row',
  gap: 10,
  flexWrap: 'wrap',
});

const searchInputStyle = {
  flex: '1 1 260px',
  padding: '10px 14px',
  borderRadius: 12,
  border: '1px solid rgba(var(--vg-ink), 0.14)',
  background: 'rgba(var(--vg-ink), 0.04)',
  color: 'var(--vg-text-strong)',
  fontSize: 14,
  outline: 'none',
};

const filterSelectStyle = {
  flex: '0 1 220px',
  padding: '10px 14px',
  borderRadius: 12,
  border: '1px solid rgba(var(--vg-ink), 0.14)',
  background: 'var(--vg-s-140a0a-a900)',
  color: 'var(--vg-text-strong)',
  fontSize: 14,
  outline: 'none',
};

const tableWrapStyle = {
  overflowX: 'auto',
  borderRadius: 18,
  border: '1px solid rgba(var(--vg-ink), 0.08)',
};

const tableStyle = {
  minWidth: 1150,
  display: 'grid',
  gridTemplateColumns: 'minmax(220px, 1.2fr) minmax(160px, .9fr) minmax(120px, .6fr) minmax(130px, .7fr) minmax(150px, .8fr) minmax(130px, .7fr) minmax(220px, 1fr)',
  background: 'var(--vg-s-080808-a550)',
};

const tableHeadStyle = {
  padding: '13px 14px',
  fontSize: 12,
  fontWeight: 800,
  letterSpacing: '0.08em',
  textTransform: 'uppercase',
  color: 'var(--vg-f-f4b0b0)',
  borderBottom: '1px solid rgba(var(--vg-ink), 0.1)',
};

const tableCellStyle = {
  padding: '14px',
  color: 'var(--vg-f-eadede)',
  borderBottom: '1px solid rgba(var(--vg-ink), 0.08)',
  display: 'grid',
  alignContent: 'center',
  gap: 4,
};

const tableCellPrimaryStyle = {
  ...tableCellStyle,
  color: 'var(--vg-text-strong)',
};

const tableCellActionStyle = {
  ...tableCellStyle,
  display: 'flex',
  alignItems: 'center',
  gap: 8,
  flexWrap: 'wrap',
};

const nameStyle = {
  fontWeight: 700,
  fontSize: 15,
};

const metaStyle = {
  color: 'var(--vg-f-c7b8b8)',
  fontSize: 13,
};

const linkBadgeStyle = {
  marginTop: 4,
  padding: '3px 8px',
  borderRadius: 999,
  border: '1px solid var(--vg-f-ffc46e-a350)',
  background: 'rgba(255,166,0,0.12)',
  color: 'var(--vg-f-ffcf85)',
  fontSize: 12,
  fontWeight: 700,
  width: 'fit-content',
};

const pillStyle = {
  display: 'inline-flex',
  width: 'fit-content',
  padding: '5px 10px',
  borderRadius: 999,
  fontSize: 12,
  background: 'rgba(255, 143, 143, 0.16)',
  color: 'var(--vg-f-ffc4c4)',
};

const sinCostoPillStyle = {
  display: 'inline-flex',
  width: 'fit-content',
  padding: '4px 10px',
  borderRadius: 999,
  fontSize: 11.5,
  fontWeight: 800,
  background: 'rgba(255, 200, 120, 0.16)',
  color: 'var(--vg-f-ffcf7d)',
};

const costoUnidadStyle = { color: 'var(--vg-f-a89999)', fontSize: 11.5, fontWeight: 600 };

const statusPillStyle = (isAvailable) => ({
  display: 'inline-flex',
  width: 'fit-content',
  padding: '5px 10px',
  borderRadius: 999,
  fontSize: 12,
  fontWeight: 700,
  background: isAvailable ? 'rgba(95, 224, 140, 0.16)' : 'rgba(255, 125, 125, 0.16)',
  color: isAvailable ? 'var(--vg-f-9ef4bd)' : 'var(--vg-f-ffb5b5)',
});

const noticeStyle = {
  padding: '12px 14px',
  borderRadius: 14,
  background: 'rgba(255, 140, 140, 0.14)',
  border: '1px solid var(--vg-f-ffafaf-a240)',
  color: 'var(--vg-f-ffd4d4)',
};

const emptyStateStyle = {
  padding: '14px',
  borderRadius: 14,
  background: 'rgba(var(--vg-ink), 0.04)',
  border: '1px dashed rgba(var(--vg-ink), 0.14)',
  color: 'var(--vg-f-d8c8c8)',
};

const primaryButtonStyle = {
  border: 'none',
  borderRadius: 12,
  padding: '10px 14px',
  background: 'linear-gradient(135deg, #ff6464 0%, #b21f1f 100%)',
  color: '#fff',
  fontWeight: 700,
  cursor: 'pointer',
};

const secondaryButtonStyle = {
  border: '1px solid var(--vg-f-ffadad-a350)',
  borderRadius: 12,
  padding: '10px 14px',
  background: 'rgba(var(--vg-ink), 0.02)',
  color: 'var(--vg-f-ffe0e0)',
  fontWeight: 600,
  cursor: 'pointer',
};

const dangerButtonStyle = {
  border: '1px solid var(--vg-f-ff6666-a450)',
  borderRadius: 12,
  padding: '10px 14px',
  background: 'rgba(255, 73, 73, 0.1)',
  color: 'var(--vg-f-ffb3b3)',
  fontWeight: 600,
  cursor: 'pointer',
};

const backButtonStyle = {
  display: 'inline-flex',
  alignItems: 'center',
  gap: 6,
  width: 'fit-content',
  border: 'none',
  borderRadius: 12,
  padding: '10px 14px',
  background: 'linear-gradient(90deg, #1d4ed8 0%, #3b82f6 100%)',
  color: '#fff',
  fontWeight: 700,
  cursor: 'pointer',
  boxShadow: '0 8px 20px rgba(37, 99, 235, 0.35)',
};

export default AnalystProductsPage;

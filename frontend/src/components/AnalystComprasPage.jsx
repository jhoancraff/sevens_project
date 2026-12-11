import { montoAdelanto } from './SelectorAdelantoCompra';
import { useEffect, useState } from 'react';

function AnalystComprasPage({ isMobile, onBack }) {
  const [compras, setCompras] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [expandedId, setExpandedId] = useState(null);

  useEffect(() => {
    const loadCompras = async () => {
      setLoading(true);
      try {
        const response = await fetch('/api/admin/compras/', { credentials: 'include', cache: 'no-store' });
        const data = await response.json().catch(() => ({}));
        if (!response.ok || !data.ok) {
          setError(data.message || 'No se pudo cargar el historial de compras.');
          return;
        }
        setCompras(Array.isArray(data.compras) ? data.compras : []);
        setError('');
      } catch (requestError) {
        setError('Error de red al cargar el historial de compras.');
      } finally {
        setLoading(false);
      }
    };
    loadCompras();
  }, []);

  const toggleExpand = (compraId) => {
    setExpandedId((current) => (current === compraId ? null : compraId));
  };

  return (
    <section style={containerStyle(isMobile)}>
      <button type="button" onClick={onBack} style={backButtonStyle}>
        ← Volver
      </button>

      <div>
        <h2 style={titleStyle(isMobile)}>Historial de compras</h2>
      </div>

      {loading ? <div style={emptyStateStyle}>Cargando compras...</div> : null}
      {!loading && error ? <div style={errorStyle}>{error}</div> : null}
      {!loading && !error && compras.length === 0 ? (
        <div style={emptyStateStyle}>Todavía no hay lotes de compra registrados.</div>
      ) : null}

      {!loading && !error && compras.length > 0 ? (
        <div style={listStyle}>
          {compras.map((compra) => {
            const isExpanded = expandedId === compra.id;
            return (
              <article key={compra.id} style={{ ...cardStyle, opacity: compra.estado === 'cancelado' ? 0.7 : 1 }}>
                <button type="button" onClick={() => toggleExpand(compra.id)} style={cardHeaderButtonStyle}>
                  <div style={{ display: 'grid', gap: 2, textAlign: 'left' }}>
                    <span style={{ color: 'var(--vg-text-strong)', fontWeight: 700 }}>
                      Lote #{compra.id} — {compra.proveedor_nombre}
                      {compra.estado === 'cancelado' ? <span style={anuladaBadgeStyle}>ANULADA</span> : null}
                    </span>
                    <span style={{ color: 'var(--vg-f-d2c4c4)', fontSize: 12 }}>
                      {compra.numero_factura_proveedor ? `Factura ${compra.numero_factura_proveedor} · ` : ''}
                      {compra.fecha_factura ? `Fecha factura ${compra.fecha_factura} · ` : ''}
                      Cargado el {new Date(compra.fecha_creacion).toLocaleString('es-VE')} por {compra.creado_por || '—'}
                    </span>
                  </div>
                  <span style={{ color: 'var(--vg-f-ffcf7d)', fontWeight: 700, textDecoration: compra.estado === 'cancelado' ? 'line-through' : 'none' }}>${compra.total}</span>
                </button>

                {isExpanded ? (
                  <div style={detailWrapStyle}>
                    {compra.adelanto && <div style={lineaRowStyle}>
                      <span>Adelanto aplicado #{compra.adelanto.id}</span>
                      <span>{montoAdelanto(compra.adelanto.importe_aplicado, compra.adelanto.moneda_factura)}</span>
                    </div>}
                    {compra.anulacion ? (
                      <div style={{ color: 'var(--vg-f-ffd8d8)', fontSize: 13 }}>
                        Anulada el {new Date(compra.anulacion.fecha).toLocaleString('es-VE')} por {compra.anulacion.por || '—'}: {compra.anulacion.motivo}
                      </div>
                    ) : null}
                    {(compra.detalles || []).length === 0 ? (
                      <div style={{ color: 'var(--vg-f-c8bbbb)', fontSize: 13 }}>Este lote no tiene ingredientes registrados.</div>
                    ) : (
                      compra.detalles.map((detalle) => (
                        <div key={detalle.id} style={lineaRowStyle}>
                          <span>{detalle.cantidad} {detalle.unidad_medida} — {detalle.ingrediente_nombre}</span>
                          <span>${detalle.costo_unitario}/u · ${detalle.subtotal}</span>
                        </div>
                      ))
                    )}
                  </div>
                ) : null}
              </article>
            );
          })}
        </div>
      ) : null}
    </section>
  );
}

const anuladaBadgeStyle = { marginLeft: 8, padding: '1px 7px', borderRadius: 999, border: '1px solid var(--vg-f-ff9191-a300)', background: 'rgba(255, 98, 98, 0.12)', color: 'var(--vg-f-ffd8d8)', fontSize: 10.5, fontWeight: 800, letterSpacing: '0.05em' };
const containerStyle = (isMobile) => ({ display: 'grid', gap: 16, padding: isMobile ? 6 : 10 });
const backButtonStyle = {
  display: 'inline-flex', alignItems: 'center', gap: 6, width: 'fit-content', border: 'none', borderRadius: 999,
  padding: '11px 18px', background: 'linear-gradient(90deg, #1d4ed8 0%, #3b82f6 100%)', color: '#fff',
  fontWeight: 700, cursor: 'pointer', boxShadow: '0 8px 20px rgba(37, 99, 235, 0.35)',
};
const titleStyle = (isMobile) => ({ margin: 0, color: 'var(--vg-text-strong)', fontSize: isMobile ? 28 : 34 });
const subtitleStyle = { margin: '8px 0 0', color: 'var(--vg-f-d2c3c3)', lineHeight: 1.6, maxWidth: 720 };

const emptyStateStyle = {
  minHeight: 80, display: 'grid', placeItems: 'center', borderRadius: 20,
  border: '1px dashed rgba(var(--vg-ink), 0.14)',
  background: 'linear-gradient(180deg, var(--vg-bg-card) 0%, var(--vg-s-080808-a980) 100%)',
  color: 'var(--vg-f-c8bbbb)', textAlign: 'center', padding: 16,
};
const errorStyle = {
  padding: '12px 14px', borderRadius: 16, border: '1px solid var(--vg-f-ff9191-a220)',
  background: 'rgba(255, 98, 98, 0.12)', color: 'var(--vg-f-ffd8d8)',
};

const listStyle = { display: 'grid', gap: 10 };
const cardStyle = {
  borderRadius: 18, border: '1px solid rgba(var(--vg-ink), 0.1)',
  background: 'linear-gradient(180deg, var(--vg-bg-card) 0%, var(--vg-s-080808-a980) 100%)', overflow: 'hidden',
};
const cardHeaderButtonStyle = {
  width: '100%', boxSizing: 'border-box', display: 'flex', justifyContent: 'space-between', alignItems: 'center',
  gap: 10, padding: '14px 16px', border: 'none', background: 'transparent', cursor: 'pointer',
};
const detailWrapStyle = { display: 'grid', gap: 6, padding: '4px 16px 16px', borderTop: '1px solid rgba(var(--vg-ink), 0.06)' };
const lineaRowStyle = { display: 'flex', justifyContent: 'space-between', fontSize: 13, color: 'var(--vg-f-e8dede)' };

export default AnalystComprasPage;

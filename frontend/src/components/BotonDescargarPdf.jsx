import { useState } from 'react';
import { descargarPdf } from '../utils/descargarPdf';

// Boton "Descargar PDF" de cualquier reporte:
//   <BotonDescargarPdf url="/api/admin/reportes/inventario-pdf/" params={{ desde, hasta }} onError={showError} />
// Mientras genera queda deshabilitado (evita el doble clic) y avisa por onError si falla.
function BotonDescargarPdf({ url, params, onError, style, disabled = false, children = 'Descargar PDF' }) {
  const [generando, setGenerando] = useState(false);

  const handleClick = async () => {
    setGenerando(true);
    try {
      await descargarPdf(url, params);
    } catch (error) {
      if (onError) onError(error.message || 'No se pudo generar el PDF.');
    } finally {
      setGenerando(false);
    }
  };

  return (
    <button type="button" className="no-print" onClick={handleClick} disabled={disabled || generando} style={{ ...baseStyle, ...style }}>
      {generando ? 'Generando PDF...' : children}
    </button>
  );
}

const baseStyle = {
  border: '1px solid rgba(var(--vg-ink), 0.14)',
  borderRadius: 999,
  padding: '10px 16px',
  background: 'rgba(var(--vg-ink), 0.04)',
  color: 'var(--vg-text-strong)',
  fontWeight: 700,
  cursor: 'pointer',
};

export default BotonDescargarPdf;

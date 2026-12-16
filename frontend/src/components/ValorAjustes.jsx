const usd = (valor, decimales = 2) => Number(valor).toLocaleString('es-VE', {
  minimumFractionDigits: 2, maximumFractionDigits: decimales,
});

export function CostoAjuste({ valor }) {
  return valor == null ? '—' : '$' + usd(valor, 6);
}

export function ImporteAjuste({ valor }) {
  if (valor == null) return '—';
  const negativo = Number(valor) < 0;
  return (
    <strong style={{ color: negativo ? 'var(--vg-f-ff9d9d)' : 'var(--vg-f-8fffb0)', whiteSpace: 'nowrap' }}>
      {negativo ? '−' : Number(valor) > 0 ? '+' : ''}${usd(Math.abs(Number(valor)))}
    </strong>
  );
}

export function TotalesAjustes({ totales }) {
  if (!totales) return null;
  return (
    <footer style={{ display: 'flex', flexWrap: 'wrap', gap: '10px 24px', alignItems: 'center', marginTop: 14,
      padding: '14px 0', borderTop: '1px solid currentColor', fontVariantNumeric: 'tabular-nums' }}>
      <strong>Ajustes de ingredientes (USD)</strong>
      <span>Total restado <strong style={{ color: 'var(--vg-f-ff9d9d)' }}>${usd(totales.restado_usd)}</strong></span>
      <span>Total sumado <strong style={{ color: 'var(--vg-f-8fffb0)' }}>${usd(totales.sumado_usd)}</strong></span>
    </footer>
  );
}

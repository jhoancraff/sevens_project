export const fieldWrapStyle = {
  display: 'grid',
  gap: 7,
};

export const labelStyle = {
  fontSize: 12,
  color: 'var(--vg-f-f1b8b8)',
  textTransform: 'uppercase',
  letterSpacing: '0.08em',
};

export const modalBackdropStyle = {
  position: 'fixed',
  inset: 0,
  zIndex: 20,
  background: 'rgba(0,0,0,0.7)',
  display: 'grid',
  placeItems: 'center',
  padding: 16,
};

export const modalCardStyle = {
  position: 'relative',
  width: '100%',
  maxWidth: 420,
  maxHeight: '88vh',
  overflowY: 'auto',
  borderRadius: 20,
  border: '1px solid rgba(var(--vg-ink), 0.14)',
  background: 'linear-gradient(180deg, var(--vg-s-160a0a-a980) 0%, var(--vg-s-0a0a0a-a990) 100%)',
  boxShadow: '0 20px 50px rgba(0, 0, 0, calc(0.5 * var(--vg-shadow-k)))',
};

export const modalCloseButtonStyle = {
  position: 'absolute',
  top: 10,
  right: 10,
  zIndex: 2,
  width: 32,
  height: 32,
  borderRadius: '50%',
  border: 'none',
  background: 'rgba(0,0,0,0.55)',
  color: 'var(--vg-text-strong)',
  fontSize: 20,
  lineHeight: 1,
  cursor: 'pointer',
  display: 'grid',
  placeItems: 'center',
};

export const modalBodyStyle = {
  display: 'grid',
  gap: 10,
  padding: 16,
};

export const modalTitleStyle = {
  color: 'var(--vg-text-strong)',
  fontWeight: 700,
  fontSize: 20,
  lineHeight: 1.25,
};

export const modalCategoryStyle = {
  color: 'var(--vg-f-f1b8b8)',
  fontSize: 12,
  textTransform: 'uppercase',
  letterSpacing: '0.08em',
};

export const modalAddButtonStyle = {
  border: 'none',
  borderRadius: 999,
  padding: '11px 18px',
  background: 'linear-gradient(90deg, #bf1f1f 0%, var(--vg-accent-primary) 100%)',
  color: '#fff',
  fontWeight: 700,
  cursor: 'pointer',
  minHeight: 44,
};

export const modalFooterStyle = {
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'space-between',
  gap: 12,
  marginTop: 6,
  paddingTop: 12,
  borderTop: '1px solid rgba(var(--vg-ink), 0.1)',
};

export const qtyButtonStyle = {
  border: 'none',
  background: 'transparent',
  color: 'var(--vg-text-strong)',
  fontSize: 16,
  fontWeight: 700,
  cursor: 'pointer',
  width: 22,
  height: 22,
  lineHeight: 1,
};

export const qtyValueStyle = {
  color: 'var(--vg-text-strong)',
  fontWeight: 700,
  fontSize: 13,
  minWidth: 14,
  textAlign: 'center',
};

import { useRef, useState } from 'react';
import ConfirmModal from './ConfirmModal';

export default function CancelarPedidoPendiente({ pedidoId, onCancelado, style, disabled }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const enCurso = useRef(false);

  const cancelarPedido = async () => {
    if (enCurso.current) return;
    enCurso.current = true;
    setBusy(true);
    setError('');
    try {
      const csrf = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/)?.[1] || '';
      const response = await fetch(`/api/pedidos/${pedidoId}/estado/`, {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf },
        body: JSON.stringify({ estado: 'cancelado', solo_pendiente: true }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.ok) {
        setError(data.message || 'No se pudo cancelar el pedido.');
        return;
      }
      await onCancelado();
    } catch {
      setError('No se pudo completar la solicitud. Revisa el estado del pedido.');
    } finally {
      setOpen(false);
      setBusy(false);
      enCurso.current = false;
    }
  };

  return (
    <>
      <button type="button" onClick={() => { setError(''); setOpen(true); }} style={style} disabled={disabled || busy}>
        Cancelar pedido
      </button>
      {error ? <span role="alert">{error}</span> : null}
      <ConfirmModal
        open={open}
        title="Cancelar pedido"
        message={`El pedido #${pedidoId} quedará cancelado y no se enviará a imprimir.`}
        confirmLabel="Sí, cancelar pedido"
        onCancel={() => setOpen(false)}
        onConfirm={cancelarPedido}
        busy={busy}
      />
    </>
  );
}

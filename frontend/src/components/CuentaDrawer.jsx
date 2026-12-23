import { useEffect, useId, useRef } from 'react';
import { createPortal } from 'react-dom';

export default function CuentaDrawer({ titulo, contexto, children, onCerrar, ocupado }) {
  const ref = useRef(null);
  const tituloId = useId();

  useEffect(() => {
    const dialogo = ref.current;
    const focoPrevio = document.activeElement;
    const overflowPrevio = document.body.style.overflow;
    if (dialogo.showModal) dialogo.showModal();
    else dialogo.setAttribute('open', '');
    document.body.style.overflow = 'hidden';
    dialogo.querySelector('[data-cc-foco]')?.focus();
    return () => {
      if (dialogo.open && dialogo.close) dialogo.close();
      document.body.style.overflow = overflowPrevio;
      if (focoPrevio?.isConnected) focoPrevio.focus();
      else document.querySelector('[data-cc-crear]')?.focus();
    };
  }, []);

  return createPortal(
    <dialog className="cc-drawer" ref={ref} aria-labelledby={tituloId} onCancel={(event) => {
      event.preventDefault();
      if (!ocupado) onCerrar();
    }}>
      <header className="cc-drawer-header">
        <div><h3 id={tituloId}>{titulo}</h3>{contexto && <p>{contexto}</p>}</div>
        <button type="button" className="cc-boton" aria-label="Cerrar panel" disabled={ocupado} onClick={onCerrar}>×</button>
      </header>
      {children}
    </dialog>,
    document.body,
  );
}

import { useEffect, useRef, useState } from 'react';

export default function useAppInstall() {
  const [installed, setInstalled] = useState(false);
  const [available, setAvailable] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const pending = useRef(null);
  const secure = window.isSecureContext === true;
  const ios = /iPad|iPhone|iPod/.test(navigator.userAgent)
    || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);

  useEffect(() => {
    const mode = window.matchMedia('(display-mode: standalone)');
    const fullscreen = window.matchMedia('(display-mode: fullscreen)');
    const sync = () => setInstalled(mode.matches || fullscreen.matches || Boolean(navigator.standalone));
    const offer = (event) => {
      event.preventDefault();
      if (!secure) return;
      pending.current = event;
      setAvailable(true);
      setMessage('');
    };
    const complete = () => {
      pending.current = null;
      setAvailable(false);
      setInstalled(true);
      setMessage('Sevens quedó instalada. Ábrela desde su ícono en la pantalla de inicio.');
    };
    sync();
    mode.addEventListener?.('change', sync);
    fullscreen.addEventListener?.('change', sync);
    window.addEventListener('beforeinstallprompt', offer);
    window.addEventListener('appinstalled', complete);
    return () => {
      mode.removeEventListener?.('change', sync);
      fullscreen.removeEventListener?.('change', sync);
      window.removeEventListener('beforeinstallprompt', offer);
      window.removeEventListener('appinstalled', complete);
    };
  }, [secure]);

  const install = async () => {
    if (busy || installed) return;
    if (!secure) {
      setMessage('Para instalar Sevens, abre la dirección HTTPS del restaurante con el certificado local instalado y sin advertencias de conexión.');
      return;
    }
    const event = pending.current;
    if (!event) {
      setMessage(ios
        ? 'En Safari, abre Compartir y elige Añadir a pantalla de inicio. Si aparece Abrir como app, actívalo. Después abre Sevens desde ese ícono.'
        : 'Chrome todavía no ofrece la instalación. Revisa su menú y busca Instalar aplicación. Si solo crea un acceso directo que abre el navegador, la instalación como app no se completó. Comprueba HTTPS, el certificado y la versión de Chrome.');
      return;
    }
    pending.current = null;
    setAvailable(false);
    setBusy(true);
    try {
      await event.prompt();
      const { outcome } = await event.userChoice;
      setMessage(outcome === 'accepted'
        ? 'Solicitud aceptada. Cuando termine la instalación, abre Sevens desde su ícono.'
        : 'Instalación cancelada. Puedes volver a intentarlo desde el menú del navegador.');
    } catch {
      setMessage('No se pudo abrir la instalación. Recarga la página e inténtalo de nuevo desde el menú del navegador.');
    } finally {
      setBusy(false);
    }
  };
  return {
    installed, busy, message, install,
    label: busy ? 'Abriendo instalación…' : secure && available ? 'Instalar app'
      : !secure ? 'Instalación requiere HTTPS' : 'Cómo instalar Sevens',
  };
}

import { useCallback, useEffect, useRef, useState } from 'react';

const fechaLocal = new Intl.DateTimeFormat('sv-SE', { timeZone: 'America/Caracas' });

export default function usePedidosAbiertos(endpoint) {
  const [seleccion, setSeleccion] = useState(null);
  const [datos, setDatos] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [lastUpdate, setLastUpdate] = useState(null);
  const [serverTime, setServerTime] = useState(null);
  const activa = useRef(null);
  // Conservar el día del servidor incluso mientras se limpia la lista al cambiar de rango.
  const hoy = fechaLocal.format(serverTime ? new Date(serverTime) : new Date());
  // Sin parámetros, el servidor cambia de día automáticamente al llegar la medianoche.
  const url = seleccion ? endpoint + '?' + new URLSearchParams(seleccion) : endpoint;

  const actualizar = useCallback(async () => {
    activa.current?.abort();
    const controller = new AbortController();
    activa.current = controller;
    const { signal } = controller;
    try {
      const response = await fetch(url, { credentials: 'include', cache: 'no-store', signal });
      const data = await response.json();
      if (signal.aborted) return;
      if (!response.ok || !data.ok) {
        setError(data.message || 'No se pudieron cargar los pedidos.');
        return;
      }
      setDatos(data);
      setServerTime(data.server_time || null);
      setLastUpdate(new Date());
      setError('');
    } catch {
      if (!signal.aborted) setError('Error de red al cargar los pedidos.');
    } finally {
      if (!signal.aborted) {
        activa.current = null;
        setLoading(false);
      }
    }
  }, [url]);

  useEffect(() => {
    setLoading(true);
    setDatos(null);
    setLastUpdate(null);
    actualizar();
    const timer = window.setInterval(() => {
      if (!activa.current && document.visibilityState === 'visible') actualizar();
    }, 15000);
    return () => {
      activa.current?.abort();
      window.clearInterval(timer);
    };
  }, [actualizar]);

  function cambiarRango({ desde, hasta }) {
    setSeleccion(desde === hoy && hasta === hoy ? null : { desde, hasta });
  }

  return {
    datos, loading, error, lastUpdate, actualizar, hoy, cambiarRango,
    esHoy: !seleccion, rango: seleccion || { desde: hoy, hasta: hoy },
  };
}

import { afterEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import useViewHistory, { clearPersistedViewStack } from '../../hooks/useViewHistory';
import ReporteFlujoBancoPage from '../ReporteFlujoBancoPage';

function Contabilidad() {
  const { activeView, goToView, goBackView } = useViewHistory('contabilidad');
  return activeView === 'contabilidad'
    ? <button onClick={() => goToView('contabilidad-flujo-banco')}>Abrir flujo</button>
    : <ReporteFlujoBancoPage onBack={goBackView} />;
}

afterEach(() => {
  vi.unstubAllGlobals();
  clearPersistedViewStack();
});

it.each([
  ['Entradas', '$10,00', 'navegador'],
  ['Salidas', '$20,00', 'navegador'],
  ['Salidas', '$20,00', 'botón'],
  ['Entradas', '$10,00', 'navegador durante la carga'],
])('%s (%s) al volver con el %s conserva banco, mes e historial', async (titulo, monto, modo) => {
  const duranteCarga = modo.endsWith('durante la carga');
  let solicitud;
  vi.stubGlobal('fetch', vi.fn(async (url, { signal }) => {
    if (duranteCarga && url.includes('/detalle/')) {
      solicitud = signal;
      await new Promise((resolve) => signal.addEventListener('abort', resolve, { once: true }));
      throw signal.reason;
    }
    const datos = url.includes('metodos-pago')
      ? { metodos_pago: [{ id: 1, nombre: 'Banco A' }, { id: 2, nombre: 'Banco B' }] }
      : url.includes('/detalle/')
        ? { movimientos: [] }
        : { dias: [{ fecha: '2025-01-03', entrada: 10, salida: 20 }], totales: {} };
    return { ok: true, json: async () => ({ ok: true, ...datos }) };
  }));
  render(<Contabilidad />);
  fireEvent.click(screen.getByText('Abrir flujo'));
  await screen.findByText('Total del mes');
  fireEvent.change(screen.getByRole('combobox'), { target: { value: '__metodo_2' } });
  fireEvent.change(screen.getByLabelText('Mes'), { target: { value: '2025-01' } });
  fireEvent.click(await screen.findByText(monto));
  await screen.findByText(new RegExp('^' + titulo + ' —'));
  if (modo.startsWith('navegador')) window.history.back();
  else fireEvent.click(screen.getByText(/Volver al resumen/));
  await screen.findByText('Banco B — 2025-01');
  if (duranteCarga) expect(solicitud.aborted).toBe(true);
  await waitFor(() => expect(window.history.state.__appView).toBe('contabilidad-flujo-banco'));
  if (titulo === 'Entradas') window.history.back();
  else fireEvent.click(screen.getByText(/Volver a Contabilidad/));
  await screen.findByText('Abrir flujo');
  await waitFor(() => expect(window.history.state.__appView).toBe('contabilidad'));
});

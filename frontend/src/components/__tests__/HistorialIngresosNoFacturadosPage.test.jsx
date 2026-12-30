import { afterEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import HistorialIngresosNoFacturadosPage from '../HistorialIngresosNoFacturadosPage';

afterEach(() => vi.unstubAllGlobals());

function simular(bloqueado = false) {
  let anulado = false;
  const historial = vi.fn();
  vi.stubGlobal('fetch', vi.fn(async (url, opciones) => {
    const respuesta = (data, ok = true) => ({ ok, json: async () => data });
    if (opciones?.method === 'POST') {
      if (bloqueado) return respuesta({ ok: false, message: 'El ingreso está conciliado. Reabre su conciliación antes de anularlo.' }, false);
      anulado = true;
      return respuesta({ ok: true });
    }
    if (url === '/api/metodos-pago/') return respuesta({ ok: true, metodos_pago: [{ id: 7, nombre: 'Banco prueba', moneda: 'USD' }] });
    historial(url);
    return respuesta({
      ok: true, total: anulado ? '0.00' : '25.00',
      ingresos: [{
        id: 4, monto: '25.00', moneda: 'USD', descripcion: 'Ingreso duplicado',
        metodo_pago_nombre: 'Banco prueba', registrado_por: 'operador', fecha_creacion: '2026-12-28T16:00:00Z',
        anulado_en: anulado ? '2026-12-30T16:00:00Z' : null,
        anulado_por: anulado ? 'autoriza' : null,
        anulacion_solicitada_por: anulado ? 'operador' : null,
        motivo_anulacion: anulado ? 'Registro duplicado' : '',
      }],
    });
  }));
  return historial;
}

function autorizar() {
  fireEvent.change(screen.getByLabelText('Motivo de anulación'), { target: { value: 'Registro duplicado' } });
  fireEvent.change(screen.getByLabelText('Usuario del superusuario'), { target: { value: 'autoriza' } });
  fireEvent.change(screen.getByLabelText('Contraseña del superusuario'), { target: { value: 'credencial-prueba' } });
  fireEvent.click(screen.getByRole('button', { name: 'Autorizar y anular' }));
}

it('anula desde el historial, conserva los filtros y presenta el registro auditado sin sumarlo al total', async () => {
  const historial = simular();
  render(<HistorialIngresosNoFacturadosPage />);
  await screen.findByRole('button', { name: 'Anular ingreso' });
  fireEvent.change(screen.getByLabelText('Cuenta'), { target: { value: '7' } });
  fireEvent.click(screen.getByRole('button', { name: 'Buscar' }));
  await waitFor(() => expect(historial).toHaveBeenLastCalledWith(expect.stringContaining('metodo_pago_id=7')));
  fireEvent.click(await screen.findByRole('button', { name: 'Anular ingreso' }));
  autorizar();
  expect(await screen.findByRole('status')).toHaveTextContent('Ingreso anulado. La autorización quedó auditada.');
  await waitFor(() => expect(screen.getByText(/total vigente/)).toHaveTextContent('total vigente $0,00'));
  expect(screen.getByText('Ingreso duplicado')).toBeVisible();
  expect(screen.getByText('Anulado', { exact: true })).toBeVisible();
  expect(screen.getByText(/Anulado el/)).toHaveTextContent('por autoriza · Solicitado por operador · Registro duplicado');
  expect(screen.queryByRole('button', { name: 'Anular ingreso' })).toBeNull();
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.getByLabelText('Cuenta')).toHaveValue('7');
  expect(historial).toHaveBeenLastCalledWith(expect.stringContaining('metodo_pago_id=7'));
  expect(fetch).toHaveBeenCalledWith('/api/contabilidad/ingresos-extra/4/anular/', expect.objectContaining({
    method: 'POST', credentials: 'include',
    body: JSON.stringify({ username: 'autoriza', password: 'credencial-prueba', motivo: 'Registro duplicado' }),
  }));
});

it('conserva el ingreso y muestra el bloqueo cuando el servidor no permite anular', async () => {
  simular(true);
  render(<HistorialIngresosNoFacturadosPage />);
  fireEvent.click(await screen.findByRole('button', { name: 'Anular ingreso' }));
  autorizar();
  expect(await screen.findByRole('alert')).toHaveTextContent('El ingreso está conciliado.');
  expect(screen.getByRole('dialog')).toBeVisible();
  expect(screen.getByLabelText('Contraseña del superusuario')).toHaveValue('');
  expect(screen.getByText(/total vigente/)).toHaveTextContent('total vigente $25,00');
  fireEvent.click(screen.getByRole('button', { name: 'Cancelar', exact: true }));
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.getByRole('button', { name: 'Anular ingreso' })).toBeVisible();
});

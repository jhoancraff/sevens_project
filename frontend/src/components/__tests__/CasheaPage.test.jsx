import { afterEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import CasheaPage from '../CasheaPage';

afterEach(() => vi.unstubAllGlobals());

it('redondea la suma de los cobros una sola vez antes de validar el depósito', async () => {
  const fetchLocal = vi.fn(async (url, opciones) => {
    let datos = { ok: true };
    if (url.includes('/pendientes/')) {
      datos = {
        ...datos,
        cuenta_cashea: { id: 1, activo: true },
        cantidad: 2,
        por_cobrar_usd: '29.19',
        pendientes: [1, 2].map((pago_id) => ({
          pago_id, fecha: '2026-12-06', monto_usd: '14.59', monto_usd_exacto: '14.594999',
        })),
      };
    } else if (url.includes('/metodos-pago/')) {
      datos.metodos_pago = [{ id: 3, nombre: 'Cuenta en bolívares', moneda: 'VES' }];
    } else if (opciones?.method === 'POST') {
      datos.message = 'Liquidación registrada';
    } else {
      datos.liquidaciones = [];
    }
    return { ok: true, json: async () => datos };
  });
  vi.stubGlobal('fetch', fetchLocal);
  render(<CasheaPage />);

  const cuenta = await screen.findByRole('combobox', { name: /Cuenta donde cayó/ });
  fireEvent.change(cuenta, { target: { value: '3' } });
  fireEvent.change(screen.getByLabelText('Bolívares depositados'), { target: { value: '27.359,24' } });
  fireEvent.change(screen.getByLabelText(/Monto financiado/), { target: { value: '29,19' } });
  fireEvent.change(screen.getByLabelText(/Total a pagar/), { target: { value: '29,19' } });
  fireEvent.click(screen.getByRole('button', { name: 'Registrar liquidación' }));

  const dialogo = screen.getByRole('dialog', { name: '¿Registrar el pago de Cashea?' });
  fireEvent.click(within(dialogo).getByRole('button', { name: 'Sí, registrar' }));

  await waitFor(() => {
    const llamada = fetchLocal.mock.calls.find(([url, opciones]) => url.endsWith('/liquidaciones/') && opciones?.method === 'POST');
    expect(llamada).toBeDefined();
    expect(JSON.parse(llamada[1].body)).toMatchObject({
      pago_ids: [1, 2], monto_financiado_reporte: '29.19', total_pagar_usd: '29.19', deposito_bs: '27359.24',
    });
  });
});

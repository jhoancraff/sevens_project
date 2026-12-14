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
  for (const casilla of screen.getAllByRole('checkbox')) fireEvent.click(casilla);
  fireEvent.change(screen.getByLabelText('Bolívares depositados'), { target: { value: '27.359,24' } });
  fireEvent.change(screen.getByLabelText(/Saldo financiado/), { target: { value: '29,19' } });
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

it('abre sin órdenes marcadas y registra el depósito solo en la orden seleccionada', async () => {
  const ordenes = [
    { pago_id: 4, fecha: '2020-01-01', orden_cashea: '209000004', cliente: 'Ana', monto_usd: '12.00' },
    { pago_id: 5, fecha: '2020-01-01', orden_cashea: '209000005', cliente: 'Luis', monto_usd: '10.00' },
  ];
  const enviarAbono = vi.fn();
  vi.stubGlobal('fetch', vi.fn(async (url, opciones = {}) => {
    let datos;
    if (opciones.method === 'POST') {
      enviarAbono(JSON.parse(opciones.body));
      ordenes[0] = { ...ordenes[0], monto_usd: '8.00', abonado_usd: '4.00', financiado_usd: '12.00' };
      datos = { message: 'Abono registrado.' };
    } else if (url.includes('/pendientes/')) {
      datos = { cuenta_cashea: { id: 1 }, pendientes: [...ordenes], cantidad: 2 };
    } else if (url.includes('/liquidaciones/')) {
      datos = { liquidaciones: [], abonos_directos: [] };
    } else {
      datos = { metodos_pago: [{ id: 6, nombre: 'Banesco', moneda: 'VES' }] };
    }
    return { ok: true, json: async () => ({ ok: true, ...datos }) };
  }));

  render(<CasheaPage isMobile={false} onBack={() => {}} />);

  const primera = await screen.findByRole('checkbox', { name: 'Seleccionar orden 209000004' });
  const segunda = screen.getByRole('checkbox', { name: 'Seleccionar orden 209000005' });
  expect(primera).not.toBeChecked();
  expect(segunda).not.toBeChecked();
  const [abonarPrimera, abonarSegunda] = screen.getAllByRole('button', { name: 'Abonar' });
  expect(abonarPrimera).toBeDisabled();

  fireEvent.click(primera);
  expect(abonarSegunda).toBeDisabled();
  fireEvent.click(abonarPrimera);
  const modal = within(screen.getByRole('dialog', { name: 'Abonar a la orden 209000004' }));
  fireEvent.change(modal.getByLabelText('Cuenta bancaria'), { target: { value: '6' } });
  fireEvent.change(modal.getByLabelText('Bolívares recibidos'), { target: { value: '1000' } });
  fireEvent.change(modal.getByLabelText('Monto aplicado a la orden ($)'), { target: { value: '4' } });
  fireEvent.change(modal.getByLabelText('Referencia bancaria'), { target: { value: '001234' } });
  fireEvent.click(modal.getByRole('button', { name: 'Registrar abono' }));

  expect(await screen.findByText('Abono registrado.')).toBeInTheDocument();
  expect(enviarAbono).toHaveBeenCalledWith(expect.objectContaining({
    action: 'registrar_abono', pago_id: 4, cuenta_destino_id: 6, monto_usd: '4', monto_bs: '1000', referencia: '001234',
  }));
  expect(await screen.findByText(/Abonado \$4[,.]00 de \$12[,.]00/)).toBeInTheDocument();
  expect(screen.getByRole('checkbox', { name: 'Seleccionar orden 209000004' })).not.toBeChecked();
});

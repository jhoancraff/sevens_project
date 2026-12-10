import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { afterEach, expect, it, vi } from 'vitest';
import NotasEntregaHistorialPage from '../NotasEntregaHistorialPage';

vi.mock('../../hooks/useExchangeRate', () => ({ default: () => 250 }));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it('pide confirmación para la nota y para cada cobro y anula solo el cobro elegido', async () => {
  const fecha = new Date().toISOString();
  const inicial = { id: 10, metodo_pago: 'Pago móvil', moneda: 'VES', monto_bs: '2000.01', fecha_pago: fecha };
  const cashea = { id: 11, metodo_pago: 'Cashea', moneda: 'USD', monto: '12', es_cashea: true, inicial_pago_id: 10, fecha_pago: fecha };
  const otro = { id: 12, metodo_pago: 'Efectivo', moneda: 'USD', monto: '5', fecha_pago: fecha };
  let nota = {
    id: 1, codigo: '00000001', estado: 'pagada', es_de_hoy: true, fecha_emision: fecha,
    total: '25', moneda: 'USD', saldo_pendiente: '0', pedidos: [20], items: [],
    pagos: [inicial, cashea, otro],
  };

  const fetchMock = vi.fn(async (url, opciones) => {
    const responder = (datos) => ({ ok: true, json: async () => ({ ok: true, ...datos }) });
    if (url.startsWith('/api/notas-entrega/?')) return responder({ notas_entrega: [nota] });
    if (url === '/api/notas-entrega/1/') return responder({ nota_entrega: nota });
    if (url === '/api/metodos-pago/') return responder({ metodos_pago: [] });
    if (url === '/api/notas-entrega/1/abonos/12/anular/' && opciones.method === 'POST') {
      nota = { ...nota, estado: 'abonada_parcial', saldo_pendiente: '5', pagos: [inicial, cashea] };
      return responder({ nota_entrega: nota, message: 'Cobro anulado correctamente.' });
    }
    throw new Error(`URL inesperada: ${url}`);
  });
  vi.stubGlobal('fetch', fetchMock);

  render(<NotasEntregaHistorialPage embedded isMobile />);
  fireEvent.click(await screen.findByRole('button', { name: 'Ver / Abonar' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Anular nota de entrega / devolución' }));
  const modalNota = screen.getByRole('dialog', { name: '¿Seguro que deseas anular la nota de entrega?' });
  expect(within(modalNota).getByText(/Se anularán el financiamiento de Cashea y la inicial/)).toBeVisible();
  fireEvent.click(within(modalNota).getByRole('button', { name: 'Cancelar' }));

  fireEvent.click(screen.getAllByRole('button', { name: 'Anular cobro' })[0]);
  const modalCobro = screen.getByRole('dialog', { name: '¿Seguro que deseas anular este cobro?' });
  expect(within(modalCobro).getByText(/También se anulará el cobro vinculado de Cashea/)).toBeVisible();
  fireEvent.click(within(modalCobro).getByRole('button', { name: 'Cancelar' }));
  expect(fetchMock.mock.calls.some(([, opciones]) => opciones?.method === 'POST')).toBe(false);

  fireEvent.click(screen.getAllByRole('button', { name: 'Anular cobro' })[2]);
  const confirmacion = screen.getByRole('dialog', { name: '¿Seguro que deseas anular este cobro?' });
  const confirmar = within(confirmacion).getByRole('button', { name: 'Sí, anular cobro' });
  expect(confirmar).toBeDisabled();
  fireEvent.change(within(confirmacion).getByLabelText('Usuario del Gerente/Supervisor'), { target: { value: 'gerente' } });
  fireEvent.change(within(confirmacion).getByLabelText('Contraseña del Gerente/Supervisor'), { target: { value: 'clave' } });
  fireEvent.click(confirmar);
  expect(await screen.findByText('Cobro anulado correctamente.')).toBeVisible();
  expect(fetchMock).toHaveBeenCalledWith('/api/notas-entrega/1/abonos/12/anular/', expect.objectContaining({ method: 'POST' }));
  expect(await screen.findAllByRole('button', { name: 'Anular cobro' })).toHaveLength(2);
});

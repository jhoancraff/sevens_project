import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import CuentasPorCobrarPage from '../CuentasPorCobrarPage';

vi.mock('../../hooks/useExchangeRate', () => ({ default: () => 100 }));

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn(async (url) => {
    let datos = { ok: true };
    if (url === '/api/cuentas-por-cobrar/') {
      datos = { ...datos, ordenes_cobro: [], cashea_por_cobrar: { cantidad: 2, total_usd: '30' } };
    } else if (url === '/api/metodos-pago/') {
      datos.metodos_pago = [
        { id: 1, nombre: 'Cashea por cobrar', moneda: 'USD', es_cashea: true },
        { id: 2, nombre: 'Banco real', moneda: 'VES', es_cashea: false },
      ];
    } else if (url.includes('/manuales/')) {
      datos = { ...datos, cuentas: [], pagina: 1, paginas: 1, cantidad: 0 };
    }
    return { ok: true, json: async () => datos };
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it('conserva el aviso de Cashea al consultar facturas y lo separa de las cuentas manuales', async () => {
  render(<CuentasPorCobrarPage onBack={vi.fn()} />);
  await screen.findByText('Cashea nos debe $30.00');
  fireEvent.change(screen.getByRole('combobox', { name: 'Reporte' }), { target: { value: 'manuales' } });
  await screen.findByText('No hay cuentas pendientes');
  expect(screen.queryByText('Cashea nos debe $30.00')).not.toBeInTheDocument();
  fireEvent.change(screen.getByRole('combobox', { name: 'Reporte' }), { target: { value: 'facturas' } });
  expect(screen.getByText('Cashea nos debe $30.00')).toBeInTheDocument();
});

it('el préstamo permite elegir un banco real y excluye Cashea', async () => {
  render(<CuentasPorCobrarPage onBack={vi.fn()} />);
  fireEvent.click(screen.getByRole('button', { name: 'Nueva cuenta por cobrar' }));
  const tipo = await screen.findByLabelText('Tipo');
  fireEvent.change(tipo, { target: { value: 'prestamo_empleado' } });
  await screen.findByRole('option', { name: 'Banco real · VES' });
  expect(screen.queryByRole('option', { name: /Cashea por cobrar/ })).not.toBeInTheDocument();
});

it('mantiene el aviso de Cashea y el flujo de cajera sin exponer la creación manual', async () => {
  render(<CuentasPorCobrarPage embedded />);
  await screen.findByText('Cashea nos debe $30.00');
  expect(screen.queryByRole('button', { name: 'Nueva cuenta por cobrar' })).not.toBeInTheDocument();
  expect(screen.queryByRole('combobox', { name: 'Reporte' })).not.toBeInTheDocument();
});

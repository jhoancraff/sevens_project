import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import CuentasPorPagarPage from '../CuentasPorPagarPage';

const tasa = vi.hoisted(() => ({ value: 100 }));
vi.mock('../../hooks/useExchangeRate', () => ({ default: () => tasa.value }));

const generales = [
  { id: 1, tipo: 'general', nombre: 'Banco acreedor', motivo: 'Préstamo bancario', referencia: 'GEN-USD',
    fecha: '2026-12-20', moneda: 'USD', monto: '100', saldo_pendiente: '80', estado_pago: 'abonada_parcial', movimientos: [] },
  { id: 25, tipo: 'general', nombre: 'Servicios pendientes', motivo: 'Contrato de mantenimiento', referencia: 'GEN-BS',
    fecha: '2026-12-20', moneda: 'VES', monto: '2000', saldo_pendiente: '2000', estado_pago: 'pendiente', movimientos: [] },
];

beforeEach(() => {
  tasa.value = 100;
  sessionStorage.clear();
  vi.stubGlobal('fetch', vi.fn(async (url) => {
    let data = { ok: true };
    if (url === '/api/metodos-pago/') data.metodos_pago = [];
    else if (url.includes('/manuales/')) {
      const query = new URL(url, 'http://localhost').searchParams;
      const cuentas = query.has('cuenta_id') ? generales.filter((c) => String(c.id) === query.get('cuenta_id')) : generales;
      data = { ok: true, cuentas, pagina: 1, paginas: 1, cantidad: cuentas.length };
    } else if (url.startsWith('/api/cuentas-por-pagar/')) {
      data.compras = url.includes('estado=pagadas') ? [] : [
        { id: 1, tipo: 'compra', proveedor_nombre: 'Proveedor compra', total: '200', saldo_pendiente: '100', saldo_pendiente_bs: '10000', estado_pago: 'abonada_parcial' },
        { id: 1, tipo: 'gasto', categoria_nombre: 'Servicios', descripcion: 'Luz', monto: '60', saldo_pendiente: '50', saldo_pendiente_bs: '5000', estado_pago: 'abonada_parcial' },
      ];
      data.cuentas_generales = url.includes('estado=pagadas') ? [] : generales;
    }
    return { ok: true, json: async () => data };
  }));
});

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it('suma compras, gastos y generales y permite filtrar por generales', async () => {
  render(<CuentasPorPagarPage isMobile onBack={vi.fn()} />);
  await screen.findByText('$250.00');
  expect(screen.getByText(/Incluye cuentas generales: \$80.00/)).toHaveTextContent('tasa BCV 100');
  expect(screen.getByText('4 cuentas')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Generales', exact: true }));
  expect(screen.getByText('$100.00', { selector: 'div' })).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /Proveedor compra/ })).not.toBeInTheDocument();
  fireEvent.change(screen.getByLabelText('Buscar cuenta'), { target: { value: 'mantenimiento' } });
  expect(screen.getByRole('button', { name: /Servicios pendientes/ })).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /Banco acreedor/ })).not.toBeInTheDocument();
});

it('abre la cuenta general exacta con su historial, sin consultar compras o gastos', async () => {
  render(<CuentasPorPagarPage onBack={vi.fn()} />);
  fireEvent.click(await screen.findByRole('button', { name: /Servicios pendientes/ }));
  expect(screen.getByRole('tab', { name: 'Cuentas generales' })).toHaveAttribute('aria-selected', 'true');
  await waitFor(() => expect(screen.getByRole('button', {
    name: 'Historial de desembolsos y abonos de Servicios pendientes',
  })).toHaveAttribute('aria-expanded', 'true'));
  expect(fetch).toHaveBeenCalledWith(expect.stringContaining('cuenta_id=25'), expect.any(Object));
  expect(fetch.mock.calls.some(([url]) => url.includes('/api/admin/compras/') || url.includes('/api/admin/gastos/'))).toBe(false);
  fireEvent.click(screen.getByRole('button', { name: 'Ver todas las cuentas' }));
  await screen.findByText('Banco acreedor');
});

it('mantiene los bolívares visibles cuando falta tasa BCV', async () => {
  tasa.value = null;
  render(<CuentasPorPagarPage isMobile onBack={vi.fn()} />);
  await screen.findByText('$230.00');
  expect(screen.getByText(/pendientes de convertir a USD/)).toBeInTheDocument();
  expect(screen.getAllByText('Sin tasa BCV')).toHaveLength(2);
  expect(screen.queryByText(/Infinity|NaN/)).not.toBeInTheDocument();
});

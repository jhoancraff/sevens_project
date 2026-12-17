import { afterEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import InicioDashboard from '../InicioDashboard';

const serie = Array.from({ length: 24 }, (_, hora) => ({
  ventas: hora === 12 ? '60.00' : '0',
  pedidos: hora === 12 ? 3 : 0,
  tickets: hora === 12 ? 2 : 0,
}));
const resumen = {
  ok: true,
  desde: '2026-12-16',
  hasta: '2026-12-16',
  actualizado: '2026-12-17T14:05:00-04:00',
  actual: { ventas: '60', pedidos: 3, tickets: 2, serie },
  anterior: { ventas: '0', pedidos: 0, tickets: 0, serie },
  referencia: serie,
  mesas: { ocupadas: 2, total: 10 },
  pagos: [{ nombre: 'Débito', monto: '40' }],
  productos: [{ nombre: 'Papas', producto_id: 1, unidades: 8 }],
  alertas: [{ id: 6, nombre: 'Yuca', stock_actual: '2000.00', unidad_medida: 'g' }],
};
const respuesta = async () => ({ ok: true, json: async () => resumen });
afterEach(() => vi.unstubAllGlobals());

it('separa ventas y pagos, calcula el promedio por nota y abre las vistas correspondientes', async () => {
  vi.stubGlobal('fetch', vi.fn(respuesta));
  const onNavigate = vi.fn();
  const onPeriodo = vi.fn();
  const onNuevoPedido = vi.fn();
  render(<InicioDashboard nombre="Ana" periodo="ayer" {...{ onNavigate, onPeriodo, onNuevoPedido }} />);
  expect(await screen.findByText('$60,00')).toBeVisible();
  expect(screen.getByText('$30,00')).toBeVisible();
  expect(screen.getAllByText('$40,00')[0]).toBeVisible();
  expect(screen.getByText('Quedan 2 kg')).toBeVisible();
  expect(screen.getByText('Papas')).toBeVisible();
  const rango = { desde: resumen.desde, hasta: resumen.hasta };
  fireEvent.click(screen.getByText('Ventas del día'));
  expect(onNavigate).toHaveBeenCalledWith('contabilidad-ventas-dia', rango);
  fireEvent.click(screen.getByText('Ver reporte'));
  expect(onNavigate).toHaveBeenCalledWith('movimiento-productos', rango);
  for (const [texto, vista] of [
    ['Mesas ocupadas', 'mesas-atendidas'],
    ['Ver inventario', 'admin-ingredients-stock-minimo'],
    ['Yuca', 'admin-ingredients-edit:6'],
    ['Inventario', 'admin-ingredients'],
    ['Flujo bancario', 'contabilidad-flujo-banco'],
    ['Cargar compra', 'admin-ingredients-compras-borrador'],
    ['Registrar gasto', 'gastos-operativos'],
    ['Cuadre de caja', 'contabilidad-cuadre-caja'],
  ]) {
    fireEvent.click(screen.getByText(texto));
    expect(onNavigate).toHaveBeenLastCalledWith(vista);
  }
  fireEvent.click(screen.getByText('Nuevo pedido'));
  expect(onNuevoPedido).toHaveBeenCalledOnce();
  fireEvent.change(screen.getByLabelText('Período'), { target: { value: 'mes' } });
  expect(onPeriodo).toHaveBeenCalledWith('mes');
});

it('cancela el período anterior y actualiza al volver a la pestaña', async () => {
  const fetcher = vi.fn(respuesta).mockImplementationOnce(() => new Promise(() => {}));
  vi.stubGlobal('fetch', fetcher);
  const { rerender } = render(<InicioDashboard periodo="hoy" />);
  rerender(<InicioDashboard periodo="ayer" />);
  expect(fetcher.mock.calls[0][1].signal.aborted).toBe(true);
  await screen.findByText('Papas');
  fireEvent(document, new Event('visibilitychange'));
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(3));
  expect(fetcher.mock.calls[2][0]).toBe('/api/admin/reportes/inicio/?periodo=ayer');
});

it('permite reintentar y muestra un período sin movimientos', async () => {
  vi.stubGlobal(
    'fetch',
    vi
      .fn()
      .mockRejectedValueOnce(new Error('red'))
      .mockResolvedValue({
        ok: true,
        json: async () => ({
          ...resumen,
          actual: resumen.anterior,
          pagos: [],
          productos: [],
          alertas: [],
          mesas: { total: 0, ocupadas: 0 },
        }),
      }),
  );
  render(<InicioDashboard periodo="hoy" />);
  fireEvent.click(await screen.findByText('Reintentar'));
  expect(await screen.findByText('Sin alertas de stock mínimo.')).toBeVisible();
  expect(screen.getByText('Sin pagos completados en este período.')).toBeVisible();
  expect(screen.getByText('Sin productos vendidos en este período.')).toBeVisible();
});

import { afterEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import AnalystInventarioMovimientosPage from '../AnalystInventarioMovimientosPage';
import { evaluarAdelanto, nuevaSeleccionAdelanto } from '../SelectorAdelantoCompra';

afterEach(() => vi.unstubAllGlobals());

it('convierte el adelanto con la tasa pactada y calcula el saldo en céntimos', () => {
  expect(evaluarAdelanto(nuevaSeleccionAdelanto(), 'Proveedor', 'VES', '2000').error).toMatch(/Indica si/);
  const seleccionado = { opcion: 'si', registro: { id: 8, moneda: 'USD', importe: '10' }, tasa: '' };
  expect(evaluarAdelanto(seleccionado, 'Proveedor', 'VES', '2000').error).toMatch(/tasa pactada/);
  const aplicado = evaluarAdelanto({ ...seleccionado, tasa: '126.7893' }, 'Proveedor', 'VES', '2000');
  expect(aplicado.payload).toEqual({ tiene_adelanto: true, adelanto_id: 8, tasa_adelanto: '126.7893' });
  expect(aplicado.saldo).toBe('Bs 732,11');
});

it('carga el detalle al abrir la tarjeta y permite consultar el pedido', async () => {
  const item = {
    id: 4, nombre: 'Harina', origen: 'ingrediente', unidad: 'g', inicial: '2', entradas: '6',
    salidas: '1', ajustes: '0', bajas: '0', final: '7', actual: '7', neto: '5', movimientos_filtrados: 1,
  };
  const fetch = vi.fn((url) => {
    const data = url.includes('solo_resumen') ? { resumen: [item], total_movimientos: 1 }
      : url.includes('/origen/pedido/9/') ? { pedido: { id: 9, total: '12',
        productos: [{ cantidad: 1, producto: 'Hamburguesa', subtotal: '12' }], notas_entrega: [], facturas: [] } }
      : { paginas: 1, movimientos: [{ movimiento_id: 1, tipo: 'salida', tipo_label: 'Salida',
        delta: '-1', fecha: new Date().toISOString(), documento: { tipo: 'pedido', id: 9, etiqueta: 'Pedido #9' } }] };
    return Promise.resolve({ ok: true, json: async () => ({ ok: true, ...data }) });
  });
  vi.stubGlobal('fetch', fetch);
  render(<AnalystInventarioMovimientosPage isMobile onBack={vi.fn()} />);
  const tarjeta = await screen.findByRole('article', { name: 'Harina' });
  expect(fetch).toHaveBeenCalledTimes(1);
  fireEvent.click(within(tarjeta).getByRole('button', { name: 'Ver movimientos (1)' }));
  const tabla = await within(tarjeta).findByRole('table', { name: 'Movimientos de Harina' });
  expect(fetch.mock.calls[1][0]).toContain('articulo_id=4');
  fireEvent.click(within(tabla).getByRole('button', { name: 'Pedido #9' }));
  const modal = await screen.findByRole('dialog', { name: 'Pedido #9' });
  expect(await within(modal).findByText(/Hamburguesa/)).toBeInTheDocument();
});

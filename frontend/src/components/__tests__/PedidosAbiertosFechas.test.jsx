import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import MesasAtendidasPage from '../MesasAtendidasPage';
import DeliveryPage from '../DeliveryPage';

vi.mock('../../hooks/useExchangeRate', () => ({ default: () => null }));

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const casos = [
  { nombre: 'mesas', Page: MesasAtendidasPage, endpoint: '/api/pedidos/mesas-atendidas/', clave: 'mesas', tarjeta: /Mesa 7/ },
  { nombre: 'delivery', Page: DeliveryPage, endpoint: '/api/pedidos/delivery/', clave: 'pedidos_delivery', tarjeta: /Cliente prueba/ },
];

function grupo(fecha, id, cliente) {
  return {
    mesa_id: 7, mesa_numero: 7, grupo_id: 7, cliente_nombre: 'Cliente prueba',
    fecha, estado: 'abierta', tipo_pedido: 'delivery', total: '10.00',
    pedidos: [{ id, cliente, estado: 'entregado', total: '10.00', detalles: [] }],
  };
}

function responder(caso, grupos = []) {
  return { ok: true, json: async () => ({
    ok: true, server_time: '2026-12-30T02:00:00Z', todas_las_mesas: true, [caso.clave]: grupos,
  }) };
}

describe.each(casos)('Filtro de fechas en $nombre', (caso) => {
  it('usa el día de Caracas, consulta ayer y vuelve a hoy sin parámetros', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => responder(caso)));
    render(<caso.Page canGestionarItems />);
    await waitFor(() => expect(screen.getByLabelText(/^Desde:/)).toHaveValue('2026-12-29'));
    expect(screen.getByLabelText(/^Hasta:/)).toHaveAttribute('max', '2026-12-29');
    fireEvent.click(screen.getByRole('button', { name: 'Ayer' }));
    await waitFor(() => expect(fetch).toHaveBeenCalledWith(
      `${caso.endpoint}?desde=2026-12-28&hasta=2026-12-28`, expect.any(Object),
    ));
    expect(await screen.findByText(/No hay .*en este rango/)).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Hoy' }));
    await waitFor(() => expect(fetch).toHaveBeenLastCalledWith(caso.endpoint, expect.any(Object)));
  });

  it('permite un rango personalizado y abre por separado la misma cuenta de distintos días', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url) => responder(caso, String(url).includes('?') ? [
      grupo('2026-12-28', 11, 'Anterior'), grupo('2026-12-29', 12, 'Actual'),
    ] : [])));
    render(<caso.Page canGestionarItems />);
    await waitFor(() => expect(screen.getByLabelText(/^Desde:/)).toHaveValue('2026-12-29'));
    fireEvent.change(screen.getByLabelText(/^Desde:/), { target: { value: '2026-12-28' } });
    const tarjetas = await screen.findAllByRole('button', { name: caso.tarjeta });
    expect(tarjetas).toHaveLength(2);
    expect(screen.getByLabelText(/^Hasta:/)).toHaveValue('2026-12-29');
    expect(screen.getByText('28/12/2026')).toBeVisible();
    expect(screen.getByText('29/12/2026')).toBeVisible();
    fireEvent.click(tarjetas[0]);
    expect(screen.getByText(/Pedido #11/)).toBeVisible();
    expect(screen.queryByText(/Pedido #12/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Volver' }));
    fireEvent.click(screen.getAllByRole('button', { name: caso.tarjeta })[1]);
    expect(screen.getByText(/Pedido #12/)).toBeVisible();
    expect(screen.queryByText(/Pedido #11/)).toBeNull();
  });

  it('oculta el filtro para meseros', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => responder(caso)));
    render(<caso.Page />);
    await screen.findByText(/No hay .*hoy/);
    expect(screen.queryByLabelText(/^Desde:/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Ayer' })).toBeNull();
  });

  it('descarta una respuesta atrasada al cambiar de rango y conserva el filtro al actualizar', async () => {
    let terminarAnterior;
    vi.stubGlobal('fetch', vi.fn(async (url) => {
      if (!String(url).startsWith(caso.endpoint)) return responder(caso);
      if (!String(url).includes('?')) return responder(caso);
      if (String(url).includes('desde=2026-12-28')) {
        return new Promise((resolve) => { terminarAnterior = resolve; });
      }
      return responder(caso, [grupo('2026-12-29', 12, 'Actual')]);
    }));
    render(<caso.Page canGestionarItems />);
    await waitFor(() => expect(screen.getByLabelText(/^Desde:/)).toHaveValue('2026-12-29'));
    fireEvent.click(screen.getByRole('button', { name: 'Ayer' }));
    await waitFor(() => expect(terminarAnterior).toBeTypeOf('function'));
    fireEvent.click(screen.getByRole('button', { name: 'Últimos 7 días' }));
    await screen.findByRole('button', { name: caso.tarjeta });
    await act(async () => terminarAnterior(responder(caso, [grupo('2026-12-28', 11, 'Anterior')])));
    expect(screen.queryByText('28/12/2026')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Actualizar' }));
    await waitFor(() => expect(fetch).toHaveBeenLastCalledWith(
      `${caso.endpoint}?desde=2026-12-23&hasta=2026-12-29`, expect.any(Object),
    ));
  });
});

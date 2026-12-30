import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import CancelarPedidoPendiente from '../CancelarPedidoPendiente';
import MesasAtendidasPage from '../MesasAtendidasPage';
import DeliveryPage from '../DeliveryPage';

vi.mock('../../hooks/useExchangeRate', () => ({ default: () => null }));

afterEach(() => vi.unstubAllGlobals());

const casos = [
  { nombre: 'mesas', Page: MesasAtendidasPage, endpoint: '/api/pedidos/mesas-atendidas/', clave: 'mesas', tarjeta: /Mesa 7/, tipo: 'local' },
  { nombre: 'delivery', Page: DeliveryPage, endpoint: '/api/pedidos/delivery/', clave: 'pedidos_delivery', tarjeta: /Cliente prueba/, tipo: 'delivery' },
  { nombre: 'para llevar', Page: DeliveryPage, endpoint: '/api/pedidos/delivery/', clave: 'pedidos_delivery', tarjeta: /Cliente prueba/, tipo: 'llevar' },
];

function respuesta(datos, status = 200) {
  return { ok: status < 400, status, json: async () => datos };
}

function simular(caso, { conflicto = false, enviados = false } = {}) {
  let cancelado = false;
  const pedidos = [
    { id: 11, cliente: 'Cliente prueba', estado: enviados ? 'en_preparacion' : 'pendiente', impreso: enviados },
    { id: 12, cliente: 'Cliente prueba', estado: 'entregado', impreso: true },
    { id: 13, cliente: 'Cliente prueba', estado: 'pendiente', impreso: true },
  ].map((p) => ({ ...p, tipo_pedido: caso.tipo, total: '10.00', detalles: [] }));
  vi.stubGlobal('fetch', vi.fn(async (url, opciones) => {
    if (opciones?.method === 'POST') {
      if (conflicto) return respuesta({ ok: false, message: 'El pedido ya no está pendiente de enviar.' }, 409);
      cancelado = true;
      return respuesta({ ok: true });
    }
    if (!String(url).startsWith(caso.endpoint)) return respuesta({ ok: true, meseros: [] });
    return respuesta({
      ok: true, server_time: '2026-12-30T12:00:00Z', todas_las_mesas: true,
      [caso.clave]: [{
        mesa_id: 7, mesa_numero: 7, grupo_id: 7, cliente_nombre: 'Cliente prueba',
        estado: 'abierta', tipo_pedido: caso.tipo, total: '30.00',
        pedidos: pedidos.filter((p) => !cancelado || p.id !== 11),
      }],
    });
  }));
}

describe.each(casos)('Cancelar sin comandar en $nombre', (caso) => {
  it('pide confirmación, permite volver y actualiza la cuenta al anular', async () => {
    simular(caso);
    render(<caso.Page />);
    fireEvent.click(await screen.findByRole('button', { name: caso.tarjeta }));
    expect(screen.getAllByRole('button', { name: 'Cancelar pedido' })).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: 'Cancelar pedido' }));
    const dialogo = screen.getByRole('dialog', { name: 'Cancelar pedido' });
    expect(within(dialogo).getByText(/pedido #11 quedará cancelado/)).toBeVisible();
    expect(fetch.mock.calls.filter(([, opciones]) => opciones?.method === 'POST')).toHaveLength(0);
    fireEvent.click(within(dialogo).getByRole('button', { name: 'Cancelar', exact: true }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.getByText('Pedido #11')).toBeVisible();

    fireEvent.click(screen.getByRole('button', { name: 'Cancelar pedido' }));
    fireEvent.click(screen.getByRole('button', { name: 'Sí, cancelar pedido' }));
    await waitFor(() => expect(fetch).toHaveBeenCalledWith('/api/pedidos/11/estado/', expect.objectContaining({
      method: 'POST', credentials: 'include',
      body: JSON.stringify({ estado: 'cancelado', solo_pendiente: true }),
    })));
    await waitFor(() => expect(screen.queryByText('Pedido #11')).toBeNull());
    expect(screen.getByText('Pedido #12')).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Cancelar pedido' })).toBeNull();
  });

  it('oculta el botón de pedidos ya enviados, incluso con productos pendientes', async () => {
    simular(caso, { enviados: true });
    render(<caso.Page canGestionarItems />);
    fireEvent.click(await screen.findByRole('button', { name: caso.tarjeta }));
    expect(screen.queryByRole('button', { name: 'Cancelar pedido' })).toBeNull();
  });

  it('presenta el rechazo del servidor si el pedido fue comandado desde otra sesión', async () => {
    simular(caso, { conflicto: true });
    render(<caso.Page canGestionarItems />);
    fireEvent.click(await screen.findByRole('button', { name: caso.tarjeta }));
    fireEvent.click(screen.getByRole('button', { name: 'Cancelar pedido' }));
    fireEvent.click(screen.getByRole('button', { name: 'Sí, cancelar pedido' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('El pedido ya no está pendiente de enviar.');
    expect(screen.getByText('Pedido #11')).toBeVisible();
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});

it('evita solicitudes duplicadas y bloquea el diálogo mientras se anula', async () => {
  let completar;
  vi.stubGlobal('fetch', vi.fn(() => new Promise((resolve) => { completar = resolve; })));
  const actualizar = vi.fn();
  document.cookie = 'csrftoken=prueba_csrf';
  render(<CancelarPedidoPendiente pedidoId={11} onCancelado={actualizar} />);
  fireEvent.click(screen.getByRole('button', { name: 'Cancelar pedido' }));
  const confirmar = screen.getByRole('button', { name: 'Sí, cancelar pedido' });
  fireEvent.click(confirmar);
  fireEvent.click(confirmar);
  expect(fetch).toHaveBeenCalledTimes(1);
  expect(screen.getByRole('button', { name: 'Procesando...' })).toBeDisabled();
  expect(within(screen.getByRole('dialog')).getByRole('button', { name: 'Cancelar', exact: true })).toBeDisabled();
  expect(fetch).toHaveBeenCalledWith('/api/pedidos/11/estado/', expect.objectContaining({
    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': 'prueba_csrf' },
  }));
  await act(async () => completar(respuesta({ ok: true })));
  expect(actualizar).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole('dialog')).toBeNull();
  document.cookie = 'csrftoken=; max-age=0';
});

it('informa un error de red y permite reintentar', async () => {
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('sin conexión')));
  const actualizar = vi.fn();
  render(<CancelarPedidoPendiente pedidoId={11} onCancelado={actualizar} />);
  fireEvent.click(screen.getByRole('button', { name: 'Cancelar pedido' }));
  fireEvent.click(screen.getByRole('button', { name: 'Sí, cancelar pedido' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Revisa el estado del pedido.');
  expect(actualizar).not.toHaveBeenCalled();
  expect(screen.getByRole('button', { name: 'Cancelar pedido' })).toBeEnabled();
});

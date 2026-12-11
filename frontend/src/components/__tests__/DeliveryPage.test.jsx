import { afterEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import DeliveryPage from '../DeliveryPage';

const pedidos = [{
  grupo_id: 12,
  cliente_nombre: 'Cliente de prueba',
  tipo_pedido: 'delivery',
  total: '10.00',
  pedidos: [{
    id: 12,
    tipo_pedido: 'delivery',
    estado: 'pendiente',
    total: '10.00',
    detalles: [
      { id: 21, producto_nombre: 'Carne', cantidad: 1, subtotal: '8.00' },
      { id: 22, producto_nombre: 'Agua', cantidad: 1, subtotal: '2.00' },
    ],
  }],
}];

vi.mock('../../hooks/useExchangeRate', () => ({ default: () => null }));

afterEach(() => vi.unstubAllGlobals());

function cargarPedidos() {
  vi.stubGlobal('fetch', vi.fn(async () => ({
    ok: true,
    json: async () => ({ ok: true, pedidos_delivery: pedidos }),
  })));
}

it('presenta el listado personal y permite preparar, editar o agregar una ronda', async () => {
  cargarPedidos();
  const agregarRonda = vi.fn();
  render(<DeliveryPage misPedidos onAddRoundToDelivery={agregarRonda} onEditOrder={vi.fn()} />);

  expect(screen.getByRole('heading', { name: 'Mis pedidos para llevar y delivery' })).toBeVisible();
  fireEvent.click(await screen.findByRole('button', { name: /Cliente de prueba/ }));
  expect(screen.getByRole('button', { name: 'Iniciar preparación' })).toBeVisible();
  expect(screen.getByRole('button', { name: 'Editar pedido' })).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Quitar item' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Agregar ronda' }));
  expect(agregarRonda).toHaveBeenCalledWith(expect.objectContaining({ grupoPedidoId: 12, tipoPedido: 'delivery' }));
});

it('conserva el ajuste de ítems para caja y administración', async () => {
  cargarPedidos();
  render(<DeliveryPage canGestionarItems />);

  expect(screen.getByRole('heading', { name: 'Pedidos para llevar y delivery' })).toBeVisible();
  fireEvent.click(await screen.findByRole('button', { name: /Cliente de prueba/ }));
  expect(screen.getAllByRole('button', { name: 'Quitar item' })).toHaveLength(2);
});

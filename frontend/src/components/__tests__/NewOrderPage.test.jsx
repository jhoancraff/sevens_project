import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import NewOrderPage from '../NewOrderPage';

afterEach(() => vi.unstubAllGlobals());

it('muestra los productos en el carrito móvil y registra el pedido desde allí', async () => {
  vi.stubGlobal('matchMedia', () => ({
    matches: true,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  const registrarPedido = vi.fn();
  vi.stubGlobal('fetch', vi.fn(async (url, options) => {
    if (url === '/api/pedidos/' && options?.method === 'POST') {
      registrarPedido(JSON.parse(options.body));
      return { ok: true, json: async () => ({ ok: true, pedido: { id: 100, items: 2, total: '7.00' } }) };
    }
    return { ok: true, json: async () => ({ ok: true, tasa: 100 }) };
  }));
  const products = [
    { id: 31, nombre: 'Frappé de mora', categoria_nombre: 'Bebidas frías', precio_venta: '3.00' },
    { id: 32, nombre: 'Frappé de parchita', categoria_nombre: 'Bebidas frías', precio_venta: '4.00' },
  ];
  const onSubmitSuccess = vi.fn();
  render(
    <NewOrderPage
      isMobile
      mesas={[{ id: 1, numero: 1 }]}
      products={products}
      initialMesaId={1}
      initialCliente="Cliente de prueba"
      waiterName="Mesero"
      onSubmitSuccess={onSubmitSuccess}
    />
  );

  fireEvent.change(screen.getByPlaceholderText('Buscar plato o bebida...'), { target: { value: 'frappé' } });
  fireEvent.click(screen.getByRole('button', { name: 'Agregar Frappé de mora al pedido' }));
  fireEvent.click(screen.getByRole('button', { name: 'Agregar Frappé de parchita al pedido' }));
  fireEvent.click(screen.getByRole('button', { name: 'Ver detalle del pedido (2 platos)' }));

  const carrito = within(screen.getByRole('dialog', { name: 'Pedido actual' }));
  expect(carrito.getByText('Frappé de mora')).toBeVisible();
  expect(carrito.getByText('Frappé de parchita')).toBeVisible();
  expect(carrito.getByText('$7.00')).toBeVisible();
  fireEvent.click(carrito.getByRole('button', { name: 'Registrar pedido' }));

  await waitFor(() => expect(onSubmitSuccess).toHaveBeenCalledWith(100, 1, 'local', undefined));
  expect(registrarPedido).toHaveBeenCalledWith(expect.objectContaining({
    items: [
      expect.objectContaining({ product_id: 31, cantidad: 1 }),
      expect.objectContaining({ product_id: 32, cantidad: 1 }),
    ],
  }));
});

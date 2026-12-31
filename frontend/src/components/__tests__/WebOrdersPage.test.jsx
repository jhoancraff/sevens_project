import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import WebOrdersPage from '../WebOrdersPage';
import { ThemeProvider } from '../../context/ThemeContext';

const order = {
  id: 1, referencia: 'SEV-W000001', tipo_pedido: 'llevar', estado: 'pendiente',
  fecha: '2026-12-31T16:22:13Z', nombre: 'Cliente', apellido: 'Prueba', cedula: '12345678',
  telefono: '04000000000', subtotal: '49.00', detalle: [
    { product_id: 273, nombre: 'COMPARTE SEVEN', cantidad: 1, subtotal: '49.00' },
  ],
};
const packs = [{ id: 1, nombre: 'KIT DE CONTENEDOR PARA LLEVAR', precio: '1.50' },
  { id: 2, nombre: 'CONTENEDOR TRANSPARENTE GRANDE', precio: '1.25' }];
let fetchMock, clipboard;
beforeEach(() => {
  localStorage.clear();
  clipboard = { writeText: vi.fn().mockResolvedValue(undefined) };
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: clipboard });
});
afterEach(() => { vi.unstubAllGlobals(); localStorage.clear(); });

function setup(s = order) {
  let current = { ...s };
  fetchMock = vi.fn(async (_url, config) => {
    if (config?.method === 'POST') {
      const payload = JSON.parse(config.body);
      if (payload.accion === 'cotizar') {
        current = { ...current, estado: 'cotizada', cotizacion: {
          empaques: payload.empaques, sin_empaques: payload.sin_empaques, total: '52.75', total_bs: '50153.14', tasa_bcv: '950.7704', fecha_tasa_bcv: '2026-12-31', detalle: [],
        } };
      }
      return { ok: true, json: async () => ({ ok: true }) };
    }
    return { ok: true, json: async () => ({ solicitudes: [current], empaques: packs, metodos_pago: [{ id: 7, nombre: 'Pago móvil prueba', tipo: 'pago_movil', moneda: 'VES', titular: 'Comercio prueba', banco: 'Banco prueba', documento: 'J-00000000-0', telefono: '04000000001', activo: true }], mesas: [{ id: 5, numero: 5, estado: 'Disponible' }] }) };
  });
  vi.stubGlobal('fetch', fetchMock);
  render(<ThemeProvider><WebOrdersPage onBack={vi.fn()} /></ThemeProvider>);
}

it('renders the live order and switches Seven theme, with individual clipboard feedback', async () => {
  setup();
  fireEvent.click(await screen.findByRole('button', { name: order.referencia }));
  expect(screen.getByText('Pendiente')).toBeInTheDocument();
  expect(screen.getByText(/COMPARTE SEVEN/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Copiar cédula' }));
  await screen.findByText('Copiado');
  expect(clipboard.writeText).toHaveBeenCalledWith(order.cedula);
  fireEvent.click(screen.getByRole('button', { name: 'Copiar nombre' }));
  await waitFor(() => expect(clipboard.writeText).toHaveBeenCalledWith('Cliente Prueba'));
  fireEvent.click(screen.getByRole('button', { name: 'Copiar teléfono' }));
  await waitFor(() => expect(clipboard.writeText).toHaveBeenCalledWith(order.telefono));
  fireEvent.click(screen.getByRole('button', { name: 'Cambiar a modo claro' }));
  expect(document.documentElement).toHaveAttribute('data-theme', 'light');
  fireEvent.click(screen.getByRole('button', { name: 'Cambiar a modo oscuro' }));
  expect(document.documentElement).toHaveAttribute('data-theme', 'dark');
});

it('adds real packaging, changes quantities, removes a row and submits the quote', async () => {
  setup();
  fireEvent.click(await screen.findByRole('button', { name: order.referencia }));
  const select = await screen.findByRole('combobox', { name: 'Seleccionar empaque' });
  for (const p of packs) {
    fireEvent.change(select, { target: { value: String(p.id) } });
    fireEvent.click(screen.getByRole('button', { name: 'Agregar' }));
  }
  const input = screen.getByRole('spinbutton', { name: 'Cantidad de ' + packs[0].nombre });
  fireEvent.click(screen.getByRole('button', { name: 'Aumentar cantidad de ' + packs[0].nombre }));
  expect(input).toHaveValue(2);
  fireEvent.click(screen.getByRole('button', { name: 'Reducir cantidad de ' + packs[0].nombre }));
  expect(input).toHaveValue(1);
  fireEvent.change(input, { target: { value: '3' } });
  expect(input).toHaveValue(3);
  fireEvent.click(screen.getByRole('button', { name: 'Quitar ' + packs[1].nombre }));
  expect(screen.queryByRole('spinbutton', { name: 'Cantidad de ' + packs[1].nombre })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Calcular precio final' }));
  await screen.findByText('Precio final calculado:');
  expect(screen.getByText('Bs. 50.153,14')).toBeInTheDocument();
  expect(screen.getByText('Tasa BCV: 950,7704 Bs/USD')).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText('Método de pago'), { target: { value: '7' } });
  expect(decodeURIComponent(screen.getByRole('link', { name: 'Contactar cliente por WhatsApp' }).href)).toContain('50.153,14');
  const [, config] = fetchMock.mock.calls.find(([, options]) => options?.method === 'POST');
  expect(JSON.parse(config.body)).toMatchObject({ accion: 'cotizar', empaques: [{ product_id: 1, cantidad: 3 }], sin_empaques: false });
  expect(screen.getByRole('button', { name: 'Aceptar y crear pedido en Seven' })).toBeDisabled();
  fireEvent.click(screen.getByLabelText('El cliente confirmó el pedido y el precio final'));
  expect(screen.getByRole('button', { name: 'Aceptar y crear pedido en Seven' })).toBeEnabled();
}, 20000);

it('disables packaging when no packaging is confirmed and preserves local order mode', async () => {
  setup();
  fireEvent.click(await screen.findByRole('button', { name: order.referencia }));
  const select = await screen.findByRole('combobox', { name: 'Seleccionar empaque' });
  fireEvent.change(select, { target: { value: '1' } });
  fireEvent.click(screen.getByRole('button', { name: 'Agregar' }));
  fireEvent.click(screen.getByLabelText('Confirmo que no requiere empaques'));
  expect(select).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Agregar' })).toBeDisabled();
  expect(screen.queryByRole('spinbutton')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Calcular precio final' }));
  await screen.findByText('Precio final calculado:');
  expect(screen.getByText('Bs. 50.153,14')).toBeInTheDocument();
  expect(screen.getByText('Tasa BCV: 950,7704 Bs/USD')).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText('Método de pago'), { target: { value: '7' } });
  expect(decodeURIComponent(screen.getByRole('link', { name: 'Contactar cliente por WhatsApp' }).href)).toContain('50.153,14');
  const [, config] = fetchMock.mock.calls.find(([, options]) => options?.method === 'POST');
  expect(JSON.parse(config.body)).toMatchObject({ accion: 'cotizar', empaques: [], sin_empaques: true });
});

it('shows table assignment instead of packaging for dine-in', async () => {
  setup({ ...order, tipo_pedido: 'local' });
  fireEvent.click(await screen.findByRole('button', { name: order.referencia }));
  const table = await screen.findByLabelText('Asignar mesa antes de aceptar');
  expect(screen.queryByText('Empaques reales de inventario')).not.toBeInTheDocument();
  fireEvent.change(table, { target: { value: '5' } });
  fireEvent.click(screen.getByRole('button', { name: 'Calcular precio final' }));
  await screen.findByText('Precio final calculado:');
  expect(screen.getByText('Bs. 50.153,14')).toBeInTheDocument();
  expect(screen.getByText('Tasa BCV: 950,7704 Bs/USD')).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText('Método de pago'), { target: { value: '7' } });
  expect(decodeURIComponent(screen.getByRole('link', { name: 'Contactar cliente por WhatsApp' }).href)).toContain('50.153,14');
  const [, config] = fetchMock.mock.calls.find(([, options]) => options?.method === 'POST');
  expect(JSON.parse(config.body)).toMatchObject({ accion: 'cotizar', mesa_id: '5', empaques: [] });
});







it('starts collapsed, expands and preserves packaging edits when collapsed again', async () => {
  setup();
  const toggle = await screen.findByRole('button', { name: order.referencia });
  expect(toggle).toHaveAttribute('aria-expanded', 'false');
  expect(screen.queryByRole('heading', { name: 'Datos del cliente' })).not.toBeInTheDocument();
  expect(screen.getByText('Pendiente')).not.toBeVisible();
  fireEvent.click(toggle);
  expect(toggle).toHaveAttribute('aria-expanded', 'true');
  const select = screen.getByRole('combobox', { name: 'Seleccionar empaque' });
  fireEvent.change(select, { target: { value: '1' } });
  fireEvent.click(screen.getByRole('button', { name: 'Agregar' }));
  expect(screen.getByRole('spinbutton', { name: 'Cantidad de ' + packs[0].nombre })).toHaveValue(1);
  fireEvent.click(toggle);
  expect(toggle).toHaveAttribute('aria-expanded', 'false');
  expect(screen.queryByRole('spinbutton')).not.toBeInTheDocument();
  fireEvent.click(toggle);
  expect(screen.getByRole('spinbutton', { name: 'Cantidad de ' + packs[0].nombre })).toHaveValue(1);
}, 20000);

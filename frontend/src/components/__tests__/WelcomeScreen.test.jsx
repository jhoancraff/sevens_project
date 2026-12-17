import { afterEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import WelcomeScreen from '../WelcomeScreen';

vi.mock('../../hooks/useMobileBackHandler', () => ({ default: () => {} }));
vi.mock('../../hooks/useExchangeRate', () => ({ default: () => null }));

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

function iniciar(ancho, tactil, isAdmin = false) {
  vi.stubGlobal('matchMedia', (media) => ({
    matches: media === '(pointer: coarse)' ? tactil : ancho <= Number(media.match(/\d+/)?.[0]),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => [] })));
  const salir = vi.fn();
  render(<WelcomeScreen name="Daniela" role={isAdmin ? 'Administrador' : 'Mesero'} isAdmin={isAdmin} onBack={salir} />);
  return salir;
}

it('permite volver al panel de inicio desde el acceso rápido de inventario', async () => {
  vi.stubGlobal('scrollTo', vi.fn());
  iniciar(1440, false, true);
  fireEvent.click(await screen.findByRole('button', { name: 'Inventario' }));
  fireEvent.click(await screen.findByRole('button', { name: /Volver a Inicio/ }));
  expect(await screen.findByText('Accesos rápidos')).toBeVisible();
});

it('mantiene Contabilidad activa al abrir Inventario y sus opciones', async () => {
  iniciar(1440, false, true);
  const menu = within(await screen.findByRole('complementary'));
  const contabilidad = menu.getByRole('button', { name: 'Contabilidad' });
  const configuracion = menu.getByRole('button', { name: 'Panel de configuración' });
  fireEvent.click(contabilidad);
  fireEvent.click(await screen.findByText('Inventario'));
  expect(contabilidad).toHaveAttribute('aria-current', 'location');
  expect(configuracion).not.toHaveAttribute('aria-current');
  fireEvent.click(await screen.findByText('Crear ingredientes'));
  expect(contabilidad).toHaveAttribute('aria-current', 'location');
  expect(configuracion).not.toHaveAttribute('aria-current');
  fireEvent.click(configuracion);
  expect(configuracion).toHaveAttribute('aria-current', 'location');
  expect(contabilidad).not.toHaveAttribute('aria-current');
});

it.each([[768, false], [1280, true], [390, true]])(
  'muestra el cierre de sesión solo al desplegar la cuenta a %i px (táctil %s)',
  async (ancho, tactil) => {
    const salir = iniciar(ancho, tactil);
    fireEvent.click(await screen.findByRole('button', { name: 'Abrir barra lateral' }));
    const menu = within(screen.getByRole('complementary', { name: 'Barra lateral' }));
    const cuenta = menu.getByRole('button', { name: /Usuario activo Daniela/ });
    const enlaces = menu.getByRole('navigation');
    expect(cuenta).toBeVisible();
    expect(cuenta).toHaveAttribute('aria-expanded', 'false');
    expect(menu.queryByText('Cerrar sesión')).not.toBeInTheDocument();
    fireEvent.click(cuenta);
    expect(cuenta).toHaveAttribute('aria-expanded', 'true');
    expect(menu.queryByText('Configuración')).not.toBeInTheDocument();
    const cierre = menu.getByRole('button', { name: 'Cerrar sesión' });
    expect(cierre).toBeVisible();
    expect(cierre.compareDocumentPosition(enlaces) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(enlaces).toHaveStyle({ overflowY: 'auto' });
    fireEvent.scroll(enlaces);
    fireEvent.click(cierre);
    expect(salir).toHaveBeenCalledTimes(1);
  },
);

it('conserva el cambio de tema y cierra el desplegable al ocultar el menú táctil', async () => {
  iniciar(800, true);
  fireEvent.click(await screen.findByRole('button', { name: 'Abrir barra lateral' }));
  const menu = within(screen.getByRole('complementary'));
  fireEvent.click(menu.getByText('Daniela'));
  expect(menu.getByRole('button', { name: 'Cambiar a modo claro' })).toBeVisible();
  expect(menu.getAllByRole('button', { name: 'Cerrar sesión' })).toHaveLength(1);
  fireEvent.click(menu.getByRole('button', { name: 'Cerrar barra lateral' }));
  expect(screen.queryByRole('button', { name: 'Cerrar sesión' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Abrir barra lateral' }));
  expect(menu.queryByText('Cerrar sesión')).not.toBeInTheDocument();
  expect(menu.queryByText('Modo claro')).not.toBeInTheDocument();
});

it('mantiene el cierre de sesión dentro del menú del usuario en escritorio', async () => {
  const salir = iniciar(1440, false);
  const menu = within(await screen.findByRole('complementary'));
  expect(menu.queryByText('Cerrar sesión')).not.toBeInTheDocument();
  fireEvent.click(menu.getByText('Daniela'));
  expect(menu.queryByText('Configuración')).not.toBeInTheDocument();
  expect(menu.getByRole('button', { name: 'Cambiar a modo claro' })).toBeVisible();
  fireEvent.click(menu.getByRole('button', { name: 'Cerrar sesión' }));
  expect(salir).toHaveBeenCalledTimes(1);
});

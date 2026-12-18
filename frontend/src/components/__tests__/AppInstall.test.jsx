import { afterEach, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import useAppInstall from '../../hooks/useAppInstall';
import AuthForm from '../AuthForm';

function Formulario() {
  const p = useAppInstall();
  return <AuthForm username="" password="" isInstalled={p.installed} onInstall={p.install}
    installLabel={p.label} installBusy={p.busy} installMessage={p.message} />;
}

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });
function iniciar(secure=true, matches=false) {
  vi.stubGlobal('isSecureContext', secure);
  vi.stubGlobal('matchMedia', () => ({ matches, addEventListener: vi.fn(), removeEventListener: vi.fn() }));
  render(<Formulario />);
}

it('explica HTTPS en una conexión insegura', () => {
  iniciar(false);
  fireEvent.click(screen.getByText('Instalación requiere HTTPS'));
  expect(screen.getByRole('status')).toHaveTextContent('certificado local');
  expect(screen.queryByText('Instalar app')).not.toBeInTheDocument();
});
it('da instrucciones para Safari cuando no hay instalación automática', () => {
  vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue('iPhone');
  iniciar();
  fireEvent.click(screen.getByText('Cómo instalar Sevens'));
  expect(screen.getByRole('status')).toHaveTextContent('Safari');
});
it('oculta el botón en modo independiente', () => {
  iniciar(true, true);
  expect(screen.queryByText('Cómo instalar Sevens')).not.toBeInTheDocument();
});
it.each(['accepted', 'dismissed', 'error'])('maneja la instalación %s', async outcome => {
  iniciar();
  fireEvent.click(screen.getByText('Cómo instalar Sevens'));
  expect(screen.getByRole('status')).toHaveTextContent('acceso directo');
  const evento = new Event('beforeinstallprompt', { cancelable:true });
  evento.prompt = outcome==='error' ? vi.fn().mockRejectedValue(new Error()) : vi.fn().mockResolvedValue();
  evento.userChoice = Promise.resolve({ outcome });
  act(() => window.dispatchEvent(evento));
  await act(async () => fireEvent.click(screen.getByText('Instalar app')));
  expect(evento.prompt).toHaveBeenCalledOnce();
  expect(screen.getByRole('status')).toHaveTextContent(
    outcome==='error' ? 'No se pudo' : outcome==='accepted' ? 'Solicitud aceptada' : 'cancelada');
  act(() => window.dispatchEvent(new Event('appinstalled')));
  expect(screen.queryByText('Cómo instalar Sevens')).not.toBeInTheDocument();
});

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import AnularIngresoModal from '../AnularIngresoModal';

afterEach(() => vi.unstubAllGlobals());

it('pide autorización, limpia la contraseña al enviar y conserva el motivo si se rechaza', async () => {
  const fetch = vi.fn(async () => ({ ok: false, json: async () => ({ ok: false, message: 'Se requiere un superusuario activo.' }) }));
  vi.stubGlobal('fetch', fetch);
  const onAnulado = vi.fn();
  render(<AnularIngresoModal ingreso={{ id: 4, metodo_pago_nombre: 'Banco' }} onClose={vi.fn()} onAnulado={onAnulado} />);
  expect(screen.getByRole('button', { name: 'Autorizar y anular' })).toBeDisabled();
  fireEvent.change(screen.getByLabelText('Motivo de anulación'), { target: { value: 'Ingreso duplicado' } });
  fireEvent.change(screen.getByLabelText('Usuario del superusuario'), { target: { value: 'admin' } });
  fireEvent.change(screen.getByLabelText('Contraseña del superusuario'), { target: { value: 'clave-prueba' } });
  fireEvent.click(screen.getByRole('button', { name: 'Autorizar y anular' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Se requiere un superusuario activo.');
  expect(screen.getByLabelText('Contraseña del superusuario')).toHaveValue('');
  expect(screen.getByLabelText('Motivo de anulación')).toHaveValue('Ingreso duplicado');
  expect(onAnulado).not.toHaveBeenCalled();
  expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({ username: 'admin', password: 'clave-prueba', motivo: 'Ingreso duplicado' });
});

it('notifica el éxito para actualizar el historial', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ ok: true }) })));
  const onAnulado = vi.fn();
  render(<AnularIngresoModal ingreso={{ id: 5, metodo_pago_nombre: 'Banco' }} onClose={vi.fn()} onAnulado={onAnulado} />);
  fireEvent.change(screen.getByLabelText('Motivo de anulación'), { target: { value: 'Error' } });
  fireEvent.change(screen.getByLabelText('Usuario del superusuario'), { target: { value: 'admin' } });
  fireEvent.change(screen.getByLabelText('Contraseña del superusuario'), { target: { value: 'clave-prueba' } });
  fireEvent.click(screen.getByRole('button', { name: 'Autorizar y anular' }));
  await waitFor(() => expect(onAnulado).toHaveBeenCalledOnce());
});

it('explica un 403 no JSON sin mostrar el error del parser ni repetir la anulación', async () => {
  const fetch = vi.fn(async () => ({ ok: false, status: 403, json: async () => { throw new SyntaxError('Unexpected token <'); } }));
  vi.stubGlobal('fetch', fetch);
  const onAnulado = vi.fn();
  render(<AnularIngresoModal ingreso={{ id: 5, metodo_pago_nombre: 'Banco' }} onClose={vi.fn()} onAnulado={onAnulado} />);
  fireEvent.change(screen.getByLabelText('Motivo de anulación'), { target: { value: 'Error' } });
  fireEvent.change(screen.getByLabelText('Usuario del superusuario'), { target: { value: 'admin' } });
  fireEvent.change(screen.getByLabelText('Contraseña del superusuario'), { target: { value: 'clave-prueba' } });
  fireEvent.click(screen.getByRole('button', { name: 'Autorizar y anular' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('El servidor rechazó la solicitud (403)');
  expect(screen.getByLabelText('Contraseña del superusuario')).toHaveValue('');
  expect(fetch).toHaveBeenCalledOnce();
  expect(onAnulado).not.toHaveBeenCalled();
});

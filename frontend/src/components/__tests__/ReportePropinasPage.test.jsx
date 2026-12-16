import { afterEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import ReportePropinasPage from '../ReportePropinasPage';

const ingreso = {
  id: 8, tipo: 'propina', tipo_label: 'Propina', monto: '5', moneda: 'USD',
  metodo_pago_id: 3, metodo_pago_nombre: 'Caja', fecha_creacion: '2026-12-16T13:00:00Z',
};
const datos = {
  puede_anular_extra: true, ingresos_extra_dia: [ingreso], total_ingresos_extra_dia: '5',
  metodos_pago: [{ id: 3, nombre: 'Caja' }, { id: 4, nombre: 'Banco' }],
};
function montar(...respuestas) {
  const fetchMock = vi.fn();
  for (const json of respuestas) {
    fetchMock.mockResolvedValueOnce({ ok: !json.error, json: async () => ({ ok: !json.error, ...json }) });
  }
  vi.stubGlobal('fetch', fetchMock);
  render(<ReportePropinasPage />);
  return fetchMock;
}

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

it('pide motivo y muestra la anulación fuera del total', async () => {
  const fetchMock = montar(datos, { message: 'Anulación registrada.' }, {
    ingresos_extra_dia: [], total_ingresos_extra_dia: '0',
    anulaciones_extra: [{ ...ingreso, motivo_anulacion: 'Duplicada', anulado_por: 'Admin', fecha_anulacion: ingreso.fecha_creacion }],
  });
  fireEvent.click(await screen.findByRole('button', { name: /Anular propina/ }));
  const boton = screen.getByText('Confirmar anulación');
  expect(boton.disabled).toBe(true);
  fireEvent.change(screen.getByLabelText(/Motivo de la anulación/), { target: { value: ' Duplicada ' } });
  fireEvent.click(boton);
  expect(await screen.findByText(/Motivo: Duplicada/)).toBeTruthy();
  expect(screen.getByText(/Total propinas.*0,00/)).toBeTruthy();
  expect(JSON.parse(fetchMock.mock.calls[1][1].body)).toMatchObject({
    action: 'anular_ingreso_extra', id: 8, motivo: 'Duplicada', metodo_pago_id: 3,
  });
});

it.each([{ puede_anular_extra: false }, { ingresos_extra_dia: [{ ...ingreso, bloqueo_anulacion: 'Caja cerrada' }] }])(
  'no permite anular si faltan permisos o existe un cierre', async (estado) => {
    montar({ ...datos, ...estado });
    await screen.findByText(/Total propinas/);
    expect(screen.queryByRole('button', { name: /Anular/ })).toBeNull();
  },
);

it('conserva el motivo si el servidor rechaza la anulación', async () => {
  montar(datos, { error: true, message: 'Lote cerrado' });
  fireEvent.click(await screen.findByRole('button', { name: /Anular propina/ }));
  const input = screen.getByLabelText(/Motivo de la anulación/);
  fireEvent.change(input, { target: { value: 'Error' } });
  fireEvent.click(screen.getByText('Confirmar anulación'));
  expect((await screen.findByRole('alert')).textContent).toBe('Lote cerrado');
  expect(input.value).toBe('Error');
});

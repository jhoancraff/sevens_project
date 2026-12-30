import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import CuentasManuales from '../CuentasManuales';
import { hoyIso } from '../../utils/fechas';
import { within } from '@testing-library/react';

afterEach(() => vi.unstubAllGlobals());

it.each([false, true])('registra un abono anterior a una cuenta general por pagar (móvil: %s)', async (isMobile) => {
  const fechaPago = '2020-01-15';
  let cuenta = {
    id: 12, tipo: 'general', nombre: 'Acreedor', motivo: 'Deuda pendiente', referencia: 'CG-12',
    fecha: hoyIso(), moneda: 'USD', monto: '100.00', saldo_pendiente: '100.00', movimientos: [],
  };
  const fetch = vi.fn(async (url, opciones) => {
    if (url === '/api/metodos-pago/') {
      return { ok: true, json: async () => ({ ok: true, metodos_pago: [{ id: 1, nombre: 'Caja', moneda: 'USD' }] }) };
    }
    if (opciones.method === 'POST') {
      const datos = JSON.parse(opciones.body);
      cuenta = { ...cuenta, saldo_pendiente: '75.00', movimientos: [
        { id: 1, tipo: 'abono', fecha: datos.fecha, moneda: 'USD', importe: datos.monto, importe_aplicado: datos.monto },
      ] };
      return { ok: true, json: async () => ({ ok: true, cuenta }) };
    }
    return { ok: true, json: async () => ({ ok: true, cuentas: [cuenta], pagina: 1, paginas: 1, cantidad: 1 }) };
  });
  vi.stubGlobal('fetch', fetch);
  render(<CuentasManuales direccion="pagar" isMobile={isMobile} />);
  fireEvent.click(await screen.findByRole('button', { name: 'Registrar abono' }));
  await screen.findByRole('option', { name: 'Caja · USD' });
  fireEvent.change(screen.getByLabelText('Cuenta de donde sale el dinero'), { target: { value: '1' } });
  fireEvent.change(screen.getByLabelText(/Monto pagado/), { target: { value: '25' } });
  const calendario = screen.getByLabelText(/Fecha del abono/);
  expect(calendario).not.toHaveAttribute('min');
  expect(calendario).toHaveAttribute('max', hoyIso());
  fireEvent.change(calendario, { target: { value: fechaPago } });
  expect(calendario.checkValidity()).toBe(true);
  fireEvent.click(screen.getByRole('button', { name: 'Confirmar abono' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  expect(fetch).toHaveBeenCalledWith('/api/cuentas-por-pagar/manuales/12/abonos/', expect.objectContaining({
    method: 'POST', body: expect.any(String),
  }));
  const [, opciones] = fetch.mock.calls.find(([url]) => url.endsWith('/12/abonos/'));
  expect(JSON.parse(opciones.body)).toMatchObject({ fecha: fechaPago, monto: '25', metodo_pago_id: '1' });
  fireEvent.click(screen.getByRole('button', { name: /Historial de desembolsos y abonos de/ }));
  expect(screen.getByText('15/01/2020')).toBeInTheDocument();
});

it.each(['pagar', 'cobrar'])('anula abono y cuenta general por %s con motivo e historial', async (direccion) => {
  let cuenta = {
    id: 21, tipo: 'general', nombre: 'Cuenta general de prueba', motivo: 'Saldo de contrato',
    referencia: 'CG-21', fecha: hoyIso(), moneda: 'USD', monto: '100.00', saldo_pendiente: '0.00', estado: 'pagado',
    movimientos: [{ id: 31, tipo: 'abono', fecha: hoyIso(), importe: '10000', moneda: 'VES',
      importe_aplicado: '100', referencia: 'AB-31', tasa: '100.0000' }],
  };
  const fetch = vi.fn(async (url, opciones) => {
    if (url === '/api/metodos-pago/') return { ok: true, json: async () => ({ ok: true, metodos_pago: [] }) };
    if (opciones.method === 'POST') {
      const auditoria = { anulado_en: '2026-12-23T13:00:00Z', anulado_por: 'admin', motivo_anulacion: JSON.parse(opciones.body).motivo };
      if (url.includes('/abonos/')) {
        cuenta = { ...cuenta, saldo_pendiente: '100.00', estado: 'pendiente', movimientos: [{ ...cuenta.movimientos[0], ...auditoria }] };
      } else {
        cuenta = { ...cuenta, ...auditoria, saldo_pendiente: '0.00', estado: 'anulado' };
      }
      return { ok: true, json: async () => ({ ok: true, cuenta }) };
    }
    return { ok: true, json: async () => ({ ok: true, cuentas: [cuenta], pagina: 1, paginas: 1, cantidad: 1 }) };
  });
  vi.stubGlobal('fetch', fetch);
  render(<CuentasManuales direccion={direccion} isMobile />);
  fireEvent.click(await screen.findByRole('button', { name: /Historial de desembolsos y abonos de/ }));
  fireEvent.click(screen.getByRole('button', { name: 'Anular abono AB-31' }));
  let dialogo = within(screen.getByRole('dialog'));
  expect(dialogo.getByRole('button', { name: 'Confirmar anulación' })).toBeDisabled();
  fireEvent.change(dialogo.getByLabelText('Motivo de anulación'), { target: { value: 'Abono duplicado' } });
  fireEvent.click(dialogo.getByRole('button', { name: 'Confirmar anulación' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  await screen.findByText('Abono · Anulado');
  expect(screen.getByText(/Motivo: Abono duplicado/)).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Anular abono AB-31' })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Registrar abono' })).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Anular cuenta', exact: true }));
  dialogo = within(screen.getByRole('dialog'));
  fireEvent.change(dialogo.getByLabelText('Motivo de anulación'), { target: { value: 'Deuda registrada por error' } });
  fireEvent.click(dialogo.getByRole('button', { name: 'Confirmar anulación' }));
  await screen.findByText('Anulada');
  expect(screen.getByRole('button', { name: 'Anuladas' })).toHaveAttribute('aria-pressed', 'true');
  expect(screen.queryByRole('button', { name: 'Registrar abono' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Anular cuenta', exact: true })).not.toBeInTheDocument();
  expect(fetch).toHaveBeenCalledWith(`/api/cuentas-por-${direccion}/manuales/21/abonos/31/anular/`, expect.objectContaining({
    method: 'POST', body: JSON.stringify({ motivo: 'Abono duplicado' }),
  }));
  expect(fetch).toHaveBeenCalledWith(`/api/cuentas-por-${direccion}/manuales/21/anular/`, expect.objectContaining({
    method: 'POST', body: JSON.stringify({ motivo: 'Deuda registrada por error' }),
  }));
});

it('mantiene abierto el formulario y muestra el bloqueo de anulación', async () => {
  vi.stubGlobal('fetch', vi.fn(async (_url, opciones) => opciones.method === 'POST'
    ? { ok: false, json: async () => ({ ok: false, message: 'Primero anula los abonos vigentes.' }) }
    : { ok: true, json: async () => ({ ok: true, cuentas: [{ id: 1, tipo: 'general', nombre: 'Acreedor',
      motivo: 'Contrato', referencia: 'R-1', fecha: hoyIso(), moneda: 'USD', monto: '50', saldo_pendiente: '20',
      movimientos: [{ id: 2, tipo: 'abono', fecha: hoyIso(), importe: '30', moneda: 'USD' }] }], pagina: 1, paginas: 1, cantidad: 1 }) }));
  render(<CuentasManuales direccion="pagar" />);
  fireEvent.click(await screen.findByRole('button', { name: /Historial de desembolsos y abonos de/ }));
  fireEvent.click(screen.getByRole('button', { name: 'Anular cuenta', exact: true }));
  const dialogo = within(screen.getByRole('dialog'));
  fireEvent.change(dialogo.getByLabelText('Motivo de anulación'), { target: { value: 'Error de registro' } });
  fireEvent.click(dialogo.getByRole('button', { name: 'Confirmar anulación' }));
  expect(await dialogo.findByRole('alert')).toHaveTextContent('Primero anula los abonos vigentes.');
  expect(dialogo.getByLabelText('Motivo de anulación')).toHaveValue('Error de registro');
});

it.each([
  ['pagar', 'Nombre del acreedor', 'general'],
  ['cobrar', 'Nombre del empleado', 'prestamo_empleado'],
])('registra y lista una cuenta manual por %s', async (direccion, etiqueta, tipo) => {
  const cuentas = [];
  const fetch = vi.fn(async (url, opciones) => {
    if (url === '/api/metodos-pago/') {
      return { ok: true, json: async () => ({ ok: true, metodos_pago: [{ id: 3, nombre: 'Banco prueba', moneda: 'VES' }] }) };
    }
    if (opciones.method === 'POST') {
      const cuenta = { id: 1, ...JSON.parse(opciones.body) };
      cuentas.push(cuenta);
      return { ok: true, json: async () => ({ ok: true, cuenta }) };
    }
    return { ok: true, json: async () => ({ ok: true, cuentas, pagina: 1, paginas: 1, cantidad: cuentas.length }) };
  });
  vi.stubGlobal('fetch', fetch);

  const fecha = hoyIso();
  const moneda = direccion === 'cobrar' ? 'USD' : 'VES';
  render(<CuentasManuales direccion={direccion} isMobile inicialmenteAbierto />);
  if (direccion === 'cobrar') fireEvent.change(screen.getByLabelText('Tipo'), { target: { value: tipo } });
  for (const [campo, value] of [
    [etiqueta, 'Nombre de prueba'], ['Número de referencia', 'REF-314'],
    ['Fecha de la deuda', fecha], ['Moneda', moneda],
    ['Monto de la deuda', '1500.47'], ['Motivo', 'Prueba de registro'],
  ]) {
    fireEvent.change(screen.getByLabelText(campo), { target: { value } });
  }
  if (direccion === 'cobrar') {
    await screen.findByRole('option', { name: 'Banco prueba · VES' });
    fireEvent.change(screen.getByLabelText('Cuenta de donde sale el dinero'), { target: { value: '3' } });
    fireEvent.change(screen.getByLabelText('Monto desembolsado en Bs'), { target: { value: '14500.37' } });
  }
  const guardar = screen.getByRole('button', { name: 'Registrar cuenta' });
  await waitFor(() => expect(guardar).toBeEnabled());
  fireEvent.click(guardar);
  await screen.findByText('Nombre de prueba');
  expect(fetch).toHaveBeenCalledWith(`/api/cuentas-por-${direccion}/manuales/`, expect.objectContaining({
    method: 'POST',
    body: JSON.stringify({
      tipo, nombre: 'Nombre de prueba', motivo: 'Prueba de registro', referencia: 'REF-314',
      fecha, moneda, monto: '1500.47',
      ...(direccion === 'cobrar' && { metodo_pago_id: '3', tasa: '', desembolso_bs: '14500.37' }),
    }),
  }));
});

it.each([['cobrar', false], ['cobrar', true], ['pagar', false]])('registra abono por %s y refresca el estado (nómina: %s)', async (direccion, porNomina) => {
  let cuenta = {
    id: 12, nombre: 'Empleado de prueba', motivo: 'Préstamo', referencia: 'P-12',
    fecha: hoyIso(), moneda: 'USD', monto: '100.00', saldo_pendiente: '100.00', tipo: direccion === 'cobrar' ? 'prestamo_empleado' : 'general',
  };
  const fetch = vi.fn(async (url, opciones) => {
    if (url === '/api/metodos-pago/') {
      return { ok: true, json: async () => ({ ok: true, metodos_pago: [{ id: 1, nombre: 'Banco', moneda: 'VES' }] }) };
    }
    if (opciones.method === 'POST') {
      cuenta = { ...cuenta, saldo_pendiente: porNomina ? '0.00' : '75.00', estado: porNomina ? 'pagado' : 'pendiente' };
      return { ok: true, json: async () => ({ ok: true, cuenta }) };
    }
    return { ok: true, json: async () => ({ ok: true, cuentas: [cuenta], pagina: 1, paginas: 1, cantidad: 1 }) };
  });
  vi.stubGlobal('fetch', fetch);

  render(<CuentasManuales direccion={direccion} isMobile />);
  fireEvent.click(await screen.findByRole('button', { name: 'Registrar abono' }));
  if (porNomina) {
    fireEvent.change(screen.getByLabelText('Forma de abono'), { target: { value: 'descuento_nomina' } });
    fireEvent.change(screen.getByLabelText('Monto descontado en USD'), { target: { value: '100' } });
    fireEvent.change(screen.getByLabelText('Referencia del recibo de nómina'), { target: { value: 'NOM-10' } });
  } else {
    await screen.findByRole('option', { name: 'Banco · VES' });
    fireEvent.change(screen.getByLabelText(direccion === 'cobrar' ? 'Cuenta que recibe el abono' : 'Cuenta de donde sale el dinero'), { target: { value: '1' } });
    fireEvent.change(screen.getByLabelText(direccion === 'cobrar' ? /Monto recibido/ : /Monto pagado/), { target: { value: '25' } });
  }
  fireEvent.click(screen.getByRole('button', { name: 'Confirmar abono' }));

  if (porNomina) {
    await screen.findByText('Pagado');
    expect(screen.getByRole('button', { name: 'Saldados' })).toHaveAttribute('aria-pressed', 'true');
  } else {
    await screen.findByRole('cell', { name: /Saldo pendiente.*75,00/ });
  }
  const [urlAbono, opciones] = fetch.mock.calls.find(([url]) => url.endsWith('/12/abonos/'));
  expect(urlAbono).toBe(`/api/cuentas-por-${direccion}/manuales/12/abonos/`);
  expect(JSON.parse(opciones.body)).toMatchObject(porNomina
    ? { tipo: 'descuento_nomina', monto: '100', referencia: 'NOM-10' }
    : { tipo: 'abono', monto: '25', metodo_pago_id: '1', tasa: '' });
});

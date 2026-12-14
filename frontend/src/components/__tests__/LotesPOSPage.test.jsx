import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import LotesPOSPage from '../LotesPOSPage';
import { imprimirLoteEnNavegador } from '../../utils/lotesPos';

const pago = {
  id: 21, tipo_registro: 'pago', tipo_label: 'Cobro', origen: 'Nota 00000017', numero_cobro: 'COB-000015',
  fecha_pago: '2026-12-14T12:15:00Z', referencia: 'REF-209', monto_bs: '2500.00', monto_usd: '25.000123',
  estado: 'completado',
};
const destino = { id: 2, codigo: 'LOTE-000002', fecha_operacion: '2026-12-13', estado_label: 'Cerrado', monto_bs: '8000.00' };
const lote = {
  id: 1, codigo: 'LOTE-000001', estado: 'abierto', estado_label: 'Abierto', fecha_operacion: '2026-12-14',
  metodo_pago_id: 7, metodo_pago_nombre: 'POS Banesco', moneda: 'VES', cuenta_bancaria: 'Banesco',
  num_pagos: 1, monto_bs: '2500.00', monto_usd: '25.000123', pagos: [pago], destinos: [destino],
};
const previa = {
  firma: 'firmada', avisos: ['Cambiarán los reportes históricos.'],
  saldos: {
    origen_antes_bs: '2500.00', origen_despues_bs: '0.00', destino_antes_bs: '8000.00', destino_despues_bs: '10500.00',
    origen_antes_usd: '25.000123', origen_despues_usd: '0', destino_antes_usd: '80', destino_despues_usd: '105.000123',
  },
};
const respuesta = (data) => ({ ok: true, json: async () => ({ ok: true, ...data }) });

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function abrir({ cambios = {}, admin = true, post = vi.fn() } = {}) {
  const item = { ...lote, ...cambios };
  vi.stubGlobal('fetch', vi.fn(async (url, opciones = {}) => {
    if (opciones.method === 'POST') return post(JSON.parse(opciones.body));
    if (url.includes('metodos-pago')) return respuesta({ metodos_pago: [{ id: 9, nombre: 'Transferencia' }] });
    if (url.includes('lote_id')) return respuesta({ lote: item });
    return respuesta({ es_admin: admin, lotes: [item] });
  }));
  render(<LotesPOSPage isMobile={false} onBack={vi.fn()} />);
  fireEvent.click(await screen.findByText('Ver'));
  await screen.findByText(/Historial de traslados/);
  return item;
}

const elegir = (valor) => fireEvent.change(screen.getByLabelText('Elegir un lote cerrado'), { target: { value: valor } });
const escribir = (valor) => fireEvent.change(screen.getByLabelText('Motivo obligatorio'), { target: { value: valor } });

it('exige una vista vigente y motivo, invalida la firma rechazada y confirma una sola vez', async () => {
  const post = vi.fn()
    .mockResolvedValueOnce(respuesta({ previa }))
    .mockResolvedValueOnce(respuesta({ ok: false, message: 'Actualiza la vista previa.' }))
    .mockResolvedValueOnce(respuesta({ previa: { ...previa, firma: 'nueva' } }))
    .mockResolvedValueOnce(respuesta({ message: 'Hecho' }));
  await abrir({ post });
  fireEvent.click(screen.getByText('Mover'));
  expect(screen.getByText(/COB-000015/)).toBeInTheDocument();
  expect(screen.getByText(/REF-209/)).toBeInTheDocument();
  const confirmar = screen.getByText('Confirmar traslado');
  expect(confirmar).toBeDisabled();
  elegir('2');
  await screen.findByText('Cambiarán los reportes históricos.');
  expect(screen.getByText(/105[,.]000123/)).toBeInTheDocument();
  escribir('   ');
  expect(confirmar).toBeDisabled();
  escribir('Punto físico');
  fireEvent.click(confirmar);
  await screen.findByRole('alert');
  expect(confirmar).toBeDisabled();
  fireEvent.click(screen.getByText('Actualizar vista previa'));
  await waitFor(() => expect(confirmar).toBeEnabled());
  fireEvent.click(confirmar);
  fireEvent.click(confirmar);
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  expect(post).toHaveBeenCalledTimes(4);
  expect(post).toHaveBeenLastCalledWith({
    action: 'confirmar_traslado', lote_id: 1, destino_id: 2, tipo_registro: 'pago',
    pago_id: 21, firma: 'nueva', motivo: 'Punto físico',
  });
});

it('ignora respuestas tardías al elegir un nuevo lote para una propina', async () => {
  let resolver;
  const post = vi.fn()
    .mockImplementationOnce(() => new Promise((resolve) => { resolver = resolve; }))
    .mockResolvedValueOnce(respuesta({ previa }))
    .mockResolvedValueOnce(respuesta({ message: 'Listo' }));
  await abrir({ post, cambios: {
    estado: 'cerrado', destinos: [destino, { ...destino, id: 'nuevo', codigo: 'Nuevo lote', estado_label: 'Abierto', monto_bs: '0.00' }],
    pagos: [{ ...pago, tipo_registro: 'ingreso_extra', tipo_label: 'Propina', origen: 'Propina' }],
  } });
  fireEvent.click(screen.getByText('Mover'));
  elegir('2');
  expect(screen.getByText('Usar lote abierto').closest('button')).toBeDisabled();
  fireEvent.click(screen.getByText('Abrir lote nuevo'));
  expect(screen.getByText('Se abrirá al confirmar el traslado.')).toBeVisible();
  expect(screen.getByLabelText('Elegir un lote cerrado')).toHaveValue('');
  await screen.findByText('Antes');
  await act(async () => resolver(respuesta({ previa: { ...previa, firma: 'vieja', avisos: ['No mostrar'] } })));
  expect(screen.queryByText('No mostrar')).not.toBeInTheDocument();
  escribir('Corrección');
  fireEvent.click(screen.getByText('Confirmar traslado'));
  await waitFor(() => expect(post).toHaveBeenLastCalledWith(expect.objectContaining({
    destino_id: 'nuevo', tipo_registro: 'ingreso_extra', firma: 'firmada',
  })));
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
});

it('permite usar el lote abierto compatible sin crear otro y conserva los destinos cerrados', async () => {
  const abierto = { ...destino, id: 8, codigo: 'LOTE-000008', estado: 'abierto', estado_label: 'Abierto' };
  const post = vi.fn().mockResolvedValueOnce(respuesta({ previa })).mockResolvedValueOnce(respuesta({ message: 'Listo' }));
  await abrir({ post, cambios: { estado: 'cerrado', destinos: [destino, abierto] } });
  fireEvent.click(screen.getByText('Mover'));
  const usar = screen.getByRole('button', { name: /Usar lote abierto/ });
  expect(usar).toHaveTextContent('LOTE-000008');
  expect(screen.getByRole('button', { name: /Abrir lote nuevo/ })).toBeDisabled();
  expect(screen.getByLabelText('Elegir un lote cerrado').options).toHaveLength(2);
  fireEvent.click(usar);
  await screen.findByText('Antes');
  fireEvent.click(usar);
  expect(usar).toHaveAttribute('aria-pressed', 'true');
  expect(post).toHaveBeenCalledTimes(1);
  expect(post).toHaveBeenCalledWith(expect.objectContaining({ action: 'previsualizar_traslado', destino_id: 8 }));
  escribir('Cierre corregido');
  fireEvent.click(screen.getByText('Confirmar traslado'));
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  expect(post).toHaveBeenLastCalledWith(expect.objectContaining({ action: 'confirmar_traslado', destino_id: 8, firma: 'firmada' }));
});

it('actualiza los destinos cuando otro usuario abre un lote y descarta la vista anterior', async () => {
  const post = vi.fn().mockResolvedValue(respuesta({ previa }));
  const item = await abrir({ post, cambios: {
    estado: 'cerrado', destinos: [{ ...destino, id: 'nuevo', codigo: 'Nuevo lote', estado: 'abierto', monto_bs: '0.00' }],
  } });
  fireEvent.click(screen.getByText('Mover'));
  fireEvent.click(screen.getByText('Abrir lote nuevo'));
  await screen.findByText('Antes');
  escribir('Corrección');
  expect(screen.getByText('Confirmar traslado')).toBeEnabled();
  item.destinos = [{ ...destino, id: 8, codigo: 'LOTE-000008', estado: 'abierto', estado_label: 'Abierto' }];
  fireEvent.click(screen.getByText('Actualizar lotes'));
  await screen.findByText(/LOTE-000008/);
  expect(screen.getByText('Confirmar traslado')).toBeDisabled();
  expect(screen.getByText('Abrir lote nuevo').closest('button')).toBeDisabled();
  expect(screen.getByText('Usar lote abierto').closest('button')).toBeEnabled();
  expect(post).toHaveBeenCalledTimes(1);
});

it('si el origen está abierto explica por qué no puede haber un segundo lote abierto', async () => {
  await abrir();
  fireEvent.click(screen.getByText('Mover'));
  expect(screen.getByRole('button', { name: /Usar lote abierto/ })).toBeDisabled();
  expect(screen.getByText('El lote abierto es el de origen.')).toBeVisible();
  expect(screen.getByRole('button', { name: /Abrir lote nuevo/ })).toBeDisabled();
  expect(screen.getByLabelText('Elegir un lote cerrado')).toBeEnabled();
});

it('informa si no hay destinos y separa el cambio de cuenta', async () => {
  const post = vi.fn().mockResolvedValue(respuesta({ message: 'Cambio registrado' }));
  await abrir({ post, cambios: { destinos: [] } });
  fireEvent.click(screen.getByText('Mover'));
  expect(screen.getByText(/No hay destinos compatibles/)).toBeInTheDocument();
  fireEvent.click(screen.getByText('Cambiar cuenta'));
  await screen.findByText('Transferencia');
  fireEvent.change(screen.getByLabelText('Cuenta de destino'), { target: { value: '9' } });
  escribir('Cuenta correcta');
  fireEvent.click(screen.getByText('Confirmar cambio de cuenta'));
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  expect(post).toHaveBeenCalledWith({
    action: 'mover_pago', metodo_pago_id: '9', lote_id: 1, tipo_registro: 'pago', pago_id: 21, motivo: 'Cuenta correcta',
  });
});

it.each(['anulado', 'acreditado'])('permite ver el historial de un lote %s sin mover cobros', async (estado) => {
  await abrir({ cambios: { estado, historial_traslados: [{
    ...previa.saldos, id: 1, tipo_label: 'Cobro', registro_id: 21, nombre_usuario: 'Luis',
    fecha: pago.fecha_pago, origen: lote.codigo, destino: destino.codigo, motivo: 'Corrección de cierre',
  }] } });
  fireEvent.click(screen.getByText(/Historial de traslados/));
  expect(screen.getByText(/Corrección de cierre/)).toBeVisible();
  expect(screen.queryByText('Mover')).not.toBeInTheDocument();
});

it('oculta el traslado para caja', async () => {
  await abrir({ admin: false });
  expect(screen.queryByText('Mover')).not.toBeInTheDocument();
});

it('imprime desde la PC solo movimientos vigentes, incluidas propinas y pagos extra', () => {
  const documento = { open: vi.fn(), write: vi.fn(), close: vi.fn() };
  vi.spyOn(window, 'open').mockReturnValue({ document: documento });
  imprimirLoteEnNavegador({ ...lote, pagos: [
    { ...pago, origen: 'Propina', monto_bs: '100', monto_usd: '1' },
    { ...pago, origen: 'Pago extra', monto_bs: '150', monto_usd: '1.50' },
    { ...pago, estado: 'anulado' },
  ] });
  const html = documento.write.mock.calls[0][0];
  expect(html).toContain('Propina');
  expect(html).toContain('Pago extra');
  expect(html).not.toContain('Nota 00000017');
  expect(html).toMatch(/250[,.]00/);
  expect(html).toMatch(/\$2[,.]50/);
});

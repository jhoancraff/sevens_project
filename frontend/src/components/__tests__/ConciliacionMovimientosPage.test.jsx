import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { afterEach, expect, it, vi } from 'vitest';
import ConciliacionMovimientosPage from '../ConciliacionMovimientosPage';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  localStorage.clear();
});

it('ofrece la carga .xls y muestra la vista previa de un .xlsx de BNC Jurídico', async () => {
  const preview = {
    archivo: 'Movimientos.xlsx', leidos: 4, nuevos: 4, ya_cargados: 0,
    desde: '2026-12-01', hasta: '2026-12-08', creditos: '2050.02', debitos: '250.01',
    saltos_saldo: 0, total_errores: 0, hojas_omitidas: [],
  };
  const responder = (datos) => ({ ok: true, json: async () => ({ ok: true, ...datos }) });
  const fetchMock = vi.fn(async (url) => {
    if (url.endsWith('/cuentas/')) return responder({ cuentas: [
      { nombre: 'Banco Plaza', soportada: true, movimientos_cargados: 1, acepta_xls_bnc: false },
      { nombre: 'BNC Jurídico', soportada: true, movimientos_cargados: 0, acepta_xls_bnc: true },
    ] });
    if (url.includes('/movimientos/?')) return responder({ movimientos: [], resumen: { total: 0, estados: {} } });
    if (url.includes('/cierres/?')) return responder({ dias: [], resumen: { cerrados: 0, dias: 0, discontinuidades: 0 } });
    if (url.endsWith('/importar/')) return responder({ resumen: preview });
    throw new Error(`Ruta inesperada: ${url}`);
  });
  vi.stubGlobal('fetch', fetchMock);

  render(<ConciliacionMovimientosPage />);
  await screen.findByRole('option', { name: 'Banco Plaza' });
  fireEvent.click(screen.getByRole('button', { name: 'Importar extracto' }));
  expect(screen.getByLabelText('Archivo del extracto bancario')).toHaveAttribute('accept', '.xlsx,.csv,.pdf');
  fireEvent.click(screen.getByRole('button', { name: 'Cancelar' }));

  fireEvent.change(screen.getByLabelText('Cuenta bancaria'), { target: { value: 'BNC Jurídico' } });
  fireEvent.click(screen.getByRole('button', { name: 'Importar extracto' }));
  const archivo = screen.getByLabelText('Archivo del extracto bancario');
  expect(archivo).toHaveAttribute('accept', '.xls,.xlsx,.csv,.pdf');
  fireEvent.change(archivo, { target: { files: [new File(['muestra'], preview.archivo)] } });
  expect(await screen.findByText(/Vista previa .*Movimientos\.xlsx/)).toBeVisible();
  const [, solicitud] = fetchMock.mock.calls.find(([url]) => url.endsWith('/importar/'));
  expect(solicitud.body.get('cuenta')).toBe('BNC Jurídico');
  expect(solicitud.body.get('action')).toBe('preview');
});

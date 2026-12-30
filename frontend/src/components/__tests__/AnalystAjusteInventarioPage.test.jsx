import { afterEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import AnalystAjusteInventarioPage from '../AnalystAjusteInventarioPage';
import { descargarPdf } from '../../utils/descargarPdf';
import { toIso } from '../FiltroFechas';

vi.mock('../../utils/descargarPdf', () => ({ descargarPdf: vi.fn() }));

afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

it('descarga todas las hojas del rango seleccionado sin abrir cada hoja', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({
    ok: true,
    json: async () => ({ ok: true, hojas: [], mes: 12, anio: 2026 }),
  })));
  const onOpenHoja = vi.fn();
  render(<AnalystAjusteInventarioPage onBack={vi.fn()} onOpenHoja={onOpenHoja} />);
  await screen.findByText('No hay hojas de ajuste para este filtro.');
  fireEvent.click(screen.getByRole('button', { name: 'Mes pasado' }));
  const hoy = new Date();
  const desde = toIso(new Date(hoy.getFullYear(), hoy.getMonth() - 1, 1));
  const hasta = toIso(new Date(hoy.getFullYear(), hoy.getMonth(), 0));
  const boton = screen.getByRole('button', { name: 'Descargar PDF del rango' });
  await waitFor(() => expect(boton).toBeEnabled());
  fireEvent.click(boton);
  await waitFor(() => expect(descargarPdf).toHaveBeenCalledWith(
    '/api/admin/reportes/ajustes-inventario-pdf/', { desde, hasta },
  ));
  expect(onOpenHoja).not.toHaveBeenCalled();
});

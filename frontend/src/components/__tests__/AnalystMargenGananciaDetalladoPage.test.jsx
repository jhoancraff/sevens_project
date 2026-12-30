import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import { render, screen, fireEvent, within } from '@testing-library/react';
import AnalystMargenGananciaDetalladoPage from '../AnalystMargenGananciaDetalladoPage';

vi.mock('../../hooks/useExchangeRate', () => ({ default: () => null }));

// Cada plato redondea su total al centavo: 3 platos de 1,004 dan 1,00 cada uno (3,00 sumados), pero el total real
// de las ventas es 3,01. La pantalla debe mostrar el del servidor, que redondea una sola vez.
const seccion = (id, nombre) => ({
  producto_id: id, nombre, categoria: 'Platos', categoria_id: 1,
  total_unidades: '1.00', total_kg: '0.00', total_ingreso: '2.00', total_costo: '1.00', total_costo_con_margen: '1.00',
  total_ganancia_monto: '1.00', total_ganancia_pct: '50.00', total_lineas: 1,
  tiene_costo_estimado: false, tiene_margen_estimado: false,
  filas: [{
    detalle_id: id, pedido_id: id, nota_entrega_id: id, nota_entrega_codigo: `0000000${id}`, fecha_hora: '2026-11-10T12:00:00-04:00',
    cantidad: '1', peso_gramos: null, unidad: 'unidad', costo_unitario: '1.0000', ingreso: '2.00', costo: '1.00',
    margen_produccion_pct: '0', costo_con_margen: '1.00', margen_estimado: false, ganancia_monto: '1.00', ganancia_pct: '50.00',
    costo_estimado: false, cobro_parcial: id === 3, fraccion_cobrada: id === 3 ? '0.6000' : '1.0000',
  }],
});

const REPORTE = {
  ok: true,
  desde: '2026-11-01',
  hasta: '2026-11-21',
  total_lineas: 3,
  secciones: [seccion(1, 'Arepa'), seccion(2, 'Pizza'), seccion(3, 'Tequeños')],
  totales: {
    ingreso_total: '6.02', costo_total: '3.01', costo_con_margen_total: '3.01', ganancia_monto: '3.01', ganancia_pct: '50.00',
  },
};

function montar(reporte = REPORTE) {
  global.fetch = vi.fn(() => Promise.resolve({ ok: true, json: () => Promise.resolve(reporte) }));
  return render(<AnalystMargenGananciaDetalladoPage isMobile={false} onBack={() => {}} />);
}

describe('Detalle de margen por plato — totales del período', () => {
  beforeEach(() => vi.stubGlobal('print', () => {}));
  afterEach(() => vi.restoreAllMocks());

  it('sin filtro muestra los totales del servidor y no la suma de los totales redondeados de cada plato', async () => {
    montar();
    expect(await screen.findAllByText(/\$3,01/)).not.toHaveLength(0);
    expect(screen.getByText('$6,02')).toBeTruthy();
    expect(screen.queryByText('$6,00')).toBeNull();
    expect(screen.queryByText('$3,00')).toBeNull();
  });

  it('con un plato elegido suma solo sus ventas', async () => {
    montar();
    await screen.findByText('$6,02');
    const buscador = screen.getByPlaceholderText(/Buscar plato/);
    fireEvent.focus(buscador);
    fireEvent.change(buscador, { target: { value: 'pizz' } });
    const sugerencia = await screen.findByText('Pizza', { selector: 'span' });
    fireEvent.mouseDown(sugerencia);
    fireEvent.click(sugerencia);
    expect((await screen.findAllByText('$2,00')).length).toBeGreaterThan(0);
    expect(screen.queryByText('$6,02')).toBeNull();
  });

  it('una nota abonada a medias lleva su etiqueta con el porcentaje cobrado', async () => {
    montar();
    expect(await screen.findByText('cobrado 60%')).toBeTruthy();
  });

  const reporteConDescuento = () => {
    const plato = seccion(1, 'Pizza');
    Object.assign(plato, { total_ingreso: '16.00', total_costo: '4.00', total_costo_con_margen: '4.00', total_ganancia_monto: '12.00' });
    Object.assign(plato.filas[0], { ingreso_bruto: '20.00', descuento: '4.00', ingreso: '16.00', costo: '4.00', costo_con_margen: '4.00', ganancia_monto: '12.00' });
    return {
      ...REPORTE, total_lineas: 1, secciones: [plato],
      totales: { ingreso_total: '16.00', costo_total: '4.00', costo_con_margen_total: '4.00', ganancia_monto: '12.00', ganancia_pct: '75.00' },
      resumen_ventas: {
        productos_bruto: '20.00', descuentos_productos: '4.00', productos_neto: '16.00', servicios_total: '2.40', delivery_total: '1.60',
        impuestos_total: '0.00', propinas_total: '0.00', ajustes_notas_total: '0.00', ajustes_notas: [], redondeo_total: '0.00',
        ingreso_total: '20.00', ganancia_monto: '16.00', ganancia_pct: '80.00',
      },
    };
  };

  it('muestra ingreso neto, descuento, servicios y delivery separados y total general del servidor', async () => {
    montar(reporteConDescuento());
    const desglose = await screen.findByLabelText('Desglose de ventas del período');
    expect(within(desglose).getByText('Descuentos en productos').parentElement.textContent).toContain('$-4,00');
    expect(within(desglose).getByText('Servicios adicionales').parentElement.textContent).toContain('$2,40');
    expect(within(desglose).getByText('Delivery').parentElement.textContent).toContain('$1,60');
    expect(within(desglose).getByText('Ventas totales').parentElement.textContent).toContain('$20,00');
    expect(screen.getByText('Ingreso total').parentElement.textContent).toContain('$20,00');
    expect(screen.getByText('Ganancia total').parentElement.textContent).toContain('$16,00');
    expect(screen.getByText('Antes: $20,00 · Descuento: $4,00')).toBeTruthy();
  });

  it('al filtrar un plato excluye cargos generales de sus totales y al quitarlo restaura la conciliación', async () => {
    montar(reporteConDescuento());
    await screen.findByLabelText('Desglose de ventas del período');
    const buscador = screen.getByPlaceholderText(/Buscar plato/);
    fireEvent.focus(buscador);
    fireEvent.change(buscador, { target: { value: 'pizz' } });
    fireEvent.click(await screen.findByText('Pizza', { selector: 'span' }));
    expect(screen.queryByLabelText('Desglose de ventas del período')).toBeNull();
    expect(screen.getByText('Ingreso total').parentElement.textContent).toContain('$16,00');
    expect(screen.getByText('Ganancia total').parentElement.textContent).toContain('$12,00');
    fireEvent.click(screen.getByRole('button', { name: /Quitar filtro/ }));
    expect(screen.getByLabelText('Desglose de ventas del período')).toBeTruthy();
  });

  it('identifica ajustes históricos por nota y muestra el redondeo aparte', async () => {
    const reporte = reporteConDescuento();
    Object.assign(reporte.resumen_ventas, {
      ingreso_total: '15.01', ajustes_notas_total: '-5.00', redondeo_total: '0.01',
      ajustes_notas: [{ nota_entrega_id: 124, nota_entrega_codigo: '00000124', fecha_hora: '2026-12-01T20:00:00-04:00', monto: '-5.000000' }],
    });
    montar(reporte);
    const desglose = await screen.findByLabelText('Desglose de ventas del período');
    expect(within(desglose).getByText('Ajustes de notas').parentElement.textContent).toContain('$-5,00');
    expect(within(desglose).getByText('Redondeo').parentElement.textContent).toContain('$0,01');
    expect(within(desglose).getByText(/Nota 00000124/)).toBeTruthy();
  });
});

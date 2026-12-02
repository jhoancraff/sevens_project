import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import MesasAtendidasPage from '../MesasAtendidasPage';

const cuentas = [{
  mesa_id: 7,
  mesa_numero: 7,
  estado: 'abierta',
  total: '27.00',
  pedidos: [
    {
      id: 11, cliente: 'Ana', estado: 'en_preparacion', total: '18.00', impreso: true,
      detalles: [
        { id: 101, producto_nombre: 'Carne en vara', cantidad: 1, estado: 'entregado' },
        { id: 103, producto_nombre: 'Jugo', cantidad: 1, estado: 'en_preparacion' },
        { id: 104, producto_nombre: 'Té', cantidad: 1, estado: 'en_preparacion' },
      ],
    },
    {
      id: 12, grupo_id: 12, cliente: 'Luis', estado: 'entregado', total: '9.00', impreso: true,
      detalles: [{ id: 102, producto_nombre: 'Pollo', cantidad: 1 }],
    },
  ],
}];

function montar(avisar) {
  vi.stubGlobal('fetch', vi.fn(async (url) => ({
    ok: true,
    json: async () => String(url).includes('mesas-atendidas') ? { ok: true, mesas: cuentas } : { ok: true },
  })));
  render(<MesasAtendidasPage autoAbrir={{ mesaId: 7, token: 1 }} onAddRoundToTable={avisar} />);
}

describe('Rondas en el mismo pedido', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('envía el número del pedido seleccionado al agregar una ronda', async () => {
    const abrirRonda = vi.fn();
    montar(abrirRonda);
    const botones = await screen.findAllByRole('button', { name: 'Agregar ronda' });
    expect(botones).toHaveLength(2);
    fireEvent.click(botones[0]);
    expect(abrirRonda).toHaveBeenCalledWith(expect.objectContaining({ mesaId: 7, pedidoDestinoId: 11, cliente: 'Ana' }));
    fireEvent.click(botones[1]);
    expect(abrirRonda).toHaveBeenLastCalledWith(expect.objectContaining({ mesaId: 7, pedidoDestinoId: 12, cliente: 'Luis' }));
  });

  it('exige marcar los productos faltantes y solo manda sus identificadores', async () => {
    montar(vi.fn());
    const botones = await screen.findAllByRole('button', { name: 'Reimprimir productos' });
    fireEvent.click(botones[0]);
    const dialogo = within(screen.getByRole('alertdialog'));
    const enviar = dialogo.getByRole('button', { name: 'Reimprimir selección' });
    expect(enviar).toBeDisabled();
    expect(dialogo.getByRole('checkbox', { name: /Carne en vara/ })).not.toBeChecked();
    fireEvent.click(dialogo.getByRole('checkbox', { name: /Jugo/ }));
    fireEvent.click(enviar);
    await waitFor(() => expect(fetch).toHaveBeenCalledWith('/api/pedidos/11/reimprimir-comanda/', expect.objectContaining({
      method: 'POST', body: JSON.stringify({ destinos: [], detalle_ids: [103] }),
    })));
  });
});

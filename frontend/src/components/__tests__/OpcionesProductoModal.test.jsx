import { fireEvent, render, screen, within } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import OpcionesProductoModal from '../OpcionesProductoModal';

it('ofrece los frappés configurados y cuenta las repeticiones hasta el máximo', () => {
  const product = {
    id: 1,
    nombre: 'Promoción de pollo asado',
    grupos_opciones: [
      { id: 11, nombre: 'Frappé', categoria_opciones_id: 21, maximo_selecciones: 2, productos_configurados_ids: [31, 32] },
      { id: 12, nombre: 'Acompañantes', categoria_opciones_id: 22, maximo_selecciones: 4, productos_configurados_ids: [] },
    ],
  };
  const fresa = { id: 31, nombre: 'Frappé de fresa', categoria_id: 21 };
  const mango = { id: 32, nombre: 'Frappé de mango', categoria_id: 21 };
  const yuca = { id: 33, nombre: 'Yuca', categoria_id: 22 };
  const sangria = { id: 34, nombre: 'Frappé de sangría', categoria_id: 21 };
  const onConfirm = vi.fn();
  render(
    <OpcionesProductoModal product={product} products={[fresa, mango, yuca, sangria]} onConfirm={onConfirm} onClose={vi.fn()} />
  );

  const grupo = within(screen.getByRole('group', { name: 'Frappé' }));
  expect(grupo.queryByText(sangria.nombre)).toBeNull();
  const sumarFresa = grupo.getByRole('button', { name: 'Sumar Frappé de fresa' });
  const restarFresa = grupo.getByRole('button', { name: 'Restar Frappé de fresa' });
  const sumarMango = grupo.getByRole('button', { name: 'Sumar Frappé de mango' });
  const restarMango = grupo.getByRole('button', { name: 'Restar Frappé de mango' });
  expect(restarFresa.disabled).toBe(true);

  fireEvent.click(sumarFresa);
  fireEvent.click(sumarFresa);
  expect(grupo.getByText(/2\/2 seleccionadas/)).toBeTruthy();
  expect(sumarFresa.disabled).toBe(true);
  expect(sumarMango.disabled).toBe(true);
  expect(restarFresa.disabled).toBe(false);

  fireEvent.click(restarFresa);
  expect(grupo.getByText(/1\/2 seleccionadas/)).toBeTruthy();
  expect(sumarMango.disabled).toBe(false);
  fireEvent.click(sumarMango);
  expect(sumarFresa.disabled).toBe(true);
  fireEvent.click(restarMango);
  fireEvent.click(sumarFresa);

  fireEvent.click(screen.getByRole('button', { name: 'Sumar Yuca' }));
  fireEvent.click(screen.getByRole('button', { name: 'Agregar al pedido' }));
  expect(onConfirm).toHaveBeenCalledWith([
    { grupoId: 11, productoId: 31, nombre: fresa.nombre, precioAdicional: 0 },
    { grupoId: 11, productoId: 31, nombre: fresa.nombre, precioAdicional: 0 },
    { grupoId: 12, productoId: 33, nombre: yuca.nombre, precioAdicional: 0 },
  ]);
});

const carnePorPeso = {
  id: 1,
  nombre: 'Carne en vara',
  grupos_opciones: [{
    id: 11,
    nombre: 'Contornos',
    categoria_opciones_id: 21,
    maximo_selecciones: 2,
    peso_minimo_selecciones_gramos: 750,
    maximo_selecciones_desde_peso: 4,
  }],
};
const yuca = { id: 31, nombre: 'Yuca', categoria_id: 21 };
const papas = { id: 32, nombre: 'Papas', categoria_id: 21 };

it.each([[749, 2], [750, 4], [1000, 4]])('limita una porción de %i g a %i contornos', (pesoGramos, maximo) => {
  const onConfirm = vi.fn();
  render(
    <OpcionesProductoModal
      product={carnePorPeso}
      products={[yuca, papas]}
      pesoGramos={pesoGramos}
      onConfirm={onConfirm}
      onClose={vi.fn()}
    />
  );

  const sumar = screen.getByRole('button', { name: 'Sumar Yuca' });
  for (let seleccion = 0; seleccion < maximo; seleccion += 1) {
    fireEvent.click(sumar);
  }
  expect(sumar).toBeDisabled();
  expect(screen.getByText(new RegExp(String(maximo) + '/' + String(maximo) + ' seleccionadas'))).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Agregar al pedido' }));
  expect(onConfirm.mock.calls[0][0]).toHaveLength(maximo);
});

it('pide quitar las selecciones que exceden el máximo al bajar el peso', () => {
  const onConfirm = vi.fn();
  const opcionesIniciales = [yuca, yuca, papas, papas].map(({ id, nombre }) => (
    { grupoId: 11, productoId: id, nombre, precioAdicional: 0 }
  ));
  render(
    <OpcionesProductoModal
      product={carnePorPeso}
      products={[yuca, papas]}
      pesoGramos={700}
      opcionesIniciales={opcionesIniciales}
      onConfirm={onConfirm}
      onClose={vi.fn()}
    />
  );

  expect(screen.getByRole('alert')).toHaveTextContent('quita 2 selecciones');
  const confirmar = screen.getByRole('button', { name: 'Agregar al pedido' });
  fireEvent.click(confirmar);
  expect(onConfirm).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Restar Yuca' }));
  fireEvent.click(screen.getByRole('button', { name: 'Restar Yuca' }));
  fireEvent.click(confirmar);
  expect(onConfirm).toHaveBeenCalledWith(opcionesIniciales.slice(2));
});

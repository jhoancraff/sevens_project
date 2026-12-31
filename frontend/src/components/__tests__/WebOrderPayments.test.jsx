import { afterEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { CustomerMessageCard, PaymentMethodsManager, buildCustomerMessage } from '../WebOrderPayments';

const order = { nombre:'Cliente', referencia:'SEV-W000001', tipo_pedido:'llevar', telefono:'04000000000', cedula:'12345678',
  detalle:[{nombre:'COMPARTE SEVEN',cantidad:1,subtotal:'49.00'}] };
const quote = {total:'52.00',total_bs:'49440.06',tasa_bcv:'950.7704',detalle:[...order.detalle,{nombre:'EMPAQUE',cantidad:1,subtotal:'3.00'}]};
const method = {id:7,nombre:'Pago móvil prueba',tipo:'pago_movil',moneda:'VES',titular:'Comercio prueba',banco:'Banco prueba',documento:'J-00000000-0',telefono:'04000000001',activo:true};
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it('generates customer message with complete order, both totals, selected payment details and copies it', async () => {
  const clipboard = {writeText:vi.fn().mockResolvedValue(undefined)};
  Object.defineProperty(navigator,'clipboard',{configurable:true,value:clipboard});
  render(<CustomerMessageCard order={order} quote={quote} methods={[method,{...method,id:8,nombre:'Inactivo',activo:false}]} />);
  expect(screen.queryByRole('button',{name:'Copiar mensaje'})).not.toBeInTheDocument();
  expect(screen.queryByRole('option',{name:/Inactivo/})).not.toBeInTheDocument();
  fireEvent.change(screen.getByLabelText('Método de pago'),{target:{value:'7'}});
  const msg=screen.getByLabelText('Mensaje para copiar');
  expect(msg.value).toContain('COMPARTE SEVEN');
  expect(msg.value).toContain('EMPAQUE');
  expect(msg.value).toContain('$52.00 / Bs. 49.440,06');
  expect(msg.value).toContain('Monto a pagar: Bs. 49.440,06');
  expect(msg.value).toContain('J-00000000-0');
  expect(msg.value).not.toContain(order.cedula);
  expect(msg.value).not.toContain(method.titular);
  expect(msg.value).not.toContain('Tasa BCV');
  expect(msg.value).not.toMatch(/\p{Extended_Pictographic}/u);
  fireEvent.click(screen.getByRole('button',{name:'Copiar mensaje'}));
  await waitFor(()=>expect(clipboard.writeText).toHaveBeenCalledWith(msg.value));
  expect(buildCustomerMessage(order,quote,{...method,moneda:'USD'})).toContain('Monto a pagar: $52.00');
});

it('submits a new payment method, edits and deletes the selected method', async () => {
  const fetchMock=vi.fn(async()=>({ok:true,json:async()=>({ok:true})}));
  vi.stubGlobal('fetch',fetchMock);
  vi.spyOn(window,'confirm').mockReturnValue(true);
  const refresh=vi.fn().mockResolvedValue(undefined);
  render(<PaymentMethodsManager methods={[method]} refresh={refresh} />);
  fireEvent.click(screen.getByRole('button',{name:/Métodos de pago/}));
  fireEvent.click(screen.getByRole('button',{name:'Nuevo método'}));
  for (const [field,value] of [['Nombre del método','Pago móvil nueva'],['Titular','Prueba'],['Banco (nombre y código)','Banco prueba'],['Cédula / RIF','J-00000000-0'],['Teléfono','04000000002']]) {
    fireEvent.change(screen.getByLabelText(field),{target:{value}});
  }
  fireEvent.click(screen.getByRole('button',{name:'Guardar método'}));
  await screen.findByText('Método guardado.');
  expect(fetchMock.mock.calls[0][1].method).toBe('POST');
  expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toMatchObject({nombre:'Pago móvil nueva',tipo:'pago_movil',moneda:'VES'});
  fireEvent.click(screen.getByRole('button',{name:'Editar Pago móvil prueba'}));
  fireEvent.change(screen.getByLabelText('Nombre del método'),{target:{value:'Cambio'}});
  fireEvent.click(screen.getByRole('button',{name:'Guardar método'}));
  await waitFor(()=>expect(fetchMock.mock.calls[1][1].method).toBe('PUT'));
  await screen.findByText('Método guardado.');
  fireEvent.click(screen.getByRole('button',{name:'Eliminar Pago móvil prueba'}));
  await screen.findByText('Método eliminado.');
  expect(fetchMock.mock.calls[2][1].method).toBe('DELETE');
  expect(refresh).toHaveBeenCalledTimes(3);
}, 20000);

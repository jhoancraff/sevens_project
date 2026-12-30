from datetime import timedelta
from decimal import Decimal
from uuid import uuid4
from unittest.mock import patch

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from .models import (
    VGAbonoCompra, VGAbonoGasto, VGCierreCaja, VGCierreConciliacion, VGConciliacionMovimiento, VGCuentaManual, VGExtractoBancario,
    VGIngresoExtra, VGMetodoPago, VGMovimientoBancario, VGMovimientoCuentaManual,
    VGPago, VGRol, VGTasaCambio, VGUsuario,
)
from .reportes import disponibilidad_por_cuenta, efectivo_esperado_dia, flujo_banco_rango as flujo_bancario_rango
from .conciliacion_bancaria import AccionInvalida, _cargar_pool, confirmar_vinculo


class CuentasManualesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = VGUsuario.objects.create_superuser(username='cuentas_admin', cedula='cuentas-admin')
        rol, _ = VGRol.objects.get_or_create(nombre_role='Cajera')
        cls.cajera = VGUsuario.objects.create_user(username='cuentas_caja', cedula='cuentas-caja', id_role=rol)
        cls.banco = VGMetodoPago.objects.create(nombre='Banco prueba cuentas', moneda='VES', cuenta_bancaria='Banco prueba')
        cls.caja = VGMetodoPago.objects.create(nombre='Caja prueba cuentas', moneda='USD', es_efectivo=True)

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.admin)
        self.pagar = reverse('cuentas-manuales-por-pagar')
        self.cobrar = reverse('cuentas-manuales-por-cobrar')
        self.datos = {
            'nombre': 'Banco de prueba', 'motivo': 'Préstamo recibido', 'referencia': 'OB-321',
            'fecha': timezone.localdate().isoformat(), 'moneda': 'VES', 'monto': '12000.57',
        }
        self.client.get(self.pagar)
        self.csrf = self.client.cookies['csrftoken'].value

    def _post(self, url, **datos):
        return self.client.post(
            url, {**self.datos, **datos}, content_type='application/json', HTTP_X_CSRFTOKEN=self.csrf,
        )

    def test_crea_obligacion_y_prestamo_con_un_solo_desembolso(self):
        pagar = self._post(self.pagar)
        self.assertEqual(pagar.status_code, 201, pagar.content)
        self.assertEqual(pagar.json()['cuenta']['monto'], '12000.57')
        prestamo = {
            'tipo': 'prestamo_empleado', 'nombre': 'Empleado de prueba',
            'motivo': 'Préstamo al personal', 'moneda': 'USD', 'monto': '100.50', 'metodo_pago_id': self.caja.pk,
        }
        cobrar = self._post(self.cobrar, **prestamo)
        self.assertEqual(cobrar.status_code, 201, cobrar.content)
        self.assertEqual(self._post(self.cobrar, **prestamo).status_code, 200)
        self.assertEqual(VGMovimientoCuentaManual.objects.count(), 1)
        movimiento = VGMovimientoCuentaManual.objects.get()
        self.assertEqual((movimiento.tipo, movimiento.importe), ('desembolso', Decimal('100.50')))
        filtrado = self.client.get(self.cobrar, {'q': 'personal'}).json()['cuentas']
        self.assertEqual(filtrado, [cobrar.json()['cuenta']])
        self.assertEqual(self.client.get(self.pagar).json()['cuentas'], [pagar.json()['cuenta']])
        for modelo in (VGAbonoCompra, VGAbonoGasto, VGIngresoExtra, VGPago):
            self.assertFalse(modelo.objects.exists())

    def test_prestamo_recibe_abonos_parciales_y_refleja_los_movimientos(self):
        prestamo = {
            'tipo': 'prestamo_empleado', 'nombre': 'Empleado de prueba', 'motivo': 'Préstamo al personal',
            'monto': '1000', 'metodo_pago_id': self.banco.pk, 'tasa': '100',
        }
        sin_cuenta = self._post(self.cobrar, **{**prestamo, 'metodo_pago_id': None})
        self.assertEqual(sin_cuenta.status_code, 400)
        self.assertFalse(VGCuentaManual.objects.exists())
        creada = self._post(self.cobrar, **prestamo)
        self.assertEqual(creada.status_code, 201, creada.content)
        cuenta = creada.json()['cuenta']
        url = reverse('cuenta-manual-abono', args=[cuenta['id']])
        datos = {
            'metodo_pago_id': self.banco.pk, 'monto': '400', 'fecha': self.datos['fecha'],
            'referencia': 'PAGO-001', 'tasa': '100', 'operacion_id': str(uuid4()),
        }

        def abonar(**cambios):
            return self.client.post(
                url, {**datos, **cambios}, content_type='application/json', HTTP_X_CSRFTOKEN=self.csrf,
            )

        primero = abonar()
        self.assertEqual(primero.status_code, 201, primero.content)
        self.assertEqual(primero.json()['cuenta']['saldo_pendiente'], '600.00')
        self.assertEqual(primero.json()['cuenta']['estado'], 'pendiente')
        self.assertEqual(abonar().status_code, 200)
        self.assertEqual(abonar(monto='600.01', operacion_id=str(uuid4())).status_code, 400)
        segundo = abonar(monto='6', metodo_pago_id=self.caja.pk, referencia='CAJA-002', operacion_id=str(uuid4()))
        self.assertEqual(segundo.status_code, 201, segundo.content)
        self.assertEqual(segundo.json()['cuenta']['saldo_pendiente'], '0.00')
        self.assertEqual(segundo.json()['cuenta']['estado'], 'pagado')
        self.assertEqual(VGMovimientoCuentaManual.objects.count(), 3)
        fecha = timezone.localdate()
        flujo = flujo_bancario_rango(fecha, fecha, [self.banco.pk])
        self.assertEqual((flujo['entrada'], flujo['salida']), (Decimal('400'), Decimal('1000')))
        saldos, _ = disponibilidad_por_cuenta(fecha)
        caja = next(fila for fila in saldos if fila['id'] == self.caja.pk)
        self.assertEqual(caja['saldo_disponible'], Decimal('6'))

    def test_prestamo_en_dolares_desembolsa_el_importe_exacto_en_bolivares(self):
        datos = {
            'tipo': 'prestamo_empleado', 'nombre': 'Empleado de prueba', 'motivo': 'Préstamo al personal',
            'moneda': 'USD', 'monto': '100.01', 'metodo_pago_id': self.banco.pk,
        }
        self.assertEqual(self._post(self.cobrar, **datos).status_code, 400)
        self.assertFalse(VGCuentaManual.objects.exists())
        creada = self._post(self.cobrar, **datos, desembolso_bs='12345.67')
        self.assertEqual(creada.status_code, 201, creada.content)
        self.assertEqual(creada.json()['cuenta']['saldo_pendiente'], '100.01')
        self.assertEqual(self._post(self.cobrar, **datos, desembolso_bs='12345.67').status_code, 200)
        self.assertEqual(self._post(self.cobrar, **datos, desembolso_bs='12345.68').status_code, 409)
        movimiento = VGMovimientoCuentaManual.objects.get()
        self.assertEqual(movimiento.moneda, 'VES')
        self.assertEqual(movimiento.importe, Decimal('12345.67'))
        self.assertEqual(movimiento.monto, Decimal('100.01'))
        fecha = timezone.localdate()
        flujo = flujo_bancario_rango(fecha, fecha, [self.banco.pk])
        self.assertEqual(flujo['salida'], Decimal('12345.67'))
        self.assertEqual(flujo['saldo_final'], Decimal('-12345.67'))

    def test_descuentos_de_nomina_saldan_el_prestamo_sin_entrada_de_caja(self):
        creada = self._post(
            self.cobrar, tipo='prestamo_empleado', nombre='Empleado prueba nómina',
            moneda='USD', monto='200', metodo_pago_id=self.caja.pk,
        )
        self.assertEqual(creada.status_code, 201, creada.content)
        cuenta = creada.json()['cuenta']
        self.assertEqual(cuenta['estado'], 'pendiente')
        url = reverse('cuenta-manual-abono', args=[cuenta['id']])

        def descuento(monto, referencia):
            return self.client.post(url, {
                'tipo': 'descuento_nomina', 'fecha': self.datos['fecha'], 'monto': monto,
                'referencia': referencia, 'operacion_id': str(uuid4()),
            }, content_type='application/json', HTTP_X_CSRFTOKEN=self.csrf)

        self.assertEqual(descuento('50', '').status_code, 400)
        self.assertEqual(descuento('50', 'REC-01').json()['cuenta']['saldo_pendiente'], '150.00')
        self.assertEqual(descuento('50', 'REC-01').status_code, 409)
        pendientes = self.client.get(self.cobrar, {'estado': 'pendiente'}).json()
        self.assertEqual(len(pendientes['cuentas']), 1)
        self.assertEqual(pendientes['resumen']['activas'], 1)
        importes = pendientes['resumen']['monedas']['USD']
        self.assertEqual((Decimal(importes['total']), Decimal(importes['pendiente'])), (Decimal('200'), Decimal('150')))
        self.assertEqual(descuento('150.01', 'REC-02').status_code, 400)
        pagada = descuento('150', 'REC-02').json()['cuenta']
        self.assertEqual((pagada['saldo_pendiente'], pagada['estado']), ('0.00', 'pagado'))
        self.assertEqual(self.client.get(self.cobrar, {'estado': 'pendiente'}).json()['cuentas'], [])
        pagadas = self.client.get(self.cobrar, {'estado': 'pagado'}).json()
        self.assertEqual(pagadas['cuentas'], [pagada])
        self.assertEqual(pagadas['resumen'], {'activas': 0, 'monedas': {}})
        saldos, _ = disponibilidad_por_cuenta(timezone.localdate())
        caja = next(fila for fila in saldos if fila['id'] == self.caja.pk)
        self.assertEqual(caja['saldo_disponible'], Decimal('-200'))

    def test_reintento_devuelve_la_misma_cuenta_y_conflicto_protege_la_referencia(self):
        cuenta = self._post(self.pagar).json()['cuenta']
        repetida = self._post(self.pagar, nombre=' BANCO de prueba ', referencia='ob-321')
        self.assertEqual(repetida.status_code, 200, repetida.content)
        self.assertEqual(repetida.json()['cuenta']['id'], cuenta['id'])
        self.assertEqual(self._post(self.pagar, monto='80').status_code, 409)
        self.assertEqual(VGCuentaManual.objects.count(), 1)

    def test_valida_campos_y_permisos(self):
        for datos in ({'tipo': 'prestamo_empleado'}, {'monto': 'NaN'}, {'monto': '1.001'},
                      {'moneda': 'EUR'}, {'referencia': ' '}, {'fecha': '9999-01-01'}):
            with self.subTest(datos=datos):
                self.assertEqual(self._post(self.pagar, **datos).status_code, 400)
        sin_token = self.client.post(self.pagar, self.datos, content_type='application/json')
        self.assertEqual(sin_token.status_code, 403)
        self.client.force_login(self.cajera)
        self.assertEqual(self.client.get(self.cobrar).status_code, 401)
        self.assertEqual(self._post(self.cobrar).status_code, 401)
        self.assertFalse(VGCuentaManual.objects.exists())

    def test_cuenta_por_pagar_abonos_en_bs_con_tasa_explicita_y_bcv(self):
        fecha = timezone.localdate()
        VGTasaCambio.objects.update_or_create(fecha=fecha, defaults={'tasa': Decimal('100'), 'fuente': 'BCV'})
        cuenta = self._post(self.pagar, moneda='USD', monto='100').json()['cuenta']
        url = reverse('cuenta-manual-pagar-abono', args=[cuenta['id']])
        datos = {
            'metodo_pago_id': self.banco.pk, 'monto': '4000', 'fecha': fecha.isoformat(),
            'referencia': 'AB-01', 'tasa': '200', 'operacion_id': str(uuid4()),
        }

        def abonar(**cambios):
            return self.client.post(url, {**datos, **cambios}, content_type='application/json', HTTP_X_CSRFTOKEN=self.csrf)

        primero = abonar()
        self.assertEqual(primero.status_code, 201, primero.content)
        self.assertEqual(primero.json()['cuenta']['saldo_pendiente'], '80.00')
        self.assertEqual(primero.json()['cuenta']['movimientos'][0]['tasa'], '200.0000')
        self.assertEqual(abonar().status_code, 200)
        self.assertEqual(abonar(tasa='100').status_code, 409)
        for cambios in (
            {'monto': '8001', 'tasa': ''}, {'tasa': '0'}, {'tasa': 'NaN'},
            {'tipo': 'descuento_nomina', 'referencia': 'NOM-01'},
        ):
            self.assertEqual(abonar(**{**cambios, 'operacion_id': str(uuid4())}).status_code, 400)
        with patch('sevens.cuentas_manuales_views.tasa_cambio_para_registro') as fallback:
            segundo = abonar(monto='8000', tasa='', referencia='AB-02', operacion_id=str(uuid4()))
        fallback.assert_not_called()
        self.assertEqual(segundo.status_code, 201, segundo.content)
        pagada = segundo.json()['cuenta']
        self.assertEqual((pagada['saldo_pendiente'], pagada['estado']), ('0.00', 'pagado'))
        self.assertEqual(pagada['movimientos'][1]['tasa'], '100.0000')
        self.assertEqual(self.client.get(self.pagar, {'estado': 'pendiente'}).json()['cuentas'], [])
        self.assertEqual(self.client.get(self.pagar, {'estado': 'pagado'}).json()['cuentas'], [pagada])
        self.assertEqual(VGMovimientoCuentaManual.objects.count(), 2)
        flujo = flujo_bancario_rango(fecha, fecha, [self.banco.pk])
        self.assertEqual((flujo['entrada'], flujo['salida'], flujo['saldo_final']), (Decimal('0'), Decimal('12000'), Decimal('-12000')))
        saldos, _ = disponibilidad_por_cuenta(fecha)
        banco = next(fila for fila in saldos if fila['id'] == self.banco.pk)
        self.assertEqual(banco['saldo_disponible'], Decimal('-100'))
        self.assertEqual(len([c for c in _cargar_pool('Banco prueba', fecha, fecha, False) if c.tipo == 'cuenta_manual']), 2)
        self.assertFalse([c for c in _cargar_pool('Banco prueba', fecha, fecha, True) if c.tipo == 'cuenta_manual'])
        self.assertEqual(abonar(operacion_id=str(uuid4())).status_code, 400)
        cobrar_url = reverse('cuenta-manual-abono', args=[cuenta['id']])
        self.assertEqual(self.client.post(cobrar_url, datos, content_type='application/json', HTTP_X_CSRFTOKEN=self.csrf).status_code, 404)
        self.client.force_login(self.cajera)
        self.assertEqual(abonar().status_code, 401)

    def test_abono_por_pagar_anterior_a_la_cuenta_conserva_fecha_y_tasa_historicas(self):
        hoy = timezone.localdate()
        ayer = hoy - timedelta(days=1)
        VGTasaCambio.objects.update_or_create(fecha=ayer, defaults={'tasa': Decimal('100'), 'fuente': 'BCV'})
        VGTasaCambio.objects.update_or_create(fecha=hoy, defaults={'tasa': Decimal('200'), 'fuente': 'BCV'})
        cuenta = self._post(self.pagar, moneda='USD', monto='100').json()['cuenta']
        url = reverse('cuenta-manual-pagar-abono', args=[cuenta['id']])
        datos = {'metodo_pago_id': self.banco.pk, 'monto': '2500', 'fecha': ayer.isoformat(),
                 'operacion_id': str(uuid4())}
        respuesta = self._post(url, **datos)
        self.assertEqual(respuesta.status_code, 201, respuesta.content)
        registro = respuesta.json()['cuenta']
        self.assertEqual(registro['fecha'], hoy.isoformat())
        self.assertEqual(registro['saldo_pendiente'], '75.00')
        self.assertEqual(registro['movimientos'][0]['fecha'], ayer.isoformat())
        self.assertEqual(registro['movimientos'][0]['tasa'], '100.0000')
        self.assertEqual(self._post(url, **datos).status_code, 200)
        self.assertEqual(VGMovimientoCuentaManual.objects.count(), 1)
        self.assertEqual(flujo_bancario_rango(ayer, ayer, [self.banco.pk])['salida'], Decimal('2500'))
        self.assertEqual(flujo_bancario_rango(hoy, hoy, [self.banco.pk])['salida'], Decimal('0'))
        for fecha in ((hoy + timedelta(days=1)).isoformat(), 'fecha-invalida'):
            respuesta = self._post(url, **{**datos, 'fecha': fecha, 'operacion_id': str(uuid4())})
            self.assertEqual(respuesta.status_code, 400, respuesta.content)
        self.assertEqual(VGMovimientoCuentaManual.objects.count(), 1)

    def test_abono_anterior_respeta_cierres_y_limites_de_cuentas_por_cobrar(self):
        ayer = timezone.localdate() - timedelta(days=1)
        cuenta = self._post(self.pagar, moneda='USD', monto='50').json()['cuenta']
        url = reverse('cuenta-manual-pagar-abono', args=[cuenta['id']])
        VGCierreCaja.objects.create(fecha=ayer)
        respuesta = self._post(url, metodo_pago_id=self.caja.pk, monto='15', fecha=ayer.isoformat(),
                               operacion_id=str(uuid4()))
        self.assertEqual(respuesta.status_code, 409, respuesta.content)
        self.assertFalse(VGMovimientoCuentaManual.objects.exists())
        for tipo in ('general', 'prestamo_empleado'):
            cuenta = self._post(self.cobrar, tipo=tipo, moneda='USD', monto='50',
                                referencia=tipo, metodo_pago_id=self.caja.pk).json()['cuenta']
            url = reverse('cuenta-manual-abono', args=[cuenta['id']])
            respuesta = self._post(url, metodo_pago_id=self.caja.pk, monto='15', fecha=ayer.isoformat(),
                                   operacion_id=str(uuid4()))
            self.assertEqual(respuesta.status_code, 400, respuesta.content)
            self.assertIn('anterior a la deuda', respuesta.json()['message'])
        self.assertFalse(VGMovimientoCuentaManual.objects.filter(tipo='abono').exists())

    def test_abono_por_pagar_en_efectivo_disminuye_caja(self):
        cuenta = self._post(self.pagar, moneda='USD', monto='50').json()['cuenta']
        url = reverse('cuenta-manual-pagar-abono', args=[cuenta['id']])
        respuesta = self.client.post(url, {
            'metodo_pago_id': self.caja.pk, 'monto': '15', 'fecha': self.datos['fecha'],
            'operacion_id': str(uuid4()),
        }, content_type='application/json', HTTP_X_CSRFTOKEN=self.csrf)
        self.assertEqual(respuesta.status_code, 201, respuesta.content)
        self.assertEqual(respuesta.json()['cuenta']['saldo_pendiente'], '35.00')
        self.assertEqual(efectivo_esperado_dia(timezone.localdate()), Decimal('-15'))

    def test_anula_abonos_generales_conservando_auditoria_y_revirtiendo_banco(self):
        fecha = timezone.localdate()
        for direccion in ('pagar', 'cobrar'):
            with self.subTest(direccion=direccion):
                lista = reverse(f'cuentas-manuales-por-{direccion}')
                cuenta = self._post(lista, moneda='USD', monto='100').json()['cuenta']
                url_abono = f'{lista}{cuenta["id"]}/abonos/'
                datos = {'metodo_pago_id': self.banco.pk, 'monto': '20000', 'tasa': '200',
                         'fecha': self.datos['fecha'], 'operacion_id': str(uuid4()), 'referencia': 'AB-ERR'}
                pagada = self._post(url_abono, **datos).json()['cuenta']
                self.assertEqual(pagada['estado'], 'pagado')
                abono_id = pagada['movimientos'][0]['id']
                url = reverse(f'cuenta-manual-{direccion}-abono-anular', args=[cuenta['id'], abono_id])
                anular_cuenta = reverse(f'cuenta-manual-{direccion}-anular', args=[cuenta['id']])
                self.assertEqual(self._post(anular_cuenta, motivo='Error de carga').status_code, 409)
                self.assertEqual(self._post(url, motivo=' ').status_code, 400)
                anulada = self._post(url, motivo='Pago cargado por duplicado')
                self.assertEqual(anulada.status_code, 200, anulada.content)
                registro = anulada.json()['cuenta']
                self.assertEqual((registro['saldo_pendiente'], registro['estado']), ('100.00', 'pendiente'))
                self.assertEqual(registro['movimientos'][0]['anulado_por'], self.admin.username)
                self.assertEqual(registro['movimientos'][0]['motivo_anulacion'], 'Pago cargado por duplicado')
                self.assertEqual(self._post(url, motivo='Segundo intento').json()['cuenta'], registro)
                self.assertEqual(self._post(url_abono, **datos).status_code, 409)
                self.assertEqual(self.client.get(lista, {'estado': 'pendiente'}).json()['cuentas'], [registro])
                resumen = self.client.get(lista).json()['resumen']['monedas']['USD']
                self.assertEqual(Decimal(resumen['pendiente']), Decimal('100'))
                self.assertEqual(self.client.get(lista, {'estado': 'pagado'}).json()['cuentas'], [])
                flujo = flujo_bancario_rango(fecha, fecha, [self.banco.pk])
                self.assertEqual((flujo['entrada'], flujo['salida'], flujo['saldo_final']), (Decimal('0'),) * 3)
                self.assertFalse([c for c in _cargar_pool('Banco prueba', fecha, fecha, direccion == 'cobrar') if c.tipo == 'cuenta_manual'])
                self.assertEqual(self._post(anular_cuenta, motivo='Deuda inexistente').status_code, 200)
                registro = self.client.get(lista, {'estado': 'anulado'}).json()['cuentas'][0]
                self.assertEqual((registro['estado'], registro['anulado_por']), ('anulado', self.admin.username))
                self.assertEqual(registro['saldo_pendiente'], '0.00')
                self.assertEqual(self.client.get(lista).json()['resumen'], {'monedas': {}, 'activas': 0})
                self.assertEqual(self.client.get(lista, {'estado': 'pendiente'}).json()['cuentas'], [])
                self.assertEqual(self._post(anular_cuenta, motivo='Reintento').json()['cuenta'], registro)
                self.assertEqual(self._post(url_abono, **{**datos, 'operacion_id': str(uuid4())}).status_code, 409)
                self.assertEqual(self._post(lista, moneda='USD', monto='100').status_code, 409)
        self.assertEqual(VGCuentaManual.objects.count(), 2)
        self.assertEqual(VGMovimientoCuentaManual.objects.count(), 2)

    def test_anulacion_respeta_cierres_caja_y_permisos(self):
        cuenta = self._post(self.pagar, moneda='USD', monto='50').json()['cuenta']
        url_abono = f'{self.pagar}{cuenta["id"]}/abonos/'
        abono = self._post(url_abono, metodo_pago_id=self.caja.pk, monto='15', operacion_id=str(uuid4())).json()['cuenta']['movimientos'][0]
        url = reverse('cuenta-manual-pagar-abono-anular', args=[cuenta['id'], abono['id']])
        VGCierreCaja.objects.create(fecha=timezone.localdate())
        self.assertEqual(self._post(url, motivo='Registro equivocado').status_code, 409)
        self.assertEqual(efectivo_esperado_dia(timezone.localdate()), Decimal('-15'))
        VGCierreCaja.objects.all().delete()
        self.assertEqual(self.client.post(url, {'motivo': 'Error'}, content_type='application/json').status_code, 403)
        self.client.force_login(self.cajera)
        self.assertEqual(self._post(url, motivo='Error').status_code, 401)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self._post(url, motivo='Registro equivocado').status_code, 200)
        self.assertEqual(efectivo_esperado_dia(timezone.localdate()), Decimal('0'))

    def test_anulacion_rechaza_prestamos_y_movimientos_de_otra_cuenta(self):
        prestamo = self._post(self.cobrar, tipo='prestamo_empleado', moneda='USD', monto='100', metodo_pago_id=self.caja.pk).json()['cuenta']
        url = reverse('cuenta-manual-cobrar-anular', args=[prestamo['id']])
        self.assertEqual(self._post(url, motivo='Error').status_code, 409)
        url = reverse('cuenta-manual-cobrar-abono-anular', args=[prestamo['id'], prestamo['movimientos'][0]['id']])
        self.assertEqual(self._post(url, motivo='Error').status_code, 409)
        general = self._post(self.pagar).json()['cuenta']
        url = reverse('cuenta-manual-pagar-abono-anular', args=[general['id'], prestamo['movimientos'][0]['id']])
        self.assertEqual(self._post(url, motivo='Error').status_code, 404)
        url = reverse('cuenta-manual-cobrar-anular', args=[general['id']])
        self.assertEqual(self._post(url, motivo='Error').status_code, 404)

    def test_anulacion_bloquea_conciliados_y_descarta_sugerencias(self):
        cuenta = self._post(self.pagar, moneda='USD', monto='100').json()['cuenta']
        abono = self._post(f'{self.pagar}{cuenta["id"]}/abonos/', metodo_pago_id=self.banco.pk,
                           monto='1000', tasa='100', operacion_id=str(uuid4())).json()['cuenta']['movimientos'][0]
        extracto = VGExtractoBancario.objects.create(cuenta_bancaria='Banco prueba')
        mov = VGMovimientoBancario.objects.create(
            extracto=extracto, cuenta_bancaria='Banco prueba', fecha=timezone.now(), tipo='debito',
            monto='1000', clase='otro_debito', huella='prueba-anulacion', estado='conciliado',
        )
        vinculo = VGConciliacionMovimiento.objects.create(
            movimiento=mov, origen_tipo='cuenta_manual', origen_id=abono['id'],
            metodo='referencia', estado='sugerido',
        )
        confirmar_vinculo(vinculo, self.admin)
        url = reverse('cuenta-manual-pagar-abono-anular', args=[cuenta['id'], abono['id']])
        self.assertEqual(self._post(url, motivo='Error').status_code, 409)
        vinculo.estado = 'sugerido'
        vinculo.save()
        cierre = VGCierreConciliacion.objects.create(cuenta_bancaria='Banco prueba', fecha=timezone.localdate())
        self.assertEqual(self._post(url, motivo='Error de carga').status_code, 409)
        cierre.delete()
        self.assertEqual(self._post(url, motivo='Error de carga').status_code, 200)
        vinculo.refresh_from_db()
        mov.refresh_from_db()
        self.assertEqual((vinculo.estado, mov.estado), ('rechazado', 'pendiente'))
        # Incluso una sugerencia cargada en memoria antes de anular debe ser rechazada.
        vinculo.estado = 'sugerido'
        with self.assertRaises(AccionInvalida):
            confirmar_vinculo(vinculo, self.admin)

    def test_resumen_global_incluye_solo_generales_pendientes_con_saldo_vigente(self):
        cuenta = self._post(self.pagar, moneda='USD', monto='100', referencia='GLOBAL-USD').json()['cuenta']
        cuenta_bs = self._post(self.pagar, moneda='VES', monto='1000', referencia='GLOBAL-BS').json()['cuenta']
        pagada = self._post(self.pagar, moneda='USD', monto='50', referencia='GLOBAL-PAGADA').json()['cuenta']
        anulada = self._post(self.pagar, moneda='USD', monto='200', referencia='GLOBAL-ANULADA').json()['cuenta']
        self._post(reverse('cuenta-manual-pagar-anular', args=[anulada['id']]), motivo='Error de carga')
        self._post(self.cobrar, moneda='USD', monto='300', referencia='GLOBAL-COBRAR')
        for deuda, importe in ((cuenta, '20'), (pagada, '50')):
            response = self._post(f'{self.pagar}{deuda["id"]}/abonos/', monto=importe,
                                  metodo_pago_id=self.caja.pk, operacion_id=str(uuid4()))
            self.assertEqual(response.status_code, 201, response.content)
        url = reverse('cuentas_por_pagar')
        data = self.client.get(url).json()
        self.assertEqual(data['compras'], [])
        generales = {fila['id']: fila for fila in data['cuentas_generales']}
        self.assertEqual(set(generales), {cuenta['id'], cuenta_bs['id']})
        self.assertEqual(Decimal(generales[cuenta['id']]['saldo_pendiente']), Decimal('80'))
        self.assertEqual(generales[cuenta['id']]['estado_pago'], 'abonada_parcial')
        self.assertEqual(generales[cuenta_bs['id']]['moneda'], 'VES')
        self.assertEqual(self.client.get(url, {'estado': 'pagadas'}).json()['cuentas_generales'], [])
        abono = VGMovimientoCuentaManual.objects.get(cuenta_id=cuenta['id'])
        self._post(reverse('cuenta-manual-pagar-abono-anular', args=[cuenta['id'], abono.pk]), motivo='Registro duplicado')
        generales = {fila['id']: fila for fila in self.client.get(url).json()['cuentas_generales']}
        self.assertEqual(Decimal(generales[cuenta['id']]['saldo_pendiente']), Decimal('100'))

    def test_localiza_cuenta_exacta_sin_coincidir_con_otras_referencias(self):
        cuenta = self._post(self.pagar, referencia='REF-COMPARTIDA', nombre='Acreedor uno').json()['cuenta']
        self._post(self.pagar, referencia='REF-COMPARTIDA', nombre='Acreedor dos')
        localizada = self.client.get(self.pagar, {'cuenta_id': cuenta['id']}).json()
        self.assertEqual(localizada['cuentas'], [cuenta])
        self.assertEqual(localizada['cantidad'], 1)
        self.assertEqual(self.client.get(self.cobrar, {'cuenta_id': cuenta['id']}).json()['cuentas'], [])
        for invalido in ('0', '-1', 'abc', '9' * 100):
            self.assertEqual(self.client.get(self.pagar, {'cuenta_id': invalido}).status_code, 400)

    def test_cashea_no_se_puede_usar_como_caja_o_banco_manual(self):
        cashea = VGMetodoPago.objects.create(nombre='Por cobrar Cashea prueba', moneda='USD', es_cashea=True)
        prestamo = self._post(self.cobrar, **{**self.datos, 'tipo': 'prestamo_empleado',
            'moneda': 'USD', 'monto': '100', 'metodo_pago_id': cashea.pk})
        self.assertEqual(prestamo.status_code, 400)
        self.assertFalse(VGCuentaManual.objects.exists())
        for direccion, listado in [('pagar', self.pagar), ('cobrar', self.cobrar)]:
            with self.subTest(direccion=direccion):
                cuenta = self._post(listado, moneda='USD', monto='100').json()['cuenta']
                url = reverse('cuenta-manual-pagar-abono' if direccion == 'pagar' else 'cuenta-manual-abono', args=[cuenta['id']])
                respuesta = self.client.post(url, {'monto': '10', 'metodo_pago_id': cashea.pk,
                    'fecha': self.datos['fecha'], 'operacion_id': str(uuid4())},
                    content_type='application/json', HTTP_X_CSRFTOKEN=self.csrf)
                self.assertEqual(respuesta.status_code, 400)
        self.assertFalse(VGMovimientoCuentaManual.objects.exists())

import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import CuentaDrawer from './CuentaDrawer';
import CuentasPorCobrarListado from './CuentasPorCobrarListado';
import Toast from './Toast';
import useToast from '../hooks/useToast';
import Pagination from './Pagination';
import { formatBsRaw } from '../utils/currency';
import { hoyIso } from '../utils/fechas';

const camposIniciales = () => ({
  tipo: 'general', nombre: '', motivo: '', referencia: '', fecha: hoyIso(), moneda: 'USD', monto: '',
});
const formatoUsd = new Intl.NumberFormat('es-VE', {
  style: 'currency', currency: 'USD', minimumFractionDigits: 2, maximumFractionDigits: 2,
});

async function solicitar(url, options) {
  const response = await fetch(url, { credentials: 'include', cache: 'no-store', ...options });
  const data = await response.json().catch(() => ({}));
  if (!response.ok || !data.ok) throw new Error(data.message || 'No se pudo completar la operación.');
  return data;
}

function enviar(url, datos) {
  const csrf = document.cookie.split('; ').find((cookie) => cookie.startsWith('csrftoken='))?.slice(10) || '';
  return solicitar(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf },
    body: JSON.stringify(datos),
  });
}

function moneda(importe, codigo) {
  return codigo === 'VES' ? formatBsRaw(importe) : formatoUsd.format(importe);
}

function CuentaMovimiento({ metodos, datos, onChange, monedaDeuda, desembolso = false, salida = false }) {
  const disponibles = desembolso && monedaDeuda === 'VES' ? metodos.filter((m) => m.moneda === 'VES') : metodos;
  const seleccionado = disponibles.find((m) => String(m.id) === datos.metodo_pago_id);
  const desembolsoEnBs = desembolso && monedaDeuda === 'USD' && seleccionado?.moneda === 'VES';
  return (
    <div className="cc-drawer-campos">
      <label className="cc-campo-ancho" style={etiqueta}>
        {desembolso || salida ? 'Cuenta de donde sale el dinero' : 'Cuenta que recibe el abono'}
        <select required style={control} value={datos.metodo_pago_id || ''} onChange={(event) => {
          onChange({ metodo_pago_id: event.target.value, tasa: '', desembolso_bs: undefined });
        }}>
          <option value="">{disponibles.length ? 'Selecciona una cuenta' : 'Sin cuentas disponibles en esta moneda'}</option>
          {disponibles.map((metodo) => <option key={metodo.id} value={metodo.id}>{metodo.nombre} · {metodo.moneda}</option>)}
        </select>
      </label>
      {desembolsoEnBs && (
        <label style={etiqueta}>Monto desembolsado en Bs
          <input required type="number" min="0.01" max="999999999999.99" step="0.01" inputMode="decimal"
            style={control} value={datos.desembolso_bs || ''}
            onChange={(event) => onChange({ desembolso_bs: event.target.value })} />
        </label>
      )}
      {!desembolsoEnBs && seleccionado && (seleccionado.moneda === 'VES' || seleccionado.moneda !== monedaDeuda) && (
        <label style={etiqueta}>Tasa en Bs por dólar (opcional)
          <input type="number" min="0.0001" step="0.0001" inputMode="decimal" style={control}
            placeholder="Vacío: tasa BCV de la fecha del abono" value={datos.tasa || ''} onChange={(event) => onChange({ tasa: event.target.value })} />
          <small>Si la dejas vacía, se usará la tasa BCV registrada para la fecha del movimiento.</small>
        </label>
      )}
    </div>
  );
}

export default function CuentasManuales({ direccion, isMobile, inicialmenteAbierto = false, solicitudCreacion = 0, selectorReporte, cuentaInicialId = null }) {
  const cobrar = direccion === 'cobrar';
  const titulo = `Nueva cuenta por ${direccion}`;
  const { toast, showSuccess, hideToast } = useToast();
  const url = `/api/cuentas-por-${direccion}/manuales/`;
  const [form, setForm] = useState(() => inicialmenteAbierto ? camposIniciales() : null);
  const [pagina, setPagina] = useState(1);
  const [busqueda, setBusqueda] = useState('');
  const [filtro, setFiltro] = useState('');
  const [estado, setEstado] = useState(cuentaInicialId ? '' : 'pendiente');
  const [cuentaLocalizada, setCuentaLocalizada] = useState(cuentaInicialId);
  const [resultado, setResultado] = useState(null);
  const [revision, setRevision] = useState(0);
  const [cargando, setCargando] = useState(true);
  const [guardando, setGuardando] = useState(false);
  const [errorLista, setErrorLista] = useState('');
  const [errorForm, setErrorForm] = useState('');
  const [metodos, setMetodos] = useState([]);
  const [errorMetodos, setErrorMetodos] = useState('');
  const [abono, setAbono] = useState(null);
  const [errorAbono, setErrorAbono] = useState('');
  const [guardandoAbono, setGuardandoAbono] = useState(false);
  const [anulacion, setAnulacion] = useState(null);
  const [guardandoAnulacion, setGuardandoAnulacion] = useState(false);
  const [errorAnulacion, setErrorAnulacion] = useState('');
  const esPrestamo = form?.tipo === 'prestamo_empleado';
  const abonoNomina = abono?.tipo === 'descuento_nomina';
  const permiteAbonoAnterior = !cobrar && abono?.cuenta.tipo === 'general';

  useEffect(() => {
    setCuentaLocalizada(cuentaInicialId);
    setEstado(cuentaInicialId ? '' : 'pendiente');
    setPagina(1);
  }, [cuentaInicialId]);

  useEffect(() => {
    if (solicitudCreacion) {
      setCuentaLocalizada(null);
      hideToast();
      setErrorForm('');
      setForm(camposIniciales());
    }
  }, [solicitudCreacion, cobrar, hideToast]);

  useEffect(() => {
    if (filtro === busqueda.trim()) return undefined;
    const timer = setTimeout(() => {
      setPagina(1);
      setFiltro(busqueda.trim());
    }, 300);
    return () => clearTimeout(timer);
  }, [busqueda, cobrar, filtro]);

  useEffect(() => {
    const controller = new AbortController();
    solicitar('/api/metodos-pago/', { signal: controller.signal })
      .then((data) => { if (!controller.signal.aborted) setMetodos((data.metodos_pago || []).filter((metodo) => !metodo.es_cashea)); })
      .catch((error) => { if (!controller.signal.aborted) setErrorMetodos(error.message); });
    return () => controller.abort();
  }, [cobrar]);

  useEffect(() => {
    const controller = new AbortController();
    setCargando(true);
    setErrorLista('');
    const query = new URLSearchParams({ pagina, q: filtro, estado });
    if (cuentaLocalizada) query.set('cuenta_id', cuentaLocalizada);
    solicitar(`${url}?${query}`, { signal: controller.signal })
      .then((data) => { if (!controller.signal.aborted) setResultado(data); })
      .catch((error) => { if (!controller.signal.aborted) setErrorLista(error.message); })
      .finally(() => { if (!controller.signal.aborted) setCargando(false); });
    return () => controller.abort();
  }, [url, pagina, filtro, estado, revision, cuentaLocalizada]);

  const actualizar = (campo, valor) => setForm((actual) => ({ ...actual, [campo]: valor }));
  const guardar = async (event) => {
    event.preventDefault();
    setGuardando(true);
    setErrorForm('');
    try {
      await enviar(url, form);
      setForm(null);
      setBusqueda('');
      setFiltro('');
      setPagina(1);
      setEstado('pendiente');
      setRevision((actual) => actual + 1);
      const mensaje = esPrestamo ? 'Préstamo y salida de dinero registrados.' : `Cuenta por ${direccion} registrada.`;
      showSuccess(mensaje);
    } catch (error) {
      setErrorForm(error.message);
    } finally {
      setGuardando(false);
    }
  };

  const guardarAbono = async (event) => {
    event.preventDefault();
    setGuardandoAbono(true);
    setErrorAbono('');
    const { cuenta: seleccionada, ...datos } = abono;
    try {
      const { cuenta } = await enviar(`${url}${seleccionada.id}/abonos/`, datos);
      setAbono(null);
      if (cuenta?.estado === 'pagado' && estado === 'pendiente') {
        setEstado('pagado');
        setPagina(1);
      }
      setRevision((actual) => actual + 1);
      showSuccess(cuenta?.estado === 'pagado' ? 'Cuenta pagada.' : abonoNomina ? 'Descuento de nómina registrado.' : 'Abono registrado.');
    } catch (error) {
      setErrorAbono(error.message);
    } finally {
      setGuardandoAbono(false);
    }
  };

  const cerrarCreacion = () => {
    setErrorForm('');
    setForm(null);
  };

  const guardarAnulacion = async (event) => {
    event.preventDefault();
    setGuardandoAnulacion(true);
    setErrorAnulacion('');
    const { cuenta, movimiento, motivo } = anulacion;
    try {
      await enviar(`${url}${cuenta.id}/${movimiento ? `abonos/${movimiento.id}/` : ''}anular/`, { motivo });
      setAnulacion(null);
      setPagina(1);
      setEstado(movimiento ? 'pendiente' : 'anulado');
      setRevision((actual) => actual + 1);
      showSuccess(movimiento ? 'Abono anulado. Saldo actualizado.' : 'Cuenta anulada. Historial conservado.');
    } catch (error) {
      setErrorAnulacion(error.message);
    } finally {
      setGuardandoAnulacion(false);
    }
  };

  const formularioCreacion = form && (
    <form className="cc-drawer-form"
      onSubmit={guardar} aria-label={titulo}>
      <div className="cc-drawer-campos">
        {cobrar && (
          <label className="cc-campo-ancho" style={etiqueta}>Tipo
            <select style={control} value={form.tipo} onChange={(event) => setForm((actual) => ({
              ...actual, tipo: event.target.value, metodo_pago_id: undefined, tasa: undefined, desembolso_bs: undefined,
            }))}>
              <option value="general">Cuenta general</option>
              <option value="prestamo_empleado">Préstamo a empleado</option>
            </select>
          </label>
        )}
        <label style={etiqueta}>
          {form.tipo === 'prestamo_empleado' ? 'Nombre del empleado' : cobrar ? 'Nombre de quien debe' : 'Nombre del acreedor'}
          <input data-cc-foco required maxLength={150} style={control} value={form.nombre}
            onChange={(event) => actualizar('nombre', event.target.value)} />
        </label>
        <label style={etiqueta}>Número de referencia
          <input required maxLength={100} style={control} value={form.referencia}
            onChange={(event) => actualizar('referencia', event.target.value)} />
        </label>
        <label style={etiqueta}>Fecha de la deuda
          <input required type="date" max={hoyIso()} style={control} value={form.fecha}
            onChange={(event) => actualizar('fecha', event.target.value)} />
        </label>
        <label style={etiqueta}>Moneda
          <select style={control} value={form.moneda} onChange={(event) => setForm((actual) => ({
            ...actual, moneda: event.target.value, metodo_pago_id: undefined, tasa: undefined, desembolso_bs: undefined,
          }))}>
            <option value="USD">Dólares (USD)</option>
            <option value="VES">Bolívares (Bs)</option>
          </select>
        </label>
        <label style={etiqueta}>Monto de la deuda
          <input required type="number" inputMode="decimal" min="0.01" max="999999999999.99" step="0.01"
            style={control} value={form.monto} onChange={(event) => actualizar('monto', event.target.value)} />
        </label>
      </div>
      <label style={etiqueta}>Motivo
        <textarea required maxLength={500} rows={2} style={control} value={form.motivo}
          onChange={(event) => actualizar('motivo', event.target.value)} />
      </label>
      {esPrestamo && (
        <>
          <CuentaMovimiento metodos={metodos} datos={form} monedaDeuda={form.moneda} desembolso
            onChange={(cambios) => setForm((actual) => ({ ...actual, ...cambios }))} />
          <div style={metadatos}>La deuda se guarda en la moneda del préstamo y la salida en la moneda de la cuenta seleccionada.</div>
          {errorMetodos && <div role="alert" style={errorStyle}>{errorMetodos}</div>}
        </>
      )}
      {errorForm && <div role="alert" style={errorStyle}>{errorForm}</div>}
      <div className="cc-drawer-acciones">
        <button type="button" className="cc-boton"
          disabled={guardando} onClick={cerrarCreacion}>Cancelar</button>
        <button type="submit" className="cc-boton cc-boton--primario" disabled={guardando || cargando}>
          {guardando ? 'Guardando…' : 'Registrar cuenta'}
        </button>
      </div>
    </form>
  );

  const paginacion = resultado && (
    <Pagination page={resultado.pagina - 1} pageCount={resultado.paginas} totalCount={resultado.cantidad}
      pageSize={20} isMobile={isMobile} onPrev={() => setPagina(resultado.pagina - 1)}
      onNext={() => setPagina(resultado.pagina + 1)} />
  );

  return (
      <>
        {cuentaLocalizada && (
          <div className="cc-header-acciones" role="status">
            <span style={metadatos}>Cuenta general seleccionada desde el resumen.</span>
            <button type="button" className="cc-boton" onClick={() => {
              setCuentaLocalizada(null); setBusqueda(''); setFiltro(''); setPagina(1); setEstado('pendiente');
            }}>Ver todas las cuentas</button>
          </div>
        )}
        <CuentasPorCobrarListado
          cuentaEnfocada={cuentaLocalizada}
          direccion={direccion} selectorReporte={selectorReporte} estado={estado} onEstado={(valor) => {
            setPagina(1);
            setEstado(valor);
          }}
          busqueda={busqueda} onBusqueda={setBusqueda} resultado={resultado}
          cargando={cargando} error={errorLista} formatear={moneda}
          onReintentar={() => setRevision((actual) => actual + 1)}
          onAnular={(cuenta, movimiento) => {
            hideToast();
            setErrorAnulacion('');
            setAnulacion({ cuenta, movimiento, motivo: '' });
          }}
          onAbono={(cuenta) => {
            hideToast();
            setErrorAbono('');
            setAbono({
              cuenta, operacion_id: crypto.randomUUID(), metodo_pago_id: '',
              fecha: hoyIso(), monto: '', referencia: '', tasa: '', tipo: 'abono',
            });
          }}
        >
          {paginacion}
        </CuentasPorCobrarListado>
        {form && (
          <CuentaDrawer titulo={titulo} ocupado={guardando} onCerrar={cerrarCreacion}>
            {formularioCreacion}
          </CuentaDrawer>
        )}
        {abono && (
          <CuentaDrawer titulo="Registrar abono" ocupado={guardandoAbono} onCerrar={() => setAbono(null)}
            contexto={`${abono.cuenta.nombre} · Pendiente ${moneda(abono.cuenta.saldo_pendiente ?? abono.cuenta.monto, abono.cuenta.moneda)}`}>
            <form className="cc-drawer-form" onSubmit={guardarAbono} aria-label="Registrar abono">
              {abono.cuenta.tipo === 'prestamo_empleado' && (
                <label style={etiqueta}>Forma de abono
                  <select data-cc-foco style={control} value={abono.tipo} onChange={(event) => setAbono({
                    ...abono, tipo: event.target.value, monto: '', referencia: '', metodo_pago_id: '', tasa: '',
                  })}>
                    <option value="abono">Pago recibido</option>
                    <option value="descuento_nomina">Descuento de nómina</option>
                  </select>
                </label>
              )}
              {abonoNomina
                ? <div style={metadatos}>Registra un descuento ya aplicado al sueldo. Se rebaja de la deuda sin mover caja ni banco.</div>
                : <CuentaMovimiento metodos={metodos} datos={abono} monedaDeuda={abono.cuenta.moneda} salida={!cobrar}
                    onChange={(cambios) => setAbono((actual) => ({ ...actual, ...cambios }))} />}
              <div className="cc-drawer-campos">
                <label style={etiqueta}>
                  {abonoNomina ? `Monto descontado en ${abono.cuenta.moneda}`
                    : `Monto ${cobrar ? 'recibido' : 'pagado'} ${metodos.find((m) => String(m.id) === abono.metodo_pago_id)?.moneda || ''}`}
                  <input required type="number" min="0.01" step="0.01" inputMode="decimal" style={control}
                    value={abono.monto} onChange={(event) => setAbono({ ...abono, monto: event.target.value })} />
                </label>
                <label style={etiqueta}>Fecha del abono
                  <input required type="date" min={permiteAbonoAnterior ? undefined : abono.cuenta.fecha} max={hoyIso()} style={control}
                    value={abono.fecha} onChange={(event) => setAbono({ ...abono, fecha: event.target.value })} />
                  {permiteAbonoAnterior && <small>Elige la fecha en que se realizó el pago, aunque sea anterior al registro de la cuenta.</small>}
                </label>
                <label style={etiqueta}>{abonoNomina ? 'Referencia del recibo de nómina' : 'Referencia del abono (opcional)'}
                  <input required={abonoNomina} maxLength={100} style={control} value={abono.referencia}
                    onChange={(event) => setAbono({ ...abono, referencia: event.target.value })} />
                </label>
              </div>
              {(errorAbono || (!abonoNomina && errorMetodos)) && <div role="alert" style={errorStyle}>{errorAbono || errorMetodos}</div>}
              <div className="cc-drawer-acciones">
                <button type="button" className="cc-boton" disabled={guardandoAbono} onClick={() => setAbono(null)}>Cancelar</button>
                <button type="submit" className="cc-boton cc-boton--primario" disabled={guardandoAbono}>
                  {guardandoAbono ? 'Guardando…' : 'Confirmar abono'}
                </button>
              </div>
            </form>
          </CuentaDrawer>
        )}
        {anulacion && (
          <CuentaDrawer titulo={anulacion.movimiento ? 'Anular abono' : 'Anular cuenta'} ocupado={guardandoAnulacion}
            contexto={anulacion.cuenta.nombre} onCerrar={() => setAnulacion(null)}>
            <form className="cc-drawer-form" onSubmit={guardarAnulacion} aria-label="Confirmar anulación">
              <p style={metadatos}>
                {anulacion.movimiento
                  ? `Se anulará el abono de ${moneda(anulacion.movimiento.importe, anulacion.movimiento.moneda)} y se restituirá su importe aplicado al saldo de la deuda.`
                  : 'La cuenta dejará de formar parte de las deudas vigentes. Se conservarán sus datos y su historial.'}
              </p>
              {anulacion.movimiento && <p style={metadatos}>Esto corrige el registro en el sistema; no ejecuta una transferencia bancaria.</p>}
              <label style={etiqueta}>Motivo de anulación
                <textarea data-cc-foco required maxLength={500} rows={3} style={control}
                  value={anulacion.motivo} onChange={(event) => setAnulacion({ ...anulacion, motivo: event.target.value })} />
              </label>
              {errorAnulacion && <div role="alert" style={errorStyle}>{errorAnulacion}</div>}
              <div className="cc-drawer-acciones">
                <button type="button" className="cc-boton" disabled={guardandoAnulacion} onClick={() => setAnulacion(null)}>Cancelar</button>
                <button type="submit" className="cc-boton cc-boton--primario" disabled={guardandoAnulacion || !anulacion.motivo.trim()}>
                  {guardandoAnulacion ? 'Anulando…' : 'Confirmar anulación'}
                </button>
              </div>
            </form>
          </CuentaDrawer>
        )}
        {!form && !abono && !anulacion && toast && createPortal(<Toast toast={toast} onClose={hideToast} position="bottom-right" />, document.body)}
      </>
    );
}

const etiqueta = { display: 'grid', gap: 6, fontSize: 13, color: 'var(--vg-f-d2c4c4)', fontWeight: 600 };
const control = {
  width: '100%', boxSizing: 'border-box', padding: '9px 12px', borderRadius: 10,
  font: 'inherit', color: 'var(--vg-text-strong)', background: 'var(--vg-s-161010)',
  border: '1px solid rgba(var(--vg-ink), 0.14)',
};
const metadatos = { fontSize: 13, color: 'var(--vg-f-d2c4c4)', overflowWrap: 'anywhere' };
const errorStyle = { color: 'var(--vg-f-ffd8d8)', fontSize: 13 };

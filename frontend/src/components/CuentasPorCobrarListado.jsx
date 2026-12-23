import { Fragment, useEffect, useState } from 'react';
import { formatearFecha } from '../utils/fechas';
import './CuentasPorCobrar.css';

const ESTADOS = [['', 'Todos'], ['pendiente', 'Pendientes'], ['pagado', 'Saldados'], ['anulado', 'Anuladas']];
const MOVIMIENTOS = { abono: 'Abono', desembolso: 'Desembolso', descuento_nomina: 'Descuento de nómina' };

function Resumen({ datos, formatear, direccion }) {
  const monedas = Object.entries(datos?.monedas || {});
  return (
    <dl className="cc-kpis" aria-label="Resumen de la consulta">
      {[
        [`Total por ${direccion}`, 'total'],
        ['Saldo pendiente', 'pendiente'],
        ['Cuentas activas', 'activas'],
      ].map(([etiqueta, campo]) => (
        <div key={campo}>
          <dt>{etiqueta}</dt>
          <dd>
            {!datos ? '—' : campo === 'activas' ? datos.activas : monedas.length
              ? monedas.map(([codigo, importes]) => <span key={codigo}>{formatear(importes[campo], codigo)}</span>)
              : '0'}
          </dd>
        </div>
      ))}
    </dl>
  );
}

function Anulacion({ registro }) {
  return registro.anulado_en && (
    <small className="cc-auditoria-anulacion">
      Anulado por {registro.anulado_por || 'usuario registrado'} · {new Date(registro.anulado_en).toLocaleString('es-VE')}
      <br />Motivo: {registro.motivo_anulacion}
    </small>
  );
}

function Historial({ movimientos, monedaCuenta, formatear, onAnular }) {
  return movimientos.length ? (
    <ul className="cc-historial">
      {movimientos.map((movimiento) => (
        <li key={movimiento.id}>
          <span>
            <strong>{MOVIMIENTOS[movimiento.tipo]}{movimiento.anulado_en ? ' · Anulado' : ''}</strong>
            <small>
              {[formatearFecha(movimiento.fecha), movimiento.metodo_pago,
                movimiento.referencia && `Ref. #${movimiento.referencia}`,
                movimiento.tasa && `Tasa: ${movimiento.tasa} Bs/USD`].filter(Boolean).join(' · ')}
            </small>
          </span>
          <span className="cc-numero">
            {formatear(movimiento.importe, movimiento.moneda)}
            {movimiento.moneda !== monedaCuenta && (
              <small>{movimiento.tipo === 'abono' ? 'Aplicado' : 'Capital'} {formatear(movimiento.importe_aplicado, monedaCuenta)}</small>
            )}
            {onAnular && !movimiento.anulado_en && movimiento.tipo === 'abono' && (
              <button type="button" className="cc-boton cc-boton--anular"
                aria-label={`Anular abono ${movimiento.referencia || `#${movimiento.id}`}`}
                onClick={() => onAnular(movimiento)}>Anular abono</button>
            )}
          </span>
          <Anulacion registro={movimiento} />
        </li>
      ))}
    </ul>
  ) : <p className="cc-vacio-historial">Esta cuenta todavía no tiene movimientos.</p>;
}

export default function CuentasPorCobrarListado({
  direccion = 'cobrar', selectorReporte, estado, onEstado, busqueda, onBusqueda, resultado,
  cargando, error, onReintentar, onAbono, onAnular, formatear, children, cuentaEnfocada = null,
}) {
  const [expandida, setExpandida] = useState(null);
  useEffect(() => setExpandida(cuentaEnfocada), [cuentaEnfocada]);
  const cuentas = resultado?.cuentas || [];

  return (
    <section className="cc-ledger" aria-label={`Cuentas manuales por ${direccion}`}>
      <div className="cc-controls">
        <div className="cc-filtros">
          {selectorReporte}
          <div className="cc-estados" role="group" aria-label="Estado de las cuentas manuales">
            {ESTADOS.map(([valor, texto]) => (
              <button key={valor} className="cc-filtro" type="button" aria-pressed={estado === valor}
                onClick={() => { setExpandida(null); onEstado(valor); }}>{texto}</button>
            ))}
          </div>
          <label className="cc-busqueda">
            <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75">
              <circle cx="10.5" cy="10.5" r="5.75" /><path d="m15 15 5 5" />
            </svg>
            <input type="search" aria-label="Buscar cuenta manual" placeholder="Nombre o referencia"
              maxLength={150} value={busqueda} onChange={(event) => onBusqueda(event.target.value)} />
          </label>
        </div>
        <Resumen direccion={direccion} datos={error ? null : resultado?.resumen} formatear={formatear} />
      </div>

      <div aria-busy={cargando}>
        {error ? (
          <div className="cc-mensaje" role="alert">
            <strong>No se pudieron cargar las cuentas</strong>
            <span>{error}</span>
            <button type="button" className="cc-boton" onClick={onReintentar}>Reintentar</button>
          </div>
        ) : !cargando && cuentas.length === 0 ? (
          <div className="cc-mensaje" role="status">
            <strong>{busqueda.trim() ? 'No encontramos coincidencias' : estado === 'anulado' ? 'No hay cuentas anuladas' : estado === 'pagado' ? 'Todavía no hay cuentas saldadas' : estado === 'pendiente' ? 'No hay cuentas pendientes' : 'Todavía no hay cuentas manuales'}</strong>
            {busqueda.trim() && <button type="button" className="cc-boton" onClick={() => onBusqueda('')}>Limpiar búsqueda</button>}
          </div>
        ) : (
          <table className="cc-tabla" role="table" aria-label={`Listado de cuentas por ${direccion}`}>
            <thead role="rowgroup">
              <tr role="row">
                <th scope="col" role="columnheader">{direccion === 'pagar' ? 'Acreedor / referencia' : 'Deudor / referencia'}</th>
                <th scope="col" role="columnheader">Motivo / tipo</th>
                <th scope="col" role="columnheader" className="cc-numero">Saldo pendiente</th>
                <th scope="col" role="columnheader">Estado</th>
                <th scope="col" role="columnheader" className="cc-numero">Acciones</th>
              </tr>
            </thead>
            <tbody role="rowgroup">
              {cargando ? [1, 2, 3, 4].map((numero) => (
                <tr key={numero} className="cc-fila" aria-hidden="true">
                  {[1, 2, 3, 4, 5].map((columna) => <td key={columna}><span className="cc-skeleton" /></td>)}
                </tr>
              )) : cuentas.map((cuenta) => {
                const saldo = cuenta.saldo_pendiente ?? cuenta.monto;
                const pagado = cuenta.estado === 'pagado' || Number(saldo) <= 0;
                const anulada = cuenta.estado === 'anulado';
                const puedeAnular = cuenta.tipo === 'general' && !anulada && onAnular;
                const abierta = expandida === cuenta.id;
                const historialId = `cc-historial-${cuenta.id}`;
                const tipo = cuenta.tipo === 'prestamo_empleado' ? 'Préstamo a empleado' : 'Cuenta general';
                const motivoCoincide = cuenta.motivo.localeCompare(tipo, 'es', { sensitivity: 'base' }) === 0;
                return (
                  <Fragment key={cuenta.id}>
                    <tr className="cc-fila" role="row">
                      <td className="cc-deudor" role="cell">
                        <strong>{cuenta.nombre}</strong>
                        <small>Ref. #{cuenta.referencia} <span>{formatearFecha(cuenta.fecha)}</span></small>
                      </td>
                      <td className="cc-motivo" role="cell">
                        <span>{cuenta.motivo}</span>
                        {!motivoCoincide && <small>{tipo}</small>}
                      </td>
                      <td className="cc-saldo cc-numero" role="cell" aria-label={`Saldo pendiente ${formatear(saldo, cuenta.moneda)}`}>
                        {formatear(saldo, cuenta.moneda)}
                      </td>
                      <td className="cc-estado" role="cell">
                        <span className={`cc-insignia${anulada ? ' cc-insignia--anulado' : pagado ? ' cc-insignia--pagado' : ''}`}>{anulada ? 'Anulada' : pagado ? 'Pagado' : 'Pendiente'}</span>
                      </td>
                      <td className="cc-acciones" role="cell">
                        {!anulada && !pagado && <button type="button" className="cc-boton cc-boton--abono"
                          onClick={() => onAbono(cuenta)}>Registrar abono</button>}
                        <button type="button" className="cc-chevron"
                          aria-label={`Historial de desembolsos y abonos de ${cuenta.nombre}`}
                          aria-expanded={abierta} aria-controls={abierta ? historialId : undefined}
                          onClick={() => setExpandida(abierta ? null : cuenta.id)}>
                          <svg aria-hidden="true" viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor"
                            strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round"><path d="m4 6 4 4 4-4" /></svg>
                        </button>
                      </td>
                    </tr>
                    {abierta && (
                      <tr className="cc-fila-historial" role="row" id={historialId}>
                        <td colSpan={5} role="cell">
                          <h4>Historial de desembolsos y abonos</h4>
                          <Historial movimientos={cuenta.movimientos || []} monedaCuenta={cuenta.moneda} formatear={formatear}
                            onAnular={puedeAnular ? (movimiento) => onAnular(cuenta, movimiento) : undefined} />
                          <Anulacion registro={cuenta} />
                          {puedeAnular && (
                            <div className="cc-anular-cuenta">
                              <button type="button" className="cc-boton cc-boton--anular"
                                onClick={() => onAnular(cuenta)}>Anular cuenta</button>
                              {(cuenta.movimientos || []).some((m) => !m.anulado_en) && (
                                <small>Primero anula los abonos vigentes para poder anular la cuenta.</small>
                              )}
                            </div>
                          )}
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        )}
      </div>
      {cargando && <span className="cc-solo-lector" role="status">Cargando cuentas…</span>}
      {!cargando && !error && children}
    </section>
  );
}

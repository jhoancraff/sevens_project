import { useMemo, useState } from 'react';
import {
  fieldWrapStyle,
  labelStyle,
  modalBackdropStyle,
  modalCardStyle,
  modalCloseButtonStyle,
  modalBodyStyle,
  modalTitleStyle,
  modalCategoryStyle,
  modalAddButtonStyle,
  modalFooterStyle,
  qtyButtonStyle,
  qtyValueStyle,
} from './orderFormStyles';

function calcularRaciones(pesoGramos, gramosBaseRacion) {
  if (!gramosBaseRacion || !pesoGramos) {
    return null;
  }
  const raciones = Math.round(Number(pesoGramos) / Number(gramosBaseRacion));
  return Math.max(1, raciones);
}

function limiteOpciones(grupo, pesoGramos) {
  const minimo = grupo.peso_minimo_selecciones_gramos;
  const maximoPorPeso = grupo.maximo_selecciones_desde_peso;
  return minimo && maximoPorPeso && Number(pesoGramos) >= Number(minimo)
    ? Number(maximoPorPeso)
    : Number(grupo.maximo_selecciones);
}

export function grupoOpcionesExcedido(product, item) {
  return product?.grupos_opciones?.find((grupo) => {
    const maximo = limiteOpciones(grupo, item.pesoGramos);
    return grupo.categoria_opciones_id && grupo.peso_minimo_selecciones_gramos && maximo
      && (item.opciones || []).filter((opcion) => opcion.grupoId === grupo.id).length > maximo;
  });
}

export default function OpcionesProductoModal({ product, products, pesoGramos, opcionesIniciales = [], onClose, onConfirm }) {
  const grupos = Array.isArray(product.grupos_opciones) ? product.grupos_opciones : [];
  const [seleccion, setSeleccion] = useState(() => {
    const inicial = {};
    opcionesIniciales.forEach(({ grupoId, productoId, preparacionId }) => {
      (inicial[grupoId] ||= []).push(productoId || preparacionId);
    });
    return inicial;
  });
  const [error, setError] = useState('');
  const [gruposSinElegir, setGruposSinElegir] = useState(null);

  const poolPorGrupo = useMemo(() => {
    const pools = {};
    grupos.forEach((grupo) => {
      if (grupo.categoria_opciones_id) {
        const configurados = new Set((grupo.productos_configurados_ids || []).map(String));
        pools[grupo.id] = (products || []).filter((item) => (
          String(item.categoria_id) === String(grupo.categoria_opciones_id)
          && String(item.id) !== String(product.id)
          && (configurados.size === 0 || configurados.has(String(item.id)))
        ));
      }
    });
    return pools;
  }, [grupos, products, product.id]);

  const toggleOpcion = (grupo, id) => {
    setError('');
    setGruposSinElegir(null);
    setSeleccion((current) => {
      const actuales = current[grupo.id] || [];
      const yaElegida = actuales.includes(id);
      let next;
      if (yaElegida) {
        next = actuales.filter((v) => v !== id);
      } else if (grupo.categoria_opciones_id) {
        const max = limiteOpciones(grupo, pesoGramos);
        if (max && actuales.length >= max) {
          return current;
        }
        next = [...actuales, id];
      } else if (grupo.seleccion_multiple) {
        next = [...actuales, id];
      } else {
        next = [id];
      }
      return { ...current, [grupo.id]: next };
    });
  };

  const ajustarCantidad = (grupo, id, delta) => {
    setError('');
    setGruposSinElegir(null);
    setSeleccion((current) => {
      const actuales = current[grupo.id] || [];
      if (delta > 0) {
        const max = limiteOpciones(grupo, pesoGramos);
        if (max && actuales.length >= max) {
          return current;
        }
        return { ...current, [grupo.id]: [...actuales, id] };
      }
      const indice = actuales.indexOf(id);
      if (indice === -1) {
        return current;
      }
      const restantes = [...actuales.slice(0, indice), ...actuales.slice(indice + 1)];
      return { ...current, [grupo.id]: restantes };
    });
  };

  const buildOpcionesElegidas = () => {
    const opcionesElegidas = [];
    grupos.forEach((grupo) => {
      const elegidas = seleccion[grupo.id] || [];
      if (grupo.categoria_opciones_id) {
        const pool = poolPorGrupo[grupo.id] || [];
        elegidas.forEach((productoId) => {
          const productoInfo = pool.find((item) => String(item.id) === String(productoId));
          const anterior = opcionesIniciales.find((item) => item.grupoId === grupo.id && item.productoId === productoId);
          opcionesElegidas.push({
            grupoId: grupo.id,
            productoId,
            nombre: productoInfo?.nombre || anterior?.nombre || '',
            precioAdicional: 0,
          });
        });
        return;
      }
      elegidas.forEach((preparacionId) => {
        const opcionInfo = grupo.opciones.find((op) => String(op.preparacion_id) === String(preparacionId));
        opcionesElegidas.push({
          grupoId: grupo.id,
          preparacionId,
          nombre: opcionInfo ? opcionInfo.nombre : '',
          precioAdicional: opcionInfo ? Number(opcionInfo.precio_adicional || 0) : 0,
        });
      });
    });
    return opcionesElegidas;
  };

  const handleConfirmar = () => {
    for (const grupo of grupos) {
      const elegidas = seleccion[grupo.id] || [];
      if (grupo.categoria_opciones_id) {
        const maximo = limiteOpciones(grupo, pesoGramos);
        if (maximo && elegidas.length > maximo) {
          setError(`Para este peso, deja hasta ${maximo} opciones de "${grupo.nombre}".`);
          return;
        }
        continue;
      }
      if (grupo.obligatorio && elegidas.length === 0) {
        setError(`Elige una opción de "${grupo.nombre}".`);
        return;
      }
    }
    setError('');

    // A esta altura, cualquier grupo curado obligatorio sin elección ya hizo
    // return arriba — lo que queda son grupos dinámicos (nunca bloquean) y
    // grupos curados opcionales (ej. acompañantes por subreceta). Ninguno de
    // los dos debe bloquear, pero si el mesero no eligió nada se le avisa una
    // vez antes de continuar sin acompañante, igual que con las guarniciones.
    const sinElegir = grupos.filter((grupo) => (seleccion[grupo.id] || []).length === 0);
    if (sinElegir.length > 0) {
      setGruposSinElegir(sinElegir.map((grupo) => grupo.nombre));
      return;
    }

    onConfirm(buildOpcionesElegidas());
  };

  const handleContinuarSinAcompanante = () => {
    setGruposSinElegir(null);
    onConfirm(buildOpcionesElegidas());
  };

  return (
    <div style={modalBackdropStyle} onClick={onClose}>
      <div style={modalCardStyle} onClick={(event) => event.stopPropagation()}>
        <button type="button" onClick={onClose} style={modalCloseButtonStyle} aria-label="Cerrar">
          ×
        </button>
        <div style={modalBodyStyle}>
          <div style={modalTitleStyle}>{product.nombre}</div>
          <div style={modalCategoryStyle}>Elige cómo va este plato</div>

          {grupos.map((grupo) => {
            const elegidas = seleccion[grupo.id] || [];
            const esDinamico = Boolean(grupo.categoria_opciones_id);
            const pool = esDinamico ? (poolPorGrupo[grupo.id] || []) : [];
            const max = limiteOpciones(grupo, pesoGramos);
            const permiteCantidades = esDinamico && (max > 1 || (max === 1 && elegidas.length > 1));
            const idsDelPool = new Set(pool.map(({ id }) => id));
            const anteriores = new Map(
              opcionesIniciales
                .filter(({ grupoId, productoId }) => grupoId === grupo.id && elegidas.includes(productoId) && !idsDelPool.has(productoId))
                .map(({ productoId, nombre }) => [productoId, { id: productoId, nombre, soloQuitar: true }]),
            );
            const opcionesVisibles = esDinamico ? [...pool, ...anteriores.values()] : grupo.opciones;
            const alcanzoMax = esDinamico && Boolean(max) && elegidas.length >= max;
            const raciones = calcularRaciones(pesoGramos, grupo.gramos_base_racion);
            const excedidas = esDinamico && max && elegidas.length > max;
            return (
              <div key={grupo.id} role="group" aria-label={grupo.nombre} style={fieldWrapStyle}>
                <span style={labelStyle}>
                  {grupo.nombre}
                  {esDinamico
                    ? <span aria-live="polite"> (opcional, {elegidas.length}{max ? `/${max}` : ''} seleccionadas)</span>
                    : (grupo.obligatorio ? ' *' : ' (opcional)') + (grupo.seleccion_multiple ? ' — puedes elegir varias' : '')}
                </span>
                {excedidas ? (
                  <div role="alert" style={{ color: 'var(--vg-f-ff9d9d)' }}>
                    Para este peso, quita {elegidas.length - max} {elegidas.length - max === 1 ? 'selección' : 'selecciones'}.
                  </div>
                ) : null}
                {raciones !== null ? (
                  <div style={{ color: 'var(--vg-f-ffcf7d)', fontSize: 12, fontWeight: 700 }}>
                    Con {pesoGramos}g corresponden {raciones} {raciones === 1 ? 'ración' : 'raciones'} de cada opción elegida.
                  </div>
                ) : null}
                {esDinamico && opcionesVisibles.length === 0 ? (
                  <div style={{ color: 'var(--vg-f-c8bbbb)', fontSize: 13 }}>No hay opciones disponibles en este momento.</div>
                ) : null}
                <div style={{ display: 'grid', gap: 8 }}>
                  {opcionesVisibles.map((opcion) => {
                    const optionId = esDinamico ? opcion.id : opcion.preparacion_id;
                    if (permiteCantidades) {
                      const cantidad = elegidas.filter((id) => id === optionId).length;
                      return (
                        <div key={optionId} style={{ ...opcionButtonStyle(cantidad > 0), cursor: 'default', paddingBlock: 2 }}>
                          <span>{opcion.nombre}</span>
                          <div style={controlesCantidadStyle}>
                            <button
                              type="button"
                              aria-label={`Restar ${opcion.nombre}`}
                              disabled={cantidad === 0}
                              onClick={() => ajustarCantidad(grupo, optionId, -1)}
                              style={botonCantidadStyle(cantidad === 0)}
                            >
                              −
                            </button>
                            <span style={qtyValueStyle}>{cantidad}</span>
                            <button
                              type="button"
                              aria-label={`Sumar ${opcion.nombre}`}
                              disabled={alcanzoMax || opcion.soloQuitar}
                              onClick={() => ajustarCantidad(grupo, optionId, 1)}
                              style={botonCantidadStyle(alcanzoMax || opcion.soloQuitar)}
                            >
                              +
                            </button>
                          </div>
                        </div>
                      );
                    }
                    const isSelected = elegidas.includes(optionId);
                    const disabled = alcanzoMax && !isSelected;
                    return (
                      <button
                        key={optionId}
                        type="button"
                        onClick={() => toggleOpcion(grupo, optionId)}
                        style={opcionButtonStyle(isSelected, disabled)}
                        disabled={disabled}
                      >
                        <span>{opcion.nombre}</span>
                        {!esDinamico && Number(opcion.precio_adicional) > 0 ? (
                          <span style={{ color: 'var(--vg-f-ffcf7d)', fontWeight: 700 }}>+${Number(opcion.precio_adicional).toFixed(2)}</span>
                        ) : null}
                      </button>
                    );
                  })}
                </div>
              </div>
            );
          })}

          {error ? <div style={{ color: 'var(--vg-f-ff9d9d)', fontSize: 13 }}>{error}</div> : null}

          {gruposSinElegir ? (
            <div style={avisoAcompananteStyle}>
              <span>No elegiste {gruposSinElegir.join(', ')}. ¿Seguro que quieres continuar sin acompañante?</span>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                <button type="button" onClick={handleContinuarSinAcompanante} style={modalAddButtonStyle}>
                  Continuar sin acompañante
                </button>
                <button type="button" onClick={() => setGruposSinElegir(null)} style={opcionButtonStyle(false)}>
                  Volver a elegir
                </button>
              </div>
            </div>
          ) : (
            <div style={modalFooterStyle}>
              <button type="button" onClick={handleConfirmar} style={modalAddButtonStyle}>
                Agregar al pedido
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

const controlesCantidadStyle = {
  display: 'flex',
  alignItems: 'center',
  flexShrink: 0,
};

const botonCantidadStyle = (disabled) => ({
  ...qtyButtonStyle,
  width: 40,
  height: 40,
  cursor: disabled ? 'not-allowed' : 'pointer',
  opacity: disabled ? 0.38 : 1,
});

const opcionButtonStyle = (isSelected, disabled = false) => ({
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'space-between',
  gap: 10,
  width: '100%',
  boxSizing: 'border-box',
  textAlign: 'left',
  borderRadius: 12,
  border: isSelected ? '1px solid var(--vg-f-ff8484-a700)' : '1px solid rgba(var(--vg-ink), 0.14)',
  background: isSelected ? 'rgba(255, 90, 90, 0.16)' : 'rgba(var(--vg-ink), 0.03)',
  color: disabled ? 'var(--vg-f-8a7a7a)' : 'var(--vg-text-strong)',
  padding: '10px 12px',
  fontSize: 14,
  fontWeight: isSelected ? 700 : 500,
  cursor: disabled ? 'not-allowed' : 'pointer',
  opacity: disabled ? 0.5 : 1,
});

const avisoAcompananteStyle = {
  display: 'grid',
  gap: 10,
  padding: '12px 14px',
  borderRadius: 14,
  border: '1px solid var(--vg-f-ffbe78-a350)',
  background: 'rgba(255, 170, 60, 0.1)',
  color: 'var(--vg-f-ffe1b8)',
  fontSize: 13,
  marginTop: 6,
};

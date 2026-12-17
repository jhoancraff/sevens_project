import { useCallback, useEffect, useRef, useState } from 'react';
import { runWithActiveGuard, hasActiveGuard } from './dirtyGuardRegistry';
import { consumeSuppressedPopState } from './popStateSuppression';

/**
 * Reemplaza un simple `useState(vistaInicial)` para el router interno de
 * pantallas (WelcomeScreen) por uno que además sincroniza cada navegación con
 * `window.history`, para que el botón/gesto físico de "Atrás" del celular
 * navegue hacia la vista anterior en vez de salir de la app.
 *
 * Devuelve { activeView, goToView, goBackView }:
 *   - goToView(view)  — navegación "hacia adelante" (entrar a una subvista
 *     nueva: abrir un formulario, editar un registro, ir a un reporte...).
 *     Empuja `view` a la pila interna y a `window.history`.
 *   - goBackView()    — navegación "hacia atrás": saca la vista actual de la
 *     pila y vuelve a la anterior. A diferencia de codificar a mano "a qué
 *     vista específica regresa cada pantalla" (como estaba antes, un
 *     `onBack={() => setActiveView('padre-especifico')}` por cada una), acá
 *     el padre correcto sale solo de la ruta real que el usuario recorrió —
 *     así una misma pantalla (ej. el comprobante de pago) vuelve al lugar
 *     correcto sin importar desde cuál de sus varios padres posibles se
 *     entró.
 *
 * El gesto físico de Atrás dispara `popstate`, que hace exactamente lo mismo
 * que goBackView (sacar la vista actual de la pila) — así clickear "Volver"
 * en pantalla y presionar Atrás en el celular quedan sincronizados con la
 * MISMA pila, sin duplicar entradas ni romper el historial. Si el usuario ya
 * está en la vista raíz (sin nada apilado encima) y presiona Atrás, no hay
 * listener nuestro activo para esa capa y el navegador hace su
 * comportamiento nativo (salir de la app) — tal como se pidió.
 *
 * `event.state.__appView` (lo que de verdad guarda el navegador en cada
 * entrada) es la fuente de verdad para QUÉ vista mostrar tras un Atrás — la
 * pila interna (`stackRef`) es solo un cache local para saber "cuál es el
 * padre" y no depender de codificar cada `onBack` a mano. La pila también se
 * persiste en `sessionStorage` (ver `persistStack`/`loadPersistedStack`) y se
 * restaura al montar el hook, para que un F5 a mitad de sesión deje al
 * usuario en la misma vista en vez de volver siempre a `rootView` — sigue
 * perdiéndose el estado de React de esa vista (datos de formulario, scroll),
 * pero no la ubicación. Si un Atrás llega a una vista que no coincide con lo
 * que la pila esperaba como padre inmediato (no debería pasar en uso normal,
 * pero por ejemplo si `sessionStorage` quedó desactualizado respecto a la
 * profundidad real de `window.history`), el handler se resincroniza tomando
 * esa vista como única entrada confiable en vez de arrastrar el desfase.
 *
 * Guardián de cambios sin guardar (ver dirtyGuardRegistry/useUnsavedChangesGuard):
 * tanto goToView como goBackView consultan el registro antes de navegar — si
 * la pantalla activa tiene un formulario sucio, la navegación queda pendiente
 * y se abre el modal de confirmación en vez de perder los datos. Esto es lo
 * que protege el click en el Sidebar y cualquier otra navegación interna sin
 * que cada pantalla tenga que envolver cada botón a mano. El caso del Atrás
 * físico es más delicado porque el navegador YA movió el historial antes de
 * que nos enteremos (popstate no se puede cancelar): si hay un formulario
 * sucio, reponemos esa entrada de inmediato (deshaciendo visualmente el Atrás
 * sin que la pantalla cambie) y recién si el usuario confirma en el modal se
 * ejecuta el retroceso real.
 */
const VIEW_STACK_STORAGE_KEY = 'sevens:viewStack';

function loadPersistedStack() {
  try {
    const raw = window.sessionStorage.getItem(VIEW_STACK_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (Array.isArray(parsed) && parsed.length > 0 && parsed.every((entry) => typeof entry === 'string')) {
      return parsed;
    }
  } catch (error) {
    // sessionStorage no disponible (modo privado, cuota) o contenido corrupto — se ignora y arranca en rootView.
  }
  return null;
}

function persistStack(stack) {
  try {
    window.sessionStorage.setItem(VIEW_STACK_STORAGE_KEY, JSON.stringify(stack));
  } catch (error) {
    // Si sessionStorage falla la navegación sigue funcionando, solo sin persistencia entre recargas.
  }
}

// Se llama al cerrar sesión para que el próximo login (del mismo usuario o
// de otro, en un dispositivo compartido) arranque en rootView en vez de
// heredar la vista en la que había quedado la sesión anterior.
export function clearPersistedViewStack() {
  try {
    window.sessionStorage.removeItem(VIEW_STACK_STORAGE_KEY);
  } catch (error) {
    // nada que limpiar si sessionStorage no está disponible
  }
}

export default function useViewHistory(rootView) {
  // Restaura la pila de navegación persistida (ver persistStack más abajo) para
  // que un F5 a mitad de sesión deje al usuario en la misma vista en vez de
  // siempre volver a rootView — la limitación de perder el estado de React
  // (datos de formulario, scroll, etc.) sigue existiendo, pero ya no se pierde
  // además la ubicación.
  const stackRef = useRef();
  if (!stackRef.current) {
    stackRef.current = loadPersistedStack() || [rootView];
  }
  const [activeView, setActiveView] = useState(() => stackRef.current[stackRef.current.length - 1]);
  // true mientras estamos procesando un popstate que nosotros mismos
  // provocamos (con goBackView -> history.back()), para no reprocesarlo de
  // nuevo cuando el evento realmente llega.
  const suppressNextPopStateRef = useRef(false);
  // handlePopState necesita "cuál es la vista actual ANTES de este evento"
  // para poder reponerla si hay que cancelar un Atrás por datos sin guardar
  // — un ref en vez de leer `activeView` directo evita recrear el listener
  // en cada navegación.
  const activeViewAtEventRef = useRef(activeView);
  activeViewAtEventRef.current = activeView;

  useEffect(() => {
    // La primera entrada del historial (la que ya existía cuando esta pestaña
    // cargó, antes de que goToView empujara nada) nunca pasa por pushState —
    // así que llega sin `__appView`. Sin esto, el PRIMER Atrás después de UNA
    // sola navegación cae justo en esa entrada sin etiqueta: el handler de
    // popstate la trata como "fuera de la app" (ver el `if (!targetView)`
    // más abajo) y no hace nada, dejando la pantalla congelada — recién el
    // Atrás siguiente sale de Chrome de una, sin haber mostrado nunca Home en
    // el medio. replaceState (no pushState: no debe sumar profundidad) deja
    // esa entrada marcada como la raíz desde el arranque.
    // Si se restauró una pila de más de una vista, reconstruimos esa misma
    // profundidad en window.history (en vez de solo marcar la vista restaurada
    // como raíz) para que el gesto físico de Atrás siga funcionando capa por
    // capa justo después de un F5.
    const stack = stackRef.current;
    window.history.replaceState({ __appView: stack[0] }, '');
    for (let i = 1; i < stack.length; i += 1) {
      window.history.pushState({ __appView: stack[i] }, '');
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const goToView = useCallback((view) => {
    runWithActiveGuard(() => {
      stackRef.current.push(view);
      persistStack(stackRef.current);
      window.history.pushState({ __appView: view }, '');
      setActiveView(view);
    });
  }, []);

  const goBackView = useCallback(() => {
    runWithActiveGuard(() => {
      const stack = stackRef.current;
      if (stack.length <= 1) {
        // Ya está en la raíz — no hay nada propio que retroceder. No tocamos
        // history acá: si esto se llamó desde un botón "Volver" en la raíz
        // simplemente no hace nada, correcto.
        return;
      }
      stack.pop();
      persistStack(stack);
      const target = stack[stack.length - 1];
      suppressNextPopStateRef.current = true;
      window.history.back();
      setActiveView(target);
    });
  }, []);

  // Para correcciones automáticas (ej. un guard de permisos que redirige lejos
  // de una vista prohibida apenas cambia el rol/la vista) que NO son una
  // navegación real del usuario: cambia la vista actual sin apilar una
  // entrada nueva de "adelante" ni tratarla como "atrás", y SIN pasar por el
  // guardián de cambios sin guardar (una corrección de permisos no es algo
  // que el usuario pueda cancelar quedándose con datos sin guardar).
  const replaceView = useCallback((view) => {
    const stack = stackRef.current;
    stack[stack.length - 1] = view;
    persistStack(stack);
    window.history.replaceState({ __appView: view }, '');
    setActiveView(view);
  }, []);

  useEffect(() => {
    const applyResync = (targetView) => {
      // Caso normal: el navegador retrocedió exactamente a lo que la pila
      // esperaba como padre — solo falta sacar el tope.
      const stack = stackRef.current;
      if (stack.length > 1 && stack[stack.length - 2] === targetView) {
        stack.pop();
      } else if (stack[stack.length - 1] === targetView) {
        // Atrás cerró una capa de la vista actual. Conservamos sus vistas anteriores.
        return;
      } else {
        // Desfase (típicamente por una recarga a mitad de sesión, ver el
        // efecto de arriba): confiamos en lo que el navegador dice y
        // reconstruimos la pila con eso como único dato confiable, en vez de
        // arrastrar un pop que ya no corresponde a la posición real.
        stackRef.current = [targetView];
      }
      persistStack(stackRef.current);
    };

    const handlePopState = (event) => {
      if (suppressNextPopStateRef.current) {
        suppressNextPopStateRef.current = false;
        return;
      }
      if (consumeSuppressedPopState()) {
        // Este popstate lo disparó una capa (useMobileBackHandler) consumiendo
        // su propia entrada de historial al cerrarse — no es un Atrás real del
        // usuario intentando salir de esta vista, así que no corresponde ni
        // resincronizar la pila ni consultar el guardián de cambios sin
        // guardar. Ver popStateSuppression.js.
        return;
      }

      const targetView = event.state?.__appView;
      if (!targetView) {
        // Salimos de todo lo que esta app empujó (o el estado no es
        // nuestro) — comportamiento nativo del navegador, tal como se pidió.
        return;
      }

      if (hasActiveGuard()) {
        // El navegador ya retrocedió una entrada real — la "cancelamos"
        // reponiéndola (la pantalla activa no cambia visualmente) y recién
        // ejecutamos el retroceso de verdad si el usuario confirma salir en
        // el modal.
        window.history.pushState({ __appView: activeViewAtEventRef.current }, '');
        runWithActiveGuard(() => {
          applyResync(targetView);
          suppressNextPopStateRef.current = true;
          window.history.back();
          setActiveView(targetView);
        });
        return;
      }

      applyResync(targetView);
      setActiveView(targetView);
    };

    window.addEventListener('popstate', handlePopState);
    return () => window.removeEventListener('popstate', handlePopState);
  }, []);

  return { activeView, previousView: stackRef.current.at(-2), goToView, goBackView, replaceView };
}

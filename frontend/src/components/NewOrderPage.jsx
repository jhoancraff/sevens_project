import { useEffect, useMemo, useRef, useState } from 'react';
import BsAmount from './BsAmount';
import UnsavedChangesModal from './UnsavedChangesModal';
import Toast from './Toast';
import useExchangeRate from '../hooks/useExchangeRate';
import useMobileBackHandler from '../hooks/useMobileBackHandler';
import { suppressNextPopState } from '../hooks/popStateSuppression';
import useUnsavedChangesGuard from '../hooks/useUnsavedChangesGuard';
import useToast from '../hooks/useToast';

// Los productos de estas categorías se piden únicamente como acompañante
// (grupo de opciones dinámico) de un plato principal, nunca sueltos desde el
// menú — por eso no deben aparecer en la barra de categorías ni en la grilla
// principal. El picker de acompañantes las sigue leyendo directo de `products`
// por categoria_id, así que esto no le afecta.
const HIDDEN_MENU_CATEGORIES = ['guarniciones'];

function isHiddenMenuCategory(categoriaNombre) {
  return HIDDEN_MENU_CATEGORIES.includes((categoriaNombre || '').trim().toLowerCase());
}

// Un producto no se ofrece en el menú si su categoría es solo de acompañantes o si la administración la desactivó
// (categoria_activa === false). Sigue en `products` para poder mostrar pedidos que ya lo traen.
function isHiddenMenuProduct(product) {
  return isHiddenMenuCategory(product.categoria_nombre)
    || product.categoria_activa === false
    || product.bloqueado_para_venta === true;
}

const TIPO_PEDIDO_LABEL = { llevar: 'Para llevar', delivery: 'Delivery' };

// Cuántos productos se muestran de una vez dentro de una categoría; el resto se pide con «Ver más»,
// para que la página no se alargue sin fin cuando una categoría trae muchos platos.
const PRODUCTOS_POR_PAGINA = 12;

function NewOrderPage({
  isMobile,
  mesas,
  products,
  adicionales = [],
  loadingData,
  waiterName,
  onBack,
  initialMesaId,
  initialCliente,
  initialTipoPedido,
  initialClienteCedula,
  initialClienteTelefono,
  initialPedidoDestinoId,
  initialPedidoPendiente,
  initialGrupoPedidoId,
  initialNotaCreditoId,
  onSubmitSuccess,
  checkMesasOcupadas = false,
}) {
  const tasaCambio = useExchangeRate();
  const isSalonRound = Boolean(initialMesaId && initialPedidoDestinoId);
  const isAddingRound = isSalonRound || Boolean(initialTipoPedido);
  const submitLabel = isSalonRound
    ? (initialPedidoPendiente ? 'Agregar productos' : 'Enviar ronda')
    : 'Registrar pedido';
  const solicitudRonda = useRef(null);
  const [orderHeader, setOrderHeader] = useState({
    mesaId: initialMesaId ? String(initialMesaId) : '',
    tipoPedido: initialTipoPedido || 'local',
    cliente: initialCliente || '',
    clienteCedula: initialClienteCedula || '',
    clienteTelefono: initialClienteTelefono || '',
    notas: '',
  });
  const [cartItems, setCartItems] = useState([]);
  // Cargo de delivery (ver delivery.py): las zonas activas, la elegida ('' = sin cargo, un id, o 'otro' para un
  // monto libre) y el monto en $, que caja puede cambiar. No es un producto: no entra al carrito ni a cocina.
  const [zonasDelivery, setZonasDelivery] = useState([]);
  const [puedeCambiarMontoDelivery, setPuedeCambiarMontoDelivery] = useState(false);
  const [zonaDeliveryId, setZonaDeliveryId] = useState('');
  const [cargoDelivery, setCargoDelivery] = useState('');
  // Servicios adicionales (descorche, decoración...): el catálogo lo arma el administrador; cualquier rol puede agregar
  // uno o varios al pedido, y el mismo más de una vez. No llevan IVA ni pasan por cocina.
  const [serviciosCatalogo, setServiciosCatalogo] = useState([]);
  const [serviciosElegidos, setServiciosElegidos] = useState([]);
  const { toast, showSuccess, showError, hideToast } = useToast();
  // null = se ve la carta (las categorías); con un nombre se ven solo los productos de esa categoría.
  const [catalogType, setCatalogType] = useState(null);
  const [searchTerm, setSearchTerm] = useState('');
  const [visibleCount, setVisibleCount] = useState(PRODUCTOS_POR_PAGINA);
  const menuTopRef = useRef(null);
  const [isTablet, setIsTablet] = useState(() => window.matchMedia('(max-width: 1100px)').matches);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [queuedCount, setQueuedCount] = useState(() => getQueuedOrders().length);
  const [isSyncingQueue, setIsSyncingQueue] = useState(false);
  const [isOnline, setIsOnline] = useState(() => navigator.onLine);
  const [promotionsByProductId, setPromotionsByProductId] = useState({});
  const [detailProduct, setDetailProduct] = useState(null);
  const [cartModalOpen, setCartModalOpen] = useState(false);
  // En movil, `position: fixed` se ancla al viewport DE LAYOUT, que la mayoria
  // de navegadores NO encoge cuando aparece el teclado (solo encogen el
  // viewport VISUAL) — el resultado es que la barra queda "pegada" detras del
  // teclado, fuera de lo que se ve, y hay que scrollear para alcanzarla.
  // window.visualViewport SI reporta el tamaño real visible; con eso
  // calculamos cuanto tapa el teclado y subimos la barra esa misma distancia.
  const [keyboardOffset, setKeyboardOffset] = useState(0);
  useEffect(() => {
    const visualViewport = window.visualViewport;
    if (!visualViewport) {
      return undefined;
    }
    const handleViewportResize = () => {
      const offset = window.innerHeight - visualViewport.height - visualViewport.offsetTop;
      setKeyboardOffset(Math.max(0, Math.round(offset)));
    };
    visualViewport.addEventListener('resize', handleViewportResize);
    visualViewport.addEventListener('scroll', handleViewportResize);
    handleViewportResize();
    return () => {
      visualViewport.removeEventListener('resize', handleViewportResize);
      visualViewport.removeEventListener('scroll', handleViewportResize);
    };
  }, []);
  const [addonPickerFor, setAddonPickerFor] = useState(null);
  const [pesoPickerFor, setPesoPickerFor] = useState(null);
  const [opcionesPickerFor, setOpcionesPickerFor] = useState(null);
  const [pendingPeso, setPendingPeso] = useState(null);
  const [armarPlatoActivo, setArmarPlatoActivo] = useState(false);
  const [grupoActual, setGrupoActual] = useState(null);
  const [nextGrupoId, setNextGrupoId] = useState(1);
  const { guard, isConfirmOpen, confirmLeave, cancelLeave, markClean } = useUnsavedChangesGuard({ cartItems, orderHeader });
  const [mesasOcupadasPorId, setMesasOcupadasPorId] = useState({});

  // Solo el mesero necesita esto: cajera/admin pueden entrar a cualquier mesa
  // para ayudar (ver la excepcion de pedido_create_view), asi que para ellos
  // no tiene sentido deshabilitar nada acá. Se pide una sola vez al entrar —
  // si la ocupacion cambia mientras el mesero sigue en esta pantalla, el
  // backend igual la vuelve a validar al registrar (ver _otro_mesero_en_mesa).
  useEffect(() => {
    if (!checkMesasOcupadas) {
      return;
    }
    let cancelled = false;
    fetch('/api/mesas/ocupadas/', { credentials: 'include', cache: 'no-store' })
      .then((response) => response.json().catch(() => ({})))
      .then((data) => {
        if (cancelled || !data.ok) {
          return;
        }
        const porId = {};
        (data.mesas_ocupadas || []).forEach((mesa) => {
          porId[mesa.mesa_id] = mesa;
        });
        setMesasOcupadasPorId(porId);
      })
      .catch(() => {
        // Sin esta lista el selector simplemente no deshabilita nada — el
        // backend sigue protegiendo la mesa igual al registrar.
      });
    return () => {
      cancelled = true;
    };
  }, [checkMesasOcupadas]);

  useEffect(() => {
    let cancelled = false;

    const loadPromotions = async () => {
      try {
        const response = await fetch('/api/promociones/', {
          credentials: 'include',
          cache: 'no-store',
        });
        const data = await response.json();
        if (!response.ok || !data.ok || cancelled) {
          return;
        }
        const map = {};
        (Array.isArray(data.promotions) ? data.promotions : []).forEach((promotion) => {
          map[promotion.producto_id] = promotion;
        });
        setPromotionsByProductId(map);
      } catch (error) {
        // Sin promociones disponibles no bloquea la toma de pedidos.
      }
    };

    loadPromotions();
    return () => {
      cancelled = true;
    };
  }, []);

  // La carta: una tarjeta por categoría, con su cantidad de productos y la foto del primero que tenga.
  const categoryCards = useMemo(() => {
    const porNombre = new Map();
    products.forEach((product) => {
      const nombre = product.categoria_nombre;
      if (!nombre || isHiddenMenuProduct(product)) {
        return;
      }
      if (!porNombre.has(nombre)) {
        porNombre.set(nombre, { nombre, count: 0, portada: '' });
      }
      const tarjeta = porNombre.get(nombre);
      tarjeta.count += 1;
      if (!tarjeta.portada && product.imagen_url) {
        tarjeta.portada = product.imagen_url;
      }
    });
    return Array.from(porNombre.values()).sort((a, b) => a.nombre.localeCompare(b.nombre));
  }, [products]);

  // En la carta no se listan productos; al abrir una categoría (o buscar) sí. Buscar dentro de una
  // categoría abierta busca solo en ella; desde la carta busca en todas.
  const searchText = searchTerm.trim().toLowerCase();
  const enCarta = !catalogType && !searchText;
  const visibleProducts = useMemo(() => {
    if (enCarta) {
      return [];
    }
    return products.filter((product) => {
      if (isHiddenMenuProduct(product)) {
        return false;
      }
      const matchesCategory = !catalogType || product.categoria_nombre === catalogType;
      const matchesSearch = !searchText || product.nombre.toLowerCase().includes(searchText);
      return matchesCategory && matchesSearch;
    });
  }, [products, catalogType, searchText, enCarta]);
  const productosMostrados = visibleProducts.slice(0, visibleCount);
  const productosRestantes = visibleProducts.length - productosMostrados.length;

  useEffect(() => {
    setVisibleCount(PRODUCTOS_POR_PAGINA);
  }, [catalogType, searchText]);

  const abrirCategoria = (nombre) => {
    setCatalogType(nombre);
    setSearchTerm('');
    // Que los productos de la categoría queden a la vista sin tener que subir o bajar la página.
    window.requestAnimationFrame(() => {
      menuTopRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    });
  };

  const volverALaCarta = () => {
    setCatalogType(null);
    setSearchTerm('');
  };

  // El botón «Atrás» del celular regresa a la carta en vez de sacar de la pantalla de pedido. Ese mismo
  // «Atrás» también lo recibe el control de navegación de la app, que con productos en el pedido lo tomaría
  // por un intento de salir y mostraría el aviso de cambios sin guardar; como aquí solo se vuelve a la carta,
  // se le indica que ignore esta pulsación.
  useMobileBackHandler(!enCarta, () => {
    suppressNextPopState();
    volverALaCarta();
  });

  const cartCount = useMemo(
    () => cartItems.reduce((total, item) => total + item.quantity, 0),
    [cartItems],
  );

  // Cuántos platos lleva el pedido de cada categoría: se muestra en su tarjeta de la carta.
  const cartPorCategoria = useMemo(() => {
    const categoriaDe = new Map(products.map((product) => [product.id, product.categoria_nombre]));
    const porCategoria = {};
    cartItems.forEach((item) => {
      const categoria = categoriaDe.get(item.productId);
      if (categoria) {
        porCategoria[categoria] = (porCategoria[categoria] || 0) + (item.pesoGramos ? 1 : item.quantity);
      }
    });
    return porCategoria;
  }, [cartItems, products]);

  const subtotalProductos = useMemo(
    () => cartItems.reduce((total, item) => total + computeItemTotal(item, products, promotionsByProductId), 0),
    [cartItems, products, promotionsByProductId],
  );

  // El delivery se cobra una sola vez, en el pedido original: una ronda agregada o un canje no lo repiten.
  const cobraDelivery = orderHeader.tipoPedido === 'delivery' && !initialGrupoPedidoId && !initialNotaCreditoId;
  const deliveryFee = cobraDelivery ? Math.max(0, Number(cargoDelivery) || 0) : 0;
  const serviciosTotal = serviciosElegidos.reduce((suma, elegido) => {
    const servicio = serviciosCatalogo.find((item) => item.id === elegido.servicioId);
    return suma + (servicio ? Number(servicio.precio) * elegido.cantidad : 0);
  }, 0);
  const totalEstimado = subtotalProductos + deliveryFee + serviciosTotal;
  const zonaDeliveryElegida = zonasDelivery.find((zona) => String(zona.id) === String(zonaDeliveryId));
  const deliveryLabel = zonaDeliveryElegida ? `Delivery (${zonaDeliveryElegida.nombre})` : 'Delivery';

  useEffect(() => {
    let cancelado = false;
    fetch('/api/servicios-adicionales/', { credentials: 'include', cache: 'no-store' })
      .then((response) => response.json())
      .then((data) => {
        if (!cancelado && data && data.ok) setServiciosCatalogo(Array.isArray(data.servicios) ? data.servicios : []);
      })
      .catch(() => {
        // Sin catálogo el pedido se registra igual, sin servicios.
      });
    return () => { cancelado = true; };
  }, []);

  const agregarServicio = (servicioId) => {
    setServiciosElegidos((actual) => (
      actual.some((item) => item.servicioId === servicioId)
        ? actual.map((item) => (item.servicioId === servicioId ? { ...item, cantidad: Math.min(99, item.cantidad + 1) } : item))
        : [...actual, { servicioId, cantidad: 1 }]
    ));
  };
  const cambiarCantidadServicio = (servicioId, delta) => {
    setServiciosElegidos((actual) => actual
      .map((item) => (item.servicioId === servicioId ? { ...item, cantidad: Math.min(99, item.cantidad + delta) } : item))
      .filter((item) => item.cantidad > 0));
  };

  useEffect(() => {
    if (!cobraDelivery) {
      return undefined;
    }
    let cancelado = false;
    fetch('/api/delivery/zonas/', { credentials: 'include', cache: 'no-store' })
      .then((response) => response.json())
      .then((data) => {
        if (cancelado || !data || !data.ok) return;
        setZonasDelivery(Array.isArray(data.zonas) ? data.zonas : []);
        setPuedeCambiarMontoDelivery(Boolean(data.puede_cambiar_monto));
      })
      .catch(() => {
        // Sin zonas el delivery se registra igual (sin cargo, o con monto libre si caja lo escribe).
      });
    return () => { cancelado = true; };
  }, [cobraDelivery]);

  const handleZonaDelivery = (valor) => {
    setZonaDeliveryId(valor);
    if (valor === '') {
      setCargoDelivery('');
    } else if (valor !== 'otro') {
      const zona = zonasDelivery.find((item) => String(item.id) === String(valor));
      setCargoDelivery(zona ? String(Number(zona.tarifa)) : '');
    }
  };

  // Los grupoArmado internos son ids únicos que solo crecen (nunca se reasignan, ver
  // addToCart) — así el merge de líneas repetidas y la comparación con grupoActual
  // siguen siendo estables aunque el carrito cambie. El número "Plato N" que ve el
  // mesero es otra cosa: una posición 1..N recalculada de los grupos que quedan vivos
  // en este momento, para que quitar el "Plato 2" no deje un hueco (el próximo plato pasa
  // a ocupar el 2, y si se quita el "Plato 1" el que era "Plato 2" pasa a ser el 1). Se
  // usa tanto para mostrar el carrito como para lo que se manda al backend (buildPayload),
  // así lo que se ve mientras se arma el pedido es exactamente lo que se imprime.
  //
  // Los grupos de una categoría con prioridad_comanda (ej. Entrada) siempre quedan primero
  // en esta numeración —antes que cualquier otro plato—, sin importar en qué orden el
  // mesero los agregó al carrito: así el "Plato 1" que ve el mesero es el mismo que sale
  // primero (y resaltado como "PLATO 1 - ENTRADA") en la comanda de cocina.
  const grupoDisplayMap = useMemo(() => {
    const prioritarioPorGrupo = new Map();
    cartItems.forEach((item) => {
      if (!item.grupoArmado || prioritarioPorGrupo.get(item.grupoArmado)) {
        return;
      }
      const product = products.find((entry) => String(entry.id) === String(item.productId));
      if (product && product.categoria_prioridad_comanda) {
        prioritarioPorGrupo.set(item.grupoArmado, true);
      }
    });
    const rawIds = Array.from(new Set(cartItems.filter((item) => item.grupoArmado).map((item) => item.grupoArmado)))
      .sort((a, b) => {
        const prioridadA = prioritarioPorGrupo.get(a) ? 0 : 1;
        const prioridadB = prioritarioPorGrupo.get(b) ? 0 : 1;
        return prioridadA !== prioridadB ? prioridadA - prioridadB : a - b;
      });
    return new Map(rawIds.map((rawId, index) => [rawId, index + 1]));
  }, [cartItems, products]);

  const groupedCartItems = useMemo(() => {
    const groups = new Map();
    const ungrouped = [];
    cartItems.forEach((item) => {
      if (item.grupoArmado) {
        if (!groups.has(item.grupoArmado)) {
          groups.set(item.grupoArmado, []);
        }
        groups.get(item.grupoArmado).push(item);
      } else {
        ungrouped.push(item);
      }
    });
    // Se ordena por displayNumber (no por grupoId crudo) para que un plato prioritario
    // (ej. Entrada) también aparezca visualmente primero en esta lista, coincidiendo con
    // el número que se le asignó y con el orden en que va a salir en la comanda.
    const platos = Array.from(groups.entries())
      .map(([grupoId, items]) => ({ grupoId, displayNumber: grupoDisplayMap.get(grupoId) || grupoId, items }))
      .sort((a, b) => a.displayNumber - b.displayNumber);
    return { platos, ungrouped };
  }, [cartItems, grupoDisplayMap]);

  const selectedMesa = useMemo(
    () => mesas.find((mesa) => String(mesa.id) === String(orderHeader.mesaId)),
    [mesas, orderHeader.mesaId],
  );

  useEffect(() => {
    const tabletQuery = window.matchMedia('(max-width: 1100px)');
    const handleViewportChange = (event) => setIsTablet(event.matches);
    setIsTablet(tabletQuery.matches);
    tabletQuery.addEventListener('change', handleViewportChange);
    return () => tabletQuery.removeEventListener('change', handleViewportChange);
  }, []);

  useEffect(() => {
    const handleOnline = () => {
      setIsOnline(true);
      syncQueuedOrders();
    };

    const handleOffline = () => {
      setIsOnline(false);
    };

    window.addEventListener('online', handleOnline);
    window.addEventListener('offline', handleOffline);

    if (navigator.onLine) {
      syncQueuedOrders();
    }

    return () => {
      window.removeEventListener('online', handleOnline);
      window.removeEventListener('offline', handleOffline);
    };
  }, []);

  const isCompact = isMobile || isTablet;

  const queueCurrentOrder = (payload) => {
    const queue = getQueuedOrders();
    queue.push({
      id: cryptoRandomId(),
      createdAt: new Date().toISOString(),
      payload,
    });
    setQueuedOrders(queue);
    setQueuedCount(queue.length);
  };

  const syncQueuedOrders = async () => {
    if (isSyncingQueue || !navigator.onLine) {
      return;
    }

    const queue = getQueuedOrders();
    if (queue.length === 0) {
      setQueuedCount(0);
      return;
    }

    setIsSyncingQueue(true);
    let synced = 0;
    const remaining = [];

    for (const item of queue) {
      try {
        const response = await fetch('/api/pedidos/', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCookie('csrftoken') || '',
          },
          credentials: 'include',
          body: JSON.stringify(item.payload),
        });

        const data = await response.json().catch(() => ({}));
        if (response.ok && data.ok) {
          synced += 1;
          continue;
        }

        if (response.status === 401) {
          remaining.push(item);
          remaining.push(...queue.slice(queue.indexOf(item) + 1));
          break;
        }

        remaining.push(item);
      } catch (error) {
        remaining.push(item);
      }
    }

    setQueuedOrders(remaining);
    setQueuedCount(remaining.length);
    setIsSyncingQueue(false);

    if (synced > 0) {
      showSuccess(`Se sincronizaron ${synced} pedido(s) en cola.`);
    }
  };

  const handleStartArmarPlato = () => {
    // El número de plato solo se reserva (avanza nextGrupoId) cuando se agrega el primer
    // producto a ese plato, dentro de addToCart — no aquí. Así, si el mesero abre "Armar
    // Plato" y no llega a registrar nada, el siguiente plato reutiliza el mismo número
    // en vez de saltárselo.
    setGrupoActual(nextGrupoId);
    setArmarPlatoActivo(true);
  };

  const handleNuevoPlato = () => {
    setGrupoActual(nextGrupoId);
  };

  const handleTerminarArmado = () => {
    setArmarPlatoActivo(false);
    setGrupoActual(null);
  };

  const resetArmarPlato = () => {
    setArmarPlatoActivo(false);
    setGrupoActual(null);
    setNextGrupoId(1);
  };

  const addToCart = (product, options = {}) => {
    const opciones = options.opcionesElegidas || [];
    // Categorías con arma_plato_automatico (ej. Entrada, Especialidad de la Casa) no
    // pasan por la barra manual "Armar plato"/"Terminar": cada producto agregado reserva
    // y cierra su propio número de plato en el momento, sin tocar armarPlatoActivo ni
    // grupoActual — así no interfiere con un armado manual en curso de otra categoría.
    const autoArmarPlato = Boolean(product.categoria_arma_plato_automatico);
    let grupoArmado = null;
    let consumesGrupo = false;
    if (autoArmarPlato) {
      grupoArmado = nextGrupoId;
      consumesGrupo = true;
    } else if (armarPlatoActivo) {
      grupoArmado = grupoActual;
      // Primer producto que cae en este plato: recién ahora se "consume" su número, para
      // que el próximo "+ Nuevo plato" avance de verdad en vez de saltar números vacíos.
      consumesGrupo = grupoArmado === nextGrupoId;
    }

    if (product.venta_por_peso) {
      const pesoGramos = Number(options.pesoGramos);
      if (!pesoGramos || pesoGramos <= 0) {
        return;
      }
      if (consumesGrupo) {
        setNextGrupoId((current) => current + 1);
      }
      setCartItems((current) => [
        ...current,
        { id: cryptoRandomId(), productId: product.id, quantity: 1, notes: '', adicionales: [], opciones, pesoGramos, grupoArmado },
      ]);
      return;
    }

    if (consumesGrupo) {
      setNextGrupoId((current) => current + 1);
    }

    const opcionesKey = (list) => (list || []).map((o) => `${o.preparacionId || ''}:${o.productoId || ''}`).sort().join(',');

    setCartItems((current) => {
      const existing = current.find((item) => (
        item.productId === product.id
        && item.grupoArmado === grupoArmado
        && !item.pesoGramos
        && opcionesKey(item.opciones) === opcionesKey(opciones)
      ));
      if (existing) {
        return current.map((item) => (
          item.id === existing.id ? { ...item, quantity: item.quantity + 1 } : item
        ));
      }
      return [
        ...current,
        { id: cryptoRandomId(), productId: product.id, quantity: 1, notes: '', adicionales: [], opciones, pesoGramos: null, grupoArmado },
      ];
    });
  };

  const productoTieneOpciones = (product) => (
    Array.isArray(product.grupos_opciones) && product.grupos_opciones.length > 0
  );

  const handleAgregarProducto = (product) => {
    // Primero el peso (si aplica) y después los acompañantes: así el mesero sabe
    // cuánto va a pesar el corte antes de que le pregunten con qué lo acompaña.
    if (product.venta_por_peso) {
      setPesoPickerFor(product);
      return;
    }
    if (productoTieneOpciones(product)) {
      setOpcionesPickerFor(product);
      return;
    }
    addToCart(product);
  };

  const addAddonToCartItem = (itemId, addonId) => {
    if (!addonId) {
      return;
    }
    const addonInfo = adicionales.find((entry) => String(entry.id) === String(addonId));
    if (!addonInfo) {
      return;
    }
    setCartItems((current) => current.map((item) => {
      if (item.id !== itemId) {
        return item;
      }
      const existingAddon = (item.adicionales || []).find((entry) => String(entry.preparacionId) === String(addonId));
      if (existingAddon) {
        return {
          ...item,
          adicionales: item.adicionales.map((entry) => (
            String(entry.preparacionId) === String(addonId) ? { ...entry, cantidad: entry.cantidad + 1 } : entry
          )),
        };
      }
      return {
        ...item,
        adicionales: [
          ...(item.adicionales || []),
          { preparacionId: addonInfo.id, nombre: addonInfo.nombre, cantidad: 1, precioUnitario: addonInfo.precio },
        ],
      };
    }));
  };

  const changeAddonQuantity = (itemId, addonId, delta) => {
    setCartItems((current) => current.map((item) => {
      if (item.id !== itemId) {
        return item;
      }
      return {
        ...item,
        adicionales: item.adicionales
          .map((entry) => (String(entry.preparacionId) === String(addonId) ? { ...entry, cantidad: entry.cantidad + delta } : entry))
          .filter((entry) => entry.cantidad > 0),
      };
    }));
  };

  const removeAddonFromCartItem = (itemId, addonId) => {
    setCartItems((current) => current.map((item) => (
      item.id === itemId
        ? { ...item, adicionales: item.adicionales.filter((entry) => String(entry.preparacionId) !== String(addonId)) }
        : item
    )));
  };

  const changeCartQuantity = (itemId, delta) => {
    setCartItems((current) => current
      .map((item) => (item.id === itemId ? { ...item, quantity: item.quantity + delta } : item))
      .filter((item) => item.quantity > 0));
  };

  const changeCartPeso = (itemId, delta) => {
    setCartItems((current) => current
      .map((item) => (item.id === itemId ? { ...item, pesoGramos: Number(item.pesoGramos || 0) + delta } : item))
      .filter((item) => item.pesoGramos === null || item.pesoGramos >= 10));
  };

  const updateCartNotes = (itemId, notes) => {
    setCartItems((current) => current.map((item) => (
      item.id === itemId ? { ...item, notes } : item
    )));
  };

  const removeCartItem = (itemId) => {
    setCartItems((current) => current.filter((item) => item.id !== itemId));
  };

  const getCartQuantity = (productId) => cartItems
    .filter((item) => item.productId === productId)
    .reduce((total, item) => total + (item.pesoGramos ? 1 : item.quantity), 0);

  const buildPayload = () => ({
    mesa_id: orderHeader.mesaId ? Number(orderHeader.mesaId) : null,
    tipo_pedido: orderHeader.tipoPedido,
    cliente_nombre: orderHeader.cliente,
    cliente_cedula: orderHeader.clienteCedula,
    cliente_telefono: orderHeader.clienteTelefono,
    // La cuenta elegida vincula la ronda en salón, para llevar y delivery.
    grupo_pedido_id: initialGrupoPedidoId || null,
    solicitud_ronda: isSalonRound ? solicitudRonda.current : null,
    // Este pedido es el reemplazo de un canje (ver VGNotaCredito.TIPOS_RESOLUCION
    // en devoluciones_views.py): pedido_create_view lo liga a la NC, lo fuerza
    // sin mesa y pedidos_cobro_view/pedidos_delivery_view lo excluyen de cobro
    // porque ya está pagado con el dinero del documento que esa NC anuló.
    nota_credito_id: initialNotaCreditoId || null,
    notas: orderHeader.notas,
    // Cargo de delivery: la zona (su tarifa se usa si no hay monto) y el monto final que caja dejó.
    zona_delivery_id: cobraDelivery && zonaDeliveryId && zonaDeliveryId !== 'otro' ? Number(zonaDeliveryId) : null,
    cargo_delivery: cobraDelivery && cargoDelivery !== '' ? cargoDelivery : null,
    servicios: serviciosElegidos.map((item) => ({ servicio_id: item.servicioId, cantidad: item.cantidad })),
    items: cartItems.map((item) => ({
      product_id: Number(item.productId),
      cantidad: Number(item.quantity || 1),
      peso_gramos: item.pesoGramos ? Number(item.pesoGramos) : null,
      // Se manda el número renumerado (1..N sin huecos), no el id interno crudo — así el
      // "Plato N" que imprime cocina coincide con el que el mesero vio en el carrito.
      grupo_armado: item.grupoArmado ? grupoDisplayMap.get(item.grupoArmado) : null,
      notas: item.notes,
      adicionales: (item.adicionales || []).map((addon) => ({
        preparacion_id: Number(addon.preparacionId),
        cantidad: Number(addon.cantidad || 1),
      })),
      opciones: (item.opciones || []).map((opcion) => (
        opcion.productoId ? {
          grupo_id: Number(opcion.grupoId),
          producto_id: Number(opcion.productoId),
        } : {
          grupo_id: Number(opcion.grupoId),
          preparacion_id: Number(opcion.preparacionId),
        }
      )),
    })),
  });

  const handleSubmit = async (event) => {
    event.preventDefault();

    if (!isSalonRound && !orderHeader.cliente.trim()) {
      showError('Ingresa el nombre del cliente antes de registrar el pedido.');
      return;
    }

    if (orderHeader.tipoPedido === 'local' && !orderHeader.mesaId) {
      showError('Selecciona una mesa antes de registrar el pedido.');
      return;
    }

    if (cartItems.length === 0) {
      showError('Agrega al menos un plato para registrar el pedido.');
      return;
    }

    if (isSubmitting) {
      return;
    }

    setIsSubmitting(true);

    try {
      if (isSalonRound && !solicitudRonda.current) {
        solicitudRonda.current = Array.from(crypto.getRandomValues(new Uint8Array(16)),
          (byte) => byte.toString(16).padStart(2, '0')).join('');
      }
      const payload = buildPayload();
      const ruta = isSalonRound ? `/api/pedidos/${initialPedidoDestinoId}/agregar-productos/` : '/api/pedidos/';
      const response = await fetch(ruta, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRFToken': getCookie('csrftoken') || '',
        },
        credentials: 'include',
        body: JSON.stringify(payload),
      });

      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.ok) {
        if (!navigator.onLine && !isSalonRound) {
          queueCurrentOrder(payload);
          showSuccess(`Sin conexion. Pedido guardado en cola (${queuedCount + 1} pendiente(s)).`);
          setCartItems([]);
          setServiciosElegidos([]);
          resetArmarPlato();
          setOrderHeader((current) => ({ ...current, notas: '' }));
          markClean({ cartItems: [], orderHeader: { ...orderHeader, notas: '' } });
          return;
        }
        showError(data.message || 'No se pudo registrar el pedido. Intenta nuevamente.');
        return;
      }

      const mesaLabel = selectedMesa ? `Mesa ${selectedMesa.numero}` : 'Sin mesa';
      if (!isSalonRound) {
        showSuccess(`Pedido #${data.pedido.id} registrado: ${data.pedido.items} item(s), ${mesaLabel}, total $${Number(data.pedido.total).toFixed(2)}.`);
      }
      solicitudRonda.current = null;

      setCartItems([]);
      setServiciosElegidos([]);
      resetArmarPlato();
      setOrderHeader((current) => ({ ...current, notas: '' }));
      markClean({ cartItems: [], orderHeader: { ...orderHeader, notas: '' } });

      if (onSubmitSuccess) {
        onSubmitSuccess(data.pedido.id, Number(orderHeader.mesaId) || null, orderHeader.tipoPedido,
          isSalonRound ? {
            impresion: data.impresion, yaRegistrada: data.ya_registrada, detalleIds: data.detalle_ids,
            pendiente: data.pedido.estado === 'pendiente',
          } : undefined);
      }
    } catch (error) {
      if (!navigator.onLine && !isSalonRound) {
        const payload = buildPayload();
        queueCurrentOrder(payload);
        showSuccess(`Sin conexion. Pedido guardado en cola (${queuedCount + 1} pendiente(s)).`);
        setCartItems([]);
        setServiciosElegidos([]);
        resetArmarPlato();
        setOrderHeader((current) => ({ ...current, notas: '' }));
        markClean({ cartItems: [], orderHeader: { ...orderHeader, notas: '' } });
      } else {
        showError(isSalonRound
          ? 'No se pudo confirmar el envío. Reintenta desde esta pantalla cuando vuelva la conexión.'
          : 'Error de conexion al registrar el pedido. Verifica la red e intenta otra vez.');
      }
    } finally {
      setIsSubmitting(false);
    }
  };

  const renderCartLine = (item) => {
    const product = products.find((entry) => String(entry.id) === String(item.productId));
    if (!product) {
      return null;
    }
    const promotion = promotionsByProductId[product.id];
    const unitPrice = getUnitPrice(product, promotionsByProductId);
    const lineTotal = computeItemTotal(item, products, promotionsByProductId);

    return (
      <div key={item.id} style={cartLineStyle}>
        <div style={cartLineTopStyle}>
          <div style={cartLineNameStyle}>
            {product.nombre}
            {promotion ? <span style={promoInlineBadgeStyle}>-{promotion.porcentaje_descuento}%</span> : null}
          </div>
          <button type="button" onClick={() => removeCartItem(item.id)} style={cartRemoveButtonStyle} aria-label={`Quitar ${product.nombre}`}>
            ×
          </button>
        </div>
        <div style={cartLineControlsStyle}>
          {item.pesoGramos !== null ? (
            <div style={qtyStepperStyle}>
              <button type="button" onClick={() => changeCartPeso(item.id, -50)} style={qtyButtonStyle}>−</button>
              <span style={qtyValueStyle}>{item.pesoGramos} g</span>
              <button type="button" onClick={() => changeCartPeso(item.id, 50)} style={qtyButtonStyle}>+</button>
            </div>
          ) : (
            <div style={qtyStepperStyle}>
              <button type="button" onClick={() => changeCartQuantity(item.id, -1)} style={qtyButtonStyle}>−</button>
              <span style={qtyValueStyle}>{item.quantity}</span>
              <button type="button" onClick={() => changeCartQuantity(item.id, 1)} style={qtyButtonStyle}>+</button>
            </div>
          )}
          <div style={cartLineSubtotalStyle}>
            ${lineTotal.toFixed(2)}
            <BsAmount amountUsd={lineTotal} tasa={tasaCambio} />
          </div>
        </div>
        {item.pesoGramos !== null ? (
          <div style={pesoUnitPriceHintStyle}>${unitPrice.toFixed(2)}/kg</div>
        ) : null}
        <input
          type="text"
          value={item.notes}
          onChange={(event) => updateCartNotes(item.id, event.target.value)}
          placeholder="Indicaciones (sin cebolla, término medio...)"
          style={cartNotesInputStyle}
        />

        {(item.opciones || []).length > 0 ? (
          <div style={opcionesElegidasWrapStyle}>
            {item.opciones.map((opcion) => (
              <span key={`${opcion.grupoId}-${opcion.preparacionId || ''}-${opcion.productoId || ''}`} style={opcionElegidaChipStyle}>
                {opcion.nombre}
                {opcion.precioAdicional > 0 ? ` (+$${Number(opcion.precioAdicional).toFixed(2)})` : ''}
              </span>
            ))}
          </div>
        ) : null}

        {adicionales.length > 0 ? (
          <div style={addonSectionStyle}>
            {(item.adicionales || []).map((addon) => (
              <div key={addon.preparacionId} style={addonChipStyle}>
                <span>{addon.nombre}</span>
                <div style={qtyStepperStyle}>
                  <button type="button" onClick={() => changeAddonQuantity(item.id, addon.preparacionId, -1)} style={qtyButtonStyle}>−</button>
                  <span style={qtyValueStyle}>{addon.cantidad}</span>
                  <button type="button" onClick={() => changeAddonQuantity(item.id, addon.preparacionId, 1)} style={qtyButtonStyle}>+</button>
                </div>
                <span style={addonPriceStyle}>
                  ${(Number(addon.precioUnitario || 0) * addon.cantidad).toFixed(2)}
                  <BsAmount amountUsd={Number(addon.precioUnitario || 0) * addon.cantidad} tasa={tasaCambio} />
                </span>
                <button type="button" onClick={() => removeAddonFromCartItem(item.id, addon.preparacionId)} style={cartRemoveButtonStyle} aria-label={`Quitar ${addon.nombre}`}>
                  ×
                </button>
              </div>
            ))}

            <button
              type="button"
              onClick={() => setAddonPickerFor((current) => (current === item.id ? null : item.id))}
              style={addAddonButtonStyle(addonPickerFor === item.id)}
            >
              <span style={addAddonButtonIconStyle} aria-hidden="true">+</span>
              Agregar adicional (extra pagado)
            </button>

            {addonPickerFor === item.id ? (
              <div style={addonPickerPanelStyle}>
                {adicionales.map((addon) => (
                  <button
                    key={addon.id}
                    type="button"
                    onClick={() => {
                      addAddonToCartItem(item.id, addon.id);
                      setAddonPickerFor(null);
                    }}
                    style={addonPickerOptionStyle}
                  >
                    <span>{addon.nombre}</span>
                    <span style={addonPickerOptionPriceStyle}>
                      ${Number(addon.precio || 0).toFixed(2)}
                      <BsAmount amountUsd={addon.precio} tasa={tasaCambio} />
                    </span>
                  </button>
                ))}
              </div>
            ) : null}
          </div>
        ) : null}
      </div>
    );
  };

  return (
    <section style={orderContainerStyle(isCompact)}>
      <Toast toast={toast} onClose={hideToast} />
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
        <div>
          <div style={{ fontSize: 12, letterSpacing: '0.12em', textTransform: 'uppercase', color: 'var(--vg-f-f7a5a5)', marginBottom: 8 }}>
            Toma de pedido
          </div>
          <div style={{ fontSize: isMobile ? 24 : 32, fontWeight: 700, color: 'var(--vg-text-strong)' }}>
            {isSalonRound ? 'Agregar productos al pedido' : 'Nuevo pedido'}
          </div>
          <div style={{ color: 'var(--vg-f-c6c6c6)', marginTop: 8, fontSize: 14 }}>
            Mesero: {waiterName || 'Usuario'}
          </div>
        </div>
        <button type="button" onClick={() => guard(onBack)} style={ghostButtonStyle(isCompact)}>
          Volver a inicio
        </button>
      </div>

      <div style={offlineBannerStyle(isOnline, queuedCount > 0)}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <span aria-hidden="true">{isOnline ? '●' : '○'}</span>
          {isOnline ? `En linea · Cola: ${queuedCount}` : `Sin conexion · Cola: ${queuedCount}`}
        </div>
        <button
          type="button"
          onClick={syncQueuedOrders}
          style={syncQueueButtonStyle}
          disabled={!isOnline || queuedCount === 0 || isSyncingQueue}
        >
          {isSyncingQueue ? 'Sincronizando...' : 'Sincronizar ahora'}
        </button>
      </div>

      {isAddingRound ? (
        <div style={addRoundBannerStyle}>
          {isSalonRound ? (
            <>
              <strong>{initialCliente || 'Sin cliente'} · Pedido #{initialPedidoDestinoId}</strong>
              {' · '}{selectedMesa ? `Mesa ${selectedMesa.numero}` : 'Mesa seleccionada'}
              {initialPedidoPendiente ? <div>Los productos se envían al iniciar la preparación.</div> : null}
            </>
          ) : (
            <>
              Agregando una ronda nueva al pedido de <strong>{initialCliente || 'el cliente actual'}</strong>
              {' '}({TIPO_PEDIDO_LABEL[initialTipoPedido] || initialTipoPedido}). Se rellenaron sus datos —
              agrega solo lo que se le olvidó pedir y registra.
            </>
          )}
        </div>
      ) : null}

      <form onSubmit={handleSubmit} style={{ display: 'grid', gap: isCompact ? 14 : 16, marginTop: 18 }}>
        <div style={{
          display: 'grid',
          // Celular: de a dos por fila (Mesa y Tipo, Cliente y Cédula...) para que los datos del cliente
          // ocupen poco alto y no haya que hacer scroll antes de llegar a la carta.
          gridTemplateColumns: isMobile || isTablet ? 'repeat(2, minmax(0, 1fr))' : 'repeat(3, minmax(0, 1fr))',
          gap: isMobile ? 10 : 12,
        }}>
          {/* Mesa/Cliente: sin `required` a propósito — handleSubmit ya valida ambos con un
              mensaje propio (showError/Toast). El `required` nativo del navegador intercepta
              el submit ANTES de que ese handler llegue a correr, así que el aviso propio nunca
              se ve y solo queda un tooltip nativo fácil de pasar por alto. */}
          {!isSalonRound && (orderHeader.tipoPedido === 'local' ? (
            <label style={fieldWrapStyle}>
              <span style={labelStyle}>Mesa</span>
              <select
                value={orderHeader.mesaId}
                onChange={(event) => setOrderHeader((current) => ({ ...current, mesaId: event.target.value }))}
                style={inputStyle(isCompact)}
              >
                <option value="">Seleccionar mesa</option>
                {mesas.map((mesa) => {
                  const ocupada = mesasOcupadasPorId[mesa.id];
                  return (
                    <option key={mesa.id} value={mesa.id} disabled={Boolean(ocupada)}>
                      {ocupada
                        ? `Mesa ${mesa.numero} — Ocupada (${ocupada.mesero})`
                        : `Mesa ${mesa.numero} - ${mesa.estado}`}
                    </option>
                  );
                })}
              </select>
            </label>
          ) : (
            <div style={fieldWrapStyle}>
              <span style={labelStyle}>Mesa</span>
              <div style={noAplicaMesaStyle(isCompact)} title="La mesa no aplica para este tipo de pedido">
                {isMobile ? 'No aplica' : 'No aplica para este tipo de pedido'}
              </div>
            </div>
          ))}

          {!isSalonRound && <>
          <label style={fieldWrapStyle}>
            <span style={labelStyle}>Tipo</span>
            <select
              value={orderHeader.tipoPedido}
              onChange={(event) => {
                const tipoPedido = event.target.value;
                // Sin mesa a propósito: un pedido para llevar/delivery no ocupa
                // ninguna mesa, y arrastrar una mesa elegida antes de cambiar de
                // tipo dejaría esa mesa marcada como ocupada sin necesidad.
                setOrderHeader((current) => ({ ...current, tipoPedido, mesaId: tipoPedido === 'local' ? current.mesaId : '' }));
              }}
              style={inputStyle(isCompact)}
            >
              <option value="local">Local</option>
              <option value="llevar">Para llevar</option>
              <option value="delivery">Delivery</option>
            </select>
          </label>

          <label style={fieldWrapStyle}>
            <span style={labelStyle}>Cliente *</span>
            <input
              type="text"
              placeholder="Nombre del cliente"
              value={orderHeader.cliente}
              onChange={(event) => setOrderHeader((current) => ({ ...current, cliente: event.target.value }))}
              style={inputStyle(isCompact)}
            />
          </label>

          <label style={fieldWrapStyle}>
            <span style={labelStyle}>Cédula</span>
            <input
              type="text"
              placeholder="V-12345678"
              value={orderHeader.clienteCedula}
              onChange={(event) => setOrderHeader((current) => ({ ...current, clienteCedula: event.target.value }))}
              style={inputStyle(isCompact)}
            />
          </label>

          {/* En celular, sin delivery, el teléfono queda solo en su fila: ocupa todo el ancho en vez de dejar un hueco. */}
          <label style={{ ...fieldWrapStyle, ...(isMobile && !cobraDelivery ? { gridColumn: '1 / -1' } : {}) }}>
            <span style={labelStyle}>Teléfono</span>
            <input
              type="text"
              placeholder="0412-1234567"
              value={orderHeader.clienteTelefono}
              onChange={(event) => setOrderHeader((current) => ({ ...current, clienteTelefono: event.target.value }))}
              style={inputStyle(isCompact)}
            />
          </label>
          </>}

          {cobraDelivery ? (
            <>
              <label style={fieldWrapStyle}>
                <span style={labelStyle}>Zona de delivery</span>
                <select
                  value={zonaDeliveryId}
                  onChange={(event) => handleZonaDelivery(event.target.value)}
                  style={inputStyle(isCompact)}
                >
                  <option value="">Sin cargo de delivery</option>
                  {zonasDelivery.map((zona) => (
                    <option key={zona.id} value={zona.id}>
                      {zona.nombre} — ${Number(zona.tarifa).toFixed(2)}
                    </option>
                  ))}
                  {puedeCambiarMontoDelivery ? <option value="otro">Otro monto</option> : null}
                </select>
                {zonasDelivery.length === 0 ? (
                  <span style={{ color: 'var(--vg-f-c8bbbb)', fontSize: 12 }}>
                    No hay zonas activas: configúralas en Administración → Zonas de delivery.
                  </span>
                ) : null}
              </label>
              <label style={fieldWrapStyle}>
                <span style={labelStyle}>Cargo de delivery ($)</span>
                <input
                  type="number"
                  min="0"
                  step="0.01"
                  placeholder="0.00"
                  value={cargoDelivery}
                  onChange={(event) => setCargoDelivery(event.target.value)}
                  readOnly={!puedeCambiarMontoDelivery || zonaDeliveryId === ''}
                  style={inputStyle(isCompact)}
                />
                {puedeCambiarMontoDelivery && zonaDeliveryElegida && Number(cargoDelivery) !== Number(zonaDeliveryElegida.tarifa) ? (
                  <span style={{ color: 'var(--vg-f-ffcf7d)', fontSize: 12 }}>
                    Monto distinto a la tarifa de la zona (${Number(zonaDeliveryElegida.tarifa).toFixed(2)}).
                  </span>
                ) : null}
              </label>
            </>
          ) : null}
        </div>

        <div style={workspaceStyle(isCompact)}>
          <div style={menuColumnStyle} ref={menuTopRef}>
            <style>{`
              .vg-carta-card { transition: transform 160ms ease, border-color 160ms ease, box-shadow 160ms ease; }
              .vg-carta-card:hover { transform: translateY(-2px); border-color: var(--vg-f-ff6a6a-a600) !important; }
              .vg-carta-card:focus-visible { outline: 2px solid var(--vg-f-ff7d7d); outline-offset: 2px; }
              @media (prefers-reduced-motion: reduce) {
                .vg-carta-card { transition: none; }
                .vg-carta-card:hover { transform: none; }
              }
            `}</style>
            <div style={catalogBarStyle}>
              {!enCarta ? (
                <div style={categoryHeaderStyle}>
                  <button type="button" onClick={volverALaCarta} style={backToCartaStyle(isCompact)}>
                    <span aria-hidden="true">←</span> Carta
                  </button>
                  <div style={{ minWidth: 0 }}>
                    <div style={categoryTitleStyle}>{catalogType || 'Resultados de la búsqueda'}</div>
                    <div style={categorySubtitleStyle}>
                      {visibleProducts.length} {visibleProducts.length === 1 ? 'producto' : 'productos'}
                      {catalogType && searchText ? ` con «${searchTerm.trim()}»` : ''}
                    </div>
                  </div>
                </div>
              ) : null}
              <input
                type="text"
                value={searchTerm}
                onChange={(event) => setSearchTerm(event.target.value)}
                placeholder={catalogType ? `Buscar en ${catalogType}...` : 'Buscar plato o bebida...'}
                style={searchInputStyle(isCompact)}
              />
            </div>

            {enCarta ? (
              <div style={cartaGridStyle(isCompact, isMobile)}>
                {loadingData ? (
                  <div style={emptyGridStateStyle}>Cargando la carta...</div>
                ) : categoryCards.length === 0 ? (
                  <div style={emptyGridStateStyle}>Todavía no hay productos en la carta.</div>
                ) : (
                  categoryCards.map((card) => {
                    const enPedido = cartPorCategoria[card.nombre] || 0;
                    return (
                      <button
                        key={card.nombre}
                        type="button"
                        className="vg-carta-card"
                        onClick={() => abrirCategoria(card.nombre)}
                        style={cartaCardStyle(card.portada, isCompact, isMobile)}
                        aria-label={`${card.nombre}, ${card.count} ${card.count === 1 ? 'producto' : 'productos'}${enPedido ? `, ${enPedido} en el pedido` : ''}`}
                      >
                        {!card.portada ? <span style={cartaInicialStyle(isMobile)} aria-hidden="true">{card.nombre.charAt(0).toUpperCase()}</span> : null}
                        <span style={cartaOverlayStyle} aria-hidden="true" />
                        {enPedido > 0 ? (
                          <span style={cartaEnPedidoStyle(isMobile)} title={`${enPedido} en el pedido`}>
                            {isMobile ? enPedido : `${enPedido} en el pedido`}
                          </span>
                        ) : null}
                        <span style={cartaTextoStyle(isMobile)}>
                          <span style={cartaNombreStyle(isMobile)}>{card.nombre}</span>
                          <span style={cartaConteoStyle(isMobile)}>{card.count} {card.count === 1 ? 'producto' : 'productos'}</span>
                        </span>
                      </button>
                    );
                  })
                )}
              </div>
            ) : (
            <>
            <div style={productGridStyle}>
              {loadingData ? (
                <div style={emptyGridStateStyle}>Cargando platos...</div>
              ) : visibleProducts.length === 0 ? (
                <div style={emptyGridStateStyle}>
                  {searchText ? 'Ningún producto coincide con la búsqueda.' : 'No hay productos en esta categoría.'}
                </div>
              ) : (
                productosMostrados.map((product) => {
                  const promotion = promotionsByProductId[product.id];
                  const quantityInCart = getCartQuantity(product.id);

                  return (
                    <div key={product.id} style={productCardStyle(Boolean(promotion))}>
                      {quantityInCart > 0 ? <span style={cardQuantityBadgeStyle}>{quantityInCart}</span> : null}
                      <button
                        type="button"
                        onClick={() => setDetailProduct(product)}
                        style={productImageButtonStyle}
                        aria-label={`Ver descripción de ${product.nombre}`}
                      >
                        <div style={productImageWrapStyle}>
                          {product.imagen_url ? (
                            <img src={product.imagen_url} alt={product.nombre} style={productImageStyle} loading="lazy" />
                          ) : (
                            <div style={productImagePlaceholderStyle}>{product.nombre.charAt(0).toUpperCase()}</div>
                          )}
                          {promotion ? <span style={cardPromoBadgeStyle}>-{promotion.porcentaje_descuento}%</span> : null}
                        </div>
                      </button>
                      <button
                        type="button"
                        onClick={() => handleAgregarProducto(product)}
                        style={productBodyButtonStyle}
                        aria-label={`Agregar ${product.nombre} al pedido`}
                      >
                        <div style={productCardBodyStyle}>
                          <div style={productCardNameStyle}>{product.nombre}</div>
                          {product.descripcion ? (
                            <div style={productCardDescStyle}>{product.descripcion}</div>
                          ) : null}
                          <div style={productCardFooterStyle}>
                            {promotion ? (
                              <span style={productCardPriceGroupStyle}>
                                <span style={priceStrikeStyle}>${Number(product.precio_venta).toFixed(2)}</span>
                                <span style={pricePromoStyle}>${Number(promotion.precio_descuento).toFixed(2)}{product.venta_por_peso ? '/kg' : ''}</span>
                                <BsAmount amountUsd={promotion.precio_descuento} tasa={tasaCambio} style={{ marginLeft: 0 }} />
                              </span>
                            ) : (
                              <span style={productCardPriceGroupStyle}>
                                <span style={priceStyle}>${Number(product.precio_venta).toFixed(2)}{product.venta_por_peso ? '/kg' : ''}</span>
                                <BsAmount amountUsd={product.precio_venta} tasa={tasaCambio} style={{ marginLeft: 0 }} />
                              </span>
                            )}
                            <span style={addIconStyle} aria-hidden="true">+</span>
                          </div>
                        </div>
                      </button>
                    </div>
                  );
                })
              )}
            </div>
            {productosRestantes > 0 ? (
              <button
                type="button"
                onClick={() => setVisibleCount((actual) => actual + PRODUCTOS_POR_PAGINA)}
                style={verMasButtonStyle(isCompact)}
              >
                Ver más ({productosRestantes} {productosRestantes === 1 ? 'producto' : 'productos'} más)
              </button>
            ) : null}
            </>
            )}
          </div>

          <aside id="cart-panel" style={cartPanelStyle(isCompact)}>
            <div style={cartHeaderStyle}>
              <div style={cartTitleStyle}>Pedido actual</div>
              <span style={cartCountBadgeStyle}>{cartCount} {cartCount === 1 ? 'plato' : 'platos'}</span>
            </div>

            <div style={armarPlatoBarStyle}>
              {!armarPlatoActivo ? (
                <button type="button" onClick={handleStartArmarPlato} style={armarPlatoButtonStyle}>
                  <span aria-hidden="true">🍽</span> Armar plato
                </button>
              ) : (
                <>
                  <span style={armarPlatoLabelStyle}>
                    Armando Plato {grupoDisplayMap.get(grupoActual) || grupoDisplayMap.size + 1}
                  </span>
                  <button type="button" onClick={handleNuevoPlato} style={nuevoPlatoButtonStyle}>+ Nuevo plato</button>
                  <button type="button" onClick={handleTerminarArmado} style={terminarArmadoButtonStyle}>Terminar</button>
                </>
              )}
            </div>

            <div style={cartListStyle(isCompact)}>
              {cartItems.length === 0 ? (
                <div style={cartEmptyStyle}>Toca un plato del menú para agregarlo aquí.</div>
              ) : (
                <>
                  {groupedCartItems.platos.map(({ grupoId, displayNumber, items }) => {
                    const isActivePlato = armarPlatoActivo && grupoId === grupoActual;
                    return (
                      <div key={`plato-${grupoId}`} style={platoGroupStyle(isActivePlato)}>
                        <div style={platoGroupHeaderStyle}>
                          <span style={platoGroupTitleRowStyle}>
                            <span>Plato {displayNumber}</span>
                            <span style={platoStatusBadgeStyle(isActivePlato)}>
                              {isActivePlato ? '● Armando' : '✓ Armado'}
                            </span>
                          </span>
                          <span style={platoGroupSubtotalStyle}>
                            ${items.reduce((sum, item) => sum + computeItemTotal(item, products, promotionsByProductId), 0).toFixed(2)}
                          </span>
                        </div>
                        <div style={platoGroupItemsStyle}>
                          {items.map((item) => renderCartLine(item))}
                        </div>
                      </div>
                    );
                  })}
                  {groupedCartItems.ungrouped.length > 0 ? (
                    <div style={ungroupedGroupStyle}>
                      <div style={ungroupedHeaderStyle}>Otros ítems (sin plato armado)</div>
                      <div style={platoGroupItemsStyle}>
                        {groupedCartItems.ungrouped.map((item) => renderCartLine(item))}
                      </div>
                    </div>
                  ) : null}
                </>
              )}
            </div>

            {serviciosCatalogo.length > 0 ? (
              <div style={serviciosBoxStyle}>
                <span style={labelStyle}>Servicios adicionales</span>
                <select
                  value=""
                  onChange={(event) => { if (event.target.value) agregarServicio(Number(event.target.value)); }}
                  style={inputStyle(isCompact)}
                >
                  <option value="">Agregar un servicio...</option>
                  {serviciosCatalogo.map((servicio) => (
                    <option key={servicio.id} value={servicio.id}>{servicio.nombre} — ${Number(servicio.precio).toFixed(2)}</option>
                  ))}
                </select>
                {serviciosElegidos.map((elegido) => {
                  const servicio = serviciosCatalogo.find((item) => item.id === elegido.servicioId);
                  if (!servicio) return null;
                  return (
                    <div key={elegido.servicioId} style={servicioFilaStyle}>
                      <span style={{ flex: 1 }}>{servicio.nombre}</span>
                      <span style={servicioControlesStyle}>
                        <button type="button" onClick={() => cambiarCantidadServicio(elegido.servicioId, -1)} style={servicioBotonStyle} aria-label="Quitar uno">−</button>
                        <span style={{ minWidth: 18, textAlign: 'center' }}>{elegido.cantidad}</span>
                        <button type="button" onClick={() => cambiarCantidadServicio(elegido.servicioId, 1)} style={servicioBotonStyle} aria-label="Agregar uno">+</button>
                      </span>
                      <span style={{ minWidth: 58, textAlign: 'right', fontWeight: 700 }}>${(Number(servicio.precio) * elegido.cantidad).toFixed(2)}</span>
                    </div>
                  );
                })}
              </div>
            ) : null}

            <label style={fieldWrapStyle}>
              <span style={labelStyle}>Notas generales</span>
              <textarea
                rows={2}
                placeholder="Sin cebolla, poco picante, retirar ingredientes, etc."
                value={orderHeader.notas}
                onChange={(event) => setOrderHeader((current) => ({ ...current, notas: event.target.value }))}
                style={{ ...inputStyle(isCompact), resize: 'vertical', minHeight: 56 }}
              />
            </label>

            {serviciosTotal > 0 ? (
              <div style={deliveryLineStyle}>
                <span>Servicios adicionales</span>
                <span>${serviciosTotal.toFixed(2)}</span>
              </div>
            ) : null}
            {deliveryFee > 0 ? (
              <div style={deliveryLineStyle}>
                <span>{deliveryLabel}</span>
                <span>${deliveryFee.toFixed(2)}</span>
              </div>
            ) : null}
            <div style={cartTotalRowStyle}>
              <span>Total estimado</span>
              <span style={cartTotalValueStyle}>
                ${totalEstimado.toFixed(2)}
                <BsAmount amountUsd={totalEstimado} tasa={tasaCambio} />
              </span>
            </div>

            <button type="submit" style={primaryButtonStyle(isCompact)} disabled={isSubmitting || cartItems.length === 0}>
              {isSubmitting ? 'Guardando...' : submitLabel}
            </button>
          </aside>
        </div>
      </form>

      {isCompact && cartItems.length > 0 ? (
        <div style={{ ...mobileCartBarStyle, bottom: 12 + keyboardOffset }}>
          <button
            type="button"
            onClick={() => setCartModalOpen(true)}
            style={cartIconButtonStyle}
            aria-label={`Ver detalle del pedido (${cartCount} ${cartCount === 1 ? 'plato' : 'platos'})`}
          >
            <span aria-hidden="true" style={cartIconGlyphStyle}>🛒</span>
            <span style={cartIconBadgeStyle}>{cartCount}</span>
          </button>
          <div style={{ color: 'var(--vg-text-strong)', fontWeight: 700, flex: 1, minWidth: 0 }}>
            ${totalEstimado.toFixed(2)}
            <BsAmount amountUsd={totalEstimado} tasa={tasaCambio} style={{ color: 'var(--vg-f-e0e0e0)' }} />
          </div>
          <button type="button" onClick={handleSubmit} style={mobileCartButtonStyle} disabled={isSubmitting}>
            {isSubmitting ? 'Guardando...' : submitLabel}
          </button>
        </div>
      ) : null}

      {cartModalOpen ? (
        <CartSummaryModal
          cartCount={cartCount}
          subtotal={totalEstimado}
          deliveryFee={deliveryFee}
          deliveryLabel={deliveryLabel}
          serviciosTotal={serviciosTotal}
          tasaCambio={tasaCambio}
          groupedCartItems={groupedCartItems}
          renderCartLine={renderCartLine}
          onClose={() => setCartModalOpen(false)}
          onSubmit={(event) => {
            setCartModalOpen(false);
            handleSubmit(event);
          }}
          isSubmitting={isSubmitting}
        />
      ) : null}

      {detailProduct ? (
        <ProductDetailModal
          product={detailProduct}
          promotion={promotionsByProductId[detailProduct.id]}
          tasaCambio={tasaCambio}
          onClose={() => setDetailProduct(null)}
          onAdd={() => {
            const product = detailProduct;
            setDetailProduct(null);
            handleAgregarProducto(product);
          }}
        />
      ) : null}

      {pesoPickerFor ? (
        <PesoPickerModal
          product={pesoPickerFor}
          tasaCambio={tasaCambio}
          onClose={() => setPesoPickerFor(null)}
          onConfirm={(gramos) => {
            const product = pesoPickerFor;
            setPesoPickerFor(null);
            if (productoTieneOpciones(product)) {
              setPendingPeso(gramos);
              setOpcionesPickerFor(product);
              return;
            }
            addToCart(product, { pesoGramos: gramos });
          }}
        />
      ) : null}

      {opcionesPickerFor ? (
        <OpcionesProductoModal
          product={opcionesPickerFor}
          products={products}
          pesoGramos={pendingPeso}
          onClose={() => {
            setOpcionesPickerFor(null);
            setPendingPeso(null);
          }}
          onConfirm={(opcionesElegidas) => {
            const product = opcionesPickerFor;
            setOpcionesPickerFor(null);
            addToCart(product, { pesoGramos: pendingPeso, opcionesElegidas });
            setPendingPeso(null);
          }}
        />
      ) : null}

      <UnsavedChangesModal open={isConfirmOpen} onConfirm={confirmLeave} onCancel={cancelLeave} />
    </section>
  );
}

function CartSummaryModal({
  cartCount, subtotal, deliveryFee = 0, deliveryLabel = 'Delivery', serviciosTotal = 0, tasaCambio, groupedCartItems, renderCartLine,
  onClose, onSubmit, isSubmitting,
}) {
  // Mismo patron que los demas modales de esta pantalla (ver ProductDetailModal
  // mas abajo): mientras este componente esta montado, ya cuenta como "abierto"
  // para el back fisico de Android.
  useMobileBackHandler(true, onClose);

  return (
    <div style={modalBackdropStyle} onClick={onClose}>
      <div style={cartModalCardStyle} onClick={(event) => event.stopPropagation()}>
        <div style={cartModalHeaderStyle}>
          <div style={cartTitleStyle}>Pedido actual</div>
          <span style={cartCountBadgeStyle}>{cartCount} {cartCount === 1 ? 'plato' : 'platos'}</span>
          <button type="button" onClick={onClose} style={modalCloseButtonStyle} aria-label="Cerrar">
            ×
          </button>
        </div>

        <div style={cartModalListStyle}>
          {groupedCartItems.platos.length === 0 && groupedCartItems.ungrouped.length === 0 ? (
            <div style={cartEmptyStyle}>Todavía no has agregado nada a este pedido.</div>
          ) : (
            <>
              {groupedCartItems.platos.map(({ grupoId, displayNumber, items }) => (
                <div key={`modal-plato-${grupoId}`} style={platoGroupStyle(false)}>
                  <div style={platoGroupHeaderStyle}>
                    <span style={platoGroupTitleRowStyle}>
                      <span>Plato {displayNumber}</span>
                    </span>
                  </div>
                  <div style={platoGroupItemsStyle}>
                    {items.map((item) => renderCartLine(item))}
                  </div>
                </div>
              ))}
              {groupedCartItems.ungrouped.length > 0 ? (
                <div style={ungroupedGroupStyle}>
                  {groupedCartItems.platos.length > 0 ? <div style={ungroupedHeaderStyle}>Otros ítems (sin plato armado)</div> : null}
                  <div style={platoGroupItemsStyle}>
                    {groupedCartItems.ungrouped.map((item) => renderCartLine(item))}
                  </div>
                </div>
              ) : null}
            </>
          )}
        </div>

        {serviciosTotal > 0 ? (
          <div style={deliveryLineStyle}>
            <span>Servicios adicionales</span>
            <span>${serviciosTotal.toFixed(2)}</span>
          </div>
        ) : null}
        {deliveryFee > 0 ? (
          <div style={deliveryLineStyle}>
            <span>{deliveryLabel}</span>
            <span>${deliveryFee.toFixed(2)}</span>
          </div>
        ) : null}
        <div style={cartTotalRowStyle}>
          <span>Total estimado</span>
          <span style={cartTotalValueStyle}>
            ${subtotal.toFixed(2)}
            <BsAmount amountUsd={subtotal} tasa={tasaCambio} />
          </span>
        </div>

        <button type="button" onClick={onSubmit} style={primaryButtonStyle(true)} disabled={isSubmitting || cartCount === 0}>
          {isSubmitting ? 'Guardando...' : submitLabel}
        </button>
      </div>
    </div>
  );
}

function ProductDetailModal({ product, promotion, tasaCambio, onClose, onAdd }) {
  // Solo se monta mientras hay un producto seleccionado (ver `detailProduct ? <ProductDetailModal.../> : null`
  // más arriba) — su sola existencia en el árbol YA significa "abierto".
  useMobileBackHandler(true, onClose);

  return (
    <div style={modalBackdropStyle} onClick={onClose}>
      <div style={modalCardStyle} onClick={(event) => event.stopPropagation()}>
        <button type="button" onClick={onClose} style={modalCloseButtonStyle} aria-label="Cerrar">
          ×
        </button>
        <div style={modalImageWrapStyle}>
          {product.imagen_url ? (
            <img src={product.imagen_url} alt={product.nombre} style={productImageStyle} />
          ) : (
            <div style={productImagePlaceholderStyle}>{product.nombre.charAt(0).toUpperCase()}</div>
          )}
          {promotion ? <span style={cardPromoBadgeStyle}>-{promotion.porcentaje_descuento}%</span> : null}
        </div>
        <div style={modalBodyStyle}>
          <div style={modalTitleStyle}>{product.nombre}</div>
          {product.categoria_nombre ? <div style={modalCategoryStyle}>{product.categoria_nombre}</div> : null}

          {product.descripcion ? (
            <p style={modalDescStyle}>{product.descripcion}</p>
          ) : (
            <p style={modalDescEmptyStyle}>Este producto no tiene una descripción registrada.</p>
          )}

          {Array.isArray(product.composicion) && product.composicion.length > 0 ? (
            <div>
              <div style={modalSectionLabelStyle}>Lleva</div>
              <div style={modalCompositionListStyle}>
                {product.composicion.map((nombre, index) => (
                  <span key={`${nombre}-${index}`} style={compositionChipStyle}>{nombre}</span>
                ))}
              </div>
            </div>
          ) : null}

          {product.tiempo_preparacion_min ? (
            <div style={modalPrepTimeStyle}>Tiempo estimado de preparación: {product.tiempo_preparacion_min} min</div>
          ) : null}

          <div style={modalFooterStyle}>
            {promotion ? (
              <span style={productCardPriceGroupStyle}>
                <span style={priceStrikeStyle}>${Number(product.precio_venta).toFixed(2)}</span>
                <span style={{ ...pricePromoStyle, fontSize: 20 }}>${Number(promotion.precio_descuento).toFixed(2)}</span>
                <BsAmount amountUsd={promotion.precio_descuento} tasa={tasaCambio} style={{ fontSize: 12, marginLeft: 0 }} />
              </span>
            ) : (
              <span style={productCardPriceGroupStyle}>
                <span style={{ ...priceStyle, fontSize: 20 }}>${Number(product.precio_venta).toFixed(2)}</span>
                <BsAmount amountUsd={product.precio_venta} tasa={tasaCambio} style={{ fontSize: 12, marginLeft: 0 }} />
              </span>
            )}
            <button type="button" onClick={onAdd} style={modalAddButtonStyle}>
              Agregar al pedido
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

function PesoPickerModal({ product, tasaCambio, onClose, onConfirm }) {
  // Mismo criterio que ProductDetailModal: solo se monta mientras hay un
  // producto seleccionado por peso, así que montado == abierto.
  useMobileBackHandler(true, onClose);
  const [gramos, setGramos] = useState(250);
  const precioPorKg = Number(product.precio_venta) || 0;
  const precioEstimado = precioPorKg * (gramos / 1000);

  return (
    <div style={modalBackdropStyle} onClick={onClose}>
      <div style={modalCardStyle} onClick={(event) => event.stopPropagation()}>
        <button type="button" onClick={onClose} style={modalCloseButtonStyle} aria-label="Cerrar">
          ×
        </button>
        <div style={modalBodyStyle}>
          <div style={modalTitleStyle}>{product.nombre}</div>
          <div style={modalCategoryStyle}>Precio por kilogramo: ${precioPorKg.toFixed(2)}</div>

          <label style={fieldWrapStyle}>
            <span style={labelStyle}>Gramos a pedir</span>
            <div style={pesoStepperRowStyle}>
              <button type="button" onClick={() => setGramos((current) => Math.max(10, current - 50))} style={qtyButtonStyle}>−</button>
              <input
                type="number"
                min="10"
                step="10"
                value={gramos}
                onChange={(event) => setGramos(Math.max(0, Number(event.target.value) || 0))}
                style={pesoInputStyle}
              />
              <button type="button" onClick={() => setGramos((current) => current + 50)} style={qtyButtonStyle}>+</button>
            </div>
          </label>

          <div style={modalFooterStyle}>
            <span style={productCardPriceGroupStyle}>
              <span style={{ ...priceStyle, fontSize: 20 }}>${precioEstimado.toFixed(2)}</span>
              <BsAmount amountUsd={precioEstimado} tasa={tasaCambio} style={{ fontSize: 12, marginLeft: 0 }} />
            </span>
            <button type="button" onClick={() => onConfirm(gramos)} disabled={!gramos || gramos <= 0} style={modalAddButtonStyle}>
              Agregar al pedido
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

function calcularRaciones(pesoGramos, gramosBaseRacion) {
  if (!gramosBaseRacion || !pesoGramos) {
    return null;
  }
  const raciones = Math.round(Number(pesoGramos) / Number(gramosBaseRacion));
  return Math.max(1, raciones);
}

function OpcionesProductoModal({ product, products, pesoGramos, onClose, onConfirm }) {
  const grupos = Array.isArray(product.grupos_opciones) ? product.grupos_opciones : [];
  const [seleccion, setSeleccion] = useState({});
  const [error, setError] = useState('');
  const [gruposSinElegir, setGruposSinElegir] = useState(null);

  // Pool de un grupo dinámico: los productos disponibles de su categoría en este
  // momento (excluyendo el propio plato), no una lista curada de antemano — ver
  // VGGrupoOpcionProducto.categoria_opciones.
  const poolPorGrupo = useMemo(() => {
    const pools = {};
    grupos.forEach((grupo) => {
      if (grupo.categoria_opciones_id) {
        pools[grupo.id] = (products || []).filter((item) => (
          String(item.categoria_id) === String(grupo.categoria_opciones_id) && item.id !== product.id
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
        const max = grupo.maximo_selecciones;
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

  const buildOpcionesElegidas = () => {
    const opcionesElegidas = [];
    grupos.forEach((grupo) => {
      const elegidas = seleccion[grupo.id] || [];
      if (grupo.categoria_opciones_id) {
        const pool = poolPorGrupo[grupo.id] || [];
        elegidas.forEach((productoId) => {
          const productoInfo = pool.find((item) => String(item.id) === String(productoId));
          opcionesElegidas.push({
            grupoId: grupo.id,
            productoId,
            nombre: productoInfo ? productoInfo.nombre : '',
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
      if (grupo.categoria_opciones_id) {
        continue;
      }
      const elegidas = seleccion[grupo.id] || [];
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
            const max = grupo.maximo_selecciones;
            const alcanzoMax = esDinamico && max && elegidas.length >= max;
            const raciones = calcularRaciones(pesoGramos, grupo.gramos_base_racion);
            return (
              <label key={grupo.id} style={fieldWrapStyle}>
                <span style={labelStyle}>
                  {grupo.nombre}
                  {esDinamico
                    ? ` (opcional${max ? ` — hasta ${max}` : ''}, elegidas ${elegidas.length}${max ? `/${max}` : ''})`
                    : (grupo.obligatorio ? ' *' : ' (opcional)') + (grupo.seleccion_multiple ? ' — puedes elegir varias' : '')}
                </span>
                {raciones !== null ? (
                  <div style={{ color: 'var(--vg-f-ffcf7d)', fontSize: 12, fontWeight: 700 }}>
                    Con {pesoGramos}g corresponden {raciones} {raciones === 1 ? 'ración' : 'raciones'} de cada opción elegida.
                  </div>
                ) : null}
                {esDinamico && pool.length === 0 ? (
                  <div style={{ color: 'var(--vg-f-c8bbbb)', fontSize: 13 }}>No hay opciones disponibles en este momento.</div>
                ) : null}
                <div style={{ display: 'grid', gap: 8 }}>
                  {(esDinamico ? pool : grupo.opciones).map((opcion) => {
                    const optionId = esDinamico ? opcion.id : opcion.preparacion_id;
                    const isSelected = elegidas.includes(optionId);
                    const disabled = esDinamico && alcanzoMax && !isSelected;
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
              </label>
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

function getUnitPrice(product, promotionsByProductId = {}) {
  const promotion = promotionsByProductId[product.id];
  return promotion ? Number(promotion.precio_descuento) : Number(product.precio_venta);
}

function computeItemTotal(item, productsList, promotionsByProductId = {}) {
  const product = productsList.find((entry) => String(entry.id) === String(item.productId));
  if (!product) {
    return 0;
  }
  const addonsTotal = (item.adicionales || []).reduce((sum, addon) => sum + Number(addon.precioUnitario || 0) * addon.cantidad, 0);
  const pesoFactor = item.pesoGramos ? Number(item.pesoGramos) / 1000 : 1;
  const opcionesTotal = (item.opciones || []).reduce((sum, opcion) => sum + Number(opcion.precioAdicional || 0), 0) * pesoFactor * item.quantity;
  return getUnitPrice(product, promotionsByProductId) * pesoFactor * item.quantity + addonsTotal + opcionesTotal;
}

function getCookie(name) {
  const all = `; ${document.cookie}`;
  const parts = all.split(`; ${name}=`);
  if (parts.length === 2) {
    return parts.pop().split(';').shift();
  }
  return '';
}

function getQueuedOrders() {
  try {
    const raw = localStorage.getItem('vg_pending_orders');
    const queue = raw ? JSON.parse(raw) : [];
    return Array.isArray(queue) ? queue : [];
  } catch (error) {
    return [];
  }
}

function setQueuedOrders(queue) {
  localStorage.setItem('vg_pending_orders', JSON.stringify(queue));
}

function cryptoRandomId() {
  if (typeof crypto !== 'undefined' && crypto.randomUUID) {
    return crypto.randomUUID();
  }
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

const orderContainerStyle = (isCompact) => ({
  background: 'linear-gradient(180deg, var(--vg-s-120808-a960) 0%, var(--vg-s-080808-a980) 100%)',
  border: '1px solid var(--vg-f-ff5f5f-a180)',
  borderRadius: 24,
  padding: isCompact ? 14 : 20,
  boxShadow: 'inset 0 1px 0 rgba(255,255,255,0.05), 0 14px 30px rgba(0, 0, 0, calc(0.32 * var(--vg-shadow-k)))',
  paddingBottom: isCompact ? 76 : 20,
});

const fieldWrapStyle = {
  display: 'grid',
  gap: 7,
};

const labelStyle = {
  fontSize: 12,
  color: 'var(--vg-f-f1b8b8)',
  textTransform: 'uppercase',
  letterSpacing: '0.08em',
};

const noAplicaMesaStyle = (isCompact) => ({
  borderRadius: 12,
  border: '1px dashed rgba(var(--vg-ink), 0.14)',
  background: 'rgba(var(--vg-ink), 0.02)',
  color: 'var(--vg-f-a89999)',
  padding: isCompact ? '12px 12px' : '10px 12px',
  fontSize: isCompact ? 15 : 13.5,
  minHeight: isCompact ? 46 : 40,
  boxSizing: 'border-box',
  display: 'flex',
  alignItems: 'center',
});

const inputStyle = (isCompact) => ({
  width: '100%',
  borderRadius: 12,
  border: '1px solid rgba(var(--vg-ink), 0.14)',
  background: 'var(--vg-s-0c0c0c-a950)',
  color: 'var(--vg-text-strong)',
  padding: isCompact ? '12px 12px' : '10px 12px',
  fontSize: isCompact ? 16 : 14,
  minHeight: isCompact ? 46 : 40,
  boxSizing: 'border-box',
  outline: 'none',
  colorScheme: 'dark',
  appearance: 'auto',
});

const primaryButtonStyle = (isCompact) => ({
  border: 'none',
  borderRadius: 999,
  padding: isCompact ? '12px 16px' : '10px 16px',
  background: 'linear-gradient(90deg, #bf1f1f 0%, var(--vg-accent-primary) 100%)',
  color: '#fff',
  fontWeight: 700,
  cursor: 'pointer',
  minHeight: 44,
});

const ghostButtonStyle = (isCompact) => ({
  border: '1px solid var(--vg-f-ff7373-a340)',
  borderRadius: 999,
  padding: isCompact ? '11px 16px' : '10px 16px',
  background: 'rgba(var(--vg-ink), 0.03)',
  color: 'var(--vg-text-strong)',
  fontWeight: 600,
  cursor: 'pointer',
  width: isCompact ? '100%' : 'auto',
  minHeight: 44,
});

const promoInlineBadgeStyle = {
  display: 'inline-flex',
  marginLeft: 8,
  padding: '2px 8px',
  borderRadius: 999,
  background: 'linear-gradient(90deg, #bf1f1f 0%, var(--vg-accent-primary) 100%)',
  color: '#fff',
  fontSize: 10,
  fontWeight: 800,
  verticalAlign: 'middle',
};

const catalogTypeChipStyle = (active, isCompact) => ({
  border: active ? '1px solid var(--vg-f-ff6a6a-a600)' : '1px solid rgba(var(--vg-ink), 0.18)',
  borderRadius: 999,
  padding: isCompact ? '9px 14px' : '7px 12px',
  background: active ? 'rgba(191, 31, 31, 0.28)' : 'rgba(var(--vg-ink), 0.03)',
  color: 'var(--vg-text-strong)',
  fontSize: 13,
  fontWeight: 600,
  cursor: 'pointer',
  whiteSpace: 'nowrap',
  minHeight: 40,
  flexShrink: 0,
});

const addRoundBannerStyle = {
  marginTop: 14,
  borderRadius: 12,
  border: '1px solid var(--vg-f-58a6ff-a400)',
  background: 'rgba(30, 64, 110, 0.35)',
  color: 'var(--vg-text-strong)',
  padding: '10px 12px',
  fontSize: 13,
  lineHeight: 1.5,
};

const offlineBannerStyle = (isOnline, hasQueue) => ({
  marginTop: 14,
  borderRadius: 12,
  border: isOnline ? '1px solid var(--vg-f-58d084-a350)' : '1px solid var(--vg-f-dfa25f-a450)',
  background: isOnline ? 'var(--vg-s-164c27-a350)' : 'var(--vg-s-563913-a400)',
  color: 'var(--vg-text-strong)',
  padding: '9px 12px',
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'space-between',
  gap: 12,
  fontSize: 13,
  opacity: hasQueue || !isOnline ? 1 : 0.92,
});

const syncQueueButtonStyle = {
  border: '1px solid rgba(var(--vg-ink), 0.24)',
  borderRadius: 999,
  padding: '7px 12px',
  minHeight: 34,
  color: 'var(--vg-text-strong)',
  background: 'rgba(var(--vg-ink), 0.06)',
  cursor: 'pointer',
};

// --- Workspace: menú (izquierda) + pedido actual (derecha / abajo) ---

const workspaceStyle = (isCompact) => (
  isCompact
    ? { display: 'grid', gap: 14 }
    : { display: 'grid', gridTemplateColumns: '1fr 340px', gap: 16, alignItems: 'start' }
);

const menuColumnStyle = {
  display: 'grid',
  gap: 10,
  minWidth: 0,
};

const catalogBarStyle = {
  position: 'sticky',
  top: 0,
  zIndex: 3,
  display: 'grid',
  gap: 8,
  padding: '8px 0',
  background: 'linear-gradient(180deg, var(--vg-s-100707-a980) 0%, var(--vg-s-100707-a940) 80%, var(--vg-s-100707-a0) 100%)',
};

const searchInputStyle = (isCompact) => ({
  ...inputStyle(isCompact),
  minHeight: isCompact ? 44 : 38,
});

const categoryHeaderStyle = {
  display: 'flex',
  alignItems: 'center',
  gap: 12,
};

const backToCartaStyle = (isCompact) => ({
  display: 'inline-flex',
  alignItems: 'center',
  gap: 6,
  flexShrink: 0,
  border: '1px solid var(--vg-f-ff6a6a-a600)',
  borderRadius: 999,
  padding: isCompact ? '10px 16px' : '8px 14px',
  background: 'rgba(191, 31, 31, 0.22)',
  color: 'var(--vg-text-strong)',
  fontSize: 14,
  fontWeight: 700,
  cursor: 'pointer',
  minHeight: 40,
});

const categoryTitleStyle = {
  color: 'var(--vg-text-strong)',
  fontSize: 20,
  fontWeight: 800,
  lineHeight: 1.2,
  overflow: 'hidden',
  textOverflow: 'ellipsis',
  whiteSpace: 'nowrap',
};

const categorySubtitleStyle = {
  color: 'var(--vg-f-c8bbbb)',
  fontSize: 12.5,
  marginTop: 2,
};

// --- La carta: una tarjeta grande por categoría ---

const cartaGridStyle = (isCompact, isMobile) => ({
  display: 'grid',
  // Celular: 3 tarjetas por fila. Tablet y escritorio: tarjetas chicas que se acomodan solas.
  gridTemplateColumns: isMobile ? 'repeat(3, minmax(0, 1fr))' : 'repeat(auto-fill, minmax(150px, 1fr))',
  gap: isMobile ? 8 : 10,
});

const cartaCardStyle = (portada, isCompact, isMobile) => ({
  position: 'relative',
  display: 'flex',
  alignItems: 'flex-end',
  minHeight: isMobile ? 92 : 104,
  padding: 0,
  overflow: 'hidden',
  textAlign: 'left',
  cursor: 'pointer',
  borderRadius: isMobile ? 14 : 16,
  border: '1px solid rgba(var(--vg-ink), 0.14)',
  background: portada
    ? `center / cover no-repeat url(${JSON.stringify(portada)})`
    : 'linear-gradient(135deg, rgba(191, 31, 31, 0.42) 0%, rgba(40, 12, 12, 0.92) 100%)',
});

const cartaOverlayStyle = {
  position: 'absolute',
  inset: 0,
  background: 'linear-gradient(180deg, rgba(8, 4, 4, 0.05) 25%, rgba(8, 4, 4, 0.9) 100%)',
};

const cartaInicialStyle = (isMobile) => ({
  position: 'absolute',
  top: isMobile ? 2 : 4,
  left: isMobile ? 8 : 12,
  fontSize: isMobile ? 40 : 48,
  fontWeight: 800,
  lineHeight: 1,
  color: 'rgba(255, 255, 255, 0.12)',
});

const cartaTextoStyle = (isMobile) => ({
  position: 'relative',
  display: 'grid',
  gap: 1,
  padding: isMobile ? '6px 8px 8px' : '8px 12px 10px',
  width: '100%',
  boxSizing: 'border-box',
});

const cartaNombreStyle = (isMobile) => ({
  color: '#fff',
  fontSize: isMobile ? 12.5 : 15,
  fontWeight: 800,
  lineHeight: 1.15,
  overflowWrap: 'anywhere',
  textShadow: '0 1px 6px rgba(0, 0, 0, 0.6)',
});

const cartaConteoStyle = (isMobile) => ({
  color: 'rgba(255, 255, 255, 0.78)',
  fontSize: isMobile ? 10.5 : 11.5,
});

const cartaEnPedidoStyle = (isMobile) => (isMobile ? {
  position: 'absolute',
  top: 5,
  right: 5,
  zIndex: 1,
  minWidth: 20,
  height: 20,
  padding: '0 5px',
  boxSizing: 'border-box',
  display: 'grid',
  placeItems: 'center',
  borderRadius: 999,
  background: 'linear-gradient(90deg, #bf1f1f 0%, var(--vg-accent-primary) 100%)',
  color: '#fff',
  fontSize: 11,
  fontWeight: 800,
} : {
  position: 'absolute',
  top: 8,
  right: 8,
  zIndex: 1,
  padding: '2px 8px',
  borderRadius: 999,
  background: 'linear-gradient(90deg, #bf1f1f 0%, var(--vg-accent-primary) 100%)',
  color: '#fff',
  fontSize: 10.5,
  fontWeight: 800,
});

const verMasButtonStyle = (isCompact) => ({
  justifySelf: 'center',
  border: '1px solid rgba(var(--vg-ink), 0.2)',
  borderRadius: 999,
  padding: isCompact ? '12px 22px' : '10px 20px',
  background: 'rgba(var(--vg-ink), 0.05)',
  color: 'var(--vg-text-strong)',
  fontSize: 14,
  fontWeight: 700,
  cursor: 'pointer',
  minHeight: 44,
});

const categoryScrollStyle = {
  display: 'flex',
  alignItems: 'center',
  gap: 8,
  overflowX: 'auto',
  paddingBottom: 2,
  scrollbarWidth: 'thin',
};

// --- Grid de platos ---

const productGridStyle = {
  display: 'grid',
  gridTemplateColumns: 'repeat(auto-fill, minmax(136px, 1fr))',
  gap: 10,
};

const emptyGridStateStyle = {
  gridColumn: '1 / -1',
  minHeight: 100,
  display: 'grid',
  placeItems: 'center',
  borderRadius: 16,
  border: '1px dashed rgba(var(--vg-ink), 0.14)',
  color: 'var(--vg-f-c8bbbb)',
  fontSize: 13,
};

const productCardStyle = (hasPromotion) => ({
  position: 'relative',
  display: 'grid',
  textAlign: 'left',
  padding: 0,
  overflow: 'hidden',
  borderRadius: 16,
  border: hasPromotion ? '1px solid var(--vg-f-78dca0-a500)' : '1px solid rgba(var(--vg-ink), 0.12)',
  background: hasPromotion ? 'rgba(70, 200, 120, 0.06)' : 'rgba(var(--vg-ink), 0.03)',
});

const resetButtonStyle = {
  display: 'block',
  width: '100%',
  padding: 0,
  border: 'none',
  background: 'transparent',
  textAlign: 'left',
  cursor: 'pointer',
};

const productImageButtonStyle = {
  ...resetButtonStyle,
};

const productBodyButtonStyle = {
  ...resetButtonStyle,
};

const cardQuantityBadgeStyle = {
  position: 'absolute',
  top: 6,
  right: 6,
  zIndex: 2,
  minWidth: 20,
  height: 20,
  padding: '0 6px',
  borderRadius: 999,
  background: 'linear-gradient(90deg, #bf1f1f 0%, var(--vg-accent-primary) 100%)',
  color: '#fff',
  fontSize: 12,
  fontWeight: 800,
  display: 'grid',
  placeItems: 'center',
  boxShadow: '0 2px 8px rgba(0, 0, 0, calc(0.4 * var(--vg-shadow-k)))',
};

const productImageWrapStyle = {
  position: 'relative',
  width: '100%',
  aspectRatio: '4 / 3',
  background: 'rgba(var(--vg-ink), 0.04)',
};

const productImageStyle = {
  width: '100%',
  height: '100%',
  objectFit: 'cover',
  display: 'block',
};

const productImagePlaceholderStyle = {
  width: '100%',
  height: '100%',
  display: 'grid',
  placeItems: 'center',
  fontSize: 26,
  fontWeight: 800,
  color: '#7a5f5f',
  background: 'linear-gradient(135deg, rgba(var(--vg-ink), 0.05) 0%, rgba(var(--vg-ink), 0.02) 100%)',
};

const cardPromoBadgeStyle = {
  position: 'absolute',
  bottom: 6,
  left: 6,
  padding: '2px 7px',
  borderRadius: 999,
  background: 'linear-gradient(90deg, #bf1f1f 0%, var(--vg-accent-primary) 100%)',
  color: '#fff',
  fontSize: 10,
  fontWeight: 800,
};

const productCardBodyStyle = {
  display: 'grid',
  gap: 3,
  padding: '8px 9px 10px',
};

const productCardNameStyle = {
  color: 'var(--vg-text-strong)',
  fontWeight: 700,
  fontSize: 12.5,
  lineHeight: 1.25,
  display: '-webkit-box',
  WebkitLineClamp: 2,
  WebkitBoxOrient: 'vertical',
  overflow: 'hidden',
};

const productCardDescStyle = {
  color: 'var(--vg-f-c2adad)',
  fontSize: 10.5,
  lineHeight: 1.3,
  display: '-webkit-box',
  WebkitLineClamp: 2,
  WebkitBoxOrient: 'vertical',
  overflow: 'hidden',
};

const productCardFooterStyle = {
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'space-between',
  marginTop: 4,
};

const productCardPriceGroupStyle = {
  display: 'flex',
  alignItems: 'baseline',
  gap: 5,
};

const priceStyle = {
  color: 'var(--vg-f-ffd9d9)',
  fontWeight: 700,
  fontSize: 12.5,
};

const priceStrikeStyle = {
  color: 'var(--vg-f-8f7676)',
  textDecoration: 'line-through',
  fontSize: 10.5,
};

const pricePromoStyle = {
  color: 'var(--vg-f-7dffa0)',
  fontWeight: 800,
  fontSize: 12.5,
};

const addIconStyle = {
  width: 20,
  height: 20,
  borderRadius: '50%',
  background: 'rgba(var(--vg-ink), 0.08)',
  border: '1px solid rgba(var(--vg-ink), 0.18)',
  color: 'var(--vg-text-strong)',
  fontWeight: 800,
  fontSize: 14,
  display: 'grid',
  placeItems: 'center',
  lineHeight: 1,
};

// --- Panel de "Pedido actual" (carrito / reporte) ---

const cartPanelStyle = (isCompact) => ({
  display: 'grid',
  gap: 10,
  padding: 14,
  borderRadius: 18,
  border: '1px solid rgba(var(--vg-ink), 0.12)',
  background: 'rgba(var(--vg-ink), 0.03)',
  ...(isCompact ? {} : { position: 'sticky', top: 8, maxHeight: 'calc(100vh - 120px)', overflowY: 'auto' }),
});

const cartHeaderStyle = {
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'space-between',
};

const cartTitleStyle = {
  color: 'var(--vg-text-strong)',
  fontWeight: 700,
  fontSize: 16,
};

const cartCountBadgeStyle = {
  padding: '4px 10px',
  borderRadius: 999,
  background: 'rgba(255, 141, 141, 0.14)',
  border: '1px solid var(--vg-f-ff8d8d-a220)',
  color: 'var(--vg-f-ffc5c5)',
  fontSize: 12,
  fontWeight: 700,
};

const cartListStyle = (isCompact) => ({
  display: 'grid',
  gap: 8,
  maxHeight: isCompact ? 'none' : 320,
  overflowY: isCompact ? 'visible' : 'auto',
});

// --- Armar plato (agrupar varias líneas del carrito en un mismo plato) ---

const armarPlatoBarStyle = {
  display: 'flex',
  alignItems: 'center',
  flexWrap: 'wrap',
  gap: 8,
};

const armarPlatoButtonStyle = {
  display: 'inline-flex',
  alignItems: 'center',
  gap: 6,
  border: '1px dashed var(--vg-f-7dc8ff-a450)',
  borderRadius: 999,
  padding: '8px 14px',
  background: 'rgba(90, 170, 255, 0.08)',
  color: 'var(--vg-f-bfe0ff)',
  fontWeight: 700,
  fontSize: 13,
  cursor: 'pointer',
  minHeight: 38,
};

const armarPlatoLabelStyle = {
  padding: '6px 12px',
  borderRadius: 999,
  background: 'rgba(90, 170, 255, 0.16)',
  border: '1px solid var(--vg-f-7dc8ff-a400)',
  color: 'var(--vg-f-bfe0ff)',
  fontSize: 12.5,
  fontWeight: 700,
};

const nuevoPlatoButtonStyle = {
  border: '1px solid var(--vg-f-7dc8ff-a400)',
  borderRadius: 999,
  padding: '7px 12px',
  background: 'rgba(90, 170, 255, 0.1)',
  color: 'var(--vg-f-bfe0ff)',
  fontWeight: 700,
  fontSize: 12.5,
  cursor: 'pointer',
  minHeight: 34,
};

const terminarArmadoButtonStyle = {
  border: '1px solid rgba(var(--vg-ink), 0.18)',
  borderRadius: 999,
  padding: '7px 12px',
  background: 'rgba(var(--vg-ink), 0.04)',
  color: 'var(--vg-text-strong)',
  fontWeight: 700,
  fontSize: 12.5,
  cursor: 'pointer',
  minHeight: 34,
};

const platoGroupStyle = (isActive) => ({
  display: 'grid',
  gap: 8,
  padding: 8,
  borderRadius: 14,
  border: isActive ? '1px solid var(--vg-f-ffb03b-a600)' : '1px solid var(--vg-f-6edc96-a350)',
  background: isActive ? 'rgba(255, 176, 59, 0.09)' : 'rgba(80, 200, 130, 0.07)',
  boxShadow: isActive ? '0 0 0 2px rgba(255, 176, 59, 0.14)' : 'none',
});

const platoGroupHeaderStyle = {
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'space-between',
  color: 'var(--vg-text-strong)',
  fontWeight: 800,
  fontSize: 12.5,
  textTransform: 'uppercase',
  letterSpacing: '0.06em',
  padding: '0 2px',
};

const platoGroupTitleRowStyle = {
  display: 'inline-flex',
  alignItems: 'center',
  gap: 8,
};

const platoStatusBadgeStyle = (isActive) => ({
  display: 'inline-flex',
  alignItems: 'center',
  gap: 4,
  padding: '2px 8px',
  borderRadius: 999,
  fontSize: 10,
  fontWeight: 800,
  letterSpacing: '0.03em',
  textTransform: 'uppercase',
  background: isActive ? 'rgba(255, 176, 59, 0.2)' : 'rgba(80, 200, 130, 0.2)',
  color: isActive ? 'var(--vg-f-ffcf8a)' : 'var(--vg-f-8ff0b8)',
});

const platoGroupSubtotalStyle = {
  color: 'var(--vg-text-strong)',
  fontWeight: 700,
};

const platoGroupItemsStyle = {
  display: 'grid',
  gap: 8,
};

const ungroupedGroupStyle = {
  display: 'grid',
  gap: 8,
  padding: 8,
  borderRadius: 14,
  border: '1px dashed rgba(var(--vg-ink), 0.18)',
  background: 'rgba(var(--vg-ink), 0.02)',
};

const ungroupedHeaderStyle = {
  color: 'var(--vg-f-c8bbbb)',
  fontWeight: 800,
  fontSize: 12.5,
  textTransform: 'uppercase',
  letterSpacing: '0.06em',
  padding: '0 2px',
};

const pesoUnitPriceHintStyle = {
  color: 'var(--vg-f-9a8686)',
  fontSize: 11,
  marginTop: -4,
};

const pesoStepperRowStyle = {
  display: 'flex',
  alignItems: 'center',
  gap: 10,
};

const pesoInputStyle = {
  width: 90,
  textAlign: 'center',
  borderRadius: 12,
  border: '1px solid rgba(var(--vg-ink), 0.14)',
  background: 'var(--vg-s-0c0c0c-a950)',
  color: 'var(--vg-text-strong)',
  padding: '10px 8px',
  fontSize: 16,
  colorScheme: 'dark',
};

const cartEmptyStyle = {
  padding: '18px 10px',
  textAlign: 'center',
  borderRadius: 12,
  border: '1px dashed rgba(var(--vg-ink), 0.14)',
  color: 'var(--vg-f-c8bbbb)',
  fontSize: 13,
};

const cartLineStyle = {
  display: 'grid',
  gap: 6,
  padding: 10,
  borderRadius: 12,
  border: '1px solid rgba(var(--vg-ink), 0.1)',
  background: 'rgba(0,0,0,0.2)',
};

const cartLineTopStyle = {
  display: 'flex',
  alignItems: 'flex-start',
  justifyContent: 'space-between',
  gap: 8,
};

const cartLineNameStyle = {
  color: 'var(--vg-text-strong)',
  fontWeight: 600,
  fontSize: 13,
};

const cartRemoveButtonStyle = {
  border: 'none',
  background: 'transparent',
  color: 'var(--vg-f-e8a9a9)',
  fontSize: 18,
  lineHeight: 1,
  cursor: 'pointer',
  padding: 0,
  minWidth: 22,
};

const cartLineControlsStyle = {
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'space-between',
  gap: 8,
};

const qtyStepperStyle = {
  display: 'flex',
  alignItems: 'center',
  gap: 8,
  border: '1px solid rgba(var(--vg-ink), 0.14)',
  borderRadius: 999,
  padding: '2px 6px',
};

const qtyButtonStyle = {
  border: 'none',
  background: 'transparent',
  color: 'var(--vg-text-strong)',
  fontSize: 16,
  fontWeight: 700,
  cursor: 'pointer',
  width: 22,
  height: 22,
  lineHeight: 1,
};

const qtyValueStyle = {
  color: 'var(--vg-text-strong)',
  fontWeight: 700,
  fontSize: 13,
  minWidth: 14,
  textAlign: 'center',
};

const cartLineSubtotalStyle = {
  color: 'var(--vg-f-ffd9d9)',
  fontWeight: 700,
  fontSize: 13,
};

const cartNotesInputStyle = {
  width: '100%',
  boxSizing: 'border-box',
  borderRadius: 10,
  border: '1px solid rgba(var(--vg-ink), 0.1)',
  background: 'rgba(var(--vg-ink), 0.03)',
  color: 'var(--vg-text-strong)',
  padding: '7px 9px',
  fontSize: 12,
  outline: 'none',
};

const addonSectionStyle = {
  display: 'grid',
  gap: 6,
  paddingTop: 4,
  borderTop: '1px dashed rgba(var(--vg-ink), 0.12)',
};

const opcionesElegidasWrapStyle = {
  display: 'flex',
  flexWrap: 'wrap',
  gap: 6,
};

const opcionElegidaChipStyle = {
  padding: '4px 9px',
  borderRadius: 999,
  border: '1px solid var(--vg-f-7dc8ff-a350)',
  background: 'rgba(90, 170, 255, 0.08)',
  color: 'var(--vg-f-bfe0ff)',
  fontSize: 12,
  fontWeight: 600,
};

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

const addonChipStyle = {
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'space-between',
  gap: 8,
  padding: '4px 8px',
  borderRadius: 999,
  border: '1px solid var(--vg-f-ffc46e-a300)',
  background: 'rgba(255,166,0,0.08)',
  color: 'var(--vg-f-ffcf85)',
  fontSize: 12,
};

const addonPriceStyle = {
  color: 'var(--vg-f-ffcf85)',
  fontWeight: 700,
  fontSize: 12,
};

const addAddonButtonStyle = (active) => ({
  display: 'flex',
  alignItems: 'center',
  gap: 8,
  width: '100%',
  boxSizing: 'border-box',
  borderRadius: 10,
  border: active ? '1px solid var(--vg-f-ffc46e-a550)' : '1px dashed var(--vg-f-ffc46e-a400)',
  background: active ? 'rgba(255,166,0,0.16)' : 'rgba(255,166,0,0.06)',
  color: 'var(--vg-f-ffcf85)',
  padding: '9px 10px',
  fontSize: 12.5,
  fontWeight: 700,
  cursor: 'pointer',
  minHeight: 38,
});

const addAddonButtonIconStyle = {
  display: 'inline-grid',
  placeItems: 'center',
  width: 18,
  height: 18,
  borderRadius: '50%',
  background: 'rgba(255,196,110,0.22)',
  fontSize: 13,
  lineHeight: 1,
};

const addonPickerPanelStyle = {
  display: 'grid',
  gap: 4,
  padding: 6,
  borderRadius: 10,
  border: '1px solid rgba(var(--vg-ink), 0.1)',
  background: 'rgba(0,0,0,0.25)',
  maxHeight: 180,
  overflowY: 'auto',
};

const addonPickerOptionStyle = {
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'space-between',
  gap: 8,
  width: '100%',
  boxSizing: 'border-box',
  border: 'none',
  borderRadius: 8,
  background: 'rgba(var(--vg-ink), 0.04)',
  color: 'var(--vg-text-strong)',
  padding: '9px 10px',
  fontSize: 13,
  textAlign: 'left',
  cursor: 'pointer',
  minHeight: 38,
};

const addonPickerOptionPriceStyle = {
  color: 'var(--vg-f-ffcf85)',
  fontWeight: 700,
  fontSize: 12.5,
  whiteSpace: 'nowrap',
};

const serviciosBoxStyle = { display: 'grid', gap: 8, padding: 12, borderRadius: 14, border: '1px solid rgba(var(--vg-ink), 0.12)', background: 'rgba(var(--vg-ink), 0.03)' };
const servicioFilaStyle = { display: 'flex', alignItems: 'center', gap: 8, color: 'var(--vg-text-strong)', fontSize: 13 };
const servicioControlesStyle = { display: 'inline-flex', alignItems: 'center', gap: 6 };
const servicioBotonStyle = { width: 26, height: 26, borderRadius: 999, border: '1px solid rgba(var(--vg-ink), 0.16)', background: 'rgba(var(--vg-ink), 0.05)', color: 'var(--vg-text-strong)', fontWeight: 800, cursor: 'pointer', lineHeight: 1 };
const deliveryLineStyle = { display: 'flex', justifyContent: 'space-between', gap: 8, color: 'var(--vg-f-d2c3c3)', fontSize: 13 };
const cartTotalRowStyle = {
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'space-between',
  paddingTop: 8,
  borderTop: '1px solid rgba(var(--vg-ink), 0.1)',
  color: 'var(--vg-text-strong)',
  fontWeight: 700,
};

const cartTotalValueStyle = {
  fontSize: 18,
};

// --- Barra flotante de resumen en móvil ---

const mobileCartBarStyle = {
  position: 'fixed',
  left: 12,
  right: 12,
  bottom: 12,
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'space-between',
  gap: 10,
  padding: '10px 12px',
  borderRadius: 16,
  background: 'var(--vg-s-120808-a970)',
  backdropFilter: 'blur(2px)',
  border: '1px solid rgba(var(--vg-ink), 0.14)',
  boxShadow: '0 12px 30px rgba(0, 0, 0, calc(0.4 * var(--vg-shadow-k)))',
  zIndex: 15,
};

const cartIconButtonStyle = {
  position: 'relative',
  flexShrink: 0,
  border: '1px solid rgba(var(--vg-ink), 0.16)',
  borderRadius: 12,
  width: 42,
  height: 42,
  display: 'grid',
  placeItems: 'center',
  background: 'rgba(var(--vg-ink), 0.06)',
  cursor: 'pointer',
};

const cartIconGlyphStyle = {
  fontSize: 20,
};

const cartIconBadgeStyle = {
  position: 'absolute',
  top: -6,
  right: -6,
  minWidth: 18,
  height: 18,
  padding: '0 4px',
  borderRadius: 999,
  background: 'linear-gradient(90deg, #bf1f1f 0%, var(--vg-accent-primary) 100%)',
  color: '#fff',
  fontSize: 11,
  fontWeight: 800,
  display: 'grid',
  placeItems: 'center',
  border: '1px solid rgba(255,255,255,0.4)',
};

const mobileCartButtonStyle = {
  border: 'none',
  borderRadius: 999,
  padding: '10px 16px',
  background: 'linear-gradient(90deg, #bf1f1f 0%, var(--vg-accent-primary) 100%)',
  color: '#fff',
  fontWeight: 700,
  cursor: 'pointer',
  minHeight: 40,
};

// --- Modal de descripción del producto ---

const modalBackdropStyle = {
  position: 'fixed',
  inset: 0,
  zIndex: 20,
  background: 'rgba(0,0,0,0.7)',
  display: 'grid',
  placeItems: 'center',
  padding: 16,
};

const modalCardStyle = {
  position: 'relative',
  width: '100%',
  maxWidth: 420,
  maxHeight: '88vh',
  overflowY: 'auto',
  borderRadius: 20,
  border: '1px solid rgba(var(--vg-ink), 0.14)',
  background: 'linear-gradient(180deg, var(--vg-s-160a0a-a980) 0%, var(--vg-s-0a0a0a-a990) 100%)',
  boxShadow: '0 20px 50px rgba(0, 0, 0, calc(0.5 * var(--vg-shadow-k)))',
};

const modalCloseButtonStyle = {
  position: 'absolute',
  top: 10,
  right: 10,
  zIndex: 2,
  width: 32,
  height: 32,
  borderRadius: '50%',
  border: 'none',
  background: 'rgba(0,0,0,0.55)',
  color: 'var(--vg-text-strong)',
  fontSize: 20,
  lineHeight: 1,
  cursor: 'pointer',
  display: 'grid',
  placeItems: 'center',
};

const cartModalCardStyle = {
  position: 'relative',
  width: '100%',
  maxWidth: 520,
  maxHeight: '88vh',
  overflowY: 'auto',
  borderRadius: 20,
  border: '1px solid rgba(var(--vg-ink), 0.14)',
  background: 'linear-gradient(180deg, var(--vg-s-160a0a-a980) 0%, var(--vg-s-0a0a0a-a990) 100%)',
  boxShadow: '0 20px 50px rgba(0, 0, 0, calc(0.5 * var(--vg-shadow-k)))',
  padding: 16,
  display: 'grid',
  gap: 12,
};

const cartModalHeaderStyle = {
  display: 'flex',
  alignItems: 'center',
  gap: 10,
  paddingRight: 40,
};

const cartModalListStyle = {
  display: 'grid',
  gap: 10,
  maxHeight: '50vh',
  overflowY: 'auto',
};

const modalImageWrapStyle = {
  position: 'relative',
  width: '100%',
  aspectRatio: '4 / 3',
  background: 'rgba(var(--vg-ink), 0.04)',
};

const modalBodyStyle = {
  display: 'grid',
  gap: 10,
  padding: 16,
};

const modalTitleStyle = {
  color: 'var(--vg-text-strong)',
  fontWeight: 700,
  fontSize: 20,
  lineHeight: 1.25,
};

const modalCategoryStyle = {
  color: 'var(--vg-f-f1b8b8)',
  fontSize: 12,
  textTransform: 'uppercase',
  letterSpacing: '0.08em',
};

const modalDescStyle = {
  color: 'var(--vg-f-e6dcdc)',
  fontSize: 14,
  lineHeight: 1.5,
  margin: 0,
};

const modalDescEmptyStyle = {
  color: 'var(--vg-f-9a8686)',
  fontSize: 13,
  fontStyle: 'italic',
  margin: 0,
};

const modalSectionLabelStyle = {
  color: 'var(--vg-f-f1b8b8)',
  fontSize: 11,
  textTransform: 'uppercase',
  letterSpacing: '0.08em',
  marginBottom: 6,
};

const modalCompositionListStyle = {
  display: 'flex',
  flexWrap: 'wrap',
  gap: 6,
};

const compositionChipStyle = {
  padding: '4px 10px',
  borderRadius: 999,
  background: 'rgba(var(--vg-ink), 0.06)',
  border: '1px solid rgba(var(--vg-ink), 0.14)',
  color: 'var(--vg-f-e6dcdc)',
  fontSize: 12,
};

const modalPrepTimeStyle = {
  color: 'var(--vg-f-c8bbbb)',
  fontSize: 12.5,
};

const modalFooterStyle = {
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'space-between',
  gap: 12,
  marginTop: 6,
  paddingTop: 12,
  borderTop: '1px solid rgba(var(--vg-ink), 0.1)',
};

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

const modalAddButtonStyle = {
  border: 'none',
  borderRadius: 999,
  padding: '11px 18px',
  background: 'linear-gradient(90deg, #bf1f1f 0%, var(--vg-accent-primary) 100%)',
  color: '#fff',
  fontWeight: 700,
  cursor: 'pointer',
  minHeight: 44,
};

export default NewOrderPage;

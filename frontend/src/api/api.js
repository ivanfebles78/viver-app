import axios from "axios";

const API_BASE_URL = import.meta.env.VITE_API_URL;
const TOKEN_KEY = "token";

const api = axios.create({
  baseURL: API_BASE_URL,
});

// ---------------- TOKEN ----------------

export const getStoredToken = () => localStorage.getItem(TOKEN_KEY);

export const setStoredToken = (token) => {
  if (token) localStorage.setItem(TOKEN_KEY, token);
};

export const clearStoredToken = () => {
  localStorage.removeItem(TOKEN_KEY);
  // Al cerrar sesión olvidamos también el ayuntamiento activo del admin global.
  localStorage.removeItem("cliente_activo");
};

// ---------------- INTERCEPTOR ----------------

// Ayuntamiento activo elegido por el super-admin global. Se guarda en
// localStorage y se envía en cada petición como cabecera X-Cliente-Id. El
// backend solo la respeta para el rol 'admin'; el resto de roles quedan atados
// a su propio ayuntamiento y esta cabecera se ignora.
const ACTIVE_CLIENTE_KEY = "cliente_activo";

export const getActiveClienteId = () => {
  const v = localStorage.getItem(ACTIVE_CLIENTE_KEY);
  return v ? Number(v) : null;
};

export const setActiveClienteId = (id) => {
  if (id === null || id === undefined || id === "") {
    localStorage.removeItem(ACTIVE_CLIENTE_KEY);
  } else {
    localStorage.setItem(ACTIVE_CLIENTE_KEY, String(id));
  }
};

// Sufijo de URL que ata las respuestas por ayuntamiento a URLs DISTINTAS. Las
// imágenes/zonas dependen del ayuntamiento (cabecera X-Cliente-Id) pero su URL
// es la misma para todos: el navegador las cachea por URL y, al cambiar de
// ayuntamiento, servía las del anterior (un ayuntamiento veía el mapa/logo/zonas
// de otro). El backend ya manda `Cache-Control: no-store`; esto además evita
// servir una entrada ya cacheada de antes, sin pedir al usuario un refresco duro.
const clienteCacheParam = () => {
  const cid = getActiveClienteId();
  return `?cid=${cid != null ? cid : "own"}`;
};

api.interceptors.request.use((config) => {
  const token = getStoredToken();
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  const cid = getActiveClienteId();
  if (cid) {
    config.headers["X-Cliente-Id"] = String(cid);
  }
  return config;
});

// Si el backend responde 401 (token caducado/ inválido) en cualquier llamada
// con sesión activa, limpiamos la sesión y mandamos al login con un aviso, en
// vez de fallar silenciosamente en segundo plano.
api.interceptors.response.use(
  (response) => {
    // Tras cualquier acción que MODIFIQUE datos (POST/PUT/PATCH/DELETE) avisamos
    // a la app para que refresque los badges del menú sin cambiar de pantalla.
    try {
      const method = String(response?.config?.method || "get").toLowerCase();
      if (method !== "get" && typeof window !== "undefined") {
        window.dispatchEvent(new Event("vivero:data-changed"));
      }
    } catch { /* noop */ }
    return response;
  },
  (error) => {
    const status = error?.response?.status;
    const url = String(error?.config?.url || "");
    const esLogin = url.includes("/auth/login");
    if (status === 401 && !esLogin && getStoredToken()) {
      clearStoredToken();
      try { localStorage.removeItem("user"); } catch { /* noop */ }
      try { sessionStorage.setItem("session_expired", "1"); } catch { /* noop */ }
      if (!window.location.pathname.toLowerCase().includes("/login")) {
        window.location.assign("/login");
      }
    }
    return Promise.reject(error);
  }
);

// ---------------- AUTH ----------------

export const login = async (payloadOrUsername, maybePassword) => {
  const payload =
    typeof payloadOrUsername === "string"
      ? {
          username: payloadOrUsername,
          password: maybePassword || "",
        }
      : {
          username: payloadOrUsername?.username || "",
          password: payloadOrUsername?.password || "",
        };

  const { data } = await api.post("/auth/login", payload, {
    headers: { "Content-Type": "application/json" },
  });

  if (data?.access_token) {
    setStoredToken(data.access_token);
    // Nueva sesión → sin ayuntamiento preseleccionado (el admin global elige,
    // el resto de roles lo ignoran).
    localStorage.removeItem("cliente_activo");
  }

  return data;
};

export const authLogin = login;

export const getMe = async () => {
  const { data } = await api.get("/auth/me");
  return data;
};

// Cambio de contraseña self-service del usuario logueado.
export const changePassword = async (currentPassword, newPassword) => {
  const { data } = await api.post("/auth/change-password", {
    current_password: currentPassword,
    new_password: newPassword,
  });
  return data;
};

// ---------------- PRODUCTOS ----------------

export const getProductos = async () => {
  const { data } = await api.get("/productos");
  return data;
};

export const updateProductoInterno = async (productoId, esInterno) => {
  const { data } = await api.patch(`/productos/${productoId}/es-interno`, {
    es_interno: !!esInterno,
  });
  return data;
};

export const createProducto = async (payload) => {
  const { data } = await api.post("/productos", payload);
  return data;
};

export const updateProducto = async (productoId, payload) => {
  const { data } = await api.put(`/productos/${productoId}`, payload);
  return data;
};

export const deleteProducto = async (productoId) => {
  const { data } = await api.delete(`/productos/${productoId}`);
  return data;
};

export const importarProductos = async (file) => {
  const form = new FormData();
  form.append("file", file);
  const { data } = await api.post("/productos/import", form);
  return data;
};

// ---------------- MOVIMIENTOS ----------------

export const getMovimientos = async () => {
  const { data } = await api.get("/movimientos");
  return data;
};

export const createMovimiento = async (payload) => {
  const normalizedPayload = {
    ...payload,

    // 🔥 CLAVE PARA UUID (no rompe nada existente)
    uuid_lote: payload?.uuid_lote || null,
  };

  const { data } = await api.post("/movimientos", normalizedPayload);
  return data;
};

// ---------------- ZONAS ----------------

export const getZonaItems = async (zonaId) => {
  const { data } = await api.get(`/zonas/${encodeURIComponent(zonaId)}/items`);
  return data;
};

// Marca/desmarca como internos TODOS los productos con stock en la zona (admin).
export const marcarZonaInterna = async (zonaId, interno) => {
  const { data } = await api.post(
    `/zonas/${encodeURIComponent(zonaId)}/marcar-interna`,
    { interno: !!interno }
  );
  return data;
};

// ---------------- ANALÍTICA DEL PANEL ----------------

/**
 * Métricas ya agregadas en el servidor: productos más demandados, destinos más
 * frecuentes y pedidos por día de la semana.
 *
 * Se agregan con GROUP BY en la base de datos en lugar de descargar el
 * histórico de pedidos y movimientos para contarlo en el navegador.
 */
export const getDashboardAnalytics = async () => {
  const { data } = await api.get("/dashboard/analytics");
  return data;
};

// ---------------- PEDIDOS ----------------

export const getPedidos = async () => {
  const { data } = await api.get("/pedidos");
  return data;
};

export const createPedido = async (payload) => {
  const { data } = await api.post("/pedidos", payload);
  return data;
};

export const createPedidoReposicion = async ({ producto_id, tamano, cantidad, nota }) => {
  const { data } = await api.post("/pedidos", {
    tipo: "reposicion",
    items: [{ producto_id, tamano, cantidad }],
    nota: nota || null,
  });
  return data;
};

export const updatePedido = async (id, payload) => {
  const { data } = await api.put(`/pedidos/${id}`, payload);
  return data;
};

export const cancelarPedido = async (id) => {
  const { data } = await api.post(`/pedidos/${id}/cancelar`);
  return data;
};

// Elimina un pedido por completo (limpieza). Solo admin (backend).
export const eliminarPedido = async (id) => {
  const { data } = await api.delete(`/pedidos/${id}`);
  return data;
};

// Devolución de material de un pedido servido: reingresa lo sobrante al vivero.
// payload = { lineas: [{ pedido_item_id, cantidad, zona_destino, fecha_disponibilidad? }], nota? }
export const devolverPedido = async (pedidoId, payload) => {
  const { data } = await api.post(`/pedidos/${pedidoId}/devoluciones`, payload);
  return data;
};

// Solicitud de modificación de un pedido ya aprobado. Congela el pedido hasta
// que el responsable la decide. payload = { nota?, cambios: [{ tipo, pedido_item_id?, producto_id, tamano?, cantidad_propuesta }] }
export const solicitarModificacionPedido = async (pedidoId, payload) => {
  const { data } = await api.post(`/pedidos/${pedidoId}/modificaciones`, payload);
  return data;
};

// El responsable resuelve la modificación por línea.
// payload = { approved_item_ids: [], denied_item_ids: [] }
export const decidirModificacionPedido = async (modId, payload) => {
  const { data } = await api.post(`/pedidos/modificaciones/${modId}/decidir`, payload);
  return data;
};

// Cancela una modificación pendiente (la retira quien la pidió o un responsable).
export const cancelarModificacionPedido = async (modId) => {
  const { data } = await api.post(`/pedidos/modificaciones/${modId}/cancelar`);
  return data;
};

export const aprobarPedido = async (id, payload = {}) => {
  const { data } = await api.post(`/pedidos/${id}/aprobar`, payload);
  return data;
};

export const denegarPedido = async (id, payload = {}) => {
  const { data } = await api.post(`/pedidos/${id}/denegar`, payload);
  return data;
};

// Reabre un pedido ya decidido (vuelve a RESERVA). Solo para quien tenga el
// permiso `pedidos.reabrir`; el backend rechaza si hay material servido.
export const reabrirPedido = async (id) => {
  const { data } = await api.post(`/pedidos/${id}/reabrir`);
  return data;
};

// Atomic per-item decision: payload = { approved_item_ids, denied_item_ids,
// motivo_denegacion? }.  The union of both id lists must cover ALL items
// currently in RESERVA — the backend rejects partial decisions.
export const decidirPedido = async (id, payload) => {
  const { data } = await api.post(`/pedidos/${id}/decidir`, payload);
  return data;
};

// Descarga el PDF imprimible del pedido (solo disponible si está APROBADO
// o SERVIDO). Disparamos la descarga creando un blob y un enlace temporal.
export const descargarPedidoPdf = async (id) => {
  const resp = await api.get(`/pedidos/${id}/pdf`, { responseType: "blob" });
  const url = window.URL.createObjectURL(new Blob([resp.data], { type: "application/pdf" }));
  const link = document.createElement("a");
  link.href = url;
  link.setAttribute("download", `pedido_${id}.pdf`);
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.URL.revokeObjectURL(url);
};

// ---------------- LOTES / TRAZABILIDAD ----------------

export const getLote = async (uuid) => {
  // El UUID llega de un campo de texto libre: se codifica para que un valor con
  // `/`, `?` o `#` no reescriba la ruta que se acaba llamando.
  const { data } = await api.get(`/lotes/${encodeURIComponent(String(uuid ?? "").trim())}`);
  return data;
};

export const getTrazabilidadReporte = async (uuid) => {
  const { data } = await api.get(
    `/reportes/trazabilidad/${encodeURIComponent(uuid)}`
  );
  return data;
};

export const getDistribucionReporte = async (producto) => {
  const { data } = await api.get("/reportes/distribucion", {
    params: { producto },
  });
  return data;
};

export const getStockBajoReporte = async (margenPct = 20) => {
  const { data } = await api.get("/reportes/stock-bajo", {
    params: { margen_pct: margenPct },
  });
  return data;
};

export const getMovimientosExternosReporte = async (params = {}) => {
  const { data } = await api.get("/reportes/movimientos-externos", {
    params,
  });
  return data;
};

// =========================
// COPIA DE SEGURIDAD (SOLO ADMIN)
// =========================

// Descarga toda la BD como fichero JSON. Si el navegador soporta la File
// System Access API, muestra un diálogo "Guardar como" para elegir carpeta y
// nombre; si no, cae a la descarga clásica. Devuelve el nombre guardado, o null
// si el usuario cancela el diálogo.
export const descargarBackup = async () => {
  const pad = (n) => String(n).padStart(2, "0");
  const d = new Date();
  const sugerido = `viverapp_backup_${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}_${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}.json`;

  // 1) Pedimos el destino ANTES de descargar (para conservar el gesto del clic).
  let handle = null;
  if (typeof window !== "undefined" && window.showSaveFilePicker) {
    try {
      handle = await window.showSaveFilePicker({
        suggestedName: sugerido,
        types: [{ description: "Copia de seguridad ViverApp", accept: { "application/json": [".json"] } }],
      });
    } catch (err) {
      if (err && err.name === "AbortError") return null; // usuario canceló
      handle = null; // otro error → descarga clásica
    }
  }

  // 2) Descargamos los datos.
  const res = await api.get("/admin/backup", { responseType: "blob" });
  const blob = res.data;

  // 3a) Guardar en la ubicación elegida.
  if (handle) {
    const writable = await handle.createWritable();
    await writable.write(blob);
    await writable.close();
    return handle.name || sugerido;
  }

  // 3b) Fallback: descarga clásica (carpeta por defecto del navegador).
  const cd = res.headers?.["content-disposition"] || "";
  const m = /filename="?([^"]+)"?/.exec(cd);
  const filename = m ? m[1] : sugerido;
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
  return filename;
};

// Restaura la BD desde un fichero de copia de seguridad.
export const restaurarBackup = async (file) => {
  const form = new FormData();
  form.append("file", file);
  const { data } = await api.post("/admin/restore", form);
  return data;
};

// =========================
// ZONAS (MAPA VIVERO)
// =========================

export const getPrestamosActivos = async () => {
  const { data } = await api.get("/prestamos-activos");
  return data;
};

// =========================
// CONFIGURACIÓN DE ZONAS DEL MAPA
// =========================

export const getZonasConfig = async () => {
  const { data } = await api.get(`/zonas-config${clienteCacheParam()}`);
  return data;
};

export const updateZonasConfig = async (zonas) => {
  const { data } = await api.put("/zonas-config", zonas);
  return data;
};

// =========================
// ADMIN USERS
// =========================

export const adminListUsers = async () => {
  const { data } = await api.get("/admin/users");
  return data;
};

export const adminCreateUser = async (payload) => {
  const { data } = await api.post("/admin/users", payload);
  return data;
};

export const adminUpdateUser = async (userId, payload) => {
  const { data } = await api.patch(`/admin/users/${userId}`, payload);
  return data;
};

export const adminDeleteUser = async (userId) => {
  const { data } = await api.delete(`/admin/users/${userId}`);
  return data;
};

export const adminResendInvitation = async (userId) => {
  const { data } = await api.post(`/admin/users/${userId}/resend-invitation`);
  return data;
};

export const adminResetPassword = async (userId) => {
  const { data } = await api.post(`/admin/users/${userId}/reset-password`);
  return data;
};

export const adminUnlockUser = async (userId) => {
  const { data } = await api.post(`/admin/users/${userId}/unlock`);
  return data;
};

// Diagnóstico de correo (solo admin).
export const adminEmailConfig = async () => {
  const { data } = await api.get("/admin/email-config");
  return data;
};

export const adminEmailTest = async (to) => {
  const { data } = await api.post(`/admin/email-test?to=${encodeURIComponent(to)}`);
  return data;
};

// =========================
// ACCOUNT TOKENS (public, no auth)
// =========================

// Solicita el restablecimiento de contraseña identificando la cuenta SOLO por el
// email de registro. Responde siempre 200 con un mensaje genérico (no revela si
// el email existe).
export const requestPasswordReset = async (email) => {
  const { data } = await api.post("/auth/forgot-password", { email });
  return data;
};

export const validateAccountToken = async (token) => {
  const { data } = await api.get(`/auth/token/${encodeURIComponent(token)}`);
  return data;
};

export const consumeAccountToken = async (token, newPassword) => {
  const { data } = await api.post(
    `/auth/token/${encodeURIComponent(token)}/consume`,
    { new_password: newPassword }
  );
  return data;
};

// =========================
// CLIENTES (AYUNTAMIENTOS) — multi-tenant
// =========================

export const getClientes = async () => {
  const { data } = await api.get("/clientes");
  return data;
};

export const createCliente = async (payload) => {
  const { data } = await api.post("/clientes", payload);
  return data;
};

export const updateCliente = async (id, payload) => {
  const { data } = await api.patch(`/clientes/${id}`, payload);
  return data;
};

// =========================
// SUPERADMIN — plataforma SaaS
// =========================

export const getSuperadminStats = async () => {
  const { data } = await api.get("/superadmin/stats");
  return data;
};

// Alta (enrollment) de un ayuntamiento nuevo + su administrador inicial.
export const enrollAyuntamiento = async (payload) => {
  const { data } = await api.post("/superadmin/enroll", payload);
  return data;
};

// Importa el JSON de copia de seguridad del vivero a un ayuntamiento (cliente_id).
export const importClienteData = async (clienteId, file) => {
  const form = new FormData();
  form.append("file", file);
  const { data } = await api.post(`/superadmin/clientes/${clienteId}/import`, form);
  return data;
};

// Vacía todas las zonas del mapa de un ayuntamiento (por id de ruta, sin
// ambigüedad de cabecera). Superadmin. Para corregir zonas mal etiquetadas.
export const vaciarZonasCliente = async (clienteId) => {
  const { data } = await api.delete(`/superadmin/clientes/${clienteId}/zonas`);
  return data;
};

// Restaura las zonas por defecto de Santa Cruz en ese ayuntamiento. Superadmin.
// Solo válido para Santa Cruz (el backend lo rechaza en los demás).
export const restaurarZonasDefecto = async (clienteId) => {
  const { data } = await api.post(`/superadmin/clientes/${clienteId}/zonas/restaurar-defecto`);
  return data;
};

// =========================
// MAPA DEL VIVERO (imagen por ayuntamiento)
// =========================

// URL para pintar la imagen del mapa del ayuntamiento activo. Como necesita el
// header de auth, se descarga como blob y se devuelve un objectURL.
export const fetchMapaImagenUrl = async () => {
  try {
    const resp = await api.get(`/mapa-imagen${clienteCacheParam()}`, { responseType: "blob" });
    return URL.createObjectURL(resp.data);
  } catch (err) {
    if (err?.response?.status === 404) return null; // aún sin mapa
    throw err;
  }
};

export const uploadMapaImagen = async (file) => {
  const form = new FormData();
  form.append("file", file);
  const { data } = await api.post("/mapa-imagen", form);
  return data;
};

export const deleteMapaImagen = async () => {
  const { data } = await api.delete("/mapa-imagen");
  return data;
};

// =========================
// LOGO Y NOMBRE DEL AYUNTAMIENTO (branding de informes)
// =========================

// objectURL del logo del ayuntamiento activo (para previsualizar). null si no hay.
export const fetchLogoImagenUrl = async () => {
  try {
    const resp = await api.get(`/logo-imagen${clienteCacheParam()}`, { responseType: "blob" });
    return URL.createObjectURL(resp.data);
  } catch (err) {
    if (err?.response?.status === 404) return null; // aún sin logo
    throw err;
  }
};

// dataURL (base64) del logo, para incrustarlo en los PDF (jsPDF addImage).
// Devuelve { dataUrl, format } o null si el ayuntamiento no tiene logo.
export const fetchLogoDataUrl = async () => {
  try {
    const resp = await api.get(`/logo-imagen${clienteCacheParam()}`, { responseType: "blob" });
    const blob = resp.data;
    const dataUrl = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = reject;
      reader.readAsDataURL(blob);
    });
    const format = (blob.type || "").includes("jpeg") || (blob.type || "").includes("jpg")
      ? "JPEG"
      : "PNG";
    return { dataUrl, format };
  } catch (err) {
    if (err?.response?.status === 404) return null;
    throw err;
  }
};

export const uploadLogoImagen = async (file) => {
  const form = new FormData();
  form.append("file", file);
  const { data } = await api.post("/logo-imagen", form);
  return data;
};

export const deleteLogoImagen = async () => {
  const { data } = await api.delete("/logo-imagen");
  return data;
};

export const getMiAyuntamiento = async () => {
  const { data } = await api.get("/mi-ayuntamiento");
  return data;
};

export const updateMiAyuntamiento = async (nombre) => {
  const { data } = await api.patch("/mi-ayuntamiento", { nombre });
  return data;
};

// =========================
// PRESUPUESTO ANUAL (por ayuntamiento)
// =========================
// Resumen del presupuesto del ayuntamiento activo para un año: importe fijado,
// consumido en reposición y restante.
export const getPresupuesto = async (anio) => {
  const { data } = await api.get("/presupuesto", anio ? { params: { anio } } : undefined);
  return data;
};

export const listPresupuestos = async () => {
  const { data } = await api.get("/presupuestos");
  return data;
};

// Fija/actualiza el presupuesto anual. Solo administración.
export const setPresupuesto = async (anio, importe) => {
  const { data } = await api.put("/presupuesto", { anio, importe });
  return data;
};

// Distribución económica de lo que SALE del vivero, por distrito/barrio.
export const getDistribucionEconomica = async (params = {}) => {
  const { data } = await api.get("/reportes/distribucion-economica", { params });
  return data;
};

// =========================
// CATÁLOGO DE CATEGORÍAS / SUBCATEGORÍAS (por ayuntamiento)
// =========================
// Todas las mutaciones devuelven el catálogo completo actualizado.

export const getCategorias = async () => {
  const { data } = await api.get("/categorias");
  return Array.isArray(data) ? data : [];
};

export const createCategoria = async (nombre) => {
  const { data } = await api.post("/categorias", { nombre });
  return data;
};

export const renameCategoria = async (id, nombre) => {
  const { data } = await api.patch(`/categorias/${id}`, { nombre });
  return data;
};

export const deleteCategoria = async (id) => {
  const { data } = await api.delete(`/categorias/${id}`);
  return data;
};

export const createSubcategoria = async (categoriaId, nombre) => {
  const { data } = await api.post(`/categorias/${categoriaId}/subcategorias`, { nombre });
  return data;
};

export const renameSubcategoria = async (id, nombre) => {
  const { data } = await api.patch(`/subcategorias/${id}`, { nombre });
  return data;
};

export const deleteSubcategoria = async (id) => {
  const { data } = await api.delete(`/subcategorias/${id}`);
  return data;
};

// ── Roles y permisos (RBAC por ayuntamiento) ────────────────────────────────
// Todo va contra el ayuntamiento ACTIVO (el superadmin lo elige con X-Cliente-Id,
// que el interceptor de `api` ya añade). Añadir/editar/borrar un rol afecta solo
// a ese ayuntamiento.
export const getRoles = async () => {
  const { data } = await api.get("/roles");
  return data; // { catalogo, roles }
};

export const crearRol = async (payload) => {
  const { data } = await api.post("/roles", payload);
  return data;
};

export const actualizarRol = async (rolId, payload) => {
  const { data } = await api.put(`/roles/${rolId}`, payload);
  return data;
};

export const eliminarRol = async (rolId) => {
  const { data } = await api.delete(`/roles/${rolId}`);
  return data;
};

// ── Pack de complementos de árbol (configurable por ayuntamiento) ────────────
// Leer está abierto al ayuntamiento (lo usa el modal de pedido para ofrecer el
// pack); crear/editar/borrar exige la funcionalidad admin.pack_complementos.
export const getPackComplementos = async () => {
  const { data } = await api.get("/pack-complementos");
  return data; // { lineas: [...] }
};

export const crearPackLinea = async (payload) => {
  const { data } = await api.post("/pack-complementos", payload);
  return data;
};

export const actualizarPackLinea = async (lineaId, payload) => {
  const { data } = await api.put(`/pack-complementos/${lineaId}`, payload);
  return data;
};

export const eliminarPackLinea = async (lineaId) => {
  const { data } = await api.delete(`/pack-complementos/${lineaId}`);
  return data;
};

// ── Calendario (agenda compartida por ayuntamiento) ──────────────────────────
export const getCalendarioConfig = async () => {
  const { data } = await api.get("/calendario/config");
  return data; // { festivos, puede_ver, puede_crear, puede_gestionar }
};

export const updateCalendarioConfig = async (payload) => {
  const { data } = await api.put("/calendario/config", payload);
  return data; // { festivos }
};

export const getCalendarioEventos = async (desde, hasta) => {
  const { data } = await api.get("/calendario/eventos", { params: { desde, hasta } });
  return data; // [ { id, titulo, ... } ]
};

export const crearCalendarioEvento = async (payload) => {
  const { data } = await api.post("/calendario/eventos", payload);
  return data;
};

export const actualizarCalendarioEvento = async (id, payload) => {
  const { data } = await api.put(`/calendario/eventos/${id}`, payload);
  return data;
};

export const borrarCalendarioEvento = async (id) => {
  const { data } = await api.delete(`/calendario/eventos/${id}`);
  return data;
};

export default api;


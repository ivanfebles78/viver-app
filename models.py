from sqlalchemy import (
    Column,
    Integer,
    String,
    Date,
    DateTime,
    Boolean,
    ForeignKey,
    Text,
    Numeric,
    LargeBinary,
    JSON,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship
from datetime import datetime
from db import Base


# =========================
# CLIENTES (AYUNTAMIENTOS / ENTIDADES)  ── raíz del multi-tenant
# =========================
# Cada ayuntamiento es un "cliente". TODO el resto de datos (usuarios,
# productos, pedidos, movimientos, zonas del mapa, etc.) cuelga de un
# cliente_id, de modo que cada entidad solo ve lo suyo. Santa Cruz de
# Tenerife es el cliente id=1 (el vivero original).
class Cliente(Base):
    __tablename__ = "clientes"

    id = Column(Integer, primary_key=True, index=True)
    nombre = Column(String(150), nullable=False)          # p.ej. "Ayuntamiento de Santa Cruz de Tenerife"
    slug = Column(String(60), unique=True, index=True, nullable=False)  # p.ej. "santa-cruz"
    activo = Column(Boolean, nullable=False, default=True)

    # Datos de contacto / branding opcionales del ayuntamiento.
    cif = Column(String(20), nullable=True)
    direccion = Column(String(255), nullable=True)
    email_contacto = Column(String(255), nullable=True)
    telefono = Column(String(30), nullable=True)

    # Cuota mensual (EUR) de facturación de ESTE ayuntamiento. Si es NULL se usa
    # la cuota por defecto de la plataforma (FACTURACION_CUOTA_MENSUAL). Permite
    # aplicar un descuento o precio especial a un ayuntamiento concreto.
    cuota_mensual = Column(Numeric(10, 2), nullable=True)

    # Imagen del mapa del vivero, subida por el admin_vivero de este cliente.
    # Se guarda en la propia BD (bytea) — Railway tiene disco efímero.
    mapa_imagen = Column(LargeBinary, nullable=True)
    mapa_mimetype = Column(String(60), nullable=True)
    mapa_updated_at = Column(DateTime, nullable=True)

    # Logo del ayuntamiento para los informes/PDF (bytea en la BD, como el mapa).
    # Si es NULL, los informes usan el logo genérico de ViverApp.
    logo_imagen = Column(LargeBinary, nullable=True)
    logo_mimetype = Column(String(60), nullable=True)
    logo_updated_at = Column(DateTime, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


# =========================
# USUARIOS
# =========================
class Usuario(Base):
    __tablename__ = "usuarios"

    id = Column(Integer, primary_key=True, index=True)
    # El super-admin global tiene cliente_id NULL (ve todos los ayuntamientos y
    # elige uno de la lista). El resto de roles siempre pertenecen a un cliente.
    cliente_id = Column(Integer, ForeignKey("clientes.id"), nullable=True, index=True)

    username = Column(String(50), unique=True, index=True, nullable=False)
    email = Column(String(255), unique=True, index=True, nullable=True)
    password_hash = Column(String(255), nullable=False)

    status = Column(String(20), nullable=False, default="activo")
    rol = Column(String(20), nullable=False, default="manager")

    failed_login_attempts = Column(Integer, default=0)
    locked_until = Column(DateTime, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    cliente = relationship("Cliente")


# =========================
# ROLES Y PERMISOS (RBAC por ayuntamiento)
# =========================
# Cada ayuntamiento (cliente) tiene su propio juego de roles, sembrado a partir
# de la matriz por defecto (ver permisos_catalogo.py) y editable por su
# administrador. `Usuario.rol` guarda la `clave` del rol dentro del mismo
# cliente. El rol `superadmin` NO se guarda aquí: es god-mode global y no se
# edita. `admin_vivero` se resuelve como alias de `admin`.
class Rol(Base):
    __tablename__ = "roles"
    __table_args__ = (UniqueConstraint("cliente_id", "clave", name="uq_rol_cliente_clave"),)

    id = Column(Integer, primary_key=True, index=True)
    cliente_id = Column(Integer, ForeignKey("clientes.id"), nullable=True, index=True)
    # Clave interna estable (slug). Es a lo que apunta Usuario.rol. No cambia al
    # renombrar: renombrar edita `nombre` (la etiqueta visible).
    clave = Column(String(40), nullable=False, index=True)
    nombre = Column(String(80), nullable=False)
    # Marca los 7 roles sembrados por defecto (para la UI); siguen siendo
    # editables salvo superadmin, que ni siquiera es una fila.
    es_sistema = Column(Boolean, nullable=False, default=False, server_default="false")
    # Matriz de acceso: { funcionalidad_clave: "none" | "read" | "full" }.
    permisos = Column(JSON, nullable=False, default=dict)
    # Casillas de ALCANCE (filtran los datos que ve el rol, no el acceso).
    solo_sus_pedidos = Column(Boolean, nullable=False, default=False, server_default="false")
    solo_reposiciones_aprobadas = Column(Boolean, nullable=False, default=False, server_default="false")
    ocultar_internos = Column(Boolean, nullable=False, default=False, server_default="false")

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# =========================
# PRODUCTOS
# =========================
class Producto(Base):
    __tablename__ = "productos"

    id = Column(Integer, primary_key=True, index=True)
    cliente_id = Column(Integer, ForeignKey("clientes.id"), nullable=True, index=True)
    nombre_natural = Column(String(255), nullable=True)
    nombre_cientifico = Column(String(255), nullable=False)

    categoria = Column(String(100), nullable=False)
    subcategoria = Column(String(100), nullable=False)

    stock_minimo = Column(Integer, default=0)
    es_interno = Column(Boolean, nullable=False, default=False)
    # Precio unitario en euros (coste de referencia del producto). Opcional.
    precio = Column(Numeric(10, 2), nullable=True)
    # Código/referencia alfanumérico del producto (lo aporta el ayuntamiento,
    # normalmente por importación de Excel). Opcional.
    sku = Column(String(60), nullable=True, index=True)
    # Etiqueta que marca a un producto como COMPLEMENTO de árbol (tutores, cinta,
    # etc.). Se conserva del original para identificar los complementos; el pack
    # editable (PackComplementoLinea) referencia el producto por id. Opcional.
    complemento_arbol = Column(String(30), nullable=True)


# =========================
# PACK DE COMPLEMENTOS DE ÁRBOL (configurable por ayuntamiento)
# =========================
# Al añadir un ÁRBOL a un pedido se ofrece un "pack" de complementos (ferretería:
# tutores, travesaños, clavos, cinta, hebillas…). En el original las cantidades
# estaban HARDCODEADAS; aquí el admin del ayuntamiento define las líneas (qué
# producto y cuánto por árbol), y es POR AYUNTAMIENTO.
class PackComplementoLinea(Base):
    __tablename__ = "pack_complemento_lineas"

    id = Column(Integer, primary_key=True, index=True)
    cliente_id = Column(Integer, ForeignKey("clientes.id"), nullable=True, index=True)
    # Producto complemento que se ofrece (p.ej. "Tutor 2,4").
    producto_id = Column(Integer, ForeignKey("productos.id", ondelete="CASCADE"), nullable=False, index=True)
    # Cantidad a ofrecer POR CADA ÁRBOL añadido al pedido.
    cantidad_por_arbol = Column(Numeric(12, 3), nullable=False, default=0)
    # Tamaño/formato del complemento a añadir (si el producto tiene varios). Si
    # es NULL se usa el primero con existencias al ofrecer.
    tamano = Column(String(30), nullable=True)
    # Orden de presentación en el editor y en la oferta.
    orden = Column(Integer, nullable=False, default=0)

    created_at = Column(DateTime, default=datetime.utcnow)

    producto = relationship("Producto")


# =========================
# CATÁLOGO DE CATEGORÍAS Y SUBCATEGORÍAS (por ayuntamiento)
# =========================
# En los productos, categoría/subcategoría siguen siendo texto (se conserva la
# compatibilidad), pero este catálogo gestionado alimenta los desplegables y
# permite al admin del ayuntamiento y al superadmin añadir/editar/eliminar.
class Categoria(Base):
    __tablename__ = "categorias"

    id = Column(Integer, primary_key=True, index=True)
    cliente_id = Column(Integer, ForeignKey("clientes.id"), nullable=True, index=True)
    nombre = Column(String(100), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class Subcategoria(Base):
    __tablename__ = "subcategorias"

    id = Column(Integer, primary_key=True, index=True)
    cliente_id = Column(Integer, ForeignKey("clientes.id"), nullable=True, index=True)
    categoria_id = Column(Integer, ForeignKey("categorias.id", ondelete="CASCADE"), nullable=False, index=True)
    nombre = Column(String(100), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    categoria = relationship("Categoria")


class CaducidadConfig(Base):
    __tablename__ = "caducidad_reglas"

    id = Column(Integer, primary_key=True, index=True)
    cliente_id = Column(Integer, ForeignKey("clientes.id"), nullable=True, index=True)
    categoria = Column(String(100), nullable=False, index=True)
    # subcategoria y tamano pueden ser NULL = comodín (aplica a cualquiera)
    subcategoria = Column(String(100), nullable=True, index=True)
    tamano = Column(String(20), nullable=True, index=True)
    dias_caducidad = Column(Integer, nullable=True)
    activo = Column(Boolean, nullable=False, default=True)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


# =========================
# LOTES (UUID DE ENTRADA)
# =========================
class Lote(Base):
    __tablename__ = "lotes"

    id = Column(Integer, primary_key=True, index=True)
    cliente_id = Column(Integer, ForeignKey("clientes.id"), nullable=True, index=True)
    uuid_lote = Column(String(50), unique=True, index=True, nullable=False)

    producto_id = Column(Integer, ForeignKey("productos.id"), nullable=False)

    tamano_inicial = Column(String(20), nullable=True)
    cantidad_inicial = Column(Numeric(12, 3), nullable=False)

    origen_tipo = Column(String(30), nullable=True)
    origen_referencia = Column(String(255), nullable=True)

    zona_inicial = Column(String(20), nullable=True)

    fecha_entrada = Column(DateTime, default=datetime.utcnow)
    created_by = Column(String(50), nullable=True)

    producto = relationship("Producto")


# =========================
# INVENTARIO POR LOTE / ZONA / TAMAÑO
# =========================
class InventarioLote(Base):
    __tablename__ = "inventario_lote"

    id = Column(Integer, primary_key=True, index=True)
    cliente_id = Column(Integer, ForeignKey("clientes.id"), nullable=True, index=True)

    uuid_lote = Column(String(50), index=True, nullable=False)
    producto_id = Column(Integer, ForeignKey("productos.id"), nullable=False)

    zona = Column(String(20), nullable=True)
    tamano = Column(String(20), nullable=True)

    cantidad_disponible = Column(Numeric(12, 3), nullable=False)
    fecha_disponibilidad = Column(Date, nullable=True)

    producto = relationship("Producto")


# =========================
# PEDIDOS
# =========================
class Pedido(Base):
    __tablename__ = "pedidos"

    id = Column(Integer, primary_key=True, index=True)
    cliente_id = Column(Integer, ForeignKey("clientes.id"), nullable=True, index=True)
    estado = Column(String(30), nullable=False, default="RESERVA", index=True)
    tipo = Column(String(20), nullable=False, default="salida", index=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    created_by = Column(String(150), nullable=True)
    solicitante_username = Column(String(150), nullable=True)
    nota = Column(Text, nullable=True)

    distrito_destino = Column(String(150), nullable=True)
    barrio_destino = Column(String(150), nullable=True)
    direccion_destino = Column(String(255), nullable=True)

    aprobado_por = Column(String(150), nullable=True)
    aprobado_at = Column(DateTime, nullable=True)

    denegado_por = Column(String(150), nullable=True)
    denegado_at = Column(DateTime, nullable=True)
    motivo_denegacion = Column(Text, nullable=True)

    served_at = Column(DateTime, nullable=True)
    served_by = Column(String(150), nullable=True)

    # Caducidad del propio pedido (p.ej. empresa_externa: 15 días)
    fecha_caducidad = Column(Date, nullable=True)

    items = relationship(
        "PedidoItem",
        back_populates="pedido",
        cascade="all, delete-orphan",
    )

    movimientos = relationship(
        "Movimiento",
        back_populates="pedido",
    )

    modificaciones = relationship(
        "PedidoModificacion",
        back_populates="pedido",
        cascade="all, delete-orphan",
    )


class PedidoItem(Base):
    __tablename__ = "pedido_items"

    id = Column(Integer, primary_key=True, index=True)
    cliente_id = Column(Integer, ForeignKey("clientes.id"), nullable=True, index=True)
    pedido_id = Column(Integer, ForeignKey("pedidos.id", ondelete="CASCADE"), nullable=False, index=True)
    producto_id = Column(Integer, ForeignKey("productos.id"), nullable=False, index=True)
    tamano = Column(String(30), nullable=True)
    cantidad = Column(Numeric(12, 3), nullable=False)
    cantidad_servida = Column(Numeric(12, 3), nullable=False, default=0)
    # Cantidad que la empresa externa ha DEVUELTO de esta línea ya servida
    # (devolución de material de un pedido servido). Tope: cantidad_servida.
    cantidad_devuelta = Column(Numeric(12, 3), nullable=False, default=0, server_default="0")

    # Destino por línea (para pedidos con varios destinos: la empresa externa
    # puede repartir el material entre distintas direcciones). Si es NULL, se
    # usa el destino a nivel de pedido (pedidos internos de un solo destino).
    distrito_destino = Column(String(150), nullable=True)
    barrio_destino = Column(String(150), nullable=True)
    direccion_destino = Column(String(255), nullable=True)

    # Per-item approval state (RESERVA | APROBADO | DENEGADO).  The pedido's
    # aggregate `estado` is derived from these — see `recompute_pedido_estado`
    # in main.py.
    estado_item = Column(
        String(20),
        nullable=False,
        default="RESERVA",
        server_default="RESERVA",
        index=True,
    )

    pedido = relationship("Pedido", back_populates="items")
    producto = relationship("Producto")

    movimientos = relationship(
        "Movimiento",
        back_populates="pedido_item",
    )


# =========================
# SOLICITUDES DE MODIFICACIÓN DE PEDIDOS APROBADOS
# =========================
# Un técnico/gestor puede pedir cambiar un pedido YA aprobado (añadir líneas,
# cambiar cantidades o quitar líneas). El responsable (admin/manager) aprueba o
# deniega la solicitud línea a línea. Mientras haya una solicitud PENDIENTE el
# pedido queda "congelado": no se puede servir hasta resolverla o cancelarla.
class PedidoModificacion(Base):
    __tablename__ = "pedido_modificaciones"

    id = Column(Integer, primary_key=True, index=True)
    cliente_id = Column(Integer, ForeignKey("clientes.id"), nullable=True, index=True)
    pedido_id = Column(
        Integer, ForeignKey("pedidos.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # PENDIENTE | RESUELTA | CANCELADA
    estado = Column(String(20), nullable=False, default="PENDIENTE", server_default="PENDIENTE", index=True)
    nota = Column(Text, nullable=True)
    created_by = Column(String(150), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    resolved_by = Column(String(150), nullable=True)
    resolved_at = Column(DateTime, nullable=True)

    pedido = relationship("Pedido", back_populates="modificaciones")
    items = relationship(
        "PedidoModificacionItem",
        back_populates="modificacion",
        cascade="all, delete-orphan",
    )


class PedidoModificacionItem(Base):
    __tablename__ = "pedido_modificacion_items"

    id = Column(Integer, primary_key=True, index=True)
    cliente_id = Column(Integer, ForeignKey("clientes.id"), nullable=True, index=True)
    modificacion_id = Column(
        Integer, ForeignKey("pedido_modificaciones.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # add (línea nueva) | update (cambiar cantidad) | remove (quitar línea)
    tipo = Column(String(10), nullable=False)
    # Referencia a la línea existente del pedido (NULL para tipo="add").
    pedido_item_id = Column(
        Integer, ForeignKey("pedido_items.id", ondelete="SET NULL"), nullable=True
    )
    producto_id = Column(Integer, ForeignKey("productos.id"), nullable=False)
    tamano = Column(String(30), nullable=True)
    cantidad_actual = Column(Numeric(12, 3), nullable=False, default=0)      # 0 para add
    cantidad_propuesta = Column(Numeric(12, 3), nullable=False, default=0)   # 0 para remove
    # RESERVA | APROBADO | DENEGADO  (decisión por línea del responsable)
    estado = Column(String(20), nullable=False, default="RESERVA", server_default="RESERVA", index=True)

    modificacion = relationship("PedidoModificacion", back_populates="items")
    producto = relationship("Producto")


# =========================
# MOVIMIENTOS
# =========================
class Movimiento(Base):
    __tablename__ = "movimientos"

    id = Column(Integer, primary_key=True, index=True)
    cliente_id = Column(Integer, ForeignKey("clientes.id"), nullable=True, index=True)

    pedido_id = Column(Integer, ForeignKey("pedidos.id"), nullable=True)
    pedido_item_id = Column(Integer, ForeignKey("pedido_items.id"), nullable=True)

    producto_id = Column(Integer, ForeignKey("productos.id"), nullable=False)

    tipo_movimiento = Column(String(20), nullable=False)

    # UUID o lista de UUIDs asociados al movimiento.
    # Si el movimiento sólo afecta a un lote, habrá un único UUID.
    # Si afecta a varios lotes, se almacenan separados por coma.
    uuid_lote = Column(String(255), nullable=True, index=True)

    origen_tipo = Column(String(30), nullable=False)
    destino_tipo = Column(String(30), nullable=False)

    zona_origen = Column(String(20), nullable=True)
    zona_destino = Column(String(20), nullable=True)

    tamano_origen = Column(String(20), nullable=True)
    tamano_destino = Column(String(20), nullable=True)

    cantidad = Column(Numeric(12, 3), nullable=False)

    distrito_destino = Column(String(100), nullable=True)
    barrio_destino = Column(String(100), nullable=True)
    direccion_destino = Column(String(255), nullable=True)
    cp_destino = Column(String(20), nullable=True)

    observaciones = Column(Text, nullable=True)
    es_prestamo = Column(Boolean, default=False, nullable=False)
    es_devolucion = Column(Boolean, default=False, nullable=False)
    # True cuando esta ENTRADA es la devolución de material de un pedido ya
    # SERVIDO (distinto de es_devolucion, que es la devolución de un PRÉSTAMO).
    es_devolucion_pedido = Column(Boolean, default=False, nullable=False, server_default="false")
    prestamo_referencia_id = Column(Integer, ForeignKey("movimientos.id"), nullable=True)
    devuelto = Column(Boolean, default=False, nullable=False)
    fecha_devolucion = Column(DateTime, nullable=True)

    fecha_movimiento = Column(DateTime, default=datetime.utcnow)
    fecha_caducidad = Column(Date, nullable=True)
    dias_caducidad_aplicados = Column(Integer, nullable=True)
    fecha_disponibilidad = Column(Date, nullable=True)
    created_by = Column(String(50), nullable=True)

    producto = relationship("Producto")
    detalles = relationship("MovimientoLoteDetalle", back_populates="movimiento")

    pedido = relationship("Pedido", back_populates="movimientos")
    pedido_item = relationship("PedidoItem", back_populates="movimientos")


# =========================
# CONFIGURACIÓN DE ZONAS DEL MAPA
# =========================
class ZonaPolygon(Base):
    __tablename__ = "zona_polygons"

    # id lógico que usa el frontend (ej: "zona-3a"). PK COMPUESTA con cliente_id,
    # porque dos ayuntamientos distintos pueden tener una zona con el mismo id
    # lógico. El auto-filtro por cliente_id (ver tenant.py) devuelve siempre la
    # zona del ayuntamiento correcto.
    id = Column(String(40), primary_key=True, index=True)
    cliente_id = Column(Integer, ForeignKey("clientes.id"), primary_key=True, nullable=False, index=True)
    api_id = Column(String(20), nullable=False)
    nombre = Column(String(100), nullable=False)
    color = Column(String(20), nullable=False, default="#cccccc")
    puntos = Column(Text, nullable=False)

    # Orden de aparición en el listado (admite reordenación futura).
    sort_order = Column(Integer, nullable=False, default=0)

    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    updated_by = Column(String(50), nullable=True)


# =========================
# TOKENS DE CUENTA (activación, reset password, unlock)
# =========================
class AccountToken(Base):
    __tablename__ = "account_tokens"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("usuarios.id"), nullable=False, index=True)

    # SHA-256 del token entregado al usuario. Nunca guardamos el token en claro.
    token_hash = Column(String(128), unique=True, nullable=False, index=True)

    # "activate" | "reset" | "unlock"
    purpose = Column(String(20), nullable=False, index=True)

    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    created_by = Column(String(50), nullable=True)

    user = relationship("Usuario")


# =========================
# DETALLE MOVIMIENTO-LOTE
# =========================
class MovimientoLoteDetalle(Base):
    __tablename__ = "movimiento_lote_detalle"

    id = Column(Integer, primary_key=True, index=True)
    cliente_id = Column(Integer, ForeignKey("clientes.id"), nullable=True, index=True)

    movimiento_id = Column(Integer, ForeignKey("movimientos.id", ondelete="CASCADE"), nullable=False)
    uuid_lote = Column(String(50), index=True, nullable=False)
    producto_id = Column(Integer, ForeignKey("productos.id"), nullable=False)

    zona_origen = Column(String(20), nullable=True)
    zona_destino = Column(String(20), nullable=True)

    tamano_origen = Column(String(20), nullable=True)
    tamano_destino = Column(String(20), nullable=True)

    cantidad = Column(Numeric(12, 3), nullable=False)

    movimiento = relationship("Movimiento", back_populates="detalles")
    producto = relationship("Producto")


# =========================
# PRESUPUESTO ANUAL (por ayuntamiento y año)
# =========================
# Cada ayuntamiento fija cuánto puede gastar al año en reposición del vivero
# (compras a proveedores). Es por AÑO NATURAL para poder comparar y planificar
# el año siguiente. El "consumido" no se guarda aquí: se calcula sumando el
# coste de las entradas de reposición del año (cantidad × precio del producto).
class PresupuestoAnual(Base):
    __tablename__ = "presupuestos_anuales"

    id = Column(Integer, primary_key=True, index=True)
    cliente_id = Column(Integer, ForeignKey("clientes.id"), nullable=True, index=True)
    anio = Column(Integer, nullable=False, index=True)
    importe = Column(Numeric(12, 2), nullable=False, default=0)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    updated_by = Column(String(50), nullable=True)


# =========================
# CALENDARIO (agenda compartida por ayuntamiento)
# =========================
# Agenda del vivero: una rejilla mensual donde se fijan citas/entradas en días
# laborables. Quién lo VE y quién puede CREAR citas lo gobierna la matriz RBAC
# (funcionalidad `calendario.ver`: Lectura = ver, Sí = crear). Editar o borrar
# una cita ya creada, y configurar los festivos, queda reservado al administrador
# del ayuntamiento (funcionalidad `calendario.gestionar`) y al superadmin.
#
# La configuración por ayuntamiento solo guarda los FESTIVOS (los fines de semana
# se bloquean siempre). Los permisos NO se guardan aquí: viven en la matriz.
class CalendarioConfig(Base):
    __tablename__ = "calendario_config"

    id = Column(Integer, primary_key=True, index=True)
    cliente_id = Column(Integer, ForeignKey("clientes.id"), nullable=True, index=True)
    # CSV de fechas ISO ("YYYY-MM-DD") en las que no se pueden fijar entradas.
    festivos = Column(Text, nullable=False, default="")

    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    updated_by = Column(String(50), nullable=True)


class CalendarioEvento(Base):
    __tablename__ = "calendario_eventos"

    id = Column(Integer, primary_key=True, index=True)
    cliente_id = Column(Integer, ForeignKey("clientes.id"), nullable=True, index=True)

    titulo = Column(String(200), nullable=False)
    descripcion = Column(Text, nullable=True)
    fecha = Column(Date, nullable=False, index=True)
    hora_inicio = Column(String(5), nullable=True)   # "HH:MM"
    hora_fin = Column(String(5), nullable=True)      # "HH:MM"

    created_by = Column(String(150), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
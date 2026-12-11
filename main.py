from datetime import date, datetime, timedelta
from typing import Optional
import unicodedata
import uuid
import json
from decimal import Decimal

from fastapi import FastAPI, Depends, HTTPException, status, Header, UploadFile, File, Request
import io
import logging
import traceback
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from pdf_pedido import generar_pdf_pedido
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, selectinload
from passlib.context import CryptContext
from jose import jwt, JWTError
from sqlalchemy import func, or_, and_, text, extract, inspect as sa_inspect
from db import SessionLocal

from db import engine
from models import (
    Cliente,
    Usuario,
    Rol,
    PackComplementoLinea,
    Producto,
    Categoria,
    Subcategoria,
    Movimiento,
    Lote,
    InventarioLote,
    MovimientoLoteDetalle,
    Pedido,
    PedidoItem,
    PedidoModificacion,
    PedidoModificacionItem,
    CaducidadConfig,
    AccountToken,
    ZonaPolygon,
    PresupuestoAnual,
    CalendarioConfig,
    CalendarioEvento,
    Base,
)
from schemas import PedidoActionRequest, PedidoDecidirRequest, PedidoOut

# Importar `tenant` registra los eventos SQLAlchemy que aíslan los datos por
# ayuntamiento (cliente_id). Debe importarse siempre, aunque no se use un
# símbolo directamente. Ver tenant.py.
import tenant
from tenant import set_session_cliente
from analytics import dashboard_analytics

import account_tokens
import email_service
import permisos_catalogo




# =============================
# APP
# =============================
app = FastAPI()
Base.metadata.create_all(bind=engine)


def _ensure_schema() -> None:
    """Migraciones ligeras e idempotentes para columnas nuevas que create_all()
    no añade a tablas ya existentes (PostgreSQL soporta ADD COLUMN IF NOT
    EXISTS). Seguro de ejecutar en cada arranque."""
    ddl = [
        "ALTER TABLE pedido_items ADD COLUMN IF NOT EXISTS distrito_destino VARCHAR(150)",
        "ALTER TABLE pedido_items ADD COLUMN IF NOT EXISTS barrio_destino VARCHAR(150)",
        "ALTER TABLE pedido_items ADD COLUMN IF NOT EXISTS direccion_destino VARCHAR(255)",
        "ALTER TABLE productos ADD COLUMN IF NOT EXISTS precio NUMERIC(10,2)",
        "ALTER TABLE productos ADD COLUMN IF NOT EXISTS sku VARCHAR(60)",
        "ALTER TABLE productos ADD COLUMN IF NOT EXISTS complemento_arbol VARCHAR(30)",
        # Devolución de material de pedidos servidos
        "ALTER TABLE pedido_items ADD COLUMN IF NOT EXISTS cantidad_devuelta NUMERIC(12,3) NOT NULL DEFAULT 0",
        "ALTER TABLE movimientos ADD COLUMN IF NOT EXISTS es_devolucion_pedido BOOLEAN NOT NULL DEFAULT FALSE",
        # --- multi-tenant: cliente_id en todas las tablas de datos ---
        "ALTER TABLE usuarios ADD COLUMN IF NOT EXISTS cliente_id INTEGER REFERENCES clientes(id)",
        "ALTER TABLE productos ADD COLUMN IF NOT EXISTS cliente_id INTEGER REFERENCES clientes(id)",
        "ALTER TABLE caducidad_reglas ADD COLUMN IF NOT EXISTS cliente_id INTEGER REFERENCES clientes(id)",
        "ALTER TABLE lotes ADD COLUMN IF NOT EXISTS cliente_id INTEGER REFERENCES clientes(id)",
        "ALTER TABLE inventario_lote ADD COLUMN IF NOT EXISTS cliente_id INTEGER REFERENCES clientes(id)",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS cliente_id INTEGER REFERENCES clientes(id)",
        "ALTER TABLE pedido_items ADD COLUMN IF NOT EXISTS cliente_id INTEGER REFERENCES clientes(id)",
        "ALTER TABLE movimientos ADD COLUMN IF NOT EXISTS cliente_id INTEGER REFERENCES clientes(id)",
        "ALTER TABLE movimiento_lote_detalle ADD COLUMN IF NOT EXISTS cliente_id INTEGER REFERENCES clientes(id)",
        # --- imagen del mapa por ayuntamiento (guardada en la BD) ---
        "ALTER TABLE clientes ADD COLUMN IF NOT EXISTS mapa_imagen BYTEA",
        "ALTER TABLE clientes ADD COLUMN IF NOT EXISTS mapa_mimetype VARCHAR(60)",
        "ALTER TABLE clientes ADD COLUMN IF NOT EXISTS mapa_updated_at TIMESTAMP",
        "ALTER TABLE clientes ADD COLUMN IF NOT EXISTS cuota_mensual NUMERIC(10,2)",
        "ALTER TABLE clientes ADD COLUMN IF NOT EXISTS logo_imagen BYTEA",
        "ALTER TABLE clientes ADD COLUMN IF NOT EXISTS logo_mimetype VARCHAR(60)",
        "ALTER TABLE clientes ADD COLUMN IF NOT EXISTS logo_updated_at TIMESTAMP",
    ]
    try:
        with engine.begin() as conn:
            for stmt in ddl:
                conn.execute(text(stmt))
    except Exception as exc:  # pragma: no cover - no debe tumbar el arranque
        print(f"[schema] aviso al asegurar columnas: {exc}")


_ensure_schema()


# Zonas del mapa por defecto de Santa Cruz. Es la configuración ORIGINAL de su
# vivero (la misma que el frontend guarda en zonasConfig.js). Se usa SOLO para
# restaurar las zonas de Santa Cruz si se quedara sin ninguna (BD nueva o
# pérdida accidental). NINGÚN otro ayuntamiento se siembra con esto: cada uno
# dibuja las suyas desde cero. Los puntos son aproximados en algunas zonas
# (splits), pensados para reposicionarse con el editor.
_ZONAS_DEFAULT_SANTA_CRUZ = [
    {"id": "zona-1", "apiId": "1", "nombre": "Zona 1", "color": "#F4E2C1", "puntos": "60,1208 440,1013 420,933 585,718 673,684 760,650 935,583 915,403 800,358 325,983"},
    {"id": "zona-2", "apiId": "2", "nombre": "Zona 2", "color": "#E87B69", "puntos": "1035,665 1046,695 1359,515 1571,370 1546,327 1311,468"},
    {"id": "zona-3a", "apiId": "3a", "nombre": "Zona 3 A", "color": "#9FD486", "puntos": "1028,667 1100,615 1076,589 1000,637"},
    {"id": "zona-3b", "apiId": "3b", "nombre": "Zona 3 B", "color": "#7DBE6F", "puntos": "1100,615 1171,573 1160,530 1076,589"},
    {"id": "zona-4a", "apiId": "4a", "nombre": "Zona 4 A", "color": "#F5D547", "puntos": "1366,754 1510,711 1530,741 1623,709 1650,770 1431,831 1336,798"},
    {"id": "zona-4b", "apiId": "4b", "nombre": "Zona 4 B", "color": "#F08A80", "puntos": "1435,829 1655,774 1672,867 1486,919 1412,866"},
    {"id": "zona-5", "apiId": "5", "nombre": "Zona 5", "color": "#F3CF39", "puntos": "920,790 435,1030 425,975 890,740"},
    {"id": "zona-6", "apiId": "6", "nombre": "Zona 6", "color": "#A7D98C", "puntos": "739,1062 705,975 860,915 887,994"},
    {"id": "zona-7", "apiId": "7", "nombre": "Zona 7", "color": "#9ECBE2", "puntos": "871,1163 924,1183 896,1278 584,1183 284,1174 107,1194 678,914 730,1057 816,1029 887,987 866,906 919,878 943,891"},
    {"id": "zona-8", "apiId": "8", "nombre": "Zona 8", "color": "#F3E0BD", "puntos": "1491,661 1335,749 1238,842 1107,1095 1075,1250 1218,1306 1600,1271 1716,1021 1663,1034 1678,874 1452,937 1331,802 1351,754 1524,707 1538,665"},
    {"id": "zona-9a", "apiId": "9a", "nombre": "Zona 9 A", "color": "#F7E85B", "puntos": "1163,576 1240,510 1190,490 1156,544"},
    {"id": "zona-9b", "apiId": "9b", "nombre": "Zona 9 B", "color": "#E8D947", "puntos": "1240,510 1370,420 1320,398 1190,490"},
    {"id": "zona-9c", "apiId": "9c", "nombre": "Zona 9 C", "color": "#D9C835", "puntos": "1370,420 1538,333 1513,263 1320,398"},
    {"id": "zona-10a", "apiId": "10a", "nombre": "Zona 10 A", "color": "#6BAED6", "puntos": "698,978 852,914 836,833 675,915"},
    {"id": "zona-10b", "apiId": "10b", "nombre": "Zona 10 B", "color": "#4E8BC5", "puntos": "935,885 1000,915 920,1190 860,1170"},
    {"id": "zona-11", "apiId": "11", "nombre": "Zona 11", "color": "#E56F61", "puntos": "875,620 550,750 400,980 885,749 900,680"},
    {"id": "zona-12", "apiId": "12", "nombre": "Zona 12", "color": "#C77DBA", "puntos": "1750,150 1950,150 1950,300 1750,300"},
]


def _restaurar_zonas_santa_cruz_si_vacio(db: Session, cliente_id: int) -> None:
    """Restaura las zonas por defecto de Santa Cruz SOLO si no tiene ninguna.

    Idempotente y acotado: si Santa Cruz ya tiene alguna zona, NO se toca (se
    respetan las ediciones del admin). Sirve de red de seguridad ante una
    pérdida accidental de las zonas. Se acota a mano por cliente_id porque el
    conteo y la inserción ocurren en el arranque, con la Session sin ayuntamiento
    activo (sin auto-filtro de tenant.py)."""
    tiene = (
        db.query(ZonaPolygon)
        .filter(ZonaPolygon.cliente_id == cliente_id)
        .execution_options(skip_tenant=True)
        .count()
    )
    if tiene > 0:
        return
    now = datetime.utcnow()
    for idx, z in enumerate(_ZONAS_DEFAULT_SANTA_CRUZ):
        db.add(
            ZonaPolygon(
                id=z["id"],
                cliente_id=cliente_id,
                api_id=z["apiId"],
                nombre=z["nombre"],
                color=z["color"],
                puntos=z["puntos"],
                sort_order=idx,
                updated_at=now,
                updated_by="seed",
            )
        )
    db.commit()
    print(f"[seed] Restauradas {len(_ZONAS_DEFAULT_SANTA_CRUZ)} zonas por defecto de Santa Cruz.")


def _sembrar_roles_cliente(db: Session, cliente_id: int) -> int:
    """Siembra los 7 roles por defecto (matriz del PDF) para un ayuntamiento.
    Idempotente: no hace nada si el ayuntamiento ya tiene roles. Devuelve cuántos
    creó. Debe llamarse con skip_tenant para controlar cliente_id a mano."""
    existentes = (
        db.query(Rol)
        .filter(Rol.cliente_id == cliente_id)
        .execution_options(skip_tenant=True)
        .count()
    )
    if existentes > 0:
        return 0
    creados = 0
    for definicion in permisos_catalogo.roles_por_defecto():
        scope = definicion["scope"]
        db.add(
            Rol(
                cliente_id=cliente_id,
                clave=definicion["clave"],
                nombre=definicion["nombre"],
                es_sistema=True,
                permisos=definicion["permisos"],
                solo_sus_pedidos=scope.get("solo_sus_pedidos", False),
                solo_reposiciones_aprobadas=scope.get("solo_reposiciones_aprobadas", False),
                ocultar_internos=scope.get("ocultar_internos", False),
            )
        )
        creados += 1
    return creados


def _sembrar_roles_todos(db: Session) -> None:
    """Backfill: siembra los roles por defecto en TODOS los ayuntamientos que aún
    no tengan ninguno (p.ej. ayuntamientos creados antes de existir este sistema)."""
    clientes = db.query(Cliente).execution_options(skip_tenant=True).all()
    total = 0
    for c in clientes:
        total += _sembrar_roles_cliente(db, c.id)
    if total:
        db.commit()
        print(f"[seed] Sembrados {total} roles por defecto en ayuntamientos sin roles.")


def _completar_permisos_roles(db: Session) -> None:
    """Backfill: asegura que TODO rol ya sembrado tenga en su matriz las
    funcionalidades NUEVAS del catálogo (las que no existían cuando se sembró).

    - Rol de sistema: la funcionalidad nueva entra con su nivel POR DEFECTO de la
      matriz del PDF (p.ej. admin.pack_complementos = full para admin/manager).
    - Rol personalizado: entra con "none" (el admin decide si lo concede).

    Idempotente: solo escribe los roles que tenían claves de catálogo ausentes.
    Esto mantiene los roles al día según crece el catálogo sin re-sembrar."""
    claves = [f["clave"] for f in permisos_catalogo.FUNCIONALIDADES]
    roles = db.query(Rol).execution_options(skip_tenant=True).all()
    cambiados = 0
    for rol in roles:
        permisos = dict(rol.permisos or {})
        faltan = [k for k in claves if k not in permisos]
        if not faltan:
            continue
        if rol.es_sistema and rol.clave in permisos_catalogo.ROLES_SISTEMA:
            por_defecto = permisos_catalogo.permisos_por_defecto(rol.clave)
        else:
            por_defecto = {}
        for k in faltan:
            permisos[k] = por_defecto.get(k, "none")
        rol.permisos = permisos
        db.add(rol)
        cambiados += 1
    if cambiados:
        db.commit()
        print(f"[seed] Completadas funcionalidades nuevas del catálogo en {cambiados} rol(es).")


def _completar_roles_sistema(db: Session) -> None:
    """Backfill: asegura que cada ayuntamiento tenga TODOS los roles de sistema.

    `_sembrar_roles_cliente` solo siembra ayuntamientos SIN ningún rol, así que un
    rol de sistema NUEVO (p.ej. manager_empresa_externa) no llegaría a los
    ayuntamientos ya sembrados. Esta función crea, por cada ayuntamiento, los
    roles de sistema que le falten, con sus permisos y alcance por defecto.

    Idempotente: solo crea los roles ausentes."""
    clientes = db.query(Cliente).execution_options(skip_tenant=True).all()
    creados = 0
    for c in clientes:
        existentes = {
            clave
            for (clave,) in db.query(Rol.clave)
            .filter(Rol.cliente_id == c.id)
            .execution_options(skip_tenant=True)
            .all()
        }
        for definicion in permisos_catalogo.roles_por_defecto():
            if definicion["clave"] in existentes:
                continue
            scope = definicion["scope"]
            db.add(
                Rol(
                    cliente_id=c.id,
                    clave=definicion["clave"],
                    nombre=definicion["nombre"],
                    es_sistema=True,
                    permisos=definicion["permisos"],
                    solo_sus_pedidos=scope.get("solo_sus_pedidos", False),
                    solo_reposiciones_aprobadas=scope.get("solo_reposiciones_aprobadas", False),
                    ocultar_internos=scope.get("ocultar_internos", False),
                )
            )
            creados += 1
    if creados:
        db.commit()
        print(f"[seed] Creados {creados} rol(es) de sistema nuevos en ayuntamientos existentes.")


def _seed_bootstrap() -> None:
    """Arranque de una BD nueva y vacía: crea el ayuntamiento de Santa Cruz
    (cliente id=1) y, si no existe ningún usuario, un super-admin global y un
    admin_vivero para Santa Cruz. Idempotente: no toca nada si ya hay datos.

    Las credenciales iniciales se pueden fijar por variables de entorno; si no,
    se usan valores por defecto que DEBEN cambiarse tras el primer login.
    """
    import os

    db = SessionLocal()
    try:
        cliente = db.query(Cliente).filter(Cliente.slug == "santa-cruz").first()
        if not cliente:
            cliente = Cliente(
                id=1,
                nombre="Ayuntamiento de Santa Cruz de Tenerife",
                slug="santa-cruz",
                activo=True,
            )
            db.add(cliente)
            db.commit()
            db.refresh(cliente)

        # Red de seguridad: si Santa Cruz se quedó sin zonas, se restauran las
        # suyas por defecto. No afecta a ningún otro ayuntamiento.
        _restaurar_zonas_santa_cruz_si_vacio(db, cliente.id)

        total_users = db.query(Usuario).count()
        if total_users == 0:
            sa_pwd = os.getenv("BOOTSTRAP_SUPERADMIN_PASSWORD", "superadmin1234")
            admin_pwd = os.getenv("BOOTSTRAP_ADMIN_PASSWORD", "admin1234")
            db.add(
                Usuario(
                    username="superadmin",
                    email=os.getenv("BOOTSTRAP_SUPERADMIN_EMAIL"),
                    password_hash=pwd_context.hash(sa_pwd),
                    status="activo",
                    rol="superadmin",
                    cliente_id=None,  # dueño global de la plataforma (ningún ayuntamiento)
                )
            )
            db.add(
                Usuario(
                    username="admin_sct",
                    email=os.getenv("BOOTSTRAP_ADMIN_EMAIL"),
                    password_hash=pwd_context.hash(admin_pwd),
                    status="activo",
                    rol="admin",
                    cliente_id=cliente.id,  # administrador del ayuntamiento de Santa Cruz
                )
            )
            db.commit()
            print(
                "[seed] Usuarios de arranque creados: 'superadmin' (plataforma) y "
                "'admin_sct' (admin de Santa Cruz). Cambia las contraseñas."
            )

        # Siembra los roles por defecto en los ayuntamientos que aún no tengan
        # ninguno (BD nueva y también backfill de ayuntamientos ya existentes).
        _sembrar_roles_todos(db)
        # Crea los roles de sistema NUEVOS (p.ej. manager_empresa_externa) en los
        # ayuntamientos que ya tenían roles y por tanto no se re-siembran.
        _completar_roles_sistema(db)
        # Y completa las funcionalidades NUEVAS del catálogo en los roles ya
        # sembrados (p.ej. admin.pack_complementos para admin/manager).
        _completar_permisos_roles(db)
    except Exception as exc:  # pragma: no cover - no debe tumbar el arranque
        db.rollback()
        print(f"[seed] aviso durante el arranque: {exc}")
    finally:
        db.close()


# NOTA: la llamada a _seed_bootstrap() se hace más abajo, una vez definido
# `pwd_context` (necesita hashear las contraseñas iniciales).

import os as _os_cors
# Orígenes permitidos: localhost (dev) + cualquier subdominio *.railway.app.
# Para un dominio propio, añádelo en la variable EXTRA_CORS_ORIGINS (separados
# por comas), p.ej. "https://viverapp.midominio.com".
_cors_origins = [
    "http://localhost:5173",
    "http://localhost:5476",
    "https://viver-app.com",
    "https://www.viver-app.com",
]
_extra = _os_cors.getenv("EXTRA_CORS_ORIGINS", "")
_cors_origins += [o.strip() for o in _extra.split(",") if o.strip()]

_CORS_REGEX = __import__("re").compile(r"https://.*\.railway\.app")

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_origin_regex=r"https://.*\.railway\.app",
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

logger = logging.getLogger("viverapp")
logging.basicConfig(level=logging.INFO)


def _cors_headers_for(request: Request) -> dict:
    """Cabeceras CORS para una respuesta de error. El CORSMiddleware NO se aplica
    a las respuestas 500 no controladas (van por una capa exterior), así que las
    añadimos a mano para que el navegador pueda LEER el mensaje de error en vez
    de mostrar un 'CORS error' engañoso que oculta la causa real."""
    origin = request.headers.get("origin")
    if not origin:
        return {}
    if origin in _cors_origins or _CORS_REGEX.fullmatch(origin):
        return {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Methods": "*",
            "Access-Control-Allow-Headers": "*",
            "Vary": "Origin",
        }
    return {}


# Cuando un endpoint crashea con una excepción no controlada, FastAPI devuelve
# un 500 cuyo cuerpo NO pasa por el CORSMiddleware. Este handler registra el
# traceback completo en los logs de Railway y devuelve un JSON con detalle útil
# AL QUE le añadimos las cabeceras CORS a mano, para que el frontend muestre el
# error real al usuario en lugar de un net::ERR_FAILED.
@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.error(
        "[unhandled] %s %s\n%s",
        request.method,
        request.url.path,
        traceback.format_exc(),
    )
    return JSONResponse(
        status_code=500,
        content={
            "detail": f"Error interno: {type(exc).__name__}: {str(exc)[:300]}",
        },
        headers=_cors_headers_for(request),
    )

# =============================
# CONFIG AUTH
# =============================
import os as _os
# En producción (Railway) define SECRET_KEY como variable de entorno. El valor
# por defecto es SOLO para desarrollo local.
SECRET_KEY = _os.getenv("SECRET_KEY", "dev-secret-key-viverapp-CAMBIAR")
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 12

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# Ya tenemos `pwd_context`: sembramos la BD (Santa Cruz + usuarios de arranque).
_seed_bootstrap()


# =============================
# DB
# =============================
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# =============================
# SCHEMAS AUTH
# =============================
class LoginRequest(BaseModel):
    username: str
    password: str


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: dict


# =============================
# SCHEMAS PEDIDOS
# =============================
class PedidoItemCreate(BaseModel):
    producto_id: int
    tamano: str
    cantidad: float
    # Destino de esta línea (pedidos con varios destinos). Si es None se usa el
    # destino a nivel de pedido.
    distrito_destino: Optional[str] = None
    barrio_destino: Optional[str] = None
    direccion_destino: Optional[str] = None


class PedidoCreate(BaseModel):
    items: list[PedidoItemCreate]
    nota: Optional[str] = None
    distrito_destino: Optional[str] = None
    barrio_destino: Optional[str] = None
    direccion_destino: Optional[str] = None
    tipo: Optional[str] = "salida"


# =============================
# SCHEMAS MOVIMIENTOS
# =============================
class MovimientoCreate(BaseModel):
    pedido_id: Optional[int] = None
    pedido_item_id: Optional[int] = None
    uuid_lote: Optional[str] = None

    producto_id: int
    cantidad: float
    origen_tipo: str
    destino_tipo: str

    zona_origen: Optional[str] = None
    zona_destino: Optional[str] = None

    tamano_origen: Optional[str] = None
    tamano_destino: Optional[str] = None

    distrito_destino: Optional[str] = None
    barrio_destino: Optional[str] = None
    direccion_destino: Optional[str] = None
    cp_destino: Optional[str] = None

    nota: Optional[str] = None

    # 🔥 NUEVO
    observaciones: Optional[str] = None
    es_prestamo: bool = False
    es_devolucion: bool = False
    prestamo_referencia_id: Optional[int] = None
    fecha_disponibilidad: Optional[date] = None
    # Fecha/hora del movimiento. Si no se envía, se usa el momento actual.
    # Permite registrar a posteriori un movimiento que ocurrió en otra fecha.
    fecha_movimiento: Optional[datetime] = None

class MovimientoOut(BaseModel):
    id: int
    pedido_id: Optional[int] = None
    pedido_item_id: Optional[int] = None
    uuid_lote: Optional[str] = None
    producto_id: int
    cantidad: float
    tipo_movimiento: str
    origen_tipo: str
    destino_tipo: str
    zona_origen: Optional[str] = None
    zona_destino: Optional[str] = None
    tamano_origen: Optional[str] = None
    tamano_destino: Optional[str] = None
    distrito_destino: Optional[str] = None
    barrio_destino: Optional[str] = None
    direccion_destino: Optional[str] = None
    cp_destino: Optional[str] = None
    created_by: Optional[str] = None
    fecha_movimiento: datetime
    fecha_caducidad: Optional[date] = None
    dias_caducidad_aplicados: Optional[int] = None
    fecha_disponibilidad: Optional[date] = None

    class Config:
        from_attributes = True


# =============================
# HELPERS AUTH
# =============================
def create_access_token(data: dict, expires_delta: Optional[timedelta] = None):
    to_encode = data.copy()
    expire = datetime.utcnow() + (expires_delta or timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES))
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


def verify_password(plain_password: str, password_hash: str) -> bool:
    try:
        if not password_hash or not str(password_hash).strip():
            return False
        return pwd_context.verify(plain_password, password_hash)
    except Exception:
        return False


MAX_FAILED_LOGIN_ATTEMPTS = 3


@app.post("/auth/login", response_model=LoginResponse)
def auth_login(payload: LoginRequest, db: Session = Depends(get_db)):
    # El username es case-insensitive (medina, Medina y MEDINA son el mismo).
    # La contraseña SIGUE siendo case-sensitive — esa es la parte segura.
    username_lookup = (payload.username or "").strip().lower()
    user = (
        db.query(Usuario)
        .filter(func.lower(Usuario.username) == username_lookup)
        .first()
    )

    if not user:
        # Mensaje genérico para no filtrar si el usuario existe o no.
        raise HTTPException(status_code=401, detail="Credenciales inválidas")

    status_norm = (user.status or "").strip().lower()

    if status_norm == "bloqueado":
        raise HTTPException(
            status_code=403,
            detail="Cuenta bloqueada por intentos fallidos. Contacta con un administrador.",
        )

    if status_norm == "pendiente":
        raise HTTPException(
            status_code=403,
            detail="Cuenta pendiente de activación. Revisa tu email.",
        )

    if status_norm and status_norm != "activo":
        raise HTTPException(status_code=403, detail="Usuario inactivo")

    password_hash = getattr(user, "password_hash", None)

    if not verify_password(payload.password, password_hash):
        # Incrementar contador de fallos y bloquear si llegamos al límite.
        current_failures = (user.failed_login_attempts or 0) + 1
        user.failed_login_attempts = current_failures
        if current_failures >= MAX_FAILED_LOGIN_ATTEMPTS:
            user.status = "bloqueado"
        db.add(user)
        db.commit()

        if current_failures >= MAX_FAILED_LOGIN_ATTEMPTS:
            raise HTTPException(
                status_code=403,
                detail=(
                    "Cuenta bloqueada por superar el número máximo de intentos. "
                    "Contacta con un administrador."
                ),
            )
        raise HTTPException(status_code=401, detail="Credenciales inválidas")

    # Login correcto: reseteamos el contador de fallos.
    if user.failed_login_attempts:
        user.failed_login_attempts = 0
        db.add(user)
        db.commit()

    access_token = create_access_token({"sub": user.username})

    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "username": user.username,
            "email": user.email,
            "rol": user.rol,
            "status": user.status,
            "cliente_id": user.cliente_id,
        },
    }


# Rol GLOBAL de plataforma ("superadmin"): dueño de la SaaS, no está atado a
# ningún ayuntamiento (cliente_id NULL). Ve todos los ayuntamientos, elige uno
# con X-Cliente-Id, y administra la plataforma (enrollment, estadísticas…).
# `admin` y `admin_vivero`, en cambio, SÍ pertenecen a un ayuntamiento.
ROL_ADMIN_GLOBAL = "superadmin"


def get_current_user(
    authorization: Optional[str] = Header(default=None),
    x_cliente_id: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="No autenticado")

    token = authorization.split(" ", 1)[1].strip()

    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        username = payload.get("sub")
        if not username:
            raise HTTPException(status_code=401, detail="Token inválido")
    except JWTError:
        raise HTTPException(status_code=401, detail="Token inválido")

    # OJO: en este punto la Session aún no tiene cliente_id activo, así que la
    # búsqueda del usuario NO está filtrada por ayuntamiento (username es único
    # global). Justo después fijamos el ayuntamiento activo de la petición.
    user = db.query(Usuario).filter(Usuario.username == username).first()
    if not user:
        raise HTTPException(status_code=401, detail="Usuario no encontrado")

    # --- Resolución del ayuntamiento activo para el resto de la petición ---
    rol = (user.rol or "").strip().lower()
    if rol == ROL_ADMIN_GLOBAL:
        # El super-admin global elige el ayuntamiento con la cabecera
        # X-Cliente-Id. Si no manda ninguna, opera sin filtro (ve todos).
        active_cid = None
        if x_cliente_id is not None and str(x_cliente_id).strip() != "":
            try:
                active_cid = int(x_cliente_id)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="X-Cliente-Id inválido")
    else:
        # Cualquier otro rol queda atado SIEMPRE a su propio ayuntamiento,
        # ignorando cualquier X-Cliente-Id que intente enviar el cliente.
        active_cid = user.cliente_id
        if active_cid is None:
            raise HTTPException(
                status_code=403,
                detail="Tu usuario no está asociado a ningún ayuntamiento.",
            )

    set_session_cliente(db, active_cid)
    return user


# Métodos HTTP de solo lectura: el rol "observador" puede usarlos en cualquier
# endpoint, pero nunca los de escritura.
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def require_roles(roles: list[str]):
    allowed = {r.lower() for r in roles}
    # Jerarquía de administración: donde se permita `admin`, también entran
    # `admin_vivero` (admin del vivero, subconjunto) y `superadmin` (plataforma,
    # que puede hacer todo lo que un admin hace). Todos quedan acotados por el
    # aislamiento de tenant.py; los endpoints SOLO-plataforma usan
    # `require_global_admin`.
    if "admin" in allowed:
        allowed.add("admin_vivero")
        allowed.add("superadmin")

    def _dep(request: Request, current_user: Usuario = Depends(get_current_user)):
        rol = (current_user.rol or "").strip().lower()
        # Rol OBSERVADOR: solo lectura GLOBAL. Puede LEER cualquier endpoint
        # protegido por require_roles (aunque su rol no esté en la lista), pero
        # el backend le bloquea toda escritura (POST/PUT/PATCH/DELETE). Es la
        # garantía real; el frontend solo oculta los botones por comodidad.
        if rol == "observador":
            if request.method in _SAFE_METHODS:
                return current_user
            raise HTTPException(
                status_code=403,
                detail="El rol observador es de solo lectura: no puede realizar cambios.",
            )
        if rol not in allowed:
            raise HTTPException(status_code=403, detail="Sin permisos")
        return current_user

    return _dep


def require_global_admin():
    """Solo el `superadmin` (dueño de la plataforma, cliente_id NULL). Para
    herramientas globales cross-tenant: enrollment de ayuntamientos,
    estadísticas de plataforma, copia de seguridad y configuración de correo.
    Ni `admin` ni `admin_vivero` entran aquí."""

    def _dep(current_user: Usuario = Depends(get_current_user)):
        rol = (current_user.rol or "").strip().lower()
        if rol != ROL_ADMIN_GLOBAL:
            raise HTTPException(status_code=403, detail="Solo el superadmin de la plataforma")
        return current_user

    return _dep


# =============================
# RESOLUCIÓN DE PERMISOS (RBAC dinámico por ayuntamiento)
# =============================
_SCOPE_FALSE = {flag: False for flag in permisos_catalogo.SCOPE_FLAGS}


def _rol_efectivo_clave(rol: Optional[str]) -> str:
    """`admin_vivero` se comporta como `admin` (mismo juego de permisos)."""
    r = (rol or "").strip().lower()
    return "admin" if r == "admin_vivero" else r


def _cargar_rol(db: Session, cliente_id: Optional[int], rol_clave: str) -> Optional[Rol]:
    if cliente_id is None or not rol_clave:
        return None
    return (
        db.query(Rol)
        .filter(Rol.cliente_id == cliente_id, Rol.clave == rol_clave)
        .execution_options(skip_tenant=True)
        .first()
    )


def permisos_efectivos(db: Session, user: Usuario) -> tuple[dict, dict, bool]:
    """Devuelve (permisos, scope, es_superadmin) para el usuario.

    - superadmin: god-mode global, permisos vacíos (se resuelven con el flag) y
      scope sin restricciones.
    - resto: carga el Rol de SU ayuntamiento por la clave de su rol.
    """
    rol = (user.rol or "").strip().lower()
    if rol == ROL_ADMIN_GLOBAL:
        return ({}, dict(_SCOPE_FALSE), True)
    row = _cargar_rol(db, user.cliente_id, _rol_efectivo_clave(rol))
    if row is None:
        return ({}, dict(_SCOPE_FALSE), False)
    scope = {
        "solo_sus_pedidos": bool(row.solo_sus_pedidos),
        "solo_reposiciones_aprobadas": bool(row.solo_reposiciones_aprobadas),
        "ocultar_internos": bool(row.ocultar_internos),
    }
    return (dict(row.permisos or {}), scope, False)


def tiene_permiso(permisos: dict, es_superadmin: bool, func: str, *, escribir: bool) -> bool:
    """¿Concede la matriz acceso a `func`? `escribir=True` exige nivel 'full';
    `escribir=False` (lectura) acepta 'read' o 'full'. superadmin siempre sí."""
    if es_superadmin:
        return True
    nivel = (permisos or {}).get(func, "none")
    if nivel == "full":
        return True
    if nivel == "read" and not escribir:
        return True
    return False


def require_permiso_any(funcs: list[str], *, escribir: bool = True):
    """Como require_permiso pero pasa si el rol tiene CUALQUIERA de `funcs`.
    Útil para acciones que pueden iniciar tanto el solicitante como el
    responsable (p.ej. cancelar una modificación)."""

    def _dep(current_user: Usuario = Depends(get_current_user), db: Session = Depends(get_db)):
        permisos, _scope, es_super = permisos_efectivos(db, current_user)
        if any(tiene_permiso(permisos, es_super, f, escribir=escribir) for f in funcs):
            return current_user
        raise HTTPException(status_code=403, detail="Sin permisos para esta acción.")

    return _dep


def require_permiso(func: str, *, escribir: bool = True):
    """Dependencia FastAPI que exige el permiso `func` sobre la matriz del rol.

    `escribir=True` (por defecto) exige acceso completo; `escribir=False` acepta
    también 'solo lectura'. El `superadmin` pasa siempre. El rol `observador`, si
    la funcionalidad le concede 'read', puede usar métodos seguros pero nunca
    escribir (lo garantiza el nivel 'read' + `escribir`)."""

    def _dep(current_user: Usuario = Depends(get_current_user), db: Session = Depends(get_db)):
        permisos, _scope, es_super = permisos_efectivos(db, current_user)
        if tiene_permiso(permisos, es_super, func, escribir=escribir):
            return current_user
        raise HTTPException(status_code=403, detail="Sin permisos para esta acción.")

    return _dep


# =============================
# HELPERS
# =============================
def _norm_str(value: Optional[str]) -> str:
    return (value or "").strip().lower()


def _norm_tam(value: Optional[str]) -> str:
    """Normaliza el tamaño/formato para comparar (sin mayúsculas/espacios).
    'M30' histórico se trata como 'M35'."""
    raw = (value or "").strip().lower()
    if raw == "m30":
        return "m35"
    return raw


def _norm_txt(value: Optional[str]) -> str:
    """Minúsculas y sin acentos, para comparar categorías/subcategorías."""
    s = unicodedata.normalize("NFD", str(value or ""))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return s.strip().lower()


def _tamano_disponible_planta(categoria, subcategoria, tamano) -> bool:
    """Reglas de disponibilidad por tamaño de maceta para PLANTAS:
      - Semillero: nunca cuenta (aún no disponible).
      - Arbusto: solo M20 o M35.
      - Árbol y Palmera: solo M35.
      - Resto de plantas: M12, M20 o M35 (nunca semillero).
    No aplica a productos que no sean plantas (devuelve True)."""
    if _norm_txt(categoria) not in ("planta", "plantas"):
        return True
    t = _norm_tam(tamano)  # minúsculas, m30→m35
    if t in ("", "semillero"):
        return False
    sub = _norm_txt(subcategoria)
    if sub == "arbusto":
        return t in ("m20", "m35")
    if sub in ("arbol", "palmera"):
        return t == "m35"
    return t in ("m12", "m20", "m35")

def safeArray(x):
    return x if isinstance(x, list) else []
    
    
def _unique_preserve_order(values: list[str]) -> list[str]:
    seen = set()
    out = []
    for value in values:
        v = (value or "").strip()
        if not v or v in seen:
            continue
        seen.add(v)
        out.append(v)
    return out


def _join_uuid_lotes(values: list[str]) -> Optional[str]:
    uuids = _unique_preserve_order(values)
    return ",".join(uuids) if uuids else None


def _tipo_movimiento(origen_tipo: str, destino_tipo: str) -> str:
    origen = _norm_str(origen_tipo)
    destino = _norm_str(destino_tipo)

    if origen != "vivero" and destino == "vivero":
        return "entrada"
    if origen == "vivero" and destino == "vivero":
        return "traslado_interno"
    if origen == "vivero" and destino != "vivero":
        return "salida"
    return "movimiento"


def _tamano_aplicable_para_caducidad(payload: MovimientoCreate) -> Optional[str]:
    destino = _norm_str(payload.destino_tipo)
    if destino == "vivero":
        return (payload.tamano_destino or "").strip() or None
    return None


def _buscar_regla_caducidad(
    db: Session,
    categoria: Optional[str],
    subcategoria: Optional[str],
    tamano: Optional[str],
) -> Optional[CaducidadConfig]:
    categoria = (categoria or "").strip()
    subcategoria = (subcategoria or "").strip()
    tamano = (tamano or "").strip()

    if not categoria:
        return None

    base = db.query(CaducidadConfig).filter(CaducidadConfig.activo == True).filter(
        func.lower(CaducidadConfig.categoria) == categoria.lower()
    )

    # 1. Exact match (categoria + subcategoria + tamano) — si están todos
    if subcategoria and tamano:
        regla = (
            base
            .filter(func.lower(CaducidadConfig.subcategoria) == subcategoria.lower())
            .filter(func.lower(CaducidadConfig.tamano) == tamano.lower())
            .first()
        )
        if regla:
            return regla

    # 2. categoria + tamano, subcategoria = NULL (comodín)
    if tamano:
        regla = (
            base
            .filter(CaducidadConfig.subcategoria.is_(None))
            .filter(func.lower(CaducidadConfig.tamano) == tamano.lower())
            .first()
        )
        if regla:
            return regla

    # 3. categoria + subcategoria, tamano = NULL
    if subcategoria:
        regla = (
            base
            .filter(func.lower(CaducidadConfig.subcategoria) == subcategoria.lower())
            .filter(CaducidadConfig.tamano.is_(None))
            .first()
        )
        if regla:
            return regla

    # 4. Solo categoria (subcategoria y tamano = NULL)
    regla = (
        base
        .filter(CaducidadConfig.subcategoria.is_(None))
        .filter(CaducidadConfig.tamano.is_(None))
        .first()
    )
    return regla


def _calcular_fecha_caducidad(
    db: Session,
    producto: Producto,
    tamano: Optional[str],
    fecha_base: datetime,
) -> tuple[Optional[date], Optional[int]]:
    regla = _buscar_regla_caducidad(
        db=db,
        categoria=getattr(producto, "categoria", None),
        subcategoria=getattr(producto, "subcategoria", None),
        tamano=tamano,
    )

    if not regla or regla.dias_caducidad is None:
        return None, None

    dias = int(regla.dias_caducidad)
    fecha = (fecha_base.date() + timedelta(days=dias))
    return fecha, dias


def _get_fecha_caducidad_actual_lote(
    db: Session,
    uuid_lote: str,
    producto_id: int,
    zona: Optional[str],
    tamano: Optional[str],
) -> Optional[date]:
    if not uuid_lote:
        return None

    row = (
        db.query(Movimiento)
        .join(MovimientoLoteDetalle, MovimientoLoteDetalle.movimiento_id == Movimiento.id)
        .filter(MovimientoLoteDetalle.uuid_lote == uuid_lote)
        .filter(MovimientoLoteDetalle.producto_id == producto_id)
        .filter(MovimientoLoteDetalle.zona_destino == zona)
        .filter(MovimientoLoteDetalle.tamano_destino == tamano)
        .filter(Movimiento.fecha_caducidad.isnot(None))
        .order_by(Movimiento.fecha_movimiento.desc(), Movimiento.id.desc())
        .first()
    )

    return getattr(row, "fecha_caducidad", None) if row else None


def _disponible_filter():
    hoy = datetime.utcnow().date()
    return or_(
        InventarioLote.fecha_disponibilidad.is_(None),
        InventarioLote.fecha_disponibilidad <= hoy,
    )


def _stock_total_producto(db: Session, producto_id: int) -> int:
    rows = (
        db.query(InventarioLote)
        .filter(InventarioLote.producto_id == producto_id)
        .filter(_disponible_filter())
        .all()
    )
    return sum(float(r.cantidad_disponible or 0) for r in rows)


def _stock_en_zona_tamano(
    db: Session,
    producto_id: int,
    zona: Optional[str],
    tamano: Optional[str],
    include_no_disponibles: bool = False,
) -> int:
    # Comparamos zona y tamaño NORMALIZADOS en Python (no con `==` exacto en
    # SQL): la grafía guardada puede variar ("11" vs "zona-11", "M20" vs "m20"),
    # y un `==` exacto devolvía 0 aunque hubiera stock.
    q = db.query(InventarioLote).filter(InventarioLote.producto_id == producto_id)
    if not include_no_disponibles:
        q = q.filter(_disponible_filter())
    rows = q.all()
    zn = _normalize_zona_id(zona or "")
    tn = _norm_tam(tamano or "")
    total = 0.0
    for r in rows:
        if _normalize_zona_id(getattr(r, "zona", None) or "") != zn:
            continue
        if _norm_tam(getattr(r, "tamano", None) or "") != tn:
            continue
        total += float(r.cantidad_disponible or 0)
    return total


def _stock_por_tamano_producto(db: Session, producto_id: int) -> dict:
    rows = (
        db.query(InventarioLote)
        .filter(
            InventarioLote.producto_id == producto_id,
            InventarioLote.cantidad_disponible > 0,
        )
        .filter(_disponible_filter())
        .all()
    )

    out = {}
    for r in rows:
        tam = (r.tamano or "").strip()
        if not tam:
            continue
        out[tam] = out.get(tam, 0) + float(r.cantidad_disponible or 0)

    return out


def _stock_total_producto_tamano(db: Session, producto_id: int, tamano: str) -> int:
    rows = (
        db.query(InventarioLote)
        .filter(
            InventarioLote.producto_id == producto_id,
            InventarioLote.tamano == tamano,
            InventarioLote.cantidad_disponible > 0,
        )
        .filter(_disponible_filter())
        .all()
    )
    return sum(float(r.cantidad_disponible or 0) for r in rows)


def _transicionar_pedidos_caducados(db: Session) -> int:
    """
    Marca como CADUCADO todos los pedidos cuya fecha_caducidad ya pasó
    y que todavía estén vivos (RESERVA / APROBADO_PARCIAL / APROBADO).
    Devuelve el número afectado.
    """
    hoy = datetime.utcnow().date()
    q = (
        db.query(Pedido)
        .filter(Pedido.fecha_caducidad.isnot(None))
        .filter(Pedido.fecha_caducidad < hoy)
        .filter(func.upper(Pedido.estado).in_(["RESERVA", "APROBADO_PARCIAL", "APROBADO"]))
    )
    vencidos = q.all()
    for p in vencidos:
        p.estado = "CADUCADO"
    if vencidos:
        db.commit()
    return len(vencidos)


def _asegurar_no_caducado(pedido: Pedido, db: Session) -> None:
    """Si el pedido ha pasado su fecha_caducidad y sigue vivo, lo cierra como CADUCADO y lanza 400."""
    if pedido is None or pedido.fecha_caducidad is None:
        return
    hoy = datetime.utcnow().date()
    estado_norm = (pedido.estado or "").upper()
    if pedido.fecha_caducidad < hoy and estado_norm in ("RESERVA", "APROBADO_PARCIAL", "APROBADO"):
        pedido.estado = "CADUCADO"
        db.commit()
        raise HTTPException(
            status_code=400,
            detail="El pedido ha caducado. Ya no se puede modificar ni aprobar.",
        )


def _item_estado(item: PedidoItem) -> str:
    """Per-item state, normalised to upper-case.  Defaults to RESERVA when
    the column is absent (e.g. brand new code reading legacy data before
    the migration runs)."""
    raw = getattr(item, "estado_item", None) or "RESERVA"
    return str(raw).strip().upper() or "RESERVA"


def _pedido_totalmente_servido(pedido: Pedido) -> bool:
    """True si TODAS las líneas servibles (no denegadas) del pedido están
    servidas por completo y al menos una se ha servido. Las líneas RESERVA
    (pendientes de decidir) tienen cantidad_servida 0, así que impiden el True
    hasta que se decidan. Es el mismo criterio que usa crear_movimiento."""
    servibles = [it for it in (pedido.items or []) if _item_estado(it) != "DENEGADO"]
    if not servibles:
        return False
    algo_servido = any(float(getattr(it, "cantidad_servida", 0) or 0) > 0 for it in servibles)
    todas = all(
        float(getattr(it, "cantidad_servida", 0) or 0) >= float(getattr(it, "cantidad", 0) or 0)
        for it in servibles
    )
    return algo_servido and todas


def _transicionar_pedidos_servidos(db: Session) -> int:
    """Marca como SERVIDO los pedidos APROBADO/APROBADO_PARCIAL cuyas líneas
    aprobadas ya están todas servidas. Repara pedidos que quedaron 'colgados'
    en APROBADO_PARCIAL (p.ej. servidos antes de existir esta transición) y que
    de otro modo no mostrarían líneas pendientes pero tampoco estado SERVIDO."""
    candidatos = (
        db.query(Pedido)
        .options(selectinload(Pedido.items))
        .filter(func.upper(Pedido.estado).in_(["APROBADO", "APROBADO_PARCIAL"]))
        .all()
    )
    afectados = 0
    for p in candidatos:
        if _pedido_totalmente_servido(p):
            p.estado = "SERVIDO"
            if hasattr(p, "served_at") and not getattr(p, "served_at", None):
                p.served_at = datetime.utcnow()
            afectados += 1
    if afectados:
        db.commit()
    return afectados


# =============================
# RESERVA DE STOCK (derivada)
# =============================
# El stock "reservado" se calcula a partir de los pedidos de SALIDA vivos, sin
# columnas nuevas: cada línea no denegada y aún no servida del todo mantiene
# reservada su cantidad pendiente. Así el ciclo es automático:
#   - crear pedido      → línea RESERVA      → reservado
#   - denegar línea     → estado DENEGADO    → liberado
#   - aprobar           → estado APROBADO    → sigue reservado
#   - servir (recoger)  → cantidad_servida ↑ → reservado ↓ (y el stock real baja
#                          con el movimiento, así "disponible" queda consistente)
#   - caducar pedido    → estado CADUCADO    → liberado
# disponible = stock_real − reservado.
def _reservas_por_producto_tamano(db: Session, exclude_pedido_id: Optional[int] = None) -> dict:
    """Devuelve {(producto_id, tamaño_normalizado): cantidad_reservada}."""
    hoy = datetime.utcnow().date()
    pedidos = (
        db.query(Pedido)
        # LAS LÍNEAS, EN LA MISMA CONSULTA.
        #
        # `Pedido.items` es una relación perezosa, así que el bucle de abajo
        # dispara un SELECT por cada pedido vivo. Medido con un contador de
        # sentencias sobre una sesión y una base limpias: **34 consultas para
        # listar 30 productos**, cuando el docstring de `get_productos` promete
        # tres «independientemente del número de productos». Con esta línea, 5.
        #
        # No se nota con datos de juguete. En un vivero con doscientos pedidos
        # abiertos son doscientos viajes a la base de datos cada vez que alguien
        # abre Productos — y la columna Reservado hace que esa pantalla se abra
        # mucho más.
        .options(selectinload(Pedido.items))
        .filter(func.lower(Pedido.tipo) == "salida")
        .filter(func.upper(Pedido.estado).in_(["RESERVA", "APROBADO", "APROBADO_PARCIAL"]))
        .filter(or_(Pedido.fecha_caducidad.is_(None), Pedido.fecha_caducidad >= hoy))
        .all()
    )
    out: dict = {}
    for p in pedidos:
        if exclude_pedido_id is not None and int(getattr(p, "id", 0) or 0) == int(exclude_pedido_id):
            continue
        for it in (getattr(p, "items", None) or []):
            if _item_estado(it) == "DENEGADO":
                continue
            pend = float(getattr(it, "cantidad", 0) or 0) - float(getattr(it, "cantidad_servida", 0) or 0)
            if pend <= 0:
                continue
            key = (int(getattr(it, "producto_id", 0) or 0), _norm_tam(getattr(it, "tamano", None)))
            out[key] = out.get(key, 0.0) + pend
    return out


def _reservado_producto_tamano(db: Session, producto_id: int, tamano: str, exclude_pedido_id: Optional[int] = None) -> float:
    m = _reservas_por_producto_tamano(db, exclude_pedido_id=exclude_pedido_id)
    return m.get((int(producto_id), _norm_tam(tamano)), 0.0)


def recompute_pedido_estado(pedido: Pedido) -> str:
    """
    Derive the pedido's aggregate state from its items' `estado_item` values.

    The caller still owns terminal states (SERVIDO / CANCELADO / CADUCADO) —
    we only recompute within the RESERVA / APROBADO_PARCIAL / APROBADO /
    DENEGADO continuum:

      • Any item RESERVA  AND no item APROBADO   → pedido = RESERVA
        (nothing serviceable yet — keep in approvals queue, hide from proveedor)
      • Any item RESERVA  AND ≥1 item APROBADO   → pedido = APROBADO_PARCIAL
        (proveedor can start serving the approved ones; manager still needs
        to decide the rest)
      • No item RESERVA  AND ≥1 item APROBADO    → pedido = APROBADO
      • All items DENEGADO                       → pedido = DENEGADO
      • No items                                 → leave estado unchanged.

    The function mutates `pedido.estado` in place and returns the new value.
    The caller is responsible for `db.commit()`.
    """
    terminal = {"SERVIDO", "CANCELADO", "CADUCADO"}
    current = (pedido.estado or "").upper()
    if current in terminal:
        return current

    items = getattr(pedido, "items", None) or []
    if not items:
        return current

    has_reserva  = any(_item_estado(it) == "RESERVA"  for it in items)
    has_approved = any(_item_estado(it) == "APROBADO" for it in items)
    has_denegado = any(_item_estado(it) == "DENEGADO" for it in items)

    # APROBADO_PARCIAL means: at least one APROBADO line co-exists with at
    # least one non-APROBADO line (RESERVA or DENEGADO).  Two flavours:
    #   - APROBADO + RESERVA  → legacy partial (pre-atomic-decision flow)
    #   - APROBADO + DENEGADO → new partial (manager rejected some lines)
    if has_approved and (has_reserva or has_denegado):
        new_state = "APROBADO_PARCIAL"
    elif has_approved:
        new_state = "APROBADO"
    elif has_reserva:
        new_state = "RESERVA"
    else:
        new_state = "DENEGADO"

    pedido.estado = new_state
    return new_state


# Convenience: states where the pedido is still partly or fully serviceable
# by a proveedor / external company.  APROBADO_PARCIAL is intentionally
# included so the partial-approval workflow actually delivers value: the
# proveedor sees the pedido as soon as ANY of its items has been approved.
SERVICEABLE_STATES = ("APROBADO", "APROBADO_PARCIAL", "SERVIDO")

# States where the manager can still take aprobar/denegar actions on items
# (there are still RESERVA items to decide).
DECIDABLE_STATES   = ("RESERVA", "APROBADO_PARCIAL")


# ───────────────────────────────────────────────────────────────────────────
# Email notification helpers
# ───────────────────────────────────────────────────────────────────────────
def _emails_by_role(db: Session, *roles: str) -> list[str]:
    """Return all distinct, non-empty emails for users with one of the given roles."""
    if not roles:
        return []
    rows = (
        db.query(Usuario.email)
        .filter(func.lower(Usuario.rol).in_([r.lower() for r in roles]))
        .filter(Usuario.email.isnot(None))
        .all()
    )
    seen, out = set(), []
    for (e,) in rows:
        e = (e or "").strip()
        if not e:
            continue
        k = e.lower()
        if k in seen:
            continue
        seen.add(k)
        out.append(e)
    return out


def _email_of_user(db: Session, username: str) -> Optional[str]:
    if not username:
        return None
    u = db.query(Usuario).filter(Usuario.username == username).first()
    return (u.email or "").strip() if u and u.email else None


def _safe_notify(label: str, fn, **kwargs) -> None:
    """Run an email-send function in a guarded try/except.  Email failures
    must NEVER break the underlying pedido transaction — they're a
    secondary effect."""
    try:
        fn(**kwargs)
    except Exception as exc:  # noqa: BLE001
        # Log to stdout so Railway captures it.  We deliberately swallow.
        print(f"[email] WARN {label} failed: {exc}", flush=True)


def _pdf_silencioso(pedido, viewer_role: Optional[str] = None) -> Optional[bytes]:
    """Generate the PDF for the given pedido, returning None on any error
    so a broken PDF doesn't take down the rest of the notification."""
    try:
        return generar_pdf_pedido(pedido, viewer_role=viewer_role)
    except Exception as exc:  # noqa: BLE001
        print(f"[email] WARN PDF generation failed for pedido {getattr(pedido, 'id', '?')}: {exc}", flush=True)
        return None


def _users_without_email(db: Session, *roles: str) -> list[str]:
    """Return usernames of users that have one of the given roles but no
    email registered.  Used to surface 'X usuarios no recibirán aviso'
    warnings in the API response."""
    if not roles:
        return []
    rows = (
        db.query(Usuario.username)
        .filter(func.lower(Usuario.rol).in_([r.lower() for r in roles]))
        .filter((Usuario.email.is_(None)) | (func.length(func.trim(Usuario.email)) == 0))
        .all()
    )
    return [u for (u,) in rows if u]


def _notificar_pedido_creado(db: Session, pedido: Pedido) -> list[str]:
    """Pedido recién creado → email a managers con PDF adjunto.
    Devuelve una lista de avisos (recipients sin email)."""
    warnings: list[str] = []
    managers = _emails_by_role(db, "manager")
    missing = _users_without_email(db, "manager")
    if missing:
        warnings.append(
            f"{len(missing)} manager(s) sin email registrado no recibirán el aviso: "
            + ", ".join(missing)
        )
    if not managers:
        # Diferencia entre 'no hay managers' y 'los hay pero sin email'.
        any_manager = (
            db.query(Usuario)
            .filter(func.lower(Usuario.rol) == "manager")
            .first()
        )
        if not any_manager:
            warnings.append("No hay ningún usuario con rol manager — nadie recibirá el aviso del pedido nuevo.")
        # Si hay managers pero todos sin email, el warning ya está cubierto arriba.
        return warnings

    pdf = _pdf_silencioso(pedido)
    _safe_notify(
        "pedido_creado_a_manager",
        email_service.send_pedido_creado_a_manager,
        recipients=managers,
        pedido=pedido,
        pdf_bytes=pdf,
    )
    return warnings


def _notificar_pedido_decidido(db: Session, pedido: Pedido) -> list[str]:
    """Pedido decidido (aprobar/denegar/decidir) → notificar a:
       - solicitante (con PDF general)
       - técnicos del vivero (FYI, con PDF general)
       - proveedor (solo reposición y solo si hay items aprobados — PDF
         filtrado a sus líneas).
    Devuelve una lista de avisos para recipients sin email registrado.
    """
    warnings: list[str] = []
    estado = (getattr(pedido, "estado", "") or "").upper()
    tipo = (getattr(pedido, "tipo", "") or "salida").strip().lower()

    pdf_general = _pdf_silencioso(pedido)

    # --- Solicitante -----------------------------------------------------
    solicitante_username = (getattr(pedido, "solicitante_username", "") or "").strip()
    solicitante_email = _email_of_user(db, solicitante_username) if solicitante_username else None
    if solicitante_username and not solicitante_email:
        warnings.append(
            f"El solicitante '{solicitante_username}' no tiene email registrado — "
            "no se le pudo notificar la decisión."
        )
    if solicitante_email:
        _safe_notify(
            "pedido_decidido_a_solicitante",
            email_service.send_pedido_decidido_a_solicitante,
            recipients=[solicitante_email],
            pedido=pedido,
            pdf_bytes=pdf_general,
        )

    # --- Técnicos del vivero --------------------------------------------
    tecnicos = _emails_by_role(db, "tecnico", "gestor_vivero")
    tecnicos_sin_email = _users_without_email(db, "tecnico", "gestor_vivero")
    if tecnicos_sin_email:
        warnings.append(
            f"{len(tecnicos_sin_email)} técnico(s) sin email registrado no recibirán el FYI: "
            + ", ".join(tecnicos_sin_email)
        )
    # Evita mandarse a sí mismo si el solicitante también es técnico.
    if solicitante_email:
        tecnicos = [e for e in tecnicos if e.lower() != solicitante_email.lower()]
    if tecnicos:
        _safe_notify(
            "pedido_decidido_a_tecnico",
            email_service.send_pedido_decidido_a_tecnico,
            recipients=tecnicos,
            pedido=pedido,
            pdf_bytes=pdf_general,
        )

    # --- Proveedor (solo reposición con items aprobados) ----------------
    if tipo == "reposicion" and (estado in SERVICEABLE_STATES) and _has_any_approved_item(pedido):
        proveedores = _emails_by_role(db, "proveedor")
        proveedores_sin_email = _users_without_email(db, "proveedor")
        if proveedores_sin_email:
            warnings.append(
                f"{len(proveedores_sin_email)} proveedor(es) sin email registrado no recibirán el pedido: "
                + ", ".join(proveedores_sin_email)
            )
        if not proveedores:
            any_prov = (
                db.query(Usuario)
                .filter(func.lower(Usuario.rol) == "proveedor")
                .first()
            )
            if not any_prov:
                warnings.append("No hay ningún proveedor configurado — no se ha podido enviar el pedido a ninguno.")
        if proveedores:
            pdf_proveedor = _pdf_silencioso(pedido, viewer_role="proveedor")
            _safe_notify(
                "pedido_reposicion_decidido_a_proveedor",
                email_service.send_pedido_reposicion_decidido_a_proveedor,
                recipients=proveedores,
                pedido=pedido,
                pdf_bytes=pdf_proveedor,
            )

    return warnings


def _has_any_approved_item(pedido: Pedido) -> bool:
    """True if at least one item is APROBADO (or already SERVIDO).
    Used to decide whether the PDF endpoint is available even while the
    pedido itself is still in RESERVA due to other pending items."""
    items = getattr(pedido, "items", None) or []
    if not items:
        return False
    for it in items:
        st = _item_estado(it)
        if st in ("APROBADO", "SERVIDO"):
            return True
        # Legacy data with no estado_item but cantidad_servida > 0 counts as served.
        try:
            if float(getattr(it, "cantidad_servida", 0) or 0) > 0:
                return True
        except (TypeError, ValueError):
            pass
    return False


def _modificacion_pendiente(pedido: Pedido):
    """Devuelve la modificación en estado PENDIENTE del pedido (o None).
    Mientras exista, el pedido está "congelado" y no se puede servir."""
    for m in (getattr(pedido, "modificaciones", None) or []):
        if str(getattr(m, "estado", "") or "").upper() == "PENDIENTE":
            return m
    return None


def _serialize_modificacion(mod) -> Optional[dict]:
    if mod is None:
        return None
    return {
        "id": getattr(mod, "id", None),
        "estado": getattr(mod, "estado", None),
        "nota": getattr(mod, "nota", None),
        "created_by": getattr(mod, "created_by", None),
        "created_at": getattr(mod, "created_at", None),
        "resolved_by": getattr(mod, "resolved_by", None),
        "resolved_at": getattr(mod, "resolved_at", None),
        "cambios": [
            {
                "id": getattr(ci, "id", None),
                "tipo": getattr(ci, "tipo", None),
                "pedido_item_id": getattr(ci, "pedido_item_id", None),
                "producto_id": getattr(ci, "producto_id", None),
                "tamano": getattr(ci, "tamano", None),
                "cantidad_actual": float(getattr(ci, "cantidad_actual", 0) or 0),
                "cantidad_propuesta": float(getattr(ci, "cantidad_propuesta", 0) or 0),
                "estado": getattr(ci, "estado", "RESERVA"),
                "producto_nombre_cientifico": getattr(getattr(ci, "producto", None), "nombre_cientifico", None),
                "producto_nombre_natural": getattr(getattr(ci, "producto", None), "nombre_natural", None),
            }
            for ci in (getattr(mod, "items", None) or [])
        ],
    }


def _pedido_to_dict(
    pedido: Pedido,
    viewer_role: Optional[str] = None,
    warnings: Optional[list] = None,
) -> dict:
    """
    Serialise a Pedido to the JSON shape the frontend expects.

    `viewer_role` lets the serializer hide line items that the caller has
    no business seeing.  In particular:

      - proveedor → only APROBADO / SERVIDO lines are returned.  Denied
        or still-pending lines never reach a supplier's UI/PDF.  The
        pedido's overall `estado` is left untouched so the UI can still
        show "APROBADO PARCIAL" — the proveedor learns that the manager
        rejected some lines they're not seeing.

    For every other role the full items list is returned as before.

    `warnings` — optional list of non-fatal advisories (e.g. "manager X
    has no email registered, no aviso").  Included in the response so
    the frontend can surface them as a soft toast.
    """
    items = getattr(pedido, "items", []) or []
    role = (viewer_role or "").strip().lower()
    if role == "proveedor":
        items = [it for it in items if _item_estado(it) in ("APROBADO", "SERVIDO")]
    # La empresa externa / UTE (y el proveedor) no deben ver el motivo de
    # denegación; solo los roles internos. Lo ocultamos en la serialización,
    # lo que afecta tanto a la interfaz como al PDF generado.
    ocultar_motivo = role in ("empresa_externa", "proveedor")

    return {
        "id": getattr(pedido, "id", None),
        "estado": getattr(pedido, "estado", None),
        "tipo": getattr(pedido, "tipo", "salida") or "salida",
        "fecha_caducidad": getattr(pedido, "fecha_caducidad", None),
        "solicitante_username": getattr(pedido, "solicitante_username", None),
        "nota": getattr(pedido, "nota", None),
        "distrito_destino": getattr(pedido, "distrito_destino", None),
        "barrio_destino": getattr(pedido, "barrio_destino", None),
        "direccion_destino": getattr(pedido, "direccion_destino", None),
        "created_at": getattr(pedido, "created_at", None),
        "aprobado_por": getattr(pedido, "aprobado_por", None),
        "aprobado_at": getattr(pedido, "aprobado_at", None),
        "denegado_por": getattr(pedido, "denegado_por", None),
        "denegado_at": getattr(pedido, "denegado_at", None),
        "motivo_denegacion": None if ocultar_motivo else getattr(pedido, "motivo_denegacion", None),
        "served_at": getattr(pedido, "served_at", None),
        "served_by": getattr(pedido, "served_by", None),
        # Modificación pendiente (si la hay): congela el pedido hasta decidirse.
        "modificacion_pendiente": _serialize_modificacion(_modificacion_pendiente(pedido)),
        "items": [
            {
                "id": getattr(item, "id", None),
                "producto_id": getattr(item, "producto_id", None),
                "tamano": getattr(item, "tamano", None),
                "cantidad": getattr(item, "cantidad", 0),
                "cantidad_servida": getattr(item, "cantidad_servida", 0),
                "cantidad_devuelta": getattr(item, "cantidad_devuelta", 0),
                # Lo que aún se puede devolver de la línea: servido − devuelto.
                "devolvible": max(
                    float(getattr(item, "cantidad_servida", 0) or 0)
                    - float(getattr(item, "cantidad_devuelta", 0) or 0),
                    0,
                ),
                "estado_item": _item_estado(item),
                # Destino de la línea. Si la línea no lo tiene (pedidos antiguos
                # o de un solo destino), cae al destino del pedido.
                "distrito_destino": getattr(item, "distrito_destino", None) or getattr(pedido, "distrito_destino", None),
                "barrio_destino": getattr(item, "barrio_destino", None) or getattr(pedido, "barrio_destino", None),
                "direccion_destino": getattr(item, "direccion_destino", None) or getattr(pedido, "direccion_destino", None),
                "servicio_completo": int(getattr(item, "cantidad_servida", 0) or 0)
                >= int(getattr(item, "cantidad", 0) or 0),
                "producto_nombre_cientifico": getattr(getattr(item, "producto", None), "nombre_cientifico", None),
                "producto_nombre_natural": getattr(getattr(item, "producto", None), "nombre_natural", None),
                "producto_nombre": (
                    getattr(getattr(item, "producto", None), "nombre_cientifico", None)
                    or getattr(getattr(item, "producto", None), "nombre_natural", None)
                ),
                "movimientos_servicio": [
                    {
                        "movimiento_id": getattr(mov, "id", None),
                        "fecha_movimiento": getattr(mov, "fecha_movimiento", None),
                        "fecha_caducidad": getattr(mov, "fecha_caducidad", None),
                        "cantidad": getattr(mov, "cantidad", 0),
                        "origen_tipo": getattr(mov, "origen_tipo", None),
                        "destino_tipo": getattr(mov, "destino_tipo", None),
                        "zona_origen": getattr(mov, "zona_origen", None),
                        "tamano_origen": getattr(mov, "tamano_origen", None),
                        "zona_destino": getattr(mov, "zona_destino", None),
                        "tamano_destino": getattr(mov, "tamano_destino", None),
                        "distrito_destino": getattr(mov, "distrito_destino", None),
                        "barrio_destino": getattr(mov, "barrio_destino", None),
                        "direccion_destino": getattr(mov, "direccion_destino", None),
                        "uuid_lote": getattr(mov, "uuid_lote", None),
                        "es_devolucion_pedido": bool(getattr(mov, "es_devolucion_pedido", False)),
                        "created_by": getattr(mov, "created_by", None),
                    }
                    for mov in sorted(
                        safeArray(getattr(item, "movimientos", [])),
                        key=lambda x: getattr(x, "fecha_movimiento", datetime.min),
                        reverse=True,
                    )
                ],
            }
            for item in items
        ],
        # Non-fatal advisories collected during the current request.
        # Frontend reads this and surfaces a soft toast.  Defaults to None
        # so listing endpoints (where we don't track warnings) stay clean.
        "email_warnings": list(warnings) if warnings else None,
    }



# =============================
# HEALTH
# =============================
@app.get("/")
def root():
    return {"status": "ok"}


@app.get("/ping")
def ping():
    return {"message": "pong"}


# =============================
# AUTH
# =============================


@app.get("/auth/me")
def auth_me(
    current_user: Usuario = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    # Nombre del ayuntamiento del usuario (si tiene). El admin global no tiene.
    cliente_nombre = None
    if current_user.cliente_id is not None:
        c = (
            db.query(Cliente)
            .filter(Cliente.id == current_user.cliente_id)
            .execution_options(skip_tenant=True)
            .first()
        )
        cliente_nombre = c.nombre if c else None
    # Matriz de permisos EFECTIVA del usuario + casillas de alcance. El frontend
    # decide nav/botones con esto; el superadmin lo puede todo.
    permisos, scope, es_super = permisos_efectivos(db, current_user)
    return {
        "id": current_user.id,
        "username": current_user.username,
        "email": current_user.email,
        "rol": current_user.rol,
        "status": current_user.status,
        "cliente_id": current_user.cliente_id,
        "cliente_nombre": cliente_nombre,
        # es_superadmin: dueño global de la plataforma. Mantenemos es_admin_global
        # como alias por compatibilidad (mismo significado).
        "es_superadmin": es_super,
        "es_admin_global": es_super,
        "permisos": permisos,
        "scope": scope,
    }


class ChangePasswordIn(BaseModel):
    current_password: str
    new_password: str


@app.post("/auth/change-password")
def auth_change_password(
    payload: ChangePasswordIn,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    """Cambio de contraseña self-service: el propio usuario logueado indica su
    contraseña actual y la nueva. No depende del correo."""
    if not verify_password(payload.current_password, current_user.password_hash):
        raise HTTPException(status_code=400, detail="La contraseña actual no es correcta.")
    new_pwd = _validate_password_or_400(payload.new_password)  # mínimo 8 caracteres
    if verify_password(new_pwd, current_user.password_hash):
        raise HTTPException(status_code=400, detail="La nueva contraseña debe ser distinta de la actual.")
    current_user.password_hash = pwd_context.hash(new_pwd)
    # Cambiar la contraseña también resetea el contador de intentos fallidos.
    current_user.failed_login_attempts = 0
    db.add(current_user)
    db.commit()
    return {"ok": True}


# =============================
# CLIENTES (AYUNTAMIENTOS / ENTIDADES)
# =============================
def _cliente_to_dict(c: Cliente, with_mapa: bool = False) -> dict:
    out = {
        "id": c.id,
        "nombre": c.nombre,
        "slug": c.slug,
        "activo": c.activo,
        "cif": c.cif,
        "direccion": c.direccion,
        "email_contacto": c.email_contacto,
        "telefono": c.telefono,
        "tiene_mapa": c.mapa_imagen is not None,
        "mapa_updated_at": c.mapa_updated_at.isoformat() if c.mapa_updated_at else None,
        "tiene_logo": c.logo_imagen is not None,
        "logo_updated_at": c.logo_updated_at.isoformat() if c.logo_updated_at else None,
        # Cuota propia del ayuntamiento (NULL = usa la de la plataforma).
        "cuota_mensual": float(c.cuota_mensual) if c.cuota_mensual is not None else None,
    }
    return out


class ClienteIn(BaseModel):
    nombre: str
    slug: str
    cif: Optional[str] = None
    direccion: Optional[str] = None
    email_contacto: Optional[str] = None
    telefono: Optional[str] = None
    activo: Optional[bool] = True


class ClienteUpdate(BaseModel):
    nombre: Optional[str] = None
    slug: Optional[str] = None
    cif: Optional[str] = None
    direccion: Optional[str] = None
    email_contacto: Optional[str] = None
    telefono: Optional[str] = None
    activo: Optional[bool] = None
    # Cuota mensual propia (EUR). Envía null para volver a la cuota por defecto.
    # Se distingue "no tocar" de "poner a null" con el flag interno de abajo.
    cuota_mensual: Optional[float] = None
    # Si True, aplica el valor de cuota_mensual (incluido null = quitar descuento).
    set_cuota: Optional[bool] = None


@app.get("/clientes")
def list_clientes(
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    """Lista de ayuntamientos. El super-admin global los ve todos (para el
    selector); cualquier otro rol solo ve el suyo. `Cliente` no está en los
    modelos con auto-filtro, así que aquí se acota a mano."""
    rol = (current_user.rol or "").strip().lower()
    q = db.query(Cliente).order_by(Cliente.id.asc())
    if rol != ROL_ADMIN_GLOBAL:
        if current_user.cliente_id is None:
            return []
        q = q.filter(Cliente.id == current_user.cliente_id)
    return [_cliente_to_dict(c) for c in q.all()]


@app.post("/clientes", status_code=201)
def create_cliente(
    payload: ClienteIn,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_global_admin()),
):
    """Alta de un ayuntamiento nuevo en la plataforma. Solo el admin global."""
    slug = (payload.slug or "").strip().lower()
    nombre = (payload.nombre or "").strip()
    if not slug or not nombre:
        raise HTTPException(status_code=400, detail="Nombre y slug son obligatorios")
    existe = db.query(Cliente).filter(func.lower(Cliente.slug) == slug).first()
    if existe:
        raise HTTPException(status_code=409, detail="Ya existe un ayuntamiento con ese slug")
    c = Cliente(
        nombre=nombre,
        slug=slug,
        cif=(payload.cif or None),
        direccion=(payload.direccion or None),
        email_contacto=(payload.email_contacto or None),
        telefono=(payload.telefono or None),
        activo=bool(payload.activo) if payload.activo is not None else True,
    )
    db.add(c)
    db.commit()
    db.refresh(c)
    return _cliente_to_dict(c)


@app.patch("/clientes/{cliente_id}")
def update_cliente(
    cliente_id: int,
    payload: ClienteUpdate,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_global_admin()),
):
    """Edita un ayuntamiento. Solo el admin global."""
    c = db.query(Cliente).filter(Cliente.id == cliente_id).first()
    if not c:
        raise HTTPException(status_code=404, detail="Ayuntamiento no encontrado")
    if payload.slug is not None:
        nuevo_slug = payload.slug.strip().lower()
        if nuevo_slug and nuevo_slug != c.slug:
            dup = db.query(Cliente).filter(func.lower(Cliente.slug) == nuevo_slug, Cliente.id != c.id).first()
            if dup:
                raise HTTPException(status_code=409, detail="Ya existe un ayuntamiento con ese slug")
            c.slug = nuevo_slug
    if payload.nombre is not None:
        c.nombre = payload.nombre.strip()
    if payload.cif is not None:
        c.cif = payload.cif or None
    if payload.direccion is not None:
        c.direccion = payload.direccion or None
    if payload.email_contacto is not None:
        c.email_contacto = payload.email_contacto or None
    if payload.telefono is not None:
        c.telefono = payload.telefono or None
    if payload.activo is not None:
        c.activo = bool(payload.activo)
    # Cuota propia: solo se toca si viene set_cuota=True. cuota_mensual=null con
    # set_cuota=True quita el descuento (vuelve a la cuota por defecto).
    if payload.set_cuota:
        if payload.cuota_mensual is None:
            c.cuota_mensual = None
        else:
            if payload.cuota_mensual < 0:
                raise HTTPException(status_code=400, detail="La cuota no puede ser negativa.")
            c.cuota_mensual = payload.cuota_mensual
    db.add(c)
    db.commit()
    db.refresh(c)
    return _cliente_to_dict(c)


# =============================
# MAPA DEL VIVERO (imagen por ayuntamiento, guardada en la BD)
# =============================
def _resolve_active_cliente_id(current_user: Usuario, db: Session) -> Optional[int]:
    """cliente_id efectivo de la petición: el propio del usuario, o el que el
    admin global haya seleccionado con X-Cliente-Id (ya fijado en la Session)."""
    rol = (current_user.rol or "").strip().lower()
    if rol == ROL_ADMIN_GLOBAL:
        return tenant.get_session_cliente(db)
    return current_user.cliente_id


@app.get("/mapa-imagen")
def get_mapa_imagen(
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("general.mapa", escribir=False)),
):
    """Devuelve la imagen del mapa del vivero del ayuntamiento activo."""
    cid = _resolve_active_cliente_id(current_user, db)
    if cid is None:
        raise HTTPException(status_code=400, detail="No hay ayuntamiento seleccionado")
    c = db.query(Cliente).filter(Cliente.id == cid).first()
    if not c or not c.mapa_imagen:
        raise HTTPException(status_code=404, detail="Este vivero aún no tiene mapa")
    # no-store: esta respuesta DEPENDE del ayuntamiento (cabecera X-Cliente-Id),
    # pero la URL es la misma para todos. Sin esto, el navegador cachea la imagen
    # por URL y, al cambiar de ayuntamiento (o al iniciar sesión otro usuario en
    # el mismo navegador), sirve el mapa del ayuntamiento ANTERIOR: un ayuntamiento
    # acababa viendo el mapa de otro. Ver también el cache-buster del cliente.
    return Response(
        content=bytes(c.mapa_imagen),
        media_type=c.mapa_mimetype or "image/png",
        headers={"Cache-Control": "no-store, private", "Vary": "X-Cliente-Id"},
    )


_MAPA_MIMETYPES = {"image/png", "image/jpeg", "image/jpg", "image/webp", "image/gif"}
_MAPA_MAX_BYTES = 8 * 1024 * 1024  # 8 MB


@app.post("/mapa-imagen")
async def upload_mapa_imagen(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("general.mapa_editar_zonas")),
):
    """Sube/reemplaza la imagen del mapa del vivero del ayuntamiento activo.
    Disponible para admin_vivero (hereda de 'admin'), admin global y manager."""
    cid = _resolve_active_cliente_id(current_user, db)
    if cid is None:
        raise HTTPException(status_code=400, detail="No hay ayuntamiento seleccionado")

    mimetype = (file.content_type or "").lower()
    if mimetype not in _MAPA_MIMETYPES:
        raise HTTPException(status_code=400, detail="Formato no válido. Usa PNG, JPG, WEBP o GIF.")

    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="El fichero está vacío")
    if len(data) > _MAPA_MAX_BYTES:
        raise HTTPException(status_code=400, detail="La imagen supera el tamaño máximo (8 MB)")

    c = db.query(Cliente).filter(Cliente.id == cid).first()
    if not c:
        raise HTTPException(status_code=404, detail="Ayuntamiento no encontrado")
    c.mapa_imagen = data
    c.mapa_mimetype = mimetype
    c.mapa_updated_at = datetime.utcnow()
    db.add(c)
    db.commit()
    return {"ok": True, "mimetype": mimetype, "bytes": len(data)}


@app.delete("/mapa-imagen")
def delete_mapa_imagen(
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("general.mapa_editar_zonas")),
):
    """Elimina la imagen del mapa del vivero del ayuntamiento activo."""
    cid = _resolve_active_cliente_id(current_user, db)
    if cid is None:
        raise HTTPException(status_code=400, detail="No hay ayuntamiento seleccionado")
    c = db.query(Cliente).filter(Cliente.id == cid).first()
    if not c:
        raise HTTPException(status_code=404, detail="Ayuntamiento no encontrado")
    c.mapa_imagen = None
    c.mapa_mimetype = None
    c.mapa_updated_at = None
    db.add(c)
    db.commit()
    return {"ok": True}


# =============================
# LOGO Y NOMBRE DEL AYUNTAMIENTO (branding de los informes/PDF)
# =============================
# El logo y el nombre del ayuntamiento activo se usan en la cabecera de todos
# los informes generados. Definibles por el admin del ayuntamiento y por el
# superadmin. El logo se guarda en la BD (bytea), como el mapa.

@app.get("/logo-imagen")
def get_logo_imagen(
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    """Devuelve el logo del ayuntamiento activo (para mostrarlo y para los PDF)."""
    cid = _resolve_active_cliente_id(current_user, db)
    if cid is None:
        raise HTTPException(status_code=400, detail="No hay ayuntamiento seleccionado")
    c = db.query(Cliente).filter(Cliente.id == cid).first()
    if not c or not c.logo_imagen:
        raise HTTPException(status_code=404, detail="Este ayuntamiento aún no tiene logo")
    # no-store: depende del ayuntamiento activo, misma URL para todos (ver la
    # nota de /mapa-imagen). Evita que un ayuntamiento vea el logo de otro por
    # caché del navegador.
    return Response(
        content=bytes(c.logo_imagen),
        media_type=c.logo_mimetype or "image/png",
        headers={"Cache-Control": "no-store, private", "Vary": "X-Cliente-Id"},
    )


@app.post("/logo-imagen")
async def upload_logo_imagen(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    """Sube/reemplaza el logo del ayuntamiento activo. Admin del ayuntamiento
    (admin/admin_vivero) y superadmin."""
    cid = _resolve_active_cliente_id(current_user, db)
    if cid is None:
        raise HTTPException(status_code=400, detail="No hay ayuntamiento seleccionado")

    mimetype = (file.content_type or "").lower()
    if mimetype not in _MAPA_MIMETYPES:
        raise HTTPException(status_code=400, detail="Formato no válido. Usa PNG, JPG, WEBP o GIF.")

    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="El fichero está vacío")
    if len(data) > _MAPA_MAX_BYTES:
        raise HTTPException(status_code=400, detail="La imagen supera el tamaño máximo (8 MB)")

    c = db.query(Cliente).filter(Cliente.id == cid).first()
    if not c:
        raise HTTPException(status_code=404, detail="Ayuntamiento no encontrado")
    c.logo_imagen = data
    c.logo_mimetype = mimetype
    c.logo_updated_at = datetime.utcnow()
    db.add(c)
    db.commit()
    return {"ok": True, "mimetype": mimetype, "bytes": len(data)}


@app.delete("/logo-imagen")
def delete_logo_imagen(
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    """Elimina el logo del ayuntamiento activo (los informes vuelven al genérico)."""
    cid = _resolve_active_cliente_id(current_user, db)
    if cid is None:
        raise HTTPException(status_code=400, detail="No hay ayuntamiento seleccionado")
    c = db.query(Cliente).filter(Cliente.id == cid).first()
    if not c:
        raise HTTPException(status_code=404, detail="Ayuntamiento no encontrado")
    c.logo_imagen = None
    c.logo_mimetype = None
    c.logo_updated_at = None
    db.add(c)
    db.commit()
    return {"ok": True}


class MiAyuntamientoUpdate(BaseModel):
    nombre: str


@app.get("/mi-ayuntamiento")
def get_mi_ayuntamiento(
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    """Datos del ayuntamiento activo (nombre, si tiene logo/mapa) para la
    pantalla de ajustes."""
    cid = _resolve_active_cliente_id(current_user, db)
    if cid is None:
        raise HTTPException(status_code=400, detail="No hay ayuntamiento seleccionado")
    c = db.query(Cliente).filter(Cliente.id == cid).first()
    if not c:
        raise HTTPException(status_code=404, detail="Ayuntamiento no encontrado")
    return _cliente_to_dict(c)


@app.patch("/mi-ayuntamiento")
def update_mi_ayuntamiento(
    payload: MiAyuntamientoUpdate,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    """Actualiza el NOMBRE del ayuntamiento activo. Admin del ayuntamiento y
    superadmin. (El superadmin también puede hacerlo por id con PATCH /clientes.)"""
    cid = _resolve_active_cliente_id(current_user, db)
    if cid is None:
        raise HTTPException(status_code=400, detail="No hay ayuntamiento seleccionado")
    nombre = (payload.nombre or "").strip()
    if not nombre:
        raise HTTPException(status_code=400, detail="El nombre no puede estar vacío.")
    c = db.query(Cliente).filter(Cliente.id == cid).first()
    if not c:
        raise HTTPException(status_code=404, detail="Ayuntamiento no encontrado")
    c.nombre = nombre
    db.add(c)
    db.commit()
    db.refresh(c)
    return _cliente_to_dict(c)


# =============================
# PRESUPUESTO ANUAL (por ayuntamiento y año)
# =============================
# El ayuntamiento fija cuánto puede gastar al año en reposición del vivero. El
# "consumido" NO se guarda: se calcula sumando el coste (cantidad × precio) de
# las entradas de reposición del año. Con eso, al pedir reposición se puede
# avisar de si el pedido cabe en el presupuesto restante.

class PresupuestoIn(BaseModel):
    anio: int
    importe: float


def _consumido_reposicion(db: Session, anio: int) -> float:
    """Coste de la reposición (compras) del ayuntamiento activo en un año.

    Reposición = entradas (tipo_movimiento 'entrada' o sin tipo) ligadas a un
    pedido cuyo tipo es 'reposicion', excluyendo devoluciones. El coste de cada
    línea es cantidad × precio del producto (los productos sin precio suman 0).
    Las consultas van ya acotadas al ayuntamiento activo por tenant.py."""
    repo_ids = [r[0] for r in db.query(Pedido.id).filter(Pedido.tipo == "reposicion").all()]
    if not repo_ids:
        return 0.0
    total = (
        db.query(func.coalesce(func.sum(Movimiento.cantidad * Producto.precio), 0))
        .join(Producto, Producto.id == Movimiento.producto_id)
        .filter(Movimiento.pedido_id.in_(repo_ids))
        .filter(or_(Movimiento.tipo_movimiento.is_(None), func.lower(Movimiento.tipo_movimiento) == "entrada"))
        .filter(or_(Movimiento.es_devolucion.is_(False), Movimiento.es_devolucion.is_(None)))
        .filter(extract("year", Movimiento.fecha_movimiento) == anio)
        .scalar()
    )
    return round(float(total or 0), 2)


def _presupuesto_resumen(db: Session, anio: int) -> dict:
    """Resumen del presupuesto del ayuntamiento activo para un año: importe
    fijado (o null si no hay), consumido en reposición y restante."""
    fila = db.query(PresupuestoAnual).filter(PresupuestoAnual.anio == anio).first()
    importe = float(fila.importe) if fila is not None else None
    consumido = _consumido_reposicion(db, anio)
    restante = round(importe - consumido, 2) if importe is not None else None
    return {
        "anio": anio,
        "importe": importe,
        "tiene_presupuesto": importe is not None,
        "consumido": consumido,
        "restante": restante,
        "moneda": "EUR",
    }


@app.get("/presupuesto")
def get_presupuesto(
    anio: int | None = None,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    """Presupuesto del ayuntamiento activo para un año (por defecto, el actual):
    importe, consumido en reposición y restante."""
    cid = _resolve_active_cliente_id(current_user, db)
    if cid is None:
        raise HTTPException(status_code=400, detail="No hay ayuntamiento seleccionado")
    year = anio or datetime.utcnow().year
    return _presupuesto_resumen(db, year)


@app.get("/presupuestos")
def list_presupuestos(
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    """Presupuestos fijados del ayuntamiento activo (todos los años con importe)
    más el año en curso, cada uno con su consumido y restante."""
    cid = _resolve_active_cliente_id(current_user, db)
    if cid is None:
        raise HTTPException(status_code=400, detail="No hay ayuntamiento seleccionado")
    anios = {p.anio for p in db.query(PresupuestoAnual).all()}
    anios.add(datetime.utcnow().year)
    return [_presupuesto_resumen(db, a) for a in sorted(anios, reverse=True)]


@app.put("/presupuesto")
def put_presupuesto(
    payload: PresupuestoIn,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    """Fija/actualiza el presupuesto anual del ayuntamiento activo. Admin del
    ayuntamiento y superadmin."""
    cid = _resolve_active_cliente_id(current_user, db)
    if cid is None:
        raise HTTPException(status_code=400, detail="No hay ayuntamiento seleccionado")
    anio = int(payload.anio)
    if anio < 2000 or anio > 2100:
        raise HTTPException(status_code=400, detail="Año fuera de rango.")
    importe = float(payload.importe)
    if importe < 0:
        raise HTTPException(status_code=400, detail="El presupuesto no puede ser negativo.")
    fila = db.query(PresupuestoAnual).filter(PresupuestoAnual.anio == anio).first()
    if fila is None:
        # cliente_id lo estampa tenant.py (before_flush) con el ayuntamiento activo.
        fila = PresupuestoAnual(anio=anio, importe=importe, updated_by=current_user.username)
        db.add(fila)
    else:
        fila.importe = importe
        fila.updated_by = current_user.username
        db.add(fila)
    db.commit()
    return _presupuesto_resumen(db, anio)


# =============================
# CATÁLOGO DE CATEGORÍAS Y SUBCATEGORÍAS (por ayuntamiento)
# =============================
# Catálogo gestionado que alimenta los desplegables de producto. Lo pueden
# gestionar el admin del ayuntamiento y el superadmin. En los productos,
# categoría/subcategoría siguen siendo texto: al renombrar se propaga a los
# productos que la usan; al eliminar se BLOQUEA si algún producto la usa.

class NombreIn(BaseModel):
    nombre: str


def _seed_categorias_si_vacio(db: Session, cid: int) -> None:
    """Si el ayuntamiento no tiene catálogo, lo siembra con los valores que ya
    usan sus productos. Idempotente: solo actúa cuando está vacío."""
    if db.query(Categoria).filter(Categoria.cliente_id == cid).count() > 0:
        return
    filas = (
        db.query(Producto.categoria, Producto.subcategoria)
        .filter(Producto.cliente_id == cid)
        .all()
    )
    cat_por_nombre: dict[str, Categoria] = {}
    subs_vistas: set[tuple[str, str]] = set()
    for catn, subn in filas:
        catn = (catn or "").strip()
        subn = (subn or "").strip()
        if not catn:
            continue
        cat = cat_por_nombre.get(catn.lower())
        if cat is None:
            cat = Categoria(cliente_id=cid, nombre=catn)
            db.add(cat)
            db.flush()
            cat_por_nombre[catn.lower()] = cat
        if subn and (catn.lower(), subn.lower()) not in subs_vistas:
            subs_vistas.add((catn.lower(), subn.lower()))
            db.add(Subcategoria(cliente_id=cid, categoria_id=cat.id, nombre=subn))
    db.commit()


def _categorias_payload(db: Session, cid: int) -> list:
    cats = (
        db.query(Categoria)
        .filter(Categoria.cliente_id == cid)
        .order_by(func.lower(Categoria.nombre).asc())
        .all()
    )
    subs = (
        db.query(Subcategoria)
        .filter(Subcategoria.cliente_id == cid)
        .order_by(func.lower(Subcategoria.nombre).asc())
        .all()
    )
    subs_por_cat: dict[int, list] = {}
    for s in subs:
        subs_por_cat.setdefault(s.categoria_id, []).append({"id": s.id, "nombre": s.nombre})
    return [
        {"id": c.id, "nombre": c.nombre, "subcategorias": subs_por_cat.get(c.id, [])}
        for c in cats
    ]


@app.get("/categorias")
def list_categorias(
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    """Catálogo de categorías (con sus subcategorías) del ayuntamiento activo.
    La primera vez se siembra con lo que ya usan los productos."""
    cid = _resolve_active_cliente_id(current_user, db)
    if cid is None:
        raise HTTPException(status_code=400, detail="No hay ayuntamiento seleccionado")
    _seed_categorias_si_vacio(db, cid)
    return _categorias_payload(db, cid)


@app.post("/categorias", status_code=201)
def create_categoria(
    payload: NombreIn,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    cid = _resolve_active_cliente_id(current_user, db)
    if cid is None:
        raise HTTPException(status_code=400, detail="No hay ayuntamiento seleccionado")
    nombre = (payload.nombre or "").strip()
    if not nombre:
        raise HTTPException(status_code=400, detail="El nombre no puede estar vacío.")
    existe = (
        db.query(Categoria)
        .filter(Categoria.cliente_id == cid, func.lower(Categoria.nombre) == nombre.lower())
        .first()
    )
    if existe:
        raise HTTPException(status_code=409, detail="Ya existe una categoría con ese nombre.")
    cat = Categoria(cliente_id=cid, nombre=nombre)
    db.add(cat)
    db.commit()
    return _categorias_payload(db, cid)


@app.patch("/categorias/{categoria_id}")
def rename_categoria(
    categoria_id: int,
    payload: NombreIn,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    cid = _resolve_active_cliente_id(current_user, db)
    if cid is None:
        raise HTTPException(status_code=400, detail="No hay ayuntamiento seleccionado")
    nuevo = (payload.nombre or "").strip()
    if not nuevo:
        raise HTTPException(status_code=400, detail="El nombre no puede estar vacío.")
    cat = db.query(Categoria).filter(Categoria.id == categoria_id, Categoria.cliente_id == cid).first()
    if not cat:
        raise HTTPException(status_code=404, detail="Categoría no encontrada")
    if nuevo.lower() != cat.nombre.lower():
        dup = (
            db.query(Categoria)
            .filter(Categoria.cliente_id == cid, func.lower(Categoria.nombre) == nuevo.lower(), Categoria.id != cat.id)
            .first()
        )
        if dup:
            raise HTTPException(status_code=409, detail="Ya existe una categoría con ese nombre.")
    anterior = cat.nombre
    cat.nombre = nuevo
    db.add(cat)
    # Propaga el nuevo nombre a los productos que la usan (bulk → filtro a mano).
    db.query(Producto).filter(
        Producto.cliente_id == cid, Producto.categoria == anterior
    ).update({Producto.categoria: nuevo}, synchronize_session=False)
    db.commit()
    return _categorias_payload(db, cid)


@app.delete("/categorias/{categoria_id}")
def delete_categoria(
    categoria_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    cid = _resolve_active_cliente_id(current_user, db)
    if cid is None:
        raise HTTPException(status_code=400, detail="No hay ayuntamiento seleccionado")
    cat = db.query(Categoria).filter(Categoria.id == categoria_id, Categoria.cliente_id == cid).first()
    if not cat:
        raise HTTPException(status_code=404, detail="Categoría no encontrada")
    en_uso = (
        db.query(Producto)
        .filter(Producto.cliente_id == cid, Producto.categoria == cat.nombre)
        .count()
    )
    if en_uso > 0:
        raise HTTPException(
            status_code=409,
            detail=f"No se puede eliminar: {en_uso} producto(s) usan la categoría «{cat.nombre}». Cámbiala en esos productos primero.",
        )
    db.query(Subcategoria).filter(
        Subcategoria.cliente_id == cid, Subcategoria.categoria_id == cat.id
    ).delete(synchronize_session=False)
    db.delete(cat)
    db.commit()
    return _categorias_payload(db, cid)


@app.post("/categorias/{categoria_id}/subcategorias", status_code=201)
def create_subcategoria(
    categoria_id: int,
    payload: NombreIn,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    cid = _resolve_active_cliente_id(current_user, db)
    if cid is None:
        raise HTTPException(status_code=400, detail="No hay ayuntamiento seleccionado")
    cat = db.query(Categoria).filter(Categoria.id == categoria_id, Categoria.cliente_id == cid).first()
    if not cat:
        raise HTTPException(status_code=404, detail="Categoría no encontrada")
    nombre = (payload.nombre or "").strip()
    if not nombre:
        raise HTTPException(status_code=400, detail="El nombre no puede estar vacío.")
    existe = (
        db.query(Subcategoria)
        .filter(
            Subcategoria.cliente_id == cid,
            Subcategoria.categoria_id == cat.id,
            func.lower(Subcategoria.nombre) == nombre.lower(),
        )
        .first()
    )
    if existe:
        raise HTTPException(status_code=409, detail="Ya existe esa subcategoría en la categoría.")
    db.add(Subcategoria(cliente_id=cid, categoria_id=cat.id, nombre=nombre))
    db.commit()
    return _categorias_payload(db, cid)


@app.patch("/subcategorias/{subcategoria_id}")
def rename_subcategoria(
    subcategoria_id: int,
    payload: NombreIn,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    cid = _resolve_active_cliente_id(current_user, db)
    if cid is None:
        raise HTTPException(status_code=400, detail="No hay ayuntamiento seleccionado")
    nuevo = (payload.nombre or "").strip()
    if not nuevo:
        raise HTTPException(status_code=400, detail="El nombre no puede estar vacío.")
    sub = db.query(Subcategoria).filter(Subcategoria.id == subcategoria_id, Subcategoria.cliente_id == cid).first()
    if not sub:
        raise HTTPException(status_code=404, detail="Subcategoría no encontrada")
    cat = db.query(Categoria).filter(Categoria.id == sub.categoria_id, Categoria.cliente_id == cid).first()
    if nuevo.lower() != sub.nombre.lower():
        dup = (
            db.query(Subcategoria)
            .filter(
                Subcategoria.cliente_id == cid,
                Subcategoria.categoria_id == sub.categoria_id,
                func.lower(Subcategoria.nombre) == nuevo.lower(),
                Subcategoria.id != sub.id,
            )
            .first()
        )
        if dup:
            raise HTTPException(status_code=409, detail="Ya existe esa subcategoría en la categoría.")
    anterior = sub.nombre
    sub.nombre = nuevo
    db.add(sub)
    # Propaga a los productos de esa categoría con esa subcategoría.
    if cat is not None:
        db.query(Producto).filter(
            Producto.cliente_id == cid,
            Producto.categoria == cat.nombre,
            Producto.subcategoria == anterior,
        ).update({Producto.subcategoria: nuevo}, synchronize_session=False)
    db.commit()
    return _categorias_payload(db, cid)


@app.delete("/subcategorias/{subcategoria_id}")
def delete_subcategoria(
    subcategoria_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    cid = _resolve_active_cliente_id(current_user, db)
    if cid is None:
        raise HTTPException(status_code=400, detail="No hay ayuntamiento seleccionado")
    sub = db.query(Subcategoria).filter(Subcategoria.id == subcategoria_id, Subcategoria.cliente_id == cid).first()
    if not sub:
        raise HTTPException(status_code=404, detail="Subcategoría no encontrada")
    cat = db.query(Categoria).filter(Categoria.id == sub.categoria_id, Categoria.cliente_id == cid).first()
    cat_nombre = cat.nombre if cat else None
    en_uso = (
        db.query(Producto)
        .filter(
            Producto.cliente_id == cid,
            Producto.categoria == cat_nombre,
            Producto.subcategoria == sub.nombre,
        )
        .count()
    ) if cat_nombre else 0
    if en_uso > 0:
        raise HTTPException(
            status_code=409,
            detail=f"No se puede eliminar: {en_uso} producto(s) usan la subcategoría «{sub.nombre}». Cámbiala en esos productos primero.",
        )
    db.delete(sub)
    db.commit()
    return _categorias_payload(db, cid)


# =============================
# SUPERADMIN — PLATAFORMA SaaS (enrollment + estadísticas)
# =============================
# Todo lo de este bloque es SOLO para el rol `superadmin` (dueño de la
# plataforma) y opera de forma GLOBAL (sobre todos los ayuntamientos), por lo
# que desactivamos el filtro por ayuntamiento con set_session_cliente(db, None).

class EnrollAyuntamientoIn(BaseModel):
    # Datos del ayuntamiento
    nombre: str
    slug: str
    cif: Optional[str] = None
    direccion: Optional[str] = None
    email_contacto: Optional[str] = None
    telefono: Optional[str] = None
    # Datos del administrador inicial de ese ayuntamiento
    admin_username: str
    admin_email: str
    # Rol del usuario inicial (admin del ayuntamiento por defecto)
    admin_rol: Optional[str] = "admin"


@app.post("/superadmin/enroll", status_code=201)
def superadmin_enroll(
    payload: EnrollAyuntamientoIn,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_global_admin()),
):
    """Alta (enrollment) de un ayuntamiento NUEVO y su administrador inicial en
    una sola operación. Solo el superadmin. El admin se crea en estado
    'pendiente' y recibe un email de invitación para fijar su contraseña."""
    set_session_cliente(db, None)  # operación global

    slug = (payload.slug or "").strip().lower()
    nombre = (payload.nombre or "").strip()
    admin_username = (payload.admin_username or "").strip()
    admin_email = _validate_email_or_400(payload.admin_email)
    admin_rol = (payload.admin_rol or "admin").strip().lower()

    if not slug or not nombre:
        raise HTTPException(status_code=400, detail="Nombre y slug del ayuntamiento son obligatorios")
    if len(admin_username) < 3:
        raise HTTPException(status_code=400, detail="El usuario admin debe tener al menos 3 caracteres")
    if admin_rol not in {"admin", "admin_vivero"}:
        raise HTTPException(status_code=400, detail="El rol del usuario inicial debe ser admin o admin_vivero")

    if db.query(Cliente).filter(func.lower(Cliente.slug) == slug).first():
        raise HTTPException(status_code=409, detail="Ya existe un ayuntamiento con ese slug")
    if db.query(Usuario).filter(func.lower(Usuario.username) == admin_username.lower()).first():
        raise HTTPException(status_code=409, detail="Ya existe un usuario con ese nombre")
    if db.query(Usuario).filter(func.lower(Usuario.email) == admin_email).first():
        raise HTTPException(status_code=409, detail="Ya existe un usuario con ese email")

    # 1) Ayuntamiento
    cliente = Cliente(
        nombre=nombre,
        slug=slug,
        cif=(payload.cif or None),
        direccion=(payload.direccion or None),
        email_contacto=(payload.email_contacto or None),
        telefono=(payload.telefono or None),
        activo=True,
    )
    db.add(cliente)
    db.flush()  # necesitamos cliente.id

    # Siembra los roles por defecto (matriz del PDF) para el ayuntamiento nuevo,
    # para que su administrador pueda ajustarlos desde el primer momento.
    _sembrar_roles_cliente(db, cliente.id)

    # 2) Administrador inicial del ayuntamiento (pendiente de activación)
    admin_user = Usuario(
        username=admin_username,
        email=admin_email,
        password_hash=pwd_context.hash(uuid.uuid4().hex),  # placeholder
        status="pendiente",
        rol=admin_rol,
        failed_login_attempts=0,
        cliente_id=cliente.id,
    )
    db.add(admin_user)
    db.flush()

    raw_token = account_tokens.issue_token(
        db, admin_user, "activate", created_by=current_user.username
    )
    db.commit()

    email_enviado = False
    try:
        email_service.send_invitation_email(
            to=admin_user.email, username=admin_user.username, token=raw_token
        )
        email_enviado = True
    except Exception as e:  # noqa: BLE001
        print(f"[superadmin_enroll] Email de invitación falló: {e}")

    db.refresh(cliente)
    db.refresh(admin_user)
    return {
        "ok": True,
        "cliente": _cliente_to_dict(cliente),
        "admin": {
            "id": admin_user.id,
            "username": admin_user.username,
            "email": admin_user.email,
            "rol": admin_user.rol,
            "status": admin_user.status,
        },
        "email_invitacion_enviado": email_enviado,
    }


# Cuota mensual por ayuntamiento activo (facturación). Configurable por entorno.
def _cuota_mensual_default() -> float:
    """Cuota mensual por defecto (misma para todos), configurable por entorno.
    Cada ayuntamiento puede tener su propia cuota (descuento) en
    Cliente.cuota_mensual; si es NULL se usa esta."""
    try:
        return float(_os.getenv("FACTURACION_CUOTA_MENSUAL", "199"))
    except (TypeError, ValueError):
        return 199.0


@app.get("/superadmin/stats")
def superadmin_stats(
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_global_admin()),
):
    """Estadísticas globales de la plataforma para el superadmin: evolución de
    altas de ayuntamientos, métricas de uso por ayuntamiento y facturación."""
    set_session_cliente(db, None)  # agregamos sobre TODOS los ayuntamientos

    clientes = db.query(Cliente).order_by(Cliente.id.asc()).all()

    # --- Conteos por ayuntamiento (agrupados) ---
    def _counts_by_cliente(model):
        rows = (
            db.query(model.cliente_id, func.count())
            .group_by(model.cliente_id)
            .all()
        )
        return {cid: n for (cid, n) in rows}

    usuarios_por = _counts_by_cliente(Usuario)
    productos_por = _counts_by_cliente(Producto)
    pedidos_por = _counts_by_cliente(Pedido)
    movimientos_por = _counts_by_cliente(Movimiento)
    # Zonas del mapa por ayuntamiento: sirve para detectar (y corregir) datos mal
    # etiquetados — p.ej. zonas de un ayuntamiento guardadas bajo el id de otro.
    zonas_por = _counts_by_cliente(ZonaPolygon)

    cuota_default = _cuota_mensual_default()
    activos = [c for c in clientes if c.activo]

    # Cuota efectiva de cada ayuntamiento: la suya propia si la tiene fijada
    # (descuento/precio especial), o la de la plataforma por defecto.
    def _cuota_de(c) -> float:
        return float(c.cuota_mensual) if c.cuota_mensual is not None else cuota_default

    ingreso_mensual = 0.0
    por_cliente = []
    for c in clientes:
        cuota_c = _cuota_de(c)
        if c.activo:
            ingreso_mensual += cuota_c
        por_cliente.append({
            "id": c.id,
            "nombre": c.nombre,
            "slug": c.slug,
            "activo": c.activo,
            "created_at": c.created_at.isoformat() if c.created_at else None,
            "usuarios": int(usuarios_por.get(c.id, 0)),
            "productos": int(productos_por.get(c.id, 0)),
            "pedidos": int(pedidos_por.get(c.id, 0)),
            "movimientos": int(movimientos_por.get(c.id, 0)),
            "zonas": int(zonas_por.get(c.id, 0)),
            # cuota_mensual = la que se le factura (efectiva).
            "cuota_mensual": round(cuota_c, 2),
            # cuota_personalizada = True si tiene precio propio (descuento).
            "cuota_personalizada": c.cuota_mensual is not None,
        })
    ingreso_mensual = round(ingreso_mensual, 2)

    # --- Evolución de altas por mes (acumulado) ---
    # Se rellena la serie MES A MES desde la primera alta hasta el mes ACTUAL,
    # incluyendo meses con 0 altas (y el mes en curso aunque no haya altas), para
    # que la gráfica muestre una evolución continua en vez de un único punto.
    por_mes: dict[str, int] = {}
    for c in clientes:
        if not c.created_at:
            continue
        key = c.created_at.strftime("%Y-%m")
        por_mes[key] = por_mes.get(key, 0) + 1

    evolucion = []
    if por_mes:
        primero = min(por_mes.keys())
        y0, m0 = int(primero[:4]), int(primero[5:7])
    else:
        # Sin altas con fecha: arrancamos el año en curso para no dejar la
        # gráfica vacía (mostrará el mes actual con acumulado 0).
        hoy0 = datetime.utcnow()
        y0, m0 = hoy0.year, hoy0.month
    hoy = datetime.utcnow()
    y, m = y0, m0
    acumulado = 0
    # Tope de seguridad por si hubiera fechas futuras raras: máximo 120 meses.
    for _ in range(120):
        mes = f"{y:04d}-{m:02d}"
        altas = por_mes.get(mes, 0)
        acumulado += altas
        evolucion.append({"mes": mes, "altas": altas, "acumulado": acumulado})
        if y == hoy.year and m == hoy.month:
            break
        if (y, m) >= (hoy.year, hoy.month):
            break
        m += 1
        if m > 12:
            m = 1
            y += 1

    return {
        "resumen": {
            "ayuntamientos_total": len(clientes),
            "ayuntamientos_activos": len(activos),
            "ayuntamientos_inactivos": len(clientes) - len(activos),
            "usuarios_total": int(sum(usuarios_por.values())),
            "productos_total": int(sum(productos_por.values())),
            "pedidos_total": int(sum(pedidos_por.values())),
            "movimientos_total": int(sum(movimientos_por.values())),
        },
        "facturacion": {
            "cuota_mensual_por_defecto": cuota_default,
            "ayuntamientos_facturables": len(activos),
            "ingreso_mensual_estimado": ingreso_mensual,
            "ingreso_anual_estimado": round(ingreso_mensual * 12, 2),
            "moneda": "EUR",
        },
        "evolucion_altas": evolucion,
        "por_cliente": por_cliente,
    }


@app.delete("/superadmin/clientes/{cliente_id}/zonas")
def superadmin_vaciar_zonas(
    cliente_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_global_admin()),
):
    """Vacía TODAS las zonas del mapa del ayuntamiento indicado EN LA RUTA.

    El ayuntamiento se toma del path, no de la cabecera X-Cliente-Id: así el
    superadmin corrige sin ambigüedad zonas mal etiquetadas (guardadas bajo el
    ayuntamiento equivocado) sin depender del ayuntamiento «activo». Después, el
    ayuntamiento puede dibujar las suyas (o, para Santa Cruz, restaurarse las de
    por defecto)."""
    set_session_cliente(db, None)  # global; el borrado se acota a mano por path
    c = db.query(Cliente).filter(Cliente.id == cliente_id).first()
    if not c:
        raise HTTPException(status_code=404, detail="Ayuntamiento no encontrado")
    n = (
        db.query(ZonaPolygon)
        .filter(ZonaPolygon.cliente_id == cliente_id)
        .delete(synchronize_session=False)
    )
    db.commit()
    return {"ok": True, "cliente_id": cliente_id, "eliminadas": int(n or 0)}


@app.post("/superadmin/clientes/{cliente_id}/zonas/restaurar-defecto")
def superadmin_restaurar_zonas_defecto(
    cliente_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_global_admin()),
):
    """Restaura las zonas por defecto de Santa Cruz en el ayuntamiento del path.

    REEMPLAZA (borra + inserta) las zonas del ayuntamiento por las 17 por defecto.
    Solo tiene sentido para Santa Cruz (son SUS zonas originales); en cualquier
    otro ayuntamiento se rechaza para no imponerle zonas ajenas — cada uno dibuja
    las suyas."""
    set_session_cliente(db, None)
    c = db.query(Cliente).filter(Cliente.id == cliente_id).first()
    if not c:
        raise HTTPException(status_code=404, detail="Ayuntamiento no encontrado")
    if c.slug != "santa-cruz":
        raise HTTPException(
            status_code=400,
            detail="Las zonas por defecto son las de Santa Cruz; solo pueden restaurarse en ese ayuntamiento. Los demás dibujan las suyas.",
        )
    db.query(ZonaPolygon).filter(ZonaPolygon.cliente_id == cliente_id).delete(synchronize_session=False)
    now = datetime.utcnow()
    for idx, z in enumerate(_ZONAS_DEFAULT_SANTA_CRUZ):
        db.add(
            ZonaPolygon(
                id=z["id"],
                cliente_id=cliente_id,
                api_id=z["apiId"],
                nombre=z["nombre"],
                color=z["color"],
                puntos=z["puntos"],
                sort_order=idx,
                updated_at=now,
                updated_by=getattr(current_user, "username", "superadmin"),
            )
        )
    db.commit()
    return {"ok": True, "cliente_id": cliente_id, "restauradas": len(_ZONAS_DEFAULT_SANTA_CRUZ)}


# Orden de importación (padres → hijos). Se preservan los IDs originales porque
# las tablas de datos de un ayuntamiento recién creado están vacías. `usuarios`
# se trata aparte (se remapean los IDs y se saltan colisiones).
_IMPORT_ORDER = [
    Producto,
    CaducidadConfig,
    ZonaPolygon,
    Lote,
    InventarioLote,
    Pedido,
    PedidoItem,
    Movimiento,
    MovimientoLoteDetalle,
]


@app.post("/superadmin/clientes/{cliente_id}/import")
async def superadmin_import_cliente(
    cliente_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_global_admin()),
):
    """Importa a un ayuntamiento el JSON de copia de seguridad de la app del
    vivero (u otro viver-app). A todas las filas se les pone cliente_id=<este>.
    Los usuarios se recrean con IDs nuevos (saltando los que ya existan por
    username/email). Solo el superadmin. No borra nada; se niega a reimportar si
    el ayuntamiento ya tiene productos (para no duplicar)."""
    set_session_cliente(db, None)  # operación global

    cliente = db.query(Cliente).filter(Cliente.id == cliente_id).first()
    if not cliente:
        raise HTTPException(status_code=404, detail="Ayuntamiento no encontrado")

    ya_tiene = (
        db.query(Producto)
        .filter(Producto.cliente_id == cliente_id)
        .execution_options(skip_tenant=True)
        .count()
    )
    if ya_tiene > 0:
        raise HTTPException(
            status_code=409,
            detail="Este ayuntamiento ya tiene productos. La importación se ha cancelado para no duplicar datos.",
        )

    try:
        data = json.loads((await file.read()).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="El fichero no es un JSON de copia de seguridad válido.")
    tables = data.get("tables")
    if not isinstance(tables, dict):
        raise HTTPException(status_code=400, detail="El JSON no tiene el formato de copia de seguridad esperado.")

    resumen = {}
    try:
        # 1) Usuarios: IDs nuevos, cliente_id fijo, saltando colisiones globales.
        cols_u = {c.key: c for c in sa_inspect(Usuario).mapper.columns}
        n_users = 0
        for fila in (tables.get("usuarios") or []):
            uname = (fila.get("username") or "").strip()
            email = (fila.get("email") or "").strip().lower() or None
            if not uname:
                continue
            existe = (
                db.query(Usuario)
                .filter(func.lower(Usuario.username) == uname.lower())
                .execution_options(skip_tenant=True)
                .first()
            )
            if existe:
                continue
            if email:
                dup_mail = (
                    db.query(Usuario)
                    .filter(func.lower(Usuario.email) == email)
                    .execution_options(skip_tenant=True)
                    .first()
                )
                if dup_mail:
                    email = None  # evita choque de email único; el usuario entra sin email
            kwargs = {}
            for k, v in fila.items():
                col = cols_u.get(k)
                if col is None or k in ("id", "cliente_id"):
                    continue
                kwargs[k] = _coerce_col(col, v)
            kwargs["email"] = email
            kwargs["cliente_id"] = cliente_id
            if not kwargs.get("password_hash"):
                kwargs["password_hash"] = pwd_context.hash(uuid.uuid4().hex)
            db.add(Usuario(**kwargs))
            n_users += 1
        db.flush()
        resumen["usuarios"] = n_users

        # 2) Resto de tablas: se preservan los IDs originales + cliente_id.
        for model in _IMPORT_ORDER:
            filas = tables.get(model.__tablename__, []) or []
            cols_map = {c.key: c for c in sa_inspect(model).mapper.columns}
            for fila in filas:
                kwargs = {}
                for k, v in fila.items():
                    col = cols_map.get(k)
                    if col is None or k == "cliente_id":
                        continue
                    kwargs[k] = _coerce_col(col, v)
                kwargs["cliente_id"] = cliente_id
                db.add(model(**kwargs))
            db.flush()
            resumen[model.__tablename__] = len(filas)

        db.commit()
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        db.rollback()
        raise HTTPException(status_code=400, detail=f"No se pudo importar: {type(e).__name__}: {str(e)[:300]}")

    # 3) Reajustar las secuencias de las tablas con IDs preservados (Postgres).
    for model in _IMPORT_ORDER:
        tbl = model.__tablename__
        pk_cols = [c.name for c in sa_inspect(model).mapper.primary_key]
        if pk_cols != ["id"]:
            continue  # p.ej. zona_polygons tiene PK compuesta, no lleva secuencia
        try:
            db.execute(text(
                f"SELECT setval(pg_get_serial_sequence('{tbl}', 'id'), "
                f"COALESCE((SELECT MAX(id) FROM {tbl}), 1))"
            ))
            db.commit()
        except Exception:
            db.rollback()

    return {"ok": True, "cliente_id": cliente_id, "importado": resumen}


# =============================
# PRODUCTOS
# =============================
@app.get("/productos")
def get_productos(
    db: Session = Depends(get_db),
    user: Usuario = Depends(require_permiso("productos.ver", escribir=False)),
):
    """
    Listado de productos con stock agregado y lotes vivos.

    OPTIMIZADO (sin N+1):
      - 1 query para productos.
      - 1 query para TODOS los inventarios de esos productos.
      - 1 query con window function para TODAS las caducidades.
    Total: 3 queries independientemente del número de productos.
    """
    rol_user = (user.rol or "").strip().lower()
    # Alcance "ocultar internos" (empresa externa por defecto): no ve productos
    # internos ni las columnas sensibles (stock mínimo, interno, precio).
    _perm_pr, scope_pr, _es_pr = permisos_efectivos(db, user)
    ocultar_internos = bool(scope_pr.get("ocultar_internos"))
    today = datetime.utcnow().date()
    warning_limit = today + timedelta(days=7)

    # ---------- 1. Productos ----------
    productos_q = db.query(Producto)
    if ocultar_internos:
        productos_q = productos_q.filter(
            or_(Producto.es_interno.is_(None), Producto.es_interno == False)
        )
    productos = productos_q.order_by(Producto.nombre_cientifico.asc()).all()

    if not productos:
        return []

    product_ids = [p.id for p in productos]

    # Reservas vigentes (stock comprometido por pedidos de salida vivos).
    reservas_map = _reservas_por_producto_tamano(db)

    # ---------- 2. Todos los inventarios en una sola query ----------
    inventarios_all = (
        db.query(InventarioLote)
        .filter(InventarioLote.producto_id.in_(product_ids))
        .all()
    )

    inv_by_product: dict[int, list[InventarioLote]] = {}
    for inv in inventarios_all:
        inv_by_product.setdefault(inv.producto_id, []).append(inv)

    # ---------- 3. Caducidad de cada (uuid_lote, producto, zona, tamano) en una sola query ----------
    # Usamos ROW_NUMBER() para quedarnos con el movimiento más reciente por combinación.
    from sqlalchemy import desc as _desc

    rn = (
        func.row_number()
        .over(
            partition_by=(
                MovimientoLoteDetalle.uuid_lote,
                MovimientoLoteDetalle.producto_id,
                MovimientoLoteDetalle.zona_destino,
                MovimientoLoteDetalle.tamano_destino,
            ),
            order_by=(_desc(Movimiento.fecha_movimiento), _desc(Movimiento.id)),
        )
        .label("rn")
    )

    sub = (
        db.query(
            MovimientoLoteDetalle.uuid_lote.label("uuid_lote"),
            MovimientoLoteDetalle.producto_id.label("producto_id"),
            MovimientoLoteDetalle.zona_destino.label("zona"),
            MovimientoLoteDetalle.tamano_destino.label("tamano"),
            Movimiento.fecha_caducidad.label("fecha_caducidad"),
            rn,
        )
        .join(Movimiento, Movimiento.id == MovimientoLoteDetalle.movimiento_id)
        .filter(Movimiento.fecha_caducidad.isnot(None))
        .filter(MovimientoLoteDetalle.producto_id.in_(product_ids))
        .subquery()
    )

    caducidad_rows = db.query(sub).filter(sub.c.rn == 1).all()

    cad_map: dict[tuple, date] = {
        (r.uuid_lote, r.producto_id, r.zona, r.tamano): r.fecha_caducidad
        for r in caducidad_rows
    }

    # ---------- 4. Construcción de la respuesta (todo en memoria, sin más DB) ----------
    out = []

    for p in productos:
        invs = inv_by_product.get(p.id, [])

        # Stock total: TODO el stock vivo del producto (sin filtrar por
        # fecha_disponibilidad). Si una entrada M35 marcó una fecha futura,
        # el stock se sigue contando aquí porque conceptualmente "está en el
        # vivero". La distinción de "disponible para servir AHORA" se aplica
        # en validaciones específicas de movimientos / pedidos, no en el
        # listado general.
        stock_total = 0
        stock_by_size: dict[str, int] = {}
        # Stock que AÚN NO está disponible por tener fecha de disponibilidad
        # futura (entradas M35 en maduración). Se cuenta como stock del vivero
        # (stock_by_size) pero NO como disponible para pedir/reservar.
        no_disp_by_size: dict[str, float] = {}
        for inv in invs:
            cantidad = float(inv.cantidad_disponible or 0)
            if cantidad <= 0:
                continue
            stock_total += cantidad
            tam = (inv.tamano or "").strip()
            # EXISTENCIAS SIN TAMAÑO.
            #
            # El tamaño es la maceta de una planta. Un saco de sustrato, un
            # tutor o un fitosanitario no tienen maceta, así que su inventario
            # se registra sin tamaño — y hasta ahora eso los dejaba fuera de
            # `stock_by_size`, que es de donde sale `disponible`. Resultado: un
            # producto con 500 unidades en stock aparecía con 0 disponibles.
            #
            # No es un fallo de la regla de tamaños de planta (`Material` ya
            # devuelve True ahí): es que nunca llegaba a evaluarse.
            #
            # Se agrupan bajo la clave vacía, que `_norm_tam` ya normaliza igual
            # y con la que las reservas de esas líneas se guardan también. Así
            # el tamaño ausente deja de ser un agujero y pasa a ser un grupo más.
            stock_by_size[tam] = stock_by_size.get(tam, 0) + cantidad
            fdisp = getattr(inv, "fecha_disponibilidad", None)
            if fdisp is not None and fdisp > today:
                no_disp_by_size[tam] = no_disp_by_size.get(tam, 0.0) + cantidad

        # Lotes vivos para mostrar caducidades: cantidad > 0 (sin filtrar por disponibilidad)
        lotes = []
        alertas_caducidad = []
        for inv in invs:
            cantidad = float(inv.cantidad_disponible or 0)
            if cantidad <= 0:
                continue
            fecha_cad = cad_map.get((inv.uuid_lote, p.id, inv.zona, inv.tamano))
            if not fecha_cad:
                continue

            if fecha_cad < today:
                estado = "caducado"
            elif fecha_cad <= warning_limit:
                estado = "proximo_a_caducar"
            else:
                estado = "vigente"

            lote_info = {
                "uuid_lote": inv.uuid_lote,
                "zona": inv.zona,
                "tamano": inv.tamano,
                "cantidad_disponible": cantidad,
                "fecha_caducidad": fecha_cad.isoformat(),
                "fecha_disponibilidad": inv.fecha_disponibilidad.isoformat() if inv.fecha_disponibilidad else None,
                "estado": estado,
            }

            lotes.append(lote_info)
            if fecha_cad <= warning_limit:
                alertas_caducidad.append(lote_info)

        # Disponible por tamaño = stock real − reservado − stock con fecha de
        # disponibilidad futura. Además se excluyen los tamaños que por reglas de
        # la planta NO cuentan como disponibles (semillero siempre; arbustos <M20;
        # árboles/palmeras <M35). Esos tamaños no se pueden pedir ni servir.
        reservado_total = 0.0
        no_disponible_total = 0.0
        disponible_by_size: dict[str, float] = {}
        for tam, qty in stock_by_size.items():
            if not _tamano_disponible_planta(p.categoria, p.subcategoria, tam):
                continue
            res = float(reservas_map.get((p.id, _norm_tam(tam)), 0.0))
            futuro = float(no_disp_by_size.get(tam, 0.0))
            reservado_total += min(res, qty)
            no_disponible_total += futuro
            disponible_by_size[tam] = max(qty - res - futuro, 0)
        disponible_total = sum(disponible_by_size.values())

        item = {
            "id": p.id,
            "sku": getattr(p, "sku", None),
            "complemento_arbol": getattr(p, "complemento_arbol", None),
            "nombre_cientifico": p.nombre_cientifico,
            "nombre_natural": p.nombre_natural,
            "nombre": p.nombre_natural or p.nombre_cientifico,
            "categoria": p.categoria,
            "subcategoria": p.subcategoria,
            "stock": stock_total,
            "stock_by_size": stock_by_size,
            "reservado": reservado_total,
            "no_disponible": no_disponible_total,
            "no_disponible_by_size": no_disp_by_size,
            "disponible": disponible_total,
            "disponible_by_size": disponible_by_size,
            "alertas_caducidad": alertas_caducidad,
            "lotes": lotes,
        }

        if not ocultar_internos:
            item["stock_minimo"] = p.stock_minimo
            item["es_interno"] = bool(getattr(p, "es_interno", False))
            _precio = getattr(p, "precio", None)
            item["precio"] = float(_precio) if _precio is not None else None

        out.append(item)

    return out


# =============================
# PRODUCTOS - ES_INTERNO
# =============================
class ProductoInternoUpdate(BaseModel):
    es_interno: bool


@app.patch("/productos/{producto_id}/es-interno")
def actualizar_producto_interno(
    producto_id: int,
    payload: ProductoInternoUpdate,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("productos.marcar_interno")),
):
    producto = db.query(Producto).filter(Producto.id == producto_id).first()
    if not producto:
        raise HTTPException(status_code=404, detail="Producto no encontrado")

    producto.es_interno = bool(payload.es_interno)
    db.commit()
    db.refresh(producto)

    return {
        "id": producto.id,
        "nombre_cientifico": producto.nombre_cientifico,
        "es_interno": bool(producto.es_interno),
    }


# =============================
# PRODUCTOS - CRUD
# =============================
class ProductoCreate(BaseModel):
    nombre_cientifico: str
    nombre_natural: Optional[str] = None
    categoria: str
    subcategoria: str
    stock_minimo: int = 0
    es_interno: bool = False
    precio: Optional[float] = None
    sku: Optional[str] = None
    complemento_arbol: Optional[str] = None


class ProductoUpdate(BaseModel):
    nombre_cientifico: Optional[str] = None
    nombre_natural: Optional[str] = None
    categoria: Optional[str] = None
    subcategoria: Optional[str] = None
    stock_minimo: Optional[int] = None
    es_interno: Optional[bool] = None
    precio: Optional[float] = None
    sku: Optional[str] = None
    complemento_arbol: Optional[str] = None


def _producto_dict(p: Producto) -> dict:
    precio = getattr(p, "precio", None)
    return {
        "id": p.id,
        "sku": getattr(p, "sku", None),
        "complemento_arbol": getattr(p, "complemento_arbol", None),
        "nombre_cientifico": p.nombre_cientifico,
        "nombre_natural": p.nombre_natural,
        "categoria": p.categoria,
        "subcategoria": p.subcategoria,
        "stock_minimo": int(p.stock_minimo or 0),
        "es_interno": bool(getattr(p, "es_interno", False)),
        "precio": float(precio) if precio is not None else None,
    }


@app.post("/productos")
def crear_producto(
    payload: ProductoCreate,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("productos.gestionar")),
):
    nombre_c = (payload.nombre_cientifico or "").strip()
    if not nombre_c:
        raise HTTPException(status_code=400, detail="El nombre científico es obligatorio")
    if not (payload.categoria or "").strip():
        raise HTTPException(status_code=400, detail="La categoría es obligatoria")
    if not (payload.subcategoria or "").strip():
        raise HTTPException(status_code=400, detail="La subcategoría es obligatoria")

    existente = db.query(Producto).filter(func.lower(Producto.nombre_cientifico) == nombre_c.lower()).first()
    if existente:
        raise HTTPException(status_code=409, detail=f"Ya existe un producto con nombre científico '{nombre_c}'")

    if payload.precio is not None and payload.precio < 0:
        raise HTTPException(status_code=400, detail="El precio no puede ser negativo")

    p = Producto(
        nombre_cientifico=nombre_c,
        nombre_natural=(payload.nombre_natural or "").strip() or None,
        categoria=payload.categoria.strip(),
        subcategoria=payload.subcategoria.strip(),
        stock_minimo=int(payload.stock_minimo or 0),
        es_interno=bool(payload.es_interno),
        precio=payload.precio,
        sku=((payload.sku or "").strip() or None),
        complemento_arbol=((payload.complemento_arbol or "").strip().lower() or None),
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    return _producto_dict(p)


@app.put("/productos/{producto_id}")
def actualizar_producto(
    producto_id: int,
    payload: ProductoUpdate,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("productos.gestionar")),
):
    producto = db.query(Producto).filter(Producto.id == producto_id).first()
    if not producto:
        raise HTTPException(status_code=404, detail="Producto no encontrado")

    if payload.nombre_cientifico is not None:
        nc = payload.nombre_cientifico.strip()
        if not nc:
            raise HTTPException(status_code=400, detail="El nombre científico no puede estar vacío")
        duplicado = (
            db.query(Producto)
            .filter(func.lower(Producto.nombre_cientifico) == nc.lower(), Producto.id != producto_id)
            .first()
        )
        if duplicado:
            raise HTTPException(status_code=409, detail=f"Ya existe otro producto con nombre científico '{nc}'")
        producto.nombre_cientifico = nc

    if payload.nombre_natural is not None:
        producto.nombre_natural = payload.nombre_natural.strip() or None
    if payload.categoria is not None:
        nueva_cat = payload.categoria.strip()
        if not nueva_cat:
            raise HTTPException(status_code=400, detail="La categoría no puede estar vacía")
        producto.categoria = nueva_cat
    if payload.subcategoria is not None:
        nueva_sub = payload.subcategoria.strip()
        if not nueva_sub:
            raise HTTPException(status_code=400, detail="La subcategoría no puede estar vacía")
        producto.subcategoria = nueva_sub
    if payload.stock_minimo is not None:
        if payload.stock_minimo < 0:
            raise HTTPException(status_code=400, detail="El stock mínimo no puede ser negativo")
        producto.stock_minimo = int(payload.stock_minimo)
    if payload.es_interno is not None:
        producto.es_interno = bool(payload.es_interno)
    if payload.precio is not None:
        if payload.precio < 0:
            raise HTTPException(status_code=400, detail="El precio no puede ser negativo")
        producto.precio = payload.precio
    if payload.sku is not None:
        producto.sku = payload.sku.strip() or None
    if payload.complemento_arbol is not None:
        producto.complemento_arbol = payload.complemento_arbol.strip().lower() or None

    db.commit()
    db.refresh(producto)
    return _producto_dict(producto)


@app.delete("/productos/{producto_id}")
def eliminar_producto(
    producto_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("productos.gestionar")),
):
    producto = db.query(Producto).filter(Producto.id == producto_id).first()
    if not producto:
        raise HTTPException(status_code=404, detail="Producto no encontrado")

    # No se puede eliminar si hay inventario vivo
    inv_con_stock = (
        db.query(InventarioLote)
        .filter(InventarioLote.producto_id == producto_id, InventarioLote.cantidad_disponible > 0)
        .count()
    )
    if inv_con_stock > 0:
        raise HTTPException(
            status_code=400,
            detail="No se puede eliminar: el producto tiene inventario vivo. Mueve o da de baja su stock primero.",
        )

    # Si tiene movimientos históricos, bloquear delete real y sugerir ocultar/inactivo
    mov_count = db.query(Movimiento).filter(Movimiento.producto_id == producto_id).count()
    ped_items_count = db.query(PedidoItem).filter(PedidoItem.producto_id == producto_id).count()
    # Una solicitud de modificación "add" puede referenciar un producto que aún no
    # tiene línea de pedido; también bloquea el borrado para no dejar FK colgando.
    pmi_count = db.query(PedidoModificacionItem).filter(PedidoModificacionItem.producto_id == producto_id).count()
    if mov_count > 0 or ped_items_count > 0 or pmi_count > 0:
        raise HTTPException(
            status_code=400,
            detail="No se puede eliminar: el producto tiene historial de movimientos o pedidos. Márcalo como interno para ocultarlo a la empresa externa.",
        )

    db.delete(producto)
    db.commit()
    return {"ok": True, "id": producto_id}


# =============================
# PRODUCTOS - IMPORT CSV / EXCEL
# =============================
def _parse_bool(value) -> bool:
    if value is None:
        return False
    s = str(value).strip().lower()
    return s in ("true", "1", "yes", "si", "sí", "y", "t", "verdadero")


@app.post("/productos/import")
async def importar_productos(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("productos.gestionar")),
):
    try:
        import pandas as pd  # lazy import
    except ImportError:
        raise HTTPException(status_code=500, detail="pandas no está instalado en el backend")

    try:
        content = await file.read()
        name = (file.filename or "").lower()
        buf = io.BytesIO(content)
        if name.endswith(".csv"):
            df = pd.read_csv(buf)
        elif name.endswith((".xlsx", ".xls")):
            df = pd.read_excel(buf)
        else:
            # Intenta CSV por defecto
            df = pd.read_csv(buf)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"No se pudo leer el archivo: {e}")

    # Normaliza columnas (acepta varias variantes)
    alias = {
        "nombre_cientifico": ["nombre_cientifico", "nombre cientifico", "nombre científico", "cientifico"],
        "nombre_natural":    ["nombre_natural", "nombre natural", "nombre comun", "nombre común", "comun"],
        "categoria":         ["categoria", "categoría"],
        "subcategoria":      ["subcategoria", "subcategoría"],
        "stock_minimo":      ["stock_minimo", "stock mínimo", "stock minimo", "minimo"],
        "es_interno":        ["es_interno", "interno", "internal"],
        "sku":               ["sku", "código", "codigo", "referencia", "ref", "cod"],
        "complemento_arbol": ["complemento_arbol", "complemento", "complemento árbol", "complemento arbol"],
    }

    cols_lower = {str(c).strip().lower(): c for c in df.columns}
    resolved = {}
    for canon, opts in alias.items():
        for o in opts:
            if o.lower() in cols_lower:
                resolved[canon] = cols_lower[o.lower()]
                break

    if "nombre_cientifico" not in resolved:
        raise HTTPException(status_code=400, detail="El archivo debe incluir la columna 'nombre_cientifico'")
    if "categoria" not in resolved:
        raise HTTPException(status_code=400, detail="El archivo debe incluir la columna 'categoria'")
    if "subcategoria" not in resolved:
        raise HTTPException(status_code=400, detail="El archivo debe incluir la columna 'subcategoria'")

    insertados = 0
    actualizados = 0
    saltados = 0
    errores = []

    for idx, row in df.iterrows():
        try:
            nc = str(row[resolved["nombre_cientifico"]]).strip()
            if not nc or nc.lower() == "nan":
                saltados += 1
                continue

            natural = None
            if "nombre_natural" in resolved:
                v = row[resolved["nombre_natural"]]
                if v is not None and str(v).strip().lower() != "nan":
                    natural = str(v).strip() or None

            cat = str(row[resolved["categoria"]]).strip()
            sub = str(row[resolved["subcategoria"]]).strip()
            if not cat or not sub or cat.lower() == "nan" or sub.lower() == "nan":
                errores.append(f"Fila {idx + 2}: categoría o subcategoría vacía")
                saltados += 1
                continue

            minimo = 0
            if "stock_minimo" in resolved:
                try:
                    v = row[resolved["stock_minimo"]]
                    minimo = int(float(v)) if v is not None and str(v).strip().lower() != "nan" else 0
                except (ValueError, TypeError):
                    minimo = 0
                if minimo < 0:
                    minimo = 0

            interno = False
            if "es_interno" in resolved:
                interno = _parse_bool(row[resolved["es_interno"]])

            # SKU: código/referencia alfanumérico. Si la columna existe pero la
            # celda está vacía, se deja en None (no se pisa con "nan").
            sku_val = None
            tiene_col_sku = "sku" in resolved
            if tiene_col_sku:
                v = row[resolved["sku"]]
                if v is not None and str(v).strip().lower() not in ("", "nan"):
                    sku_val = str(v).strip()

            comp_val = None
            tiene_col_comp = "complemento_arbol" in resolved
            if tiene_col_comp:
                v = row[resolved["complemento_arbol"]]
                if v is not None and str(v).strip().lower() not in ("", "nan"):
                    comp_val = str(v).strip().lower()

            existente = (
                db.query(Producto)
                .filter(func.lower(Producto.nombre_cientifico) == nc.lower())
                .first()
            )
            if existente:
                existente.nombre_natural = natural
                existente.categoria = cat
                existente.subcategoria = sub
                existente.stock_minimo = minimo
                existente.es_interno = interno
                # Solo se actualiza el SKU si el archivo trae esa columna, para no
                # borrar los SKU existentes al reimportar sin ella.
                if tiene_col_sku:
                    existente.sku = sku_val
                if tiene_col_comp:
                    existente.complemento_arbol = comp_val
                actualizados += 1
            else:
                p = Producto(
                    nombre_cientifico=nc,
                    nombre_natural=natural,
                    categoria=cat,
                    subcategoria=sub,
                    stock_minimo=minimo,
                    es_interno=interno,
                    sku=sku_val,
                    complemento_arbol=comp_val,
                )
                db.add(p)
                insertados += 1
        except Exception as e:
            errores.append(f"Fila {idx + 2}: {e}")
            saltados += 1

    db.commit()

    return {
        "ok": True,
        "insertados": insertados,
        "actualizados": actualizados,
        "saltados": saltados,
        "errores": errores[:50],  # no devolver listas enormes
    }


# =============================
# PACK DE COMPLEMENTOS DE ÁRBOL (configurable por ayuntamiento)
# =============================
# El admin/manager define las líneas del pack (qué producto complemento y cuánto
# por árbol). Al añadir un árbol a un pedido, el frontend lee estas líneas y
# ofrece los complementos. Leer el pack está abierto al ayuntamiento (lo necesita
# quien crea pedidos); editarlo exige la funcionalidad admin.pack_complementos.
class PackLineaCreate(BaseModel):
    producto_id: int
    cantidad_por_arbol: float
    tamano: Optional[str] = None


class PackLineaUpdate(BaseModel):
    cantidad_por_arbol: Optional[float] = None
    tamano: Optional[str] = None


def _pack_linea_dict(linea: PackComplementoLinea, prod: Optional[Producto] = None) -> dict:
    p = prod if prod is not None else getattr(linea, "producto", None)
    nombre = None
    sku = None
    subcat = None
    if p is not None:
        nombre = p.nombre_cientifico or p.nombre_natural or f"Producto #{p.id}"
        sku = getattr(p, "sku", None)
        subcat = p.subcategoria
    return {
        "id": linea.id,
        "producto_id": linea.producto_id,
        "producto_nombre": nombre,
        "producto_sku": sku,
        "producto_subcategoria": subcat,
        "cantidad_por_arbol": float(linea.cantidad_por_arbol or 0),
        "tamano": linea.tamano,
        "orden": int(linea.orden or 0),
    }


@app.get("/pack-complementos")
def listar_pack_complementos(
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    """Líneas del pack del ayuntamiento activo. Lectura abierta (la usa quien
    crea pedidos para ofrecer el pack al añadir un árbol)."""
    cid = _resolve_active_cliente_id(current_user, db)
    if cid is None:
        return {"lineas": []}
    lineas = (
        db.query(PackComplementoLinea)
        .filter(PackComplementoLinea.cliente_id == cid)
        .options(selectinload(PackComplementoLinea.producto))
        .execution_options(skip_tenant=True)
        .order_by(PackComplementoLinea.orden.asc(), PackComplementoLinea.id.asc())
        .all()
    )
    return {"lineas": [_pack_linea_dict(l) for l in lineas]}


@app.post("/pack-complementos", status_code=201)
def crear_pack_linea(
    payload: PackLineaCreate,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("admin.pack_complementos")),
):
    cid = _cliente_activo_o_400(current_user, db)
    prod = (
        db.query(Producto)
        .filter(Producto.id == payload.producto_id, Producto.cliente_id == cid)
        .execution_options(skip_tenant=True)
        .first()
    )
    if not prod:
        raise HTTPException(status_code=400, detail="El producto no existe en este ayuntamiento.")
    if payload.cantidad_por_arbol is None or payload.cantidad_por_arbol <= 0:
        raise HTTPException(status_code=400, detail="La cantidad por árbol debe ser mayor que 0.")
    # Evita duplicar el mismo producto+tamaño en el pack.
    tam = (payload.tamano or "").strip() or None
    dup = (
        db.query(PackComplementoLinea)
        .filter(
            PackComplementoLinea.cliente_id == cid,
            PackComplementoLinea.producto_id == prod.id,
            PackComplementoLinea.tamano.is_(None) if tam is None else PackComplementoLinea.tamano == tam,
        )
        .execution_options(skip_tenant=True)
        .first()
    )
    if dup:
        raise HTTPException(status_code=409, detail="Ese producto ya está en el pack con ese tamaño.")
    maxorden = (
        db.query(func.coalesce(func.max(PackComplementoLinea.orden), 0))
        .filter(PackComplementoLinea.cliente_id == cid)
        .execution_options(skip_tenant=True)
        .scalar()
    )
    linea = PackComplementoLinea(
        cliente_id=cid,
        producto_id=prod.id,
        cantidad_por_arbol=payload.cantidad_por_arbol,
        tamano=tam,
        orden=int(maxorden or 0) + 1,
    )
    db.add(linea)
    db.commit()
    db.refresh(linea)
    return _pack_linea_dict(linea, prod)


@app.put("/pack-complementos/{linea_id}")
def editar_pack_linea(
    linea_id: int,
    payload: PackLineaUpdate,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("admin.pack_complementos")),
):
    cid = _cliente_activo_o_400(current_user, db)
    linea = (
        db.query(PackComplementoLinea)
        .filter(PackComplementoLinea.id == linea_id, PackComplementoLinea.cliente_id == cid)
        .options(selectinload(PackComplementoLinea.producto))
        .execution_options(skip_tenant=True)
        .first()
    )
    if not linea:
        raise HTTPException(status_code=404, detail="Línea del pack no encontrada.")
    if payload.cantidad_por_arbol is not None:
        if payload.cantidad_por_arbol <= 0:
            raise HTTPException(status_code=400, detail="La cantidad por árbol debe ser mayor que 0.")
        linea.cantidad_por_arbol = payload.cantidad_por_arbol
    if payload.tamano is not None:
        linea.tamano = payload.tamano.strip() or None
    db.add(linea)
    db.commit()
    db.refresh(linea)
    return _pack_linea_dict(linea)


@app.delete("/pack-complementos/{linea_id}")
def eliminar_pack_linea(
    linea_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("admin.pack_complementos")),
):
    cid = _cliente_activo_o_400(current_user, db)
    linea = (
        db.query(PackComplementoLinea)
        .filter(PackComplementoLinea.id == linea_id, PackComplementoLinea.cliente_id == cid)
        .execution_options(skip_tenant=True)
        .first()
    )
    if not linea:
        raise HTTPException(status_code=404, detail="Línea del pack no encontrada.")
    db.delete(linea)
    db.commit()
    return {"ok": True, "deleted": linea_id}


# =============================
# CALENDARIO (agenda compartida por ayuntamiento)
# =============================
# Permisos gobernados por la matriz RBAC:
#   - calendario.ver   Lectura = ver el calendario; Sí = ver + CREAR citas.
#   - calendario.gestionar  = editar/borrar cualquier cita y configurar festivos
#     (por defecto solo el administrador del ayuntamiento; el superadmin siempre).
# Reglas de negocio (fieles a "Cambios Vivero"): no se fijan citas en fines de
# semana ni festivos; horas válidas 07:00–19:00 en tramos de 15 min; el borrado y
# la edición de una cita ya creada quedan reservados a quien tiene gestionar.

_CAL_HORA_MIN = 7
_CAL_HORA_MAX = 19  # 19:00 incluida


def _cal_csv_a_fechas(csv: str) -> list[str]:
    return [x.strip() for x in (csv or "").split(",") if x.strip()]


def _cal_es_dia_no_laborable(fecha: date, festivos: set[str]) -> bool:
    """True si es fin de semana (sáb/dom) o festivo configurado."""
    if fecha.weekday() >= 5:
        return True
    return fecha.isoformat() in festivos


def _cal_validar_hora(valor):
    """Devuelve 'HH:MM' válida o None (acepta vacío → None). Franja laboral
    07:00–19:00 en tramos de cuarto de hora (19:00 incluida)."""
    v = (valor or "").strip()
    if not v:
        return None
    try:
        hh, mm = v.split(":")
        hh_i, mm_i = int(hh), int(mm)
        en_franja = (_CAL_HORA_MIN <= hh_i <= _CAL_HORA_MAX - 1 and mm_i in (0, 15, 30, 45)) or (
            hh_i == _CAL_HORA_MAX and mm_i == 0
        )
        if en_franja:
            return f"{hh_i:02d}:{mm_i:02d}"
    except (ValueError, AttributeError):
        pass
    raise HTTPException(
        status_code=400,
        detail=f"Hora inválida: solo entre las 07:00 y las 19:00, en tramos de 15 minutos ({valor}).",
    )


def _cal_get_config(db: Session, cliente_id: int) -> CalendarioConfig:
    """Config del calendario del ayuntamiento (la crea vacía si no existe)."""
    cfg = (
        db.query(CalendarioConfig)
        .filter(CalendarioConfig.cliente_id == cliente_id)
        .execution_options(skip_tenant=True)
        .order_by(CalendarioConfig.id.asc())
        .first()
    )
    if cfg is None:
        cfg = CalendarioConfig(cliente_id=cliente_id, festivos="")
        db.add(cfg)
        db.commit()
        db.refresh(cfg)
    return cfg


def _cal_evento_dict(ev: CalendarioEvento) -> dict:
    return {
        "id": ev.id,
        "titulo": ev.titulo,
        "descripcion": ev.descripcion,
        "fecha": ev.fecha.isoformat() if ev.fecha else None,
        "hora_inicio": ev.hora_inicio,
        "hora_fin": ev.hora_fin,
        "created_by": ev.created_by,
    }


class CalendarioConfigIn(BaseModel):
    festivos: list[str] = []


class CalendarioEventoIn(BaseModel):
    titulo: str
    descripcion: Optional[str] = None
    fecha: str  # "YYYY-MM-DD"
    hora_inicio: Optional[str] = None
    hora_fin: Optional[str] = None


@app.get("/calendario/config")
def get_calendario_config(
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("calendario.ver", escribir=False)),
):
    """Festivos del ayuntamiento + qué puede hacer ESTE usuario (crear/gestionar)."""
    cid = _cliente_activo_o_400(current_user, db)
    cfg = _cal_get_config(db, cid)
    permisos, _scope, es_super = permisos_efectivos(db, current_user)
    return {
        "festivos": _cal_csv_a_fechas(cfg.festivos),
        "puede_ver": True,  # la dependencia ya lo garantiza
        "puede_crear": tiene_permiso(permisos, es_super, "calendario.ver", escribir=True),
        "puede_gestionar": tiene_permiso(permisos, es_super, "calendario.gestionar", escribir=True),
    }


@app.put("/calendario/config")
def put_calendario_config(
    payload: CalendarioConfigIn,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("calendario.gestionar")),
):
    """Configura los festivos del ayuntamiento (solo quien tiene gestionar)."""
    cid = _cliente_activo_o_400(current_user, db)
    cfg = _cal_get_config(db, cid)

    vistos: list[str] = []
    for x in (payload.festivos or []):
        s = str(x).strip()
        if not s:
            continue
        try:
            iso = date.fromisoformat(s).isoformat()
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Festivo con fecha inválida: {x}")
        if iso not in vistos:
            vistos.append(iso)
    cfg.festivos = ",".join(sorted(vistos))
    cfg.updated_by = current_user.username
    db.add(cfg)
    db.commit()
    db.refresh(cfg)
    return {"festivos": _cal_csv_a_fechas(cfg.festivos)}


@app.get("/calendario/eventos")
def list_calendario_eventos(
    desde: Optional[str] = None,
    hasta: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("calendario.ver", escribir=False)),
):
    q = db.query(CalendarioEvento)
    try:
        if desde:
            q = q.filter(CalendarioEvento.fecha >= date.fromisoformat(desde))
        if hasta:
            q = q.filter(CalendarioEvento.fecha <= date.fromisoformat(hasta))
    except ValueError:
        raise HTTPException(status_code=400, detail="Rango de fechas inválido.")
    eventos = q.order_by(
        CalendarioEvento.fecha.asc(), CalendarioEvento.hora_inicio.asc().nullsfirst()
    ).all()
    return [_cal_evento_dict(e) for e in eventos]


@app.post("/calendario/eventos", status_code=201)
def crear_calendario_evento(
    payload: CalendarioEventoIn,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("calendario.ver")),
):
    """Crea una cita. Exige calendario.ver a nivel 'Sí' (escritura)."""
    cid = _cliente_activo_o_400(current_user, db)
    cfg = _cal_get_config(db, cid)
    festivos = set(_cal_csv_a_fechas(cfg.festivos))
    titulo = (payload.titulo or "").strip()
    if not titulo:
        raise HTTPException(status_code=400, detail="El título es obligatorio.")
    try:
        fecha = date.fromisoformat((payload.fecha or "").strip())
    except ValueError:
        raise HTTPException(status_code=400, detail="Fecha inválida.")
    if _cal_es_dia_no_laborable(fecha, festivos):
        raise HTTPException(
            status_code=400,
            detail="No se pueden fijar citas en días no laborables (fines de semana o festivos).",
        )
    ev = CalendarioEvento(
        cliente_id=cid,
        titulo=titulo[:200],
        descripcion=(payload.descripcion or "").strip() or None,
        fecha=fecha,
        hora_inicio=_cal_validar_hora(payload.hora_inicio),
        hora_fin=_cal_validar_hora(payload.hora_fin),
        created_by=current_user.username,
    )
    db.add(ev)
    db.commit()
    db.refresh(ev)
    return _cal_evento_dict(ev)


@app.put("/calendario/eventos/{evento_id}")
def actualizar_calendario_evento(
    evento_id: int,
    payload: CalendarioEventoIn,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("calendario.gestionar")),
):
    """Edita una cita ya creada. Reservado a quien tiene gestionar (admin)."""
    cid = _cliente_activo_o_400(current_user, db)
    cfg = _cal_get_config(db, cid)
    festivos = set(_cal_csv_a_fechas(cfg.festivos))
    ev = (
        db.query(CalendarioEvento)
        .filter(CalendarioEvento.id == evento_id, CalendarioEvento.cliente_id == cid)
        .execution_options(skip_tenant=True)
        .first()
    )
    if not ev:
        raise HTTPException(status_code=404, detail="Cita no encontrada.")
    titulo = (payload.titulo or "").strip()
    if not titulo:
        raise HTTPException(status_code=400, detail="El título es obligatorio.")
    try:
        nueva_fecha = date.fromisoformat((payload.fecha or "").strip())
    except ValueError:
        raise HTTPException(status_code=400, detail="Fecha inválida.")
    if _cal_es_dia_no_laborable(nueva_fecha, festivos):
        raise HTTPException(
            status_code=400,
            detail="No se pueden fijar citas en días no laborables (fines de semana o festivos).",
        )
    ev.fecha = nueva_fecha
    ev.titulo = titulo[:200]
    ev.descripcion = (payload.descripcion or "").strip() or None
    ev.hora_inicio = _cal_validar_hora(payload.hora_inicio)
    ev.hora_fin = _cal_validar_hora(payload.hora_fin)
    db.add(ev)
    db.commit()
    db.refresh(ev)
    return _cal_evento_dict(ev)


@app.delete("/calendario/eventos/{evento_id}")
def borrar_calendario_evento(
    evento_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("calendario.gestionar")),
):
    """Borra una cita. Reservado a quien tiene gestionar (admin/superadmin)."""
    cid = _cliente_activo_o_400(current_user, db)
    ev = (
        db.query(CalendarioEvento)
        .filter(CalendarioEvento.id == evento_id, CalendarioEvento.cliente_id == cid)
        .execution_options(skip_tenant=True)
        .first()
    )
    if not ev:
        raise HTTPException(status_code=404, detail="Cita no encontrada.")
    db.delete(ev)
    db.commit()
    return {"ok": True, "deleted": evento_id}


# =============================
# PEDIDOS
# =============================
@app.get("/pedidos")
def get_pedidos(
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("pedidos.ver", escribir=False)),
):
    # Transiciona pedidos vencidos y repara los que ya están totalmente
    # servidos pero quedaron colgados en APROBADO_PARCIAL, antes de listar.
    _transicionar_pedidos_caducados(db)
    _transicionar_pedidos_servidos(db)

    rol = (current_user.rol or "").strip().lower()
    # Alcance de datos del rol (casillas de la matriz), no el nombre del rol: así
    # un rol personalizado con "solo sus pedidos" o "solo reposiciones aprobadas"
    # recibe el mismo filtrado que empresa externa / proveedor.
    _perm, scope, _es_super = permisos_efectivos(db, current_user)
    # Eager-loading para evitar N+1: los items, su producto y sus movimientos se
    # cargan en pocas consultas en vez de una por cada item al serializar.
    q = db.query(Pedido).options(
        selectinload(Pedido.items).selectinload(PedidoItem.producto),
        selectinload(Pedido.items).selectinload(PedidoItem.movimientos),
        selectinload(Pedido.modificaciones).selectinload(PedidoModificacion.items).selectinload(PedidoModificacionItem.producto),
    )

    # Empresa externa: ve dos tipos de pedidos.
    #   1) Sus propios pedidos (cualquier estado), independientemente del tipo.
    #   2) Pedidos de reposición que ya tengan items aprobados (APROBADO,
    #      APROBADO_PARCIAL o SERVIDO) — son los que puede empezar a servir.
    #      APROBADO_PARCIAL se incluye para no perder la esencia de la
    #      aprobación parcial: el proveedor puede servir los items ya
    #      aprobados aunque queden otros pendientes de decisión.
    if scope.get("solo_sus_pedidos"):
        q = q.filter(
            or_(
                # Caso 1: sus propios pedidos
                Pedido.solicitante_username == current_user.username,
                # Caso 2: reposiciones con items servibles
                and_(
                    func.lower(Pedido.tipo) == "reposicion",
                    func.upper(Pedido.estado).in_(SERVICEABLE_STATES),
                ),
            )
        )

    # Alcance "solo reposiciones aprobadas" (proveedor por defecto): solo ve los
    # pedidos de REPOSICIÓN con al menos un item aprobado o servido. Nunca
    # pedidos de salida, ni reposiciones aún sin aprobación.
    if scope.get("solo_reposiciones_aprobadas"):
        q = q.filter(
            and_(
                func.lower(Pedido.tipo) == "reposicion",
                func.upper(Pedido.estado).in_(SERVICEABLE_STATES),
            )
        )

    pedidos = q.order_by(Pedido.id.desc()).all()
    out = [_pedido_to_dict(p, viewer_role=rol) for p in pedidos]
    # Tras recortar items, descarta los pedidos que quedaron sin líneas visibles
    # (p.ej. todo lo aprobado ya SERVIDO y el resto denegado — nada que servir ni
    # auditar). Aplica al alcance "solo reposiciones aprobadas".
    if scope.get("solo_reposiciones_aprobadas"):
        out = [p for p in out if p.get("items")]
    return out


@app.post("/pedidos")
def create_pedido(
    payload: PedidoCreate,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("pedidos.crear")),
):
    if not payload.items or len(payload.items) == 0:
        raise HTTPException(status_code=400, detail="Debes añadir al menos una línea al pedido")

    tipo_pedido = (payload.tipo or "salida").strip().lower()
    if tipo_pedido not in ("salida", "reposicion"):
        raise HTTPException(status_code=400, detail="Tipo de pedido inválido")

    # Pedir una reposición ("Pedir más") es su propia funcionalidad en la matriz
    # (productos.reposicion). Crear un pedido de reposición exige ese permiso,
    # además de poder crear pedidos. Así, por defecto, la empresa externa (sin
    # productos.reposicion) no puede generar reposiciones: ella las recibe y sirve.
    user_role = (current_user.rol or "").strip().lower()
    if tipo_pedido == "reposicion":
        _perm_cp, _scope_cp, _es_cp = permisos_efectivos(db, current_user)
        if not tiene_permiso(_perm_cp, _es_cp, "productos.reposicion", escribir=True):
            raise HTTPException(
                status_code=403,
                detail="Tu rol no puede crear pedidos de reposición.",
            )

    if tipo_pedido == "salida":
        if not payload.distrito_destino or not payload.barrio_destino or not payload.direccion_destino:
            raise HTTPException(status_code=400, detail="Debes indicar distrito, barrio y dirección de destino")

    # Transiciona pedidos vencidos para que su stock deje de contar como
    # reservado, y calcula las reservas vigentes una sola vez.
    if tipo_pedido == "salida":
        _transicionar_pedidos_caducados(db)
        reservas_map = _reservas_por_producto_tamano(db)
    else:
        reservas_map = {}
    solicitado_local: dict = {}

    for item in payload.items:
        if item.cantidad <= 0:
            raise HTTPException(status_code=400, detail="Todas las cantidades deben ser mayores que 0")

        if not item.tamano or not str(item.tamano).strip():
            raise HTTPException(status_code=400, detail="Cada línea del pedido debe incluir un tamaño")

        producto = db.query(Producto).filter(Producto.id == item.producto_id).first()
        if not producto:
            raise HTTPException(status_code=404, detail=f"Producto no encontrado: {item.producto_id}")

        if tipo_pedido == "salida":
            if not _tamano_disponible_planta(producto.categoria, producto.subcategoria, item.tamano):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"{producto.nombre_cientifico}: el tamaño {item.tamano} no está "
                        f"disponible para pedidos (semillero o tamaño insuficiente para su tipo)."
                    ),
                )
            stock_total = _stock_total_producto_tamano(db, item.producto_id, item.tamano)
            key = (int(item.producto_id), _norm_tam(item.tamano))
            reservado = float(reservas_map.get(key, 0.0))
            ya_pedido = float(solicitado_local.get(key, 0.0))
            disponible = stock_total - reservado - ya_pedido

            if item.cantidad > disponible:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Stock insuficiente para {producto.nombre_cientifico} "
                        f"en tamaño {item.tamano}. Disponible={disponible:g} "
                        f"(stock {stock_total:g} − {reservado:g} reservado por otros pedidos), "
                        f"solicitado={item.cantidad:g}"
                    ),
                )
            solicitado_local[key] = ya_pedido + float(item.cantidad)

    # Caducidad de pedido: TODOS los pedidos caducan a los 15 días (máximo)
    # desde su creación. Si nadie los gestiona/recoge en ese plazo, se liberan.
    fecha_cad_pedido = datetime.utcnow().date() + timedelta(days=15)

    pedido = Pedido(
        solicitante_username=current_user.username,
        estado="RESERVA",
        tipo=tipo_pedido,
        nota=payload.nota,
        distrito_destino=payload.distrito_destino if tipo_pedido == "salida" else None,
        barrio_destino=payload.barrio_destino if tipo_pedido == "salida" else None,
        direccion_destino=payload.direccion_destino if tipo_pedido == "salida" else None,
        fecha_caducidad=fecha_cad_pedido,
    )
    db.add(pedido)
    db.flush()

    for item in payload.items:
        # Destino efectivo de la línea: el propio de la línea (pedidos con
        # varios destinos) o, si no lo trae, el del pedido (un solo destino).
        if tipo_pedido == "salida":
            it_distrito = item.distrito_destino or payload.distrito_destino or None
            it_barrio = item.barrio_destino or payload.barrio_destino or None
            it_direccion = item.direccion_destino or payload.direccion_destino or None
        else:
            it_distrito = it_barrio = it_direccion = None
        db.add(
            PedidoItem(
                pedido_id=pedido.id,
                producto_id=item.producto_id,
                tamano=item.tamano,
                cantidad=item.cantidad,
                cantidad_servida=0,
                distrito_destino=it_distrito,
                barrio_destino=it_barrio,
                direccion_destino=it_direccion,
            )
        )

    db.commit()
    db.refresh(pedido)

    # Notify managers — they have a new pedido waiting for their decision.
    warnings = _notificar_pedido_creado(db, pedido)

    return _pedido_to_dict(pedido, warnings=warnings)


@app.put("/pedidos/{pedido_id}")
def update_pedido(
    pedido_id: int,
    payload: PedidoCreate,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("pedidos.editar")),
):
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).first()
    if not pedido:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")

    _asegurar_no_caducado(pedido, db)

    estado_normalizado = (pedido.estado or "").upper()
    if estado_normalizado != "RESERVA":
        raise HTTPException(status_code=400, detail="Solo se pueden editar pedidos en estado RESERVA")

    if not payload.items or len(payload.items) == 0:
        raise HTTPException(status_code=400, detail="Debes añadir al menos una línea al pedido")

    tipo_pedido = (getattr(pedido, "tipo", "salida") or "salida").strip().lower()

    if tipo_pedido == "salida":
        if not payload.distrito_destino or not payload.barrio_destino or not payload.direccion_destino:
            raise HTTPException(status_code=400, detail="Debes indicar distrito, barrio y dirección de destino")

    # Reservas vigentes EXCLUYENDO este pedido (sus propias líneas no cuentan
    # contra sí mismo al re-editarlo).
    if tipo_pedido == "salida":
        _transicionar_pedidos_caducados(db)
        reservas_map = _reservas_por_producto_tamano(db, exclude_pedido_id=pedido_id)
    else:
        reservas_map = {}
    solicitado_local: dict = {}

    for item in payload.items:
        if item.cantidad <= 0:
            raise HTTPException(status_code=400, detail="Todas las cantidades deben ser mayores que 0")

        if not item.tamano or not str(item.tamano).strip():
            raise HTTPException(status_code=400, detail="Cada línea del pedido debe incluir un tamaño")

        producto = db.query(Producto).filter(Producto.id == item.producto_id).first()
        if not producto:
            raise HTTPException(status_code=404, detail=f"Producto no encontrado: {item.producto_id}")

        if tipo_pedido == "salida":
            if not _tamano_disponible_planta(producto.categoria, producto.subcategoria, item.tamano):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"{producto.nombre_cientifico}: el tamaño {item.tamano} no está "
                        f"disponible para pedidos (semillero o tamaño insuficiente para su tipo)."
                    ),
                )
            stock_total = _stock_total_producto_tamano(db, item.producto_id, item.tamano)
            key = (int(item.producto_id), _norm_tam(item.tamano))
            reservado = float(reservas_map.get(key, 0.0))
            ya_pedido = float(solicitado_local.get(key, 0.0))
            disponible = stock_total - reservado - ya_pedido

            if item.cantidad > disponible:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Stock insuficiente para {producto.nombre_cientifico} "
                        f"en tamaño {item.tamano}. Disponible={disponible:g} "
                        f"(stock {stock_total:g} − {reservado:g} reservado por otros pedidos), "
                        f"solicitado={item.cantidad:g}"
                    ),
                )
            solicitado_local[key] = ya_pedido + float(item.cantidad)

    pedido.nota = payload.nota
    if tipo_pedido == "salida":
        pedido.distrito_destino = payload.distrito_destino
        pedido.barrio_destino = payload.barrio_destino
        pedido.direccion_destino = payload.direccion_destino

    for existing in list(pedido.items):
        db.delete(existing)

    db.flush()

    for item in payload.items:
        if tipo_pedido == "salida":
            it_distrito = item.distrito_destino or payload.distrito_destino or None
            it_barrio = item.barrio_destino or payload.barrio_destino or None
            it_direccion = item.direccion_destino or payload.direccion_destino or None
        else:
            it_distrito = it_barrio = it_direccion = None
        db.add(
            PedidoItem(
                pedido_id=pedido.id,
                producto_id=item.producto_id,
                tamano=item.tamano,
                cantidad=item.cantidad,
                cantidad_servida=0,
                distrito_destino=it_distrito,
                barrio_destino=it_barrio,
                direccion_destino=it_direccion,
            )
        )

    db.commit()
    db.refresh(pedido)
    return _pedido_to_dict(pedido)


@app.post("/pedidos/{pedido_id}/cancelar")
def cancelar_pedido_endpoint(
    pedido_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("pedidos.editar")),
):
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).first()
    if not pedido:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")

    _asegurar_no_caducado(pedido, db)

    estado = (pedido.estado or "").upper()
    if estado != "RESERVA":
        raise HTTPException(status_code=400, detail="Solo se pueden cancelar pedidos en estado RESERVA")

    pedido.estado = "CANCELADO"
    db.commit()
    db.refresh(pedido)
    return _pedido_to_dict(pedido)


@app.delete("/pedidos/{pedido_id}")
def eliminar_pedido(
    pedido_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("pedidos.eliminar")),
):
    """Elimina un pedido por completo (para limpiar pedidos de prueba). Solo
    admin. No revierte stock: borra el pedido, sus líneas (cascade), sus
    movimientos asociados y el detalle de lote de esos movimientos.

    El pedido se busca ya acotado al ayuntamiento activo (auto-filtro de
    tenant.py). Los borrados en bloque NO pasan por ese auto-filtro, así que se
    acotan a mano por cliente_id."""
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).first()
    if not pedido:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")

    cid = tenant.get_session_cliente(db)

    # 1) Detalle de lote de los movimientos del pedido, luego los movimientos.
    movs = db.query(Movimiento).filter(Movimiento.pedido_id == pedido_id).all()
    mov_ids = [m.id for m in movs]
    if mov_ids:
        det_q = db.query(MovimientoLoteDetalle).filter(
            MovimientoLoteDetalle.movimiento_id.in_(mov_ids)
        )
        if cid is not None:
            det_q = det_q.filter(MovimientoLoteDetalle.cliente_id == cid)
        det_q.delete(synchronize_session=False)

    mov_q = db.query(Movimiento).filter(Movimiento.pedido_id == pedido_id)
    if cid is not None:
        mov_q = mov_q.filter(Movimiento.cliente_id == cid)
    mov_q.delete(synchronize_session=False)

    # 2) El pedido (sus items —y modificaciones, si las hubiera— por cascade ORM).
    db.delete(pedido)
    db.commit()
    return {"ok": True, "deleted": pedido_id}


# =============================
# DEVOLUCIÓN DE MATERIAL DE PEDIDOS SERVIDOS
# =============================
# La empresa externa reintegra lo que le sobró de un pedido ya servido. Se
# registra una ENTRADA asociada al pedido, reingresando al MISMO lote (UUID) del
# que salió para conservar la trazabilidad, con tope por línea (lo servido menos
# lo ya devuelto). Distinto de la devolución de PRÉSTAMOS (es_devolucion).

class DevolucionLineaCreate(BaseModel):
    pedido_item_id: int
    cantidad: float = Field(gt=0)
    zona_destino: str = Field(min_length=1)
    fecha_disponibilidad: Optional[date] = None


class DevolucionPedidoCreate(BaseModel):
    lineas: list[DevolucionLineaCreate] = Field(min_length=1)
    nota: Optional[str] = None


def _uuid_origen_de_linea(db: Session, pedido_item_id: int) -> Optional[str]:
    """UUID del lote del que SALIÓ esa línea al servirse, para reingresar al
    mismo lote. Se toma del movimiento de SALIDA más reciente de la línea (su
    `uuid_lote` puede llevar varios unidos por comas: se usa el primero)."""
    mov = (
        db.query(Movimiento)
        .filter(
            Movimiento.pedido_item_id == pedido_item_id,
            func.lower(Movimiento.tipo_movimiento) == "salida",
        )
        .order_by(Movimiento.id.desc())
        .first()
    )
    if mov and (mov.uuid_lote or "").strip():
        return (mov.uuid_lote.split(",")[0] or "").strip() or None
    return None


@app.post("/pedidos/{pedido_id}/devoluciones")
def devolver_material_pedido(
    pedido_id: int,
    payload: DevolucionPedidoCreate,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("pedidos.devolucion")),
):
    """Registra la devolución de material de un pedido de SALIDA ya servido. No
    cambia el estado del pedido (sigue SERVIDO). Todo queda acotado al
    ayuntamiento activo por el auto-filtro de tenant.py; las filas nuevas
    (movimiento, inventario, lote, detalle) reciben el cliente_id automáticamente."""
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).first()
    if not pedido:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")
    if (getattr(pedido, "tipo", "salida") or "salida").strip().lower() == "reposicion":
        raise HTTPException(
            status_code=400,
            detail="Solo los pedidos de salida admiten devolución de material.",
        )

    hoy = datetime.utcnow().date()
    resultados = []
    for ln in payload.lineas:
        item = (
            db.query(PedidoItem)
            .filter(PedidoItem.id == ln.pedido_item_id, PedidoItem.pedido_id == pedido_id)
            .first()
        )
        if not item:
            raise HTTPException(status_code=400, detail="La línea no pertenece a este pedido.")

        cant = float(ln.cantidad)
        if cant <= 0:
            raise HTTPException(status_code=400, detail="La cantidad a devolver debe ser mayor que 0.")

        servida = float(item.cantidad_servida or 0)
        devuelta = float(item.cantidad_devuelta or 0)
        devolvible = servida - devuelta
        if cant > devolvible + 1e-9:
            raise HTTPException(
                status_code=400,
                detail=f"No puedes devolver {cant:g} de esa línea (máximo devolvible: {devolvible:g}).",
            )

        zona = (ln.zona_destino or "").strip()
        if not zona:
            raise HTTPException(status_code=400, detail="Indica la zona de destino de la devolución.")
        if ln.fecha_disponibilidad is not None and ln.fecha_disponibilidad <= hoy:
            raise HTTPException(status_code=400, detail="La fecha de disponibilidad debe ser futura.")

        tam = item.tamano
        # Reingreso al MISMO lote del que salió (trazabilidad). Si no hay traza
        # (datos antiguos), se abre un lote nuevo.
        origen_uuid = _uuid_origen_de_linea(db, item.id)
        if not origen_uuid:
            origen_uuid = str(uuid.uuid4())
            db.add(
                Lote(
                    uuid_lote=origen_uuid,
                    producto_id=item.producto_id,
                    cantidad_inicial=cant,
                    tamano_inicial=tam,
                    origen_tipo="Empresa Externa",
                    origen_referencia=None,
                    zona_inicial=zona,
                    created_by=current_user.username,
                )
            )

        movimiento = Movimiento(
            pedido_id=pedido_id,
            pedido_item_id=item.id,
            uuid_lote=origen_uuid,
            producto_id=item.producto_id,
            tipo_movimiento="entrada",
            origen_tipo="Empresa Externa",
            destino_tipo="Vivero",
            zona_destino=zona,
            tamano_destino=tam,
            cantidad=cant,
            es_devolucion_pedido=True,
            es_devolucion=False,
            observaciones=payload.nota,
            fecha_movimiento=datetime.utcnow(),
            fecha_disponibilidad=ln.fecha_disponibilidad,
            created_by=current_user.username,
        )
        db.add(movimiento)
        db.flush()

        inv = (
            db.query(InventarioLote)
            .filter(
                InventarioLote.uuid_lote == origen_uuid,
                InventarioLote.producto_id == item.producto_id,
                InventarioLote.zona == zona,
                InventarioLote.tamano == tam,
            )
            .first()
        )
        if inv:
            inv.cantidad_disponible = float(inv.cantidad_disponible or 0) + cant
            if ln.fecha_disponibilidad is not None:
                inv.fecha_disponibilidad = ln.fecha_disponibilidad
        else:
            db.add(
                InventarioLote(
                    uuid_lote=origen_uuid,
                    producto_id=item.producto_id,
                    zona=zona,
                    tamano=tam,
                    cantidad_disponible=cant,
                    fecha_disponibilidad=ln.fecha_disponibilidad,
                )
            )

        db.add(
            MovimientoLoteDetalle(
                movimiento_id=movimiento.id,
                uuid_lote=origen_uuid,
                producto_id=item.producto_id,
                zona_origen=None,
                zona_destino=zona,
                tamano_origen=None,
                tamano_destino=tam,
                cantidad=cant,
            )
        )

        item.cantidad_devuelta = devuelta + cant
        resultados.append({
            "pedido_item_id": item.id,
            "cantidad_devuelta": float(item.cantidad_devuelta),
            "devolvible_restante": round(servida - float(item.cantidad_devuelta), 3),
        })

    db.commit()
    return {"ok": True, "pedido_id": pedido_id, "devoluciones": resultados}


# =============================
# MODIFICACIONES DE PEDIDO
# =============================
# Un técnico/gestor solicita cambios sobre un pedido YA aprobado. Cada cambio
# (add/update/remove) queda en RESERVA hasta que el responsable lo decide.
# Mientras haya una modificación PENDIENTE el pedido se "congela" (no servible).
class PedidoModCambioIn(BaseModel):
    tipo: str                              # add | update | remove
    pedido_item_id: Optional[int] = None   # línea afectada (update/remove)
    producto_id: int
    tamano: Optional[str] = None
    cantidad_propuesta: float = 0


class PedidoModificacionCreate(BaseModel):
    nota: Optional[str] = None
    cambios: list[PedidoModCambioIn]


class PedidoModDecidirRequest(BaseModel):
    approved_item_ids: Optional[list[int]] = None
    denied_item_ids: Optional[list[int]] = None
    motivo_denegacion: Optional[str] = None


@app.post("/pedidos/{pedido_id}/modificaciones")
def solicitar_modificacion_pedido(
    pedido_id: int,
    payload: PedidoModificacionCreate,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("pedidos.modificacion")),
):
    """El técnico (o gestor/admin) solicita cambios sobre un pedido aprobado.
    Cada cambio (add/update/remove) queda en RESERVA hasta que el responsable lo
    decide. Mientras haya una modificación PENDIENTE el pedido no se puede servir."""
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).first()
    if not pedido:
        raise HTTPException(status_code=404, detail="Pedido no encontrado.")
    _asegurar_no_caducado(pedido, db)

    estado = (pedido.estado or "").upper()
    if estado not in ("APROBADO", "APROBADO_PARCIAL", "SERVIDO"):
        raise HTTPException(status_code=400, detail="Solo se puede modificar un pedido aprobado o en servicio.")
    if _modificacion_pendiente(pedido) is not None:
        raise HTTPException(status_code=400, detail="Este pedido ya tiene una modificación pendiente de decidir.")

    items_by_id = {it.id: it for it in (pedido.items or [])}
    cambios_orm: list[PedidoModificacionItem] = []

    for c in (payload.cambios or []):
        tipo = (c.tipo or "").strip().lower()
        if tipo not in ("add", "update", "remove"):
            raise HTTPException(status_code=400, detail=f"Tipo de cambio no válido: {c.tipo}")

        if tipo in ("update", "remove"):
            item = items_by_id.get(c.pedido_item_id)
            if not item:
                raise HTTPException(status_code=400, detail="Una de las líneas a modificar no pertenece al pedido.")
            actual = float(item.cantidad or 0)
            servida = float(item.cantidad_servida or 0)
            propuesta = 0.0 if tipo == "remove" else float(c.cantidad_propuesta or 0)
            if tipo == "update":
                if propuesta < 0:
                    raise HTTPException(status_code=400, detail="La cantidad propuesta no puede ser negativa.")
                if propuesta == actual:
                    continue  # sin cambio real
            if propuesta < servida:
                raise HTTPException(
                    status_code=400,
                    detail=f"No puedes dejar una línea por debajo de lo ya servido ({servida:g}).",
                )
            cambios_orm.append(PedidoModificacionItem(
                tipo=tipo, pedido_item_id=item.id, producto_id=item.producto_id,
                tamano=item.tamano, cantidad_actual=actual, cantidad_propuesta=propuesta,
                estado="RESERVA",
            ))
        else:  # add
            producto = db.query(Producto).filter(Producto.id == c.producto_id).first()
            if not producto:
                raise HTTPException(status_code=404, detail="Producto a añadir no encontrado.")
            propuesta = float(c.cantidad_propuesta or 0)
            if propuesta <= 0:
                raise HTTPException(status_code=400, detail="La cantidad del producto a añadir debe ser mayor que 0.")
            cambios_orm.append(PedidoModificacionItem(
                tipo="add", pedido_item_id=None, producto_id=producto.id,
                tamano=(c.tamano or None), cantidad_actual=0, cantidad_propuesta=propuesta,
                estado="RESERVA",
            ))

    if not cambios_orm:
        raise HTTPException(status_code=400, detail="No has indicado ningún cambio.")

    mod = PedidoModificacion(
        pedido_id=pedido.id, estado="PENDIENTE",
        nota=(payload.nota or None), created_by=current_user.username,
    )
    mod.items = cambios_orm
    db.add(mod)
    # El pedido vuelve a RESERVA (pendiente de decidir): así desaparece de la
    # lista del técnico (que solo ve APROBADO/APROBADO_PARCIAL) y reaparece en
    # Aprobaciones. Las líneas conservan su estado_item; al resolver la
    # modificación, recompute_pedido_estado restaura el estado real.
    pedido.estado = "RESERVA"
    db.commit()
    db.refresh(pedido)
    return _pedido_to_dict(pedido)


@app.post("/pedidos/modificaciones/{mod_id}/decidir")
def decidir_modificacion_pedido(
    mod_id: int,
    payload: PedidoModDecidirRequest,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("aprobaciones.modificaciones")),
):
    """El responsable aprueba o deniega cada cambio de la modificación. Los
    cambios aprobados se aplican al pedido; el pedido se descongela."""
    mod = db.query(PedidoModificacion).filter(PedidoModificacion.id == mod_id).first()
    if not mod:
        raise HTTPException(status_code=404, detail="Modificación no encontrada.")
    if (mod.estado or "").upper() != "PENDIENTE":
        raise HTTPException(status_code=400, detail="Esta modificación ya ha sido resuelta.")

    pedido = mod.pedido
    cambios_by_id = {ci.id: ci for ci in (mod.items or [])}
    reserva_ids = {ci.id for ci in (mod.items or []) if (ci.estado or "").upper() == "RESERVA"}

    approved = list(payload.approved_item_ids or [])
    denied = list(payload.denied_item_ids or [])
    referenced = set(approved) | set(denied)

    bogus = [i for i in referenced if i not in cambios_by_id]
    if bogus:
        raise HTTPException(status_code=400, detail=f"Cambios {bogus} no pertenecen a la modificación.")
    overlap = set(approved) & set(denied)
    if overlap:
        raise HTTPException(status_code=400, detail=f"Cambios {sorted(overlap)} aparecen como aprobados y denegados a la vez.")
    missing = reserva_ids - referenced
    if missing:
        raise HTTPException(status_code=400, detail=f"Debes decidir sobre todos los cambios. Te faltan: {sorted(missing)}.")

    items_by_id = {it.id: it for it in (pedido.items or [])}
    hubo_aprobado = False

    for cid in approved:
        ci = cambios_by_id[cid]
        tipo = (ci.tipo or "").lower()
        propuesta = float(ci.cantidad_propuesta or 0)
        if tipo == "add":
            # Se añade a la relación para que recompute_pedido_estado lo vea.
            pedido.items.append(PedidoItem(
                producto_id=ci.producto_id, tamano=ci.tamano,
                cantidad=propuesta, cantidad_servida=0, estado_item="APROBADO",
            ))
        elif tipo == "update":
            item = items_by_id.get(ci.pedido_item_id)
            if item is not None:
                servida = float(item.cantidad_servida or 0)
                item.cantidad = max(propuesta, servida)
                item.estado_item = "APROBADO"
        elif tipo == "remove":
            item = items_by_id.get(ci.pedido_item_id)
            if item is not None:
                servida = float(item.cantidad_servida or 0)
                if servida <= 0:
                    db.delete(item)
                else:
                    item.cantidad = servida  # deja solo lo ya servido
        ci.estado = "APROBADO"
        hubo_aprobado = True

    for cid in denied:
        cambios_by_id[cid].estado = "DENEGADO"

    now = datetime.utcnow()
    mod.estado = "RESUELTA"
    mod.resolved_by = current_user.username
    mod.resolved_at = now

    # Si el pedido estaba SERVIDO y ahora hay líneas nuevas/ampliadas sin servir,
    # lo reabrimos para que vuelva a ser servible.
    if hubo_aprobado and (pedido.estado or "").upper() == "SERVIDO":
        pedido.estado = "APROBADO"

    # Sincroniza altas/bajas de líneas en memoria antes de recalcular el estado.
    db.flush()
    recompute_pedido_estado(pedido)
    db.commit()
    db.refresh(pedido)
    return _pedido_to_dict(pedido)


@app.post("/pedidos/modificaciones/{mod_id}/cancelar")
def cancelar_modificacion_pedido(
    mod_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(
        require_permiso_any(["pedidos.modificacion", "aprobaciones.modificaciones"])
    ),
):
    """Cancela una modificación pendiente (la retira quien la pidió o un
    responsable). El pedido se descongela sin cambios."""
    mod = db.query(PedidoModificacion).filter(PedidoModificacion.id == mod_id).first()
    if not mod:
        raise HTTPException(status_code=404, detail="Modificación no encontrada.")
    if (mod.estado or "").upper() != "PENDIENTE":
        raise HTTPException(status_code=400, detail="Esta modificación ya ha sido resuelta.")
    mod.estado = "CANCELADA"
    mod.resolved_by = current_user.username
    mod.resolved_at = datetime.utcnow()
    # Restaura el estado real del pedido (deshace el paso a RESERVA al congelarlo).
    recompute_pedido_estado(mod.pedido)
    db.commit()
    db.refresh(mod.pedido)
    return _pedido_to_dict(mod.pedido)


def _select_items_for_action(pedido: Pedido, item_ids):
    """
    Resolve which items the action targets.
      - item_ids = None or [] → ALL items currently in RESERVA (legacy
        "approve / deny whole pedido" semantics).
      - item_ids = [..]       → only items whose id is in the list AND
        whose `estado_item` is still RESERVA (already-decided items are
        immutable and silently skipped — never overwritten).

    Returns the list of PedidoItem rows to mutate.  Raises 400 if the
    caller passed item_ids that don't belong to the pedido at all.
    """
    items = list(getattr(pedido, "items", []) or [])
    items_by_id = {it.id: it for it in items}

    if not item_ids:
        return [it for it in items if _item_estado(it) == "RESERVA"]

    bogus = [iid for iid in item_ids if iid not in items_by_id]
    if bogus:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Items {bogus} no pertenecen al pedido.",
        )

    return [items_by_id[iid] for iid in item_ids if _item_estado(items_by_id[iid]) == "RESERVA"]


@app.post("/pedidos/{pedido_id}/reabrir", response_model=PedidoOut)
def reabrir_pedido(
    pedido_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("pedidos.reabrir")),
):
    """Reabre un pedido ya decidido —DENEGADO / CANCELADO / CADUCADO /
    APROBADO / APROBADO_PARCIAL— devolviéndolo a RESERVA para poder revisarlo y
    volver a decidirlo. No se permite si el pedido ya tiene material servido.

    El SELECT de `Pedido` ya queda acotado al ayuntamiento activo por el filtro
    multi-tenant (tenant.py), así que un admin solo reabre pedidos de su propia
    entidad.
    """
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).first()
    if not pedido:
        raise HTTPException(status_code=404, detail="Pedido no encontrado.")

    estado = (pedido.estado or "").upper()
    reabribles = {"DENEGADO", "CANCELADO", "CADUCADO", "APROBADO", "APROBADO_PARCIAL"}
    if estado not in reabribles:
        raise HTTPException(
            status_code=400,
            detail=(
                "Solo se pueden reabrir pedidos ya decididos (denegados, "
                f"cancelados, caducados o aprobados). Estado actual: {estado}."
            ),
        )

    items = getattr(pedido, "items", None) or []
    if not items:
        raise HTTPException(status_code=400, detail="El pedido no tiene líneas.")
    if any(float(getattr(it, "cantidad_servida", 0) or 0) > 0 for it in items):
        raise HTTPException(
            status_code=400,
            detail="No se puede reabrir: el pedido ya tiene material servido.",
        )

    # Vuelve todo a RESERVA y limpia la decisión previa.
    for it in items:
        it.estado_item = "RESERVA"
    pedido.estado = "RESERVA"
    for attr in (
        "denegado_por", "denegado_at", "motivo_denegacion",
        "aprobado_por", "aprobado_at", "served_at", "served_by",
    ):
        if hasattr(pedido, attr):
            setattr(pedido, attr, None)
    # Renueva la caducidad (como en la creación: 15 días) para que no vuelva a
    # caducar de inmediato.
    if hasattr(pedido, "fecha_caducidad"):
        pedido.fecha_caducidad = datetime.utcnow().date() + timedelta(days=15)

    db.commit()
    db.refresh(pedido)
    return _pedido_to_dict(pedido)


@app.post("/pedidos/{pedido_id}/aprobar", response_model=PedidoOut)
def aprobar_pedido(
    pedido_id: int,
    payload: PedidoActionRequest,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("aprobaciones.decidir")),
):
    """
    Approve a pedido — fully or partially.

    Body:
      - No `item_ids` (or empty) → approves every still-RESERVA item.
      - `item_ids: [int, ...]`   → approves only those items; the rest
        stay in RESERVA so the manager can decide them later.

    The pedido's aggregate `estado` is recomputed from its items:
    while any item remains RESERVA the pedido stays RESERVA (so it
    keeps showing up in the approvals queue).
    """
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).first()

    if not pedido:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Pedido no encontrado.",
        )

    _asegurar_no_caducado(pedido, db)

    if (pedido.estado or "").upper() not in DECIDABLE_STATES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Solo se pueden aprobar items mientras el pedido tenga líneas en RESERVA.",
        )

    # Reposición pedidos: los aprueban manager o admin (el admin puede hacer de
    # todo). Salida pedidos: admin o manager vía require_roles de arriba.
    pedido_tipo = (pedido.tipo or "salida").strip().lower()
    user_role = (current_user.rol or "").strip().lower()
    if pedido_tipo == "reposicion" and user_role not in ("manager", "admin"):
        raise HTTPException(
            status_code=403,
            detail="Solo un manager o un administrador puede aprobar pedidos de reposición.",
        )

    targets = _select_items_for_action(pedido, payload.item_ids)
    if not targets:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No hay items en RESERVA que aprobar en este pedido.",
        )

    now = datetime.utcnow()
    for item in targets:
        item.estado_item = "APROBADO"

    # Stamp the pedido's "approved by/at" the FIRST time any item is approved.
    if hasattr(pedido, "aprobado_por") and not getattr(pedido, "aprobado_por", None):
        pedido.aprobado_por = current_user.username
    if hasattr(pedido, "aprobado_at") and not getattr(pedido, "aprobado_at", None):
        pedido.aprobado_at = now
    if hasattr(pedido, "approved_by") and not getattr(pedido, "approved_by", None):
        pedido.approved_by = current_user.username
    if hasattr(pedido, "approved_at") and not getattr(pedido, "approved_at", None):
        pedido.approved_at = now

    recompute_pedido_estado(pedido)

    db.commit()
    db.refresh(pedido)

    # Notify solicitante + técnicos (+ proveedor for reposicion).
    _notificar_pedido_decidido(db, pedido)

    return _pedido_to_dict(pedido)


@app.post("/pedidos/{pedido_id}/denegar", response_model=PedidoOut)
def denegar_pedido(
    pedido_id: int,
    payload: PedidoActionRequest,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("aprobaciones.decidir")),
):
    """
    Deny a pedido — fully or partially.

    Mirrors /aprobar: pass `item_ids` to deny specific items, or omit
    it to deny every still-RESERVA item in the pedido.
    """
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).first()

    if not pedido:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Pedido no encontrado.",
        )

    _asegurar_no_caducado(pedido, db)

    if (pedido.estado or "").upper() not in DECIDABLE_STATES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Solo se pueden denegar items mientras el pedido tenga líneas en RESERVA.",
        )

    targets = _select_items_for_action(pedido, payload.item_ids)
    if not targets:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No hay items en RESERVA que denegar en este pedido.",
        )

    now = datetime.utcnow()
    for item in targets:
        item.estado_item = "DENEGADO"

    if hasattr(pedido, "denegado_por") and not getattr(pedido, "denegado_por", None):
        pedido.denegado_por = current_user.username
    if hasattr(pedido, "denegado_at") and not getattr(pedido, "denegado_at", None):
        pedido.denegado_at = now
    if hasattr(pedido, "motivo_denegacion") and payload.motivo:
        # Append rather than overwrite if there's already a previous reason.
        existing = getattr(pedido, "motivo_denegacion", None) or ""
        pedido.motivo_denegacion = (existing + "\n" + payload.motivo).strip() if existing else payload.motivo

    recompute_pedido_estado(pedido)

    db.commit()
    db.refresh(pedido)

    # Notify solicitante + técnicos (+ proveedor for reposicion).
    warnings = _notificar_pedido_decidido(db, pedido)

    return _pedido_to_dict(pedido, warnings=warnings)


@app.post("/pedidos/{pedido_id}/decidir", response_model=PedidoOut)
def decidir_pedido(
    pedido_id: int,
    payload: PedidoDecidirRequest,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("aprobaciones.decidir")),
):
    """
    Atomic per-item decision over a pedido.

    Business rule: when the manager opens a pedido to decide, they MUST
    take a decision on EVERY item still in RESERVA — there is no
    "leave-for-later" option.  The request body must therefore contain
    `approved_item_ids` and `denied_item_ids` whose union equals exactly
    the current set of RESERVA items in the pedido.

    After applying the decisions the pedido transitions in one shot to
    APROBADO (all approved), DENEGADO (all denied) or APROBADO_PARCIAL
    (mix).  No item is left in RESERVA.
    """
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).first()
    if not pedido:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Pedido no encontrado.",
        )

    _asegurar_no_caducado(pedido, db)

    if (pedido.estado or "").upper() not in DECIDABLE_STATES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Este pedido ya no admite decisiones (no hay items en RESERVA).",
        )

    # Reposición: la deciden manager o admin (coincide con /aprobar).
    pedido_tipo = (pedido.tipo or "salida").strip().lower()
    user_role  = (current_user.rol or "").strip().lower()
    if pedido_tipo == "reposicion" and user_role not in ("manager", "admin"):
        raise HTTPException(
            status_code=403,
            detail="Solo un manager o un administrador puede decidir pedidos de reposición.",
        )

    items_by_id = {it.id: it for it in (pedido.items or [])}
    reserva_ids = {it.id for it in (pedido.items or []) if _item_estado(it) == "RESERVA"}

    approved = list(payload.approved_item_ids or [])
    denied   = list(payload.denied_item_ids   or [])

    # Validation 1: every referenced item must belong to the pedido.
    all_referenced = set(approved) | set(denied)
    bogus = [iid for iid in all_referenced if iid not in items_by_id]
    if bogus:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Items {bogus} no pertenecen al pedido.",
        )

    # Validation 2: no item in both lists.
    overlap = set(approved) & set(denied)
    if overlap:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Items {sorted(overlap)} aparecen simultáneamente como aprobados y denegados.",
        )

    # Validation 3: every still-RESERVA item must be covered.
    missing = reserva_ids - all_referenced
    if missing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Debes decidir sobre todos los items pendientes. "
                f"Te faltan: {sorted(missing)}."
            ),
        )

    # Validation 4: every referenced item must currently be RESERVA.
    # (Already-decided items are immutable; they can't be re-decided.)
    immutable = [iid for iid in all_referenced if iid not in reserva_ids]
    if immutable:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Items {immutable} ya tienen decisión previa y no pueden modificarse."
            ),
        )

    # Apply.
    now = datetime.utcnow()
    for iid in approved:
        items_by_id[iid].estado_item = "APROBADO"
    for iid in denied:
        items_by_id[iid].estado_item = "DENEGADO"

    # Stamp aprobado_por/at the first time any item gets approved.
    if approved:
        if hasattr(pedido, "aprobado_por") and not getattr(pedido, "aprobado_por", None):
            pedido.aprobado_por = current_user.username
        if hasattr(pedido, "aprobado_at") and not getattr(pedido, "aprobado_at", None):
            pedido.aprobado_at = now
        if hasattr(pedido, "approved_by") and not getattr(pedido, "approved_by", None):
            pedido.approved_by = current_user.username
        if hasattr(pedido, "approved_at") and not getattr(pedido, "approved_at", None):
            pedido.approved_at = now

    # Stamp denegado_por/at + motivo the first time any item gets denied.
    if denied:
        if hasattr(pedido, "denegado_por") and not getattr(pedido, "denegado_por", None):
            pedido.denegado_por = current_user.username
        if hasattr(pedido, "denegado_at") and not getattr(pedido, "denegado_at", None):
            pedido.denegado_at = now
        if hasattr(pedido, "motivo_denegacion") and payload.motivo_denegacion:
            existing = getattr(pedido, "motivo_denegacion", None) or ""
            pedido.motivo_denegacion = (existing + "\n" + payload.motivo_denegacion).strip() if existing else payload.motivo_denegacion

    recompute_pedido_estado(pedido)

    db.commit()
    db.refresh(pedido)

    # Notify solicitante + técnicos (+ proveedor for reposicion).
    warnings = _notificar_pedido_decidido(db, pedido)

    return _pedido_to_dict(pedido, warnings=warnings)


@app.get("/pedidos/{pedido_id}/pdf")
def descargar_pedido_pdf(
    pedido_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("pedidos.pdf", escribir=False)),
):
    """
    Devuelve el PDF imprimible del pedido.

    El PDF está disponible cuando hay **al menos un item APROBADO o SERVIDO**
    en el pedido, aunque su `estado` global siga siendo RESERVA por items
    todavía pendientes (escenario de aprobación parcial).  Esto permite al
    manager descargar el PDF de las líneas ya aprobadas sin esperar a que
    decida el resto.
    """
    pedido = (
        db.query(Pedido)
        .filter(Pedido.id == pedido_id)
        .first()
    )
    if not pedido:
        raise HTTPException(status_code=404, detail="Pedido no encontrado.")

    estado = (pedido.estado or "").upper()
    has_approved = _has_any_approved_item(pedido)

    # PDF gating: any state where a decision has already been recorded —
    # APROBADO / APROBADO_PARCIAL / SERVIDO (serviceable) plus DENEGADO
    # (so the requester / manager can audit motive + line detail).  We
    # only block pristine RESERVA where nothing is yet decided.
    PDF_VIEWABLE_STATES = SERVICEABLE_STATES + ("DENEGADO",)
    if estado not in PDF_VIEWABLE_STATES and not has_approved:
        raise HTTPException(
            status_code=400,
            detail="El PDF solo está disponible una vez tomada la decisión sobre el pedido.",
        )

    rol = (current_user.rol or "").strip().lower()
    _perm_pdf, scope_pdf, _es_pdf = permisos_efectivos(db, current_user)

    # Alcance "solo sus pedidos": solo sus propios pedidos o reposiciones públicas.
    if scope_pdf.get("solo_sus_pedidos"):
        tipo = (pedido.tipo or "").strip().lower()
        es_reposicion_publica = tipo == "reposicion" and (
            estado in SERVICEABLE_STATES or has_approved
        )
        es_propio = (pedido.solicitante_username or "") == (current_user.username or "")
        if not (es_reposicion_publica or es_propio):
            raise HTTPException(status_code=403, detail="No puedes descargar este pedido.")

    # Alcance "solo reposiciones aprobadas": solo reposiciones con al menos un
    # item aprobado/servido (cinturón y tirantes aunque el estado sea servible).
    if scope_pdf.get("solo_reposiciones_aprobadas"):
        tipo = (pedido.tipo or "").strip().lower()
        has_servible_items = any(
            _item_estado(it) in ("APROBADO", "SERVIDO")
            for it in (pedido.items or [])
        )
        if not (tipo == "reposicion" and (estado in SERVICEABLE_STATES or has_approved) and has_servible_items):
            raise HTTPException(status_code=403, detail="No puedes descargar este pedido.")

    pdf_bytes = generar_pdf_pedido(pedido, viewer_role=rol)
    filename = f"pedido_{pedido.id}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# =============================
# LOTES DISPONIBLES POR PRODUCTO
# =============================
@app.get("/lotes/disponibles/{producto_id}")
def get_lotes_disponibles(
    producto_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("productos.ver", escribir=False)),
):
    rows = (
        db.query(InventarioLote, Lote)
        .join(Lote, Lote.uuid_lote == InventarioLote.uuid_lote)
        .filter(
            InventarioLote.producto_id == producto_id,
            InventarioLote.cantidad_disponible > 0,
        )
        .filter(_disponible_filter())
        .order_by(Lote.id.asc(), InventarioLote.id.asc())
        .all()
    )

    return [
        {
            "uuid_lote": lote.uuid_lote,
            "zona": inv.zona,
            "tamano": inv.tamano,
            "cantidad_disponible": inv.cantidad_disponible,
        }
        for inv, lote in rows
    ]


# =============================
# CREAR MOVIMIENTO
# =============================
@app.post("/movimientos", response_model=MovimientoOut)
def crear_movimiento(
    payload: MovimientoCreate,
    db: Session = Depends(get_db),
    user: Usuario = Depends(require_permiso("movimientos.registrar")),
):
    if payload.cantidad <= 0:
        raise HTTPException(status_code=400, detail="La cantidad debe ser mayor que 0")

    producto = db.query(Producto).filter(Producto.id == payload.producto_id).first()
    if not producto:
        raise HTTPException(status_code=404, detail="Producto no encontrado")

    origen = _norm_str(payload.origen_tipo)
    destino = _norm_str(payload.destino_tipo)
    tipo = _tipo_movimiento(payload.origen_tipo, payload.destino_tipo)

    pedido = None
    pedido_item = None

    if payload.pedido_id is not None:
        pedido = db.query(Pedido).filter(Pedido.id == payload.pedido_id).first()
        if not pedido:
            raise HTTPException(status_code=404, detail="Pedido no encontrado")

        _asegurar_no_caducado(pedido, db)

        # Pedido congelado por una modificación pendiente: no se puede servir
        # hasta que el responsable la apruebe o deniegue.
        if _modificacion_pendiente(pedido) is not None:
            raise HTTPException(
                status_code=400,
                detail="Este pedido tiene una solicitud de modificación pendiente de aprobación. No se puede servir hasta que se resuelva.",
            )

        # Se admite asociar movimientos a pedidos que ya tienen líneas aprobadas
        # (APROBADO o APROBADO_PARCIAL). El control real de no exceder lo pedido
        # se hace por línea (cantidad_servida vs cantidad) más abajo.
        if (pedido.estado or "").upper() not in ("APROBADO", "APROBADO_PARCIAL"):
            raise HTTPException(
                status_code=400,
                detail="Solo se puede asociar el movimiento a pedidos aprobados",
            )

        if payload.pedido_item_id is None:
            raise HTTPException(
                status_code=400,
                detail="Debes indicar la línea del pedido (pedido_item_id).",
            )

        pedido_item = (
            db.query(PedidoItem)
            .filter(
                PedidoItem.id == payload.pedido_item_id,
                PedidoItem.pedido_id == pedido.id,
            )
            .first()
        )

        if not pedido_item:
            raise HTTPException(status_code=404, detail="Línea de pedido no encontrada")

        if int(pedido_item.producto_id) != int(payload.producto_id):
            raise HTTPException(
                status_code=400,
                detail="El producto del movimiento no coincide con la línea del pedido",
            )

        pedido_tipo = (getattr(pedido, "tipo", "salida") or "salida").strip().lower()
        tamano_comparar = (
            payload.tamano_destino if pedido_tipo == "reposicion" else payload.tamano_origen
        )
        if (pedido_item.tamano or "") != (tamano_comparar or ""):
            raise HTTPException(
                status_code=400,
                detail="El tamaño del movimiento no coincide con el tamaño de la línea del pedido",
            )

        pendiente = float(pedido_item.cantidad or 0) - float(pedido_item.cantidad_servida or 0)
        if payload.cantidad > pendiente:
            raise HTTPException(
                status_code=400,
                detail=f"La cantidad supera la pendiente de servir de la línea del pedido. Pendiente={pendiente}",
            )

    es_traslado_interno = origen == "vivero" and destino == "vivero"

    # Regla de disponibilidad por tamaño: no se puede SACAR del vivero (salida a
    # destino externo) plantas en tamaño no disponible (semillero, o menor al
    # mínimo de su tipo). Entradas y traslados internos SÍ admiten cualquier
    # tamaño (registrar semilleros, reubicar, trasplantar…).
    if origen == "vivero" and not es_traslado_interno:
        if not _tamano_disponible_planta(
            getattr(producto, "categoria", None),
            getattr(producto, "subcategoria", None),
            payload.tamano_origen,
        ):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"El tamaño {payload.tamano_origen} no está disponible para salidas de "
                    f"{getattr(producto, 'nombre_cientifico', 'este producto')} "
                    f"(semillero o tamaño insuficiente para su tipo)."
                ),
            )

    if origen == "vivero":
        # La fecha de disponibilidad (M35) NO debe impedir sacar/mover stock que
        # ya existe físicamente en la zona: solo condiciona el "disponible" que
        # se muestra para reservas y nuevos pedidos. Al registrar cualquier
        # movimiento con origen vivero (salida, traslado o servir un pedido)
        # contamos TODO el stock físico de esa zona/tamaño
        # (include_no_disponibles=True), igual que muestra el frontend. Antes se
        # excluía el stock con fecha de disponibilidad futura y eso impedía
        # servir un pedido de M35 aunque hubiera stock de sobra.
        disponible = _stock_en_zona_tamano(
            db,
            payload.producto_id,
            payload.zona_origen,
            payload.tamano_origen,
            include_no_disponibles=True,
        )
        if payload.cantidad > disponible:
            raise HTTPException(
                status_code=400,
                detail=f"Stock insuficiente en zona/tamaño. Disponible={disponible}, solicitado={payload.cantidad}",
            )

    # Fecha del movimiento: la indicada por el usuario (registro a posteriori) o
    # el momento actual. No se admiten fechas futuras.
    fecha_base_movimiento = payload.fecha_movimiento or datetime.utcnow()
    if isinstance(fecha_base_movimiento, datetime) and fecha_base_movimiento.tzinfo is not None:
        fecha_base_movimiento = fecha_base_movimiento.replace(tzinfo=None)
    if fecha_base_movimiento > datetime.utcnow() + timedelta(minutes=5):
        raise HTTPException(status_code=400, detail="No se puede registrar un movimiento con fecha futura")
    tamano_aplicable_caducidad = _tamano_aplicable_para_caducidad(payload)
    fecha_caducidad, dias_caducidad_aplicados = _calcular_fecha_caducidad(
        db=db,
        producto=producto,
        tamano=tamano_aplicable_caducidad,
        fecha_base=fecha_base_movimiento,
    )

    fecha_disp = payload.fecha_disponibilidad
    if fecha_disp is not None:
        if destino != "vivero":
            raise HTTPException(status_code=400, detail="La fecha de disponibilidad solo aplica a movimientos con destino Vivero")
        if (payload.tamano_destino or "").strip().upper() != "M35":
            raise HTTPException(status_code=400, detail="La fecha de disponibilidad solo aplica al tamaño M35")
        hoy = fecha_base_movimiento.date()
        if fecha_disp <= hoy:
            raise HTTPException(status_code=400, detail="La fecha de disponibilidad debe ser futura")
        if fecha_caducidad is not None and fecha_disp > fecha_caducidad:
            raise HTTPException(status_code=400, detail="La fecha de disponibilidad no puede ser posterior a la fecha de caducidad")

    # Destino del movimiento: al servir una línea de un pedido de SALIDA, el
    # destino lo manda la propia LÍNEA del pedido (pedidos repartidos en varios
    # destinos), con fallback al destino del pedido y luego al del payload. Así,
    # al servir un pedido con varios destinos, cada línea genera un movimiento
    # con su destino correcto.
    mov_distrito = payload.distrito_destino
    mov_barrio = payload.barrio_destino
    mov_direccion = payload.direccion_destino
    if (
        pedido is not None
        and pedido_item is not None
        and (getattr(pedido, "tipo", "salida") or "salida").strip().lower() == "salida"
    ):
        mov_distrito = getattr(pedido_item, "distrito_destino", None) or getattr(pedido, "distrito_destino", None) or mov_distrito
        mov_barrio = getattr(pedido_item, "barrio_destino", None) or getattr(pedido, "barrio_destino", None) or mov_barrio
        mov_direccion = getattr(pedido_item, "direccion_destino", None) or getattr(pedido, "direccion_destino", None) or mov_direccion

    movimiento = Movimiento(
        pedido_id=payload.pedido_id,
        pedido_item_id=payload.pedido_item_id,
        uuid_lote=payload.uuid_lote.strip() if payload.uuid_lote else None,
        producto_id=payload.producto_id,
        tipo_movimiento=tipo,
        origen_tipo=payload.origen_tipo,
        destino_tipo=payload.destino_tipo,
        zona_origen=payload.zona_origen,
        zona_destino=payload.zona_destino,
        tamano_origen=payload.tamano_origen,
        tamano_destino=payload.tamano_destino,
        cantidad=payload.cantidad,
        distrito_destino=mov_distrito,
        barrio_destino=mov_barrio,
        direccion_destino=mov_direccion,
        cp_destino=payload.cp_destino,

        # 🔥 NUEVO
        observaciones=payload.observaciones or payload.nota,
        es_prestamo=payload.es_prestamo,
        es_devolucion=payload.es_devolucion,
        prestamo_referencia_id=payload.prestamo_referencia_id,

        fecha_movimiento=fecha_base_movimiento,
        fecha_caducidad=fecha_caducidad,
        dias_caducidad_aplicados=dias_caducidad_aplicados,
        fecha_disponibilidad=fecha_disp,
        created_by=user.username,
    )

    db.add(movimiento)
    db.flush()

    uuids_asociados = []

    if origen != "vivero" and destino == "vivero":
        nuevo_uuid = str(uuid.uuid4())
        uuids_asociados.append(nuevo_uuid)

        lote = Lote(
            uuid_lote=nuevo_uuid,
            producto_id=payload.producto_id,
            cantidad_inicial=payload.cantidad,
            tamano_inicial=payload.tamano_destino,
            origen_tipo=payload.origen_tipo,
            origen_referencia=None,
            zona_inicial=payload.zona_destino,
            created_by=user.username,
        )
        db.add(lote)

        inventario = InventarioLote(
            uuid_lote=nuevo_uuid,
            producto_id=payload.producto_id,
            zona=payload.zona_destino,
            tamano=payload.tamano_destino,
            cantidad_disponible=payload.cantidad,
            fecha_disponibilidad=fecha_disp,
        )
        db.add(inventario)

        detalle = MovimientoLoteDetalle(
            movimiento_id=movimiento.id,
            uuid_lote=nuevo_uuid,
            producto_id=payload.producto_id,
            zona_origen=None,
            zona_destino=payload.zona_destino,
            tamano_origen=None,
            tamano_destino=payload.tamano_destino,
            cantidad=payload.cantidad,
        )
        db.add(detalle)

    elif origen == "vivero":
        restante = payload.cantidad

        # Buscamos los lotes a consumir comparando zona/tamaño NORMALIZADOS
        # (mismo criterio que _stock_en_zona_tamano), no con `==` exacto.
        # Consumimos el stock físico existente de la zona/tamaño con o sin fecha
        # de disponibilidad futura (misma razón que en la validación de arriba):
        # el stock M35 con fecha futura sigue siendo stock real que se puede
        # sacar/servir. Antes se filtraba _disponible_filter() en las salidas y
        # eso dejaba `restante > 0` → "Stock insuficiente" aunque hubiera stock.
        inventarios_q = (
            db.query(InventarioLote)
            .filter(
                InventarioLote.producto_id == payload.producto_id,
                InventarioLote.cantidad_disponible > 0,
            )
        )
        candidatos = inventarios_q.order_by(InventarioLote.id.asc()).all()
        _zn = _normalize_zona_id(payload.zona_origen or "")
        _tn = _norm_tam(payload.tamano_origen or "")
        inventarios = [
            inv for inv in candidatos
            if _normalize_zona_id(getattr(inv, "zona", None) or "") == _zn
            and _norm_tam(getattr(inv, "tamano", None) or "") == _tn
        ]

        if payload.uuid_lote:
            inventarios = [inv for inv in inventarios if (inv.uuid_lote or "").strip() == payload.uuid_lote.strip()]
            if not inventarios:
                raise HTTPException(
                    status_code=400,
                    detail="No hay stock disponible para ese UUID en la zona y tamaño seleccionados",
                )

        if not inventarios:
            raise HTTPException(status_code=400, detail="No hay stock disponible en esa zona y tamaño")

        for inv in inventarios:
            if restante <= 0:
                break

            # Importante: cantidad_disponible es NUMERIC(12, 3) en BD, por
            # lo que SQLAlchemy lo devuelve como Decimal. No podemos mezclar
            # Decimal con float en operaciones aritméticas (-=, +=) sin
            # provocar TypeError. Trabajamos siempre en float y reasignamos
            # con =, dejando que SQLAlchemy convierta a Decimal al persistir.
            disponible_inv = float(inv.cantidad_disponible or 0)
            usar = min(disponible_inv, restante)
            if usar <= 0:
                continue

            inv.cantidad_disponible = disponible_inv - usar
            uuids_asociados.append(inv.uuid_lote)

            if destino == "vivero":
                destino_inv = (
                    db.query(InventarioLote)
                    .filter(
                        InventarioLote.uuid_lote == inv.uuid_lote,
                        InventarioLote.producto_id == payload.producto_id,
                        InventarioLote.zona == payload.zona_destino,
                        InventarioLote.tamano == payload.tamano_destino,
                    )
                    .first()
                )

                fecha_disp_efectiva = fecha_disp if fecha_disp is not None else getattr(inv, "fecha_disponibilidad", None)

                if destino_inv:
                    destino_inv.cantidad_disponible = float(destino_inv.cantidad_disponible or 0) + usar
                    if fecha_disp_efectiva is not None:
                        destino_inv.fecha_disponibilidad = fecha_disp_efectiva
                else:
                    db.add(
                        InventarioLote(
                            uuid_lote=inv.uuid_lote,
                            producto_id=payload.producto_id,
                            zona=payload.zona_destino,
                            tamano=payload.tamano_destino,
                            cantidad_disponible=usar,
                            fecha_disponibilidad=fecha_disp_efectiva,
                        )
                    )

            db.add(
                MovimientoLoteDetalle(
                    movimiento_id=movimiento.id,
                    uuid_lote=inv.uuid_lote,
                    producto_id=payload.producto_id,
                    zona_origen=payload.zona_origen,
                    zona_destino=payload.zona_destino,
                    tamano_origen=payload.tamano_origen,
                    tamano_destino=payload.tamano_destino,
                    cantidad=usar,
                )
            )

            restante -= usar

        if restante > 0:
            raise HTTPException(status_code=400, detail="Stock insuficiente para completar el movimiento")

    movimiento.uuid_lote = _join_uuid_lotes(uuids_asociados) or movimiento.uuid_lote

    pedido_tipo = (getattr(pedido, "tipo", "salida") or "salida").strip().lower() if pedido else "salida"
    es_servicio_pedido = (
        pedido
        and pedido_item
        and (
            (pedido_tipo == "salida" and origen == "vivero" and destino != "vivero")
            or (pedido_tipo == "reposicion" and origen != "vivero" and destino == "vivero")
        )
    )

    if es_servicio_pedido:
        pedido_item.cantidad_servida = float(pedido_item.cantidad_servida or 0) + float(payload.cantidad)

        if float(pedido_item.cantidad_servida or 0) > float(pedido_item.cantidad or 0):
            raise HTTPException(
                status_code=400,
                detail="La cantidad servida supera la cantidad pedida en la línea seleccionada",
            )

        # Un pedido queda SERVIDO cuando TODAS sus líneas aprobadas están
        # servidas por completo (las DENEGADO se excluyen; ver
        # _pedido_totalmente_servido). Mismo criterio que el barrido que repara
        # pedidos colgados en get_pedidos.
        if _pedido_totalmente_servido(pedido):
            pedido.estado = "SERVIDO"
            pedido.served_at = datetime.utcnow()
            pedido.served_by = user.username

    db.commit()
    db.refresh(movimiento)
    return movimiento


# =============================
# LISTAR MOVIMIENTOS
# =============================
@app.get("/movimientos")
def listar_movimientos(
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("movimientos.ver", escribir=False)),
):
    rows = (
        db.query(Movimiento, Producto)
        .join(Producto, Producto.id == Movimiento.producto_id)
        .order_by(Movimiento.id.desc())
        .all()
    )

    out = []
    for mov, prod in rows:
        out.append(
            {
                "id": mov.id,
                "pedido_id": getattr(mov, "pedido_id", None),
                "pedido_item_id": getattr(mov, "pedido_item_id", None),
                "producto_id": mov.producto_id,
                "tipo_movimiento": mov.tipo_movimiento,
                "producto_nombre_cientifico": prod.nombre_cientifico,
                "producto_nombre_natural": prod.nombre_natural,
                "producto_categoria": prod.categoria,
                "producto_subcategoria": prod.subcategoria,
                "cantidad": mov.cantidad,
                "origen_tipo": mov.origen_tipo,
                "destino_tipo": mov.destino_tipo,
                "zona_origen": mov.zona_origen,
                "zona_destino": mov.zona_destino,
                "tamano_origen": mov.tamano_origen,
                "tamano_destino": mov.tamano_destino,
                "fecha_movimiento": mov.fecha_movimiento,
                "fecha_disponibilidad": getattr(mov, "fecha_disponibilidad", None),
                "fecha_caducidad": getattr(mov, "fecha_caducidad", None),
                "dias_caducidad_aplicados": getattr(mov, "dias_caducidad_aplicados", None),
                "distrito_destino": mov.distrito_destino,
                "barrio_destino": mov.barrio_destino,
                "direccion_destino": mov.direccion_destino,
                "cp_destino": mov.cp_destino,
                "observaciones": mov.observaciones,
                "es_prestamo": mov.es_prestamo,
                "es_devolucion": mov.es_devolucion,
                "created_by": getattr(mov, "created_by", None),
                "uuid_lote": getattr(mov, "uuid_lote", None),
                "observaciones": getattr(mov, "observaciones", None),
                "es_prestamo": getattr(mov, "es_prestamo", False),
                "es_devolucion": getattr(mov, "es_devolucion", False),
                "prestamo_referencia_id": getattr(mov, "prestamo_referencia_id", None),
                "devuelto": getattr(mov, "devuelto", False),
                "fecha_devolucion": getattr(mov, "fecha_devolucion", None),
            }
        )
    return out


# =============================
# ANALÍTICA DEL PANEL
# =============================
@app.get("/dashboard/analytics")
def get_dashboard_analytics(
    limite: int = 5,
    db: Session = Depends(get_db),
    # OJO con los permisos: `GET /pedidos` recorta las FILAS que ven
    # `empresa_externa` (solo sus pedidos + reposiciones servibles) y
    # `proveedor` (solo reposiciones servibles). Un ranking agregado sobre TODO
    # el histórico del ayuntamiento les dejaría deducir demanda y destinos que
    # hoy no pueden consultar, así que esos dos roles quedan fuera. El resto son
    # exactamente los que ya ven el histórico completo de pedidos.
    current_user: Usuario = Depends(
        require_permiso("general.panel", escribir=False)
    ),
):
    """Métricas agregadas del panel (productos más demandados, destinos más
    frecuentes y pedidos por día de la semana) en una sola respuesta. La
    definición exacta de cada métrica está en analytics.py."""
    # `limite` llega por query string: se acota a un rango sensato.
    limite = max(1, min(int(limite or 5), 20))
    return dashboard_analytics(db, limite=limite)


# =============================
# TRAZABILIDAD POR UUID
# =============================
@app.get("/lotes/{uuid_lote}")
def get_lote(
    uuid_lote: str,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("general.lotes", escribir=False)),
):
    lote = db.query(Lote).filter(Lote.uuid_lote == uuid_lote).first()

    if not lote:
        raise HTTPException(status_code=404, detail="Lote no encontrado")

    detalles = (
        db.query(MovimientoLoteDetalle, Movimiento)
        .join(Movimiento, Movimiento.id == MovimientoLoteDetalle.movimiento_id)
        .filter(MovimientoLoteDetalle.uuid_lote == uuid_lote)
        .order_by(Movimiento.fecha_movimiento.asc(), Movimiento.id.asc())
        .all()
    )

    inventario_actual = (
        db.query(InventarioLote)
        .filter(
            InventarioLote.uuid_lote == uuid_lote,
            InventarioLote.cantidad_disponible > 0,
        )
        .all()
    )

    return {
        "uuid_lote": lote.uuid_lote,
        "producto_id": lote.producto_id,
        "cantidad_inicial": lote.cantidad_inicial,
        "fecha_entrada": lote.fecha_entrada,
        "movimientos": [
            {
                "movimiento_id": mov.id,
                "cantidad": det.cantidad,
                "origen_tipo": mov.origen_tipo,
                "destino_tipo": mov.destino_tipo,
                "zona_origen": det.zona_origen,
                "zona_destino": det.zona_destino,
                "tamano_origen": det.tamano_origen,
                "tamano_destino": det.tamano_destino,
                "fecha_movimiento": mov.fecha_movimiento,
                "fecha_caducidad": getattr(mov, "fecha_caducidad", None),
            }
            for det, mov in detalles
        ],
        "inventario_actual": [
            {
                "zona": inv.zona,
                "tamano": inv.tamano,
                "cantidad_disponible": inv.cantidad_disponible,
            }
            for inv in inventario_actual
        ],
    }
    
    
 # =============================
# REPORTES - HELPERS
# =============================
def _fmt_ubicacion_externa(distrito, barrio, direccion):
    parts = [distrito, barrio, direccion]
    parts = [p for p in parts if p]
    return " · ".join(parts) if parts else "ubicación externa no especificada"


def _producto_display(prod: Producto | None, producto_id: int | None = None) -> str:
    if prod:
        return prod.nombre_cientifico or prod.nombre_natural or f"Producto #{prod.id}"
    if producto_id:
        return f"Producto #{producto_id}"
    return "Producto"


# =============================
# REPORTES - TRAZABILIDAD
# =============================
@app.get("/reportes/trazabilidad/{uuid_lote}")
def reporte_trazabilidad(
    uuid_lote: str,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("informes.trazabilidad", escribir=False)),
):
    lote = (
        db.query(Lote)
        .join(Producto, Producto.id == Lote.producto_id)
        .filter(Lote.uuid_lote == uuid_lote)
        .first()
    )

    if not lote:
        raise HTTPException(status_code=404, detail="UUID no encontrado")

    producto = db.query(Producto).filter(Producto.id == lote.producto_id).first()

    detalles = (
        db.query(MovimientoLoteDetalle, Movimiento)
        .join(Movimiento, Movimiento.id == MovimientoLoteDetalle.movimiento_id)
        .filter(MovimientoLoteDetalle.uuid_lote == uuid_lote)
        .order_by(Movimiento.fecha_movimiento.asc(), Movimiento.id.asc())
        .all()
    )

    inventario_actual = (
        db.query(InventarioLote)
        .filter(
            InventarioLote.uuid_lote == uuid_lote,
            InventarioLote.cantidad_disponible > 0,
        )
        .order_by(InventarioLote.zona.asc(), InventarioLote.tamano.asc())
        .all()
    )

    movimientos_out = []

    for det, mov in detalles:
        origen = (mov.origen_tipo or "").strip().lower()
        destino = (mov.destino_tipo or "").strip().lower()
        cantidad = int(det.cantidad or 0)
        nombre_producto = _producto_display(producto, lote.producto_id)

        if origen != "vivero" and destino == "vivero":
            descripcion = (
                f"El {mov.fecha_movimiento.strftime('%d/%m/%Y')} entraron {cantidad} unidades de "
                f"{nombre_producto}, tamaño {det.tamano_destino or '—'}, en la zona {det.zona_destino or '—'}."
            )
        elif origen == "vivero" and destino == "vivero":
            descripcion = (
                f"El {mov.fecha_movimiento.strftime('%d/%m/%Y')}, {cantidad} unidades de "
                f"{nombre_producto} pasaron de la zona {det.zona_origen or '—'} "
                f"({det.tamano_origen or '—'}) a la zona {det.zona_destino or '—'} "
                f"({det.tamano_destino or '—'})."
            )
        elif origen == "vivero" and destino != "vivero":
            ubicacion = _fmt_ubicacion_externa(
                mov.distrito_destino,
                mov.barrio_destino,
                mov.direccion_destino,
            )
            descripcion = (
                f"El {mov.fecha_movimiento.strftime('%d/%m/%Y')}, {cantidad} unidades de "
                f"{nombre_producto} salieron del vivero hacia {ubicacion}, "
                f"registrado por {mov.created_by or '—'}."
            )
        else:
            descripcion = (
                f"El {mov.fecha_movimiento.strftime('%d/%m/%Y')} se registró un movimiento de "
                f"{cantidad} unidades de {nombre_producto}."
            )

        movimientos_out.append(
            {
                "movimiento_id": mov.id,
                "fecha_movimiento": mov.fecha_movimiento,
                "fecha_caducidad": getattr(mov, "fecha_caducidad", None),
                "cantidad": cantidad,
                "origen_tipo": mov.origen_tipo,
                "destino_tipo": mov.destino_tipo,
                "zona_origen": det.zona_origen,
                "zona_destino": det.zona_destino,
                "tamano_origen": det.tamano_origen,
                "tamano_destino": det.tamano_destino,
                "distrito_destino": mov.distrito_destino,
                "barrio_destino": mov.barrio_destino,
                "direccion_destino": mov.direccion_destino,
                "created_by": mov.created_by,
                "descripcion": descripcion,
            }
        )

    return {
        "uuid_lote": lote.uuid_lote,
        "producto_id": lote.producto_id,
        "producto_nombre": _producto_display(producto, lote.producto_id),
        "cantidad_inicial": lote.cantidad_inicial,
        "fecha_entrada": lote.fecha_entrada,
        "movimientos": movimientos_out,
        "inventario_actual": [
            {
                "zona": inv.zona,
                "tamano": inv.tamano,
                "cantidad_disponible": inv.cantidad_disponible,
            }
            for inv in inventario_actual
        ],
    }


# =============================
# REPORTES - DISTRIBUCION
# =============================
@app.get("/reportes/distribucion")
def reporte_distribucion(
    producto: str,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("informes.distribucion", escribir=False)),
):
    producto = (producto or "").strip()
    if not producto:
        raise HTTPException(status_code=400, detail="Debes indicar el nombre del producto")

    prod = (
        db.query(Producto)
        .filter(
            or_(
                Producto.nombre_cientifico.ilike(f"%{producto}%"),
                Producto.nombre_natural.ilike(f"%{producto}%"),
            )
        )
        .order_by(Producto.nombre_cientifico.asc())
        .first()
    )

    if not prod:
        raise HTTPException(status_code=404, detail="Producto no encontrado")

    rows = (
        db.query(
            InventarioLote.zona,
            InventarioLote.tamano,
            func.sum(InventarioLote.cantidad_disponible).label("cantidad"),
        )
        .filter(
            InventarioLote.producto_id == prod.id,
            InventarioLote.cantidad_disponible > 0,
        )
        .group_by(InventarioLote.zona, InventarioLote.tamano)
        .order_by(InventarioLote.zona.asc(), InventarioLote.tamano.asc())
        .all()
    )

    distribucion = [
        {
            "zona": zona,
            "tamano": tamano,
            "cantidad": int(cantidad or 0),
        }
        for zona, tamano, cantidad in rows
    ]

    stock_total = sum(int(r["cantidad"]) for r in distribucion)

    return {
        "producto_id": prod.id,
        "producto_nombre": _producto_display(prod, prod.id),
        "stock_total": stock_total,
        "distribucion": distribucion,
    }


# =============================
# REPORTES - STOCK BAJO
# =============================
@app.get("/reportes/stock-bajo")
def reporte_stock_bajo(
    margen_pct: int = 20,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("informes.abastecimiento", escribir=False)),
):
    productos = db.query(Producto).order_by(Producto.nombre_cientifico.asc()).all()

    stock_rows = (
        db.query(
            InventarioLote.producto_id,
            func.sum(InventarioLote.cantidad_disponible).label("stock_total"),
        )
        .filter(InventarioLote.cantidad_disponible > 0)
        .group_by(InventarioLote.producto_id)
        .all()
    )

    stock_map = {producto_id: int(stock_total or 0) for producto_id, stock_total in stock_rows}

    bajo_minimo = []
    proximos = []

    for p in productos:
        stock_actual = int(stock_map.get(p.id, 0))
        stock_minimo = int(p.stock_minimo or 0)

        if stock_minimo <= 0:
            continue

        umbral_alerta = int(round(stock_minimo * (1 + (max(1, margen_pct) / 100))))

        row = {
            "producto_id": p.id,
            "producto_nombre": _producto_display(p, p.id),
            "stock_actual": stock_actual,
            "stock_minimo": stock_minimo,
            "umbral_alerta": umbral_alerta,
        }

        if stock_actual < stock_minimo:
            bajo_minimo.append(row)
        elif stock_actual <= umbral_alerta:
            proximos.append(row)

    bajo_minimo.sort(key=lambda x: (x["stock_actual"] - x["stock_minimo"], x["producto_nombre"]))
    proximos.sort(key=lambda x: (x["stock_actual"] - x["stock_minimo"], x["producto_nombre"]))

    return {
        "margen_pct": margen_pct,
        "bajo_minimo": bajo_minimo,
        "proximos": proximos,
    }


# =============================
# REPORTES - MOVIMIENTOS EXTERNOS
# =============================
@app.get("/reportes/movimientos-externos")
def reporte_movimientos_externos(
    fecha_desde: str | None = None,
    fecha_hasta: str | None = None,
    distrito: str | None = None,
    barrio: str | None = None,
    direccion: str | None = None,
    categoria: str | None = None,
    subcategoria: str | None = None,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("informes.movimientos_externos", escribir=False)),
):
    q = (
        db.query(Movimiento, Producto)
        .join(Producto, Producto.id == Movimiento.producto_id)
        .filter(func.lower(Movimiento.origen_tipo) == "vivero")
        .filter(
            or_(
                func.lower(Movimiento.destino_tipo) != "vivero",
                Movimiento.distrito_destino.isnot(None),
                Movimiento.barrio_destino.isnot(None),
                Movimiento.direccion_destino.isnot(None),
            )
        )
    )

    if fecha_desde:
        try:
            dt_desde = datetime.strptime(fecha_desde, "%Y-%m-%d")
            q = q.filter(Movimiento.fecha_movimiento >= dt_desde)
        except ValueError:
            raise HTTPException(status_code=400, detail="fecha_desde inválida")

    if fecha_hasta:
        try:
            dt_hasta = datetime.strptime(fecha_hasta, "%Y-%m-%d")
            dt_hasta = dt_hasta.replace(hour=23, minute=59, second=59)
            q = q.filter(Movimiento.fecha_movimiento <= dt_hasta)
        except ValueError:
            raise HTTPException(status_code=400, detail="fecha_hasta inválida")

    if distrito:
        q = q.filter(Movimiento.distrito_destino.ilike(f"%{distrito.strip()}%"))

    if barrio:
        q = q.filter(Movimiento.barrio_destino.ilike(f"%{barrio.strip()}%"))

    if direccion:
        q = q.filter(Movimiento.direccion_destino.ilike(f"%{direccion.strip()}%"))

    if categoria:
        q = q.filter(func.lower(Producto.categoria) == categoria.strip().lower())

    if subcategoria:
        q = q.filter(func.lower(Producto.subcategoria) == subcategoria.strip().lower())

    rows = q.order_by(Movimiento.fecha_movimiento.desc(), Movimiento.id.desc()).all()

    return [
        {
            "movimiento_id": mov.id,
            "fecha_movimiento": mov.fecha_movimiento,
            "producto_id": mov.producto_id,
            "producto_nombre": _producto_display(prod, mov.producto_id),
            "producto_categoria": getattr(prod, "categoria", None),
            "producto_subcategoria": getattr(prod, "subcategoria", None),
            "cantidad": mov.cantidad,
            "origen_tipo": mov.origen_tipo,
            "destino_tipo": mov.destino_tipo,
            "zona_origen": mov.zona_origen,
            "zona_destino": mov.zona_destino,
            "tamano_origen": mov.tamano_origen,
            "tamano_destino": mov.tamano_destino,
            "distrito_destino": mov.distrito_destino,
            "barrio_destino": mov.barrio_destino,
            "direccion_destino": mov.direccion_destino,
            "created_by": mov.created_by,
        }
        for mov, prod in rows
    ]


@app.get("/reportes/distribucion-economica")
def reporte_distribucion_economica(
    fecha_desde: str | None = None,
    fecha_hasta: str | None = None,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("informes.distribucion", escribir=False)),
):
    """Distribución económica de lo que SALE del vivero, agrupada por distrito y
    barrio de destino. Valor = cantidad × precio del producto. Permite ver cuánto
    dinero se ha destinado a cada zona/barrio y comparar entre ellos para
    planificar el gasto del año siguiente.

    Salida = movimiento con origen 'vivero' hacia un destino externo (con
    distrito/barrio/dirección o destino_tipo distinto de 'vivero'), excluyendo
    préstamos y devoluciones (no son reparto definitivo)."""
    valor = func.coalesce(func.sum(Movimiento.cantidad * Producto.precio), 0)
    uds = func.coalesce(func.sum(Movimiento.cantidad), 0)

    q = (
        db.query(
            Movimiento.distrito_destino.label("distrito"),
            Movimiento.barrio_destino.label("barrio"),
            valor.label("valor"),
            uds.label("unidades"),
            func.count(Movimiento.id).label("lineas"),
        )
        .join(Producto, Producto.id == Movimiento.producto_id)
        .filter(func.lower(Movimiento.origen_tipo) == "vivero")
        .filter(
            or_(
                func.lower(Movimiento.destino_tipo) != "vivero",
                Movimiento.distrito_destino.isnot(None),
                Movimiento.barrio_destino.isnot(None),
                Movimiento.direccion_destino.isnot(None),
            )
        )
        .filter(or_(Movimiento.es_prestamo.is_(False), Movimiento.es_prestamo.is_(None)))
        .filter(or_(Movimiento.es_devolucion.is_(False), Movimiento.es_devolucion.is_(None)))
    )

    if fecha_desde:
        try:
            dt_desde = datetime.strptime(fecha_desde, "%Y-%m-%d")
            q = q.filter(Movimiento.fecha_movimiento >= dt_desde)
        except ValueError:
            raise HTTPException(status_code=400, detail="fecha_desde inválida")
    if fecha_hasta:
        try:
            dt_hasta = datetime.strptime(fecha_hasta, "%Y-%m-%d").replace(hour=23, minute=59, second=59)
            q = q.filter(Movimiento.fecha_movimiento <= dt_hasta)
        except ValueError:
            raise HTTPException(status_code=400, detail="fecha_hasta inválida")

    q = q.group_by(Movimiento.distrito_destino, Movimiento.barrio_destino)
    filas = q.all()

    grupos = [
        {
            "distrito": r.distrito or "—",
            "barrio": r.barrio or "—",
            "valor": round(float(r.valor or 0), 2),
            "unidades": float(r.unidades or 0),
            "lineas": int(r.lineas or 0),
        }
        for r in filas
    ]
    grupos.sort(key=lambda g: g["valor"], reverse=True)
    total_valor = round(sum(g["valor"] for g in grupos), 2)
    total_uds = sum(g["unidades"] for g in grupos)
    return {
        "grupos": grupos,
        "total_valor": total_valor,
        "total_unidades": total_uds,
        "moneda": "EUR",
    }


# =========================
# INVENTARIO POR ZONA
# =========================
def _normalize_zona_id(value: str | None) -> str:
    # Normalización tolerante: lowercase, sin tildes ni separadores, y sin
    # los prefijos "zona"/"zonazona" que añade el editor de mapa. Permite que
    # "Almacén", "almacen", "Zona-Almacen" y "zona_almacén" colapsen al
    # mismo valor canónico al comparar contra inventario_lote.zona.
    raw = (value or "").strip().lower()
    raw = unicodedata.normalize("NFKD", raw)
    raw = "".join(c for c in raw if not unicodedata.combining(c))
    raw = raw.replace("_", "").replace("-", "").replace(" ", "")
    if raw.startswith("zonazona"):
        raw = raw[len("zonazona"):]
    if raw.startswith("zona"):
        raw = raw[len("zona"):]
    return raw


def _num_clean(n) -> float | int:
    """Devuelve int si el valor es entero (unidades) o float redondeado si no
    (kg/litros/m³). Mantiene limpia la respuesta del mapa."""
    f = float(n)
    r = round(f, 3)
    return int(r) if abs(r - round(r)) < 1e-9 else r


@app.get("/zonas/{zona_id}/items")
def get_zona_items(
    zona_id: str,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("general.mapa", escribir=False)),
):
    zona_norm = _normalize_zona_id(zona_id)

    # El stock de la zona se calcula DESDE LOS MOVIMIENTOS (misma lógica que el
    # modal de movimientos en el frontend), no desde InventarioLote, para que el
    # mapa y la lista de movimientos siempre concuerden: se suma lo que entra a
    # la zona (movimientos con destino Vivero y zona_destino = esta) y se resta
    # lo que sale (origen Vivero y zona_origen = esta). El inventario del vivero
    # es pequeño, así que recorrer los movimientos en Python es barato.
    movimientos = db.query(Movimiento).all()

    # (producto_id, tamaño) -> cantidad neta en esta zona.
    agg: dict[tuple[int, str], float] = {}
    for m in movimientos:
        cant = float(getattr(m, "cantidad", 0) or 0)
        if cant == 0:
            continue
        producto_id = getattr(m, "producto_id", None)
        if producto_id is None:
            continue

        destino = _norm_str(getattr(m, "destino_tipo", None))
        origen = _norm_str(getattr(m, "origen_tipo", None))
        zona_destino = getattr(m, "zona_destino", None)
        zona_origen = getattr(m, "zona_origen", None)
        tam_destino = (getattr(m, "tamano_destino", None) or "").strip()
        tam_origen = (getattr(m, "tamano_origen", None) or "").strip()

        if destino == "vivero" and zona_destino and tam_destino and _normalize_zona_id(zona_destino) == zona_norm:
            key = (producto_id, tam_destino)
            agg[key] = agg.get(key, 0.0) + cant
        if origen == "vivero" and zona_origen and tam_origen and _normalize_zona_id(zona_origen) == zona_norm:
            key = (producto_id, tam_origen)
            agg[key] = agg.get(key, 0.0) - cant

    # Solo productos con stock neto positivo.
    prod_ids = {pid for (pid, _t), q in agg.items() if q > 1e-9}
    prod_rows: dict[int, Producto] = {}
    if prod_ids:
        for prod in db.query(Producto).filter(Producto.id.in_(prod_ids)).all():
            prod_rows[prod.id] = prod

    productos: dict[int, dict] = {}
    for (producto_id, tamano), qty in agg.items():
        if qty <= 1e-9:
            continue
        prod = prod_rows.get(producto_id)
        if producto_id not in productos:
            productos[producto_id] = {
                "producto_id": producto_id,
                "nombre_cientifico": getattr(prod, "nombre_cientifico", None),
                "nombre_natural": getattr(prod, "nombre_natural", None),
                "categoria": getattr(prod, "categoria", None),
                "subcategoria": getattr(prod, "subcategoria", None),
                "es_interno": bool(getattr(prod, "es_interno", False)),
                "cantidad": 0.0,
                "tamanos_map": {},
            }
        tam = tamano or "N/A"
        productos[producto_id]["cantidad"] += qty
        productos[producto_id]["tamanos_map"][tam] = (
            productos[producto_id]["tamanos_map"].get(tam, 0.0) + qty
        )

    items = []
    for item in productos.values():
        tamanos = [
            {"tamano": tamano, "cantidad": _num_clean(cantidad)}
            for tamano, cantidad in sorted(item["tamanos_map"].items(), key=lambda x: x[0])
        ]
        items.append(
            {
                "producto_id": item["producto_id"],
                "nombre_cientifico": item["nombre_cientifico"],
                "nombre_natural": item["nombre_natural"],
                "categoria": item["categoria"],
                "subcategoria": item["subcategoria"],
                "es_interno": item["es_interno"],
                "cantidad": _num_clean(item["cantidad"]),
                "tamanos": tamanos,
            }
        )

    items.sort(key=lambda x: (x.get("nombre_cientifico") or x.get("nombre_natural") or "").lower())

    return {
        "zona": zona_id,
        "zona_normalizada": zona_norm,
        "total_productos": len(items),
        # True si TODOS los productos de la zona son internos (para el checkbox
        # "Marcar como interna"). Si la zona está vacía, es False.
        "todos_internos": bool(items) and all(it.get("es_interno") for it in items),
        "items": items,
    }


class ZonaInternaRequest(BaseModel):
    interno: bool


@app.post("/zonas/{zona_id}/marcar-interna")
def marcar_zona_interna(
    zona_id: str,
    payload: ZonaInternaRequest,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("general.mapa_zona_interna")),
):
    """Marca (o desmarca) como INTERNOS todos los productos con stock en la zona.
    Los productos internos no los ve ni puede pedir la empresa externa."""
    zona_norm = _normalize_zona_id(zona_id)
    movimientos = db.query(Movimiento).all()

    # Neto por (producto, tamaño) en la zona (misma lógica que get_zona_items).
    agg: dict[tuple, float] = {}
    for m in movimientos:
        cant = float(getattr(m, "cantidad", 0) or 0)
        if cant == 0:
            continue
        pid = getattr(m, "producto_id", None)
        if pid is None:
            continue
        destino = _norm_str(getattr(m, "destino_tipo", None))
        origen = _norm_str(getattr(m, "origen_tipo", None))
        zd = getattr(m, "zona_destino", None)
        zo = getattr(m, "zona_origen", None)
        td = (getattr(m, "tamano_destino", None) or "").strip()
        to = (getattr(m, "tamano_origen", None) or "").strip()
        if destino == "vivero" and zd and td and _normalize_zona_id(zd) == zona_norm:
            agg[(pid, td)] = agg.get((pid, td), 0.0) + cant
        if origen == "vivero" and zo and to and _normalize_zona_id(zo) == zona_norm:
            agg[(pid, to)] = agg.get((pid, to), 0.0) - cant

    prod_ids = sorted({pid for (pid, _t), q in agg.items() if q > 1e-9})
    if not prod_ids:
        return {"ok": True, "actualizados": 0, "interno": bool(payload.interno), "producto_ids": []}

    # OJO: los bulk .update() NO pasan por el auto-filtro de tenant.py, así que
    # acotamos a mano por ayuntamiento. (Los prod_ids ya vienen de movimientos
    # filtrados, pero añadimos el filtro por seguridad.)
    _cid = tenant.get_session_cliente(db)
    q_upd = db.query(Producto).filter(Producto.id.in_(prod_ids))
    if _cid is not None:
        q_upd = q_upd.filter(Producto.cliente_id == _cid)
    actualizados = q_upd.update(
        {Producto.es_interno: bool(payload.interno)}, synchronize_session=False
    )
    db.commit()
    return {
        "ok": True,
        "actualizados": int(actualizados or 0),
        "interno": bool(payload.interno),
        "producto_ids": prod_ids,
    }


# =============================
# GESTIÓN DE USUARIOS (ADMIN)
# =============================
# `admin_vivero`: administrador del vivero de un ayuntamiento (gestiona usuarios,
# productos y el mapa de SU ayuntamiento). `admin` es el super-admin global.
ALLOWED_ROLES = {"superadmin", "admin", "admin_vivero", "manager", "tecnico", "gestor_vivero", "empresa_externa", "proveedor", "observador", "manager_empresa_externa", "manager_proveedor"}
ALLOWED_STATUSES_FOR_UPDATE = {"activo", "inactivo", "bloqueado", "pendiente"}


class AdminUserCreate(BaseModel):
    username: str
    email: str
    rol: str
    status: Optional[str] = "pendiente"
    # Solo lo usa el admin global para asignar el usuario a un ayuntamiento. El
    # admin_vivero lo ignora: sus usuarios se atan automáticamente a su cliente.
    cliente_id: Optional[int] = None
    # Contraseña directa (opcional). Si se indica, el usuario se crea ACTIVO con
    # esa clave, sin flujo de email. Útil cuando el correo no está configurado.
    password: Optional[str] = None


class AdminUserUpdate(BaseModel):
    email: Optional[str] = None
    rol: Optional[str] = None
    status: Optional[str] = None
    # Cambiar el ayuntamiento del usuario (solo superadmin). set_cliente=True para
    # aplicar cliente_id (incluido null = quitar de todo ayuntamiento).
    cliente_id: Optional[int] = None
    set_cliente: Optional[bool] = None


def _user_admin_dict(u: Usuario) -> dict:
    last_token = None
    return {
        "id": u.id,
        "username": u.username,
        "email": u.email,
        "rol": u.rol,
        "status": u.status,
        "cliente_id": u.cliente_id,
        "failed_login_attempts": u.failed_login_attempts or 0,
        "created_at": u.created_at.isoformat() if u.created_at else None,
        "updated_at": u.updated_at.isoformat() if u.updated_at else None,
    }


def _normalize_email(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    cleaned = str(value).strip().lower()
    return cleaned or None


def _validate_email_or_400(email: Optional[str]) -> str:
    cleaned = _normalize_email(email)
    if not cleaned or "@" not in cleaned or "." not in cleaned.split("@")[-1]:
        raise HTTPException(status_code=400, detail="Email inválido.")
    return cleaned


# =============================
# ROLES Y PERMISOS (RBAC por ayuntamiento)
# =============================
# Gestión de la matriz de permisos y de los roles del ayuntamiento. El acceso se
# controla por el ROL-tier administrativo (admin/admin_vivero/superadmin), no por
# la propia matriz editable, para que un administrador no pueda dejarse fuera de
# esta misma pantalla al tocar los toggles. El superadmin puede editar cualquier
# ayuntamiento (vía X-Cliente-Id).
_RESERVED_ROLE_CLAVES = {"superadmin", "admin_vivero"}


class RolCreate(BaseModel):
    nombre: str
    permisos: Optional[dict] = None
    solo_sus_pedidos: bool = False
    solo_reposiciones_aprobadas: bool = False
    ocultar_internos: bool = False


class RolUpdate(BaseModel):
    nombre: Optional[str] = None
    permisos: Optional[dict] = None
    solo_sus_pedidos: Optional[bool] = None
    solo_reposiciones_aprobadas: Optional[bool] = None
    ocultar_internos: Optional[bool] = None


def _slug_rol(nombre: str) -> str:
    base = _slugify(nombre) if "_slugify" in globals() else None
    if not base:
        # Slug sencillo: minúsculas, alfanumérico y guion bajo.
        import re as _re
        base = _re.sub(r"[^a-z0-9]+", "_", (nombre or "").strip().lower()).strip("_")
    return base or "rol"


def _clave_rol_unica(db: Session, cliente_id: int, nombre: str) -> str:
    base = _slug_rol(nombre)
    if base in _RESERVED_ROLE_CLAVES:
        base = f"{base}_rol"
    existentes = {
        r.clave
        for r in db.query(Rol).filter(Rol.cliente_id == cliente_id).execution_options(skip_tenant=True).all()
    }
    clave = base
    i = 2
    while clave in existentes:
        clave = f"{base}_{i}"
        i += 1
    return clave


def _sanear_permisos(crudo) -> dict:
    """Normaliza el mapa de permisos: solo funcionalidades conocidas, niveles
    válidos, y 'read' solo donde la funcionalidad lo admite. Rellena a 'none'."""
    crudo = crudo if isinstance(crudo, dict) else {}
    out = {}
    for f in permisos_catalogo.FUNCIONALIDADES:
        clave = f["clave"]
        nivel = str(crudo.get(clave, "none")).strip().lower()
        if nivel not in permisos_catalogo.NIVELES:
            raise HTTPException(status_code=400, detail=f"Nivel inválido para «{clave}»: {nivel}")
        if not permisos_catalogo.nivel_permitido(clave, nivel):
            raise HTTPException(
                status_code=400,
                detail=f"La funcionalidad «{clave}» no admite el nivel «solo lectura».",
            )
        out[clave] = nivel
    return out


def _rol_to_dict(db: Session, r: Rol, cliente_id: int) -> dict:
    # Rellena el mapa con todas las funcionalidades (por si el catálogo creció
    # después de crear el rol).
    permisos = dict(r.permisos or {})
    permisos_full = {f["clave"]: permisos.get(f["clave"], "none") for f in permisos_catalogo.FUNCIONALIDADES}
    en_uso = (
        db.query(Usuario)
        .filter(Usuario.cliente_id == cliente_id, func.lower(Usuario.rol) == r.clave)
        .execution_options(skip_tenant=True)
        .count()
    )
    return {
        "id": r.id,
        "clave": r.clave,
        "nombre": r.nombre,
        "es_sistema": bool(r.es_sistema),
        "permisos": permisos_full,
        "scope": {
            "solo_sus_pedidos": bool(r.solo_sus_pedidos),
            "solo_reposiciones_aprobadas": bool(r.solo_reposiciones_aprobadas),
            "ocultar_internos": bool(r.ocultar_internos),
        },
        "usuarios_asignados": en_uso,
    }


def _cliente_activo_o_400(current_user: Usuario, db: Session) -> int:
    cid = _resolve_active_cliente_id(current_user, db)
    if cid is None:
        raise HTTPException(
            status_code=400,
            detail="Selecciona un ayuntamiento para gestionar sus roles.",
        )
    return cid


@app.get("/roles")
def listar_roles(
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    """Catálogo de funcionalidades + roles del ayuntamiento activo con su matriz."""
    cid = _cliente_activo_o_400(current_user, db)
    roles = (
        db.query(Rol)
        .filter(Rol.cliente_id == cid)
        .execution_options(skip_tenant=True)
        .order_by(Rol.es_sistema.desc(), Rol.nombre.asc())
        .all()
    )
    # Red de seguridad: si el ayuntamiento no tuviera roles (datos antiguos), se
    # siembran al vuelo para no mostrar una pantalla vacía.
    if not roles:
        _sembrar_roles_cliente(db, cid)
        db.commit()
        roles = (
            db.query(Rol)
            .filter(Rol.cliente_id == cid)
            .execution_options(skip_tenant=True)
            .order_by(Rol.es_sistema.desc(), Rol.nombre.asc())
            .all()
        )
    return {
        "catalogo": permisos_catalogo.catalogo_serializable(),
        "roles": [_rol_to_dict(db, r, cid) for r in roles],
    }


@app.post("/roles", status_code=201)
def crear_rol(
    payload: RolCreate,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    cid = _cliente_activo_o_400(current_user, db)
    nombre = (payload.nombre or "").strip()
    if len(nombre) < 2:
        raise HTTPException(status_code=400, detail="El nombre del rol debe tener al menos 2 caracteres.")
    permisos = _sanear_permisos(payload.permisos)
    clave = _clave_rol_unica(db, cid, nombre)
    rol = Rol(
        cliente_id=cid,
        clave=clave,
        nombre=nombre,
        es_sistema=False,
        permisos=permisos,
        solo_sus_pedidos=bool(payload.solo_sus_pedidos),
        solo_reposiciones_aprobadas=bool(payload.solo_reposiciones_aprobadas),
        ocultar_internos=bool(payload.ocultar_internos),
    )
    db.add(rol)
    db.commit()
    db.refresh(rol)
    return _rol_to_dict(db, rol, cid)


@app.put("/roles/{rol_id}")
def actualizar_rol(
    rol_id: int,
    payload: RolUpdate,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    cid = _cliente_activo_o_400(current_user, db)
    rol = (
        db.query(Rol)
        .filter(Rol.id == rol_id, Rol.cliente_id == cid)
        .execution_options(skip_tenant=True)
        .first()
    )
    if not rol:
        raise HTTPException(status_code=404, detail="Rol no encontrado.")
    if payload.nombre is not None:
        nombre = payload.nombre.strip()
        if len(nombre) < 2:
            raise HTTPException(status_code=400, detail="El nombre del rol debe tener al menos 2 caracteres.")
        rol.nombre = nombre
    if payload.permisos is not None:
        rol.permisos = _sanear_permisos(payload.permisos)
    if payload.solo_sus_pedidos is not None:
        rol.solo_sus_pedidos = bool(payload.solo_sus_pedidos)
    if payload.solo_reposiciones_aprobadas is not None:
        rol.solo_reposiciones_aprobadas = bool(payload.solo_reposiciones_aprobadas)
    if payload.ocultar_internos is not None:
        rol.ocultar_internos = bool(payload.ocultar_internos)
    db.add(rol)
    db.commit()
    db.refresh(rol)
    return _rol_to_dict(db, rol, cid)


@app.delete("/roles/{rol_id}")
def eliminar_rol(
    rol_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    cid = _cliente_activo_o_400(current_user, db)
    rol = (
        db.query(Rol)
        .filter(Rol.id == rol_id, Rol.cliente_id == cid)
        .execution_options(skip_tenant=True)
        .first()
    )
    if not rol:
        raise HTTPException(status_code=404, detail="Rol no encontrado.")
    en_uso = (
        db.query(Usuario)
        .filter(Usuario.cliente_id == cid, func.lower(Usuario.rol) == rol.clave)
        .execution_options(skip_tenant=True)
        .count()
    )
    if en_uso > 0:
        raise HTTPException(
            status_code=409,
            detail=f"No se puede borrar: {en_uso} usuario(s) tienen este rol. Reasígnalos primero.",
        )
    db.delete(rol)
    db.commit()
    return {"ok": True, "deleted": rol_id}


@app.get("/admin/users")
def admin_list_users(
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("admin.usuarios", escribir=False)),
):
    users = db.query(Usuario).order_by(Usuario.username.asc()).all()
    # Mapa cliente_id -> nombre para mostrar la institución de cada usuario.
    nombres = {
        c.id: c.nombre
        for c in db.query(Cliente).execution_options(skip_tenant=True).all()
    }
    out = []
    for u in users:
        d = _user_admin_dict(u)
        d["cliente_nombre"] = nombres.get(u.cliente_id) if u.cliente_id else None
        out.append(d)
    return out


@app.post("/admin/users", status_code=201)
def admin_create_user(
    payload: AdminUserCreate,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("admin.usuarios")),
):
    username = (payload.username or "").strip()
    if len(username) < 3:
        raise HTTPException(status_code=400, detail="El username debe tener al menos 3 caracteres.")

    email = _validate_email_or_400(payload.email)
    rol = (payload.rol or "").strip().lower()
    if rol not in ALLOWED_ROLES:
        raise HTTPException(status_code=400, detail="Rol no válido.")

    status_norm = (payload.status or "pendiente").strip().lower()
    # Solo permitimos crear en 'pendiente' o 'activo'. Activo será raro pero permitido.
    if status_norm not in {"pendiente", "activo"}:
        raise HTTPException(status_code=400, detail="Estado inicial no válido.")

    # --- Ayuntamiento del nuevo usuario ---
    creador_rol = (current_user.rol or "").strip().lower()
    if creador_rol == ROL_ADMIN_GLOBAL:
        # El admin global elige el ayuntamiento (payload.cliente_id o X-Cliente-Id).
        target_cid = payload.cliente_id if payload.cliente_id is not None else tenant.get_session_cliente(db)
        if rol != ROL_ADMIN_GLOBAL:
            if target_cid is None:
                raise HTTPException(
                    status_code=400,
                    detail="Indica el ayuntamiento (cliente_id) del nuevo usuario.",
                )
            existe_cli = db.query(Cliente).filter(Cliente.id == target_cid).first()
            if not existe_cli:
                raise HTTPException(status_code=400, detail="El ayuntamiento indicado no existe.")
        else:
            target_cid = None  # otro admin global no pertenece a ningún ayuntamiento
    else:
        # admin_vivero: siempre en su propio ayuntamiento. No puede crear admins
        # globales ni usuarios de otros ayuntamientos.
        if rol == ROL_ADMIN_GLOBAL:
            raise HTTPException(status_code=403, detail="No puedes crear administradores globales.")
        target_cid = current_user.cliente_id

    # Verificar unicidad GLOBAL (username y email son únicos en toda la BD, no
    # solo dentro del ayuntamiento) → saltamos el auto-filtro por cliente.
    existing_username = (
        db.query(Usuario)
        .filter(func.lower(Usuario.username) == username.lower())
        .execution_options(skip_tenant=True)
        .first()
    )
    if existing_username:
        raise HTTPException(status_code=409, detail="Ya existe un usuario con ese nombre.")

    existing_email = (
        db.query(Usuario)
        .filter(func.lower(Usuario.email) == email)
        .execution_options(skip_tenant=True)
        .first()
    )
    if existing_email:
        raise HTTPException(status_code=409, detail="Ya existe un usuario con ese email.")

    # Si se indica una contraseña directa (útil cuando el correo no está
    # configurado), el usuario se crea ACTIVO con esa clave y sin flujo de email.
    # Si no, se crea con un placeholder y se envía invitación de activación.
    password_directa = (payload.password or "").strip()
    if password_directa:
        _validate_password_or_400(password_directa)  # mínimo 8 caracteres
        password_hash = pwd_context.hash(password_directa)
        status_norm = "activo"
    else:
        # Placeholder hasheado: nunca conocido por nadie. Se reemplaza al activar.
        password_hash = pwd_context.hash(uuid.uuid4().hex)

    user = Usuario(
        username=username,
        email=email,
        password_hash=password_hash,
        status=status_norm,
        rol=rol,
        failed_login_attempts=0,
        cliente_id=target_cid,
    )
    db.add(user)
    db.flush()

    # Generar token de activación + enviar email solo si queda en pendiente
    # (es decir, cuando NO se ha fijado una contraseña directa).
    if status_norm == "pendiente":
        raw_token = account_tokens.issue_token(
            db, user, "activate", created_by=current_user.username
        )
        db.commit()
        try:
            email_service.send_invitation_email(
                to=user.email, username=user.username, token=raw_token
            )
        except Exception as e:  # noqa: BLE001
            print(f"[admin_create_user] Email send failed: {e}")
    else:
        db.commit()

    db.refresh(user)
    return _user_admin_dict(user)


@app.patch("/admin/users/{user_id}")
def admin_update_user(
    user_id: int,
    payload: AdminUserUpdate,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("admin.usuarios")),
):
    user = db.query(Usuario).filter(Usuario.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")

    if payload.email is not None:
        new_email = _validate_email_or_400(payload.email)
        existing = (
            db.query(Usuario)
            .filter(func.lower(Usuario.email) == new_email, Usuario.id != user.id)
            .execution_options(skip_tenant=True)
            .first()
        )
        if existing:
            raise HTTPException(status_code=409, detail="Otro usuario ya tiene ese email.")
        user.email = new_email

    if payload.rol is not None:
        rol = payload.rol.strip().lower()
        if rol not in ALLOWED_ROLES:
            raise HTTPException(status_code=400, detail="Rol no válido.")
        # Evitar dejar el sistema sin admins
        if user.rol == "admin" and rol != "admin":
            admin_count = db.query(Usuario).filter(
                Usuario.rol == "admin", Usuario.status == "activo", Usuario.id != user.id
            ).count()
            if admin_count == 0:
                raise HTTPException(
                    status_code=400,
                    detail="No puedes quitar el rol de admin al último administrador activo.",
                )
        user.rol = rol

    if payload.status is not None:
        new_status = payload.status.strip().lower()
        if new_status not in ALLOWED_STATUSES_FOR_UPDATE:
            raise HTTPException(status_code=400, detail="Estado no válido.")
        # Si pasamos a activo o inactivo desde bloqueado, reseteamos el contador
        if new_status in {"activo", "inactivo"}:
            user.failed_login_attempts = 0
        # Idem: no dejar al sistema sin admins activos
        if user.rol == "admin" and user.status == "activo" and new_status != "activo":
            admin_count = db.query(Usuario).filter(
                Usuario.rol == "admin", Usuario.status == "activo", Usuario.id != user.id
            ).count()
            if admin_count == 0:
                raise HTTPException(
                    status_code=400,
                    detail="No puedes desactivar al último administrador activo.",
                )
        user.status = new_status

    # Cambio de ayuntamiento (institución): SOLO el superadmin puede mover un
    # usuario entre ayuntamientos (o dejarlo global con null). Un admin/admin_vivero
    # no puede reasignar usuarios fuera de su propio ayuntamiento.
    if payload.set_cliente:
        if (current_user.rol or "").strip().lower() != ROL_ADMIN_GLOBAL:
            raise HTTPException(status_code=403, detail="Solo el superadmin puede cambiar la institución de un usuario.")
        if payload.cliente_id is not None:
            existe_cli = db.query(Cliente).filter(Cliente.id == payload.cliente_id).first()
            if not existe_cli:
                raise HTTPException(status_code=400, detail="El ayuntamiento indicado no existe.")
        user.cliente_id = payload.cliente_id

    db.add(user)
    db.commit()
    db.refresh(user)
    return _user_admin_dict(user)


@app.delete("/admin/users/{user_id}")
def admin_delete_user(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("admin.usuarios")),
):
    user = db.query(Usuario).filter(Usuario.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")

    # No te dejes a ti mismo fuera del sistema.
    if user.id == current_user.id:
        raise HTTPException(
            status_code=400,
            detail="No puedes borrar tu propio usuario.",
        )

    # No dejar al sistema sin admins activos.
    if (user.rol or "").lower() == "admin":
        admin_count = db.query(Usuario).filter(
            Usuario.rol == "admin",
            Usuario.status == "activo",
            Usuario.id != user.id,
        ).count()
        if admin_count == 0:
            raise HTTPException(
                status_code=400,
                detail="No puedes borrar al último administrador activo.",
            )

    # Borrado en cascada manual de tokens (FK sin ondelete=CASCADE).
    db.query(AccountToken).filter(AccountToken.user_id == user.id).delete(
        synchronize_session=False
    )
    db.delete(user)
    db.commit()

    return {"ok": True, "deleted_user_id": user_id}


@app.post("/admin/users/{user_id}/resend-invitation")
def admin_resend_invitation(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("admin.usuarios")),
):
    user = db.query(Usuario).filter(Usuario.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")
    if (user.status or "").strip().lower() != "pendiente":
        raise HTTPException(
            status_code=400,
            detail="Solo se puede reenviar invitación a usuarios en estado 'pendiente'.",
        )
    if not user.email:
        raise HTTPException(status_code=400, detail="El usuario no tiene email registrado.")

    raw_token = account_tokens.issue_token(db, user, "activate", created_by=current_user.username)
    db.commit()
    try:
        email_service.send_invitation_email(
            to=user.email, username=user.username, token=raw_token
        )
    except Exception as e:  # noqa: BLE001
        print(f"[admin_resend_invitation] Email send failed: {e}")
    return {"ok": True}


@app.post("/admin/users/{user_id}/reset-password")
def admin_reset_password(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("admin.usuarios")),
):
    user = db.query(Usuario).filter(Usuario.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")
    if not user.email:
        raise HTTPException(status_code=400, detail="El usuario no tiene email registrado.")

    raw_token = account_tokens.issue_token(db, user, "reset", created_by=current_user.username)
    db.commit()
    try:
        email_service.send_reset_password_email(
            to=user.email, username=user.username, token=raw_token
        )
    except Exception as e:  # noqa: BLE001
        print(f"[admin_reset_password] Email send failed: {e}")
    return {"ok": True}


@app.post("/admin/users/{user_id}/unlock")
def admin_unlock_user(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("admin.usuarios")),
):
    user = db.query(Usuario).filter(Usuario.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")
    if (user.status or "").strip().lower() != "bloqueado":
        raise HTTPException(
            status_code=400,
            detail="Solo se puede desbloquear a usuarios en estado 'bloqueado'.",
        )
    if not user.email:
        raise HTTPException(status_code=400, detail="El usuario no tiene email registrado.")

    raw_token = account_tokens.issue_token(db, user, "unlock", created_by=current_user.username)
    db.commit()
    try:
        email_service.send_unlock_email(
            to=user.email, username=user.username, token=raw_token
        )
    except Exception as e:  # noqa: BLE001
        print(f"[admin_unlock_user] Email send failed: {e}")
    return {"ok": True}


# =============================
# TOKENS PÚBLICOS (sin auth)
# Activación inicial · Reset password · Unlock
# =============================
class ConsumeTokenIn(BaseModel):
    new_password: str


def _validate_password_or_400(pwd: str) -> str:
    if not pwd or len(pwd) < 8:
        raise HTTPException(
            status_code=400,
            detail="La contraseña debe tener al menos 8 caracteres.",
        )
    if len(pwd) > 200:
        raise HTTPException(
            status_code=400,
            detail="La contraseña es demasiado larga.",
        )
    return pwd


# Mensaje único de la política de contraseñas fuertes. Se comparte con el
# frontend (CuentaToken) para que el usuario vea exactamente el mismo requisito.
PASSWORD_POLICY_MESSAGE = (
    "La contraseña debe tener al menos 8 caracteres e incluir una mayúscula, "
    "una minúscula, un número y un símbolo."
)


def _validate_strong_password_or_400(pwd: str) -> str:
    """Política reforzada para contraseñas fijadas mediante un enlace con token
    (reset de contraseña, activación de cuenta y desbloqueo): mínimo 8 caracteres
    con al menos una mayúscula, una minúscula, un número y un símbolo."""
    pwd = _validate_password_or_400(pwd)  # longitud mínima/máxima
    tiene_min = any(c.islower() for c in pwd)
    tiene_may = any(c.isupper() for c in pwd)
    tiene_num = any(c.isdigit() for c in pwd)
    tiene_sim = any(not c.isalnum() for c in pwd)
    if not (tiene_min and tiene_may and tiene_num and tiene_sim):
        raise HTTPException(status_code=400, detail=PASSWORD_POLICY_MESSAGE)
    return pwd


class ForgotPasswordIn(BaseModel):
    # El flujo de autoservicio identifica la cuenta SOLO por el email con el que
    # se registró. `username` se mantiene opcional por compatibilidad con clientes
    # antiguos, pero no es necesario ni se exige.
    email: str
    username: Optional[str] = None


@app.get("/admin/email-config")
def admin_email_config(current_user: Usuario = Depends(require_global_admin())):
    """Estado de la configuración de correo (sin secretos), para diagnóstico."""
    return email_service.config_status()


@app.post("/admin/email-test")
def admin_email_test(
    to: str,
    current_user: Usuario = Depends(require_global_admin()),
):
    """Envía un correo de prueba al destino indicado y reporta si funcionó."""
    dest = (to or "").strip()
    if not dest:
        raise HTTPException(status_code=400, detail="Indica un email de destino.")
    try:
        email_service.send_test_email(to=dest)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Fallo al enviar el correo de prueba: {e}")
    return {"ok": True, "driver": email_service.config_status().get("driver"), "to": dest}


@app.post("/auth/forgot-password")
def auth_forgot_password(payload: ForgotPasswordIn, db: Session = Depends(get_db)):
    """
    Endpoint público (sin auth) para solicitar reset de contraseña desde el login.
    Si el email coincide con el de un usuario activo, envía un email con un enlace
    de un solo uso válido 1 hora. Si no coincide, ignora silenciosamente la
    petición.

    En todos los casos devuelve 200 OK con el mismo mensaje genérico para no
    filtrar información sobre qué usuarios/emails existen en el sistema.
    """
    GENERIC_RESPONSE = {
        "ok": True,
        "message": (
            "Si el email coincide con una cuenta válida, recibirás un correo "
            "con instrucciones para restablecer tu contraseña."
        ),
    }

    email = (payload.email or "").strip().lower()

    if not email or "@" not in email:
        return GENERIC_RESPONSE

    # La cuenta se identifica SOLO por el email de registro. Si hubiera más de un
    # usuario con el mismo email, se toma el más antiguo de forma determinista.
    user = (
        db.query(Usuario)
        .filter(func.lower(Usuario.email) == email)
        .order_by(Usuario.id.asc())
        .first()
    )

    if not user:
        return GENERIC_RESPONSE

    # Solo procesamos si el usuario está en un estado en el que un reset tiene sentido.
    status_norm = (user.status or "").strip().lower()
    if status_norm not in {"activo", "bloqueado"}:
        return GENERIC_RESPONSE

    try:
        # El enlace de reset vive 1 hora (lo fija LIFETIME_BY_PURPOSE["reset"]).
        raw_token = account_tokens.issue_token(db, user, "reset", created_by="self-service")
        db.commit()
        email_service.send_reset_password_email(
            to=user.email, username=user.username, token=raw_token
        )
    except Exception as e:  # noqa: BLE001
        # Tampoco filtramos el error al cliente.
        print(f"[auth_forgot_password] Error procesando solicitud: {e}")

    return GENERIC_RESPONSE


@app.get("/auth/token/{token}")
def auth_token_validate(token: str, db: Session = Depends(get_db)):
    """
    Valida un token de activación/reset/unlock y devuelve metadatos seguros para
    pintar el formulario en el frontend. NO devuelve datos sensibles.
    """
    try:
        record = account_tokens.lookup_token(db, token)
    except account_tokens.TokenValidationError as e:
        raise HTTPException(status_code=400, detail={"code": e.code, "message": e.message})

    user = db.query(Usuario).filter(Usuario.id == record.user_id).first()
    if not user:
        raise HTTPException(status_code=400, detail={"code": "invalid", "message": "Token inválido."})

    return {
        "purpose": record.purpose,
        "username": user.username,
        "expires_at": record.expires_at.isoformat() + "Z",
    }


@app.post("/auth/token/{token}/consume")
def auth_token_consume(
    token: str,
    payload: ConsumeTokenIn,
    db: Session = Depends(get_db),
):
    """
    Consume un token y fija la nueva contraseña del usuario asociado.
    Operación atómica: marca el token como usado, actualiza password, ajusta status.
    """
    try:
        record = account_tokens.lookup_token(db, token)
    except account_tokens.TokenValidationError as e:
        raise HTTPException(status_code=400, detail={"code": e.code, "message": e.message})

    user = db.query(Usuario).filter(Usuario.id == record.user_id).first()
    if not user:
        raise HTTPException(status_code=400, detail={"code": "invalid", "message": "Token inválido."})

    # Toda contraseña fijada por un enlace con token debe cumplir la política
    # fuerte (mayúscula + minúscula + número + símbolo, mínimo 8).
    new_password = _validate_strong_password_or_400(payload.new_password)

    user.password_hash = pwd_context.hash(new_password)

    # Cualquier propósito deja al usuario activo y con contador de fallos a 0.
    user.status = "activo"
    user.failed_login_attempts = 0

    account_tokens.consume_token(db, record)
    db.add(user)
    db.commit()

    return {"ok": True, "purpose": record.purpose}


# =============================
# CONFIGURACIÓN DE ZONAS DEL MAPA
# =============================
class ZonaPolygonIn(BaseModel):
    id: str
    apiId: Optional[str] = None
    api_id: Optional[str] = None  # acepta ambos por flexibilidad
    nombre: str
    color: str
    puntos: str


def _serialize_zona(z: ZonaPolygon) -> dict:
    return {
        "id": z.id,
        "apiId": z.api_id,
        "nombre": z.nombre,
        "color": z.color,
        "puntos": z.puntos,
    }


@app.get("/zonas-config")
def get_zonas_config(
    response: Response,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("general.mapa", escribir=False)),
):
    """
    Devuelve la configuración de zonas del mapa DEL AYUNTAMIENTO ACTIVO.

    (En el vivero original era público; en viver-app requiere sesión para poder
    filtrar las zonas por ayuntamiento — el auto-filtro de tenant.py usa el
    cliente_id fijado en la Session al autenticar.)

    Si el ayuntamiento aún no tiene zonas configuradas, devuelve []. En ese caso
    el frontend arranca con el mapa sin zonas (cada ayuntamiento dibuja las
    suyas); ya no hereda las zonas estáticas de Santa Cruz.
    """
    # AISLAMIENTO: sin ayuntamiento activo (super-admin en «Todos los
    # ayuntamientos») NO se devuelven zonas. Antes, con cliente_id None, el
    # auto-filtro de tenant.py no se aplicaba y esta consulta devolvía las zonas
    # de TODOS los ayuntamientos mezcladas: un mapa con zonas de varios
    # ayuntamientos que, al editarse, podía sobrescribir las del ayuntamiento
    # equivocado. El super-admin debe elegir un ayuntamiento para ver/editar sus
    # zonas (la edición ya lo exigía en PUT).
    #
    # no-store: la respuesta depende del ayuntamiento activo (cabecera
    # X-Cliente-Id) pero la URL es la misma para todos. Sin esto el navegador
    # podía servir las zonas cacheadas del ayuntamiento anterior al cambiar de
    # ayuntamiento — un ayuntamiento veía las zonas de otro.
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Vary"] = "X-Cliente-Id"
    if tenant.get_session_cliente(db) is None:
        return []
    rows = db.query(ZonaPolygon).order_by(ZonaPolygon.sort_order.asc(), ZonaPolygon.id.asc()).all()
    return [_serialize_zona(z) for z in rows]


@app.put("/zonas-config")
def put_zonas_config(
    payload: list[ZonaPolygonIn],
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_permiso("general.mapa_editar_zonas")),
):
    """
    Reemplaza la configuración de zonas completa. Solo admin.

    Estrategia: borrado + insert en bloque, dentro de una transacción.
    Para los volúmenes esperados (decenas de zonas) es la opción más simple
    y robusta. El sort_order se asigna por la posición en el array enviado.
    """
    if not isinstance(payload, list):
        raise HTTPException(status_code=400, detail="Se esperaba un array de zonas.")

    # Validaciones mínimas
    seen_ids = set()
    for idx, z in enumerate(payload):
        zid = (z.id or "").strip()
        if not zid:
            raise HTTPException(status_code=400, detail=f"Zona en posición {idx} sin id.")
        if zid in seen_ids:
            raise HTTPException(status_code=400, detail=f"Id duplicado: {zid}")
        seen_ids.add(zid)
        if not (z.nombre or "").strip():
            raise HTTPException(status_code=400, detail=f"Zona {zid} sin nombre.")
        if not (z.puntos or "").strip():
            raise HTTPException(status_code=400, detail=f"Zona {zid} sin puntos.")

    # El mapa/zonas pertenecen a un ayuntamiento concreto. Necesitamos saber
    # cuál para acotar el borrado y estampar el cliente_id en las nuevas zonas.
    _cid = tenant.get_session_cliente(db)
    if _cid is None:
        raise HTTPException(
            status_code=400,
            detail="Selecciona un ayuntamiento antes de editar sus zonas.",
        )

    # Reemplazo atómico: vaciamos y reinsertamos SOLO las de este ayuntamiento.
    # OJO: los bulk .delete() NO pasan por el auto-filtro de tenant.py, por eso
    # se filtra a mano por cliente_id (si no, borraría las de todos).
    db.query(ZonaPolygon).filter(ZonaPolygon.cliente_id == _cid).delete(synchronize_session=False)
    now = datetime.utcnow()
    for idx, z in enumerate(payload):
        api_id = (z.api_id or z.apiId or z.id).strip()
        db.add(
            ZonaPolygon(
                id=z.id.strip(),
                cliente_id=_cid,
                api_id=api_id,
                nombre=z.nombre.strip(),
                color=(z.color or "#cccccc").strip(),
                puntos=z.puntos.strip(),
                sort_order=idx,
                updated_at=now,
                updated_by=current_user.username,
            )
        )
    db.commit()

    rows = db.query(ZonaPolygon).order_by(ZonaPolygon.sort_order.asc(), ZonaPolygon.id.asc()).all()
    return [_serialize_zona(z) for z in rows]


# =============================
# COPIA DE SEGURIDAD / RESTAURACIÓN (solo admin)
# =============================
# Orden de dependencias (padres → hijos). Para borrar se recorre al revés.
_BACKUP_MODELS = [
    # El ayuntamiento va primero: es el padre al que referencian todos los demás.
    Cliente,
    Usuario,
    Rol,
    Producto,
    PackComplementoLinea,
    CaducidadConfig,
    ZonaPolygon,
    Lote,
    InventarioLote,
    Pedido,
    PedidoItem,
    PedidoModificacion,
    PedidoModificacionItem,
    Movimiento,
    MovimientoLoteDetalle,
    PresupuestoAnual,
    CalendarioConfig,
    CalendarioEvento,
    AccountToken,
]


def _jsonable(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bytes):
        # Datos binarios (p.ej. la imagen del mapa, BYTEA) → base64 para que
        # sobrevivan intactos en el JSON de copia de seguridad.
        import base64
        return {"__b64__": base64.b64encode(value).decode("ascii")}
    return value


def _coerce_col(col, value):
    """Convierte el valor del JSON al tipo de la columna al restaurar."""
    if value is None:
        return None
    tname = col.type.__class__.__name__.lower()
    # Binario codificado en base64 (ver _jsonable).
    if isinstance(value, dict) and "__b64__" in value:
        import base64
        try:
            return base64.b64decode(value["__b64__"])
        except (ValueError, TypeError):
            return None
    if "largebinary" in tname or "bytea" in tname or "blob" in tname:
        if isinstance(value, str):
            return value.encode("utf-8")
    try:
        if "datetime" in tname or tname == "timestamp":
            return datetime.fromisoformat(value) if isinstance(value, str) else value
        if tname == "date":
            return date.fromisoformat(value) if isinstance(value, str) else value
        if "numeric" in tname or "float" in tname or "decimal" in tname:
            return float(value)
        if "integer" in tname or "biginteger" in tname or tname == "int":
            return int(value)
        if "boolean" in tname:
            if isinstance(value, bool):
                return value
            return str(value).strip().lower() in ("1", "true", "t", "yes", "si", "sí")
    except (ValueError, TypeError):
        return value
    return value


@app.get("/admin/backup")
def admin_backup(
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_global_admin()),
):
    """Descarga TODA la base de datos (todos los ayuntamientos) como JSON."""
    # Copia global: desactivamos el filtro por ayuntamiento en esta Session.
    set_session_cliente(db, None)
    data = {
        "_meta": {
            "version": 1,
            "generated_at": datetime.utcnow().isoformat(),
            "generated_by": getattr(current_user, "username", None),
            "app": "ViverApp",
        },
        "tables": {},
    }
    for model in _BACKUP_MODELS:
        cols = [c.key for c in sa_inspect(model).mapper.column_attrs]
        rows = db.query(model).all()
        data["tables"][model.__tablename__] = [
            {c: _jsonable(getattr(r, c)) for c in cols} for r in rows
        ]

    payload = json.dumps(data, ensure_ascii=False, default=str, indent=2)
    ts = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    filename = f"viverapp_backup_{ts}.json"
    return Response(
        content=payload,
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/admin/restore")
async def admin_restore(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_global_admin()),
):
    """Restaura la base de datos completa desde un fichero de copia de seguridad.
    ATENCIÓN: reemplaza TODOS los datos actuales (de todos los ayuntamientos)
    por los del fichero."""
    # Operación global: desactivamos el filtro por ayuntamiento para que el
    # borrado masivo y las inserciones abarquen toda la BD.
    set_session_cliente(db, None)
    raw = await file.read()
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="El fichero no es una copia de seguridad válida (JSON).")

    tables = data.get("tables")
    if not isinstance(tables, dict):
        raise HTTPException(status_code=400, detail="El fichero no tiene el formato de copia de seguridad esperado.")

    try:
        # 1) Borrar todo (hijos → padres).
        for model in reversed(_BACKUP_MODELS):
            db.query(model).delete()
        db.flush()

        # 2) Insertar (padres → hijos).
        resumen = {}
        for model in _BACKUP_MODELS:
            filas = tables.get(model.__tablename__, []) or []
            cols_map = {c.key: c for c in sa_inspect(model).mapper.columns}
            for fila in filas:
                kwargs = {}
                for k, v in fila.items():
                    col = cols_map.get(k)
                    if col is None:
                        continue
                    kwargs[k] = _coerce_col(col, v)
                db.add(model(**kwargs))
            db.flush()
            resumen[model.__tablename__] = len(filas)

        db.commit()
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        db.rollback()
        raise HTTPException(status_code=400, detail=f"No se pudo restaurar la copia: {e}")

    # 3) Reajustar las secuencias (Postgres), best-effort y en su propia
    #    transacción para que un fallo aquí no eche atrás la restauración.
    for model in _BACKUP_MODELS:
        tbl = model.__tablename__
        try:
            db.execute(text(
                f"SELECT setval(pg_get_serial_sequence('{tbl}', 'id'), "
                f"COALESCE((SELECT MAX(id) FROM {tbl}), 1))"
            ))
            db.commit()
        except Exception:
            db.rollback()

    return {"ok": True, "restaurado": resumen}

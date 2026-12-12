import streamlit as st
import sqlite3
import pandas as pd
import io
import re
import secrets
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import datetime, timedelta, date

try:
    import psycopg2
except ImportError:
    psycopg2 = None

# 1. CONFIGURACIÓN DE PÁGINA
estado_sidebar = "collapsed" if st.session_state.get("usuario_autenticado") is not None else "expanded"

st.set_page_config(
    page_title="GyC - Gastos y Control",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state=estado_sidebar
)

for clave, valor_def in [
    ("usuario_autenticado", None),
    ("token_sesion", None),
    ("vista_actual", "tablero"),
    ("id_empresa_activa", None),
    ("mov_a_solicitar_borrado", None),
]:
    if clave not in st.session_state:
        st.session_state[clave] = valor_def

EMPRESA_PRUEBA_NOMBRE = "Insumos y limpieza srl"
EMPRESA_PRUEBA_CUIT = "30-71894520-3"

ROLES_EMPRESA = [
    "Ventas",
    "Compras",
    "Legales",
    "Personas",
    "Depósito",
    "Administrador ventas",
    "Administrador compras",
    "Administrador general",
    "Administrador legales",
    "CEO",
]

ROLES_ADMIN = {
    "Administrador ventas",
    "Administrador compras",
    "Administrador general",
    "Administrador legales",
    "CEO",
}

MAPA_ADMIN_POR_ROL = {
    "Ventas": ["Administrador ventas"],
    "Compras": ["Administrador compras"],
    "Legales": ["Administrador legales"],
    "Personas": ["Administrador general", "CEO"],
    "Depósito": ["Administrador general", "CEO"],
}

def es_rol_admin(rol: str) -> bool:
    r = str(rol or "").strip()
    return r in ROLES_ADMIN or r.lower() == "admin"

def roles_aprobadores_para(rol_solicitante: str) -> list:
    r = str(rol_solicitante or "").strip()
    especificos = MAPA_ADMIN_POR_ROL.get(r, [])
    return list(dict.fromkeys(especificos + ["Administrador general", "CEO", "admin"]))

CLAVES_PROVISORIAS_FACILES = [
    "GyC1234",
    "Control2026",
    "Empresa123",
    "Clave1234"
]

CUENTAS_INICIALES_EMPRESA = [
    ("Cuenta Bancaria Principal", "Banco", "ARS", 0.0),
    ("Mercado Pago Empresa", "Billetera Virtual", "ARS", 0.0),
    ("Caja Chica Efectivo", "Efectivo", "ARS", 0.0),
    ("Tarjeta Corporativa", "Tarjeta Corporativa", "ARS", 0.0),
]

CENTROS_INICIALES_EMPRESA = [
    "General",
    "Operaciones",
    "Administración",
    "Ventas y Marketing",
    "Impuestos y Legales",
]

CATEGORIAS_INICIALES_EMPRESA = [
    ("Ventas / Facturación", "Ingreso", "No Aplica"),
    ("Cobranzas / Otros Ingresos", "Ingreso", "No Aplica"),
    ("Proveedores / Mercadería", "Egreso", "Variable"),
    ("Sueldos y Cargas Sociales", "Egreso", "Fijo"),
    ("Alquiler y Expensas", "Egreso", "Fijo"),
    ("Servicios e Internet", "Egreso", "Fijo"),
    ("Impuestos y Tasas", "Egreso", "Variable"),
    ("Comisiones Bancarias", "Egreso", "Variable"),
    ("Marketing y Publicidad", "Egreso", "Variable"),
    ("Mantenimiento e Insumos", "Egreso", "Variable"),
]

def normalizar_cuit(cuit_str: str) -> str:
    return re.sub(r"\D", "", str(cuit_str or ""))

# --- CAPA DE CONEXIÓN HÍBRIDA (NEON POSTGRESQL / SQLITE) ---
def usar_postgres():
    try:
        return "database" in st.secrets and psycopg2 is not None
    except Exception:
        return False

def obtener_conexion():
    if usar_postgres():
        db = st.secrets["database"]
        conn = psycopg2.connect(
            host=db["host"],
            port=int(db.get("port", 5432)),
            dbname=db["dbname"],
            user=db["user"],
            password=db["password"],
            sslmode="require",
        )
        return conn, "postgres"
    conn = sqlite3.connect("gyc_local.db")
    return conn, "sqlite"

def adaptar_query(sql, tipo_bd):
    return sql.replace("?", "%s") if tipo_bd == "postgres" else sql

def ejecutar_sql(cursor, sql, params=None, tipo_bd="sqlite"):
    q = adaptar_query(sql, tipo_bd)
    if params is not None:
        cursor.execute(q, params)
    else:
        cursor.execute(q)

def leer_sql(sql, conexion, params=None, tipo_bd="sqlite"):
    q = adaptar_query(sql, tipo_bd)
    if params is not None:
        return pd.read_sql_query(q, conexion, params=params)
    return pd.read_sql_query(q, conexion)

def sembrar_estructura_empresa(cursor, id_emp: int, tipo_bd: str):
    for nom_cta, tipo_cta, mon_cta, saldo_ini in CUENTAS_INICIALES_EMPRESA:
        ejecutar_sql(
            cursor,
            "INSERT INTO cuentas_cajas (id_empresa, nombre_cuenta, tipo_cuenta, moneda, saldo_inicial, activa) VALUES (?, ?, ?, ?, ?, 1)",
            (id_emp, nom_cta, tipo_cta, mon_cta, saldo_ini),
            tipo_bd
        )
    for nom_cc in CENTROS_INICIALES_EMPRESA:
        ejecutar_sql(
            cursor,
            "INSERT INTO centros_costo (id_empresa, nombre_centro, activo) VALUES (?, ?, 1)",
            (id_emp, nom_cc),
            tipo_bd
        )
    for nom_cat, flujo, nat in CATEGORIAS_INICIALES_EMPRESA:
        ejecutar_sql(
            cursor,
            "INSERT INTO categorias_gyc (id_empresa, nombre_categoria, tipo_flujo, naturaleza_costo, activa) VALUES (?, ?, ?, ?, 1)",
            (id_emp, nom_cat, flujo, nat),
            tipo_bd
        )

# --- INICIALIZACIÓN DE ESQUEMA Y EMPRESA DE PRUEBA ---
def inicializar_bd():
    conexion, tipo_bd = obtener_conexion()
    cursor = conexion.cursor()
    pk = "SERIAL PRIMARY KEY" if tipo_bd == "postgres" else "INTEGER PRIMARY KEY AUTOINCREMENT"
    num = "NUMERIC(15, 2)" if tipo_bd == "postgres" else "REAL"

    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS usuarios (
            id_usuario {pk},
            nombre_usuario TEXT UNIQUE NOT NULL,
            password TEXT NOT NULL,
            nombre TEXT,
            apellido TEXT,
            email TEXT UNIQUE,
            debe_cambiar_password INTEGER DEFAULT 0,
            creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS sesiones_activas (
            token TEXT PRIMARY KEY,
            nombre_usuario TEXT NOT NULL,
            expira_en TEXT NOT NULL
        )
    """)

    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS empresas (
            id_empresa {pk},
            nombre_empresa TEXT NOT NULL,
            cuit TEXT,
            rubro TEXT,
            moneda_base TEXT DEFAULT 'ARS',
            activa INTEGER DEFAULT 1,
            creada_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS empresa_usuarios (
            id_relacion {pk},
            id_empresa INTEGER NOT NULL REFERENCES empresas(id_empresa) ON DELETE CASCADE,
            id_usuario INTEGER NOT NULL REFERENCES usuarios(id_usuario) ON DELETE CASCADE,
            rol TEXT NOT NULL DEFAULT 'Ventas',
            estado TEXT NOT NULL DEFAULT 'Activo',
            UNIQUE(id_empresa, id_usuario)
        )
    """)

    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS solicitudes_rol (
            id_solicitud {pk},
            id_empresa INTEGER NOT NULL REFERENCES empresas(id_empresa) ON DELETE CASCADE,
            id_usuario INTEGER NOT NULL REFERENCES usuarios(id_usuario) ON DELETE CASCADE,
            rol_actual TEXT NOT NULL,
            rol_solicitado TEXT NOT NULL,
            estado TEXT NOT NULL DEFAULT 'Pendiente',
            revisado_por INTEGER REFERENCES usuarios(id_usuario),
            creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS cuentas_cajas (
            id_cuenta {pk},
            id_empresa INTEGER NOT NULL REFERENCES empresas(id_empresa) ON DELETE CASCADE,
            nombre_cuenta TEXT NOT NULL,
            tipo_cuenta TEXT NOT NULL,
            moneda TEXT NOT NULL DEFAULT 'ARS',
            saldo_inicial {num} NOT NULL DEFAULT 0,
            activa INTEGER DEFAULT 1
        )
    """)

    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS centros_costo (
            id_centro {pk},
            id_empresa INTEGER NOT NULL REFERENCES empresas(id_empresa) ON DELETE CASCADE,
            nombre_centro TEXT NOT NULL,
            activo INTEGER DEFAULT 1
        )
    """)

    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS categorias_gyc (
            id_categoria {pk},
            id_empresa INTEGER NOT NULL REFERENCES empresas(id_empresa) ON DELETE CASCADE,
            nombre_categoria TEXT NOT NULL,
            tipo_flujo TEXT NOT NULL DEFAULT 'Egreso',
            naturaleza_costo TEXT DEFAULT 'Variable',
            activa INTEGER DEFAULT 1
        )
    """)

    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS terceros (
            id_tercero {pk},
            id_empresa INTEGER NOT NULL REFERENCES empresas(id_empresa) ON DELETE CASCADE,
            nombre_tercero TEXT NOT NULL,
            cuit TEXT,
            tipo_tercero TEXT DEFAULT 'Proveedor',
            activo INTEGER DEFAULT 1
        )
    """)

    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS movimientos (
            id_movimiento {pk},
            id_empresa INTEGER NOT NULL REFERENCES empresas(id_empresa) ON DELETE CASCADE,
            tipo_movimiento TEXT NOT NULL,
            fecha_comprobante TEXT NOT NULL,
            fecha_pago TEXT,
            mes_computo TEXT NOT NULL,
            descripcion TEXT NOT NULL,
            monto_original {num} NOT NULL,
            moneda TEXT NOT NULL DEFAULT 'ARS',
            cotizacion_dolar {num} NOT NULL DEFAULT 1.0,
            monto_ars {num} NOT NULL,
            id_categoria INTEGER REFERENCES categorias_gyc(id_categoria),
            id_centro INTEGER REFERENCES centros_costo(id_centro),
            id_cuenta_origen INTEGER REFERENCES cuentas_cajas(id_cuenta),
            id_cuenta_destino INTEGER REFERENCES cuentas_cajas(id_cuenta),
            id_tercero INTEGER REFERENCES terceros(id_tercero),
            tipo_comprobante TEXT,
            numero_comprobante TEXT,
            estado_pago TEXT NOT NULL DEFAULT 'Pagado',
            fecha_vencimiento TEXT,
            nota TEXT,
            origen_carga TEXT DEFAULT 'manual',
            id_usuario_carga INTEGER REFERENCES usuarios(id_usuario),
            solicitado_borrado_por INTEGER REFERENCES usuarios(id_usuario),
            fecha_solicitud_borrado TIMESTAMP,
            motivo_solicitud_borrado TEXT,
            estado_registro TEXT NOT NULL DEFAULT 'Activo',
            creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    if tipo_bd == "postgres":
        cursor.execute("ALTER TABLE movimientos ADD COLUMN IF NOT EXISTS solicitado_borrado_por INTEGER REFERENCES usuarios(id_usuario)")
        cursor.execute("ALTER TABLE movimientos ADD COLUMN IF NOT EXISTS fecha_solicitud_borrado TIMESTAMP")
        cursor.execute("ALTER TABLE movimientos ADD COLUMN IF NOT EXISTS motivo_solicitud_borrado TEXT")
    else:
        cols_mov = [c[1] for c in cursor.execute("PRAGMA table_info(movimientos)").fetchall()]
        if "solicitado_borrado_por" not in cols_mov:
            cursor.execute("ALTER TABLE movimientos ADD COLUMN solicitado_borrado_por INTEGER")
        if "fecha_solicitud_borrado" not in cols_mov:
            cursor.execute("ALTER TABLE movimientos ADD COLUMN fecha_solicitud_borrado TEXT")
        if "motivo_solicitud_borrado" not in cols_mov:
            cursor.execute("ALTER TABLE movimientos ADD COLUMN motivo_solicitud_borrado TEXT")

    ejecutar_sql(
        cursor,
        "SELECT id_empresa FROM empresas WHERE LOWER(nombre_empresa) = LOWER(?)",
        (EMPRESA_PRUEBA_NOMBRE,),
        tipo_bd
    )
    existe_prueba = cursor.fetchone()
    if not existe_prueba:
        if tipo_bd == "postgres":
            cursor.execute(
                "INSERT INTO empresas (nombre_empresa, cuit, rubro, moneda_base, activa) VALUES (%s, %s, %s, 'ARS', 1) RETURNING id_empresa",
                (EMPRESA_PRUEBA_NOMBRE, EMPRESA_PRUEBA_CUIT, "Insumos y Limpieza")
            )
            id_prueba = int(cursor.fetchone()[0])
        else:
            cursor.execute(
                "INSERT INTO empresas (nombre_empresa, cuit, rubro, moneda_base, activa) VALUES (?, ?, ?, 'ARS', 1)",
                (EMPRESA_PRUEBA_NOMBRE, EMPRESA_PRUEBA_CUIT, "Insumos y Limpieza")
            )
            id_prueba = int(cursor.lastrowid)
        sembrar_estructura_empresa(cursor, id_prueba, tipo_bd)

    conexion.commit()
    conexion.close()

inicializar_bd()

# --- VALIDACIÓN DE EMPRESA HABILITADA AL REGISTRARSE ---
def buscar_empresa_habilitada(nombre_emp_in: str, cuit_in: str):
    nom_limpio = str(nombre_emp_in or "").strip().lower()
    cuit_limpio = normalizar_cuit(cuit_in)

    if not nom_limpio and not cuit_limpio:
        return None, "Debés ingresar el Nombre de la empresa y/o el CUIT que adquirió el servicio."

    conexion, tipo_bd = obtener_conexion()
    df_emp_all = leer_sql("SELECT * FROM empresas WHERE activa = 1", conexion, tipo_bd=tipo_bd)
    conexion.close()

    if df_emp_all.empty:
        return None, "No hay empresas habilitadas en el sistema."

    coincidencias = df_emp_all.copy()
    if nom_limpio:
        coincidencias = coincidencias[
            coincidencias["nombre_empresa"].astype(str).str.strip().str.lower() == nom_limpio
        ]
    if cuit_limpio:
        coincidencias = coincidencias[
            coincidencias["cuit"].apply(normalizar_cuit) == cuit_limpio
        ]

    if coincidencias.empty:
        return None, "❌ La empresa o CUIT ingresado no coincide con ninguna empresa habilitada en GyC."

    return coincidencias.iloc[0].to_dict(), None

# --- GESTIÓN DE SESIONES ---
def crear_sesion_token(nombre_usuario: str, dias: int = 90) -> str:
    token = secrets.token_urlsafe(32)
    expira_en = (datetime.utcnow() + timedelta(days=dias)).isoformat()
    conexion, tipo_bd = obtener_conexion()
    cursor = conexion.cursor()
    ejecutar_sql(
        cursor,
        "INSERT INTO sesiones_activas (token, nombre_usuario, expira_en) VALUES (?, ?, ?)",
        (token, nombre_usuario, expira_en),
        tipo_bd
    )
    conexion.commit()
    conexion.close()
    return token

def obtener_usuario_por_token(token: str):
    if not token:
        return None
    conexion, tipo_bd = obtener_conexion()
    cursor = conexion.cursor()
    ejecutar_sql(cursor, "SELECT nombre_usuario, expira_en FROM sesiones_activas WHERE token = ?", (token,), tipo_bd)
    fila = cursor.fetchone()
    if not fila:
        conexion.close()
        return None
    nombre_usuario, expira_en = fila
    if datetime.fromisoformat(expira_en) < datetime.utcnow():
        ejecutar_sql(cursor, "DELETE FROM sesiones_activas WHERE token = ?", (token,), tipo_bd)
        conexion.commit()
        conexion.close()
        return None
    conexion.close()
    return nombre_usuario

def borrar_sesion_token(token: str):
    if not token:
        return
    conexion, tipo_bd = obtener_conexion()
    cursor = conexion.cursor()
    ejecutar_sql(cursor, "DELETE FROM sesiones_activas WHERE token = ?", (token,), tipo_bd)
    conexion.commit()
    conexion.close()

# --- RECUPERACIÓN DE CONTRASEÑA ---
def enviar_correo_simple(destinatario: str, asunto: str, cuerpo_texto: str):
    smtp_cfg = st.secrets.get("email", {})
    smtp_server = smtp_cfg.get("smtp_server", "smtp.gmail.com")
    smtp_port = int(smtp_cfg.get("smtp_port", 587))
    remitente = smtp_cfg.get("remitente", "")
    password_remitente = smtp_cfg.get("password_app", "")

    if not remitente or not password_remitente:
        return False, "Falta configurar [email] remitente y password_app en Secrets."

    msg = MIMEMultipart()
    msg["From"] = remitente
    msg["To"] = destinatario
    msg["Subject"] = asunto
    msg.attach(MIMEText(cuerpo_texto, "plain", "utf-8"))

    try:
        server = smtplib.SMTP(smtp_server, smtp_port, timeout=15)
        server.starttls()
        server.login(remitente, password_remitente)
        server.sendmail(remitente, [destinatario], msg.as_string())
        server.quit()
        return True, "Enviado con éxito"
    except Exception as e:
        return False, str(e)

def asignar_clave_provisoria_facil(nombre_usuario: str) -> str:
    clave_facil = secrets.choice(CLAVES_PROVISORIAS_FACILES)
    conexion, tipo_bd = obtener_conexion()
    cursor = conexion.cursor()
    ejecutar_sql(
        cursor,
        "UPDATE usuarios SET password = ?, debe_cambiar_password = 1 WHERE LOWER(nombre_usuario) = LOWER(?)",
        (clave_facil, nombre_usuario),
        tipo_bd
    )
    conexion.commit()
    conexion.close()
    return clave_facil

def usuario_debe_cambiar_password(nombre_usuario: str) -> bool:
    if not nombre_usuario:
        return False
    conexion, tipo_bd = obtener_conexion()
    cursor = conexion.cursor()
    ejecutar_sql(
        cursor,
        "SELECT COALESCE(debe_cambiar_password, 0) FROM usuarios WHERE LOWER(nombre_usuario) = LOWER(?)",
        (nombre_usuario,),
        tipo_bd
    )
    fila = cursor.fetchone()
    conexion.close()
    return bool(fila and int(fila[0]) == 1)

def actualizar_password_definitiva(nombre_usuario: str, nueva_password: str):
    conexion, tipo_bd = obtener_conexion()
    cursor = conexion.cursor()
    ejecutar_sql(
        cursor,
        "UPDATE usuarios SET password = ?, debe_cambiar_password = 0 WHERE LOWER(nombre_usuario) = LOWER(?)",
        (nueva_password.strip(), nombre_usuario),
        tipo_bd
    )
    conexion.commit()
    conexion.close()

def enviar_correo_recuperacion(usuario_encontrado: str, email_usuario: str, clave_provisoria: str):
    destino_final = str(email_usuario).strip()
    if not destino_final:
        return False, "El usuario no tiene un correo electrónico válido registrado."
    asunto = "🔑 Clave provisoria - GyC - Gastos y Control"
    cuerpo = (
        "Hola,\n\n"
        "Recibimos una solicitud para recuperar tu cuenta en 'GyC - Gastos y Control'.\n\n"
        "Datos de acceso:\n"
        f"- Nombre de usuario: {usuario_encontrado}\n"
        f"- Correo electrónico registrado: {destino_final}\n"
        f"- Clave provisoria fácil: {clave_provisoria}\n\n"
        "Al iniciar sesión con esta clave provisoria, la aplicación te pedirá que elijas una nueva contraseña definitiva.\n\n"
        "Si no solicitaste este correo, podés ignorarlo.\n\n"
        "Saludos,\n"
        "GyC - Gastos y Control"
    )
    return enviar_correo_simple(destino_final, asunto, cuerpo)

def renderizar_bloque_recuperacion(sufijo_key: str):
    with st.expander("¿Te olvidaste tu cuenta o password?"):
        st.markdown(
            "<small>Ingresá tu correo registrado: te enviamos una clave provisoria fácil y al entrar te pedirá poner una nueva.</small>",
            unsafe_allow_html=True
        )
        email_rec = st.text_input("Correo electrónico registrado", key=f"rec_email_{sufijo_key}")
        if st.button("Enviar clave provisoria a mi correo", key=f"btn_rec_{sufijo_key}", use_container_width=True):
            if email_rec.strip():
                conexion, tipo_bd = obtener_conexion()
                cursor = conexion.cursor()
                ejecutar_sql(
                    cursor,
                    "SELECT nombre_usuario, email FROM usuarios WHERE LOWER(email) = LOWER(?)",
                    (email_rec.strip(),),
                    tipo_bd
                )
                res_recu = cursor.fetchone()
                conexion.close()
                if res_recu:
                    usr_db, mail_db = res_recu
                    clave_provisoria = asignar_clave_provisoria_facil(usr_db)
                    exito, detalle_error = enviar_correo_recuperacion(usr_db, mail_db, clave_provisoria)
                    if exito:
                        st.success(f"✉️ Enviamos una clave provisoria fácil a {mail_db}. Al iniciar sesión deberás configurar tu nueva contraseña.")
                    else:
                        st.error(f"❌ Error al enviar el correo: {detalle_error}")
                else:
                    st.error("❌ No se encontró ningún usuario registrado con ese correo.")
            else:
                st.warning("Por favor, ingresá un correo válido.")

token_url = st.query_params.get("session")
if token_url:
    st.session_state["token_sesion"] = token_url
elif st.session_state.get("token_sesion"):
    token_url = st.session_state["token_sesion"]
    st.query_params["session"] = token_url

if st.session_state["usuario_autenticado"] is None and token_url:
    usr_rec = obtener_usuario_por_token(token_url)
    if usr_rec:
        st.session_state["usuario_autenticado"] = usr_rec

# --- ALTA DE EMPRESA CON ESTRUCTURA INICIAL ---
def crear_empresa_con_plantilla(id_usuario: int, nombre_emp: str, cuit: str, rubro: str, moneda_base: str) -> int:
    conexion, tipo_bd = obtener_conexion()
    cursor = conexion.cursor()

    if tipo_bd == "postgres":
        cursor.execute(
            "INSERT INTO empresas (nombre_empresa, cuit, rubro, moneda_base, activa) VALUES (%s, %s, %s, %s, 1) RETURNING id_empresa",
            (nombre_emp.strip(), cuit.strip(), rubro.strip(), moneda_base)
        )
        id_emp = int(cursor.fetchone()[0])
    else:
        cursor.execute(
            "INSERT INTO empresas (nombre_empresa, cuit, rubro, moneda_base, activa) VALUES (?, ?, ?, ?, 1)",
            (nombre_emp.strip(), cuit.strip(), rubro.strip(), moneda_base)
        )
        id_emp = int(cursor.lastrowid)

    ejecutar_sql(
        cursor,
        "INSERT INTO empresa_usuarios (id_empresa, id_usuario, rol, estado) VALUES (?, ?, 'Administrador general', 'Activo')",
        (id_emp, int(id_usuario)),
        tipo_bd
    )

    sembrar_estructura_empresa(cursor, id_emp, tipo_bd)

    conexion.commit()
    conexion.close()
    return id_emp

# --- ESTILOS ---
st.markdown("""
    <style>
    .block-container {
        padding-top: 2.8rem;
        padding-bottom: 2rem;
        padding-left: 3rem;
        padding-right: 3rem;
    }
    .gyc-title-hero {
        font-size: 4.2rem !important;
        font-weight: 900 !important;
        font-family: 'Inter', system-ui, -apple-system, sans-serif !important;
        background: linear-gradient(90deg, #10b981 0%, #34d399 40%, #06b6d4 80%, #38bdf8 100%);
        -webkit-background-clip: text;
        -webkit-text-fill-color: transparent;
        letter-spacing: -2px !important;
        margin-bottom: 0px !important;
        line-height: 1.1 !important;
    }
    .gyc-subtitle-hero {
        color: #a7f3d0;
        font-size: 1.15rem;
        font-weight: 500;
        margin-top: 4px;
        margin-bottom: 22px;
    }
    .gyc-title-mini {
        font-size: 1.05rem !important;
        font-weight: 800 !important;
        font-family: 'Inter', system-ui, -apple-system, sans-serif !important;
        background: linear-gradient(90deg, #10b981 0%, #34d399 50%, #38bdf8 100%);
        -webkit-background-clip: text;
        -webkit-text-fill-color: transparent;
        letter-spacing: -0.3px !important;
        margin-top: -12px !important;
        margin-bottom: 18px !important;
        line-height: 1.2 !important;
    }
    .banner-empresa {
        background: linear-gradient(135deg, #022c22 0%, #064e3b 55%, #083344 100%);
        padding: 28px 32px;
        border-radius: 18px;
        border: 2px solid #34d399;
        box-shadow: 0 10px 28px rgba(6, 78, 59, 0.35);
        color: #ecfdf5;
        margin-bottom: 24px;
    }
    .banner-empresa-nombre {
        margin: 0 !important;
        font-size: 2.55rem !important;
        font-weight: 900 !important;
        color: #6ee7b7 !important;
        letter-spacing: -1px !important;
        line-height: 1.15 !important;
    }
    .banner-empresa-meta {
        margin: 8px 0 0 0 !important;
        font-size: 1.05rem !important;
        opacity: 0.95;
    }
    .caja-card {
        background: rgba(6, 78, 59, 0.28);
        border: 1px solid rgba(52, 211, 153, 0.35);
        border-radius: 12px;
        padding: 14px 18px;
        margin-bottom: 10px;
    }
    .mov-card {
        background: rgba(6, 78, 59, 0.22);
        border-left: 5px solid #10b981;
        padding: 14px 18px;
        border-radius: 12px;
        margin-bottom: 10px;
        border-top: 1px solid rgba(52, 211, 153, 0.2);
        border-right: 1px solid rgba(52, 211, 153, 0.2);
        border-bottom: 1px solid rgba(52, 211, 153, 0.2);
    }
    .mov-ingreso { border-left-color: #22d3ee; }
    .mov-transferencia { border-left-color: #a78bfa; }
    .borrado-card {
        background: rgba(127, 29, 29, 0.25);
        border: 1px solid rgba(248, 113, 113, 0.55);
        border-left: 5px solid #f87171;
        padding: 14px 18px;
        border-radius: 12px;
        margin-bottom: 10px;
    }
    .rol-card {
        background: rgba(30, 58, 138, 0.28);
        border: 1px solid rgba(96, 165, 250, 0.55);
        border-left: 5px solid #60a5fa;
        padding: 14px 18px;
        border-radius: 12px;
        margin-bottom: 10px;
    }

    @media (max-width: 768px) {
        .block-container {
            padding-top: 2.2rem !important;
            padding-bottom: 2rem !important;
            padding-left: 0.9rem !important;
            padding-right: 0.9rem !important;
        }
        .gyc-title-hero {
            font-size: 2.15rem !important;
            margin-top: 1.5rem !important;
            margin-left: 2.2rem !important;
            letter-spacing: -1.2px !important;
        }
        .gyc-subtitle-hero {
            font-size: 0.98rem !important;
            margin-left: 2.2rem !important;
            margin-bottom: 16px !important;
        }
        .gyc-title-mini {
            font-size: 0.95rem !important;
            margin-top: -8px !important;
            margin-left: 0.2rem !important;
            margin-bottom: 14px !important;
        }
        .banner-empresa {
            padding: 18px 18px !important;
            margin-bottom: 16px !important;
        }
        .banner-empresa-nombre {
            font-size: 1.7rem !important;
        }
        .banner-empresa-meta {
            font-size: 0.92rem !important;
        }
        .stTextInput label, .stSelectbox label, .stDateInput label, .stNumberInput label, .stRadio label {
            font-size: 1.05rem !important;
        }
        div[data-testid="stForm"] button, .stButton button {
            min-height: 46px !important;
            font-size: 16px !important;
        }
        .caja-card > div, .mov-card > div, .borrado-card > div, .rol-card > div {
            flex-wrap: wrap !important;
            gap: 6px !important;
        }
        h1, h2, h3 {
            margin-left: 0.2rem !important;
        }
    }
    </style>
""", unsafe_allow_html=True)

conexion, tipo_bd = obtener_conexion()
usuarios_df = leer_sql("SELECT * FROM usuarios", conexion, tipo_bd=tipo_bd)
conexion.close()

usuario_activo = st.session_state["usuario_autenticado"]
fila_usuario = (
    usuarios_df[usuarios_df["nombre_usuario"].astype(str).str.strip().str.lower() == str(usuario_activo).strip().lower()]
    if usuario_activo is not None and not usuarios_df.empty
    else pd.DataFrame()
)

esta_logueado = (usuario_activo is not None and not fila_usuario.empty)

# --- ENCABEZADO ANTES DEL LOGIN ---
if not esta_logueado:
    st.markdown('<p class="gyc-title-hero">GyC - Gastos y Control</p>', unsafe_allow_html=True)
    st.markdown('<p class="gyc-subtitle-hero">Control financiero, cajas y distribución de capital para Empresas.</p>', unsafe_allow_html=True)

# --- PANTALLA DE LOGIN / REGISTRO ---
if not esta_logueado:
    with st.container(border=True):
        modo = st.radio("Acceso a GyC:", ["Iniciar Sesión", "Crear Cuenta"], horizontal=True)
        if modo == "Iniciar Sesión":
            with st.form("form_login_gyc"):
                u_in = st.text_input("Usuario")
                p_in = st.text_input("Contraseña", type="password")
                btn_in = st.form_submit_button("Ingresar", type="primary", use_container_width=True)
            if btn_in:
                match = usuarios_df[usuarios_df["nombre_usuario"].astype(str).str.strip().str.lower() == u_in.strip().lower()]
                if match.empty:
                    st.error("❌ Usuario no encontrado.")
                elif str(match["password"].values[0]).strip() != p_in.strip():
                    st.error("❌ Contraseña incorrecta.")
                else:
                    nom_ok = match["nombre_usuario"].values[0]
                    tok = crear_sesion_token(nom_ok)
                    st.session_state["usuario_autenticado"] = nom_ok
                    st.session_state["token_sesion"] = tok
                    st.query_params["session"] = tok
                    st.rerun()
            renderizar_bloque_recuperacion("pantalla")
        else:
            st.info(f"🏢 Para registrarte debés ingresar el **Nombre** y/o **CUIT** de la empresa que adquirió el servicio (Prueba: **{EMPRESA_PRUEBA_NOMBRE}** | CUIT: **{EMPRESA_PRUEBA_CUIT}**).")
            with st.form("form_reg_gyc"):
                col_e1, col_e2, col_e3 = st.columns([2, 2, 2])
                with col_e1:
                    r_emp_nom = st.text_input("Nombre de la empresa *", placeholder="Ej. Insumos y limpieza srl")
                with col_e2:
                    r_emp_cuit = st.text_input("CUIT de la empresa (opcional si ponés nombre)", placeholder="Ej. 30-71894520-3")
                with col_e3:
                    r_rol_emp = st.selectbox("Rol en la empresa *", ROLES_EMPRESA)

                st.divider()
                col_u1, col_u2 = st.columns(2)
                with col_u1:
                    r_nom = st.text_input("Nombre *")
                    r_usr = st.text_input("Nombre de usuario *")
                    r_pwd = st.text_input("Contraseña *", type="password")
                with col_u2:
                    r_ape = st.text_input("Apellido *")
                    r_mail = st.text_input("Correo electrónico *")
                    r_conf = st.text_input("Confirmar contraseña *", type="password")

                btn_reg = st.form_submit_button("Validar Empresa y Crear Cuenta", type="primary", use_container_width=True)

            if btn_reg:
                if not r_nom.strip() or not r_ape.strip() or not r_usr.strip() or not r_mail.strip() or not r_pwd.strip():
                    st.error("⚠️ Completá todos los datos personales obligatorios (*).")
                elif not r_emp_nom.strip() and not r_emp_cuit.strip():
                    st.error("⚠️ Debés ingresar el Nombre y/o CUIT de la empresa que adquirió el servicio.")
                elif r_pwd != r_conf:
                    st.error("❌ Las contraseñas no coinciden.")
                else:
                    empresa_valida, error_emp = buscar_empresa_habilitada(r_emp_nom, r_emp_cuit)
                    if error_emp:
                        st.error(error_emp)
                    else:
                        conexion, tipo_bd = obtener_conexion()
                        cursor = conexion.cursor()
                        ejecutar_sql(
                            cursor,
                            "SELECT COUNT(*) FROM usuarios WHERE LOWER(nombre_usuario) = LOWER(?) OR LOWER(email) = LOWER(?)",
                            (r_usr.strip(), r_mail.strip()),
                            tipo_bd
                        )
                        if cursor.fetchone()[0] > 0:
                            st.error("❌ Ese usuario o correo ya existe.")
                            conexion.close()
                        else:
                            if tipo_bd == "postgres":
                                cursor.execute(
                                    "INSERT INTO usuarios (nombre_usuario, password, nombre, apellido, email, debe_cambiar_password) VALUES (%s, %s, %s, %s, %s, 0) RETURNING id_usuario",
                                    (r_usr.strip(), r_pwd.strip(), r_nom.strip(), r_ape.strip(), r_mail.strip())
                                )
                                nuevo_id_usr = int(cursor.fetchone()[0])
                            else:
                                cursor.execute(
                                    "INSERT INTO usuarios (nombre_usuario, password, nombre, apellido, email, debe_cambiar_password) VALUES (?, ?, ?, ?, ?, 0)",
                                    (r_usr.strip(), r_pwd.strip(), r_nom.strip(), r_ape.strip(), r_mail.strip())
                                )
                                nuevo_id_usr = int(cursor.lastrowid)

                            id_emp_encontrada = int(empresa_valida["id_empresa"])
                            ejecutar_sql(
                                cursor,
                                "INSERT INTO empresa_usuarios (id_empresa, id_usuario, rol, estado) VALUES (?, ?, ?, 'Activo')",
                                (id_emp_encontrada, nuevo_id_usr, r_rol_emp),
                                tipo_bd
                            )

                            conexion.commit()
                            conexion.close()

                            tok = crear_sesion_token(r_usr.strip())
                            st.session_state["usuario_autenticado"] = r_usr.strip()
                            st.session_state["token_sesion"] = tok
                            st.session_state["id_empresa_activa"] = id_emp_encontrada
                            st.query_params["session"] = tok
                            st.rerun()
    st.stop()

if usuario_debe_cambiar_password(usuario_activo):
    with st.container(border=True):
        st.warning("🔑 **Ingresaste con clave provisoria.** Por seguridad, elegí tu nueva contraseña antes de continuar.")
        with st.form("form_nueva_password_obligatoria"):
            nueva_pwd = st.text_input("Nueva contraseña", type="password")
            conf_nueva_pwd = st.text_input("Confirmar nueva contraseña", type="password")
            btn_cambiar_pwd = st.form_submit_button("Guardar nueva contraseña", type="primary", use_container_width=True)

        if btn_cambiar_pwd:
            if not nueva_pwd.strip():
                st.error("⚠️ La nueva contraseña no puede estar vacía.")
            elif nueva_pwd != conf_nueva_pwd:
                st.error("❌ Las contraseñas no coinciden.")
            else:
                actualizar_password_definitiva(usuario_activo, nueva_pwd)
                st.success("¡Contraseña actualizada! Ya podés usar GyC.")
                st.rerun()
    st.stop()

# --- USUARIO AUTENTICADO ---
id_usu_activo = int(fila_usuario["id_usuario"].values[0])

conexion, tipo_bd = obtener_conexion()
df_empresas = leer_sql(
    """
    SELECT e.id_empresa, e.nombre_empresa, e.cuit, e.rubro, e.moneda_base, eu.rol
    FROM empresas e
    INNER JOIN empresa_usuarios eu ON e.id_empresa = eu.id_empresa
    WHERE eu.id_usuario = ? AND eu.estado = 'Activo' AND e.activa = 1
    ORDER BY e.id_empresa ASC
    """,
    conexion,
    params=(id_usu_activo,),
    tipo_bd=tipo_bd
)
conexion.close()

# --- SI UN USUARIO VIEJO NO TENÍA EMPRESA VINCULADA ---
if df_empresas.empty:
    with st.container(border=True):
        st.subheader("🏢 Vinculá tu cuenta a la empresa que adquirió el servicio")
        st.info(f"Empresa de prueba habilitada: **{EMPRESA_PRUEBA_NOMBRE}** (CUIT: **{EMPRESA_PRUEBA_CUIT}**)")
        with st.form("form_vincular_empresa_existente"):
            c1, c2, c3 = st.columns(3)
            with c1:
                v_emp_nom = st.text_input("Nombre de la empresa", placeholder="Insumos y limpieza srl")
            with c2:
                v_emp_cuit = st.text_input("CUIT (opcional si ponés nombre)", placeholder="30-71894520-3")
            with c3:
                v_rol_emp = st.selectbox("Rol en la empresa", ROLES_EMPRESA)
            btn_vinc_emp = st.form_submit_button("Ingresar a la empresa", type="primary", use_container_width=True)

        if btn_vinc_emp:
            emp_ok, err_v = buscar_empresa_habilitada(v_emp_nom, v_emp_cuit)
            if err_v:
                st.error(err_v)
            else:
                id_emp_v = int(emp_ok["id_empresa"])
                conexion, tipo_bd = obtener_conexion()
                cursor = conexion.cursor()
                ejecutar_sql(
                    cursor,
                    "INSERT INTO empresa_usuarios (id_empresa, id_usuario, rol, estado) VALUES (?, ?, ?, 'Activo')",
                    (id_emp_v, id_usu_activo, v_rol_emp),
                    tipo_bd
                )
                conexion.commit()
                conexion.close()
                st.session_state["id_empresa_activa"] = id_emp_v
                st.rerun()
    st.stop()

ids_emp_disp = [int(x) for x in df_empresas["id_empresa"].tolist()]
if st.session_state["id_empresa_activa"] not in ids_emp_disp:
    st.session_state["id_empresa_activa"] = ids_emp_disp[0]

# --- SIDEBAR DE NAVEGACIÓN, EMPRESA Y SOLICITUD DE CAMBIO DE ROL ---
st.sidebar.title("🏢 Panel de Empresa")
st.sidebar.write(f"Usuario: **{usuario_activo}**")

mapa_empresas = {
    int(r["id_empresa"]): f"{r['nombre_empresa']} ({r['rol']})"
    for _, r in df_empresas.iterrows()
}
id_emp_sel = st.sidebar.selectbox(
    "Empresa activa:",
    ids_emp_disp,
    index=ids_emp_disp.index(st.session_state["id_empresa_activa"]),
    format_func=lambda x: mapa_empresas[x]
)
if id_emp_sel != st.session_state["id_empresa_activa"]:
    st.session_state["id_empresa_activa"] = id_emp_sel
    st.rerun()

id_empresa_activa = int(st.session_state["id_empresa_activa"])
fila_emp_act = df_empresas[df_empresas["id_empresa"] == id_empresa_activa].iloc[0]
rol_actual = str(fila_emp_act["rol"]).strip()
es_admin = es_rol_admin(rol_actual)

st.sidebar.caption(f"Rol activo: **{rol_actual}**")

# Verificar si el usuario ya tiene una solicitud de cambio de rol pendiente en esta empresa
conexion, tipo_bd = obtener_conexion()
df_mi_sol_rol = leer_sql(
    "SELECT * FROM solicitudes_rol WHERE id_empresa = ? AND id_usuario = ? AND estado = 'Pendiente' ORDER BY id_solicitud DESC",
    conexion,
    params=(id_empresa_activa, id_usu_activo),
    tipo_bd=tipo_bd
)
conexion.close()

if not df_mi_sol_rol.empty:
    rol_ped = df_mi_sol_rol.iloc[0]["rol_solicitado"]
    st.sidebar.info(f"⏳ Cambio a **{rol_ped}** pendiente de aprobación por un administrador.")
else:
    opciones_cambio_rol = [r for r in ROLES_EMPRESA if r != rol_actual]
    nuevo_rol_sel = st.sidebar.selectbox(
        "Solicitar cambio de rol:",
        opciones_cambio_rol,
        key="sb_cambio_rol_sel"
    )
    if st.sidebar.button("📩 Solicitar cambio de rol", use_container_width=True):
        conexion, tipo_bd = obtener_conexion()
        cursor = conexion.cursor()
        ejecutar_sql(
            cursor,
            "INSERT INTO solicitudes_rol (id_empresa, id_usuario, rol_actual, rol_solicitado, estado) VALUES (?, ?, ?, ?, 'Pendiente')",
            (id_empresa_activa, id_usu_activo, rol_actual, nuevo_rol_sel),
            tipo_bd
        )
        conexion.commit()
        conexion.close()
        st.sidebar.success(f"Solicitud enviada a los administradores para pasar a **{nuevo_rol_sel}**.")
        st.rerun()

st.sidebar.divider()
if st.sidebar.button("📊 Tablero y Carga Rápida", use_container_width=True):
    st.session_state["vista_actual"] = "tablero"
    st.rerun()
if st.sidebar.button("📑 Libro de Movimientos", use_container_width=True):
    st.session_state["vista_actual"] = "movimientos"
    st.rerun()
if st.sidebar.button("⚙️ Cajas, Áreas y Categorías", use_container_width=True):
    st.session_state["vista_actual"] = "configuracion"
    st.rerun()

st.sidebar.divider()
if st.sidebar.button("Cerrar Sesión", use_container_width=True):
    borrar_sesion_token(st.query_params.get("session") or st.session_state.get("token_sesion"))
    st.session_state["usuario_autenticado"] = None
    st.session_state["token_sesion"] = None
    st.query_params.clear()
    st.rerun()

# --- CARGA DE CATÁLOGOS, MOVIMIENTOS Y SOLICITUDES INTERNAS ---
conexion, tipo_bd = obtener_conexion()
df_cuentas = leer_sql("SELECT * FROM cuentas_cajas WHERE id_empresa = ? AND activa = 1 ORDER BY id_cuenta", conexion, params=(id_empresa_activa,), tipo_bd=tipo_bd)
df_centros = leer_sql("SELECT * FROM centros_costo WHERE id_empresa = ? AND activo = 1 ORDER BY id_centro", conexion, params=(id_empresa_activa,), tipo_bd=tipo_bd)
df_categorias = leer_sql("SELECT * FROM categorias_gyc WHERE id_empresa = ? AND activa = 1 ORDER BY id_categoria", conexion, params=(id_empresa_activa,), tipo_bd=tipo_bd)
df_terceros = leer_sql("SELECT * FROM terceros WHERE id_empresa = ? AND activo = 1 ORDER BY nombre_tercero", conexion, params=(id_empresa_activa,), tipo_bd=tipo_bd)

df_movs = leer_sql(
    """
    SELECT m.*,
           cat.nombre_categoria,
           cat.naturaleza_costo,
           cc.nombre_centro,
           co.nombre_cuenta AS cuenta_origen,
           cd.nombre_cuenta AS cuenta_destino,
           t.nombre_tercero,
           u.nombre_usuario AS usuario_carga
    FROM movimientos m
    LEFT JOIN categorias_gyc cat ON m.id_categoria = cat.id_categoria
    LEFT JOIN centros_costo cc ON m.id_centro = cc.id_centro
    LEFT JOIN cuentas_cajas co ON m.id_cuenta_origen = co.id_cuenta
    LEFT JOIN cuentas_cajas cd ON m.id_cuenta_destino = cd.id_cuenta
    LEFT JOIN terceros t ON m.id_tercero = t.id_tercero
    LEFT JOIN usuarios u ON m.id_usuario_carga = u.id_usuario
    WHERE m.id_empresa = ? AND m.estado_registro = 'Activo'
    ORDER BY m.fecha_comprobante DESC, m.id_movimiento DESC
    """,
    conexion,
    params=(id_empresa_activa,),
    tipo_bd=tipo_bd
)

df_pendientes_borrado = leer_sql(
    """
    SELECT m.*,
           cat.nombre_categoria,
           cc.nombre_centro,
           u_carga.nombre_usuario AS usuario_carga,
           u_borra.nombre_usuario AS usuario_solicita_borrado,
           eu_borra.rol AS rol_solicita_borrado
    FROM movimientos m
    LEFT JOIN categorias_gyc cat ON m.id_categoria = cat.id_categoria
    LEFT JOIN centros_costo cc ON m.id_centro = cc.id_centro
    LEFT JOIN usuarios u_carga ON m.id_usuario_carga = u_carga.id_usuario
    LEFT JOIN usuarios u_borra ON m.solicitado_borrado_por = u_borra.id_usuario
    LEFT JOIN empresa_usuarios eu_borra ON (eu_borra.id_usuario = m.solicitado_borrado_por AND eu_borra.id_empresa = m.id_empresa)
    WHERE m.id_empresa = ? AND m.estado_registro = 'Pendiente_Borrado'
    ORDER BY m.fecha_solicitud_borrado DESC, m.id_movimiento DESC
    """,
    conexion,
    params=(id_empresa_activa,),
    tipo_bd=tipo_bd
)

df_pendientes_rol = leer_sql(
    """
    SELECT sr.*, u.nombre_usuario, u.nombre, u.apellido
    FROM solicitudes_rol sr
    INNER JOIN usuarios u ON sr.id_usuario = u.id_usuario
    WHERE sr.id_empresa = ? AND sr.estado = 'Pendiente'
    ORDER BY sr.id_solicitud DESC
    """,
    conexion,
    params=(id_empresa_activa,),
    tipo_bd=tipo_bd
)

df_miembros = leer_sql(
    """
    SELECT eu.id_relacion, eu.id_usuario, eu.rol, eu.estado,
           u.nombre_usuario, u.nombre, u.apellido, u.email
    FROM empresa_usuarios eu
    INNER JOIN usuarios u ON eu.id_usuario = u.id_usuario
    WHERE eu.id_empresa = ?
    ORDER BY eu.id_relacion ASC
    """,
    conexion,
    params=(id_empresa_activa,),
    tipo_bd=tipo_bd
)
conexion.close()

# Filtrar notificaciones internas visibles según el rol del administrador
df_pendientes_para_mi = pd.DataFrame()
df_roles_para_mi = pd.DataFrame()

if es_admin:
    if not df_pendientes_borrado.empty:
        if rol_actual in ("Administrador general", "CEO", "admin"):
            df_pendientes_para_mi = df_pendientes_borrado.copy()
        else:
            df_pendientes_para_mi = df_pendientes_borrado[
                df_pendientes_borrado["rol_solicita_borrado"].apply(lambda r_s: rol_actual in roles_aprobadores_para(r_s))
            ]

    if not df_pendientes_rol.empty:
        if rol_actual in ("Administrador general", "CEO", "admin"):
            df_roles_para_mi = df_pendientes_rol.copy()
        else:
            def puede_aprobar_cambio_rol(fila_sr):
                aprob_act = roles_aprobadores_para(fila_sr["rol_actual"])
                aprob_des = roles_aprobadores_para(fila_sr["rol_solicitado"])
                return (rol_actual in aprob_act) or (rol_actual in aprob_des)
            df_roles_para_mi = df_pendientes_rol[df_pendientes_rol.apply(puede_aprobar_cambio_rol, axis=1)]

total_notif_admin = len(df_pendientes_para_mi) + len(df_roles_para_mi)

# --- BANNER PROTAGONISTA DE EMPRESA + TÍTULO PEQUEÑO POR DEBAJO ---
cuit_txt = f" | CUIT: {fila_emp_act['cuit']}" if fila_emp_act["cuit"] else ""
aviso_notif_banner = ""
if es_admin and total_notif_admin > 0:
    aviso_notif_banner = f" | 🔔 <b>{total_notif_admin} notificación(es) interna(s) pendiente(s)</b>"

st.markdown(
    f'<div class="banner-empresa">'
    f'<h1 class="banner-empresa-nombre">🏢 {fila_emp_act["nombre_empresa"]}</h1>'
    f'<p class="banner-empresa-meta">Rol: <b>{rol_actual}</b>{cuit_txt}{aviso_notif_banner}</p>'
    f'</div>'
    f'<p class="gyc-title-mini">📊 GyC - Gastos y Control</p>',
    unsafe_allow_html=True
)

# --- BANDEJA INTERNA DE APROBACIONES PARA ADMINISTRADORES (EN LA APP) ---
if es_admin and total_notif_admin > 0:
    with st.expander(f"🔔 Centro de Notificaciones y Aprobaciones ({total_notif_admin} pendiente/s)", expanded=True):
        if not df_roles_para_mi.empty:
            st.markdown("#### 🪪 Solicitudes de cambio de rol")
            for _, sr in df_roles_para_mi.iterrows():
                id_sr = int(sr["id_solicitud"])
                id_u_sr = int(sr["id_usuario"])
                nuevo_r_sr = sr["rol_solicitado"]
                nom_completo_sr = f"{sr['nombre']} {sr['apellido']} (@{sr['nombre_usuario']})"

                c_r1, c_r2, c_r3 = st.columns([4, 1, 1])
                with c_r1:
                    st.markdown(
                        f'<div class="rol-card">'
                        f'<div><b>{nom_completo_sr}</b> solicita cambiar de rol: '
                        f'<span style="opacity:0.85;">{sr["rol_actual"]}</span> ➡️ <b style="color:#93c5fd;">{nuevo_r_sr}</b></div>'
                        f'</div>',
                        unsafe_allow_html=True
                    )
                with c_r2:
                    if st.button("✅ Aprobar rol", key=f"aprobar_rol_{id_sr}", type="primary", use_container_width=True):
                        conexion, tipo_bd = obtener_conexion()
                        cursor = conexion.cursor()
                        ejecutar_sql(
                            cursor,
                            "UPDATE empresa_usuarios SET rol = ? WHERE id_empresa = ? AND id_usuario = ?",
                            (nuevo_r_sr, id_empresa_activa, id_u_sr),
                            tipo_bd
                        )
                        ejecutar_sql(
                            cursor,
                            "UPDATE solicitudes_rol SET estado = 'Aprobada', revisado_por = ? WHERE id_solicitud = ?",
                            (id_usu_activo, id_sr),
                            tipo_bd
                        )
                        conexion.commit()
                        conexion.close()
                        st.success(f"Rol actualizado a {nuevo_r_sr}.")
                        st.rerun()
                with c_r3:
                    if st.button("❌ Rechazar", key=f"rechazar_rol_{id_sr}", use_container_width=True):
                        conexion, tipo_bd = obtener_conexion()
                        cursor = conexion.cursor()
                        ejecutar_sql(
                            cursor,
                            "UPDATE solicitudes_rol SET estado = 'Rechazada', revisado_por = ? WHERE id_solicitud = ?",
                            (id_usu_activo, id_sr),
                            tipo_bd
                        )
                        conexion.commit()
                        conexion.close()
                        st.info("Solicitud de cambio de rol rechazada.")
                        st.rerun()

        if not df_pendientes_para_mi.empty:
            st.markdown("#### 🗑️ Solicitudes de borrado de movimientos")
            for _, pb in df_pendientes_para_mi.iterrows():
                id_pb = int(pb["id_movimiento"])
                motivo_txt = str(pb.get("motivo_solicitud_borrado") or "Sin motivo especificado")
                rol_sol_txt = f" ({pb['rol_solicita_borrado']})" if pb.get("rol_solicita_borrado") else ""

                c_info, c_ok, c_no = st.columns([4, 1, 1])
                with c_info:
                    st.markdown(
                        f'<div class="borrado-card">'
                        f'<div><b>[{pb["tipo_movimiento"]}] {pb["descripcion"]}</b> — <span style="color:#fca5a5; font-weight:800;">${pb["monto_ars"]:,.2f}</span></div>'
                        f'<div style="font-size:0.85rem; opacity:0.92; margin-top:4px;">'
                        f'📅 Comp: {pb["fecha_comprobante"]} | Cargó: <b>{pb["usuario_carga"] or "-"}</b> | '
                        f'Solicitó borrar: <b>{pb["usuario_solicita_borrado"] or "usuario"}{rol_sol_txt}</b>'
                        f'</div>'
                        f'<div style="font-size:0.9rem; color:#fecaca; margin-top:6px;">'
                        f'📝 <b>Motivo:</b> {motivo_txt}'
                        f'</div></div>',
                        unsafe_allow_html=True
                    )
                with c_ok:
                    if st.button("🗑️ Habilitar borrado", key=f"aprobar_borrado_{id_pb}", type="primary", use_container_width=True):
                        conexion, tipo_bd = obtener_conexion()
                        cursor = conexion.cursor()
                        ejecutar_sql(cursor, "UPDATE movimientos SET estado_registro = 'Anulado' WHERE id_movimiento = ?", (id_pb,), tipo_bd)
                        conexion.commit()
                        conexion.close()
                        st.success("Borrado habilitado y aplicado.")
                        st.rerun()
                with c_no:
                    if st.button("↩️ Rechazar", key=f"rechazar_borrado_{id_pb}", use_container_width=True):
                        conexion, tipo_bd = obtener_conexion()
                        cursor = conexion.cursor()
                        ejecutar_sql(
                            cursor,
                            "UPDATE movimientos SET estado_registro = 'Activo', solicitado_borrado_por = NULL, fecha_solicitud_borrado = NULL, motivo_solicitud_borrado = NULL WHERE id_movimiento = ?",
                            (id_pb,),
                            tipo_bd
                        )
                        conexion.commit()
                        conexion.close()
                        st.info("Solicitud rechazada: el movimiento sigue activo.")
                        st.rerun()

# ==============================================================================
# VISTA 1: TABLERO EJECUTIVO Y CARGA DE MOVIMIENTOS
# ==============================================================================
if st.session_state["vista_actual"] == "tablero":
    with st.expander("➕ Registrar Nuevo Movimiento (Egreso / Ingreso / Transferencia)", expanded=False):
        col_top1, col_top2, col_top3 = st.columns(3)
        with col_top1:
            tipo_mov = st.selectbox("Tipo de operación", ["Egreso", "Ingreso", "Transferencia"], key="gyc_tipo_mov")
        with col_top2:
            moneda_op = st.selectbox("Moneda", ["ARS", "USD"], key="gyc_moneda")
        with col_top3:
            estado_pago = st.selectbox("Estado de pago", ["Pagado", "Pendiente"], key="gyc_estado_pago")

        with st.form("form_nuevo_mov_gyc", clear_on_submit=True):
            c1, c2, c3 = st.columns(3)
            with c1:
                fecha_comp = st.date_input("Fecha del comprobante", value=date.today())
                mes_comp_def = fecha_comp.strftime("%Y-%m")
                mes_computo = st.text_input("Mes de cómputo (AAAA-MM)", value=mes_comp_def)
            with c2:
                monto_orig = st.number_input(f"Monto ({moneda_op})", min_value=0.0, format="%.2f")
                cotiz = st.number_input("Cotización USD -> ARS", min_value=1.0, value=1000.0, format="%.2f", disabled=(moneda_op == "ARS"))
            with c3:
                tipo_comp = st.selectbox("Comprobante", ["Factura A", "Factura B", "Factura C", "Recibo", "Ticket", "Resumen Tarjeta", "Interno"])
                nro_comp = st.text_input("N° Comprobante (opcional)", placeholder="Ej. 0001-00004521")

            mapa_cuentas = {int(r["id_cuenta"]): f"{r['nombre_cuenta']} ({r['tipo_cuenta']})" for _, r in df_cuentas.iterrows()}
            ids_cuentas = list(mapa_cuentas.keys())

            c4, c5 = st.columns(2)
            with c4:
                if tipo_mov == "Egreso":
                    cta_origen = st.selectbox("Cuenta / Caja de salida", ids_cuentas, format_func=lambda x: mapa_cuentas[x])
                    cta_destino = None
                elif tipo_mov == "Ingreso":
                    cta_origen = None
                    cta_destino = st.selectbox("Cuenta / Caja de ingreso", ids_cuentas, format_func=lambda x: mapa_cuentas[x])
                else:
                    cta_origen = st.selectbox("Desde cuenta (Origen)", ids_cuentas, format_func=lambda x: mapa_cuentas[x])
                    cta_destino = st.selectbox("Hacia cuenta (Destino)", ids_cuentas, format_func=lambda x: mapa_cuentas[x])

            with c5:
                if tipo_mov != "Transferencia":
                    df_cats_f = df_categorias[df_categorias["tipo_flujo"].isin([tipo_mov, "Ambos"])]
                    if df_cats_f.empty:
                        df_cats_f = df_categorias
                    mapa_cats = {int(r["id_categoria"]): f"{r['nombre_categoria']} [{r['naturaleza_costo']}]" for _, r in df_cats_f.iterrows()}
                    cat_sel = st.selectbox("Categoría", list(mapa_cats.keys()), format_func=lambda x: mapa_cats[x])

                    mapa_cc = {int(r["id_centro"]): r["nombre_centro"] for _, r in df_centros.iterrows()}
                    cc_sel = st.selectbox("Centro de Costo / Área", list(mapa_cc.keys()), format_func=lambda x: mapa_cc[x])
                else:
                    cat_sel = None
                    cc_sel = None
                    st.info("Las transferencias mueven saldo entre cajas sin alterar el resultado mensual.")

            c6, c7 = st.columns(2)
            with c6:
                opciones_terc = [0] + [int(r["id_tercero"]) for _, r in df_terceros.iterrows()]
                mapa_terc = {0: "— Sin especificar —"}
                for _, r in df_terceros.iterrows():
                    mapa_terc[int(r["id_tercero"])] = f"{r['nombre_tercero']} ({r['tipo_tercero']})"
                tercero_sel = st.selectbox("Proveedor / Cliente (opcional)", opciones_terc, format_func=lambda x: mapa_terc[x])
            with c7:
                fecha_venc = st.date_input("Fecha de vencimiento (si está Pendiente)", value=date.today()) if estado_pago == "Pendiente" else None

            desc_mov = st.text_input("Concepto / Descripción", placeholder="Ej. Compra insumos, Pago servicio luz, Cobro factura cliente...")
            nota_mov = st.text_input("Nota interna (opcional)")

            btn_guardar_mov = st.form_submit_button("Guardar Movimiento", type="primary", use_container_width=True)

        if btn_guardar_mov:
            if not desc_mov.strip():
                st.warning("Ingresá una descripción para el movimiento.")
            elif monto_orig <= 0:
                st.warning("El monto debe ser mayor a 0.")
            elif tipo_mov == "Transferencia" and cta_origen == cta_destino:
                st.warning("En una transferencia, la cuenta de origen y destino deben ser distintas.")
            else:
                cotiz_final = float(cotiz) if moneda_op == "USD" else 1.0
                monto_ars_final = float(monto_orig) * cotiz_final
                f_pago_str = str(fecha_comp) if estado_pago == "Pagado" else None
                f_venc_str = str(fecha_venc) if fecha_venc else None
                id_terc_db = int(tercero_sel) if tercero_sel != 0 else None

                conexion, tipo_bd = obtener_conexion()
                cursor = conexion.cursor()
                ejecutar_sql(
                    cursor,
                    """
                    INSERT INTO movimientos (
                        id_empresa, tipo_movimiento, fecha_comprobante, fecha_pago, mes_computo,
                        descripcion, monto_original, moneda, cotizacion_dolar, monto_ars,
                        id_categoria, id_centro, id_cuenta_origen, id_cuenta_destino, id_tercero,
                        tipo_comprobante, numero_comprobante, estado_pago, fecha_vencimiento,
                        nota, origen_carga, id_usuario_carga, estado_registro
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'manual', ?, 'Activo')
                    """,
                    (
                        id_empresa_activa, tipo_mov, str(fecha_comp), f_pago_str, mes_computo.strip(),
                        desc_mov.strip(), float(monto_orig), moneda_op, cotiz_final, monto_ars_final,
                        cat_sel, cc_sel, cta_origen, cta_destino, id_terc_db,
                        tipo_comp, nro_comp.strip(), estado_pago, f_venc_str,
                        nota_mov.strip(), id_usu_activo
                    ),
                    tipo_bd
                )
                conexion.commit()
                conexion.close()
                st.success("¡Movimiento registrado con éxito!")
                st.rerun()

    # --- FILTRO DE MES PARA EL TABLERO ---
    mes_actual_str = date.today().strftime("%Y-%m")
    meses_disp = sorted(df_movs["mes_computo"].dropna().unique().tolist(), reverse=True) if not df_movs.empty else []
    if mes_actual_str not in meses_disp:
        meses_disp.insert(0, mes_actual_str)

    mes_sel_tablero = st.selectbox("📅 Período analizado (Mes de cómputo):", meses_disp, index=0)
    df_mes = df_movs[df_movs["mes_computo"] == mes_sel_tablero] if not df_movs.empty else pd.DataFrame()

    ingresos_mes = df_mes[(df_mes["tipo_movimiento"] == "Ingreso") & (df_mes["estado_pago"] == "Pagado")]["monto_ars"].sum() if not df_mes.empty else 0.0
    egresos_mes = df_mes[(df_mes["tipo_movimiento"] == "Egreso") & (df_mes["estado_pago"] == "Pagado")]["monto_ars"].sum() if not df_mes.empty else 0.0
    flujo_neto = ingresos_mes - egresos_mes
    pendiente_pagar = df_movs[(df_movs["tipo_movimiento"] == "Egreso") & (df_movs["estado_pago"] == "Pendiente")]["monto_ars"].sum() if not df_movs.empty else 0.0

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("💰 Ingresos Cobrados", f"${ingresos_mes:,.2f}")
    k2.metric("💸 Egresos Pagados", f"${egresos_mes:,.2f}")
    k3.metric("📈 Resultado Caja Mes", f"${flujo_neto:,.2f}")
    k4.metric("⏳ Pendiente de Pago (Total)", f"${pendiente_pagar:,.2f}")

    st.divider()

    col_izq, col_der = st.columns(2)

    with col_izq:
        st.subheader("🏦 Saldos Actuales por Cuenta / Caja")
        df_pagados = df_movs[df_movs["estado_pago"] == "Pagado"] if not df_movs.empty else pd.DataFrame()
        saldo_total_empresa = 0.0

        for _, cta in df_cuentas.iterrows():
            id_c = int(cta["id_cuenta"])
            s_ini = float(cta["saldo_inicial"] or 0.0)
            entradas = df_pagados[df_pagados["id_cuenta_destino"] == id_c]["monto_ars"].sum() if not df_pagados.empty else 0.0
            salidas = df_pagados[df_pagados["id_cuenta_origen"] == id_c]["monto_ars"].sum() if not df_pagados.empty else 0.0
            saldo_vivo = s_ini + entradas - salidas
            saldo_total_empresa += saldo_vivo

            st.markdown(
                f'<div class="caja-card">'
                f'<div style="display:flex; justify-content:space-between; align-items:center;">'
                f'<div><b>{cta["nombre_cuenta"]}</b> <span style="opacity:0.75; font-size:0.85rem;">({cta["tipo_cuenta"]})</span></div>'
                f'<div style="font-size:1.15rem; font-weight:800; color:#34d399;">${saldo_vivo:,.2f}</div>'
                f'</div></div>',
                unsafe_allow_html=True
            )
        st.metric("Liquidez Total Consolidada", f"${saldo_total_empresa:,.2f}")

    with col_der:
        st.subheader("📊 Distribución del Egreso del Mes")
        df_eg_mes = df_mes[(df_mes["tipo_movimiento"] == "Egreso") & (df_mes["estado_pago"] == "Pagado")] if not df_mes.empty else pd.DataFrame()

        if df_eg_mes.empty:
            st.info(f"No hay egresos pagados registrados en {mes_sel_tablero}.")
        else:
            st.markdown("**Por Centro de Costo (Área):**")
            por_cc = df_eg_mes.groupby("nombre_centro", dropna=False)["monto_ars"].sum().sort_values(ascending=False)
            for area, val in por_cc.items():
                pct = (val / egresos_mes * 100) if egresos_mes > 0 else 0
                st.write(f"• **{area or 'Sin área'}**: ${val:,.2f} ({pct:.1f}%)")
                st.progress(min(max(pct / 100.0, 0.0), 1.0))

            st.markdown("---")
            st.markdown("**Estructura Fijos vs. Variables:**")
            por_nat = df_eg_mes.groupby("naturaleza_costo", dropna=False)["monto_ars"].sum()
            for nat, val in por_nat.items():
                pct = (val / egresos_mes * 100) if egresos_mes > 0 else 0
                st.write(f"• **{nat or 'Sin definir'}**: ${val:,.2f} ({pct:.1f}%)")

# ==============================================================================
# VISTA 2: LIBRO DE MOVIMIENTOS Y SOLICITUDES DE BORRADO
# ==============================================================================
elif st.session_state["vista_actual"] == "movimientos":
    st.subheader("📑 Libro de Movimientos")

    if df_movs.empty:
        st.info("Todavía no hay movimientos activos cargados en esta empresa.")
    else:
        if es_admin:
            f1, f2, f3, f4 = st.columns(4)
        else:
            f1, f2, f3 = st.columns(3)

        with f1:
            meses_f = ["Todos"] + sorted(df_movs["mes_computo"].dropna().unique().tolist(), reverse=True)
            sel_m = st.selectbox("Mes de cómputo", meses_f)
        with f2:
            sel_t = st.selectbox("Tipo de movimiento", ["Todos", "Egreso", "Ingreso", "Transferencia"])
        with f3:
            sel_e = st.selectbox("Estado de pago", ["Todos", "Pagado", "Pendiente"])

        sel_u = "Todos"
        if es_admin:
            with f4:
                usuarios_lista = ["Todos"] + sorted(df_movs["usuario_carga"].dropna().unique().tolist())
                sel_u = st.selectbox("Usuario que cargó", usuarios_lista)

        df_vista = df_movs.copy()
        if sel_m != "Todos":
            df_vista = df_vista[df_vista["mes_computo"] == sel_m]
        if sel_t != "Todos":
            df_vista = df_vista[df_vista["tipo_movimiento"] == sel_t]
        if sel_e != "Todos":
            df_vista = df_vista[df_vista["estado_pago"] == sel_e]
        if es_admin and sel_u != "Todos":
            df_vista = df_vista[df_vista["usuario_carga"] == sel_u]

        for _, r in df_vista.iterrows():
            id_m = int(r["id_movimiento"])
            clase = "mov-card"
            if r["tipo_movimiento"] == "Ingreso":
                clase += " mov-ingreso"
            elif r["tipo_movimiento"] == "Transferencia":
                clase += " mov-transferencia"

            cta_info = (
                f"Sale de: {r['cuenta_origen']}" if r["tipo_movimiento"] == "Egreso"
                else f"Entra en: {r['cuenta_destino']}" if r["tipo_movimiento"] == "Ingreso"
                else f"{r['cuenta_origen']} ➡️ {r['cuenta_destino']}"
            )
            usr_info = f" | 👤 {r['usuario_carga']}" if r.get("usuario_carga") else ""

            col_c, col_b = st.columns([4, 1])
            with col_c:
                st.markdown(
                    f'<div class="{clase}">'
                    f'<div style="display:flex; justify-content:space-between;">'
                    f'<div><b>[{r["tipo_movimiento"]}] {r["descripcion"]}</b> <span style="opacity:0.75;">({r["nombre_categoria"] or "Transferencia"} | {r["nombre_centro"] or "-"})</span></div>'
                    f'<div style="font-weight:800; color:#34d399;">${r["monto_ars"]:,.2f}</div>'
                    f'</div>'
                    f'<div style="font-size:0.85rem; opacity:0.85; margin-top:6px;">'
                    f'📅 Comp: {r["fecha_comprobante"]} | Cómputo: {r["mes_computo"]} | 🏦 {cta_info} | Estado: <b>{r["estado_pago"]}</b>{usr_info}'
                    f'</div></div>',
                    unsafe_allow_html=True
                )
            with col_b:
                if r["estado_pago"] == "Pendiente":
                    if st.button("✅ Marcar Pagado", key=f"pagar_{id_m}", use_container_width=True):
                        conexion, tipo_bd = obtener_conexion()
                        cursor = conexion.cursor()
                        ejecutar_sql(
                            cursor,
                            "UPDATE movimientos SET estado_pago = 'Pagado', fecha_pago = ? WHERE id_movimiento = ?",
                            (str(date.today()), id_m),
                            tipo_bd
                        )
                        conexion.commit()
                        conexion.close()
                        st.rerun()

                if es_admin:
                    if st.button("🗑️ Borrar", key=f"borrar_admin_{id_m}", use_container_width=True):
                        conexion, tipo_bd = obtener_conexion()
                        cursor = conexion.cursor()
                        ejecutar_sql(cursor, "UPDATE movimientos SET estado_registro = 'Anulado' WHERE id_movimiento = ?", (id_m,), tipo_bd)
                        conexion.commit()
                        conexion.close()
                        st.rerun()
                else:
                    if st.button("🔒 Solicitar borrar", key=f"sol_borrar_{id_m}", use_container_width=True):
                        st.session_state["mov_a_solicitar_borrado"] = id_m
                        st.rerun()

            if not es_admin and st.session_state.get("mov_a_solicitar_borrado") == id_m:
                with st.container(border=True):
                    st.warning(f"🔒 **Solicitar borrado de:** {r['descripcion']} (${r['monto_ars']:,.2f})")
                    with st.form(f"form_motivo_borrado_{id_m}"):
                        motivo_in = st.text_input(
                            "Motivo por el cual pedís borrar este movimiento *",
                            placeholder="Ej. Carga duplicada, error de importe, comprobante anulado..."
                        )
                        c_env, c_can = st.columns(2)
                        with c_env:
                            btn_conf_sol = st.form_submit_button("Enviar solicitud al administrador", type="primary", use_container_width=True)
                        with c_can:
                            btn_canc_sol = st.form_submit_button("Cancelar", use_container_width=True)

                    if btn_canc_sol:
                        st.session_state["mov_a_solicitar_borrado"] = None
                        st.rerun()

                    if btn_conf_sol:
                        if not motivo_in.strip():
                            st.error("⚠️ Tenés que escribir el motivo por el cual pedís borrar el movimiento.")
                        else:
                            conexion, tipo_bd = obtener_conexion()
                            cursor = conexion.cursor()
                            ahora_str = datetime.utcnow().isoformat()
                            ejecutar_sql(
                                cursor,
                                """
                                UPDATE movimientos
                                SET estado_registro = 'Pendiente_Borrado',
                                    solicitado_borrado_por = ?,
                                    fecha_solicitud_borrado = ?,
                                    motivo_solicitud_borrado = ?
                                WHERE id_movimiento = ?
                                """,
                                (id_usu_activo, ahora_str, motivo_in.strip(), id_m),
                                tipo_bd
                            )
                            conexion.commit()
                            conexion.close()
                            st.session_state["mov_a_solicitar_borrado"] = None
                            st.success("🔔 Notificación interna enviada al administrador correspondiente para habilitar el borrado.")
                            st.rerun()

        out_xlsx = io.BytesIO()
        cols_export = [
            "fecha_comprobante", "mes_computo", "tipo_movimiento", "descripcion",
            "nombre_categoria", "naturaleza_costo", "nombre_centro", "cuenta_origen",
            "cuenta_destino", "nombre_tercero", "tipo_comprobante", "numero_comprobante",
            "moneda", "monto_original", "cotizacion_dolar", "monto_ars", "estado_pago", "usuario_carga"
        ]
        with pd.ExcelWriter(out_xlsx, engine="openpyxl") as writer:
            df_vista[cols_export].to_excel(writer, index=False, sheet_name="Movimientos_GyC")
        out_xlsx.seek(0)
        st.download_button(
            "📥 Exportar movimientos filtrados a Excel (.xlsx)",
            data=out_xlsx,
            file_name=f"GyC_{fila_emp_act['nombre_empresa']}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            use_container_width=True
        )

# ==============================================================================
# VISTA 3: CONFIGURACIÓN DE CAJAS, CENTROS DE COSTO, CATEGORÍAS, TERCEROS Y EQUIPO
# ==============================================================================
elif st.session_state["vista_actual"] == "configuracion":
    st.subheader("⚙️ Estructura de la Empresa")

    if es_admin:
        tab1, tab2, tab3, tab4, tab5 = st.tabs([
            "🏦 Cuentas y Cajas",
            "🏢 Centros de Costo",
            "🏷️ Categorías",
            "🤝 Proveedores y Clientes",
            "👥 Usuarios y Empresas"
        ])
    else:
        st.info(f"Con el rol **{rol_actual}**, podés agregar nuevas cajas, áreas, categorías y proveedores/clientes. La gestión de roles y empresas corresponde a un rol Administrador o CEO.")
        tab1, tab2, tab3, tab4 = st.tabs([
            "🏦 Cuentas y Cajas",
            "🏢 Centros de Costo",
            "🏷️ Categorías",
            "🤝 Proveedores y Clientes"
        ])

    with tab1:
        st.dataframe(df_cuentas[["nombre_cuenta", "tipo_cuenta", "moneda", "saldo_inicial"]], use_container_width=True, hide_index=True)
        with st.form("form_nueva_cuenta", clear_on_submit=True):
            c1, c2, c3, c4 = st.columns(4)
            with c1:
                n_cta = st.text_input("Nombre cuenta / caja")
            with c2:
                t_cta = st.selectbox("Tipo", ["Banco", "Billetera Virtual", "Efectivo", "Tarjeta Corporativa"])
            with c3:
                m_cta = st.selectbox("Moneda", ["ARS", "USD"])
            with c4:
                s_cta = st.number_input("Saldo inicial", value=0.0, format="%.2f")
            if st.form_submit_button("Agregar Cuenta / Caja", type="primary"):
                if n_cta.strip():
                    conexion, tipo_bd = obtener_conexion()
                    cursor = conexion.cursor()
                    ejecutar_sql(
                        cursor,
                        "INSERT INTO cuentas_cajas (id_empresa, nombre_cuenta, tipo_cuenta, moneda, saldo_inicial, activa) VALUES (?, ?, ?, ?, ?, 1)",
                        (id_empresa_activa, n_cta.strip(), t_cta, m_cta, float(s_cta)),
                        tipo_bd
                    )
                    conexion.commit()
                    conexion.close()
                    st.rerun()

    with tab2:
        st.dataframe(df_centros[["nombre_centro"]], use_container_width=True, hide_index=True)
        with st.form("form_nuevo_cc", clear_on_submit=True):
            n_cc = st.text_input("Nuevo Centro de Costo / Área")
            if st.form_submit_button("Agregar Centro de Costo", type="primary"):
                if n_cc.strip():
                    conexion, tipo_bd = obtener_conexion()
                    cursor = conexion.cursor()
                    ejecutar_sql(cursor, "INSERT INTO centros_costo (id_empresa, nombre_centro, activo) VALUES (?, ?, 1)", (id_empresa_activa, n_cc.strip()), tipo_bd)
                    conexion.commit()
                    conexion.close()
                    st.rerun()

    with tab3:
        st.dataframe(df_categorias[["nombre_categoria", "tipo_flujo", "naturaleza_costo"]], use_container_width=True, hide_index=True)
        with st.form("form_nueva_cat", clear_on_submit=True):
            c1, c2, c3 = st.columns(3)
            with c1:
                n_cat = st.text_input("Nombre de categoría")
            with c2:
                f_cat = st.selectbox("Flujo", ["Egreso", "Ingreso", "Ambos"])
            with c3:
                nat_cat = st.selectbox("Naturaleza", ["Variable", "Fijo", "No Aplica"])
            if st.form_submit_button("Agregar Categoría", type="primary"):
                if n_cat.strip():
                    conexion, tipo_bd = obtener_conexion()
                    cursor = conexion.cursor()
                    ejecutar_sql(
                        cursor,
                        "INSERT INTO categorias_gyc (id_empresa, nombre_categoria, tipo_flujo, naturaleza_costo, activa) VALUES (?, ?, ?, ?, 1)",
                        (id_empresa_activa, n_cat.strip(), f_cat, nat_cat),
                        tipo_bd
                    )
                    conexion.commit()
                    conexion.close()
                    st.rerun()

    with tab4:
        st.dataframe(df_terceros[["nombre_tercero", "cuit", "tipo_tercero"]], use_container_width=True, hide_index=True)
        with st.form("form_nuevo_tercero", clear_on_submit=True):
            c1, c2, c3 = st.columns(3)
            with c1:
                n_ter = st.text_input("Nombre / Razón social")
            with c2:
                cuit_ter = st.text_input("CUIT (opcional)")
            with c3:
                tipo_ter = st.selectbox("Tipo", ["Proveedor", "Cliente", "Ambos"])
            if st.form_submit_button("Agregar Proveedor / Cliente", type="primary"):
                if n_ter.strip():
                    conexion, tipo_bd = obtener_conexion()
                    cursor = conexion.cursor()
                    ejecutar_sql(
                        cursor,
                        "INSERT INTO terceros (id_empresa, nombre_tercero, cuit, tipo_tercero, activo) VALUES (?, ?, ?, ?, 1)",
                        (id_empresa_activa, n_ter.strip(), cuit_ter.strip(), tipo_ter),
                        tipo_bd
                    )
                    conexion.commit()
                    conexion.close()
                    st.rerun()

    if es_admin:
        with tab5:
            st.markdown("### 👥 Miembros en esta empresa")
            st.dataframe(
                df_miembros[["nombre_usuario", "nombre", "apellido", "email", "rol", "estado"]],
                use_container_width=True,
                hide_index=True
            )

            st.markdown("#### ➕ Vincular o cambiar rol de usuario en esta empresa")
            with st.form("form_vincular_usuario", clear_on_submit=True):
                u_col1, u_col2 = st.columns([3, 2])
                with u_col1:
                    identificador_usr = st.text_input("Usuario o correo electrónico (ya registrado en GyC)")
                with u_col2:
                    rol_nuevo_miembro = st.selectbox("Rol en la empresa", ROLES_EMPRESA)
                btn_vinc = st.form_submit_button("Guardar miembro / rol", type="primary", use_container_width=True)

            if btn_vinc:
                if not identificador_usr.strip():
                    st.warning("Ingresá un nombre de usuario o correo.")
                else:
                    busq = identificador_usr.strip().lower()
                    match_u = usuarios_df[
                        (usuarios_df["nombre_usuario"].astype(str).str.strip().str.lower() == busq)
                        | (usuarios_df["email"].astype(str).str.strip().str.lower() == busq)
                    ]
                    if match_u.empty:
                        st.error("❌ No existe un usuario registrado con ese dato. Primero debe crear su cuenta en GyC.")
                    else:
                        id_u_target = int(match_u["id_usuario"].values[0])
                        usr_target_nom = match_u["nombre_usuario"].values[0]
                        conexion, tipo_bd = obtener_conexion()
                        cursor = conexion.cursor()
                        ejecutar_sql(
                            cursor,
                            "SELECT id_relacion FROM empresa_usuarios WHERE id_empresa = ? AND id_usuario = ?",
                            (id_empresa_activa, id_u_target),
                            tipo_bd
                        )
                        existe_rel = cursor.fetchone()
                        if existe_rel:
                            ejecutar_sql(
                                cursor,
                                "UPDATE empresa_usuarios SET rol = ?, estado = 'Activo' WHERE id_relacion = ?",
                                (rol_nuevo_miembro, int(existe_rel[0])),
                                tipo_bd
                            )
                        else:
                            ejecutar_sql(
                                cursor,
                                "INSERT INTO empresa_usuarios (id_empresa, id_usuario, rol, estado) VALUES (?, ?, ?, 'Activo')",
                                (id_empresa_activa, id_u_target, rol_nuevo_miembro),
                                tipo_bd
                            )
                        conexion.commit()
                        conexion.close()
                        st.success(f"¡Usuario '{usr_target_nom}' configurado como '{rol_nuevo_miembro}' en {fila_emp_act['nombre_empresa']}!")
                        st.rerun()

            st.divider()
            st.markdown("#### 🏢 Habilitar otra empresa cliente adicional")
            with st.form("form_nueva_empresa_extra", clear_on_submit=True):
                e1, e2 = st.columns(2)
                with e1:
                    n_emp2 = st.text_input("Nombre de la empresa")
                    r_emp2 = st.text_input("Rubro")
                with e2:
                    c_emp2 = st.text_input("CUIT")
                    m_emp2 = st.selectbox("Moneda base", ["ARS", "USD"], key="moneda_emp_extra")
                if st.form_submit_button("Crear y habilitar empresa", use_container_width=True):
                    if n_emp2.strip():
                        nueva_id = crear_empresa_con_plantilla(id_usu_activo, n_emp2, c_emp2, r_emp2, m_emp2)
                        st.session_state["id_empresa_activa"] = nueva_id
                        st.success(f"¡Empresa '{n_emp2.strip()}' habilitada!")
                        st.rerun()
"""Servidor MCP de BASE DE DATOS para CaféDMC (SQLite).

Capas de seguridad:
  1. Conexión en SOLO LECTURA (mode=ro): SQLite rechaza cualquier escritura.
  2. Autorizador de SQLite: solo permite leer (bloquea DROP, DELETE, ATTACH, PRAGMA...).
  3. Una sola sentencia SELECT/WITH y máximo 50 filas.
  4. Las escrituras pasan por la API (reglas de negocio en un solo lugar).
  5. Auditoría: cada llamada queda en logs/auditoria.jsonl.
"""
import json
import logging
import os
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path

import httpx
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

RAIZ = Path(__file__).resolve().parent.parent
DB = Path(os.environ.get("CAFE_DB", RAIZ / "data" / "cafe.db"))
API = os.environ.get("CAFE_API", "http://127.0.0.1:8000")
AUDITORIA = RAIZ / "logs" / "auditoria.jsonl"
MAX_FILAS = 50
MAX_SEGUNDOS_CONSULTA = 2

logging.basicConfig(level=logging.INFO)  # stderr; nunca print()
mcp = MCPServer("cafe-db", instructions="Consulta la base de CaféDMC en solo lectura.")

PERMITIDO = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}


def _autorizador(accion, *_):
    return sqlite3.SQLITE_OK if accion in PERMITIDO else sqlite3.SQLITE_DENY


def _auditar(herramienta: str, entrada: dict, resultado: str) -> None:
    AUDITORIA.parent.mkdir(exist_ok=True)
    with AUDITORIA.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"fecha": datetime.now().isoformat(timespec="seconds"),
                            "herramienta": herramienta, "entrada": entrada,
                            "resultado": resultado}, ensure_ascii=False) + "\n")


def _conectar() -> sqlite3.Connection:
    if not DB.exists():
        raise ToolError(f"No existe {DB}. Ejecuta: poetry run python scripts/crear_db.py")
    con = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    con.set_authorizer(_autorizador)
    return con


@mcp.resource("esquema://cafe", mime_type="text/plain")
def esquema() -> str:
    """Esquema SQL completo de la base CaféDMC."""
    return (RAIZ / "db" / "schema.sql").read_text(encoding="utf-8")


@mcp.tool()
def listar_tablas() -> list[str]:
    """Lista las tablas de la base de datos."""
    with _conectar() as con:
        filas = con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    _auditar("listar_tablas", {}, "ok")
    return [f["name"] for f in filas]


@mcp.tool()
def describir_tabla(tabla: str) -> list[dict]:
    """Devuelve las columnas (nombre, tipo, si es obligatoria) de una tabla."""
    if tabla not in listar_tablas():
        raise ToolError(f"La tabla '{tabla}' no existe")
    con = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True)
    columnas = con.execute(f"PRAGMA table_info({tabla})").fetchall()  # nombre ya validado
    con.close()
    _auditar("describir_tabla", {"tabla": tabla}, "ok")
    return [{"columna": c[1], "tipo": c[2], "obligatoria": bool(c[3])} for c in columnas]


@mcp.tool()
def consulta_sql(sql: str) -> list[dict]:
    """Ejecuta un SELECT y devuelve hasta 50 filas con correos enmascarados."""
    limpio = sql.strip().rstrip(";")
    if ";" in limpio:
        _auditar("consulta_sql", {"sql": sql}, "bloqueado: varias sentencias")
        raise ToolError("Solo se permite una sentencia por consulta")
    if not limpio.lower().startswith(("select", "with")):
        _auditar("consulta_sql", {"sql": sql}, "bloqueado: no es SELECT")
        raise ToolError("Solo se permiten consultas SELECT")
    try:
        with _conectar() as con:
            limite = time.monotonic() + MAX_SEGUNDOS_CONSULTA
            con.set_progress_handler(lambda: time.monotonic() >= limite, 1000)
            filas = con.execute(limpio).fetchmany(MAX_FILAS)
    except sqlite3.DatabaseError as e:
        _auditar("consulta_sql", {"sql": sql}, f"error: {e}")
        raise ToolError(f"La base rechazó la consulta: {e}") from e
    _auditar("consulta_sql", {"sql": sql}, f"ok: {len(filas)} filas")
    return [
        {clave: re.sub(r"^([^@])[^@]*(@.+)$", r"\1***\2", valor)
         if isinstance(valor, str) else valor for clave, valor in dict(fila).items()}
        for fila in filas
    ]


@mcp.tool()
def ventas_por_producto() -> list[dict]:
    """Resume hasta 50 productos por unidades vendidas, sin pedidos anulados.

    Incluye pedidos pendientes, pagados y entregados; los ingresos usan el precio
    registrado en cada detalle del pedido. (usar para preguntas de ventas)
    """
    with _conectar() as con:
        filas = con.execute(
            """SELECT p.nombre AS nombre, SUM(d.cantidad) AS unidades,
                      SUM(d.cantidad * d.precio_unitario) AS ingresos
               FROM detalle_pedido AS d
               JOIN productos AS p ON p.id = d.producto_id
               JOIN pedidos AS pe ON pe.id = d.pedido_id
               WHERE pe.estado != ?
               GROUP BY p.id, p.nombre
               ORDER BY unidades DESC, p.nombre ASC
               LIMIT ?""",
            ("anulado", MAX_FILAS),
        ).fetchall()
    _auditar("ventas_por_producto", {}, f"ok: {len(filas)} filas")
    return [dict(fila) for fila in filas]


@mcp.tool()
def crear_pedido(cliente_id: int, producto_id: int, cantidad: int) -> dict:
    """Crea un pedido de un producto llamando a la API (valida stock y calcula el total)."""
    datos = {"cliente_id": cliente_id, "items": [{"producto_id": producto_id, "cantidad": cantidad}]}
    try:
        r = httpx.post(f"{API}/pedidos", json=datos, timeout=10)
    except httpx.HTTPError as e:
        _auditar("crear_pedido", datos, "error: API no disponible")
        raise ToolError(f"La API no responde en {API}. ¿Está corriendo uvicorn?") from e
    _auditar("crear_pedido", datos, f"HTTP {r.status_code}")
    if r.status_code != 201:
        raise ToolError(f"La API rechazó el pedido ({r.status_code}): {r.json().get('detail')}")
    return r.json()


@mcp.tool()
def anular_pedido(pedido_id: int, motivo: str) -> dict:
    """Anula un pedido mediante la API y registra el motivo en auditoría. (el motivo debe ser dado por el usuario)"""
    entrada = {"pedido_id": pedido_id, "motivo": motivo}
    if len(motivo.strip()) < 10:
        _auditar("anular_pedido", entrada, "bloqueado: motivo demasiado corto")
        raise ToolError("El motivo debe tener al menos 10 caracteres")
    try:
        r = httpx.patch(f"{API}/pedidos/{pedido_id}/estado",
                        json={"estado": "anulado"}, timeout=10)
    except httpx.HTTPError as e:
        _auditar("anular_pedido", entrada, "error: API no disponible")
        raise ToolError(f"La API no responde en {API}. ¿Está corriendo uvicorn?") from e
    _auditar("anular_pedido", entrada, f"HTTP {r.status_code}")
    if r.status_code != 200:
        raise ToolError(f"La API rechazó la anulación ({r.status_code}): {r.json().get('detail')}")
    return r.json()


@mcp.prompt()
def analizar_ventas(enfoque: str = "productos más vendidos") -> str:
    """Plantilla para que el agente analice las ventas con las herramientas de este servidor."""
    return (
        f"Analiza las ventas de CaféDMC con enfoque en: {enfoque}.\n"
        "1. Lee el recurso esquema://cafe para entender las tablas.\n"
        "2. Usa consulta_sql con consultas SELECT (sin modificar datos).\n"
        "3. Responde con una tabla breve y 3 conclusiones para el negocio."
    )


if __name__ == "__main__":
    mcp.run()

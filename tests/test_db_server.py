"""Pruebas de las consultas del servidor MCP de base de datos."""

import json
import sqlite3

import httpx
import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from mcp_servers import db_server


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def base_mcp(tmp_path, monkeypatch):
    db = tmp_path / "cafe.db"
    with sqlite3.connect(db) as con:
        con.execute("CREATE TABLE productos (id INTEGER PRIMARY KEY, nombre TEXT)")
        con.execute("INSERT INTO productos VALUES (?, ?)", (1, "Café"))
    monkeypatch.setattr(db_server, "DB", db)
    monkeypatch.setattr(db_server, "AUDITORIA", tmp_path / "auditoria.jsonl")
    return db


@pytest.mark.anyio
async def test_mcp_lista_tablas_y_ejecuta_consulta(base_mcp):
    async with Client(db_server.mcp) as cliente:
        tablas = await cliente.call_tool("listar_tablas", {})
        consulta = await cliente.call_tool("consulta_sql", {"sql": "SELECT * FROM productos"})

    assert not tablas.is_error
    assert [bloque.text for bloque in tablas.content] == ["productos"]
    assert not consulta.is_error
    assert [json.loads(bloque.text) for bloque in consulta.content] == [
        {"id": 1, "nombre": "Café"},
    ]


@pytest.mark.anyio
@pytest.mark.parametrize("sql", [
    "DELETE FROM productos",
    "SELECT * FROM productos; DROP TABLE productos",
    "WITH elegidos AS (SELECT id FROM productos) DELETE FROM productos",
])
async def test_mcp_bloquea_ataques_sql(base_mcp, sql):
    async with Client(db_server.mcp) as cliente:
        resultado = await cliente.call_tool("consulta_sql", {"sql": sql})

    assert resultado.is_error
    with sqlite3.connect(base_mcp) as con:
        assert con.execute("SELECT nombre FROM productos").fetchall() == [("Café",)]


@pytest.mark.anyio
async def test_mcp_interrumpe_consulta_demasiado_larga(base_mcp):
    with sqlite3.connect(base_mcp) as con:
        con.executemany("INSERT INTO productos (nombre) VALUES (?)", [("Té",)] * 7)
    sql = "SELECT count(*) FROM " + ", ".join(f"productos {alias}" for alias in "abcdefghij")

    async with Client(db_server.mcp) as cliente:
        resultado = await cliente.call_tool("consulta_sql", {"sql": sql})

    assert resultado.is_error
    assert "interrupted" in resultado.content[0].text.lower()
    registro = json.loads(db_server.AUDITORIA.read_text())
    assert "interrupted" in registro["resultado"].lower()


def test_anular_pedido_llama_api_y_audita_motivo(tmp_path, monkeypatch):
    monkeypatch.setattr(db_server, "AUDITORIA", tmp_path / "auditoria.jsonl")
    def patch(url, *, json, timeout):
        assert url == f"{db_server.API}/pedidos/7/estado"
        assert json == {"estado": "anulado"}
        assert timeout == 10
        return httpx.Response(200, json={"id": 7, "estado": "anulado"})

    monkeypatch.setattr(db_server.httpx, "patch", patch)
    assert db_server.anular_pedido(7, "Pedido duplicado") == {"id": 7, "estado": "anulado"}
    registro = json.loads(db_server.AUDITORIA.read_text())
    assert registro["entrada"] == {"pedido_id": 7, "motivo": "Pedido duplicado"}
    assert registro["resultado"] == "HTTP 200"


def test_anular_pedido_rechaza_motivo_corto_sin_llamar_api(tmp_path, monkeypatch):
    monkeypatch.setattr(db_server, "AUDITORIA", tmp_path / "auditoria.jsonl")
    def patch(*args, **kwargs):
        pytest.fail("No debe llamar a la API")

    monkeypatch.setattr(db_server.httpx, "patch", patch)
    with pytest.raises(ToolError, match="10 caracteres"):
        db_server.anular_pedido(7, "  corto  ")
    assert json.loads(db_server.AUDITORIA.read_text())["entrada"]["motivo"] == "  corto  "


def test_anular_pedido_devuelve_detalle_de_conflicto(tmp_path, monkeypatch):
    monkeypatch.setattr(db_server, "AUDITORIA", tmp_path / "auditoria.jsonl")
    monkeypatch.setattr(db_server.httpx, "patch", lambda *a, **kw: httpx.Response(
        409, json={"detail": "No se puede anular"}))
    with pytest.raises(ToolError, match="No se puede anular"):
        db_server.anular_pedido(7, "Pedido duplicado")
    assert json.loads(db_server.AUDITORIA.read_text())["resultado"] == "HTTP 409"


def test_anular_pedido_audita_error_de_conexion(tmp_path, monkeypatch):
    monkeypatch.setattr(db_server, "AUDITORIA", tmp_path / "auditoria.jsonl")
    def patch(*args, **kwargs):
        raise httpx.ConnectError("sin conexión")

    monkeypatch.setattr(db_server.httpx, "patch", patch)
    with pytest.raises(ToolError, match="no responde"):
        db_server.anular_pedido(7, "Pedido duplicado")
    assert json.loads(db_server.AUDITORIA.read_text())["entrada"]["motivo"] == "Pedido duplicado"


def test_consulta_sql_enmascara_correos_en_cualquier_columna(tmp_path, monkeypatch):
    db = tmp_path / "cafe.db"
    with sqlite3.connect(db) as con:
        con.execute("CREATE TABLE datos (contacto TEXT, otro TEXT, cantidad INTEGER, vacio TEXT)")
        con.execute("INSERT INTO datos VALUES (?, ?, ?, ?)",
                    ("ana@ejemplo.com", "sin correo", 12, None))
    monkeypatch.setattr(db_server, "DB", db)
    monkeypatch.setattr(db_server, "AUDITORIA", tmp_path / "auditoria.jsonl")

    assert db_server.consulta_sql("SELECT contacto AS alias, otro, cantidad, vacio FROM datos") == [
        {"alias": "a***@ejemplo.com", "otro": "sin correo", "cantidad": 12, "vacio": None},
    ]


def test_ventas_por_producto_agrupa_y_excluye_anulados(tmp_path, monkeypatch):
    db = tmp_path / "cafe.db"
    with sqlite3.connect(db) as con:
        con.executescript("""
            CREATE TABLE productos (id INTEGER PRIMARY KEY, nombre TEXT);
            CREATE TABLE pedidos (id INTEGER PRIMARY KEY, estado TEXT);
            CREATE TABLE detalle_pedido (pedido_id INTEGER, producto_id INTEGER,
                                        cantidad INTEGER, precio_unitario REAL);
            INSERT INTO productos VALUES (1, 'Café'), (2, 'Té'), (3, 'Sin ventas');
            INSERT INTO pedidos VALUES (1, 'pagado'), (2, 'pendiente'), (3, 'anulado');
            INSERT INTO detalle_pedido VALUES (1, 1, 2, 4), (2, 1, 1, 5),
                                              (1, 2, 2, 3), (3, 2, 10, 3);
        """)
    monkeypatch.setattr(db_server, "DB", db)
    monkeypatch.setattr(db_server, "AUDITORIA", tmp_path / "auditoria.jsonl")

    assert db_server.ventas_por_producto() == [
        {"nombre": "Café", "unidades": 3, "ingresos": 13.0},
        {"nombre": "Té", "unidades": 2, "ingresos": 6.0},
    ]
    assert '"herramienta": "ventas_por_producto"' in db_server.AUDITORIA.read_text()

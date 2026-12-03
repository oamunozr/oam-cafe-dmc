"""Servidor MCP de CONTEXTO: búsqueda semántica en el código y la documentación."""
import logging
import sys
from pathlib import Path

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # para importar rag/
from rag.buscar import buscar

logging.basicConfig(level=logging.INFO)
mcp = MCPServer("cafe-contexto",
                instructions="Busca código y documentación relevantes antes de modificar el proyecto.")


@mcp.tool()
def buscar_codigo(consulta: str, cantidad: int = 4) -> list[dict]:
    """Busca por significado en el código y docs del proyecto. Devuelve ruta, líneas y fragmento."""
    try:
        return buscar(consulta, n=max(1, min(cantidad, 8)))
    except RuntimeError as e:
        raise ToolError(str(e)) from e


if __name__ == "__main__":
    mcp.run()
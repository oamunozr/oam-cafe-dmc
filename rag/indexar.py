"""Indexa el código y la documentación del proyecto en Chroma (RAG para código).

Estrategia de fragmentación (chunking):
  - .py  → un fragmento por función o clase de primer nivel (usando ast).
  - .md  → un fragmento por sección (cada encabezado #, ##, ###).
Cada fragmento guarda metadatos: ruta, tipo, nombre y líneas, para citar la fuente.

Uso:  poetry run python rag/indexar.py
"""
import argparse
import ast
import re
import sys
from pathlib import Path

import chromadb
from chromadb.utils.embedding_functions import OllamaEmbeddingFunction

RAIZ = Path(__file__).resolve().parent.parent
IGNORAR = {".venv", ".git", "data", ".chroma", "logs", "__pycache__", ".pytest_cache", ".ruff_cache"}
# COLECCION = "codigo"

EF = OllamaEmbeddingFunction(url="http://localhost:11434", model_name="nomic-embed-text")
COLECCION = "codigo_ollama"   # antes: "codigo"

def fragmentos_python(ruta: Path) -> list[dict]:
    texto = ruta.read_text(encoding="utf-8")
    lineas = texto.splitlines()
    try:
        arbol = ast.parse(texto)
    except SyntaxError:
        return []
    salida = []
    for nodo in arbol.body:
        if isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            inicio = (nodo.decorator_list[0].lineno if nodo.decorator_list else nodo.lineno)
            codigo = "\n".join(lineas[inicio - 1 : nodo.end_lineno])
            salida.append({"texto": codigo, "nombre": nodo.name, "tipo": "python",
                           "inicio": inicio, "fin": nodo.end_lineno})
    if not salida and texto.strip():  # archivo sin funciones: se indexa completo
        salida.append({"texto": texto, "nombre": ruta.stem, "tipo": "python",
                       "inicio": 1, "fin": len(lineas)})
    return salida


def fragmentos_markdown(ruta: Path) -> list[dict]:
    lineas = ruta.read_text(encoding="utf-8").splitlines()
    cortes = [i for i, l in enumerate(lineas) if re.match(r"^#{1,3} ", l)] or [0]
    if cortes[0] != 0:
        cortes.insert(0, 0)
    salida = []
    for a, b in zip(cortes, cortes[1:] + [len(lineas)]):
        bloque = "\n".join(lineas[a:b]).strip()
        if bloque:
            titulo = lineas[a].lstrip("# ").strip() or ruta.stem
            salida.append({"texto": bloque, "nombre": titulo, "tipo": "markdown",
                           "inicio": a + 1, "fin": b})
    return salida

def fragmentos_sql(ruta: Path) -> list[dict]:
    texto = ruta.read_text(encoding="utf-8")
    salida = []
    for m in re.finditer(r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\);", texto, re.DOTALL):
        inicio = texto[: m.start()].count("\n") + 1
        salida.append({"texto": m.group(0), "nombre": m.group(1), "tipo": "sql",
                       "inicio": inicio, "fin": inicio + m.group(0).count("\n")})
    return salida


def recorrer() -> list[dict]:
    todos = []
    for ruta in sorted(RAIZ.rglob("*")):
        if IGNORAR & set(ruta.relative_to(RAIZ).parts) or not ruta.is_file():
            continue
        if ruta.suffix == ".py":
            partes = fragmentos_python(ruta)
        elif ruta.suffix == ".md":
            partes = fragmentos_markdown(ruta)
        elif ruta.suffix == ".sql": 
            partes = fragmentos_sql(ruta)
        else:
            continue
        for p in partes:
            p["ruta"] = ruta.relative_to(RAIZ).as_posix()
        todos.extend(partes)
    return todos


def fragmentar_archivo(ruta: Path) -> list[dict]:
    """Fragmenta un archivo individual y completa sus metadatos de ruta."""
    if ruta.suffix == ".py":
        partes = fragmentos_python(ruta)
    elif ruta.suffix == ".md":
        partes = fragmentos_markdown(ruta)
    else:
        return []
    for parte in partes:
        parte["ruta"] = ruta.relative_to(RAIZ).as_posix()
    return partes


def indexar() -> int:
    fragmentos = recorrer()
    assert fragmentos, "No se encontraron archivos .py ni .md para indexar"
    cliente = chromadb.PersistentClient(path=str(RAIZ / ".chroma"))
    # Reindexado completo: borra y vuelve a crear (simple y sin fragmentos huérfanos)
    if COLECCION in [c.name for c in cliente.list_collections()]:
        cliente.delete_collection(COLECCION)
    #col = cliente.create_collection(COLECCION, metadata={"hnsw:space": "cosine"})
    col = cliente.create_collection(COLECCION, embedding_function=EF, metadata={"hnsw:space": "cosine"})
    col.add(
        ids=[f"{f['ruta']}:{f['inicio']}" for f in fragmentos],
        documents=[f"# {f['ruta']} · {f['nombre']}\n{f['texto']}" for f in fragmentos],
        metadatas=[{k: f[k] for k in ("ruta", "nombre", "tipo", "inicio", "fin")} for f in fragmentos],
    )
    return len(fragmentos)


def indexar_incremental(rutas: list[str]) -> int:
    """Reemplaza en Chroma solo los fragmentos de las rutas indicadas."""
    cliente = chromadb.PersistentClient(path=str(RAIZ / ".chroma"))
    if COLECCION not in [coleccion.name for coleccion in cliente.list_collections()]:
        return indexar()

    col = cliente.get_collection(COLECCION, embedding_function=EF)
    fragmentos = []
    procesadas = set()
    for ruta_relativa in rutas:
        ruta = (RAIZ / ruta_relativa).resolve()
        if not ruta.is_relative_to(RAIZ) or ruta.suffix not in {".py", ".md"}:
            continue
        ruta_relativa = ruta.relative_to(RAIZ).as_posix()
        if ruta_relativa in procesadas or IGNORAR & set(Path(ruta_relativa).parts):
            continue
        procesadas.add(ruta_relativa)
        col.delete(where={"ruta": ruta_relativa})
        if ruta.is_file():
            fragmentos.extend(fragmentar_archivo(ruta))

    if fragmentos:
        col.add(
            ids=[f"{f['ruta']}:{f['inicio']}" for f in fragmentos],
            documents=[f"# {f['ruta']} · {f['nombre']}\n{f['texto']}" for f in fragmentos],
            metadatas=[{k: f[k] for k in ("ruta", "nombre", "tipo", "inicio", "fin")} for f in fragmentos],
        )
    return len(fragmentos)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Indexa el código y la documentación del proyecto.")
    parser.add_argument("--incremental", action="store_true", help="actualiza solo las rutas indicadas")
    parser.add_argument("rutas", nargs="*", help="rutas relativas que se actualizarán")
    args = parser.parse_args()
    if args.incremental:
        if not args.rutas:
            parser.error("--incremental requiere al menos una ruta")
        cantidad = indexar_incremental(args.rutas)
        accion = "actualizados"
    else:
        cantidad = indexar()
        accion = "indexados"
    print(f"✅ {cantidad} fragmentos {accion} en .chroma/ (colección '{COLECCION}')", file=sys.stderr)

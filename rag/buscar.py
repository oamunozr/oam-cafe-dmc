"""Búsqueda semántica en el índice del proyecto.

Uso:  poetry run python rag/buscar.py "dónde se valida el stock"
"""
import re
import sys
from pathlib import Path
from typing import Literal

import chromadb
from chromadb.utils.embedding_functions import OllamaEmbeddingFunction

EF = OllamaEmbeddingFunction(url="http://localhost:11434", model_name="nomic-embed-text")

RAIZ = Path(__file__).resolve().parent.parent


def buscar(
    consulta: str, n: int = 3, tipo: Literal["python", "markdown"] | None = None
) -> list[dict]:
    """Busca fragmentos, opcionalmente limitados a código o documentación."""
    cliente = chromadb.PersistentClient(path=str(RAIZ / ".chroma"))
    try:
        col = cliente.get_collection("codigo_ollama", embedding_function=EF)
    except Exception as e:  # la colección no existe todavía
        raise RuntimeError("No hay índice. Ejecuta: poetry run python rag/indexar.py") from e
    argumentos = {"query_texts": [consulta], "n_results": n}
    if tipo is not None:
        argumentos["where"] = {"tipo": tipo}
    r = col.query(**argumentos)
    return [
        {**meta, "distancia": round(dist, 3), "fragmento": doc}
        for meta, dist, doc in zip(r["metadatas"][0], r["distances"][0], r["documents"][0])
    ]


def buscar_hibrido(consulta: str, n: int = 5) -> list[str]:
    col = chromadb.PersistentClient(path=str(RAIZ / ".chroma")).get_collection("codigo")
    sem = col.query(query_texts=[consulta], n_results=n)["ids"][0]
    exactos = set()
    for palabra in {p for p in re.findall(r"\w+", consulta.lower()) if len(p) >= 4}:
        exactos |= set(col.get(where_document={"$contains": palabra})["ids"])
    ambos = [i for i in sem if i in exactos]
    return ambos + [i for i in sem if i not in exactos] + sorted(exactos - set(sem))[:n]


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit('Uso: poetry run python rag/buscar.py "tu pregunta"')
    for h in buscar(" ".join(sys.argv[1:])):
        print(f"{h['distancia']:.3f}  {h['ruta']}:{h['inicio']}-{h['fin']}  ({h['nombre']})")

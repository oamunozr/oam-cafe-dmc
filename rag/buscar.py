"""Búsqueda semántica en el índice del proyecto.

Uso:  poetry run python rag/buscar.py "dónde se valida el stock"
"""
import sys
from pathlib import Path

import chromadb

RAIZ = Path(__file__).resolve().parent.parent


def buscar(consulta: str, n: int = 3) -> list[dict]:
    cliente = chromadb.PersistentClient(path=str(RAIZ / ".chroma"))
    try:
        col = cliente.get_collection("codigo")
    except Exception as e:  # la colección no existe todavía
        raise RuntimeError("No hay índice. Ejecuta: poetry run python rag/indexar.py") from e
    r = col.query(query_texts=[consulta], n_results=n)
    return [
        {**meta, "distancia": round(dist, 3), "fragmento": doc}
        for meta, dist, doc in zip(r["metadatas"][0], r["distances"][0], r["documents"][0])
    ]


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit('Uso: poetry run python rag/buscar.py "tu pregunta"')
    for h in buscar(" ".join(sys.argv[1:])):
        print(f"{h['distancia']:.3f}  {h['ruta']}:{h['inicio']}-{h['fin']}  ({h['nombre']})")
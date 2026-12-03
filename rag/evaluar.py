"""Evalúa la recuperación de archivos del buscador semántico del proyecto."""

import argparse
from collections.abc import Callable, Iterable

CASOS = [
    ("¿Cómo se crean y consultan los pedidos?", "es", "app/pedidos.py"),
    ("¿Dónde se define la conexión y el acceso a la base de datos?", "es", "app/db.py"),
    ("¿Cómo se configura la API de FastAPI?", "es", "app/main.py"),
    ("How are customers created and retrieved?", "en", "app/clientes.py"),
    ("Where is the database schema defined?", "en", "db/schema.sql"),
    ("How does the Streamlit interface work?", "en", "ui/streamlit_app.py"),
]
K = 3


def posicion(rutas: Iterable[str], esperado: str) -> int | None:
    """Devuelve la posición (basada en 1) de la ruta esperada, si aparece."""
    for indice, ruta in enumerate(rutas, start=1):
        if ruta == esperado:
            return indice
    return None


def metricas(posiciones: list[int | None], k: int = K) -> dict:
    """Calcula aciertos y rango recíproco medio para una lista de posiciones."""
    if not posiciones:
        raise ValueError("No se pueden calcular métricas: la lista de posiciones está vacía.")
    return {
        "casos": len(posiciones),
        "acierto@1": sum(p == 1 for p in posiciones) / len(posiciones),
        f"acierto@{k}": sum(p is not None and p <= k for p in posiciones) / len(posiciones),
        "mrr": sum(1 / p if p is not None else 0 for p in posiciones) / len(posiciones),
    }


def evaluar(casos=CASOS, k: int = K, buscador: Callable | None = None) -> dict:
    """Ejecuta casos contra un buscador y resume métricas globales y por idioma."""
    if buscador is None:
        if __package__:
            from rag.buscar import buscar
        else:
            from buscar import buscar

        buscador = buscar

    filas = []
    for pregunta, idioma, esperado in casos:
        resultados = buscador(pregunta, n=k)
        rutas = list(dict.fromkeys(resultado["ruta"] for resultado in resultados))
        filas.append({
            "pregunta": pregunta,
            "idioma": idioma,
            "esperado": esperado,
            "top": rutas[:k],
            "posicion": posicion(rutas, esperado),
        })

    resumen = {"total": metricas([fila["posicion"] for fila in filas], k)}
    idiomas = dict.fromkeys(fila["idioma"] for fila in filas)
    for idioma in idiomas:
        resumen[idioma] = metricas(
            [fila["posicion"] for fila in filas if fila["idioma"] == idioma], k
        )
    return {"filas": filas, "resumen": resumen}


def main() -> None:
    parser = argparse.ArgumentParser(description="Evalúa el buscador RAG del proyecto.")
    parser.add_argument("--minimo", type=float, default=None,
                        help="mínimo requerido para acierto@3 total (por ejemplo, 0.5)")
    argumentos = parser.parse_args()

    resultado = evaluar()
    print(f"{'Pos.':<5} {'Idioma':<7} {'Esperado':<28} Pregunta")
    print("-" * 100)
    for fila in resultado["filas"]:
        pos = str(fila["posicion"]) if fila["posicion"] is not None else "—"
        print(f"{pos:<5} {fila['idioma']:<7} {fila['esperado']:<28} {fila['pregunta']}")

    print("\nResumen")
    for grupo, metricas_grupo in resultado["resumen"].items():
        acierto_k = metricas_grupo[f"acierto@{K}"]
        print(
            f"{grupo}: {metricas_grupo['casos']} casos | "
            f"acierto@1 {metricas_grupo['acierto@1']:.1%} | "
            f"acierto@{K} {acierto_k:.1%} | mrr {metricas_grupo['mrr']:.1%}"
        )
    if argumentos.minimo is not None and resultado["resumen"]["total"][f"acierto@{K}"] < argumentos.minimo:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

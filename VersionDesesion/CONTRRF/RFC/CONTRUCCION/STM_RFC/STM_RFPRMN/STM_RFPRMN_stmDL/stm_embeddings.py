"""Codificador semántico local para LucIA mediante embeddings de Ollama.

Genera embeddings a partir del expediente (código + descripción funcional)
cuando Ollama está disponible y comprime el vector a unas pocas dimensiones
para alimentar la red de LucIA. Si no hay un modelo utilizable, se mantiene la
compatibilidad con la huella de hash usada por el resto del sistema.

Selección del modelo:
1. RFPRMN_EMBEDDING_MODEL (prioridad máxima).
2. ``embedding_model`` en STM_RFPRMN/.config/opciones.json.
3. El modelo conocido más ligero que esté instalado en Ollama.

Compatibilidad API:
- POST /api/embed (API actual de Ollama).
- POST /api/embeddings (endpoint heredado).

El módulo no descarga modelos ni inicia Ollama. La detección y los errores son
locales, acotados por timeout y recuperables mediante una sonda con TTL.
"""
from __future__ import annotations

from collections import OrderedDict
import hashlib
import json
import math
import os
import threading
import time
import urllib.error
import urllib.request
from typing import Optional

from .stm_analisis import _cargar_configuracion_ia_local
from .stm_rutas import leer_opciones


#: Modelos de embeddings conocidos, ordenados por tamaño aproximado (GB).
MODELOS_EMBEDDING: dict[str, float] = {
    "all-minilm": 0.05,
    "nomic-embed-text": 0.27,
    "snowflake-arctic-embed": 0.67,
    "mxbai-embed-large": 0.67,
    "bge-m3": 1.2,
}

#: Dimensiones de salida para la red de LucIA.
DIMENSIONES = 8

#: Límite defensivo del texto enviado a Ollama.
MAX_CARACTERES = 8000

#: Límites y tiempos de espera de red/caché.
MAX_RESPUESTA_BYTES = 8 * 1024 * 1024
MAX_ENTRADAS_CACHE = 64
TIMEOUT_MODELOS = 5
TIMEOUT_SONDA = 10
TIMEOUT_EMBEDDING = 30
TTL_SONDA_OK = 300.0
TTL_SONDA_ERROR = 30.0

#: Caché LRU: (modelo, endpoint, SHA-256 del texto recortado) -> vector.
_CACHE_TEXTO: OrderedDict[tuple[str, str, str], tuple[float, ...]] = OrderedDict()

#: Protege la sonda y la caché frente a llamadas concurrentes.
_BLOQUEO = threading.RLock()

#: Estado de la sonda. Se conserva la forma del diccionario público anterior.
_SONDA: dict[str, object] = {
    "hecha": False,
    "ok": False,
    "modelo": "",
    "dim": 0,
    "motivo": "",
}
_SONDA_TS = 0.0


def _afirmativo(valor: object) -> bool:
    """Interpreta valores booleanos procedentes de configuración."""
    if isinstance(valor, str):
        return valor.strip().lower() in {"1", "si", "sí", "s", "y", "yes", "true"}
    return bool(valor)


def _endpoint_ollama() -> str:
    """Devuelve la URL base configurada para Ollama, sin barras finales."""
    endpoint, _ = _cargar_configuracion_ia_local()
    if not isinstance(endpoint, str) or not endpoint.strip():
        raise ValueError("la URL de Ollama está vacía o no es válida")
    return endpoint.strip().rstrip("/")


def _leer_json(respuesta: object, limite: int = MAX_RESPUESTA_BYTES) -> object:
    """Lee una respuesta JSON con un límite para evitar consumir memoria sin control."""
    contenido = respuesta.read(limite + 1)  # type: ignore[attr-defined]
    if len(contenido) > limite:
        raise ValueError("la respuesta de Ollama supera el tamaño permitido")
    try:
        return json.loads(contenido.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("Ollama devolvió una respuesta JSON inválida") from error


def modelo_configurado() -> str:
    """Modelo solicitado por entorno o configuración; cadena vacía si no existe."""
    desde_entorno = os.environ.get("RFPRMN_EMBEDDING_MODEL", "").strip()
    if desde_entorno:
        return desde_entorno

    try:
        opciones = leer_opciones()
    except Exception:  # noqa: BLE001 - una configuración ilegible no debe romper el fallback
        return ""

    if not isinstance(opciones, dict):
        return ""
    valor = opciones.get("embedding_model")
    return valor.strip() if isinstance(valor, str) else ""


def _nombres_modelos_instalados(endpoint: str) -> list[str]:
    """Consulta Ollama y devuelve los nombres exactos de los modelos instalados."""
    peticion = urllib.request.Request(
        f"{endpoint}/api/tags",
        headers={"Accept": "application/json"},
        method="GET",
    )
    with urllib.request.urlopen(peticion, timeout=TIMEOUT_MODELOS) as respuesta:
        datos = _leer_json(respuesta)

    if not isinstance(datos, dict) or not isinstance(datos.get("models"), list):
        raise ValueError("Ollama devolvió una lista de modelos con formato inválido")

    nombres: set[str] = set()
    for modelo in datos["models"]:
        if not isinstance(modelo, dict):
            continue
        for clave in ("name", "model"):
            nombre = modelo.get(clave)
            if isinstance(nombre, str) and nombre.strip():
                nombres.add(nombre.strip())

    return sorted(nombres, key=str.lower)


def _nombre_base_modelo(nombre: str) -> str:
    """Elimina el tag de un nombre de modelo sin eliminar su namespace."""
    return nombre.strip().split(":", 1)[0].lower()


def _esta_instalado(modelo: str, instalados: set[str]) -> bool:
    """Comprueba el modelo respetando tags explícitos distintos de ``latest``."""
    solicitado = modelo.strip().lower()
    nombres = {nombre.lower() for nombre in instalados}
    if solicitado in nombres:
        return True

    base, separador, tag = solicitado.partition(":")
    if not separador or tag == "latest":
        return base in nombres or any(_nombre_base_modelo(nombre) == base for nombre in nombres)
    return False


def _seleccionar_modelo_ligero(nombres: list[str]) -> str:
    """Selecciona el modelo conocido más ligero, conservando su tag instalado."""
    for base in sorted(MODELOS_EMBEDDING, key=lambda nombre: (MODELOS_EMBEDDING[nombre], nombre)):
        candidatos = [nombre for nombre in nombres if _nombre_base_modelo(nombre) == base]
        if candidatos:
            # Prioriza :latest; si no existe, usa un tag instalado real.
            return min(
                candidatos,
                key=lambda nombre: (
                    nombre.lower().partition(":")[2] not in {"", "latest"},
                    nombre.lower(),
                ),
            )
    return ""


def modelos_instalados() -> set[str]:
    """Nombres instalados en Ollama (vacío si el servidor no responde).

    Se incluyen tanto el nombre completo como el alias sin tag para mantener
    la compatibilidad con las comprobaciones que usan el nombre base.
    """
    try:
        nombres = _nombres_modelos_instalados(_endpoint_ollama())
    except Exception:  # noqa: BLE001 - Ollama puede estar apagado
        return set()

    resultado: set[str] = set()
    for nombre in nombres:
        resultado.add(nombre.lower())
        resultado.add(_nombre_base_modelo(nombre))
    return resultado


def detectar_modelo() -> str:
    """Devuelve el modelo configurado o el modelo conocido más ligero instalado."""
    pedido = modelo_configurado()
    if pedido:
        return pedido

    try:
        nombres = _nombres_modelos_instalados(_endpoint_ollama())
    except Exception:  # noqa: BLE001 - el estado detallado se informa en estado()
        return ""
    return _seleccionar_modelo_ligero(nombres)


def _extraer_vector(datos: object) -> list[float]:
    """Acepta las respuestas actuales y heredadas de la API de Ollama."""
    if not isinstance(datos, dict):
        raise ValueError("Ollama devolvió una respuesta de embedding inválida")

    vector: object = datos.get("embedding")
    if not isinstance(vector, list):
        embeddings = datos.get("embeddings")
        if isinstance(embeddings, list) and embeddings:
            vector = embeddings[0]

    if not isinstance(vector, list) or not vector:
        raise ValueError("Ollama no devolvió un embedding válido")

    resultado: list[float] = []
    for valor in vector:
        if isinstance(valor, bool):
            raise ValueError("Ollama devolvió un valor booleano dentro del embedding")
        try:
            numero = float(valor)
        except (TypeError, ValueError, OverflowError) as error:
            raise ValueError("Ollama devolvió un valor no numérico dentro del embedding") from error
        if not math.isfinite(numero):
            raise ValueError("Ollama devolvió NaN o infinito dentro del embedding")
        resultado.append(numero)

    return resultado


def _peticion(endpoint: str, ruta: str, carga: dict, timeout: int) -> list[float]:
    """Envía una petición POST a Ollama y valida el vector recibido."""
    cuerpo = json.dumps(carga, ensure_ascii=False, allow_nan=False).encode("utf-8")
    peticion = urllib.request.Request(
        f"{endpoint}{ruta}",
        data=cuerpo,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(peticion, timeout=timeout) as respuesta:
        datos = _leer_json(respuesta)
    return _extraer_vector(datos)


def _embeber(endpoint: str, modelo: str, texto: str, timeout: int = TIMEOUT_EMBEDDING) -> list[float]:
    """Usa la API actual y recurre a la heredada si la primera no es compatible."""
    recorte = texto[:MAX_CARACTERES]
    try:
        return _peticion(
            endpoint,
            "/api/embed",
            {"model": modelo, "input": recorte},
            timeout,
        )
    except (urllib.error.HTTPError, ValueError):
        # Ollama antiguo o una respuesta nueva con un formato no reconocido.
        # Los errores de conexión (URLError) no se reintentan: ambos endpoints
        # dependen del mismo servidor y repetir solo añadiría latencia.
        return _peticion(
            endpoint,
            "/api/embeddings",
            {"model": modelo, "prompt": recorte},
            timeout,
        )


def _registrar_fallo(modelo: str, motivo: str) -> dict[str, object]:
    """Guarda un fallo temporal con TTL corto para permitir la recuperación."""
    global _SONDA_TS
    with _BLOQUEO:
        _SONDA.update({
            "hecha": True,
            "ok": False,
            "modelo": modelo,
            "dim": 0,
            "motivo": motivo,
        })
        _SONDA_TS = time.monotonic()
        return dict(_SONDA)


def estado() -> dict[str, object]:
    """Estado del codificador semántico, con sonda compartida y caché temporal."""
    global _SONDA_TS

    with _BLOQUEO:
        ahora = time.monotonic()
        ttl = TTL_SONDA_OK if _SONDA["ok"] else TTL_SONDA_ERROR
        if _SONDA["hecha"] and ahora - _SONDA_TS < ttl:
            return dict(_SONDA)

        modelo = modelo_configurado()
        try:
            endpoint = _endpoint_ollama()
            nombres = _nombres_modelos_instalados(endpoint)
        except Exception as error:  # noqa: BLE001 - degradación segura a hash
            return _registrar_fallo(
                modelo,
                f"Ollama no está disponible o no responde ({error})",
            )

        if not modelo:
            modelo = _seleccionar_modelo_ligero(nombres)
            if not modelo:
                return _registrar_fallo(
                    "",
                    "no hay un modelo de embeddings conocido instalado "
                    "(p. ej. `ollama pull all-minilm`)" if not nombres else
                    "no hay un modelo de embeddings compatible conocido instalado",
                )
        elif not _esta_instalado(modelo, set(nombres)):
            return _registrar_fallo(
                modelo,
                f"el modelo de embeddings '{modelo}' no está instalado en Ollama",
            )

        try:
            vector = _embeber(endpoint, modelo, "sonda de LucIA", timeout=TIMEOUT_SONDA)
        except Exception as error:  # noqa: BLE001 - no debe romper el flujo principal
            return _registrar_fallo(modelo, f"Ollama no devolvió embeddings ({error})")

        _SONDA.update({
            "hecha": True,
            "ok": True,
            "modelo": modelo,
            "dim": len(vector),
            "motivo": "",
        })
        _SONDA_TS = time.monotonic()
        return dict(_SONDA)


def disponible() -> bool:
    """True si hay un modelo de embeddings utilizable."""
    return bool(estado()["ok"])


def codificar(texto: str) -> Optional[list[float]]:
    """Calcula el embedding o devuelve ``None`` para activar el fallback de hash."""
    if not isinstance(texto, str) or not texto.strip():
        return None

    texto_recortado = texto[:MAX_CARACTERES]
    datos = estado()
    if not datos["ok"]:
        return None

    modelo = str(datos["modelo"])
    try:
        endpoint = _endpoint_ollama()
    except Exception as error:  # noqa: BLE001 - se informa sin romper el consumidor
        _registrar_fallo(modelo, f"no se pudo obtener la URL de Ollama ({error})")
        return None

    huella = hashlib.sha256(texto_recortado.encode("utf-8", "replace")).hexdigest()
    clave = (modelo, endpoint, huella)

    with _BLOQUEO:
        almacenado = _CACHE_TEXTO.get(clave)
        if almacenado is not None:
            _CACHE_TEXTO.move_to_end(clave)
            return list(almacenado)

    try:
        vector = _embeber(endpoint, modelo, texto_recortado)
    except Exception as error:  # noqa: BLE001 - degradación temporal a hash
        _registrar_fallo(modelo, f"fallo al embeber ({error})")
        return None

    vector_cache = tuple(vector)
    with _BLOQUEO:
        _CACHE_TEXTO[clave] = vector_cache
        _CACHE_TEXTO.move_to_end(clave)
        while len(_CACHE_TEXTO) > MAX_ENTRADAS_CACHE:
            _CACHE_TEXTO.popitem(last=False)

    return list(vector_cache)


def _signo(indice: int) -> float:
    """Signo determinista basado en la secuencia de Thue-Morse."""
    return 1.0 if bin(indice).count("1") % 2 == 0 else -1.0


def contraer(vector: list[float], dims: int = DIMENSIONES) -> list[float]:
    """Comprime un embedding a ``dims`` valores finitos en el intervalo [0, 1].

    Usa feature hashing con signos deterministas, normalización L2 y ``tanh``.
    La salida tiene siempre el mismo tamaño, independientemente de que el
    modelo genere 384, 768, 1024 u otra cantidad de dimensiones.
    """
    if isinstance(dims, bool) or not isinstance(dims, int) or dims <= 0:
        raise ValueError("dims debe ser un entero positivo")
    if not vector:
        return [0.5] * dims

    numeros: list[float] = []
    for valor in vector:
        try:
            numero = float(valor)
        except (TypeError, ValueError, OverflowError) as error:
            raise ValueError("el embedding contiene un valor no numérico") from error
        if not math.isfinite(numero):
            raise ValueError("el embedding contiene NaN o infinito")
        numeros.append(numero)

    # Escalar antes de acumular evita overflow incluso con entradas finitas
    # de magnitud extrema; la normalización posterior elimina esa escala.
    escala = max((abs(numero) for numero in numeros), default=0.0)
    if escala == 0.0:
        return [0.5] * dims

    acumulado = [0.0] * dims
    for indice, numero in enumerate(numeros):
        acumulado[indice % dims] += _signo(indice) * (numero / escala)

    norma = math.hypot(*acumulado)
    if norma <= 0.0:
        return [0.5] * dims

    return [0.5 + 0.5 * math.tanh(3.0 * valor / norma) for valor in acumulado]


def reiniciar_cache() -> None:
    """Invalida la sonda y la caché tras cambiar la configuración de Ollama.

    Útil para tests, recargas de configuración o cambios de modelo en tiempo
    de ejecución. No realiza ninguna petición de red.
    """
    global _SONDA_TS
    with _BLOQUEO:
        _CACHE_TEXTO.clear()
        _SONDA.update({
            "hecha": False,
            "ok": False,
            "modelo": "",
            "dim": 0,
            "motivo": "",
        })
        _SONDA_TS = 0.0


def describir() -> str:
    """Devuelve una línea legible con el estado del codificador."""
    datos = estado()
    if not datos["ok"]:
        return f"Embeddings: no disponibles ({datos['motivo']}); se usa huella de hash."
    return (
        f"Embeddings: {datos['modelo']} · {datos['dim']} dimensiones "
        f"contraídas a {DIMENSIONES} para la red de LucIA."
    )

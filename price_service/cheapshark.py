"""Cliente da API externa CheapShark (https://apidocs.cheapshark.com/).

Regras da CheapShark:
- Grátis e sem chave, mas exige um User-Agent descritivo (com o genérico do
  requests ela responde erro). Use USER_AGENT abaixo.
- Tem limite de requisições: quando passa do limite, responde 429. Nesse caso,
  lance RateLimited, para o /check parar de chamar a API naquela rodada.
- Preços sempre em dólar, como texto ("14.99").
"""

import os
import re
import time
import unicodedata

import requests

BASE_URL = "https://www.cheapshark.com/api/1.0"
USER_AGENT = os.getenv("CHEAPSHARK_USER_AGENT", "WishlistAV3/1.0")
TIMEOUT = 15
BATCH_SIZE = 25  # máximo de ids por chamada em /games?ids=
STORES_CACHE_TTL = 60 * 60 * 24  # 24 horas

_stores_cache: dict[str, str] = {}
_stores_loaded_at: float = 0.0


class CheapSharkError(Exception):
    """Qualquer falha ao falar com a CheapShark (rede, status de erro, resposta inesperada)."""


class RateLimited(CheapSharkError):
    """A CheapShark respondeu 429 (excesso de requisições)."""


def clear_stores_cache() -> None:
    """Limpa o cache em memória de lojas (útil em testes)."""
    global _stores_loaded_at
    _stores_cache.clear()
    _stores_loaded_at = 0.0


def _normalize_title(text: str) -> str:
    """Normaliza título para comparação ignorando acentos, pontuação e maiúsculas."""
    normalized = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "", normalized.lower())


def _get_json(path: str, params: dict | None = None):
    """Executa GET na CheapShark e retorna o JSON decodificado."""
    try:
        response = requests.get(
            f"{BASE_URL}{path}",
            params=params,
            headers={"User-Agent": USER_AGENT},
            timeout=TIMEOUT,
        )
    except requests.RequestException as error:
        raise CheapSharkError(f"Falha ao falar com a CheapShark: {error}") from error

    if response.status_code == 429:
        retry_after = response.headers.get("Retry-After")
        suffix = f" (tente novamente em {retry_after}s)" if retry_after else ""
        raise RateLimited(f"CheapShark limitou as requisições (429){suffix}")

    if not response.ok:
        raise CheapSharkError(f"CheapShark respondeu {response.status_code}: {response.text[:200]}")

    try:
        return response.json()
    except ValueError as error:
        raise CheapSharkError("Resposta JSON inválida da CheapShark") from error


def search_game(title: str) -> dict | None:
    """Procura um jogo pelo título. Devolve o melhor resultado ou None se não achar nada."""
    clean = title.strip()
    if not clean:
        return None

    items = _get_json("/games", params={"title": clean, "exact": 1, "limit": 10})
    if not items:
        items = _get_json("/games", params={"title": clean, "limit": 10})

    if not isinstance(items, list):
        return None

    valid_items = [item for item in items if isinstance(item, dict) and item.get("gameID")]
    if not valid_items:
        return None

    target = _normalize_title(clean)
    for item in valid_items:
        if _normalize_title(item.get("external") or "") == target:
            return item
    return valid_items[0]


def get_games(cheapshark_ids: list[str]) -> dict[str, dict]:
    """Detalhes de vários jogos de uma vez. A chave do dicionário é o gameID da CheapShark."""
    unique_ids = list(dict.fromkeys(str(game_id) for game_id in cheapshark_ids if game_id))
    if not unique_ids:
        return {}

    result: dict[str, dict] = {}
    for start in range(0, len(unique_ids), BATCH_SIZE):
        chunk = unique_ids[start : start + BATCH_SIZE]
        data = _get_json("/games", params={"ids": ",".join(chunk)})
        # Quando nenhum ID do lote existe, a CheapShark retorna [] em vez de {}
        if isinstance(data, dict):
            for key, value in data.items():
                if isinstance(value, dict):
                    result[str(key)] = value
    return result


def _load_stores() -> None:
    """Atualiza o cache de lojas em memória caso esteja vazio ou expirado."""
    global _stores_loaded_at
    if _stores_cache and (time.monotonic() - _stores_loaded_at) < STORES_CACHE_TTL:
        return
    try:
        stores = _get_json("/stores")
    except CheapSharkError:
        return
    if isinstance(stores, list):
        _stores_cache.clear()
        for store in stores:
            if isinstance(store, dict) and store.get("storeID") and store.get("storeName"):
                _stores_cache[str(store["storeID"])] = str(store["storeName"])
        if _stores_cache:
            _stores_loaded_at = time.monotonic()


def store_name(store_id: str | None) -> str | None:
    """Nome da loja a partir do id (ex.: "1" → "Steam")."""
    if not store_id:
        return None
    _load_stores()
    return _stores_cache.get(str(store_id), f"Loja {store_id}")


# ---------- Funções que só tratam os dados (já prontas) ----------
def best_deal(game_details: dict) -> dict | None:
    """A oferta mais barata entre as lojas de um item devolvido por get_games."""
    deals = game_details.get("deals") or []
    if not deals:
        return None
    return min(deals, key=lambda deal: float(deal["price"]))


def deal_url(deal_id: str | None) -> str | None:
    """Link que leva o usuário para a oferta na loja (a CheapShark redireciona)."""
    return f"https://www.cheapshark.com/redirect?dealID={deal_id}" if deal_id else None

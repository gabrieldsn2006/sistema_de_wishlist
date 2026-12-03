"""Login com GitHub: cliente do OAuth 2.0 do GitHub (fluxo Authorization Code).

1. A Wishlist API manda o navegador para AUTHORIZE_URL com o client_id e um `state`.
2. A pessoa autoriza no GitHub, que devolve o navegador para a nossa rota de callback
   com um `code` de uso único.
3. Aqui, servidor a servidor, trocamos o `code` (+ client_secret) por um access token
   e lemos o perfil e o email verificado da pessoa.

O token do GitHub só existe durante o login e nunca sai do servidor: depois de ler o
perfil ele é descartado e a pessoa recebe o mesmo cookie de sessão do login com senha.

Configuração (OAuth App em github.com → Settings → Developer settings → OAuth Apps):
    GITHUB_CLIENT_ID, GITHUB_CLIENT_SECRET
"""

import os
from urllib.parse import urlencode

import requests

AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
TOKEN_URL = "https://github.com/login/oauth/access_token"
API_URL = "https://api.github.com"
SCOPE = "read:user user:email"  # nome, login e emails (inclusive os não públicos)
USER_AGENT = "WishlistAV3/1.0"   # a API do GitHub recusa requisições sem User-Agent
TIMEOUT = 10


class GitHubError(Exception):
    pass


def _client_id() -> str:
    return os.getenv("GITHUB_CLIENT_ID", "")


def _client_secret() -> str:
    return os.getenv("GITHUB_CLIENT_SECRET", "")


def is_configured() -> bool:
    return bool(_client_id() and _client_secret())


def authorize_url(state: str, redirect_uri: str) -> str:
    """Endereço da tela de autorização do GitHub, para onde o navegador é redirecionado."""
    query = urlencode({
        "client_id": _client_id(),
        "redirect_uri": redirect_uri,
        "scope": SCOPE,
        "state": state,
    })
    return f"{AUTHORIZE_URL}?{query}"


def exchange_code(code: str, redirect_uri: str) -> str:
    """Troca o code devolvido pelo GitHub por um access token."""
    try:
        response = requests.post(
            TOKEN_URL,
            data={
                "client_id": _client_id(),
                "client_secret": _client_secret(),
                "code": code,
                "redirect_uri": redirect_uri,
            },
            headers={"Accept": "application/json", "User-Agent": USER_AGENT},
            timeout=TIMEOUT,
        )
    except requests.RequestException as error:
        raise GitHubError(f"Falha de conexão com o GitHub: {error.__class__.__name__}") from error

    try:
        data = response.json()
    except ValueError:
        data = {}
    # O GitHub responde 200 mesmo com code inválido ou expirado; o erro vem no corpo
    token = data.get("access_token")
    if not response.ok or not token:
        detail = data.get("error_description") or data.get("error") or f"HTTP {response.status_code}"
        raise GitHubError(f"O GitHub recusou o código de login: {detail}")
    return token


def _get(path: str, token: str):
    try:
        response = requests.get(
            f"{API_URL}{path}",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "User-Agent": USER_AGENT,
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=TIMEOUT,
        )
    except requests.RequestException as error:
        raise GitHubError(f"Falha de conexão com o GitHub: {error.__class__.__name__}") from error
    if not response.ok:
        raise GitHubError(f"O GitHub respondeu {response.status_code} em {path}")
    return response.json()


def fetch_profile(token: str) -> dict:
    """Perfil da pessoa: {id, login, name, email}. `email` é o email verificado (ou None)."""
    user = _get("/user", token)
    emails = _get("/user/emails", token)

    verified = [item for item in emails if item.get("verified")]
    primary = next((item for item in verified if item.get("primary")), None)
    chosen = primary or (verified[0] if verified else None)

    return {
        "id": user["id"],
        "login": user["login"],
        "name": user.get("name"),
        "email": chosen["email"] if chosen else None,
    }

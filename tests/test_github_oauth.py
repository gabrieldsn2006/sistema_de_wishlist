from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from helpers import WISHLIST_DIR, load_service

FRONTEND = "http://front.local"
PROFILE = {"id": 4242, "login": "octo-dev", "name": "Octo Dev", "email": "octo@email.com"}


@pytest.fixture
def svc(tmp_path, monkeypatch):
    db_file = (tmp_path / "wishlist.db").as_posix()
    service = load_service(
        WISHLIST_DIR,
        {
            "DATABASE_URL": f"sqlite:///{db_file}",
            "SECRET_KEY": "cookie-test-secret",
            "COOKIE_SECURE": "false",
            "INTERNAL_SECRET": "internal-test-secret",
            "PRICE_SERVICE_URL": "http://prices.local",
        },
        extra_modules=("controllers", "security", "github_oauth"),
    )
    monkeypatch.setenv("GITHUB_CLIENT_ID", "client-id-teste")
    monkeypatch.setenv("GITHUB_CLIENT_SECRET", "client-secret-teste")
    monkeypatch.setenv("FRONTEND_URL", FRONTEND)
    monkeypatch.delenv("GITHUB_REDIRECT_URI", raising=False)
    return service


def _fake_github(svc, monkeypatch, profile=PROFILE):
    """Substitui as chamadas ao GitHub: qualquer code vira o perfil informado."""
    calls = []

    def exchange_code(code, redirect_uri):
        calls.append((code, redirect_uri))
        return "gho_token_teste"

    monkeypatch.setattr(svc.github_oauth, "exchange_code", exchange_code)
    monkeypatch.setattr(svc.github_oauth, "fetch_profile", lambda token: dict(profile))
    return calls


def _start(client, to="api"):
    """Chama /auth/github/login e devolve o state que foi para o GitHub."""
    response = client.get(f"/auth/github/login?to={to}", follow_redirects=False)
    assert response.status_code == 302
    location = urlparse(response.headers["location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == "https://github.com/login/oauth/authorize"
    query = parse_qs(location.query)
    assert query["client_id"] == ["client-id-teste"]
    assert query["redirect_uri"] == ["http://testserver/auth/github/callback"]
    assert query["scope"] == ["read:user user:email"]
    return query["state"][0]


def _count_users(svc):
    db = svc.SessionLocal()
    try:
        return db.query(svc.models.User).count()
    finally:
        db.close()


def test_github_login_direct_on_api_creates_user_once(svc, monkeypatch):
    calls = _fake_github(svc, monkeypatch)
    client = TestClient(svc.app)

    state = _start(client)
    response = client.get(f"/auth/github/callback?code=abc&state={state}", follow_redirects=False)
    assert response.status_code == 200
    assert calls == [("abc", "http://testserver/auth/github/callback")]

    me = client.get("/auth/me").json()
    assert me["email"] == "octo@email.com"
    assert me["username"] == "Octo Dev"
    assert me["role"] == "user"

    # Logar de novo com a mesma conta do GitHub não cria outro usuário
    client.cookies.clear()
    state = _start(client)
    assert client.get(f"/auth/github/callback?code=def&state={state}").status_code == 200
    assert _count_users(svc) == 1

    # Usuário criado pelo GitHub não entra com senha (ela é aleatória)
    assert client.post("/auth/login", json={"email": "octo@email.com", "password": ""}).status_code == 401


def test_github_login_through_frontend_uses_ticket(svc, monkeypatch):
    _fake_github(svc, monkeypatch)
    browser = TestClient(svc.app)

    state = _start(browser, to="frontend")
    response = browser.get(f"/auth/github/callback?code=abc&state={state}", follow_redirects=False)
    assert response.status_code == 303
    location = urlparse(response.headers["location"])
    assert f"{location.scheme}://{location.netloc}" == FRONTEND
    ticket = parse_qs(location.query)["ticket"][0]
    # O navegador não recebe a sessão da API: quem a guarda é o servidor do Streamlit
    assert "session" not in response.cookies

    streamlit = TestClient(svc.app)
    assert streamlit.post("/auth/github/ticket", json={"ticket": ticket}).status_code == 200
    assert streamlit.get("/auth/me").json()["email"] == "octo@email.com"

    assert TestClient(svc.app).post("/auth/github/ticket", json={"ticket": ticket + "x"}).status_code == 401


def test_github_login_links_existing_account_and_keeps_role(svc, monkeypatch):
    _fake_github(svc, monkeypatch)
    client = TestClient(svc.app)
    created = client.post("/users", json={"username": "Admin", "email": "octo@email.com", "password": "123"})
    assert created.status_code == 201
    db = svc.SessionLocal()
    try:
        svc.controllers.update_user_role(db, svc.controllers.get_user(db, created.json()["id"]), "admin")
    finally:
        db.close()

    state = _start(client)
    assert client.get(f"/auth/github/callback?code=abc&state={state}").status_code == 200
    me = client.get("/auth/me").json()
    assert me["id"] == created.json()["id"]
    assert me["role"] == "admin"
    assert _count_users(svc) == 1

    # A senha continua valendo
    client.cookies.clear()
    assert client.post("/auth/login", json={"email": "octo@email.com", "password": "123"}).status_code == 200


def test_github_callback_rejects_bad_state_and_errors(svc, monkeypatch):
    calls = _fake_github(svc, monkeypatch)
    client = TestClient(svc.app)

    # Sem ter começado o login neste navegador (sem cookie de state)
    assert client.get("/auth/github/callback?code=abc&state=qualquer").status_code == 400

    # State diferente do que foi para o GitHub
    _start(client)
    assert client.get("/auth/github/callback?code=abc&state=outro").status_code == 400
    assert calls == []

    # Pessoa cancelou no GitHub, pelo frontend: volta para o Streamlit com o código do erro
    _start(client, to="frontend")
    response = client.get("/auth/github/callback?error=access_denied", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == f"{FRONTEND}/?login_error=cancelled"

    # GitHub fora do ar
    def broken(code, redirect_uri):
        raise svc.github_oauth.GitHubError("timeout")

    monkeypatch.setattr(svc.github_oauth, "exchange_code", broken)
    state = _start(client)
    assert client.get(f"/auth/github/callback?code=abc&state={state}").status_code == 502


def test_github_account_without_verified_email_is_refused(svc, monkeypatch):
    _fake_github(svc, monkeypatch, profile={**PROFILE, "email": None})
    client = TestClient(svc.app)
    state = _start(client)
    response = client.get(f"/auth/github/callback?code=abc&state={state}")
    assert response.status_code == 400
    assert _count_users(svc) == 0


def test_github_login_not_configured(svc, monkeypatch):
    monkeypatch.delenv("GITHUB_CLIENT_SECRET")
    client = TestClient(svc.app)
    assert client.get("/auth/github/login").status_code == 503
    response = client.get("/auth/github/login?to=frontend", follow_redirects=False)
    assert response.headers["location"] == f"{FRONTEND}/?login_error=not_configured"


# ---------- Cliente do GitHub (github_oauth.py), com o requests simulado ----------
class FakeResponse:
    def __init__(self, status_code=200, json_data=None):
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self._json = json_data

    def json(self):
        return self._json


def test_exchange_code_and_fetch_profile(svc, monkeypatch):
    gh = svc.github_oauth
    seen = {}

    def fake_post(url, data=None, headers=None, timeout=None):
        seen["post"] = (url, data, headers)
        return FakeResponse(200, {"access_token": "gho_abc", "token_type": "bearer"})

    def fake_get(url, headers=None, timeout=None):
        seen.setdefault("get", []).append((url, headers))
        if url.endswith("/user"):
            return FakeResponse(200, {"id": 7, "login": "octo", "name": None, "email": None})
        return FakeResponse(200, [
            {"email": "nao-verificado@email.com", "primary": False, "verified": False},
            {"email": "principal@email.com", "primary": True, "verified": True},
        ])

    monkeypatch.setattr(gh.requests, "post", fake_post)
    monkeypatch.setattr(gh.requests, "get", fake_get)

    token = gh.exchange_code("code123", "http://cb")
    assert token == "gho_abc"
    url, data, headers = seen["post"]
    assert url == "https://github.com/login/oauth/access_token"
    assert data["client_secret"] == "client-secret-teste" and data["code"] == "code123"
    assert headers["Accept"] == "application/json"

    profile = gh.fetch_profile(token)
    assert profile == {"id": 7, "login": "octo", "name": None, "email": "principal@email.com"}
    assert all(h["Authorization"] == "Bearer gho_abc" for _, h in seen["get"])


def test_exchange_code_error_in_body(svc, monkeypatch):
    gh = svc.github_oauth
    # O GitHub responde 200 com o erro no corpo quando o code é inválido
    monkeypatch.setattr(gh.requests, "post", lambda *a, **k: FakeResponse(200, {
        "error": "bad_verification_code", "error_description": "The code passed is incorrect or expired."
    }))
    with pytest.raises(gh.GitHubError, match="incorrect or expired"):
        gh.exchange_code("velho", "http://cb")

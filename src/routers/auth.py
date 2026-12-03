import os
import secrets
from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy.orm import Session

import controllers
import github_oauth
import models
import schemas
from database import get_db
from security import (
    COOKIE_SECURE,
    SECRET_KEY,
    clear_session_cookie,
    create_login_ticket,
    get_current_user,
    read_login_ticket,
    set_session_cookie,
    verify_password,
)

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", status_code=200)
def login(credentials: schemas.LoginRequest, response: Response, db: Session = Depends(get_db)):
    user = controllers.get_user_by_email(db, credentials.email)
    if not user or not verify_password(db, user, credentials.password):
        raise HTTPException(status_code=401, detail="Credenciais inválidas")

    set_session_cookie(response, user)
    return {"message": "Login realizado com sucesso"}


@router.post("/logout", status_code=200)
def logout(response: Response):
    clear_session_cookie(response)
    return {"message": "Logout realizado"}


@router.post("/logout-all", status_code=200)
def logout_all(response: Response, user: models.User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Invalida as sessões do usuário em todos os dispositivos."""
    user.session_version += 1
    db.commit()
    clear_session_cookie(response)
    return {"message": "Todas as sessões foram encerradas"}


@router.get("/me", response_model=schemas.UserResponse)
def me(user: models.User = Depends(get_current_user)):
    return user


# ---------- Login com GitHub (OAuth 2.0, fluxo Authorization Code) ----------
# O `state` aleatório vai num cookie assinado do próprio navegador e volta na URL do
# callback: se os dois não baterem, o login não começou neste navegador (proteção CSRF).
STATE_COOKIE = "github_oauth"
STATE_COOKIE_PATH = "/auth/github"
STATE_MAX_AGE = 600  # 10 minutos para concluir o login no GitHub
state_serializer = URLSafeTimedSerializer(SECRET_KEY, salt="github-oauth-state")

# Código do erro (vai na URL do frontend, que tem os mesmos textos) → (status, mensagem)
GITHUB_ERRORS = {
    "not_configured": (503, "Login com GitHub não configurado no servidor"),
    "cancelled": (400, "Login com GitHub cancelado"),
    "invalid_state": (400, "Não foi possível confirmar o login com GitHub. Tente de novo."),
    "github_unavailable": (502, "O GitHub não respondeu como esperado. Tente de novo."),
    "no_verified_email": (400, "Sua conta do GitHub não tem email verificado"),
    "email_conflict": (409, "Este email já está vinculado a outra conta do GitHub"),
}


def frontend_url() -> str:
    return os.getenv("FRONTEND_URL", "http://localhost:8501").rstrip("/")


def callback_url(request: Request) -> str:
    # Em produção use GITHUB_REDIRECT_URI: atrás do proxy do Render a API se vê como http://
    return os.getenv("GITHUB_REDIRECT_URI") or str(request.url_for("github_callback"))


def clear_state_cookie(response: Response):
    response.delete_cookie(STATE_COOKIE, path=STATE_COOKIE_PATH, httponly=True, secure=COOKIE_SECURE, samesite="lax")


def github_error(to: str, code: str) -> Response:
    """Pelo frontend, volta para ele com ?login_error=<código>; direto na API, responde JSON."""
    status, message = GITHUB_ERRORS[code]
    if to == "frontend":
        response = RedirectResponse(f"{frontend_url()}/?{urlencode({'login_error': code})}", status_code=303)
    else:
        response = JSONResponse({"detail": message}, status_code=status)
    clear_state_cookie(response)
    return response


@router.get("/github/login")
def github_login(
    request: Request,
    to: Literal["api", "frontend"] = Query(
        "api", description="`frontend`: volta para o Streamlit. `api`: deixa o cookie de sessão neste navegador (Swagger)."
    ),
):
    """Começa o login com GitHub: redireciona o navegador para a tela de autorização do GitHub.

    Abra no navegador, não pelo botão "Execute" do Swagger.
    """
    if not github_oauth.is_configured():
        return github_error(to, "not_configured")
    state = secrets.token_urlsafe(32)
    response = RedirectResponse(github_oauth.authorize_url(state, callback_url(request)), status_code=302)
    response.set_cookie(
        STATE_COOKIE,
        state_serializer.dumps({"state": state, "to": to}),
        max_age=STATE_MAX_AGE,
        path=STATE_COOKIE_PATH,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",  # Lax é enviado na volta do GitHub (navegação GET de outro site)
    )
    return response


@router.get("/github/callback", name="github_callback")
def github_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    db: Session = Depends(get_db),
):
    """Volta do GitHub: confere o state, troca o code pelo perfil e faz o login."""
    try:
        saved = state_serializer.loads(request.cookies.get(STATE_COOKIE, ""), max_age=STATE_MAX_AGE)
    except BadSignature:  # inclui cookie ausente e expirado
        saved = None
    to = saved["to"] if saved else "api"

    if error:  # a pessoa clicou em "Cancel" no GitHub
        return github_error(to, "cancelled")
    if not saved or not code or not state or not secrets.compare_digest(saved["state"], state):
        return github_error(to, "invalid_state")

    try:
        token = github_oauth.exchange_code(code, callback_url(request))
        profile = github_oauth.fetch_profile(token)
    except github_oauth.GitHubError as err:
        print(f"[GitHub] {err}", flush=True)
        return github_error(to, "github_unavailable")
    if not profile["email"]:
        return github_error(to, "no_verified_email")

    try:
        user = controllers.login_with_github(db, profile)
    except controllers.GitHubAccountConflict:
        return github_error(to, "email_conflict")

    if to == "frontend":
        ticket = create_login_ticket(user)
        response = RedirectResponse(f"{frontend_url()}/?{urlencode({'ticket': ticket})}", status_code=303)
    else:
        response = JSONResponse({"message": "Login com GitHub realizado com sucesso"})
        set_session_cookie(response, user)
    clear_state_cookie(response)
    return response


@router.post("/github/ticket", status_code=200)
def github_ticket(data: schemas.LoginTicket, response: Response, db: Session = Depends(get_db)):
    """Usada pelo frontend: troca o ticket da volta do GitHub (válido por 60 s) pelo cookie de sessão."""
    user = read_login_ticket(db, data.ticket)
    set_session_cookie(response, user)
    return {"message": "Login realizado com sucesso"}

from datetime import date
import os

import requests
import streamlit as st

MIN_RELEASE_DATE = date(1950, 1, 1)
MAX_RELEASE_DATE = date(2100, 12, 31)

# Endereço da API. Em produção: https://sistema-de-wishlist.onrender.com
API_URL = os.getenv("API_URL", "http://localhost:8000").rstrip("/")

st.set_page_config(page_title="Wishlist de Jogos", page_icon="🎮")


# ---------- Comunicação com a API ----------
def http() -> requests.Session:
    # Uma sessão HTTP por usuário do Streamlit: ela guarda o cookie de login da API
    if "http" not in st.session_state:
        st.session_state.http = requests.Session()
    return st.session_state.http


def call(method: str, path: str, **kwargs):
    try:
        response = http().request(method, f"{API_URL}{path}", timeout=90, **kwargs)
    except requests.RequestException:
        st.error("Não foi possível falar com a API. No Render ela pode levar até 1 minuto para acordar.")
        st.stop()
    if response.status_code == 401 and st.session_state.get("user"):
        logout_local("Sua sessão expirou. Entre novamente.")
    return response


def error_message(response) -> str:
    try:
        detail = response.json().get("detail")
    except ValueError:
        return f"Erro {response.status_code}"
    if isinstance(detail, list):  # erros de validação (422)
        return "; ".join(item.get("msg", "") for item in detail)
    return detail or f"Erro {response.status_code}"


def logout_local(message: str | None = None):
    for key in ("http", "user"):
        st.session_state.pop(key, None)
    if message:
        st.session_state.flash = message
    st.rerun()


# ---------- Login com GitHub ----------
# Fluxo: botão → API (/auth/github/login) → GitHub → API (/auth/github/callback) → de volta
# aqui com ?ticket=... O ticket é trocado pelo cookie de sessão, que fica na sessão HTTP
# deste usuário do Streamlit, como no login com senha.
GITHUB_LOGIN_ERRORS = {
    "not_configured": "O login com GitHub ainda não foi configurado na API.",
    "cancelled": "Login com GitHub cancelado.",
    "invalid_state": "Não foi possível confirmar o login com GitHub. Tente de novo.",
    "github_unavailable": "O GitHub não respondeu como esperado. Tente de novo.",
    "no_verified_email": "Sua conta do GitHub não tem email verificado.",
    "email_conflict": "Este email já está vinculado a outra conta do GitHub.",
}


def finish_github_login():
    ticket = st.query_params.get("ticket")
    error = st.query_params.get("login_error")
    if not ticket and not error:
        return
    st.query_params.clear()  # tira o ticket da barra de endereço
    if error:
        st.session_state.flash = GITHUB_LOGIN_ERRORS.get(error, "Não foi possível entrar com GitHub.")
        return
    response = call("POST", "/auth/github/ticket", json={"ticket": ticket})
    if response.ok:
        st.session_state.user = call("GET", "/auth/me").json()
    else:
        st.session_state.flash = error_message(response)


def github_button():
    # Link na mesma aba (o st.link_button abriria outra aba)
    url = f"{API_URL}/auth/github/login?to=frontend"
    st.markdown(
        f'<a href="{url}" target="_self" style="display:inline-block; padding:0.45rem 1rem; '
        'border:1px solid rgba(128,128,128,0.4); border-radius:0.5rem; text-decoration:none; '
        'color:inherit;">Entrar com GitHub</a>',
        unsafe_allow_html=True,
    )


# ---------- Telas sem login ----------
def login_screen():
    st.title("🎮 Wishlist de Jogos")
    if st.session_state.get("flash"):
        st.info(st.session_state.pop("flash"))

    tab_login, tab_signup = st.tabs(["Entrar", "Criar conta"])

    with tab_login:
        with st.form("login"):
            email = st.text_input("Email")
            password = st.text_input("Senha", type="password")
            if st.form_submit_button("Entrar", type="primary"):
                response = call("POST", "/auth/login", json={"email": email, "password": password})
                if response.ok:
                    st.session_state.user = call("GET", "/auth/me").json()
                    st.rerun()
                st.error(error_message(response))
        st.caption("ou")
        github_button()

    with tab_signup:
        st.caption("Tem conta no GitHub? Use **Entrar com GitHub** na aba ao lado: a conta é criada no primeiro acesso.")
        with st.form("signup"):
            username = st.text_input("Nome")
            email = st.text_input("Email", key="signup_email")
            password = st.text_input("Senha", type="password", key="signup_password")
            if st.form_submit_button("Criar conta"):
                response = call("POST", "/users", json={"username": username, "email": email, "password": password})
                if response.ok:
                    st.success("Conta criada. Agora entre pela aba ao lado.")
                else:
                    st.error(error_message(response))


# ---------- Telas com login ----------
def load_games() -> list[dict]:
    response = call("GET", "/games")
    return response.json() if response.ok else []


def game_label(game: dict) -> str:
    extras = " · ".join(v for v in (game.get("genre"), game.get("platform")) if v)
    return f"{game['title']} ({extras})" if extras else game["title"]


def catalog_page():
    st.header("Catálogo de jogos")
    games = load_games()
    if not games:
        st.info("Nenhum jogo cadastrado ainda.")
        return
    st.dataframe(
        [{"Jogo": g["title"], "Gênero": g.get("genre"), "Plataforma": g.get("platform"),
          "Lançamento": g.get("release_date") or "-"} for g in games],
        hide_index=True,
        width="stretch",
    )

    if st.session_state.user["role"] == "user":
        options = {game_label(g): g["id"] for g in games}
        choice = st.selectbox("Adicionar à minha wishlist", options)
        if st.button("Adicionar", type="primary"):
            response = call("POST", "/wishlist", json={"game_id": options[choice]})
            if response.ok:
                st.success("Jogo adicionado à wishlist.")
            else:
                st.error(error_message(response))


def usd(value) -> str:
    return f"US\\$ {value:,.2f}" if value is not None else "-"


def price_text(item: dict) -> str:
    """Resumo do preço que veio do Serviço de Preços (CheapShark)."""
    status = item.get("price_status")
    if status == "unavailable":
        return "💤 Preço indisponível: o Serviço de Preços está acordando, tente de novo em 1 minuto."
    if status == "not_tracked":
        return "🔎 Buscando o preço deste jogo..."
    price = item.get("price") or {}
    if not price.get("found"):
        return "❔ Jogo não encontrado na CheapShark."
    if price.get("current_price") is None:
        return "🔎 Buscando o preço deste jogo..."
    text = f"💲 **{usd(price['current_price'])}** na {price.get('store') or 'loja'}"
    if price.get("savings_percent"):
        text += f" (−{price['savings_percent']:.0f}%, normal {usd(price.get('normal_price'))})"
    if price.get("cheapest_ever") is not None:
        text += f" · menor preço histórico {usd(price['cheapest_ever'])}"
    if price.get("deal_url"):
        text += f" · [ver oferta]({price['deal_url']})"
    return text


def wishlist_page():
    st.header("Minha wishlist")
    st.caption("Preços em dólar, consultados na CheapShark pelo Serviço de Preços.")
    response = call("GET", "/wishlist")
    if not response.ok:
        st.error(error_message(response))
        return
    items = response.json()
    games = {g["id"]: g for g in load_games()}
    if not items:
        st.info("Sua wishlist está vazia. Adicione jogos pelo catálogo.")
        return
    for item in items:
        game = games.get(item["game_id"], {"title": f"Jogo #{item['game_id']}"})
        col_name, col_button = st.columns([4, 1])
        col_name.markdown(f"**{game_label(game)}** — adicionado em {item.get('created_at') or '-'}  \n"
                          f"{price_text(item)}")
        if col_button.button("Remover", key=f"remove-{item['id']}"):
            response = call("DELETE", f"/wishlist/{item['id']}")
            if response.ok:
                st.rerun()
            st.error(error_message(response))


def alerts_page():
    st.header("Alertas de preço")
    st.caption("Quando um jogo da sua wishlist fica mais barato, o Serviço de Preços avisa a API por webhook "
               "e o alerta aparece aqui.")
    response = call("GET", "/alerts")
    if not response.ok:
        st.error(error_message(response))
        return
    alerts = response.json()
    if not alerts:
        st.info("Nenhum alerta ainda. Os preços são verificados algumas vezes por dia.")
        return
    for alert in alerts:
        col_text, col_button = st.columns([4, 1])
        text = (f"📉 **{alert['game_title']}** caiu de {usd(alert['old_price'])} para "
                f"**{usd(alert['new_price'])}**")
        if alert.get("store"):
            text += f" na {alert['store']}"
        if alert.get("deal_url"):
            text += f" · [ver oferta]({alert['deal_url']})"
        col_text.markdown(f"{text}  \n{alert['created_at'][:16].replace('T', ' ')} (UTC)")
        if col_button.button("Dispensar", key=f"alert-{alert['id']}"):
            response = call("DELETE", f"/alerts/{alert['id']}")
            if response.ok:
                st.rerun()
            st.error(error_message(response))


def manage_games_page():
    st.header("Gerenciar jogos")

    with st.expander("Adicionar jogo", expanded=True):
        with st.form("new_game", clear_on_submit=True):
            title = st.text_input("Título")
            genre = st.text_input("Gênero")
            platform = st.text_input("Plataforma")
            release = st.date_input(
                "Lançamento",
                value=None,
                min_value=MIN_RELEASE_DATE,
                max_value=MAX_RELEASE_DATE,
                format="DD/MM/YYYY",
            )
            if st.form_submit_button("Adicionar", type="primary"):
                payload = {"title": title, "genre": genre or None, "platform": platform or None,
                           "release_date": release.isoformat() if release else None}
                response = call("POST", "/games", json=payload)
                if response.ok:
                    st.success(f"\"{title}\" adicionado ao catálogo.")
                else:
                    st.error(error_message(response))

    games = load_games()
    if not games:
        return
    with st.expander("Editar ou remover jogo"):
        options = {game_label(g): g for g in games}
        game = options[st.selectbox("Jogo", options)]
        current_release = date.fromisoformat(game["release_date"]) if game.get("release_date") else None
        with st.form(f"edit_game_{game['id']}"):
            title = st.text_input("Título", game["title"])
            genre = st.text_input("Gênero", game.get("genre") or "")
            platform = st.text_input("Plataforma", game.get("platform") or "")
            release = st.date_input(
                "Lançamento",
                value=current_release,
                min_value=MIN_RELEASE_DATE,
                max_value=MAX_RELEASE_DATE,
                format="DD/MM/YYYY",
                key=f"edit_release_{game['id']}",
            )
            col_save, col_delete = st.columns(2)
            save = col_save.form_submit_button("Salvar alterações", type="primary")
            delete = col_delete.form_submit_button("Remover do catálogo")
        if save:
            response = call(
                "PUT",
                f"/games/{game['id']}",
                json={
                    "title": title,
                    "genre": genre or None,
                    "platform": platform or None,
                    "release_date": release.isoformat() if release else None,
                },
            )
            if response.ok:
                st.rerun()
            st.error(error_message(response))
        if delete:
            response = call("DELETE", f"/games/{game['id']}")
            if response.ok:
                st.rerun()
            st.error(error_message(response))


def users_page():
    st.header("Usuários")
    response = call("GET", "/users")
    if not response.ok:
        st.error(error_message(response))
        return
    users = response.json()
    st.dataframe(
        [{"Id": u["id"], "Nome": u["username"], "Email": u["email"], "Papel": u["role"]} for u in users],
        hide_index=True,
        width="stretch",
    )

    others = {f"{u['username']} ({u['email']})": u for u in users if u["id"] != st.session_state.user["id"]}
    if not others:
        return
    st.subheader("Alterar papel")
    target = others[st.selectbox("Usuário", others)]
    role = st.radio("Papel", ["user", "admin"], index=["user", "admin"].index(target["role"]), horizontal=True)
    if st.button("Salvar papel", type="primary"):
        response = call("PATCH", f"/users/{target['id']}/role", json={"role": role})
        if response.ok:
            st.rerun()
        st.error(error_message(response))


# ---------- Aplicação ----------
def main():
    if not st.session_state.get("user"):
        finish_github_login()
    user = st.session_state.get("user")
    if not user:
        login_screen()
        return

    is_admin = user["role"] == "admin"
    with st.sidebar:
        st.write(f"Olá, **{user['username']}**")
        st.caption("Administrador" if is_admin else "Usuário")
        pages = ["Catálogo", "Gerenciar jogos", "Usuários"] if is_admin else ["Catálogo", "Minha wishlist", "Alertas"]
        page = st.radio("Menu", pages, label_visibility="collapsed")
        if st.button("Sair"):
            call("POST", "/auth/logout")
            logout_local("Você saiu da sua conta.")

    {
        "Catálogo": catalog_page,
        "Minha wishlist": wishlist_page,
        "Alertas": alerts_page,
        "Gerenciar jogos": manage_games_page,
        "Usuários": users_page,
    }[page]()


main()

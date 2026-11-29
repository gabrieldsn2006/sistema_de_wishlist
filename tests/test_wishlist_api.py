import json
from fastapi.testclient import TestClient

from helpers import WISHLIST_DIR, load_service


def _setup_wishlist(tmp_path):
    db_file = (tmp_path / "wishlist.db").as_posix()
    return load_service(
        WISHLIST_DIR,
        {
            "DATABASE_URL": f"sqlite:///{db_file}",
            "SECRET_KEY": "cookie-test-secret",
            "COOKIE_SECURE": "false",
            "INTERNAL_SECRET": "internal-test-secret",
            "PRICE_SERVICE_URL": "http://prices.local",
        },
        extra_modules=("controllers", "security", "price_client"),
    )


def _promote_admin(svc, email: str):
    db = svc.SessionLocal()
    try:
        user = svc.controllers.get_user_by_email(db, email)
        svc.controllers.update_user_role(db, user, "admin")
        return user.id
    finally:
        db.close()


def test_auth_rbac_and_legacy_password_migration(tmp_path):
    svc = _setup_wishlist(tmp_path)
    client = TestClient(svc.app)

    assert client.get("/").status_code == 200

    # Cadastro sempre cria papel user
    r_user = client.post("/users", json={"username": "Victor", "email": "v@email.com", "password": "123"})
    assert r_user.status_code == 201
    assert r_user.json()["role"] == "user"
    assert client.post("/users", json={"username": "Victor", "email": "v@email.com", "password": "123"}).status_code == 409

    # Usuário legado com senha em texto puro migra para Argon2 no login
    db = svc.SessionLocal()
    try:
        legacy = svc.models.User(username="Admin", email="admin@email.com", password="plain_password", role="admin")
        db.add(legacy)
        db.commit()
    finally:
        db.close()

    assert client.post("/auth/login", json={"email": "admin@email.com", "password": "wrong"}).status_code == 401
    assert client.post("/auth/login", json={"email": "admin@email.com", "password": "plain_password"}).status_code == 200
    assert client.get("/auth/me").json()["role"] == "admin"

    db = svc.SessionLocal()
    try:
        refreshed = svc.controllers.get_user_by_email(db, "admin@email.com")
        assert refreshed.password.startswith("$argon2")
    finally:
        db.close()

    # Logout-all invalida cookie antigo
    old_cookie = client.cookies.get("session")
    assert client.post("/auth/logout-all").status_code == 200
    client.cookies.set("session", old_cookie)
    assert client.get("/auth/me").status_code == 401

    # RBAC: user não cria jogo nem lista usuários
    client.cookies.clear()
    client.post("/auth/login", json={"email": "v@email.com", "password": "123"})
    assert client.post("/games", json={"title": "Hades"}).status_code == 403
    assert client.get("/users").status_code == 403

    # Admin cria jogo e não pode alterar o próprio papel
    client.cookies.clear()
    client.post("/auth/login", json={"email": "admin@email.com", "password": "plain_password"})
    assert client.post("/wishlist", json={"game_id": 1}).status_code == 403
    assert client.patch(f"/users/{refreshed.id}/role", json={"role": "user"}).status_code == 400
    assert client.patch(f"/users/{r_user.json()['id']}/role", json={"role": "admin"}).status_code == 200


def test_wishlist_degradation_self_healing_and_untrack_rules(tmp_path, monkeypatch):
    svc = _setup_wishlist(tmp_path)
    tracked_calls = []
    untracked_calls = []
    monkeypatch.setattr(svc.price_client, "track", lambda gid, title: tracked_calls.append((gid, title)) or True)
    monkeypatch.setattr(svc.price_client, "untrack", lambda gid: untracked_calls.append(gid) or True)

    c_admin = TestClient(svc.app)
    c_u1 = TestClient(svc.app)
    c_u2 = TestClient(svc.app)

    c_admin.post("/users", json={"username": "Admin", "email": "a@e.com", "password": "123"})
    _promote_admin(svc, "a@e.com")
    c_admin.post("/auth/login", json={"email": "a@e.com", "password": "123"})
    g = c_admin.post("/games", json={"title": "Hollow Knight"}).json()

    c_u1.post("/users", json={"username": "U1", "email": "u1@e.com", "password": "123"})
    c_u1.post("/auth/login", json={"email": "u1@e.com", "password": "123"})
    c_u2.post("/users", json={"username": "U2", "email": "u2@e.com", "password": "123"})
    c_u2.post("/auth/login", json={"email": "u2@e.com", "password": "123"})

    w1 = c_u1.post("/wishlist", json={"game_id": g["id"]})
    assert w1.status_code == 201
    w2 = c_u2.post("/wishlist", json={"game_id": g["id"]})
    assert w2.status_code == 201
    assert (g["id"], "Hollow Knight") in tracked_calls

    # Serviço de Preços fora do ar -> unavailable (wishlist não quebra)
    monkeypatch.setattr(svc.price_client, "get_prices", lambda ids: None)
    r_unavail = c_u1.get("/wishlist")
    assert r_unavail.status_code == 200
    assert r_unavail.json()[0]["price_status"] == "unavailable"

    # Jogo não monitorado -> not_tracked + autocura dispara track em background
    tracked_calls.clear()
    monkeypatch.setattr(svc.price_client, "get_prices", lambda ids: {})
    r_not_tracked = c_u1.get("/wishlist")
    assert r_not_tracked.json()[0]["price_status"] == "not_tracked"
    assert tracked_calls == [(g["id"], "Hollow Knight")]

    # Isolamento entre usuários: U2 não vê item da wishlist de U1
    assert c_u2.get(f"/wishlist/{w1.json()['id']}").status_code == 404

    # Remoção de U1 não chama untrack porque U2 ainda deseja o jogo
    assert c_u1.delete(f"/wishlist/{w1.json()['id']}").status_code == 200
    assert untracked_calls == []

    # Remoção de U2 (último interessado) chama untrack
    assert c_u2.delete(f"/wishlist/{w2.json()['id']}").status_code == 200
    assert untracked_calls == [g["id"]]


def test_webhook_idempotency_and_alerts_isolation(tmp_path):
    svc = _setup_wishlist(tmp_path)
    c_admin = TestClient(svc.app)
    c_u1 = TestClient(svc.app)
    c_u2 = TestClient(svc.app)

    c_admin.post("/users", json={"username": "Admin", "email": "a@e.com", "password": "123"})
    _promote_admin(svc, "a@e.com")
    c_admin.post("/auth/login", json={"email": "a@e.com", "password": "123"})
    g = c_admin.post("/games", json={"title": "Elden Ring"}).json()

    c_u1.post("/users", json={"username": "U1", "email": "u1@e.com", "password": "123"})
    c_u1.post("/auth/login", json={"email": "u1@e.com", "password": "123"})
    c_u1.post("/wishlist", json={"game_id": g["id"]})

    c_u2.post("/users", json={"username": "U2", "email": "u2@e.com", "password": "123"})
    c_u2.post("/auth/login", json={"email": "u2@e.com", "password": "123"})

    payload = {
        "event_id": "1-23-29.99-20261129",
        "game_id": g["id"],
        "title": "Elden Ring",
        "old_price": 59.99,
        "new_price": 29.99,
        "normal_price": 59.99,
        "savings_percent": 50.0,
        "store": "GameBillet",
        "deal_url": "https://www.cheapshark.com/redirect?dealID=xyz",
        "currency": "USD",
    }

    # Sem HMAC -> 401
    assert c_admin.post("/webhooks/price-drop", json=payload).status_code == 401

    raw = json.dumps(payload).encode()
    headers = {"Content-Type": "application/json", **svc.signing.sign_headers("POST", "/webhooks/price-drop", raw)}
    r_ok = c_admin.post("/webhooks/price-drop", content=raw, headers=headers)
    assert r_ok.status_code == 200
    assert r_ok.json() == {"received": True, "alerts_created": 1}

    # Reenvio idempotente -> 0 novos alertas
    headers2 = {"Content-Type": "application/json", **svc.signing.sign_headers("POST", "/webhooks/price-drop", raw)}
    r_dup = c_admin.post("/webhooks/price-drop", content=raw, headers=headers2)
    assert r_dup.json() == {"received": True, "alerts_created": 0}

    alerts = c_u1.get("/alerts").json()
    assert len(alerts) == 1
    assert alerts[0]["new_price"] == 29.99
    assert c_u2.get("/alerts").json() == []
    assert c_u2.delete(f"/alerts/{alerts[0]['id']}").status_code == 404
    assert c_u1.delete(f"/alerts/{alerts[0]['id']}").status_code == 200

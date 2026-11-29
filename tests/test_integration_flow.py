from fastapi.testclient import TestClient

from helpers import PRICE_DIR, WISHLIST_DIR, load_service


def test_end_to_end_wishlist_price_drop_and_alert(tmp_path, monkeypatch):
    shared_secret = "shared-hmac-secret-av3"
    prices_db = (tmp_path / "prices.db").as_posix()
    wishlist_db = (tmp_path / "wishlist.db").as_posix()

    ps = load_service(
        PRICE_DIR,
        {
            "DATABASE_URL": f"sqlite:///{prices_db}",
            "INTERNAL_SECRET": shared_secret,
            "WISHLIST_API_URL": "http://wishlist.internal",
        },
        extra_modules=("cheapshark", "notifier"),
    )
    wa = load_service(
        WISHLIST_DIR,
        {
            "DATABASE_URL": f"sqlite:///{wishlist_db}",
            "SECRET_KEY": "session-secret-av3",
            "COOKIE_SECURE": "false",
            "INTERNAL_SECRET": shared_secret,
            "PRICE_SERVICE_URL": "http://prices.internal",
        },
        extra_modules=("controllers", "security", "price_client"),
    )

    ps_client = TestClient(ps.app)
    wa_client = TestClient(wa.app)

    # Conecta transporte HTTP real (assinado com HMAC) entre os dois apps FastAPI em teste
    def bridge_to_price_service(method: str, path: str, payload: dict | None = None):
        import json

        body = json.dumps(payload).encode() if payload is not None else b""
        headers = wa.signing.sign_headers(method, path, body)
        if payload is not None:
            headers["Content-Type"] = "application/json"
        resp = ps_client.request(method, path, content=body or None, headers=headers)
        resp.ok = resp.is_success
        return resp

    monkeypatch.setattr(wa.price_client, "_request", bridge_to_price_service)

    def bridge_wake_wishlist() -> bool:
        return wa_client.get("/").status_code == 200

    def bridge_send_webhook(payload: str) -> tuple[bool, str | None]:
        body = payload.encode()
        headers = {"Content-Type": "application/json", **ps.signing.sign_headers("POST", ps.notifier.WEBHOOK_PATH, body)}
        resp = wa_client.post(ps.notifier.WEBHOOK_PATH, content=body, headers=headers)
        if resp.is_success:
            return True, None
        return False, f"{resp.status_code}: {resp.text}"

    monkeypatch.setattr(ps.notifier, "_wake_wishlist_api", bridge_wake_wishlist)
    monkeypatch.setattr(ps.notifier, "_send", bridge_send_webhook)

    # Mock apenas da API externa CheapShark
    current_deal_price = {"value": "59.99", "savings": "0.0", "dealID": "deal_full"}
    monkeypatch.setattr(
        ps.cheapshark,
        "search_game",
        lambda title: {"gameID": "206516", "steamAppID": "1174180", "external": title},
    )
    monkeypatch.setattr(
        ps.cheapshark,
        "get_games",
        lambda ids: {
            "206516": {
                "cheapestPriceEver": {"price": "12.00"},
                "deals": [
                    {
                        "storeID": "23",
                        "dealID": current_deal_price["dealID"],
                        "price": current_deal_price["value"],
                        "retailPrice": "59.99",
                        "savings": current_deal_price["savings"],
                    }
                ],
            }
        },
    )
    monkeypatch.setattr(ps.cheapshark, "store_name", lambda sid: "GameBillet" if sid else None)

    # 1. Admin cria jogo
    admin_http = TestClient(wa.app)
    admin_http.post("/users", json={"username": "Admin", "email": "admin@av3.com", "password": "123"})
    db = wa.SessionLocal()
    try:
        admin_user = wa.controllers.get_user_by_email(db, "admin@av3.com")
        wa.controllers.update_user_role(db, admin_user, "admin")
    finally:
        db.close()
    admin_http.post("/auth/login", json={"email": "admin@av3.com", "password": "123"})
    game = admin_http.post("/games", json={"title": "Red Dead Redemption 2"}).json()

    # 2. Usuário cria conta, loga e adiciona jogo à wishlist (dispara POST /tracked via HMAC)
    user_http = TestClient(wa.app)
    user_http.post("/users", json={"username": "Victor", "email": "victor@av3.com", "password": "123"})
    user_http.post("/auth/login", json={"email": "victor@av3.com", "password": "123"})
    assert user_http.post("/wishlist", json={"game_id": game["id"]}).status_code == 201

    # 3. GET /wishlist consulta GET /prices?game_ids=... via HMAC e retorna US$ 59.99
    wishlist = user_http.get("/wishlist").json()
    assert len(wishlist) == 1
    assert wishlist[0]["price_status"] == "ok"
    assert wishlist[0]["price"]["current_price"] == 59.99
    assert wishlist[0]["price"]["store"] == "GameBillet"

    # 4. Preço cai na CheapShark -> GitHub Actions dispara POST /check assinado com HMAC
    current_deal_price["value"] = "14.96"
    current_deal_price["savings"] = "75.06"
    current_deal_price["dealID"] = "deal_promo"

    check_headers = ps.signing.sign_headers("POST", "/check", b"")
    check_resp = ps_client.post("/check", headers=check_headers)
    assert check_resp.status_code == 200
    assert check_resp.json()["price_drops"] == 1
    assert check_resp.json()["delivered"] == 1

    # 5. Usuário vê o alerta gerado pelo webhook
    alerts = user_http.get("/alerts").json()
    assert len(alerts) == 1
    assert alerts[0]["old_price"] == 59.99
    assert alerts[0]["new_price"] == 14.96
    assert alerts[0]["store"] == "GameBillet"
    assert alerts[0]["deal_url"] == "https://www.cheapshark.com/redirect?dealID=deal_promo"

    # 6. Segundo /check no mesmo dia não gera alerta duplicado
    check_headers2 = ps.signing.sign_headers("POST", "/check", b"")
    assert ps_client.post("/check", headers=check_headers2).json()["delivered"] == 0
    assert len(user_http.get("/alerts").json()) == 1

import json
from fastapi.testclient import TestClient

from helpers import PRICE_DIR, load_service


def _setup_price_service(tmp_path):
    db_file = (tmp_path / "prices.db").as_posix()
    return load_service(
        PRICE_DIR,
        {
            "DATABASE_URL": f"sqlite:///{db_file}",
            "INTERNAL_SECRET": "internal-test-secret",
            "WISHLIST_API_URL": "http://wishlist.local",
        },
        extra_modules=("cheapshark", "notifier"),
    )


def _signed_headers(signing, method: str, path: str, payload: dict | None = None) -> tuple[bytes | None, dict]:
    body = json.dumps(payload).encode() if payload is not None else b""
    headers = signing.sign_headers(method, path, body)
    if payload is not None:
        headers["Content-Type"] = "application/json"
    return (body or None), headers


def test_health_and_auth_required(tmp_path):
    svc = _setup_price_service(tmp_path)
    client = TestClient(svc.app)

    assert client.get("/").status_code == 200
    assert client.get("/prices?game_ids=1").status_code == 401
    assert client.post("/tracked", json={"game_id": 1, "title": "Hades"}).status_code == 401
    assert client.post("/check").status_code == 401


def test_tracked_prices_history_and_rename(tmp_path, monkeypatch):
    svc = _setup_price_service(tmp_path)
    client = TestClient(svc.app)

    monkeypatch.setattr(
        svc.cheapshark,
        "search_game",
        lambda title: {"gameID": "206516", "steamAppID": "1174180", "external": title},
    )
    monkeypatch.setattr(
        svc.cheapshark,
        "get_games",
        lambda ids: {
            "206516": {
                "cheapestPriceEver": {"price": "12.00", "date": 1700000000},
                "deals": [{"storeID": "23", "dealID": "deal1", "price": "59.99", "retailPrice": "59.99", "savings": "0"}],
            }
        },
    )
    monkeypatch.setattr(svc.cheapshark, "store_name", lambda sid: "GameBillet" if sid else None)

    body, headers = _signed_headers(svc.signing, "POST", "/tracked", {"game_id": 1, "title": "Red Dead Redemption 2"})
    r1 = client.post("/tracked", content=body, headers=headers)
    assert r1.status_code == 201
    assert r1.json()["found"] is True
    assert r1.json()["current_price"] == 59.99
    assert r1.json()["cheapest_ever"] == 12.00

    # Idempotência ao chamar novamente com mesmo título
    body, headers = _signed_headers(svc.signing, "POST", "/tracked", {"game_id": 1, "title": "Red Dead Redemption 2"})
    r2 = client.post("/tracked", content=body, headers=headers)
    assert r2.status_code == 200

    # Consulta em lote e unitária
    _, h_list = _signed_headers(svc.signing, "GET", "/prices?game_ids=1,99")
    r_list = client.get("/prices?game_ids=1,99", headers=h_list)
    assert r_list.status_code == 200
    assert len(r_list.json()) == 1

    _, h_one = _signed_headers(svc.signing, "GET", "/prices/1")
    assert client.get("/prices/1", headers=h_one).json()["store"] == "GameBillet"

    _, h_hist = _signed_headers(svc.signing, "GET", "/prices/1/history")
    assert len(client.get("/prices/1/history", headers=h_hist).json()) == 1

    # Renomear título limpa e rebusca na CheapShark
    monkeypatch.setattr(
        svc.cheapshark,
        "search_game",
        lambda title: {"gameID": "165363", "steamAppID": "367520", "external": title},
    )
    monkeypatch.setattr(
        svc.cheapshark,
        "get_games",
        lambda ids: {
            "165363": {
                "cheapestPriceEver": {"price": "7.49", "date": 1700000000},
                "deals": [{"storeID": "1", "dealID": "deal2", "price": "14.99", "retailPrice": "14.99", "savings": "0"}],
            }
        },
    )
    monkeypatch.setattr(svc.cheapshark, "store_name", lambda sid: "Steam" if sid else None)
    body, headers = _signed_headers(svc.signing, "POST", "/tracked", {"game_id": 1, "title": "Hollow Knight"})
    r_ren = client.post("/tracked", content=body, headers=headers)
    assert r_ren.status_code == 200
    assert r_ren.json()["cheapshark_id"] == "165363"
    assert r_ren.json()["current_price"] == 14.99

    _, h_del = _signed_headers(svc.signing, "DELETE", "/tracked/1")
    assert client.delete("/tracked/1", headers=h_del).status_code == 200
    assert client.delete("/tracked/1", headers=h_del).status_code == 404


def test_check_price_drop_outbox_retry_and_rate_limit(tmp_path, monkeypatch):
    svc = _setup_price_service(tmp_path)
    client = TestClient(svc.app)

    # Cria jogo inicialmente sem cheapshark_id (simulando falha inicial)
    def fail_search(_title):
        raise svc.cheapshark.CheapSharkError("offline")

    monkeypatch.setattr(svc.cheapshark, "search_game", fail_search)
    body, headers = _signed_headers(svc.signing, "POST", "/tracked", {"game_id": 10, "title": "Hades"})
    r_init = client.post("/tracked", content=body, headers=headers)
    assert r_init.status_code == 201
    assert r_init.json()["found"] is False

    # Agora CheapShark responde no 1º /check (define preço inicial = 24.99)
    monkeypatch.setattr(
        svc.cheapshark,
        "search_game",
        lambda title: {"gameID": "222", "steamAppID": "1145360", "external": title},
    )
    monkeypatch.setattr(
        svc.cheapshark,
        "get_games",
        lambda ids: {
            "222": {
                "cheapestPriceEver": {"price": "9.99"},
                "deals": [{"storeID": "1", "dealID": "d1", "price": "24.99", "retailPrice": "24.99", "savings": "0"}],
            }
        },
    )
    monkeypatch.setattr(svc.cheapshark, "store_name", lambda sid: "Steam")

    _, h_check = _signed_headers(svc.signing, "POST", "/check")
    c1 = client.post("/check", headers=h_check).json()
    assert c1["newly_found"] == 1
    assert c1["checked"] == 1
    assert c1["price_drops"] == 0

    # Queda de preço para 12.49, mas Wishlist API fora do ar na primeira tentativa
    monkeypatch.setattr(
        svc.cheapshark,
        "get_games",
        lambda ids: {
            "222": {
                "cheapestPriceEver": {"price": "9.99"},
                "deals": [{"storeID": "1", "dealID": "d2", "price": "12.49", "retailPrice": "24.99", "savings": "50.0"}],
            }
        },
    )
    monkeypatch.setattr(svc.notifier, "_wake_wishlist_api", lambda: False)
    _, h_check2 = _signed_headers(svc.signing, "POST", "/check")
    c2 = client.post("/check", headers=h_check2).json()
    assert c2["price_drops"] == 1
    assert c2["delivered"] == 0
    assert c2["pending"] == 1

    # Na próxima rodada, Wishlist API voltou e o aviso pendente é entregue
    sent_payloads = []
    monkeypatch.setattr(svc.notifier, "_wake_wishlist_api", lambda: True)

    def fake_send(payload: str):
        sent_payloads.append(json.loads(payload))
        return True, None

    monkeypatch.setattr(svc.notifier, "_send", fake_send)
    _, h_check3 = _signed_headers(svc.signing, "POST", "/check")
    c3 = client.post("/check", headers=h_check3).json()
    assert c3["price_drops"] == 0
    assert c3["delivered"] == 1
    assert c3["pending"] == 0
    assert sent_payloads[0]["old_price"] == 24.99
    assert sent_payloads[0]["new_price"] == 12.49

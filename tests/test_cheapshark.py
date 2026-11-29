import requests

from helpers import PRICE_DIR, load_service


def _fake_response(status_code=200, json_data=None, text="", headers=None, json_error=False):
    class FakeResponse:
        def __init__(self):
            self.status_code = status_code
            self.ok = 200 <= status_code < 300
            self.text = text
            self.headers = headers or {}

        def json(self):
            if json_error:
                raise ValueError("invalid json")
            return json_data

    return FakeResponse()


def _load_cs(tmp_path):
    db_file = (tmp_path / "cs.db").as_posix()
    svc = load_service(
        PRICE_DIR,
        {
            "DATABASE_URL": f"sqlite:///{db_file}",
            "INTERNAL_SECRET": "test-secret",
        },
        extra_modules=("cheapshark",),
    )
    svc.cheapshark.clear_stores_cache()
    return svc


def test_search_game_exact_first(tmp_path, monkeypatch):
    cs = _load_cs(tmp_path).cheapshark
    calls = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append((url, params, headers))
        return _fake_response(
            200,
            [
                {"gameID": "206516", "steamAppID": "1174180", "external": "Red Dead Redemption 2", "cheapest": "14.96"}
            ],
        )

    monkeypatch.setattr(cs.requests, "get", fake_get)
    result = cs.search_game("  Red Dead Redemption 2  ")
    assert result["gameID"] == "206516"
    assert len(calls) == 1
    assert calls[0][1] == {"title": "Red Dead Redemption 2", "exact": 1, "limit": 10}
    assert calls[0][2]["User-Agent"] == cs.USER_AGENT


def test_search_game_fallback_normalized_match(tmp_path, monkeypatch):
    cs = _load_cs(tmp_path).cheapshark
    calls = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append(params)
        if params.get("exact") == 1:
            return _fake_response(200, [])
        return _fake_response(
            200,
            [
                {"gameID": "999", "external": "Hollow Knight: Silksong"},
                {"gameID": "165363", "external": "Hollow Knight!"},
            ],
        )

    monkeypatch.setattr(cs.requests, "get", fake_get)
    result = cs.search_game("hollow knight")
    assert result["gameID"] == "165363"
    assert len(calls) == 2


def test_search_game_empty_and_errors(tmp_path, monkeypatch):
    cs = _load_cs(tmp_path).cheapshark
    assert cs.search_game("   ") is None

    monkeypatch.setattr(
        cs.requests,
        "get",
        lambda *a, **kw: _fake_response(429, headers={"Retry-After": "30"}),
    )
    try:
        cs.search_game("Hades")
        assert False, "Esperava RateLimited"
    except cs.RateLimited as exc:
        assert "30s" in str(exc)

    def raise_net(*a, **kw):
        raise requests.ConnectionError("offline")

    monkeypatch.setattr(cs.requests, "get", raise_net)
    try:
        cs.search_game("Hades")
        assert False, "Esperava CheapSharkError"
    except cs.CheapSharkError:
        pass


def test_get_games_batches_dedup_and_empty_list(tmp_path, monkeypatch):
    cs = _load_cs(tmp_path).cheapshark
    assert cs.get_games([]) == {}

    batches = []

    def fake_get(url, params=None, headers=None, timeout=None):
        ids = params["ids"].split(",")
        batches.append(ids)
        if ids == ["999"]:
            return _fake_response(200, [])
        return _fake_response(200, {gid: {"info": {"title": f"Game {gid}"}, "deals": []} for gid in ids})

    monkeypatch.setattr(cs.requests, "get", fake_get)

    many_ids = [str(i) for i in range(1, 31)] + ["1", "2"]
    res = cs.get_games(many_ids)
    assert len(res) == 30
    assert [len(b) for b in batches] == [25, 5]

    assert cs.get_games(["999"]) == {}


def test_store_name_cache_and_fallback(tmp_path, monkeypatch):
    cs = _load_cs(tmp_path).cheapshark
    assert cs.store_name(None) is None

    calls = 0

    def fake_get(url, params=None, headers=None, timeout=None):
        nonlocal calls
        calls += 1
        return _fake_response(200, [{"storeID": "1", "storeName": "Steam"}, {"storeID": "23", "storeName": "GameBillet"}])

    monkeypatch.setattr(cs.requests, "get", fake_get)
    assert cs.store_name("1") == "Steam"
    assert cs.store_name("23") == "GameBillet"
    assert cs.store_name("999") == "Loja 999"
    assert calls == 1  # segunda consulta veio do cache em memória

    cs.clear_stores_cache()
    monkeypatch.setattr(cs.requests, "get", lambda *a, **kw: _fake_response(500, text="erro"))
    assert cs.store_name("1") == "Loja 1"


def test_best_deal_and_deal_url(tmp_path):
    cs = _load_cs(tmp_path).cheapshark
    assert cs.best_deal({"deals": []}) is None
    best = cs.best_deal(
        {
            "deals": [
                {"storeID": "1", "price": "19.99", "dealID": "a"},
                {"storeID": "23", "price": "14.96", "dealID": "b"},
            ]
        }
    )
    assert best["storeID"] == "23"
    assert cs.deal_url("abc%3D") == "https://www.cheapshark.com/redirect?dealID=abc%3D"
    assert cs.deal_url(None) is None

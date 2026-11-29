import asyncio
import time
from starlette.requests import Request
from fastapi import HTTPException

from helpers import PRICE_DIR, WISHLIST_DIR, load_service


def _build_request(method: str, path: str, query: str, body: bytes, headers: dict[str, str]) -> Request:
    raw_headers = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": query.encode(),
        "headers": raw_headers,
    }

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    return Request(scope, receive)


def test_signing_files_are_identical():
    assert (WISHLIST_DIR / "signing.py").read_text(encoding="utf-8") == (PRICE_DIR / "signing.py").read_text(
        encoding="utf-8"
    )


def test_hmac_sign_and_verify_scenarios(tmp_path):
    db_file = (tmp_path / "sig.db").as_posix()
    svc = load_service(
        PRICE_DIR,
        {"DATABASE_URL": f"sqlite:///{db_file}", "INTERNAL_SECRET": "segredo-super-forte"},
    )
    signing = svc.signing

    body = b'{"game_id": 1, "title": "Hades"}'
    headers = signing.sign_headers("POST", "/tracked?x=1", body)
    req = _build_request("POST", "/tracked", "x=1", body, headers)
    asyncio.run(signing.verify_signature(req))

    # Query adulterada
    req_bad_query = _build_request("POST", "/tracked", "x=2", body, headers)
    try:
        asyncio.run(signing.verify_signature(req_bad_query))
        assert False, "Deveria falhar na query adulterada"
    except HTTPException as exc:
        assert exc.status_code == 401

    # Corpo adulterado
    req_bad_body = _build_request("POST", "/tracked", "x=1", b'{"game_id": 99}', headers)
    try:
        asyncio.run(signing.verify_signature(req_bad_body))
        assert False, "Deveria falhar no corpo adulterado"
    except HTTPException as exc:
        assert exc.status_code == 401

    # Timestamp expirado (> 300s)
    old_ts = str(int(time.time()) - 400)
    old_headers = {
        "X-Timestamp": old_ts,
        "X-Signature": signing.compute_signature(old_ts, "POST", "/tracked?x=1", body),
    }
    req_old = _build_request("POST", "/tracked", "x=1", body, old_headers)
    try:
        asyncio.run(signing.verify_signature(req_old))
        assert False, "Deveria falhar no timestamp expirado"
    except HTTPException as exc:
        assert exc.status_code == 401

    # Assinatura ausente
    req_missing = _build_request("POST", "/tracked", "", b"", {})
    try:
        asyncio.run(signing.verify_signature(req_missing))
        assert False, "Deveria falhar sem assinatura"
    except HTTPException as exc:
        assert exc.status_code == 401

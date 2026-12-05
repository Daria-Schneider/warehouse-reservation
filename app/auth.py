import hmac
import re
import secrets

from fastapi import HTTPException, Request

SESSION_COOKIE = "warehouse_session"
LOGIN_CSRF_COOKIE = "warehouse_login_csrf"
SESSION_SECONDS = 8 * 60 * 60


def read_session(request: Request) -> str:
    token = request.cookies.get(SESSION_COOKIE, "")
    return token if re.fullmatch(r"[0-9a-f]{64}", token) else ""


def session_csrf(token: str) -> str:
    return hmac.digest(token.encode("ascii"), b"warehouse-csrf-v1", "sha256").hex() if token else ""


def login_nonce() -> str:
    return secrets.token_hex(32)


def cookie_options(request: Request) -> dict:
    return {"httponly": True, "samesite": "strict", "secure": request.url.scheme == "https"}


async def require_csrf(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin is not None and origin != f"{request.url.scheme}://{request.url.netloc}":
        raise HTTPException(status_code=403, detail="Проверка формы не пройдена")
    if request.url.path == "/login":
        nonce = request.cookies.get(LOGIN_CSRF_COOKIE, "")
        expected = nonce if re.fullmatch(r"[0-9a-f]{64}", nonce) else ""
    else:
        expected = session_csrf(read_session(request))
    supplied = (await request.form()).get("csrf_token")
    if not expected or not isinstance(supplied, str) or not re.fullmatch(r"[0-9a-f]{64}", supplied):
        raise HTTPException(status_code=403, detail="Проверка формы не пройдена")
    if not hmac.compare_digest(expected, supplied):
        raise HTTPException(status_code=403, detail="Проверка формы не пройдена")

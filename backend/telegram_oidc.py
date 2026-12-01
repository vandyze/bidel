"""ورود/ثبت‌نام با OIDC تلگرام (Authorization Code + PKCE).

مرجع: همان جریان پروژهٔ دیرگاه. هویت کاربر با شمارهٔ تأییدشدهٔ تلگرام گره می‌خورد.
"""
import base64
import hashlib
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx
import jwt

DEFAULT_ISSUER = "https://oauth.telegram.org"
SCOPES = "openid profile phone telegram:bot_access"


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def app_url() -> str:
    return _env("APP_URL").rstrip("/")


def client_id() -> str:
    return _env("TELEGRAM_CLIENT_ID")


def client_secret() -> str:
    return _env("TELEGRAM_CLIENT_SECRET")


def issuer() -> str:
    return _env("TELEGRAM_ISSUER", DEFAULT_ISSUER).rstrip("/")


def redirect_uri() -> str:
    return _env("TELEGRAM_REDIRECT_URI")


def bot_username() -> str:
    return _env("TELEGRAM_BOT_USERNAME")


def is_mock() -> bool:
    return _env("TELEGRAM_OIDC_MOCK") == "1"


def is_configured() -> bool:
    return is_mock() or bool(client_id() and client_secret() and redirect_uri())


def random_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def create_pkce() -> tuple[str, str]:
    verifier = random_token(32)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()
    ).rstrip(b"=").decode("ascii")
    return verifier, challenge


def build_authorize_url(state: str, nonce: str, challenge: str, force_web: bool = False) -> str:
    params = {
        "client_id": client_id(),
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "scope": SCOPES,
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        # تلگرام روی دسکتاپ کاربر را به اپ نیتیو نفرستد
        "embed": "1",
    }
    if force_web:
        params["phone_login"] = "1"
    return f"{issuer()}/auth?{urlencode(params)}"


def normalize_phone(raw: str | None) -> str | None:
    """شمارهٔ بین‌المللی تلگرام را به شکل سازگار با بیدل برمی‌گرداند.

    شمارهٔ ایرانی «+98912…» به «0912…» تبدیل می‌شود (همان قالب کاربران فعلی)؛
    بقیهٔ شماره‌ها با «+» نگه داشته می‌شوند.
    """
    if not raw:
        return None
    value = raw.strip().replace(" ", "").replace("-", "")
    # شمارهٔ محلی ایران (۰۹…) را همان‌طور نگه دار
    if re.fullmatch(r"09\d{9}", value):
        return value
    if value.startswith("00"):
        value = "+" + value[2:]
    if not value.startswith("+"):
        value = "+" + value
    digits = value[1:]
    if not digits.isdigit():
        return None
    if digits.startswith("98") and len(digits) == 12 and digits[2] == "9":
        return "0" + digits[2:]
    return value


def _string_claim(value) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def claims_from_payload(payload: dict) -> dict | None:
    raw_id = payload.get("id")
    if raw_id is None:
        return None
    telegram_id = str(raw_id)
    if not telegram_id.isdigit():
        return None
    phone = normalize_phone(_string_claim(payload.get("phone_number")))
    if not phone:
        return None
    if payload.get("phone_number_verified") is not None and payload.get("phone_number_verified") is not True:
        return None
    return {
        "telegram_id": telegram_id,
        "sub": _string_claim(payload.get("sub")),
        "name": _string_claim(payload.get("name")) or "کاربر بیدل",
        "username": _string_claim(payload.get("preferred_username")),
        "phone": phone,
        "picture": _string_claim(payload.get("picture")),
    }


async def exchange_code_for_claims(code: str, verifier: str, nonce: str) -> dict:
    token_endpoint = f"{issuer()}/token"
    basic = base64.b64encode(f"{client_id()}:{client_secret()}".encode("utf-8")).decode("ascii")
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri(),
        "client_id": client_id(),
        "code_verifier": verifier,
    }
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.post(
            token_endpoint,
            data=data,
            headers={"Authorization": f"Basic {basic}"},
        )
    if resp.status_code != 200:
        raise ValueError(f"Telegram token exchange failed ({resp.status_code})")
    body = resp.json()
    id_token = _string_claim(body.get("id_token"))
    if not id_token:
        raise ValueError("Telegram did not return id_token")

    jwks_uri = f"{issuer()}/.well-known/jwks.json"
    jwk_client = jwt.PyJWKClient(jwks_uri, cache_keys=True)
    signing_key = jwk_client.get_signing_key_from_jwt(id_token)
    payload = jwt.decode(
        id_token,
        signing_key.key,
        algorithms=["RS256", "ES256"],
        audience=client_id(),
        issuer=issuer(),
        options={"require": ["exp", "iat"]},
    )
    if payload.get("nonce") is not None and payload.get("nonce") != nonce:
        raise ValueError("Telegram nonce mismatch")
    claims = claims_from_payload(payload)
    if not claims:
        raise ValueError("Telegram token is missing required claims")
    return claims


def mock_claims(phone: str | None, name: str | None, tg_id: str | None) -> dict | None:
    phone = normalize_phone(phone or "09120000000")
    if not phone:
        return None
    telegram_id = tg_id or ("7" + re.sub(r"\D", "", phone)[-9:])
    if not telegram_id.isdigit():
        return None
    return {
        "telegram_id": telegram_id,
        "sub": f"mock-sub-{telegram_id}",
        "name": name or "کاربر تلگرام",
        "username": f"mock_{telegram_id[-6:]}",
        "phone": phone,
        "picture": None,
    }


def new_request_expiry(minutes: int = 10) -> datetime:
    return datetime.now(timezone.utc) + timedelta(minutes=minutes)

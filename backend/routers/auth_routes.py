import asyncio
import base64
import hashlib
import hmac
import html as html_lib
import os
import random
import re
import secrets
import shutil
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import List, Optional
from urllib.parse import quote, urlparse

import httpx
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, field_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import models
import neighbors_index
import soluk
import telegram_oidc
from auth import SECRET_KEY, hash_password, verify_password, create_access_token, decode_access_token, generate_public_id
from neighbors_index import cached_live_neighbors, matched_bayts
from sanitize import sanitize_html
from timeutil import utcnow
from text_utils import normalize, tokenize
from deps import (
    ADMIN_USER_ID, BOT_AGENTS, IRAN_TZ, MAQAM_BY_ID, MAQAM_COLORS, MAQAM_IDS, MAQAM_NEUTRAL,
    PAJVAK_MEDIA_DIR, esc, get_current_user, get_db, require_admin, tehran_today,
    touch_activity, with_og,
)

router = APIRouter()


def user_token(user: models.User) -> str:
    return create_access_token({"sub": user.public_id or str(user.id), "ver": int(user.token_version or 0)})

# --- Telegram Notification ---

async def notify_telegram(msg: str):
    token = os.getenv("TELEGRAM_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return
    try:
        async with httpx.AsyncClient() as client:
            await client.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={"chat_id": chat_id, "text": msg}
            )
    except Exception as e:
        print(f"[telegram] failed: {e}", flush=True)

# ── کاوه‌نگار SMS ──
SMS_IR_API_KEY = os.getenv("SMS_IR_API_KEY", "")
SMS_IR_TEMPLATE_ID = int(os.getenv("SMS_IR_TEMPLATE_ID", "0"))
# در محیط لوکال (backend/.env) کد ثابت است و پیامک ارسال نمی‌شود؛ در پروداکشن متغیر تنظیم نمی‌شود.
OTP_FIXED_CODE = os.getenv("OTP_FIXED_CODE", "").strip()

async def send_sms_otp(phone: str, code: str):
    import sys
    if OTP_FIXED_CODE:
        print(f"[OTP-DEV] {phone} → {code}", flush=True)
        sys.stdout.flush()
        return
    if not SMS_IR_API_KEY:
        print(f"[OTP] {phone} → {code}", flush=True)
        sys.stdout.flush()
        return
    try:
        async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
            resp = await client.post(
                "https://api.sms.ir/v1/send/verify",
                headers={"x-api-key": SMS_IR_API_KEY, "Content-Type": "application/json"},
                json={
                    "mobile": phone.lstrip('0'),
                    "templateId": SMS_IR_TEMPLATE_ID,
                    "parameters": [{"name": "OTP", "value": code}]
                }
            )
    except httpx.HTTPError as exc:
        print(f"[sms] request failed: {type(exc).__name__}: {exc}", flush=True)
        raise HTTPException(status_code=502, detail="ارسال پیامک ناموفق بود؛ دوباره تلاش کنید")
    if resp.status_code >= 400:
        print(f"[sms] send failed: {resp.status_code} {resp.text[:200]}", flush=True)
        raise HTTPException(status_code=502, detail="ارسال پیامک ناموفق بود؛ دوباره تلاش کنید")

def gen_otp() -> str:
    return str(secrets.randbelow(90000) + 10000)

def validate_phone(phone: str) -> bool:
    return bool(re.match(r'^09\d{9}$', phone))


# --- Schemas ---

class SendOTPInput(BaseModel):
    phone: str
    purpose: str  # 'register' | 'login' | 'reset'

class VerifyOTPInput(BaseModel):
    phone: str
    code: str
    purpose: str

class RegisterWithOTPInput(BaseModel):
    name: str
    username: str
    phone: str
    password: str
    otp_token: str  # JWT کوتاه‌مدت که بعد از verify برگشت

class ResetPasswordInput(BaseModel):
    phone: str
    new_password: str
    otp_token: str

class RegisterRequest(BaseModel):
    username: str
    email: str
    password: str

class LoginRequest(BaseModel):
    login_id: str  # username | email | phone
    password: str

class UpdateMeRequest(BaseModel):
    username: Optional[str] = None
    email: Optional[str] = None
    password: Optional[str] = None
    current_password: Optional[str] = None

class TelegramExchangeInput(BaseModel):
    code: str

class UserResponse(BaseModel):
    id: str
    username: str
    email: str
    name: Optional[str] = None
    phone: Optional[str] = None
    password_set: bool = True
    created_at: str
    access_token: Optional[str] = None  # فقط بعد از تغییر رمز پر می‌شود

    class Config:
        from_attributes = True


# --- Routes ---

@router.get("/")
def root():
    return {"message": "سلام از بیدل API"}


@router.post("/auth/send-otp")
async def send_otp(data: SendOTPInput, db: Session = Depends(get_db)):
    if not validate_phone(data.phone):
        raise HTTPException(status_code=400, detail="شماره تلفن معتبر نیست")

    # بررسی rate limit: حداکثر ۵ بار در ۱۰ دقیقه (در حالت لوکال با کد ثابت غیرفعال است)
    if not OTP_FIXED_CODE:
        ten_min_ago = utcnow() - timedelta(minutes=10)
        recent_count = db.query(models.OTPCode).filter(
            models.OTPCode.phone == data.phone,
            models.OTPCode.created_at > ten_min_ago
        ).count()
        if recent_count >= 5:
            raise HTTPException(status_code=429, detail="تعداد درخواست‌های OTP بیش از حد مجاز است")

    # بررسی شرایط خاص purpose
    if data.purpose == "register":
        existing = db.query(models.User).filter(models.User.phone == data.phone).first()
        if existing:
            raise HTTPException(status_code=400, detail="این شماره قبلاً ثبت شده است")
    elif data.purpose in ("login", "reset"):
        user = db.query(models.User).filter(models.User.phone == data.phone).first()
        if not user:
            raise HTTPException(status_code=404, detail="این شماره در سیستم ثبت نشده است")

    db.query(models.OTPCode).filter(
        models.OTPCode.created_at < utcnow() - timedelta(days=1)
    ).delete(synchronize_session=False)

    code = OTP_FIXED_CODE or gen_otp()
    expires = utcnow() + timedelta(minutes=2)
    otp = models.OTPCode(phone=data.phone, code=code, purpose=data.purpose, expires_at=expires)
    db.add(otp)
    db.commit()

    try:
        await send_sms_otp(data.phone, code)
    except HTTPException:
        db.delete(otp)
        db.commit()
        raise
    return {"status": "sent"}


@router.post("/auth/verify-otp")
def verify_otp(data: VerifyOTPInput, db: Session = Depends(get_db)):
    otp = db.query(models.OTPCode).filter(
        models.OTPCode.phone == data.phone,
        models.OTPCode.purpose == data.purpose,
        models.OTPCode.used == False
    ).order_by(models.OTPCode.created_at.desc()).first()

    if not otp:
        raise HTTPException(status_code=400, detail="کد OTP پیدا نشد. دوباره درخواست دهید")
    if utcnow() > otp.expires_at:
        raise HTTPException(status_code=400, detail="کد منقضی شده است")
    if otp.attempts >= 3:
        raise HTTPException(status_code=400, detail="کد باطل شده است. دوباره ارسال کنید")
    if otp.code != data.code:
        otp.attempts += 1
        db.commit()
        remaining = 3 - otp.attempts
        if remaining <= 0:
            raise HTTPException(status_code=400, detail="کد باطل شد؛ دوباره ارسال کنید")
        raise HTTPException(status_code=400, detail=f"کد اشتباه است. {remaining} تلاش باقی مانده")

    otp.used = True
    db.commit()

    otp_token = create_access_token({"sub": data.phone, "purpose": data.purpose}, expires_delta=timedelta(minutes=10))
    return {"otp_token": otp_token}


@router.post("/auth/register", status_code=status.HTTP_201_CREATED)
async def register(data: RegisterWithOTPInput, db: Session = Depends(get_db)):
    # تأیید otp_token
    try:
        payload = decode_access_token(data.otp_token)
        if payload is None or payload.get("purpose") != "register" or payload.get("sub") != data.phone:
            raise HTTPException(status_code=400, detail="توکن نامعتبر")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=400, detail="توکن منقضی یا نامعتبر")

    if not data.name.strip():
        raise HTTPException(status_code=400, detail="نام الزامی است")
    if not data.username.strip():
        raise HTTPException(status_code=400, detail="نام کاربری الزامی است")
    if len(data.password) < 6:
        raise HTTPException(status_code=400, detail="رمز عبور حداقل ۶ کاراکتر")

    existing = db.query(models.User).filter(
        (models.User.username == data.username) | (models.User.phone == data.phone)
    ).first()
    if existing:
        raise HTTPException(status_code=400, detail="نام کاربری یا شماره قبلاً ثبت شده")

    user = models.User(
        name=data.name,
        username=data.username,
        public_id=generate_public_id(),
        email=f"{data.username}@phone.local",
        phone=data.phone,
        hashed_password=hash_password(data.password),
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    await notify_telegram(f"ثبت‌نام جدید: {data.username} | {data.phone}")

    token = user_token(user)
    return {"access_token": token, "token_type": "bearer"}


@router.post("/auth/reset-password")
def reset_password(data: ResetPasswordInput, db: Session = Depends(get_db)):
    try:
        payload = decode_access_token(data.otp_token)
        if payload is None or payload.get("purpose") != "reset" or payload.get("sub") != data.phone:
            raise HTTPException(status_code=400, detail="توکن نامعتبر")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=400, detail="توکن منقضی یا نامعتبر")

    if len(data.new_password) < 6:
        raise HTTPException(status_code=400, detail="رمز عبور حداقل ۶ کاراکتر")

    user = db.query(models.User).filter(models.User.phone == data.phone).first()
    if not user:
        raise HTTPException(status_code=404, detail="کاربر پیدا نشد")

    user.hashed_password = hash_password(data.new_password)
    user.token_version = int(user.token_version or 0) + 1
    db.commit()

    token = user_token(user)
    return {"access_token": token, "token_type": "bearer"}


_LOGIN_FAILS = {}  # (ip, login_id) -> [timestamps]
_LOGIN_MAX = 8
_LOGIN_WINDOW = 600


def _login_throttled(key) -> bool:
    now = time.time()
    hits = [t for t in _LOGIN_FAILS.get(key, []) if now - t < _LOGIN_WINDOW]
    _LOGIN_FAILS[key] = hits
    return len(hits) >= _LOGIN_MAX


@router.post("/auth/login")
def login(body: LoginRequest, request: Request, db: Session = Depends(get_db)):
    ip = request.headers.get("x-real-ip") or (request.client.host if request.client else "")
    key = (ip, body.login_id)
    if _login_throttled(key):
        raise HTTPException(status_code=429, detail="تلاش‌های ناموفق زیاد است؛ چند دقیقه بعد دوباره امتحان کنید")
    user = db.query(models.User).filter(
        (models.User.username == body.login_id) |
        (models.User.email == body.login_id) |
        (models.User.phone == body.login_id)
    ).first()
    if not user or not verify_password(body.password, user.hashed_password):
        _LOGIN_FAILS.setdefault(key, []).append(time.time())
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="اطلاعات ورود اشتباه است")
    _LOGIN_FAILS.pop(key, None)

    token = user_token(user)
    return {"access_token": token, "token_type": "bearer"}


@router.post("/auth/login-otp")
def login_otp(data: VerifyOTPInput, db: Session = Depends(get_db)):
    otp = db.query(models.OTPCode).filter(
        models.OTPCode.phone == data.phone,
        models.OTPCode.purpose == "login",
        models.OTPCode.used == False
    ).order_by(models.OTPCode.created_at.desc()).first()

    if not otp or utcnow() > otp.expires_at:
        raise HTTPException(status_code=400, detail="کد منقضی شده یا پیدا نشد")
    if otp.attempts >= 3:
        raise HTTPException(status_code=400, detail="کد باطل شده است")
    if otp.code != data.code:
        otp.attempts += 1
        db.commit()
        raise HTTPException(status_code=400, detail="کد اشتباه است")

    otp.used = True
    db.commit()

    user = db.query(models.User).filter(models.User.phone == data.phone).first()
    if not user:
        raise HTTPException(status_code=404, detail="کاربر پیدا نشد")

    token = user_token(user)
    return {"access_token": token, "token_type": "bearer"}


# --- Telegram OIDC (login / signup) ---

_OIDC_STATE_COOKIE = "bidel_oidc_state"
_OIDC_NEXT_COOKIE = "bidel_oidc_next"
_TG_START = {}
_TG_START_MAX = 20
_TG_START_WINDOW = 3600


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _tg_start_limited(ip: str) -> bool:
    now = time.time()
    hits = [t for t in _TG_START.get(ip, []) if now - t < _TG_START_WINDOW]
    _TG_START[ip] = hits
    if len(hits) >= _TG_START_MAX:
        return True
    hits.append(now)
    return False


def _is_https(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
    return proto == "https" or request.url.scheme == "https"


def _safe_next_url(raw: str) -> str | None:
    """فقط بازگشت به همان دامنه یا میزبان‌های لوکال/شبکهٔ داخلی مجاز است."""
    if not raw:
        return None
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    host = parsed.hostname
    app_host = (urlparse(telegram_oidc.app_url()).hostname or "").lower()
    if app_host and host.lower() == app_host:
        return raw
    if host in ("localhost", "127.0.0.1"):
        return raw
    if re.match(r"^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)", host):
        return raw
    return None


def _sign_next(value: str) -> str:
    b = base64.urlsafe_b64encode(value.encode("utf-8")).decode("ascii")
    sig = hmac.new(SECRET_KEY.encode("utf-8"), b.encode("ascii"), hashlib.sha256).hexdigest()
    return b + "." + sig


def _verify_next(token: str | None) -> str | None:
    if not token or "." not in token:
        return None
    b, sig = token.rsplit(".", 1)
    expected = hmac.new(SECRET_KEY.encode("utf-8"), b.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        return None
    try:
        return base64.urlsafe_b64decode(b.encode("ascii")).decode("utf-8")
    except Exception:
        return None


def _redirect_base(request: Request | None) -> str:
    if request is not None:
        nxt = _verify_next(request.cookies.get(_OIDC_NEXT_COOKIE))
        if nxt and _safe_next_url(nxt):
            return nxt.rstrip("/")
    return telegram_oidc.app_url()


def _app_redirect(fragment: str, request: Request | None = None) -> RedirectResponse:
    base = (_redirect_base(request) or "").split("#")[0]
    if not base:
        target = "/#" + fragment
    else:
        parsed = urlparse(base)
        is_root = parsed.path in ("", "/")
        target = base.rstrip("/") + ("/" if is_root else "") + "#" + fragment
    return RedirectResponse(target, status_code=status.HTTP_302_FOUND)


def _unique_username(db: Session, claims: dict) -> str:
    base = re.sub(r"[^A-Za-z0-9_.-]", "", claims.get("username") or "")
    if len(base) < 3:
        base = f"tg_{claims['telegram_id']}"
    base = base[:24]
    candidate = base
    i = 1
    while db.query(models.User).filter(models.User.username == candidate).first():
        i += 1
        suffix = f"_{i}"
        candidate = base[: 30 - len(suffix)] + suffix
    return candidate


def _link_telegram(db: Session, user: models.User, claims: dict):
    account = (
        db.query(models.TelegramAccount)
        .filter(models.TelegramAccount.user_id == user.id)
        .first()
    )
    if account:
        account.telegram_id = claims["telegram_id"]
        account.sub = claims.get("sub")
        account.username = claims.get("username")
        account.phone = claims.get("phone")
        account.updated_at = utcnow()
    else:
        db.add(models.TelegramAccount(
            user_id=user.id,
            telegram_id=claims["telegram_id"],
            sub=claims.get("sub"),
            username=claims.get("username"),
            phone=claims.get("phone"),
        ))


def _resolve_telegram_user(db: Session, claims: dict, purpose: str) -> models.User:
    phone = claims["phone"]
    account = (
        db.query(models.TelegramAccount)
        .filter(models.TelegramAccount.telegram_id == claims["telegram_id"])
        .first()
    )
    if account:
        user = db.query(models.User).filter(models.User.id == account.user_id).first()
        if not user:
            raise ValueError("no_account")
        owner = (
            db.query(models.User)
            .filter(models.User.phone == phone, models.User.id != user.id)
            .first()
        )
        if owner:
            raise ValueError("phone_conflict")
        if user.phone != phone:
            user.phone = phone
        _link_telegram(db, user, claims)
        db.flush()
        return user

    user = db.query(models.User).filter(models.User.phone == phone).first()
    if user:
        _link_telegram(db, user, claims)
        db.flush()
        return user

    if purpose != "signup":
        raise ValueError("no_account")

    username = _unique_username(db, claims)
    email = f"tg{claims['telegram_id']}@telegram.local"
    if db.query(models.User).filter(models.User.email == email).first():
        email = f"tg{claims['telegram_id']}.{secrets.token_hex(3)}@telegram.local"
    user = models.User(
        username=username,
        email=email,
        hashed_password=hash_password(secrets.token_urlsafe(32)),
        name=claims.get("name"),
        phone=phone,
        public_id=generate_public_id(),
        password_set=False,
    )
    db.add(user)
    db.flush()
    _link_telegram(db, user, claims)
    db.flush()
    return user


@router.get("/auth/telegram/start")
def telegram_start(
    request: Request,
    purpose: str = Query("login"),
    next: str = Query(""),
    db: Session = Depends(get_db),
):
    purpose = purpose if purpose in ("login", "signup") else "login"
    if not telegram_oidc.is_configured():
        return _app_redirect("tg_error=telegram_unavailable", request)
    ip = _client_ip(request)
    if _tg_start_limited(ip):
        return _app_redirect("tg_error=rate_limited", request)

    state = telegram_oidc.random_token()
    nonce = telegram_oidc.random_token()
    verifier, challenge = telegram_oidc.create_pkce()
    db.add(models.TelegramLoginRequest(
        state=state,
        verifier=verifier,
        nonce=nonce,
        purpose=purpose,
        ip=ip,
        user_agent=request.headers.get("user-agent"),
        expires_at=utcnow() + timedelta(minutes=10),
    ))
    # پاک‌سازی درخواست‌های کهنه
    db.query(models.TelegramLoginRequest).filter(
        models.TelegramLoginRequest.expires_at < utcnow() - timedelta(hours=24)
    ).delete(synchronize_session=False)
    db.commit()

    if telegram_oidc.is_mock():
        sep = "&" if "?" in telegram_oidc.redirect_uri() else "?"
        target = (
            f"{telegram_oidc.redirect_uri()}{sep}state={state}&mock=1"
            f"&mock_phone={request.query_params.get('mock_phone', '09120000000')}"
        )
        resp = RedirectResponse(target, status_code=status.HTTP_302_FOUND)
    else:
        ua = request.headers.get("user-agent", "").lower()
        force_web = not any(x in ua for x in ("android", "iphone", "ipad", "mobile"))
        url = telegram_oidc.build_authorize_url(state, nonce, challenge, force_web=force_web)
        resp = RedirectResponse(url, status_code=status.HTTP_302_FOUND)

    resp.set_cookie(
        _OIDC_STATE_COOKIE, state, max_age=600, httponly=True,
        samesite="lax", secure=_is_https(request), path="/",
    )
    safe_next = _safe_next_url(next)
    if safe_next:
        resp.set_cookie(
            _OIDC_NEXT_COOKIE, _sign_next(safe_next), max_age=600, httponly=True,
            samesite="lax", secure=_is_https(request), path="/",
        )
    else:
        resp.delete_cookie(_OIDC_NEXT_COOKIE, path="/")
    return resp


@router.get("/auth/telegram/callback")
async def telegram_callback(
    request: Request,
    state: str = Query(""),
    code: str = Query(""),
    db: Session = Depends(get_db),
):
    cookie_state = request.cookies.get(_OIDC_STATE_COOKIE)
    if not state or not cookie_state or state != cookie_state:
        return _app_redirect("tg_error=invalid_state", request)

    login_request = (
        db.query(models.TelegramLoginRequest)
        .filter(
            models.TelegramLoginRequest.state == state,
            models.TelegramLoginRequest.consumed_at.is_(None),
            models.TelegramLoginRequest.expires_at > utcnow(),
        )
        .first()
    )
    if not login_request:
        return _app_redirect("tg_error=expired_state", request)

    try:
        if telegram_oidc.is_mock() and request.query_params.get("mock") == "1":
            claims = telegram_oidc.mock_claims(
                request.query_params.get("mock_phone"),
                request.query_params.get("mock_name"),
                request.query_params.get("mock_id"),
            )
        else:
            if request.query_params.get("error") or not code:
                return _app_redirect("tg_error=telegram_denied", request)
            claims = await telegram_oidc.exchange_code_for_claims(
                code, login_request.verifier, login_request.nonce
            )
    except Exception as exc:  # noqa: BLE001
        print(f"[telegram] callback failed: {exc}", flush=True)
        return _app_redirect("tg_error=telegram_failed", request)

    if not claims:
        return _app_redirect("tg_error=missing_phone", request)

    login_request.consumed_at = utcnow()
    try:
        user = _resolve_telegram_user(db, claims, login_request.purpose)
        db.commit()
    except ValueError as exc:
        db.rollback()
        return _app_redirect(f"tg_error={exc}", request)
    except IntegrityError:
        db.rollback()
        return _app_redirect("tg_error=conflict", request)

    login_code = telegram_oidc.random_token(24)
    db.add(models.TelegramLoginCode(
        code=login_code,
        user_id=user.id,
        expires_at=utcnow() + timedelta(minutes=2),
    ))
    db.commit()

    await notify_telegram(
        f"ورود با تلگرام: {user.username}" + (f" | {user.phone}" if user.phone else "")
    )

    resp = _app_redirect(f"tg_code={login_code}", request)
    resp.delete_cookie(_OIDC_STATE_COOKIE, path="/")
    resp.delete_cookie(_OIDC_NEXT_COOKIE, path="/")
    return resp


@router.post("/auth/telegram/exchange")
def telegram_exchange(data: TelegramExchangeInput, db: Session = Depends(get_db)):
    row = (
        db.query(models.TelegramLoginCode)
        .filter(
            models.TelegramLoginCode.code == data.code,
            models.TelegramLoginCode.used_at.is_(None),
            models.TelegramLoginCode.expires_at > utcnow(),
        )
        .first()
    )
    if not row:
        raise HTTPException(status_code=400, detail="کد ورود معتبر یا منقضی است")
    user = db.query(models.User).filter(models.User.id == row.user_id).first()
    if not user:
        raise HTTPException(status_code=401, detail="کاربر پیدا نشد")
    row.used_at = utcnow()
    db.commit()
    return {"access_token": user_token(user), "token_type": "bearer"}


@router.get("/auth/me", response_model=UserResponse)
def me(current_user: models.User = Depends(get_current_user)):
    return UserResponse(
        id=current_user.public_id or str(current_user.id),
        username=current_user.username,
        email=current_user.email,
        name=current_user.name,
        phone=current_user.phone,
        password_set=bool(getattr(current_user, "password_set", True)),
        created_at=current_user.created_at.isoformat(),
    )


@router.put("/auth/me", response_model=UserResponse)
def update_me(
    body: UpdateMeRequest,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    password_changed = False
    if body.username and body.username != current_user.username:
        if db.query(models.User).filter(models.User.username == body.username).first():
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="این نام کاربری قبلاً ثبت شده")
        current_user.username = body.username

    if body.email and body.email != current_user.email:
        if db.query(models.User).filter(models.User.email == body.email).first():
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="این ایمیل قبلاً ثبت شده")
        current_user.email = body.email

    if body.password:
        # کاربرانی که با تلگرام ساخته شده‌اند رمز واقعی ندارند و اولین رمز را بدون رمز فعلی می‌گذارند.
        if getattr(current_user, "password_set", True):
            if not body.current_password or not verify_password(body.current_password, current_user.hashed_password):
                raise HTTPException(status_code=400, detail="رمز عبور فعلی اشتباه است")
        if len(body.password) < 6:
            raise HTTPException(status_code=400, detail="رمز عبور حداقل ۶ کاراکتر")
        current_user.hashed_password = hash_password(body.password)
        current_user.password_set = True
        current_user.token_version = int(current_user.token_version or 0) + 1
        password_changed = True

    db.commit()
    db.refresh(current_user)
    return UserResponse(
        id=current_user.public_id or str(current_user.id),
        username=current_user.username,
        email=current_user.email,
        name=current_user.name,
        phone=current_user.phone,
        password_set=bool(getattr(current_user, "password_set", True)),
        created_at=current_user.created_at.isoformat(),
        access_token=user_token(current_user) if password_changed else None,
    )


@router.post("/auth/logout")
def logout(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    # همهٔ توکن‌های قبلی این کاربر (روی همهٔ دستگاه‌ها) باطل می‌شوند
    current_user.token_version = int(current_user.token_version or 0) + 1
    db.commit()
    return {"message": "خروج موفق"}


@router.post("/auth/refresh")
def refresh(current_user: models.User = Depends(get_current_user)):
    """تمدید نشست: توکن جدید با یک سال اعتبار تازه."""
    return {"access_token": user_token(current_user), "token_type": "bearer"}

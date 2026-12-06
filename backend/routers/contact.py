"""فرم تماس با ما — ذخیره در دیتابیس و ارسال به Slack."""
import asyncio
import os
import time
from typing import Optional

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

import models
from deps import get_current_user_optional, get_db, require_admin
from timeutil import utcnow

router = APIRouter()

SUBJECTS = {
    "suggestion": "پیشنهاد",
    "bug": "گزارش خطا",
    "question": "پرسش",
    "other": "سایر",
}

# rate limit سادهٔ درون‌فرایندی (یک worker)
_RATE = {}
_RATE_MAX = 8
_RATE_WINDOW = 3600


class ContactInput(BaseModel):
    subject: str = "other"
    message: str
    name: Optional[str] = None
    contact: Optional[str] = None
    poem_type: Optional[str] = None
    poem_id: Optional[int] = None
    couplet_index: Optional[int] = None


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _rate_limited(ip: str) -> bool:
    now = time.time()
    hits = [t for t in _RATE.get(ip, []) if now - t < _RATE_WINDOW]
    _RATE[ip] = hits
    if len(hits) >= _RATE_MAX:
        return True
    hits.append(now)
    return False


async def notify_slack(text: str) -> bool:
    url = os.getenv("SLACK_CONTACT_WEBHOOK_URL", "").strip()
    if not url:
        print("[contact] SLACK_CONTACT_WEBHOOK_URL تنظیم نشده؛ پیام فقط ذخیره شد.", flush=True)
        return False
    attempts = 3
    async with httpx.AsyncClient(timeout=8) as client:
        for attempt in range(1, attempts + 1):
            try:
                resp = await client.post(url, json={"text": text})
                if resp.status_code >= 300:
                    raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:300]}")
                return True
            except Exception as exc:  # noqa: BLE001
                print(
                    f"[contact] slack failed (attempt {attempt}/{attempts}): "
                    f"{type(exc).__name__}: {exc!r}",
                    flush=True,
                )
                if attempt < attempts:
                    await asyncio.sleep(2 * attempt)
    return False


@router.post("/contact")
async def submit_contact(
    data: ContactInput,
    request: Request,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: models.User | None = Depends(get_current_user_optional),
):
    subject = (data.subject or "other").strip()
    if subject not in SUBJECTS:
        subject = "other"
    message = (data.message or "").strip()
    if len(message) < 3:
        raise HTTPException(status_code=400, detail="متن پیام خیلی کوتاه است")
    if len(message) > 5000:
        raise HTTPException(status_code=400, detail="متن پیام بیش از حد بلند است")

    ip = _client_ip(request)
    if _rate_limited(ip):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                            detail="تعداد پیام‌ها زیاد است؛ بعداً تلاش کنید")

    item = models.ContactMessage(
        user_id=current_user.id if current_user else None,
        name=(data.name or (current_user.name if current_user else None) or None),
        contact=(data.contact or (current_user.phone if current_user else None) or None),
        subject=subject,
        message=message,
        poem_type=data.poem_type or None,
        poem_id=data.poem_id,
        couplet_index=data.couplet_index,
        created_at=utcnow(),
    )
    db.add(item)
    db.commit()
    db.refresh(item)

    who = item.name or (current_user.username if current_user else "مهمان")
    ref = ""
    if item.poem_type and item.poem_id is not None:
        ref = f" | ارجاع: {item.poem_type} {item.poem_id}"
        if item.couplet_index is not None:
            ref += f" / بیت {item.couplet_index + 1}"
    slack_text = (
        f"📮 پیام تازهٔ تماس بیدلی (#{item.id})\n"
        f"موضوع: {SUBJECTS[subject]}\n"
        f"فرستنده: {who}"
        + (f" | تماس: {item.contact}" if item.contact else "")
        + ref
        + f"\n\n{message}"
    )
    background.add_task(notify_slack, slack_text)

    return {"status": "ok", "id": item.id}


@router.get("/contact")
def list_contacts(
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(require_admin),
):
    rows = (
        db.query(models.ContactMessage)
        .order_by(models.ContactMessage.created_at.desc())
        .limit(limit)
        .all()
    )
    return [
        {
            "id": r.id,
            "user_id": r.user_id,
            "name": r.name,
            "contact": r.contact,
            "subject": r.subject,
            "message": r.message,
            "poem_type": r.poem_type,
            "poem_id": r.poem_id,
            "couplet_index": r.couplet_index,
            "status": r.status,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]

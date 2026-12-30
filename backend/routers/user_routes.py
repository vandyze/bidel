import asyncio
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
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, field_validator
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import models
import moods
import neighbors_index
import soluk
from auth import hash_password, verify_password, create_access_token, decode_access_token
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

# --- Bookmark Schemas ---

class BookmarkRequest(BaseModel):
    poem_type: str
    poem_id: int
    couplet_index: int | None = None

class BookmarkResponse(BaseModel):
    id: int
    poem_type: str
    poem_id: int
    couplet_index: int | None
    created_at: str


# --- Bookmark Routes ---

@router.post("/bookmarks", status_code=status.HTTP_200_OK)
def toggle_bookmark(
    body: BookmarkRequest,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    existing = db.query(models.Bookmark).filter(
        models.Bookmark.user_id == current_user.id,
        models.Bookmark.poem_type == body.poem_type,
        models.Bookmark.poem_id == body.poem_id,
        models.Bookmark.couplet_index == body.couplet_index,
    ).first()

    if existing:
        db.delete(existing)
        db.commit()
        soluk.invalidate(current_user.id)
        return {"action": "removed"}

    bookmark = models.Bookmark(
        user_id=current_user.id,
        poem_type=body.poem_type,
        poem_id=body.poem_id,
        couplet_index=body.couplet_index,
    )
    db.add(bookmark)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return {"action": "added"}
    db.refresh(bookmark)
    touch_activity(db, current_user.id)
    soluk.invalidate(current_user.id)
    return {"action": "added", "id": bookmark.id}


@router.delete("/bookmarks/{poem_type}/{poem_id}/{couplet_index}", status_code=status.HTTP_204_NO_CONTENT)
def delete_bookmark(
    poem_type: str,
    poem_id: int,
    couplet_index: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    bookmark = db.query(models.Bookmark).filter(
        models.Bookmark.user_id == current_user.id,
        models.Bookmark.poem_type == poem_type,
        models.Bookmark.poem_id == poem_id,
        models.Bookmark.couplet_index == couplet_index,
    ).first()
    if not bookmark:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="بوکمارک یافت نشد")
    db.delete(bookmark)
    db.commit()
    soluk.invalidate(current_user.id)


@router.get("/bookmarks", response_model=list[BookmarkResponse])
def get_bookmarks(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    bookmarks = db.query(models.Bookmark).filter(models.Bookmark.user_id == current_user.id).order_by(models.Bookmark.created_at.desc()).all()
    return [
        BookmarkResponse(
            id=b.id,
            poem_type=b.poem_type,
            poem_id=b.poem_id,
            couplet_index=b.couplet_index,
            created_at=b.created_at.isoformat(),
        )
        for b in bookmarks
    ]


# --- Note Schemas ---

class NoteRequest(BaseModel):
    poem_type: str
    poem_id: int
    couplet_index: int | None = None
    text: str

class NoteResponse(BaseModel):
    id: int
    poem_type: str
    poem_id: int
    couplet_index: int | None
    text: str
    created_at: str


# --- Note Routes ---

@router.post("/notes", status_code=status.HTTP_200_OK)
def upsert_note(
    body: NoteRequest,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    existing = db.query(models.Note).filter(
        models.Note.user_id == current_user.id,
        models.Note.poem_type == body.poem_type,
        models.Note.poem_id == body.poem_id,
        models.Note.couplet_index == body.couplet_index,
    ).first()

    if existing:
        existing.text = body.text
        db.commit()
        db.refresh(existing)
        soluk.invalidate(current_user.id)
        return {"action": "updated", "id": existing.id}

    note = models.Note(
        user_id=current_user.id,
        poem_type=body.poem_type,
        poem_id=body.poem_id,
        couplet_index=body.couplet_index,
        text=body.text,
    )
    db.add(note)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="یادداشت هم‌زمان ثبت شد؛ دوباره تلاش کنید")
    db.refresh(note)
    touch_activity(db, current_user.id)
    soluk.invalidate(current_user.id)
    return {"action": "created", "id": note.id}


@router.delete("/notes/{poem_type}/{poem_id}/{couplet_index}", status_code=status.HTTP_204_NO_CONTENT)
def delete_note(
    poem_type: str,
    poem_id: int,
    couplet_index: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    note = db.query(models.Note).filter(
        models.Note.user_id == current_user.id,
        models.Note.poem_type == poem_type,
        models.Note.poem_id == poem_id,
        models.Note.couplet_index == couplet_index,
    ).first()
    if not note:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="یادداشت یافت نشد")
    db.delete(note)
    db.commit()
    soluk.invalidate(current_user.id)


@router.get("/notes", response_model=list[NoteResponse])
def get_notes(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    notes = db.query(models.Note).filter(models.Note.user_id == current_user.id).order_by(models.Note.created_at.desc()).all()
    return [
        NoteResponse(
            id=n.id,
            poem_type=n.poem_type,
            poem_id=n.poem_id,
            couplet_index=n.couplet_index,
            text=n.text,
            created_at=n.created_at.isoformat(),
        )
        for n in notes
    ]


# --- History Routes ---

@router.post("/history/ghazal/{number}")
def record_ghazal_view(
    number: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    ghazal = db.query(models.Ghazal).filter(models.Ghazal.number == number).first()
    if not ghazal:
        raise HTTPException(status_code=404, detail="Ghazal not found")
    view = db.query(models.GhazalView).filter(
        models.GhazalView.user_id == current_user.id,
        models.GhazalView.ghazal_id == ghazal.id,
    ).first()
    now = utcnow()
    today = tehran_today()

    # ثبت رویداد بازدید برای صفحهٔ تاریخچه (با پنجرهٔ dedupe تا رفرش‌های پیاپی شمرده نشوند)
    dedupe = int(os.getenv("VISIT_DEDUPE_SECONDS", "300"))
    last_visit = (
        db.query(models.GhazalVisit)
        .filter(
            models.GhazalVisit.user_id == current_user.id,
            models.GhazalVisit.ghazal_id == ghazal.id,
        )
        .order_by(models.GhazalVisit.visited_at.desc())
        .first()
    )
    if last_visit is None or (now - last_visit.visited_at).total_seconds() >= dedupe:
        db.add(models.GhazalVisit(user_id=current_user.id, ghazal_id=ghazal.id, visited_at=now))

    if view:
        if view.last_viewed_at.replace(tzinfo=timezone.utc).astimezone(IRAN_TZ).date() < today:
            view.view_count += 1
        view.last_viewed_at = now
    else:
        view = models.GhazalView(user_id=current_user.id, ghazal_id=ghazal.id,
                                 last_viewed_at=now)
        db.add(view)
    db.commit()
    touch_activity(db, current_user.id)
    soluk.invalidate(current_user.id)
    return {"view_count": view.view_count, "last_viewed_at": view.last_viewed_at}


@router.post("/history/ghazal/{number}/finish")
def finish_ghazal(
    number: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """غزل تا بیت آخر خوانده شد؛ فقط بار نخست در راه سلوک شمرده می‌شود."""
    ghazal = db.query(models.Ghazal).filter(models.Ghazal.number == number).first()
    if not ghazal:
        raise HTTPException(status_code=404, detail="Ghazal not found")
    view = db.query(models.GhazalView).filter_by(
        user_id=current_user.id, ghazal_id=ghazal.id).first()
    now = utcnow()
    if view is None:
        view = models.GhazalView(user_id=current_user.id, ghazal_id=ghazal.id, last_viewed_at=now)
        db.add(view)
    first_time = view.finished_at is None
    if first_time:
        view.finished_at = now
        db.commit()
        soluk.invalidate(current_user.id)
    return {"first_time": first_time}


@router.get("/history/ghazal/{number}")
def get_ghazal_view(
    number: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    ghazal = db.query(models.Ghazal).filter(models.Ghazal.number == number).first()
    if not ghazal:
        raise HTTPException(status_code=404, detail="Ghazal not found")
    view = db.query(models.GhazalView).filter(
        models.GhazalView.user_id == current_user.id,
        models.GhazalView.ghazal_id == ghazal.id,
    ).first()
    if not view:
        return None
    return {"view_count": view.view_count, "last_viewed_at": view.last_viewed_at}


@router.get("/history/ghazals")
def get_ghazal_history(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    views = (
        db.query(models.GhazalView, models.Ghazal)
        .join(models.Ghazal, models.GhazalView.ghazal_id == models.Ghazal.id)
        .filter(models.GhazalView.user_id == current_user.id)
        .order_by(models.GhazalView.last_viewed_at.desc())
        .all()
    )
    return [
        {
            "ghazal_number": ghazal.number,
            "ghazal_title": ghazal.title,
            "view_count": view.view_count,
            "last_viewed_at": view.last_viewed_at,
        }
        for view, ghazal in views
    ]


def _iso(dt):
    return dt.isoformat() if dt else None


@router.get("/history/summary")
def history_summary(
    sort: str = Query("new", pattern="^(new|views)$"),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """خلاصهٔ تاریخچهٔ خواندن برای صفحهٔ کلی (جدیدترین یا پربازدیدترین)."""
    rows = (
        db.query(
            models.GhazalVisit.ghazal_id,
            func.count(models.GhazalVisit.id),
            func.min(models.GhazalVisit.visited_at),
            func.max(models.GhazalVisit.visited_at),
        )
        .filter(models.GhazalVisit.user_id == current_user.id)
        .group_by(models.GhazalVisit.ghazal_id)
        .all()
    )
    by_id = {
        gid: {"count": cnt, "first": first, "last": last}
        for gid, cnt, first, last in rows
    }

    # سازگاری با بازدیدهای قدیمی که فقط aggregate دارند
    legacy = (
        db.query(models.GhazalView)
        .filter(models.GhazalView.user_id == current_user.id)
        .all()
    )
    for v in legacy:
        if v.ghazal_id in by_id:
            continue
        by_id[v.ghazal_id] = {
            "count": v.view_count or 1,
            "first": v.last_viewed_at,
            "last": v.last_viewed_at,
        }

    if not by_id:
        return {"items": [], "total_ghazals": 0, "total_visits": 0}

    ghazals = {
        g.id: g
        for g in db.query(models.Ghazal).filter(models.Ghazal.id.in_(list(by_id))).all()
    }
    items = []
    for gid, agg in by_id.items():
        g = ghazals.get(gid)
        if not g:
            continue
        first_couplet = g.couplets[0] if g.couplets else []
        items.append({
            "ghazal_number": g.number,
            "ghazal_title": g.title,
            "first_couplet": first_couplet,
            "view_count": agg["count"],
            "first_visited_at": _iso(agg["first"]),
            "last_visited_at": _iso(agg["last"]),
        })

    if sort == "views":
        items.sort(key=lambda x: (x["view_count"], x["last_visited_at"] or ""), reverse=True)
    else:
        items.sort(key=lambda x: x["last_visited_at"] or "", reverse=True)

    return {
        "items": items,
        "total_ghazals": len(items),
        "total_visits": sum(x["view_count"] for x in items),
    }


@router.get("/history/ghazal/{number}/visits")
def get_ghazal_visits(
    number: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """همهٔ بازدیدهای یک غزل با تاریخ و ساعت."""
    ghazal = db.query(models.Ghazal).filter(models.Ghazal.number == number).first()
    if not ghazal:
        raise HTTPException(status_code=404, detail="Ghazal not found")

    visits = [
        r.visited_at
        for r in db.query(models.GhazalVisit)
        .filter(
            models.GhazalVisit.user_id == current_user.id,
            models.GhazalVisit.ghazal_id == ghazal.id,
        )
        .order_by(models.GhazalVisit.visited_at.desc())
        .all()
    ]
    if not visits:
        view = (
            db.query(models.GhazalView)
            .filter(
                models.GhazalView.user_id == current_user.id,
                models.GhazalView.ghazal_id == ghazal.id,
            )
            .first()
        )
        if view:
            visits = [view.last_viewed_at] * max(1, int(view.view_count or 1))
    first = min(visits) if visits else None
    last = max(visits) if visits else None
    return {
        "ghazal_number": ghazal.number,
        "ghazal_title": ghazal.title,
        "count": len(visits),
        "first_visited_at": _iso(first),
        "last_visited_at": _iso(last),
        "visits": [_iso(v) for v in visits],
    }


# --- Profile / Soluk Routes ---

@router.get("/profile/soluk")
def get_soluk(db: Session = Depends(get_db),
              current_user: models.User = Depends(get_current_user)):
    return soluk.get_profile(db, current_user.id)


@router.get("/profile/soluk/path")
def get_soluk_path(db: Session = Depends(get_db),
                   current_user: models.User = Depends(get_current_user)):
    """جای کاربر در راه هفت وادی (شمار غزل‌های تا آخر خوانده) و حال‌وهوای خوانده‌هایش."""
    read = [
        r[0] for r in db.query(models.Ghazal.number)
        .join(models.GhazalView, models.GhazalView.ghazal_id == models.Ghazal.id)
        .filter(models.GhazalView.user_id == current_user.id,
                models.GhazalView.finished_at.isnot(None))
        .order_by(models.GhazalView.finished_at.desc())
        .all()
    ]
    done = set(read)
    fresh = [r[0] for r in db.query(models.Ghazal.number).all() if r[0] not in done]
    return {
        "read": len(read),
        "next": random.choice(fresh) if fresh else 1,
        "taste": moods.taste(db, read),
    }


@router.get("/profile/soluk/maqam/{maqam_id}")
def get_soluk_maqam(
    maqam_id: str,
    limit: int = Query(6, ge=1, le=50),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    payload = soluk.maqam_couplets(db, current_user.id, maqam_id, limit, offset)
    if payload is None:
        raise HTTPException(status_code=404, detail="مقام یافت نشد")
    return payload

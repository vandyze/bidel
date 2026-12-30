import asyncio
import html as html_lib
import json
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
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import models
import neighbors_index
import recitation
import moods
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

# --- Poem Routes ---

@router.get("/poems/ghazals")
def list_ghazals(db: Session = Depends(get_db)):
    ghazals = db.query(models.Ghazal).order_by(models.Ghazal.number).all()
    return [
        {"number": g.number, "title": g.title, "first_couplet": g.couplets[0] if g.couplets else []}
        for g in ghazals
    ]


@router.get("/poems/terjees")
def list_terjees(db: Session = Depends(get_db)):
    bands = db.query(models.Terjee).order_by(models.Terjee.number).all()
    return [
        {"number": b.number, "first_couplet": b.couplets[0] if b.couplets else []}
        for b in bands
    ]


@router.get("/poems/ghazal/random")
def random_ghazal(db: Session = Depends(get_db)):
    count = db.query(models.Ghazal).count()
    if not count:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="داده‌ای یافت نشد")
    ghazal = db.query(models.Ghazal).offset(random.randint(0, count - 1)).first()
    return {"number": ghazal.number, "title": ghazal.title, "couplets": ghazal.couplets, "vazn": ghazal.vazn}


@router.get("/poems/ghazal/{number}")
def get_ghazal(number: int, db: Session = Depends(get_db)):
    ghazal = db.query(models.Ghazal).filter(models.Ghazal.number == number).first()
    if not ghazal:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="غزل یافت نشد")
    return {"number": ghazal.number, "title": ghazal.title, "couplets": ghazal.couplets, "vazn": ghazal.vazn}


@router.get("/poems/terjee/{number}")
def get_terjee(number: int, db: Session = Depends(get_db)):
    band = db.query(models.Terjee).filter(models.Terjee.number == number).first()
    if not band:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="بند یافت نشد")
    return {"number": band.number, "couplets": band.couplets}


@router.get("/poems/ghazal/{number}/recitation")
def get_ghazal_recitation(
    number: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """زمان‌بندی و URL امضاشدهٔ روخوانی؛ فقط برای کاربران واردشده."""
    audio = (
        db.query(models.GhazalAudio)
        .filter(models.GhazalAudio.ghazal_number == number)
        .first()
    )
    if not audio:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="روخوانی این غزل موجود نیست")
    return {
        "number": number,
        "audio": recitation.signed_audio_url(number),
        "duration": audio.duration,
        "beyts": audio.beyts,
    }


@router.get("/recitation/{filename}")
def serve_recitation(filename: str, request: Request, e: str = Query(""), s: str = Query("")):
    """سرو فایل صوتی با URL امضاشده + پشتیبانی Range برای seek."""
    if not recitation.verify_audio_request(filename, e, s):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="لینک صدا معتبر یا منقضی است")
    path = recitation.RECITATION_DIR / filename
    if not path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="فایل صدا یافت نشد")

    file_size = path.stat().st_size
    range_header = request.headers.get("range")
    base_headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, max-age=3600",
    }

    if range_header:
        m = re.match(r"bytes=(\d*)-(\d*)", range_header.strip())
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else file_size - 1
            else:
                suffix = int(m.group(2))
                start = max(0, file_size - suffix)
                end = file_size - 1
            end = min(end, file_size - 1)
            if start > end or start >= file_size:
                return Response(
                    status_code=status.HTTP_416_REQUESTED_RANGE_NOT_SATISFIABLE,
                    headers={"Content-Range": f"bytes */{file_size}"},
                )
            length = end - start + 1
            with open(path, "rb") as f:
                f.seek(start)
                data = f.read(length)
            base_headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"
            base_headers["Content-Length"] = str(length)
            return Response(content=data, status_code=206, media_type="audio/ogg", headers=base_headers)

    base_headers["Content-Length"] = str(file_size)
    return Response(content=path.read_bytes(), media_type="audio/ogg", headers=base_headers)


_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _plain_text(source: str) -> str:
    """متن خالص از محتوای HTML خوانش‌ها، برای جست‌وجو و ساخت snippet."""
    text = _HTML_TAG_RE.sub(" ", source or "")
    text = html_lib.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _snippet_around(text: str, q: str, idx: int, pad: int = 40) -> str:
    start = max(0, idx - pad)
    end = min(len(text), idx + len(q) + pad)
    out = text[start:end]
    if start > 0:
        out = "…" + out
    if end < len(text):
        out = out + "…"
    return out


_POEM_CACHE = {"g": (0.0, []), "t": (0.0, []), "m": (0.0, [])}
_POEM_CACHE_TTL = 600


class _PoemRow:
    __slots__ = ("number", "title", "couplets")

    def __init__(self, number, title, couplets):
        self.number, self.title, self.couplets = number, title, couplets


def _cached_poems(kind, loader):
    ts, rows = _POEM_CACHE[kind]
    now = time.time()
    if rows and now - ts < _POEM_CACHE_TTL:
        return rows
    rows = loader()
    _POEM_CACHE[kind] = (now, rows)
    return rows


def _all_ghazals(db):
    return _cached_poems("g", lambda: [
        _PoemRow(g.number, g.title, g.couplets or [])
        for g in db.query(models.Ghazal).order_by(models.Ghazal.number).all()])


def _all_terjees(db):
    return _cached_poems("t", lambda: [
        _PoemRow(t.number, None, t.couplets or [])
        for t in db.query(models.Terjee).order_by(models.Terjee.number).all()])


def _mohit_title(section):
    """عنوان خوانا؛ «حکایت»ها هم‌نام‌اند و با مصرع اولشان از هم جدا می‌شوند."""
    if section.type == "story" and section.couplets:
        return f"{section.title}: {section.couplets[0][0]}"
    return section.title


def _all_mohit(db):
    return _cached_poems("m", lambda: [
        {"number": s.number, "title": _mohit_title(s), "part": s.part or "",
         "couplets": s.couplets or [], "plain": _plain_text(s.content or "")}
        for s in db.query(models.MohitAzam).order_by(models.MohitAzam.number).all()])


_KHANESH_CACHE = {"t": 0.0, "rows": []}
_KHANESH_CACHE_TTL = 300


def invalidate_khanesh_cache():
    """کش متن خالص خوانش‌ها را باطل می‌کند (بعد از ساخت/ویرایش/حذف خوانش)."""
    _KHANESH_CACHE["t"] = 0.0
    _KHANESH_CACHE["rows"] = []


def _khanesh_search_rows(db):
    """متن خالص خوانش‌ها یک‌بار محاسبه و کش می‌شود تا هر جست‌وجو HTML همهٔ مقالات را دوباره پاک نکند."""
    now = time.time()
    if _KHANESH_CACHE["rows"] and now - _KHANESH_CACHE["t"] < _KHANESH_CACHE_TTL:
        return _KHANESH_CACHE["rows"]
    items = (
        db.query(models.Khanesh)
        .order_by(models.Khanesh.published_at.desc().nullslast(), models.Khanesh.created_at.desc())
        .all()
    )
    rows = [
        {
            "slug": k.slug,
            "title": k.title or "",
            "terjee_number": k.terjee_number,
            "instructor": k.instructor,
            "tags": k.tags or [],
            "plain": _plain_text(k.content),
            "published_at": k.published_at.isoformat() if k.published_at else None,
        }
        for k in items
    ]
    _KHANESH_CACHE["t"] = now
    _KHANESH_CACHE["rows"] = rows
    return rows


@router.get("/poems/search")
def search_poems(
    q: str = Query(..., min_length=2),
    type: str = Query("g", pattern="^(g|t|z|kh|c|m)$"),
    db: Session = Depends(get_db),
):
    results = []
    q = q.replace("ي", "ی").replace("ك", "ک").strip()
    if len(q) < 2:
        return {"query": q, "count": 0, "results": []}
    if type == "g":
        ghazals = _all_ghazals(db)
        for ghazal in ghazals:
            matched = [
                {"couplet_index": ci, "couplet": c}
                for ci, c in enumerate(ghazal.couplets)
                if any(q in hemistich for hemistich in c)
            ]
            if matched:
                results.append({
                    "type": "g",
                    "number": ghazal.number,
                    "title": ghazal.title,
                    "matches": matched,
                })
    elif type == "t":
        bands = _all_terjees(db)
        for band in bands:
            matched = [
                {"couplet_index": ci, "couplet": c}
                for ci, c in enumerate(band.couplets)
                if any(q in hemistich for hemistich in c)
            ]
            if matched:
                results.append({
                    "type": "t",
                    "number": band.number,
                    "matches": matched,
                })
    elif type == "kh":
        # خوانش‌ها: عنوان، برچسب‌ها و متن خالص (کش‌شده) جست‌وجو می‌شود.
        for k in _khanesh_search_rows(db):
            plain = k["plain"]
            title = k["title"]
            tags = k["tags"]
            idx = plain.find(q)
            in_title = q in title
            in_tags = any(q in str(t) for t in tags)
            if idx == -1 and not in_title and not in_tags:
                continue
            if idx != -1:
                snippet = _snippet_around(plain, q, idx)
            else:
                snippet = plain[:90] + ("…" if len(plain) > 90 else "")
            results.append({
                "type": "kh",
                "slug": k["slug"],
                "title": title,
                "terjee_number": k["terjee_number"],
                "instructor": k["instructor"],
                "tags": tags,
                "snippet": snippet,
                "count": plain.count(q),
                "published_at": k["published_at"],
            })
    elif type == "c":
        # چهار عنصر: عنوان، بخش و متن خالص جست‌وجو می‌شود.
        sections = (
            db.query(models.ChaharOnsor)
            .filter(models.ChaharOnsor.content.isnot(None))
            .order_by(models.ChaharOnsor.number)
            .all()
        )
        for section in sections:
            plain = _plain_text(section.content)
            title = section.title or ""
            part = section.part or ""
            idx = plain.find(q)
            in_meta = q in title or q in part
            if idx == -1 and not in_meta:
                continue
            if idx != -1:
                snippet = _snippet_around(plain, q, idx)
            else:
                snippet = plain[:90] + ("…" if len(plain) > 90 else "")
            results.append({
                "type": "c",
                "number": section.number,
                "title": title,
                "part": part,
                "snippet": snippet,
                "count": plain.count(q) + title.count(q) + part.count(q),
            })
    elif type == "m":
        # محیط اعظم: بیت‌به‌بیت مثل غزل؛ دیباچه نثر است و قطعه‌ای از متنش می‌آید.
        for section in _all_mohit(db):
            matched = [
                {"couplet_index": ci, "couplet": c}
                for ci, c in enumerate(section["couplets"])
                if any(q in hemistich for hemistich in c)
            ]
            idx = section["plain"].find(q)
            if not matched and idx == -1 and q not in section["title"]:
                continue
            results.append({
                "type": "m",
                "number": section["number"],
                "title": section["title"],
                "part": section["part"],
                "matches": matched,
                "snippet": _snippet_around(section["plain"], q, idx) if idx != -1 else "",
            })
    else:
        sections = db.query(models.Zand).filter(models.Zand.content.isnot(None)).all()
        for section in sections:
            content = section.content or ""
            idx = content.find(q)
            if idx == -1:
                continue
            start = max(0, idx - 40)
            end = min(len(content), idx + len(q) + 40)
            snippet = content[start:end].replace("\n", " ")
            if start > 0:
                snippet = "…" + snippet
            if end < len(content):
                snippet = snippet + "…"
            results.append({
                "type": "z",
                "number": section.number,
                "title": section.title,
                "snippet": snippet,
                "count": content.count(q),
            })
    return {"query": q, "count": len(results), "results": results}


@router.get("/poems/zand")
def list_zand(db: Session = Depends(get_db)):
    sections = db.query(models.Zand).order_by(models.Zand.number).all()
    return [
        {"number": z.number, "title": z.title, "type": z.type, "has_content": bool(z.content)}
        for z in sections
    ]


@router.get("/poems/zand/{number}")
def get_zand(number: int, db: Session = Depends(get_db)):
    section = db.query(models.Zand).filter(models.Zand.number == number).first()
    if not section:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="بخش یافت نشد")
    return {"number": section.number, "title": section.title, "type": section.type, "content": section.content}


@router.get("/poems/chahar")
def list_chahar(db: Session = Depends(get_db)):
    sections = db.query(models.ChaharOnsor).order_by(models.ChaharOnsor.number).all()
    return [
        {"number": s.number, "title": s.title, "part": s.part,
         "type": s.type, "has_content": bool(s.content)}
        for s in sections
    ]


@router.get("/poems/chahar/html", include_in_schema=False)
def get_chahar_list_html(request: Request, preview: int = 0, db: Session = Depends(get_db)):
    ua = request.headers.get("user-agent", "").lower()
    if not preview and not any(b in ua for b in BOT_AGENTS):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

    sections = db.query(models.ChaharOnsor).order_by(models.ChaharOnsor.number).all()
    if not sections:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="کتاب یافت نشد")

    grouped = []
    current = object()
    for s in sections:
        part = s.part or ""
        if part != current:
            grouped.append((part, []))
            current = part
        grouped[-1][1].append(s)

    list_html = ""
    for part, items in grouped:
        if part:
            list_html += f"<h2>{esc(part)}</h2>\n"
        list_html += "<ul>\n"
        for s in items:
            list_html += f'<li><a href="/chahar/{s.number}">{esc(s.title)}</a></li>\n'
        list_html += "</ul>\n"

    description = "بازنویسی خودزندگینامهٔ بیدل دهلوی (چهار عنصر) به فارسی امروز؛ ۱۶۳ فصل، از دیباچه تا پایان عنصر چهارم."
    jsonld = {
        "@context": "https://schema.org",
        "@type": "Book",
        "name": "چهار عنصر",
        "alternateName": "خودزندگینامهٔ بیدل دهلوی",
        "author": {"@type": "Person", "name": "بیدل دهلوی",
                   "sameAs": ["https://fa.wikipedia.org/wiki/%D8%A8%DB%8C%D8%AF%D9%84_%D8%AF%D9%87%D9%84%D9%88%DB%8C",
                              "https://www.wikidata.org/wiki/Q2355593"]},
        "inLanguage": "fa",
        "url": "https://bideli.ir/chahar",
        "description": description,
    }

    html = f"""<!DOCTYPE html>
<html lang="fa" dir="rtl">
<head>
<meta charset="UTF-8">
<title>چهار عنصر — خودزندگینامهٔ بیدل دهلوی | دیوان بیدل</title>
<meta name="description" content="{esc(description)}">
<link rel="canonical" href="https://bideli.ir/chahar">
<meta name="viewport" content="width=device-width, initial-scale=1">
<script type="application/ld+json">
{json.dumps(jsonld, ensure_ascii=False)}
</script>
<style>
  body{{font-family:serif;max-width:720px;margin:2rem auto;padding:0 1rem;direction:rtl;line-height:2}}
  h1{{font-size:1.8rem;margin-bottom:0.3rem}}
  h2{{font-size:1.2rem;margin-top:1.6rem;border-bottom:1px solid #ddd;padding-bottom:0.3rem}}
  ul{{padding-right:1.2rem}}
  li{{margin:0.3rem 0}}
  a{{color:#5a7048;text-decoration:none}}
  a:hover{{text-decoration:underline}}
  .meta{{color:#777;font-size:0.9rem;margin-bottom:1.4rem}}
  .back{{display:block;margin-top:2rem;color:#5a7048}}
</style>
</head>
<body>
<h1>چهار عنصر</h1>
<div class="meta">خودزندگینامهٔ بیدل دهلوی · بازنویسی به فارسی امروز · {len(sections)} فصل</div>
<main>
{list_html}</main>
<a class="back" href="https://bideli.ir/chahar">مشاهده در سایت بیدلی ←</a>
</body>
</html>"""

    return HTMLResponse(content=with_og(html))


@router.get("/poems/chahar/{number}/html", include_in_schema=False)
def get_chahar_html(number: int, request: Request, preview: int = 0, db: Session = Depends(get_db)):
    ua = request.headers.get("user-agent", "").lower()
    if not preview and not any(b in ua for b in BOT_AGENTS):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

    section = db.query(models.ChaharOnsor).filter(models.ChaharOnsor.number == number).first()
    if not section:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="بخش یافت نشد")

    content = section.content or ""
    description = re.sub(r"<[^>]+>", " ", content)
    description = re.sub(r"\s+", " ", description).strip()[:160]
    part = section.part or ""
    title = (f"{section.title} — چهار عنصر | دیوان بیدل دهلوی")
    canonical = f"https://bideli.ir/chahar/{number}"
    jsonld = {
        "@context": "https://schema.org",
        "@type": "Chapter",
        "name": section.title,
        "isPartOf": {"@type": "Book", "name": "چهار عنصر", "url": "https://bideli.ir/chahar"},
        "author": {"@type": "Person", "name": "بیدل دهلوی"},
        "inLanguage": "fa",
        "url": canonical,
    }

    html = f"""<!DOCTYPE html>
<html lang="fa" dir="rtl">
<head>
<meta charset="UTF-8">
<title>{esc(title)}</title>
<meta name="description" content="{esc(description)}">
<link rel="canonical" href="{canonical}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<script type="application/ld+json">
{json.dumps(jsonld, ensure_ascii=False)}
</script>
<style>
  body{{font-family:serif;max-width:720px;margin:2rem auto;padding:0 1rem;direction:rtl;line-height:2}}
  h1{{font-size:1.8rem;margin-bottom:0.3rem}}
  .meta{{color:#777;font-size:0.9rem;margin-bottom:1.4rem}}
  .content p{{margin-bottom:0.9rem}}
  .content h3{{font-size:1.2rem;margin:1.4rem 0 0.6rem}}
  .content h4{{font-size:1.05rem;margin:1.2rem 0 0.5rem;color:#5a7048}}
  .content h5{{font-size:1rem;margin:1rem 0 0.4rem;color:#5a7048}}
  .content blockquote{{margin:1rem 0;padding:0.6rem 1rem;border-right:3px solid #c89030;background:#f7f3e6}}
  .content blockquote em{{color:#777}}
  .back{{display:block;margin-top:2rem;color:#5a7048}}
</style>
</head>
<body>
<h1>{esc(section.title)}</h1>
<div class="meta">{esc(part) + ' · ' if part else ''}چهار عنصر · خودزندگینامهٔ بیدل دهلوی</div>
<main class="content">
{content}</main>
<a class="back" href="https://bideli.ir/chahar">بازگشت به فهرست چهار عنصر ←</a>
</body>
</html>"""

    return HTMLResponse(content=with_og(html))


@router.get("/poems/chahar/{number}")
def get_chahar(number: int, db: Session = Depends(get_db)):
    section = db.query(models.ChaharOnsor).filter(models.ChaharOnsor.number == number).first()
    if not section:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="بخش یافت نشد")
    return {"number": section.number, "title": section.title, "part": section.part,
            "type": section.type, "content": section.content}


MOHIT_ABOUT = ("محیط اعظم، مثنوی بیدل دهلوی در بحر متقارب؛ دیباچه و هشت دور، "
               "از «جوش اظهار خمستان وجود» تا «ختم طومار تگاپوی زبان».")
MOHIT_BOOK = {
    "@type": "Book",
    "name": "محیط اعظم",
    "author": {"@type": "Person", "name": "بیدل دهلوی",
               "sameAs": ["https://www.wikidata.org/wiki/Q2355593"]},
    "inLanguage": "fa",
    "url": "https://bideli.ir/mohit",
}


def _mohit_page(request, preview, *, title, description, canonical, jsonld, body):
    """قالب مشترک صفحه‌های محیط اعظم برای خزنده‌ها."""
    ua = request.headers.get("user-agent", "").lower()
    if not preview and not any(b in ua for b in BOT_AGENTS):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    ld = json.dumps({"@context": "https://schema.org", **jsonld}, ensure_ascii=False)
    return HTMLResponse(content=with_og(f"""<!DOCTYPE html>
<html lang="fa" dir="rtl">
<head>
<meta charset="UTF-8">
<title>{esc(title)}</title>
<meta name="description" content="{esc(description)}">
<link rel="canonical" href="{canonical}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<script type="application/ld+json">
{ld}
</script>
<style>
  body{{font-family:serif;max-width:720px;margin:2rem auto;padding:0 1rem;direction:rtl;line-height:2}}
  h1{{font-size:1.8rem;margin-bottom:0.3rem}}
  h2{{font-size:1.2rem;margin-top:1.6rem;border-bottom:1px solid #ddd;padding-bottom:0.3rem}}
  a{{color:#5a7048;text-decoration:none}}
  .meta{{color:#777;font-size:0.9rem;margin-bottom:1.4rem}}
  .mz-bt{{margin-bottom:0.9rem}}
  .back{{display:block;margin-top:2rem}}
</style>
</head>
<body>
{body}
</body>
</html>"""))


@router.get("/poems/mohit")
def list_mohit(db: Session = Depends(get_db)):
    sections = db.query(models.MohitAzam).order_by(models.MohitAzam.number).all()
    return [
        {"number": s.number, "title": s.title, "part": s.part, "type": s.type,
         "beyt_count": len(s.couplets or []),
         "first": s.couplets[0][0] if s.couplets else None}
        for s in sections
    ]


@router.get("/poems/mohit/html", include_in_schema=False)
def get_mohit_list_html(request: Request, preview: int = 0, db: Session = Depends(get_db)):
    sections = db.query(models.MohitAzam).order_by(models.MohitAzam.number).all()
    if not sections:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="کتاب یافت نشد")
    body, part = "", None
    for s in sections:
        if s.part and s.part != part:
            part = s.part
            body += f"<h2>{esc(part)}</h2>\n"
        body += f'<p><a href="/mohit/{s.number}">{esc(_mohit_title(s))}</a></p>\n'
    return _mohit_page(
        request, preview,
        title="محیط اعظم — مثنوی بیدل دهلوی | دیوان بیدل",
        description=MOHIT_ABOUT, canonical="https://bideli.ir/mohit",
        jsonld={**MOHIT_BOOK, "description": MOHIT_ABOUT},
        body=f'<h1>محیط اعظم</h1>\n<div class="meta">{esc(MOHIT_ABOUT)}</div>\n<main>\n{body}</main>\n'
             '<a class="back" href="https://bideli.ir/mohit">مشاهده در سایت بیدلی ←</a>')


def _get_mohit_or_404(number, db):
    section = db.query(models.MohitAzam).filter(models.MohitAzam.number == number).first()
    if not section:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="بخش یافت نشد")
    return section


@router.get("/poems/mohit/{number}/html", include_in_schema=False)
def get_mohit_html(number: int, request: Request, preview: int = 0, db: Session = Depends(get_db)):
    section = _get_mohit_or_404(number, db)
    couplets = section.couplets or []
    title = _mohit_title(section)
    text = section.content or "".join(
        f'<div class="mz-bt"><div>{esc(a)}</div><div>{esc(b)}</div></div>\n' for a, b in couplets)
    description = " / ".join(couplets[0]) if couplets else _plain_text(section.content or "")[:160]
    canonical = f"https://bideli.ir/mohit/{number}"
    meta = f"{section.part} · محیط اعظم" if section.part else "محیط اعظم"
    return _mohit_page(
        request, preview,
        title=f"{title} — محیط اعظم | دیوان بیدل دهلوی",
        description=description, canonical=canonical,
        jsonld={"@type": "Chapter", "name": title, "isPartOf": MOHIT_BOOK,
                "author": MOHIT_BOOK["author"], "inLanguage": "fa", "url": canonical},
        body=f'<h1>{esc(title)}</h1>\n<div class="meta">{esc(meta)}</div>\n<main>\n{text}</main>\n'
             '<a class="back" href="https://bideli.ir/mohit">بازگشت به فهرست محیط اعظم ←</a>')


@router.get("/poems/mohit/{number}")
def get_mohit(number: int, db: Session = Depends(get_db)):
    s = _get_mohit_or_404(number, db)
    return {"number": s.number, "title": s.title, "part": s.part, "type": s.type,
            "couplets": s.couplets or [], "content": s.content, "note": s.note}


@router.get("/poems/ghazal/{number}/html", include_in_schema=False)
def get_ghazal_html(number: int, request: Request, preview: int = 0, db: Session = Depends(get_db)):
    ua = request.headers.get("user-agent", "").lower()
    if not preview and not any(b in ua for b in BOT_AGENTS):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

    ghazal = db.query(models.Ghazal).filter(models.Ghazal.number == number).first()
    if not ghazal:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="غزل یافت نشد")

    first = ghazal.couplets[0] if ghazal.couplets else ["", ""]
    description = " / ".join(p for p in first if p)

    couplets_html = ""
    for i, (m1, m2) in enumerate(ghazal.couplets, 1):
        couplets_html += f'<div class="couplet"><p>{esc(m1)}</p>'
        if m2:
            couplets_html += f'<p class="m2">{esc(m2)}</p>'
        couplets_html += "</div>\n"

    html = f"""<!DOCTYPE html>
<html lang="fa" dir="rtl">
<head>
<meta charset="UTF-8">
<title>غزل {number} — {esc(ghazal.title)} | دیوان بیدل دهلوی</title>
<meta name="description" content="{esc(description)}">
<link rel="canonical" href="https://bideli.ir/ghazal/{number}">
<style>
  body{{font-family:serif;max-width:600px;margin:2rem auto;padding:0 1rem;direction:rtl;line-height:2}}
  .couplet{{margin-bottom:1.2rem;border-bottom:1px solid #eee;padding-bottom:0.8rem}}
  .m2{{color:#555}}
  h1{{font-size:1.4rem;margin-bottom:0.3rem}}
  .meta{{color:#888;font-size:0.9rem;margin-bottom:2rem}}
  .back{{display:block;margin-top:2rem;color:#5a7048}}
</style>
</head>
<body>
<h1>غزل {number} — {esc(ghazal.title)}</h1>
<div class="meta">دیوان بیدل دهلوی · {len(ghazal.couplets)} بیت{f' · وزن: {esc(ghazal.vazn)}' if ghazal.vazn else ''}</div>
<main>
{couplets_html}</main>
<a class="back" href="https://bideli.ir/ghazal/{number}">مشاهده در سایت بیدلی ←</a>
</body>
</html>"""

    return HTMLResponse(content=with_og(html))


@router.get("/poems/ghazal/{number}/similar")
def get_similar_ghazals(
    number: int,
    mood: str = Query("", pattern="^(" + "|".join(soluk.MAQAM_ORDER) + ")?$"),
    limit: int = Query(6, ge=1, le=20),
    db: Session = Depends(get_db),
):
    """غزل‌های هم‌حال؛ mood یعنی همین حال ولی با گرایش بیشتر به آن وادی."""
    result = moods.similar(db, number, mood, limit)
    if result is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="غزل هم‌حالی پیدا نشد")
    return result


@router.get("/poems/ghazal/{number}/keywords")
def get_ghazal_keywords(number: int, db: Session = Depends(get_db)):
    ghazal = db.query(models.Ghazal).filter(models.Ghazal.number == number).first()
    if not ghazal:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="غزل یافت نشد")
    return [
        {
            "word": gk.keyword.word,
            "count": gk.count,
            "meaning": gk.keyword.meaning,
            "category": gk.keyword.category,
            "maqam": gk.keyword.maqam,
        }
        for gk in sorted(ghazal.keywords, key=lambda x: x.count, reverse=True)
    ]


@router.get("/poems/terjee/{number}/keywords")
def get_terjee_keywords(number: int, db: Session = Depends(get_db)):
    band = db.query(models.Terjee).filter(models.Terjee.number == number).first()
    if not band:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="بند یافت نشد")
    return [
        {
            "word": tk.keyword.word,
            "count": tk.count,
            "meaning": tk.keyword.meaning,
            "category": tk.keyword.category,
            "maqam": tk.keyword.maqam,
        }
        for tk in sorted(band.keywords, key=lambda x: x.count, reverse=True)
    ]


@router.get("/poems/verse-of-day")
def verse_of_day(db: Session = Depends(get_db)):
    total = db.query(models.Ghazal).count()
    if not total:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="داده‌ای یافت نشد")

    today = tehran_today()
    seed = today.year * 10000 + today.month * 100 + today.day
    ghazal_offset = seed % total
    ghazal = db.query(models.Ghazal).order_by(models.Ghazal.number).offset(ghazal_offset).first()

    couplet_index = seed % len(ghazal.couplets)
    couplet = ghazal.couplets[couplet_index]

    return {
        "poem_id": ghazal.id,
        "ghazal_number": ghazal.number,
        "ghazal_title": ghazal.title,
        "couplet_index": couplet_index,
        "text1": couplet[0] if len(couplet) > 0 else "",
        "text2": couplet[1] if len(couplet) > 1 else "",
    }

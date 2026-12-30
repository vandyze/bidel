# نمودار هفت وادیِ هر غزل و سنجشِ هم‌حالی
#
# نمودار هر غزل = جمعِ تکرار کلیدواژه‌های هر وادی در خودِ غزل، نسبت به بلندترین وادی (۰ تا ۱)؛
# همان چیزی که کارت «حال‌وهوای غزل» در فرانت نشان می‌دهد.

import math
import threading

from sqlalchemy import func
from sqlalchemy.orm import Session

import models
from soluk import MAQAM_IDS, MAQAM_ORDER

SIM_MIN_KEYWORDS = 4   # با واژهٔ کمتر، نمودار چیز زیادی نمی‌گوید
TASTE_MIN = 8          # کمتر از این تعداد غزل، مزاج خواننده معنا ندارد
TASTE_LAST = 200
LEAN = 1.3             # وادیِ خواسته‌شده کمی از لبهٔ نمودار بیرون‌تر فرض می‌شود

_LOCK = threading.Lock()
_VECTORS = None        # number -> [۷ عدد به ترتیب MAQAM_ORDER]


def invalidate():
    global _VECTORS
    _VECTORS = None


def vectors(db: Session):
    global _VECTORS
    cached = _VECTORS
    if cached is not None:
        return cached
    with _LOCK:
        if _VECTORS is not None:
            return _VECTORS
        rows = (
            db.query(models.Ghazal.number, models.Keyword.maqam,
                     func.sum(models.GhazalKeyword.count), func.count(models.GhazalKeyword.id))
            .join(models.GhazalKeyword, models.GhazalKeyword.ghazal_id == models.Ghazal.id)
            .join(models.Keyword, models.GhazalKeyword.keyword_id == models.Keyword.id)
            .group_by(models.Ghazal.number, models.Keyword.maqam)
            .all()
        )
        raw, words = {}, {}
        for number, maqam, total, n in rows:
            words[number] = words.get(number, 0) + n
            lid = MAQAM_IDS.get(maqam)
            if lid:
                raw.setdefault(number, [0] * 7)[MAQAM_ORDER.index(lid)] = total or 0
        out = {
            number: [x / max(v) for x in v]
            for number, v in raw.items()
            if max(v) > 0 and words[number] >= SIM_MIN_KEYWORDS
        }
        if out:            # پایگاه خالی (پیش از ورود داده) کش نشود
            _VECTORS = out
        return out


def as_scores(vec):
    return {lid: round(x, 4) for lid, x in zip(MAQAM_ORDER, vec)}


def _centered(v):
    mean = sum(v) / len(v)
    c = [x - mean for x in v]
    return c, math.sqrt(sum(x * x for x in c))


def similar(db: Session, number: int, mood: str, limit: int):
    """نزدیک‌ترین غزل‌ها از نظر شکل نمودار (همبستگی)، یا None اگر این غزل نمودار ندارد."""
    vecs = vectors(db)
    base = vecs.get(number)
    if base is None:
        return None
    target = list(base)
    if mood:
        target[MAQAM_ORDER.index(mood)] = LEAN
    tc, tn = _centered(target)
    scored = []
    for num, v in vecs.items():
        if num == number:
            continue
        c, n = _centered(v)
        scored.append((sum(a * b for a, b in zip(tc, c)) / (tn * n) if tn and n else 0.0, num))
    scored.sort(key=lambda t: (-t[0], t[1]))
    top = [num for _, num in scored[:limit]]
    found = {
        g.number: g for g in
        db.query(models.Ghazal).filter(models.Ghazal.number.in_(top + [number])).all()
    }

    def item(num):
        g = found[num]
        return {
            "number": num,
            "title": g.title or "",
            "first_couplet": g.couplets[0] if g.couplets else ["", ""],
            "scores": as_scores(vecs[num]),
        }
    return {"base": item(number), "items": [item(num) for num in top]}


def taste(db: Session, numbers):
    """میانگین نمودار غزل‌های خوانده‌شده؛ None تا وقتی به اندازهٔ کافی نخوانده."""
    vecs = vectors(db)
    picked = [vecs[n] for n in numbers[:TASTE_LAST] if n in vecs]
    if len(picked) < TASTE_MIN:
        return None
    total = [sum(col) for col in zip(*picked)]
    top = max(total)
    return as_scores([x / top for x in total])

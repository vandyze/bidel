"""ورود زمان‌بندی روخوانی غزل‌ها از ``data/recitation`` به جدول ghazal_audio.

هر فایل ``bidel_gNNNN.json`` باید کنار ``bidel_gNNNN.opus`` باشد و تعداد
``beyts`` آن با تعداد ابیات همان غزل در دیتابیس یکی باشد. اجرا idempotent است.
"""
import json
import re
import sys
from pathlib import Path

import models
import recitation
from database import SessionLocal, engine

# غزل‌هایی که پس از ضبط، تعداد بیتشان از روی نسخهٔ چاپی اصلاح شد (شمارهٔ بیت از صفر)
DROPPED_BEYT = {1018: 9, 1500: 9}      # بیت تکراری که از متن حذف شد
SPLIT_BEYT = {1579: 1}                 # دو بیتِ درهم‌رفته: هر مصراعِ ضبط، یک بیت متن است

JSON_RE = re.compile(r"^bidel_g(\d{4})\.json$")


def _fit_to_text(number, beyts, couplet_count):
    """زمان‌بندی ضبط را با متن اصلاح‌شده هم‌اندازه می‌کند."""
    if not isinstance(beyts, list):
        return beyts
    if number in DROPPED_BEYT and len(beyts) == couplet_count + 1:
        i = DROPPED_BEYT[number]
        return beyts[:i] + beyts[i + 1:]
    if number in SPLIT_BEYT and len(beyts) == couplet_count - 1:
        i = SPLIT_BEYT[number]
        parts = [{"start": a, "end": b, "hemistichs": [[a, b], [a, b]]} for a, b in beyts[i]["hemistichs"]]
        return beyts[:i] + parts + beyts[i + 1:]
    return beyts


def _valid_beyts(beyts, couplet_count, duration):
    if not isinstance(beyts, list) or len(beyts) != couplet_count:
        return False, "تعداد بیت‌ها با متن غزل یکی نیست"
    prev_start = -1.0
    compact = []
    for i, b in enumerate(beyts):
        if not isinstance(b, dict):
            return False, f"بیت {i + 1} ساختار درست ندارد"
        try:
            start = float(b["start"])
            end = float(b["end"])
            hem = b.get("hemistichs")
        except (KeyError, TypeError, ValueError):
            return False, f"فیلدهای زمان بیت {i + 1} ناقص است"
        if not (0 <= start <= end):
            return False, f"بازهٔ زمان بیت {i + 1} نامعتبر است"
        if start < prev_start:
            return False, f"ترتیب زمان بیت {i + 1} نزولی است"
        if end > duration + 1.0:
            return False, f"پایان بیت {i + 1} از مدت فایل بیشتر است"
        if not (isinstance(hem, list) and len(hem) == 2 and all(
                isinstance(x, list) and len(x) == 2 for x in hem)):
            return False, f"مصراع‌های بیت {i + 1} ناقص است"
        prev_start = start
        compact.append({
            "start": round(start, 2),
            "end": round(end, 2),
            "hemistichs": [[round(float(hem[0][0]), 2), round(float(hem[0][1]), 2)],
                           [round(float(hem[1][0]), 2), round(float(hem[1][1]), 2)]],
        })
    return compact, None


def import_recitation(db, directory: Path | None = None, verbose: bool = True) -> dict:
    directory = directory or recitation.RECITATION_DIR
    stats = {"imported": 0, "updated": 0, "missing_audio": 0,
             "mismatch": 0, "invalid": 0, "orphan": 0}

    if not directory.is_dir():
        if verbose:
            print(f"[recitation] پوشهٔ {directory} پیدا نشد — رد شد.")
        return stats

    ghazals = {g.number: len(g.couplets or []) for g in db.query(models.Ghazal).all()}
    existing = {a.ghazal_number: a for a in db.query(models.GhazalAudio).all()}
    seen = set()

    for path in sorted(directory.glob("bidel_g*.json")):
        m = JSON_RE.match(path.name)
        if not m:
            continue
        number = int(m.group(1))
        seen.add(number)
        if number not in ghazals:
            stats["orphan"] += 1
            if verbose:
                print(f"[recitation] غزل {number} در دیتابیس نیست — رد شد.")
            continue
        if not (directory / recitation.audio_filename(number)).is_file():
            stats["missing_audio"] += 1
            if verbose:
                print(f"[recitation] فایل صوتی غزل {number} موجود نیست — رد شد.")
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            duration = float(data["duration"])
        except Exception as exc:
            stats["invalid"] += 1
            if verbose:
                print(f"[recitation] {path.name}: json نامعتبر ({exc})")
            continue

        beyts, err = _valid_beyts(
            _fit_to_text(number, data.get("beyts"), ghazals[number]), ghazals[number], duration)
        if err:
            stats["mismatch"] += 1
            if verbose:
                print(f"[recitation] {path.name}: {err}")
            continue

        row = existing.get(number)
        if row:
            row.duration = duration
            row.beyts = beyts
            stats["updated"] += 1
        else:
            db.add(models.GhazalAudio(ghazal_number=number, duration=duration, beyts=beyts))
            stats["imported"] += 1

    db.commit()
    if verbose:
        print(f"[recitation] نتیجه: {stats}")
        missing = sorted(set(ghazals) - seen)
        if missing and len(missing) <= 20:
            print(f"[recitation] بدون فایل: {missing}")
        elif missing:
            print(f"[recitation] {len(missing)} غزل بدون فایل زمان‌بندی")
    return stats


def main():
    models.Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        import_recitation(db)
    except Exception as exc:
        db.rollback()
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    finally:
        db.close()


if __name__ == "__main__":
    main()

import json
import os
import sys
from pathlib import Path

from database import SessionLocal, engine
import import_cooccurrence
import models
from chahar_md import parse_book
import mohit_json
from import_recitation import import_recitation

DATA_DIR = Path(__file__).resolve().parent / "data"
GHAZALS_PATH = DATA_DIR / "ghazals.json"
VAZN_PATH = DATA_DIR / "ganjoor_vazn.json"
TERJEE_PATH = DATA_DIR / "terjee.json"
ZAND_PATH = DATA_DIR / "zand.json"
CHAHAR_PATH = DATA_DIR / "chahar-onsor-baznevesi.md"
MOHIT_PATH = DATA_DIR / "mohit-e-azam.json"


def _hemistichs(couplets):
    return " ".join(h for c in couplets if isinstance(c, list) for h in c if h)


def sync_ghazals(db, data):
    """متن غزل‌های موجود را با ghazals.json یکی می‌کند و داده‌های وابسته به متن را تازه می‌کند."""
    changed = []
    for g in db.query(models.Ghazal).all():
        entry = data.get(str(g.number))
        if entry and entry["c"] != g.couplets:
            g.couplets = entry["c"]
            changed.append(g)
    if not changed:
        print("Ghazals already up to date.")
        return

    # همان شمارش import_keywords، فقط برای غزل‌های تغییرکرده
    words = {k.id: k.word for k in db.query(models.Keyword).all()}
    texts = {g.id: _hemistichs(g.couplets) for g in changed}
    links = {}
    for link in db.query(models.GhazalKeyword).all():
        if link.ghazal_id in texts:
            links[link.ghazal_id, link.keyword_id] = link
    for gid, text in texts.items():
        for kid, word in words.items():
            count, link = text.count(word), links.get((gid, kid))
            if link and not count:
                db.delete(link)
            elif link and link.count != count:
                link.count = count
            elif count and not link:
                db.add(models.GhazalKeyword(ghazal_id=gid, keyword_id=kid, count=count))
    db.commit()
    print(f"Updated the text of {len(changed)} ghazals.")


def import_ghazals(db):
    with open(GHAZALS_PATH, encoding="utf-8") as f:
        data = json.load(f)

    if db.query(models.Ghazal).count() > 0:
        sync_ghazals(db, data)
        return

    vazn_data = {}
    if VAZN_PATH.exists():
        with open(VAZN_PATH, encoding="utf-8") as f:
            vazn_data = json.load(f)

    records = [
        models.Ghazal(
            number=int(num),
            title=entry["t"],
            couplets=entry["c"],
            vazn=(vazn_data.get(num) or {}).get("arkan"),
        )
        for num, entry in data.items()
    ]
    db.bulk_save_objects(records)
    db.commit()
    print(f"Imported {len(records)} ghazals.")


def import_terjee(db):
    existing = db.query(models.Terjee).count()
    if existing > 0:
        print(f"Terjee bands already imported ({existing} records). Skipping.")
        return

    with open(TERJEE_PATH, encoding="utf-8") as f:
        data = json.load(f)

    bands = data[0]["bands"]
    records = [
        models.Terjee(number=band["num"], couplets=band["couplets"])
        for band in bands
    ]
    db.bulk_save_objects(records)
    db.commit()
    print(f"Imported {len(records)} terjee bands.")


def import_zand(db):
    with open(ZAND_PATH, encoding="utf-8") as f:
        data = json.load(f)

    db.query(models.Zand).delete()

    records = [
        models.Zand(
            number=int(item["id"]),
            title=item["title"],
            type=item["type"],
            content=item.get("content") or None,
        )
        for item in data
    ]
    db.bulk_save_objects(records)
    db.commit()
    print(f"Re-imported {len(records)} zand sections (replaced previous).")


def import_chahar(db):
    if not CHAHAR_PATH.exists():
        print("Chahar Onsor source not found. Skipping.")
        return

    _, sections = parse_book(CHAHAR_PATH)
    db.query(models.ChaharOnsor).delete()

    records = [
        models.ChaharOnsor(
            number=int(item["id"]),
            title=item["title"],
            part=item.get("part") or None,
            type=item["type"],
            content=item.get("content") or None,
        )
        for item in sections
    ]
    db.bulk_save_objects(records)
    db.commit()
    print(f"Re-imported {len(records)} chahar onsor sections (replaced previous).")


def import_mohit(db):
    if not MOHIT_PATH.exists():
        print("Mohit-e Azam source not found. Skipping.")
        return

    rows = mohit_json.parse_book(MOHIT_PATH)
    db.query(models.MohitAzam).delete()
    db.bulk_save_objects([models.MohitAzam(**row) for row in rows])
    db.commit()
    print(f"Re-imported {len(rows)} mohit-e azam sections (replaced previous).")


if __name__ == "__main__":
    models.Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        import_ghazals(db)
        import_terjee(db)
        import_zand(db)
        import_chahar(db)
        import_mohit(db)
        import_recitation(db)
        import_cooccurrence.main()      # هر بار، تا اجرای نیمه‌کاره هم جبران شود
        print("Done.")
    except Exception as e:
        db.rollback()
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    finally:
        db.close()

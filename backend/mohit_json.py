"""تبدیل فایل ساختاریافتهٔ «محیط اعظم» به ردیف‌های جدول mohit_azam.

ورودی، خروجی structure_mohit.py در پروژهٔ charonsor است (data/mohit-e-azam.json).
پس از هر دور بازبینی کافی است همان فایل جایگزین و import_data.py دوباره اجرا شود.
"""
import json
import re
from html import escape

PREFACE_TITLE = "دیباچه"
_LABEL = re.compile(r"\s*(رباعی|نظم|قطعه)\s*:\s*$")
_NOTE = re.compile(r"\s*\[پانویس:\s*(.*?)\]\s*$", re.S)


def tidy(text):
    """فاصلهٔ پیش از نشانه‌گذاری و درون پرانتز و گیومه را برمی‌دارد."""
    text = re.sub(r"\s+", " ", text or "").strip()
    text = re.sub(r"\s+([.،؛:!؟»)])", r"\1", text)
    text = re.sub(r"([«(])\s+", r"\1", text)
    return re.sub(r"([.،؛:»])(?=[^\s.،؛:»)\]])", r"\1 ", text)


def _verse_html(form, beyts):
    h = f'<div class="mz-form">{escape(form)}</div>\n' if form else ""
    for m1, m2 in beyts:
        if (m1 or "").startswith("دور اول"):   # در چاپ با نقطه‌چین از رباعی جدا شده
            h += '<div class="mz-sep"></div>\n'
        m1, m2 = (escape(tidy(re.sub(r"\s*\([١1۱]\)\s*", " ", m or ""))) for m in (m1, m2))
        h += f'<div class="mz-bt"><div>{m1}</div><div>{m2}</div></div>\n'
    return h


def preface_html(items):
    # پاره‌هایی که مرز صفحهٔ چاپی دوپاره‌شان کرده اول به هم وصل می‌شوند.
    merged = []
    for it in items:
        it = dict(it)
        last = merged[-1] if merged else None
        if last and it["type"] == last["type"] and it["page"] != last["page"]:
            if it["type"] == "verse" and not it.get("form"):
                last["beyts"] = last["beyts"] + it["beyts"]
                last["page"] = it["page"]
                continue
            if it["type"] == "paragraph" and not re.search(r"[.:»\]]\s*$", last["text"]):
                last["text"] += " " + it["text"]
                last["page"] = it["page"]
                continue
        merged.append(it)

    html, label = "", None
    for it in merged:
        if it["type"] == "heading":
            html += f'<p class="mz-bsm">{escape(it["text"])}</p>\n'
        elif it["type"] == "verse":
            html += _verse_html(it.get("form") or label, it["beyts"])
            label = None
        else:
            text = it["text"]
            if text.startswith("(۱)"):
                html += f'<p class="mz-fn">{escape(tidy(text[3:]))}</p>\n'
                continue
            m = _LABEL.search(text)
            if m:
                label, text = m.group(1), text[:m.start()]
            n = _NOTE.search(text)
            note = n.group(1) if n else None
            if n:
                text = text[:n.start()]
            html += f"<p>{escape(tidy(text))}</p>\n"
            if note:
                html += f'<p class="mz-fn">در پانویس چاپ: {escape(tidy(note))}</p>\n'
    return html


def parse_book(path):
    """ردیف‌ها به ترتیب کتاب: ۱ دیباچه، سپس بخش‌های هشت دور."""
    with open(path, encoding="utf-8") as f:
        book = json.load(f)
    rows = [{"number": 1, "title": PREFACE_TITLE, "part": None, "type": "preface",
             "couplets": None, "content": preface_html(book["preface"]), "note": None}]
    for dor in book["dors"]:
        part = f'{dor["name"]} · {dor["title"]}'
        for sec in dor["sections"]:
            rows.append({
                "number": len(rows) + 1,
                "title": sec["title"],
                "part": part,
                "type": sec["type"],
                "couplets": [[tidy(a), tidy(b)] for a, b in sec["beyts"]],
                "content": None,
                "note": sec.get("note"),
            })
    return rows

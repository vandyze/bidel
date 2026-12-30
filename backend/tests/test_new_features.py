import os
from pathlib import Path

import pytest


def _db():
    from database import SessionLocal
    return SessionLocal()


def test_contact_saves_and_admin_lists(client, tokens):
    import models
    r = client.post("/contact", json={"subject": "suggestion", "message": "سلام، پیشنهاد دارم."})
    assert r.status_code == 200, r.text
    cid = r.json()["id"]
    db = _db()
    try:
        row = db.query(models.ContactMessage).filter(models.ContactMessage.id == cid).first()
        assert row is not None and row.subject == "suggestion"
    finally:
        db.close()
    admin = client.get("/contact", headers=tokens["admin"])
    assert admin.status_code == 200
    assert any(x["id"] == cid for x in admin.json())
    assert client.get("/contact", headers=tokens["normal"]).status_code == 403


def test_history_dedupes_and_summarizes(client, tokens):
    import models
    db = _db()
    try:
        db.add(models.Ghazal(number=9002, title="تست تاریخچه",
                             couplets=[["الف", "ب"], ["ج", "د"]]))
        db.commit()
    finally:
        db.close()

    h = tokens["normal"]
    assert client.post("/history/ghazal/9002", headers=h).status_code == 200
    assert client.post("/history/ghazal/9002", headers=h).status_code == 200

    visits = client.get("/history/ghazal/9002/visits", headers=h)
    assert visits.status_code == 200
    assert visits.json()["count"] == 1  # پنجرهٔ dedupe

    summary = client.get("/history/summary", headers=h)
    assert summary.status_code == 200
    items = summary.json()["items"]
    assert any(x["ghazal_number"] == 9002 for x in items)


def test_recitation_requires_auth_and_serves_range(client, tokens, tmp_path, monkeypatch):
    import models
    import recitation

    monkeypatch.setattr(recitation, "RECITATION_DIR", Path(tmp_path))
    db = _db()
    try:
        db.add(models.Ghazal(number=9001, title="تست صدا",
                             couplets=[["الف", "ب"], ["ج", "د"]]))
        db.add(models.GhazalAudio(
            ghazal_number=9001, duration=20.0,
            beyts=[{"start": 0.4, "end": 9.0, "hemistichs": [[0.4, 4.6], [4.6, 9.0]]},
                   {"start": 9.8, "end": 18.0, "hemistichs": [[9.8, 14.0], [14.0, 18.0]]}],
        ))
        db.commit()
    finally:
        db.close()

    audio = tmp_path / "bidel_g9001.opus"
    audio.write_bytes(b"0123456789")

    assert client.get("/poems/ghazal/9001/recitation").status_code in (401, 403)
    r = client.get("/poems/ghazal/9001/recitation", headers=tokens["normal"])
    assert r.status_code == 200, r.text
    url = r.json()["audio"]
    assert url.startswith("/recitation/bidel_g9001.opus?")

    assert client.get(url).status_code == 200
    partial = client.get(url, headers={"Range": "bytes=2-5"})
    assert partial.status_code == 206
    assert partial.content == b"2345"
    assert partial.headers["content-range"] == "bytes 2-5/10"

    bad = client.get("/recitation/bidel_g9001.opus?e=9999999999&s=bad")
    assert bad.status_code == 403


def test_telegram_mock_signup_and_login(client, monkeypatch):
    monkeypatch.setenv("TELEGRAM_OIDC_MOCK", "1")
    monkeypatch.setenv("APP_URL", "https://example.test")
    monkeypatch.setenv("TELEGRAM_REDIRECT_URI", "https://example.test/api/auth/telegram/callback")

    r = client.get("/auth/telegram/start?purpose=signup", follow_redirects=False)
    assert r.status_code == 302
    loc = r.headers["location"]
    assert loc.startswith("https://example.test/api/auth/telegram/callback?")
    state = loc.split("state=")[1].split("&")[0]

    cb = client.get(
        f"/auth/telegram/callback?state={state}&mock=1&mock_phone=09129999999",
        follow_redirects=False,
    )
    assert cb.status_code == 302
    callback_loc = cb.headers["location"]
    assert callback_loc.startswith("https://example.test/#tg_code=")
    code = callback_loc.split("tg_code=")[1]

    ex = client.post("/auth/telegram/exchange", json={"code": code})
    assert ex.status_code == 200, ex.text
    token = ex.json()["access_token"]
    me = client.get("/auth/me", headers={"Authorization": "Bearer " + token})
    assert me.status_code == 200
    assert me.json()["phone"] == "09129999999"

    # ورود دوباره با همان تلگرام باید همان حساب را بدهد
    r2 = client.get("/auth/telegram/start?purpose=login", follow_redirects=False)
    assert r2.status_code == 302
    state2 = r2.headers["location"].split("state=")[1].split("&")[0]
    cb2 = client.get(
        f"/auth/telegram/callback?state={state2}&mock=1&mock_phone=09129999999",
        follow_redirects=False,
    )
    assert cb2.headers["location"].startswith("https://example.test/#tg_code=")


def test_telegram_login_without_account_reports_error(client, monkeypatch):
    monkeypatch.setenv("TELEGRAM_OIDC_MOCK", "1")
    monkeypatch.setenv("APP_URL", "https://example.test")
    monkeypatch.setenv("TELEGRAM_REDIRECT_URI", "https://example.test/api/auth/telegram/callback")

    r = client.get("/auth/telegram/start?purpose=login", follow_redirects=False)
    state = r.headers["location"].split("state=")[1].split("&")[0]
    cb = client.get(
        f"/auth/telegram/callback?state={state}&mock=1&mock_phone=09127777777",
        follow_redirects=False,
    )
    assert cb.headers["location"] == "https://example.test/#tg_error=no_account"


def test_telegram_next_redirect_is_safe(client, monkeypatch):
    monkeypatch.setenv("TELEGRAM_OIDC_MOCK", "1")
    monkeypatch.setenv("APP_URL", "https://example.test")
    monkeypatch.setenv("TELEGRAM_REDIRECT_URI", "https://example.test/api/auth/telegram/callback")

    # میزبان لوکال مجاز است و باید همان‌جا برگردد
    import urllib.parse
    nxt = urllib.parse.quote("http://localhost:3001/ghazal/5")
    r = client.get(f"/auth/telegram/start?purpose=signup&next={nxt}", follow_redirects=False)
    state = r.headers["location"].split("state=")[1].split("&")[0]
    cb = client.get(
        f"/auth/telegram/callback?state={state}&mock=1&mock_phone=09120000000",
        follow_redirects=False,
    )
    assert cb.headers["location"].startswith("http://localhost:3001/ghazal/5#tg_code=")

    # میزبان خارجی نباید پذیرفته شود
    bad = urllib.parse.quote("https://evil.example/phish")
    r2 = client.get(f"/auth/telegram/start?purpose=signup&next={bad}", follow_redirects=False)
    state2 = r2.headers["location"].split("state=")[1].split("&")[0]
    cb2 = client.get(
        f"/auth/telegram/callback?state={state2}&mock=1&mock_phone=09120000000",
        follow_redirects=False,
    )
    assert cb2.headers["location"].startswith("https://example.test/#tg_code=")


def test_soluk_path_counts_finished_ghazals_once(client, tokens):
    import models
    db = _db()
    try:
        db.add(models.Ghazal(number=9101, title="راه", couplets=[["الف", "ب"]]))
        db.commit()
    finally:
        db.close()
    h = tokens["admin"]
    assert client.get("/profile/soluk/path").status_code in (401, 403)

    before = client.get("/profile/soluk/path", headers=h).json()["read"]
    client.post("/history/ghazal/9101", headers=h)  # فقط باز کردن، شمرده نمی‌شود
    assert client.get("/profile/soluk/path", headers=h).json()["read"] == before

    assert client.post("/history/ghazal/9101/finish", headers=h).json()["first_time"] is True
    assert client.post("/history/ghazal/9101/finish", headers=h).json()["first_time"] is False
    path = client.get("/profile/soluk/path", headers=h).json()
    assert path["read"] == before + 1
    assert path["next"] != 9101 and path["taste"] is None
    assert client.post("/history/ghazal/999999/finish", headers=h).status_code == 404


def test_similar_ghazals_and_taste(client, tokens):
    import models
    import moods
    db = _db()
    try:
        words = [models.Keyword(word=f"هم‌حال{i}", maqam=m)
                 for i, m in enumerate(["عشق", "طلب", "فنا", "سایر"])]
        db.add_all(words)
        db.flush()

        def ghazal(number, counts):
            g = models.Ghazal(number=number, title=f"غ{number}", couplets=[["یک", "دو"]])
            db.add(g)
            db.flush()
            db.add_all(models.GhazalKeyword(ghazal_id=g.id, keyword_id=w.id, count=c)
                       for w, c in zip(words, counts) if c)
        ghazal(9201, [9, 3, 1, 1])
        ghazal(9202, [8, 3, 1, 5])   # هم‌شکل با اولی
        ghazal(9203, [1, 2, 9, 1])   # فنای پررنگ
        ghazal(9204, [9, 3, 0, 0])   # واژهٔ کم: کنار گذاشته می‌شود
        for n in range(9210, 9218):
            ghazal(n, [6, 1, 1, 1])
        db.commit()
    finally:
        db.close()
    moods.invalidate()

    r = client.get("/poems/ghazal/9201/similar", params={"limit": 20}).json()
    order = [x["number"] for x in r["items"]]
    assert r["base"]["number"] == 9201 and r["base"]["scores"]["eshgh"] == 1
    assert order[0] == 9202 and order[-1] == 9203
    assert 9201 not in order and 9204 not in order

    lean = client.get("/poems/ghazal/9201/similar", params={"mood": "fana", "limit": 20}).json()
    assert [x["number"] for x in lean["items"]].index(9203) < order.index(9203)
    assert client.get("/poems/ghazal/9204/similar").status_code == 404
    assert client.get("/poems/ghazal/9201/similar", params={"mood": "x"}).status_code == 422

    h = tokens["admin"]
    for n in range(9210, 9218):
        client.post(f"/history/ghazal/{n}/finish", headers=h)
    taste = client.get("/profile/soluk/path", headers=h).json()["taste"]
    assert taste["eshgh"] == 1 and 0 < taste["fana"] < 1

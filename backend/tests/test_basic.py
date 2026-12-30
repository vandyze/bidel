from sanitize import sanitize_html


def test_sanitize_strips_dangerous_markup():
    out = sanitize_html('<p onclick="x">a</p><a href="javascript:1">l</a><img src=x onerror=1>')
    assert "onclick" not in out and "javascript:" not in out and "<img" not in out


def test_root(client):
    assert client.get("/").status_code == 200


def test_search_normalizes_arabic_letters(client):
    import models
    from database import SessionLocal
    db = SessionLocal()
    db.add(models.Ghazal(number=1, title="t", couplets=[["عشق بیدل", "دل"]]))
    db.commit()
    db.close()
    r = client.get("/poems/search", params={"q": "عشق", "type": "g"})
    assert r.json()["count"] == 1


def test_search_includes_chahar_onsor(client):
    import models
    from database import SessionLocal
    db = SessionLocal()
    db.add(models.ChaharOnsor(
        number=1, title="دیباچه", part="دیباچه", type="goftar",
        content="<p>این متنِ آزمون برای جست‌وجوی چهار عنصر است.</p>",
    ))
    db.commit()
    db.close()
    r = client.get("/poems/search", params={"q": "آزمون", "type": "c"})
    data = r.json()
    assert data["count"] == 1, data
    row = data["results"][0]
    assert row["type"] == "c" and row["number"] == 1
    assert "<p>" not in row["snippet"]


def test_mohit_azam_list_read_and_search(client):
    import models
    from database import SessionLocal
    db = SessionLocal()
    db.add_all([
        models.MohitAzam(number=1, title="دیباچه", type="preface", content="<p>حمد بیحد نشه آفرینی</p>"),
        models.MohitAzam(number=2, title="حکایت", part="دور اول · جوش", type="story",
                         couplets=[["شنیدم عجوز طریقت", "بدل دید"], ["دوم", "خرام"]]),
    ])
    db.commit()
    db.close()
    assert [s["beyt_count"] for s in client.get("/poems/mohit").json()] == [0, 2]
    assert client.get("/poems/mohit/2").json()["couplets"][1] == ["دوم", "خرام"]
    assert client.get("/poems/mohit/99").status_code == 404

    def search(q):
        return client.get("/poems/search", params={"q": q, "type": "m"}).json()["results"]
    hit = search("خرام")[0]
    assert hit["number"] == 2 and hit["matches"][0]["couplet_index"] == 1
    assert hit["title"] == "حکایت: شنیدم عجوز طریقت"
    pre = search("بیحد")[0]
    assert pre["number"] == 1 and "<p>" not in pre["snippet"]

    assert client.get("/poems/mohit/2/html").status_code == 404   # فقط برای خزنده‌ها
    assert "شنیدم عجوز طریقت" in client.get("/poems/mohit/2/html", params={"preview": 1}).text
    assert "/mohit/2" in client.get("/poems/mohit/html", params={"preview": 1}).text
    assert "/mohit/2<" in client.get("/sitemap.xml").text


def test_mohit_json_builds_rows(tmp_path):
    import json
    from mohit_json import parse_book
    book = {
        "preface": [
            {"type": "paragraph", "page": 1, "text": "پارهٔ اول"},
            {"type": "paragraph", "page": 2, "text": "دنباله . رباعی :"},
            {"type": "verse", "page": 2, "form": None, "beyts": [["الف <b>", "ب"]]},
        ],
        "dors": [{"name": "دور اول", "title": "جوش", "sections": [
            {"title": "جوش", "type": "opening", "beyts": [["یک ، دو", "سه"]]}]}],
    }
    f = tmp_path / "b.json"
    f.write_text(json.dumps(book), encoding="utf-8")
    pre, first = parse_book(f)
    assert "<p>پارهٔ اول دنباله.</p>" in pre["content"]
    assert "رباعی</div>" in pre["content"] and "<b>" not in pre["content"]
    assert first["number"] == 2 and first["part"] == "دور اول · جوش"
    assert first["couplets"] == [["یک، دو", "سه"]]


def test_sitemap_uses_database_counts(client):
    xml = client.get("/sitemap.xml").text
    assert "/ghazal/1<" in xml and "/ghazal/2<" not in xml
    assert client.get("/sitemap.xml").headers["cache-control"].startswith("public")


def test_bot_page_has_og_and_escapes(client):
    import models
    from database import SessionLocal
    db = SessionLocal()
    db.add(models.Keyword(word="<x>", meaning='"q"'))
    db.commit()
    db.close()
    html = client.get("/keywords/%3Cx%3E/html", params={"preview": 1}).text
    assert "<x>" not in html.replace("&lt;x&gt;", "") and 'property="og:title"' in html

import io
import json
import zipfile

import pytest

from app import history, picks
from app.db import DB, iso_ago
from app.worker import Worker
from tests.conftest import video
from tests.test_web import web  # noqa: F401


def entry(vid, title="Watched Bici", channel="Uno", cid="C1", time="2026-12-01T10:00:00.123Z", **kw):
    return {"header": "YouTube", "title": title, "titleUrl": f"https://www.youtube.com/watch?v={vid}",
            "subtitles": [{"name": channel, "url": f"https://www.youtube.com/channel/{cid}"}], "time": time} | kw


def channel(i, seen=0, published=10, views=0, volume=5, star=0):
    return {"id": i, "seen": seen, "published": published, "views": views, "volume": volume, "star": star}


def picked(db):
    with db.tx() as c:
        return dict(c.execute("SELECT id, pick_views FROM channels WHERE pick_views IS NOT NULL").fetchall())


def test_what_counts_as_a_choice(seeded):
    seeded.enqueue("a", 0)  # riassunto automatico: non è una scelta
    seeded.hide("b")
    assert seeded.choice_count() == 0
    seeded.toggle_saved("a")
    seeded.clear_saved()
    assert seeded.choice_count() == 1  # svuotare non cancella il segnale
    seeded.toggle_saved("a")
    seeded.toggle_saved("a")
    assert seeded.choice_count() == 0  # togliere un video sì
    seeded.mark_picked("b")
    seeded.mark_opened("short")
    assert seeded.choice_count() == 2


def test_rank_puts_the_share_first_and_keeps_the_quota():
    rest = [channel(f"x{i}", volume=10) for i in range(10)]
    a, b, often, rare = (channel("a", seen=3, published=20), channel("b", seen=3, published=4),
                         channel("c", views=9), channel("d", views=3))
    assert picks.rank([a, often, rare, b, *rest]) == ["b", "a", "c"]  # al massimo 15 video su 120
    big = channel("big", seen=9, published=9, volume=60)
    assert picks.rank([a, big, *rest]) == ["a"]
    star = channel("e", seen=3, published=20, star=1)
    assert picks.rank([a, star, *rest])[0] == "e"
    assert picks.rank([]) == []


@pytest.fixture
def feed(db):
    """Dieci canali da dieci video ciascuno, uno al giorno."""
    db.replace_subscriptions([{"id": f"C{i}", "title": f"Canale {i}", "thumbnail": ""} for i in range(10)])
    db.upsert_videos([video(f"c{c}v{n}", f"C{c}", published_at=iso_ago(days=n, hours=1))
                      for c in range(10) for n in range(10)])
    return db


def test_picks_follow_choices_in_the_app(feed):
    for n in range(1, 10):
        feed.mark_opened(f"c3v{n}")
    feed.refresh_picks()
    assert picked(feed) == {}  # meno di dieci scelte
    feed.toggle_saved("c5v1")
    feed.refresh_picks()
    assert picked(feed) == {"C3": 9}
    page, _ = feed.feed(group="picks")
    assert "c3v0" in [v["id"] for v in page] and all(v["pick"] == 9 for v in page)
    feed.mark_seen("c3v0")
    assert "c3v0" not in [v["id"] for v in feed.feed(group="picks")[0]] and feed.card("c3v0")["pick"] is None


def test_picks_from_history_do_not_expire_with_it(feed):
    seen = [{"video_id": f"c7v{n}", "channel_id": "C7", "watched_at": iso_ago(days=5)[:19]} for n in range(6, 10)]
    seen += [{"video_id": f"old{n}", "channel_id": "C2", "watched_at": iso_ago(days=20)[:19]} for n in range(30)]
    feed.add_history(seen)
    feed.refresh_picks()
    assert picked(feed) == {"C7": 4}  # C2 non entra nella quota
    # Senza dati dopo la cronologia, i nuovi video non visti non tolgono il canale.
    feed.upsert_videos([video(f"new{n}", "C7", published_at=iso_ago(hours=2)) for n in range(1)])
    feed.refresh_picks()
    assert picked(feed) == {"C7": 4} and "c7v6" not in [v["id"] for v in feed.feed(group="picks")[0]]
    # Un canale che guardi ma che non pubblica da un mese è pronto per il prossimo video.
    feed.replace_subscriptions([{"id": i, "title": i, "thumbnail": ""} for i in ("C7", "C8", "quiet")])
    feed.add_history([{"video_id": f"q{n}", "channel_id": "quiet", "watched_at": iso_ago(days=40)[:19]} for n in range(4)])
    feed.refresh_picks()
    assert picked(feed)["quiet"] == 4
    feed.clear_history()
    feed.refresh_picks()
    assert picked(feed) == {}


def test_history_file(tmp_path):
    rows = [entry("aaaaaaaaaaa"), entry("aaaaaaaaaaa", time="2026-12-05T10:00:00Z"),
            entry("bbbbbbbbbbb", details=[{"name": "From Google Ads"}]), entry("ccccccccccc", subtitles=None),
            entry("ddddddddddd", titleUrl="https://music.youtube.com/watch?v=ddddddddddd"),
            {"title": "Searched for x", "titleUrl": "https://www.youtube.com/results?search_query=x"}, 3]
    got = history.read(io.BytesIO(json.dumps(rows).encode()))
    assert got == [{"video_id": "aaaaaaaaaaa", "channel_id": "C1", "watched_at": "2026-12-05T10:00:00"}]
    f = io.BytesIO()
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("Takeout/YouTube/cronologia/cronologia delle ricerche.json", json.dumps(rows[-2:]))
        z.writestr("Takeout/YouTube/cronologia/cronologia visualizzazioni.json",
                   json.dumps([entry("eeeeeeeeeee", title="Hai guardato Città")]))
    assert history.read(f)[0]["video_id"] == "eeeeeeeeeee"
    for raw in (b"<html>", b"[]", b"\xff\xfe"):
        with pytest.raises(history.HistoryError, match="non c'"):
            history.read(io.BytesIO(raw))


def cell(body, foot=""):
    return ('<div class="outer-cell mdl-cell"><div class="content-cell mdl-typography--body-1">' + body +
            '</div><div class="content-cell mdl-typography--caption">' + foot + "</div></div>")


def test_history_page():
    def seen(vid, date, title="L&#39;aria", foot=""):
        return cell(f'Hai guardato\xa0<a href="https://www.youtube.com/watch?v={vid}">{title}</a><br>'
                    f'<a href="https://www.youtube.com/channel/C1">Uno &amp; due</a><br>{date}<br>', foot)
    page = "<html><body>" + "".join((
        seen("aaaaaaaaaaa", "29 dic 2026, 00:52:22 CET"), seen("aaaaaaaaaaa", "1 gen 2026, 10:00:00 CET"),
        seen("bbbbbbbbbbb", "Dec 9, 2026, 8:05:01\u202fPM EST", "Google Ads per tutti"),
        seen("ccccccccccc", "1 gen 2026, 10:00:00 CET", foot="Da annunci Google Ads"),
        cell('Hai guardato <a href="https://www.youtube.com/watch?v=ddddddddddd">rimosso</a><br>1 gen 2026, 10:00:00 CET<br>'),
        cell('Hai cercato <a href="https://www.youtube.com/results?search_query=x">x</a><br>1 gen 2026, 10:00:00 CET<br>')))
    got = history.read(io.BytesIO(page.encode()))
    assert got == [{"video_id": "aaaaaaaaaaa", "channel_id": "C1", "watched_at": "2026-12-28T23:52:22"},
                   {"video_id": "bbbbbbbbbbb", "channel_id": "C1", "watched_at": "2026-12-10T01:05:01"}]
    f = io.BytesIO()
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("Takeout/YouTube/cronologia/cronologia visualizzazioni.html", page)
    assert history.read(f) == got


def test_history_file_is_not_trusted(monkeypatch):
    rows = [entry(f"{i:011}", time=t) for i, t in enumerate(
        ("boh", "9999-12-31T23:59:59Z", "0001-01-01T00:00:00+14:00", None, "2026-12-01T10:00:00+02:00"))]
    got = history.read(io.BytesIO(json.dumps(rows).encode()))
    assert [v["watched_at"] for v in got] == ["2026-12-01T08:00:00"]
    f = io.BytesIO()
    with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("a.json", " " * 5000)
        z.writestr("b.json", json.dumps(rows))
    assert len(history.read(f)) == 1
    for method in (zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA):
        other = io.BytesIO()
        with zipfile.ZipFile(other, "w", method) as z:
            z.writestr("a.json", json.dumps(rows))
        with pytest.raises(history.HistoryError):
            history.read(other)
    monkeypatch.setattr(history, "MAX_BYTES", 4000)
    with pytest.raises(history.HistoryError):
        history.read(f)


def test_import_history_from_the_app(web, seeded):  # noqa: F811
    assert "almeno 10 video" in web.get("/feed?group=picks").text
    seeded.upsert_videos([video(f"w{i}", "C2", published_at=iso_ago(hours=i + 1)) for i in range(40)])
    seeded.upsert_videos([video("n", published_at=iso_ago(hours=1))])
    data = json.dumps([entry(f"{i:011}", cid="C1", time=iso_ago(hours=i + 1)) for i in range(12)]).encode()
    html = web.post("/history", files={"file": ("watch-history.json", data)}).text
    assert "12 video visti" in html and "Cronologia importata" in html
    html = web.get("/feed").text
    assert html.count("badge pick") == 1 and "12 video visti o scelti" in html
    assert "Titolo n<" in web.get("/feed?group=picks").text
    assert "non c&#39;è la cronologia" in web.post("/history", files={"file": ("x.html", b"<html>")}).text
    assert "12 video visti" not in web.post("/history/delete").text and "badge pick" not in web.get("/feed").text
    web.post("/videos/b/playlists", data={"playlist": "P1"})
    assert seeded.card("b")["picked_at"]


def test_old_database_gets_new_columns(seeded):
    with seeded.tx() as c:
        c.execute("ALTER TABLE videos DROP COLUMN picked_at")
        c.execute("ALTER TABLE channels DROP COLUMN pick_views")
        c.execute("DROP TABLE history")
    db = DB(seeded.path)
    assert db.choice_count() == 0 and db.feed(group="picks")[0] == []


def test_every_sync_refreshes_the_picks(db, feed):
    from types import SimpleNamespace
    for n in range(10):
        feed.mark_opened(f"c1v{n}")
    yt = SimpleNamespace(auth=SimpleNamespace(connected=True), sync=lambda *a: [], playlists=lambda **k: [])
    Worker(feed, yt, None).sync_once()
    assert "C1" in picked(feed)

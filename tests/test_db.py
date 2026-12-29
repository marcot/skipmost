import stat

from app.db import CLICK, FAVORITE, PAGE_SIZE
from tests.conftest import video


def ids(page):
    return [r["id"] for r in page[0]]


def test_feed_order_and_filters(seeded):
    assert ids(seeded.feed()) == ["b", "a"]
    assert ids(seeded.feed(group="hidden")) == []
    seeded.toggle_favorite("C1", "2026-12-01T00:00:00Z")
    assert ids(seeded.feed(group="favorites")) == ["a"]
    assert ids(seeded.feed(q="DUE")) == ["b"]
    assert ids(seeded.feed(q="%")) == []
    seeded.hide("b")
    assert ids(seeded.feed()) == ["a"]


def test_pagination_with_equal_dates_has_no_gaps(seeded):
    seeded.upsert_videos([video(f"v{i:03}") for i in range(PAGE_SIZE * 2)])
    seen, cur = [], ""
    while True:
        page, cur = seeded.feed(cursor=cur)
        seen += [r["id"] for r in page]
        if not cur:
            break
    assert len(seen) == len(set(seen)) == PAGE_SIZE * 2 + 2


def test_unsubscribed_channel_disappears_but_favorite_survives(seeded):
    seeded.toggle_favorite("C1", "2026-12-01T00:00:00Z")
    seeded.replace_subscriptions([{"id": "C2", "title": "Due", "thumbnail": ""}])
    assert ids(seeded.feed()) == ["b"]
    seeded.replace_subscriptions([{"id": "C1", "title": "Uno", "thumbnail": ""}])
    assert seeded.channels()[0]["favorite_since"]


def test_clicks_come_before_favorites_and_promote(seeded):
    seeded.enqueue("a", FAVORITE, now=1)
    seeded.enqueue("b", FAVORITE, now=2)
    seeded.enqueue("b", CLICK, now=3)
    assert seeded.claim()[0] == "b"
    seeded.enqueue("b", CLICK)  # in corso: nessun doppione
    assert seeded.claim()[0] == "a"
    assert seeded.claim() is None


def test_restart_and_backoff(seeded):
    seeded.enqueue("a")
    assert seeded.claim() == ("a", 1)
    seeded.requeue_interrupted()
    assert seeded.claim() == ("a", 1)
    seeded.retry_later("a", 5e9, "429")
    assert seeded.claim() is None
    assert seeded.claim(now=6e9) == ("a", 2)


def test_favorites_skip_backlog_and_shorts(seeded):
    seeded.toggle_favorite("C1", "2026-12-02T00:00:00Z")
    seeded.upsert_videos([video("new", published_at="2026-12-05T00:00:00Z")])
    assert seeded.enqueue_favorites() == 1
    assert seeded.claim()[0] == "new"
    assert seeded.enqueue_favorites() == 0


def test_failed_regeneration_keeps_old_summary(seeded):
    seeded.enqueue("a")
    seeded.claim()
    seeded.finish("a", "done", overview="vecchio")
    seeded.enqueue("a")
    seeded.claim()
    seeded.finish("a", "error", error="boom")
    assert seeded.card("a")["overview"] == "vecchio"


def test_db_file_is_private(db):
    assert stat.S_IMODE(db.path.stat().st_mode) == 0o600


def test_views(seeded):
    from app.db import iso_ago
    seeded.upsert_videos([video("old1", published_at=iso_ago(days=3), category="10"),
                          video("new1", published_at=iso_ago(hours=2)),
                          video("new2", "C2", published_at=iso_ago(days=2)),
                          video("s1", "C2", published_at=iso_ago(hours=1), duration=30)])
    assert ids(seeded.feed(view="recent")) == ["new1"]
    assert ids(seeded.feed(view="new")) == ["new1", "new2"]  # uno per canale, Shorts esclusi
    assert ids(seeded.feed(view="10")) == ["old1"]
    seeded.mark_opened("new1")
    assert ids(seeded.feed(view="new")) == ["new2"]
    assert seeded.categories() == ["27", "10"]


def test_since_yesterday_starts_at_local_midnight(seeded, monkeypatch):
    import time
    from datetime import datetime, timedelta, timezone
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    try:
        start = (datetime.now() - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        for vid, minutes in (("in", 1), ("out", -1)):
            at = (start + timedelta(minutes=minutes)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            seeded.upsert_videos([video(vid, published_at=at)])
        assert ids(seeded.feed(view="yesterday")) == ["in"]
        seeded.toggle_saved("out")
        assert ids(seeded.feed(group="saved", view="yesterday")) == []
    finally:
        monkeypatch.undo()
        time.tzset()


def test_migration_adds_columns_and_refetches_category(tmp_path):
    import sqlite3
    from app.db import DB
    p = tmp_path / "x.db"
    c = sqlite3.connect(p)
    c.executescript("""CREATE TABLE channels(id TEXT PRIMARY KEY,title TEXT,thumbnail TEXT,subscribed INTEGER,favorite_since TEXT);
      CREATE TABLE videos(id TEXT PRIMARY KEY,channel_id TEXT,title TEXT,thumbnail TEXT,published_at TEXT,duration INTEGER,live TEXT,hidden INTEGER DEFAULT 0);
      INSERT INTO channels VALUES('C1','Uno','',1,NULL);
      INSERT INTO videos VALUES('a','C1','T','','2026-12-01T00:00:00Z',600,'none',0);""")
    c.close()
    db = DB(p)
    assert db.known_ids(["a"]) == set() and ids(db.feed()) == ["a"]
    db.upsert_videos([video("a")])
    assert DB(p).known_ids(["a"]) == {"a"}


def test_group_and_view_combine(seeded):
    from app.db import iso_ago
    for i, (cid, hours, kw) in enumerate([("C1", 3, {}), ("C1", 2, {}), ("C1", 1, {"duration": 30}), ("C2", 1, {})]):
        seeded.upsert_videos([video(f"n{i}", cid, published_at=iso_ago(hours=hours), **kw)])
    seeded.toggle_favorite("C1", "2026-12-01T00:00:00Z")
    assert ids(seeded.feed(view="new")) == ["n3", "n1"]
    assert ids(seeded.feed(group="favorites", view="new")) == ["n1"]
    seeded.hide("n0")
    assert ids(seeded.feed(group="hidden", view="new")) == ["n0"]
    seeded.finish("a", "done", overview="x")
    assert ids(seeded.feed(group="summarized", view="recent")) == []
    assert ids(seeded.feed(group="favorites", view="new", q="n3")) == []


def test_visit_rolls_over_after_a_pause(seeded):
    seeded.set("synced_at", 10_000)
    assert seeded.visit(now=20_000).get("mark") is None
    seeded.set("synced_at", 90_000)
    assert seeded.visit(now=20_600).get("mark") is None  # stessa visita
    v = seeded.visit(now=99_000)
    assert (v["mark"], v["last"]) == ("1970-01-02T00:50:00Z", 20_600)
    assert seeded.visit(now=99_100)["mark"] == v["mark"]


def test_old_transcripts_are_dropped_once(seeded):
    from app.db import DB
    seeded.save_transcript("a", "ar", [[0, "x"]])
    with seeded.tx() as c:
        c.execute("PRAGMA user_version=0")
    assert DB(seeded.path).transcript("a") is None
    seeded.save_transcript("a", "en", [[0, "x"]])
    assert DB(seeded.path).transcript("a")[0] == "en"


def test_saved_list(seeded):
    from app.db import DB
    assert [seeded.toggle_saved(v) for v in ("a", "b", "short")] == [True] * 3
    assert ids(seeded.feed(group="saved")) == seeded.saved() == ["short", "b", "a"]  # anche i brevi
    assert ids(seeded.feed(group="saved", view="27", q="titolo a")) == ["a"]
    seeded.hide("b")
    seeded.replace_subscriptions([{"id": "C2", "title": "Due", "thumbnail": ""}])
    assert ids(seeded.feed(group="saved")) == seeded.saved() == ["short", "a"]  # canale non più seguito
    seeded.hide("b", False)
    assert seeded.toggle_saved("a") is False and seeded.saved() == ["short", "b"]
    seeded.clear_saved()
    assert seeded.saved() == []
    seeded.clear_saved()  # svuotare una lista vuota non perde "Annulla"
    seeded.toggle_saved("b")
    when = seeded.card("b")["saved_at"]
    seeded.restore_saved()
    assert seeded.saved() == ["short", "b"] and seeded.card("b")["saved_at"] == when
    with seeded.tx() as c:
        c.execute("ALTER TABLE videos DROP COLUMN saved_at")
    assert DB(seeded.path).saved() == []

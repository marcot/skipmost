import threading
import time

import httpx
import pytest

from app.google_auth import AuthError, GoogleAuth
from app.youtube import YouTube, YouTubeError, link_id, parse_duration, sync_interval


def client(fn):
    return httpx.Client(transport=httpx.MockTransport(fn))


def connect(db, expires=9e9):
    db.set("token", {"access_token": "old", "refresh_token": "r", "expires_at": expires})


def test_device_flow(cfg, db):
    replies = [(428, {"error": "authorization_pending"}),
               (200, {"access_token": "a", "refresh_token": "r", "expires_in": 3600})]

    def h(req):
        if req.url.path == "/device/code":
            return httpx.Response(200, json={"device_code": "d", "user_code": "ABC", "interval": 5,
                                             "verification_url": "https://g/device", "expires_in": 900})
        s, b = replies.pop(0)
        return httpx.Response(s, json=b)

    a = GoogleAuth(cfg, db, client(h))
    assert a.start()["user_code"] == "ABC"
    assert a.poll()["user_code"] == "ABC"
    assert a.poll() and len(replies) == 1  # rispetta l'intervallo: nessuna seconda chiamata
    flow = db.get("device")
    db.set("device", flow | {"next_poll": 0})
    db.set("playlists", [{"id": "X", "title": "vecchio account", "count": 1}])
    assert a.poll() is None and a.connected and a.token() == "a"
    assert db.get("playlists") is None


def test_refresh_keeps_refresh_token(cfg, db):
    connect(db, expires=0)
    a = GoogleAuth(cfg, db, client(lambda r: httpx.Response(200, json={"access_token": "n", "expires_in": 3600})))
    assert a.token() == "n"
    assert db.get("token")["refresh_token"] == "r"


def test_revoked_vs_temporary_failure(cfg, db):
    connect(db, expires=0)
    a = GoogleAuth(cfg, db, client(lambda r: httpx.Response(503)))
    with pytest.raises(RuntimeError):
        a.token()
    assert a.connected
    db.set("playlists", [{"id": "X", "title": "vecchio account", "count": 1}])
    a.http = client(lambda r: httpx.Response(400, json={"error": "invalid_grant"}))
    with pytest.raises(AuthError):
        a.token()
    assert not a.connected
    assert db.get("playlists") is None


def test_duration_and_interval():
    assert parse_duration("PT1H2M3S") == 3723
    assert parse_duration("P1DT1S") == 86401
    assert parse_duration("P0D") == 0
    assert parse_duration(None) is None
    assert sync_interval(10) == 3600
    for n in (300, 1000):
        assert 86400 / sync_interval(n) * n <= 6000


def test_sync_survives_a_broken_channel(cfg, db):
    connect(db)
    calls = []

    def h(req):
        p, q = req.url.path.rsplit("/", 1)[1], req.url.params
        calls.append(p)
        if p == "subscriptions":
            tok = q.get("pageToken")
            n = "2" if tok else "1"
            return httpx.Response(200, json={"items": [{"snippet": {
                "title": f"Ch{n}", "resourceId": {"channelId": f"UCx{n}"}, "thumbnails": {}}}],
                **({} if tok else {"nextPageToken": "T"})})
        if p == "playlistItems":
            if q["playlistId"] == "UUx2":
                return httpx.Response(500, json={"error": {"message": "boom"}})
            return httpx.Response(200, json={"items": [{"contentDetails": {"videoId": "v1"}}]})
        return httpx.Response(200, json={"items": [{"id": "v1", "snippet": {
            "channelId": "UCx1", "title": "T", "publishedAt": "2026-12-01T00:00:00Z",
            "liveBroadcastContent": "none"}, "contentDetails": {"duration": "PT10M"}}]})

    yt = YouTube(GoogleAuth(cfg, db), db, client(h))
    assert yt.sync(True) == ["boom"]
    assert [r["id"] for r in db.feed()[0]] == ["v1"]
    yt.sync(False)
    assert calls.count("videos") == 1  # il video noto non si richiede di nuovo


def test_quota_message_and_playlist_duplicate(cfg, db):
    connect(db)
    posts = []

    def h(req):
        if req.method == "POST":
            posts.append(req)
            return httpx.Response(403, json={"error": {"message": "x", "errors": [{"reason": "quotaExceeded"}]}})
        return httpx.Response(200, json={"items": [{"id": "gia"}] if req.url.params["videoId"] == "dup" else []})

    yt = YouTube(GoogleAuth(cfg, db), db, client(h))
    assert yt.add_to_playlist("P", "dup") is False and not posts
    with pytest.raises(YouTubeError, match="Quota"):
        yt.add_to_playlist("P", "new")


def test_sync_is_incremental_and_skips_old_videos(cfg, db):
    from datetime import datetime, timezone
    from app import youtube as m
    connect(db)
    n = m.GROUP + 5
    db.replace_subscriptions([{"id": f"UC{i:03}", "title": str(i), "thumbnail": ""} for i in range(n)])
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    asked = []

    def h(req):
        q = req.url.params
        if req.url.path.endswith("playlistItems"):
            c = q["playlistId"][2:]
            return httpx.Response(200, json={"items": [
                {"contentDetails": {"videoId": f"new{c}", "videoPublishedAt": now}},
                {"contentDetails": {"videoId": f"old{c}", "videoPublishedAt": "2019-01-01T00:00:00Z"}}]})
        ids = q["id"].split(",")
        asked.extend(ids)
        return httpx.Response(200, json={"items": [{"id": i, "snippet": {
            "channelId": "UC" + i[3:], "title": i, "publishedAt": now}, "contentDetails": {"duration": "PT9M"}} for i in ids]})

    def count():
        with db.tx() as c:
            return c.execute("SELECT count(*) FROM videos").fetchone()[0]

    seen = []
    YouTube(GoogleAuth(cfg, db), db, client(h)).sync(False, lambda d, t: seen.append((d, t, count())))
    assert seen == [(0, n, 0), (m.GROUP, n, m.GROUP), (n, n, n)]
    assert not [i for i in asked if i.startswith("old")]


def test_playlists_are_cached_and_recent_first(cfg, db):
    connect(db)
    lists = []

    def h(req):
        p = req.url.path.rsplit("/", 1)[1]
        if req.method == "POST":
            return httpx.Response(200, json={"id": "N"})
        if p == "playlistItems":
            return httpx.Response(200, json={"items": []})
        lists.append(1)
        return httpx.Response(200, json={"items": [
            {"id": i, "snippet": {"title": i}, "contentDetails": {"itemCount": 3}} for i in "ABC"]})

    yt = YouTube(GoogleAuth(cfg, db), db, client(h))
    assert [p["id"] for p in yt.playlists()] == ["A", "B", "C"]
    yt.add_to_playlist("C", "v")
    assert [(p["id"], p["count"]) for p in yt.playlists()] == [("C", 4), ("A", 3), ("B", 3)]
    yt.create_playlist("Nuova")
    assert yt.playlists()[0] == {"id": "N", "title": "Nuova", "count": 0}
    assert len(lists) == 1
    yt.playlists(refresh=True)
    assert len(lists) == 2


def test_account_is_cached(cfg, db):
    connect(db)
    calls = []

    def h(req):
        calls.append(req.url.path)
        return httpx.Response(200, json={"items": [{"snippet": {
            "title": "Io", "thumbnails": {"default": {"url": "https://yt3.ggpht.com/x"}}}}]})

    yt = YouTube(GoogleAuth(cfg, db, client(h)), db, client(h))
    assert yt.account() == yt.account() == {"title": "Io", "thumbnail": "https://yt3.ggpht.com/x"}
    assert len(calls) == 1


def test_disconnect_waits_for_a_refresh_in_progress(cfg, db):
    connect(db, expires=0)
    db.set("device", {"device_code": "d"})
    refreshing, go_on, revoked = threading.Event(), threading.Event(), []

    def h(req):
        if req.url.path == "/revoke":
            revoked.append(req.content)
            return httpx.Response(200)
        refreshing.set()
        go_on.wait(5)
        return httpx.Response(200, json={"access_token": "n", "refresh_token": "r2", "expires_in": 3600})

    a = GoogleAuth(cfg, db, client(h))
    refresh = threading.Thread(target=a.token)
    leave = threading.Thread(target=a.disconnect)
    refresh.start()
    assert refreshing.wait(5)
    leave.start()
    leave.join(0.2)
    go_on.set()
    refresh.join(5)
    leave.join(5)
    assert not a.connected and db.get("device") is None
    assert revoked == [b"token=r2"]


@pytest.mark.parametrize("reply", [httpx.Response(503), httpx.ConnectError("offline")])
def test_disconnect_logs_a_failed_revocation(cfg, db, caplog, reply):
    connect(db)

    def h(_):
        if isinstance(reply, Exception):
            raise reply
        return reply

    a = GoogleAuth(cfg, db, client(h))
    a.disconnect()
    assert not a.connected and "myaccount.google.com" in caplog.text


def test_link_id():
    vid = "dQw4w9WgXcQ"
    for link in (f"https://www.youtube.com/watch?v={vid}&t=10s", f"youtube.com/watch?list=x&v={vid}", f" https://youtu.be/{vid}?si=a ",
                 f"https://m.youtube.com/shorts/{vid}", f"https://music.youtube.com/watch?v={vid}", f"http://youtube.com/live/{vid}/"):
        assert link_id(link) == vid, link
    for text in ("", vid, "elettriche", "https://youtube.com/@canale", "https://youtu.be/", "https://youtube.com/watch?v=corto",
                 f"https://evil.example/watch?v={vid}", f"https://youtube.com.evil.example/watch?v={vid}", "http://[", f"ftp://youtu.be/{vid}"):
        assert link_id(text) == "", text

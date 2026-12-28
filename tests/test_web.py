import httpx
import pytest
from fastapi.testclient import TestClient

from app.google_auth import GoogleAuth
from app.i18n import ago
from app.main import clock, create_app, local_host
from app.youtube import YouTubeError


class FakeYT:
    def __init__(self, cfg, db):
        self.auth = GoogleAuth(cfg, db)
        self.added, self.fail = [], None

    def playlists(self, refresh=False):
        return [{"id": "P1", "title": "<i>Mia</i>", "count": 3}]

    def account(self):
        return {"title": "Canale <b>mio", "thumbnail": ""}

    def create_playlist(self, title):
        return "NEW"

    def add_to_playlist(self, pid, vid):
        if self.fail:
            raise self.fail
        self.added.append((pid, vid))
        return True


@pytest.fixture
def web(cfg, seeded):
    seeded.set("token", {"access_token": "x", "refresh_token": "r", "expires_at": 9e9})
    yt = FakeYT(cfg, seeded)
    c = TestClient(create_app(cfg, seeded, yt, start_worker=False), base_url="http://homeserver:8080")
    c.headers["Accept-Language"] = "it-IT,it;q=0.9,en;q=0.8"
    c.yt = yt
    return c


def test_feed_links_open_in_new_tab(web):
    html = web.get("/").text
    assert 'href="https://www.youtube.com/watch?v=a" target="_blank" rel="noopener"' in html
    assert html.index("Titolo b") < html.index("Titolo a") and "Titolo short" not in html
    assert "Titolo short" in web.get("/?group=short").text
    assert web.get("/feed?q=zzz").text.count("<article") == 0


def test_model_output_is_escaped(web, seeded):
    seeded.enqueue("a")
    seeded.claim()
    seeded.finish("a", "done", overview="<script>x</script>", points=[{"t": 65, "text": "<b>y"}, {"t": None, "text": "z"}])
    card = web.get("/videos/a").text
    assert "<script>x" not in card and "&lt;script&gt;" in card and "Leggi il riassunto" in card
    html = web.get("/videos/a/summary").text
    assert "<script>x" not in html and "&lt;script&gt;" in html and "<b>y" not in html
    assert web.get("/videos/b/summary").status_code == 404
    assert "v=a&amp;t=65s" in html and ">1:05<" in html


def test_summarize_hide_favorite(web, seeded):
    html = web.post("/videos/a/summary").text
    assert "In coda" in html and "every 3s" in html
    gone = web.post("/videos/a/hide")
    assert 'id="v-a" hidden' in gone.text and '"id": "a"' in gone.headers["hx-trigger"]
    assert "Ripristina" not in web.post("/videos/a/hide", data={"undo": "1"}).text
    assert '"on": true' in web.post("/channels/C1/favorite").headers["hx-trigger"]
    assert web.post("/videos/nope/summary").status_code == 404


def test_playlists(web):
    html = web.get("/videos/a/playlists").text
    assert "&lt;i&gt;Mia" in html
    assert "Video aggiunto" in web.post("/videos/a/playlists", data={"playlist": "P1"}).text
    web.post("/videos/a/playlists", data={"title": "Nuova"})
    assert web.yt.added == [("P1", "a"), ("NEW", "a")]
    web.yt.fail = YouTubeError("Quota finita")
    assert "Playlist creata, ma" in web.post("/videos/a/playlists", data={"title": "N"}).text


def test_cross_origin_and_rebinding_blocked(web):
    assert web.post("/sync", headers={"Origin": "https://evil.com"}).status_code == 403
    assert web.post("/sync", headers={"Origin": "null"}).status_code == 403
    assert web.post("/sync", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert web.post("/sync", headers={"Origin": "http://homeserver:8080"}).status_code == 200
    assert web.get("/", headers={"Host": "evil.com"}).status_code == 403
    assert local_host("192.168.1.10:8080") and local_host("homeserver.local") and local_host("[::1]:80")
    assert not local_host("") and not local_host("a.local.evil.com")


def test_unconfigured_and_disconnected_pages(tmp_path):
    from app.config import Config
    c = TestClient(create_app(Config(data_dir=tmp_path), start_worker=False), base_url="http://localhost")
    assert "GOOGLE_CLIENT_ID" in c.get("/").text
    assert c.get("/healthz").json() == {"status": "ok"}


def test_formatting():
    assert (clock(5), clock(65), clock(3661)) == ("0:05", "1:05", "1:01:01")
    assert ago("2020-01-05T12:00:00Z") == "5 gen 2020"


def test_feed_fills_while_syncing(web, seeded):
    w = web.app.state.worker
    w.syncing, w.progress = True, (60, 845)
    assert "60 canali su 845" in web.get("/status").text
    with seeded.tx() as c:
        c.execute("DELETE FROM videos")
    assert "every 3s" in web.get("/feed").text
    assert "hx-push-url" not in web.get("/feed?poll=1").headers
    w.syncing = False
    assert "every 3s" not in web.get("/feed").text


def test_chips(web, seeded):
    html = web.get("/?view=27").text
    for name in ("Tutti i video", "Nascosti", "Caricamenti recenti", "Novità per te", "Istruzione"):
        assert f"<span>{name}</span>" in html
    assert 'value="27" checked' in html
    assert web.get("/feed?view=10").text.count("<article") == 0
    assert web.post("/videos/a/open").status_code == 204
    assert seeded.card("a")["opened_at"]


def test_hidden_list_and_restore(web, seeded):
    assert "Non hai nascosto" in web.get("/feed?group=hidden").text
    for v in ("a", "short"):
        web.post(f"/videos/{v}/hide")
    html = web.get("/feed?group=hidden").text
    assert html.count("<article") == 2 and "Titolo a" in html and "Titolo short" in html
    assert "Titolo a" not in web.get("/feed").text
    web.post("/videos/a/hide", data={"undo": "1"})
    assert "Titolo a" in web.get("/feed").text
    assert web.get("/feed?group=hidden").text.count("<article") == 1


def test_account_menu_shows_who_and_signs_out(web, seeded):
    page = web.get("/").text
    assert 'hx-get="/account"' in page and "Esci" in page
    assert "come Canale &lt;b&gt;mio" in web.get("/account").text
    seeded.set("account", {"title": "Mio", "thumbnail": ""})
    page = web.get("/").text
    assert "come Mio" in page and 'hx-get="/account"' not in page
    web.yt.auth.http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    assert web.post("/auth/disconnect").headers["hx-redirect"] == "/"
    page = web.get("/").text
    assert "Non collegato" in page and "Mio" not in page and "Titolo a" in page


def test_filters_combine_and_can_be_cleared(web, seeded):
    r = web.get("/feed?group=favorites&view=new&q=zz")
    assert r.headers["HX-Push-Url"] == "/?group=favorites&view=new&q=zz"
    assert 'class="button" href="/"' in r.text
    html = web.get("/?group=favorites&view=new").text
    assert html.count("checked>") == 2


def test_seen_means_watched_or_read(web, seeded):
    seeded.enqueue("a")
    seeded.claim()
    seeded.finish("a", "done", overview="x")
    web.post("/videos/b/summary")
    assert not seeded.card("a")["seen_at"] and not seeded.card("b")["seen_at"]
    assert 'class="card seen"' not in web.get("/feed").text
    web.get("/videos/a/summary")
    web.post("/videos/b/open")
    assert web.get("/feed").text.count('class="card seen"') == 2


def test_last_visit_line(web, seeded):
    a, b = seeded.card("a")["published_at"], seeded.card("b")["published_at"]
    assert a < b
    web.get("/")
    assert "ultima visita" not in web.get("/feed").text
    seeded.set("visit", {"mark": a, "last": 1.0, "at": 9e12})
    html = web.get("/feed").text
    assert html.index("Titolo b") < html.index("ultima visita") < html.index("Titolo a")
    assert "ultima visita" in web.get("/feed", params={"cursor": f"{b}|b"}).text  # segno tra due pagine
    seeded.set("visit", {"mark": b, "last": 1.0, "at": 9e12})
    assert "ultima visita" not in web.get("/feed").text  # niente di nuovo, niente segno


def test_missing_captions_are_not_a_failure(web, seeded):
    seeded.enqueue("a")
    seeded.claim()
    seeded.finish("a", "no_transcript", error="Questo video non ha sottotitoli.")
    html = web.get("/videos/a").text
    assert "state limit" in html and "state error" not in html and 'title="Riprova"' in html

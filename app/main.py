"""Route HTTP. L'app è pensata per la rete di casa: nessun login, nessuna esposizione su internet."""

import ipaddress
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from functools import partial
from html import escape
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import FastAPI, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import pass_context

from . import config, i18n
from .db import CLICK, DB
from .google_auth import AuthError, GoogleAuth
from .summarizer import Summarizer
from .worker import Worker
from .youtube import YouTube, YouTubeError

HERE = Path(__file__).parent
LOCAL_SUFFIXES = (".local", ".lan", ".home.arpa", ".internal", ".ts.net")
CSP = ("default-src 'self'; img-src 'self' data: https://*.ytimg.com https://*.ggpht.com "
       "https://*.googleusercontent.com; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
CATEGORIES = {
    "1": "Film e animazione", "2": "Auto e motori", "10": "Musica", "15": "Animali", "17": "Sport",
    "19": "Viaggi ed eventi", "20": "Giochi", "22": "Persone e blog", "23": "Commedia",
    "24": "Intrattenimento", "25": "Notizie e politica", "26": "Tutorial e stile", "27": "Istruzione",
    "28": "Scienza e tecnologia", "29": "Attivismo e non profit",
}


LIBRARY = [("", "Tutti i video"), ("favorites", "Canali preferiti"), ("summarized", "Con riassunto"),
           ("short", "Brevi, fino a 3 min"), ("hidden", "Nascosti")]


def clock(seconds):
    h, rest = divmod(int(seconds), 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"


def local_host(host, extra=()):
    """Accetta solo nomi di rete locale: blocca il DNS rebinding da siti esterni."""
    try:
        name = urlsplit(f"//{host}").hostname or ""
    except ValueError:
        return False
    if name in extra or (name and "." not in name and ":" not in name) or name.endswith(LOCAL_SUFFIXES):
        return True
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


def create_app(cfg=None, db=None, youtube=None, start_worker=True):
    cfg = cfg or config.load()
    db = db or DB(cfg.db_path)
    auth = youtube.auth if youtube else GoogleAuth(cfg, db)
    youtube = youtube or YouTube(auth, db)
    worker = Worker(db, youtube, Summarizer(cfg))
    extra_hosts = {h.strip() for h in os.environ.get("ALLOWED_HOSTS", "").split(",") if h.strip()}

    @asynccontextmanager
    async def lifespan(_):
        if start_worker:
            worker.start()
        yield
        worker.shutdown()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.worker = worker
    tpl = Jinja2Templates(directory=HERE / "templates")
    tpl.env.filters |= {"clock": clock, "fromjson": json.loads,
                        "ago": pass_context(lambda ctx, v: i18n.ago(v, ctx["lang"]))}
    tpl.env.globals["asset_v"] = int(max(f.stat().st_mtime for f in (HERE / "static").iterdir()))
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    def refuse(request, text):
        return PlainTextResponse(i18n.translate(text, i18n.request_lang(request)), 403)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = request.headers.get("host", "")
        if not local_host(host, extra_hosts):
            return refuse(request, "Host non consentito: aggiungilo ad ALLOWED_HOSTS.")
        if request.method not in ("GET", "HEAD"):
            origin = request.headers.get("origin")
            same = urlsplit(origin).netloc == host if origin else (
                request.headers.get("sec-fetch-site", "same-origin") == "same-origin")
            if not same:
                return refuse(request, "Origine non consentita.")
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        return response

    def render(request, name, **ctx):
        lang = i18n.request_lang(request)
        return tpl.TemplateResponse(request, name, ctx | {"lang": lang, "_": partial(i18n.translate, lang=lang)})

    def card_or_404(video_id):
        v = db.card(video_id)
        if not v:
            raise HTTPException(404, "Video non trovato")
        return v

    def is_syncing():
        return worker.syncing or worker.sync_now.is_set()

    def chips():
        names = [(c, CATEGORIES[c]) for c in db.categories() if c in CATEGORIES]
        return [("recent", "Caricamenti recenti"), ("new", "Novità per te"), *names]

    def feed_context(group, view, q, cursor=""):
        page, nxt = db.feed(group=group, view=view, q=q.strip(), cursor=cursor)
        params = {k: v for k, v in {"group": group, "view": view, "q": q.strip()}.items() if v}
        more = "/feed?" + urlencode(params | {"cursor": nxt}) if nxt else ""
        visit = db.get("visit") or {}
        mark, above = visit.get("mark"), cursor.partition("|")[0]
        seam = ""
        if mark and group != "hidden":
            # Il segno va tra un video più recente dell'ultima visita e il primo che c'era già.
            for v in page:
                if v["published_at"] <= mark:
                    seam = v["id"] if above > mark else ""
                    break
                above = v["published_at"]
        return {"videos": page, "more": more, "filters": params, "seam": seam, "last_visit": visit.get("last"), "synced_at": db.get("synced_at"),
                "syncing": is_syncing(), "poll": "/feed?" + urlencode(params | {"poll": "1"})}

    def status_context():
        return {"connected": auth.connected, "syncing": is_syncing(), "progress": worker.progress,
                "synced_at": db.get("synced_at"), "sync_error": db.get("sync_error", "")}

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request, group: str = "", view: str = "", q: str = ""):
        db.visit()
        return render(request, "index.html", channels=db.channels(), library=LIBRARY, chips=chips(), configured=auth.configured,
                      account=db.get("account"), load_account=auth.connected and not db.get("account"),
                      **feed_context(group, view, q), **{
                          k: v for k, v in status_context().items() if k not in ("synced_at", "syncing")})

    @app.get("/feed", response_class=HTMLResponse)
    def feed(request: Request, group: str = "", view: str = "", q: str = "", cursor: str = "",
             poll: str = ""):
        ctx = feed_context(group, view, q, cursor)
        response = render(request, "_feed.html", **ctx)
        if not cursor and not poll:
            response.headers["HX-Push-Url"] = "/" + ("?" + urlencode(ctx["filters"]) if ctx["filters"] else "")
        return response

    @app.get("/status", response_class=HTMLResponse)
    def status(request: Request):
        return render(request, "_status.html", **status_context())

    @app.post("/sync", response_class=HTMLResponse)
    def sync(request: Request):
        worker.request_sync()
        return render(request, "_status.html", **status_context() | {"syncing": True})

    @app.post("/lang")
    def set_lang(request: Request, lang: str = Form(...)):
        response = Response(status_code=204, headers={"HX-Refresh": "true"})
        # Scegliere la lingua del browser annulla l'eccezione: torna a comandare il browser.
        if lang not in i18n.LANGS or lang == i18n.browser_lang(request.headers.get("accept-language")):
            response.delete_cookie("lang")
        else:
            response.set_cookie("lang", lang, max_age=365 * 86400, httponly=True, samesite="lax")
        return response

    @app.get("/healthz")
    def healthz():
        db.get("synced_at")
        return {"status": "ok"}

    # --- account ---
    @app.get("/account", response_class=HTMLResponse)
    def account(request: Request):
        try:
            who = youtube.account()
        except (AuthError, YouTubeError, RuntimeError, httpx.HTTPError):
            who = None  # il nome è un di più: il menu funziona lo stesso
        return render(request, "_account.html", connected=auth.connected, account=who)

    @app.post("/auth/start", response_class=HTMLResponse)
    def auth_start(request: Request):
        try:
            return render(request, "_connect.html", configured=auth.configured, flow=auth.start())
        except AuthError as e:
            return render(request, "_connect.html", configured=auth.configured, error=str(e))
        except httpx.HTTPError:
            return render(request, "_connect.html", configured=auth.configured, error="Google non è raggiungibile.")

    @app.get("/auth/poll", response_class=HTMLResponse)
    def auth_poll(request: Request):
        try:
            flow = auth.poll()
        except AuthError as e:
            return render(request, "_connect.html", configured=auth.configured, error=str(e))
        except httpx.HTTPError:
            flow = db.get("device")
        if flow:
            return render(request, "_connect.html", configured=auth.configured, flow=flow)
        worker.request_sync()
        return Response(headers={"HX-Redirect": "/"})

    @app.post("/auth/disconnect")
    def auth_disconnect():
        auth.disconnect()
        return Response(headers={"HX-Redirect": "/"})

    # --- video ---
    @app.get("/videos/{video_id}", response_class=HTMLResponse)
    def card(request: Request, video_id: str):
        return render(request, "_card.html", v=card_or_404(video_id))

    @app.get("/videos/{video_id}/summary", response_class=HTMLResponse)
    def read_summary(request: Request, video_id: str):
        v = card_or_404(video_id)
        if not v["overview"]:
            raise HTTPException(404, "Riassunto non trovato")
        db.mark_seen(video_id)
        return render(request, "_reader.html", v=v)

    @app.post("/videos/{video_id}/summary", response_class=HTMLResponse)
    def summarize(request: Request, video_id: str):
        card_or_404(video_id)
        db.enqueue(video_id, CLICK)
        db.mark_opened(video_id)
        worker.job_ready.set()
        return render(request, "_card.html", v=card_or_404(video_id))

    @app.post("/videos/{video_id}/open", status_code=204)
    def opened(video_id: str):
        db.mark_opened(video_id)
        db.mark_seen(video_id)

    @app.post("/videos/{video_id}/hide", response_class=HTMLResponse)
    def hide(request: Request, video_id: str, undo: str = Form("")):
        card_or_404(video_id)
        db.hide(video_id, not undo)
        if undo:
            return render(request, "_card.html", v=card_or_404(video_id))
        # Resta un segnaposto invisibile: "Annulla" rimette la scheda al suo posto.
        return HTMLResponse(f'<article class="card" id="v-{escape(video_id)}" hidden></article>',
                            headers={"HX-Trigger": json.dumps({"videohidden": {"id": video_id}})})

    @app.post("/channels/{channel_id}/favorite")
    def favorite(channel_id: str):
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        db.toggle_favorite(channel_id, now)
        on = any(c["id"] == channel_id and c["favorite_since"] for c in db.channels())
        return Response(status_code=204, headers={
            "HX-Trigger": json.dumps({"favorite": {"channel": channel_id, "on": on}})})

    # --- playlist ---
    def dialog(request, video_id, refresh=False, **ctx):
        v = card_or_404(video_id)
        try:
            ctx["playlists"] = youtube.playlists(refresh)
        except (AuthError, YouTubeError, RuntimeError, httpx.HTTPError) as e:
            ctx.setdefault("error", str(e))
        return render(request, "_playlists.html", v=v, **ctx)

    @app.get("/videos/{video_id}/playlists", response_class=HTMLResponse)
    def playlists(request: Request, video_id: str, refresh: str = ""):
        return dialog(request, video_id, bool(refresh))

    @app.post("/videos/{video_id}/playlists", response_class=HTMLResponse)
    def add(request: Request, video_id: str, playlist: str = Form(""), title: str = Form("")):
        v = card_or_404(video_id)
        title = title.strip()[:150]
        if not playlist and not title:
            return dialog(request, video_id, error="Scrivi un nome per la nuova playlist.")
        try:
            pid = playlist or youtube.create_playlist(title)
        except (AuthError, YouTubeError, RuntimeError, httpx.HTTPError) as e:
            return dialog(request, video_id, error=str(e))
        for attempt in range(3):
            try:
                added = youtube.add_to_playlist(pid, video_id)
                break
            except (AuthError, YouTubeError, RuntimeError, httpx.HTTPError) as e:
                # Una playlist appena creata può risultare introvabile per qualche istante.
                if not playlist and getattr(e, "status", 0) == 404 and attempt < 2:
                    time.sleep(1.5)
                    continue
                prefix = "" if playlist else "Playlist creata, ma il video non è stato aggiunto: "
                return dialog(request, video_id, error=prefix + str(e))
        return render(request, "_playlists.html", v=v, pid=pid,
                      done="Video aggiunto." if added else "Il video era già in questa playlist.")

    return app

"""Route HTTP. L'app è pensata per la rete di casa: nessun login, nessuna esposizione su internet."""

import ipaddress
import json
import logging
import os
import time
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from functools import partial
from html import escape
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import pass_context

from . import config, history, i18n, picks
from .db import CLICK, DB
from .google_auth import AuthError, GoogleAuth
from .playlist_job import FAILURES, PlaylistJob, add_video
from .summarizer import Summarizer
from .worker import Worker
from .youtube import YouTube, link_id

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


LIBRARY = [("", "Tutti i video"), ("saved", "Da vedere"), ("picks", "Scelti per te"), ("favorites", "Canali preferiti"), ("summarized", "Con riassunto"),
           ("hidden", "Nascosti")]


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
    job = PlaylistJob(youtube)
    extra_hosts = {h.strip() for h in os.environ.get("ALLOWED_HOSTS", "").split(",") if h.strip()}

    @asynccontextmanager
    async def lifespan(_):
        if start_worker:
            worker.start()
        yield
        worker.shutdown()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.worker = worker
    app.state.playlist_job = job
    tpl = Jinja2Templates(directory=HERE / "templates")
    tpl.env.filters |= {"clock": clock, "fromjson": json.loads,
                        "ago": pass_context(lambda ctx, v: i18n.ago(v, ctx["lang"]))}
    tpl.env.filters["day"] = pass_context(lambda ctx, v: i18n.day(datetime.fromisoformat(v), ctx["lang"]))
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
        return [("recent", "Caricamenti recenti"), ("yesterday", "Da ieri"), ("new", "Novità per te"), *names]

    def feed_context(group, view, q, cursor=""):
        link = link_id(q)
        if link:  # un link mostra solo quel video, qualunque scheda sia accesa
            page, nxt = [db.card(link)] if db.in_feed(link) else [], ""
        else:
            page, nxt = db.feed(group=group, view=view, q=q.strip(), cursor=cursor)
        params = {k: v for k, v in {"group": group, "view": view, "q": q.strip()}.items() if v}
        more = "/feed?" + urlencode(params | {"cursor": nxt}) if nxt else ""
        visit = db.get("visit") or {}
        mark, above = visit.get("mark"), cursor.partition("|")[0]
        seam = ""
        if mark and not link and group not in ("hidden", "saved"):
            # Il segno va tra un video più recente dell'ultima visita e il primo che c'era già.
            for v in page:
                if v["published_at"] <= mark:
                    seam = v["id"] if above > mark else ""
                    break
                above = v["published_at"]
        return {"videos": page, "more": more, "filters": params, "seam": seam, "last_visit": visit.get("last"),
                "looking": link and not page,
                "learning": group == "picks" and db.choice_count() < picks.MIN_CHOICES,
                "saved_count": len(db.saved()) if group == "saved" and not cursor and not link else 0, "synced_at": db.get("synced_at"),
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
        # Solo una ricerca fatta nella pagina aggiunge da sola il video: con un indirizzo aperto da fuori serve un clic.
        ctx["auto_add"] = request.headers.get("hx-trigger") == "filters"
        response = render(request, "_feed.html", **ctx)
        if not cursor and not poll:
            response.headers["HX-Push-Url"] = "/" + ("?" + urlencode(ctx["filters"]) if ctx["filters"] else "")
        return response

    @app.post("/videos/add", response_class=HTMLResponse)
    def add_by_link(request: Request, q: str = Form("")):
        """Aggiunge al feed il video di un link. È un POST, che un altro sito non può inviare."""
        link, error = link_id(q), ""
        if link and not db.in_feed(link):
            try:
                if not db.known_ids([link]):
                    found = youtube.videos([link])
                    if found:
                        db.add_video(found[0])
                    else:
                        error = "Video non trovato: potrebbe essere privato o rimosso."
                if not error:
                    db.mark_added(link)
                    db.refresh_picks()
            except FAILURES as e:
                error = str(e)
        return render(request, "_feed.html", **feed_context("", "", q) | {"link_error": error})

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
        except FAILURES:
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
        job.forget()
        return Response(headers={"HX-Redirect": "/"})

    # --- cronologia di YouTube ---
    def history_dialog(request, **ctx):
        return render(request, "_history.html", history=db.history(), **ctx)

    @app.get("/history", response_class=HTMLResponse)
    def show_history(request: Request):
        return history_dialog(request)

    @app.post("/history", response_class=HTMLResponse)
    def import_history(request: Request, file: UploadFile = File(...)):
        try:
            db.add_history(history.read(file.file))
        except (history.HistoryError, zipfile.BadZipFile) as e:
            return history_dialog(request, error=str(e) if isinstance(e, history.HistoryError)
                                  else "In questo file non c'è la cronologia di YouTube.")
        db.refresh_picks()
        return history_dialog(request, done=True)

    @app.post("/history/delete", response_class=HTMLResponse)
    def delete_history(request: Request):
        db.clear_history()
        db.refresh_picks()
        return history_dialog(request)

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
        db.enqueue(video_id, CLICK, asked=True)
        worker.job_ready.set()
        return render(request, "_card.html", v=card_or_404(video_id))

    @app.get("/jobs")
    def jobs(request: Request, since: float = 0):
        """Esito dei riassunti chiesti, per le notifiche. La pagina ripassa l'ultimo `since` ricevuto."""
        say = partial(i18n.translate, lang=i18n.request_lang(request))
        if not since:  # prima visita: niente notifiche vecchie
            return {"since": time.time(), "pending": db.summary_events(time.time())[0], "events": []}
        pending, rows = db.summary_events(since)
        events = []
        for r in rows:
            if r["status"] == "done":
                message = say("Riassunto pronto: {title}", title=r["title"])
            elif r["status"] == "queued":
                message = f"{say('Riassunto in ritardo: {title}', title=r['title'])}. {say(r['error'])} {say('Riprovo da solo.')}"
            else:
                message = f"{say('Riassunto non riuscito: {title}', title=r['title'])}. {say(r['error'])}"
            events.append({"id": r["video_id"], "ok": r["status"] == "done", "message": message})
        return {"since": rows[-1]["event_at"] if rows else since, "pending": pending, "events": events}

    @app.post("/videos/{video_id}/open", status_code=204)
    def opened(video_id: str):
        db.mark_opened(video_id)
        db.mark_seen(video_id)

    @app.post("/videos/{video_id}/hide", response_class=HTMLResponse)
    def hide(request: Request, video_id: str, undo: str = Form("")):
        card_or_404(video_id)
        db.hide(video_id, not undo)
        if undo:
            response = render(request, "_card.html", v=card_or_404(video_id))
            response.headers["HX-Trigger"] = "videoshown"
            return response
        # Resta un segnaposto invisibile: "Annulla" rimette la scheda al suo posto.
        return HTMLResponse(f'<article class="card" id="v-{escape(video_id)}" hidden></article>',
                            headers={"HX-Trigger": json.dumps({"videohidden": {"id": video_id}})})

    # --- lista "Da vedere" ---
    @app.post("/videos/{video_id}/save")
    def save(video_id: str, on: str = Form("")):
        card_or_404(video_id)
        saved = db.toggle_saved(video_id, True if on else None)
        return Response(status_code=204, headers={
            "HX-Trigger": json.dumps({"saved": {"id": video_id, "on": saved}})})

    @app.get("/saved/bar", response_class=HTMLResponse)
    def saved_bar(request: Request):
        return render(request, "_saved_bar.html", saved_count=len(db.saved()))

    @app.post("/saved/clear")
    def clear_saved(undo: str = Form("")):
        db.restore_saved() if undo else db.clear_saved()
        return Response(status_code=204, headers={"HX-Trigger": "savedrestored" if undo else "savedcleared"})

    def job_dialog(request, error=""):
        lang, state = i18n.request_lang(request), job.state
        title = f"{i18n.translate('Da vedere', lang)}, {i18n.day(datetime.now(), lang)}"
        return render(request, "_saved_playlist.html", job=state, error=error, title=title, saved_count=len(db.saved()))

    @app.get("/saved/playlist", response_class=HTMLResponse)
    def saved_playlist(request: Request, poll: str = "", new: str = ""):
        if new:
            job.forget()
        state = job.state
        running = state and state.running
        if poll and running:
            return render(request, "_saved_progress.html", job=state)
        response = job_dialog(request)
        if state and not running and not state.error and not poll:
            job.forget()  # l'esito si mostra una volta, poi si può creare un'altra playlist
        if poll:
            response.headers["HX-Retarget"] = "#dialog-body"
            response.headers["HX-Reswap"] = "innerHTML"
            response.headers["HX-Trigger"] = json.dumps({"playlistended": {"ok": bool(state and not state.error)}})
        return response

    @app.post("/saved/playlist", response_class=HTMLResponse)
    def create_from_saved(request: Request, title: str = Form("")):
        title = title.strip()[:150]
        if job.state:
            job.resume()
        elif not title:
            return job_dialog(request, "Scrivi un nome per la nuova playlist.")
        elif not (ids := db.saved()):
            return job_dialog(request, "La lista è vuota.")
        else:
            job.start(title, ids)
        return job_dialog(request)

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
        except FAILURES as e:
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
        except FAILURES as e:
            return dialog(request, video_id, error=str(e))
        try:
            added = add_video(youtube, pid, video_id, fresh=not playlist)
        except FAILURES as e:
            prefix = "" if playlist else "Playlist creata, ma il video non è stato aggiunto: "
            return dialog(request, video_id, error=prefix + str(e))
        db.mark_picked(video_id)
        return render(request, "_playlists.html", v=v, pid=pid,
                      done="Video aggiunto." if added else "Il video era già in questa playlist.")

    return app

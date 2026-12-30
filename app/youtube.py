"""YouTube Data API v3: iscrizioni, video recenti e playlist."""

import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import httpx

API = "https://www.googleapis.com/youtube/v3/"
DAILY_BUDGET = 6000  # su 10.000: il resto serve per playlist e sync manuali
MIN_INTERVAL = 3600
HISTORY_DAYS = 30  # i video più vecchi non entrano nel feed
WORKERS = 12
GROUP = 60


def link_id(text):
    """ID del video se il testo è un link di YouTube, altrimenti ""."""
    text = text.strip()
    try:
        url = urlsplit(text if "://" in text else "https://" + text)
        host = (url.hostname or "").removeprefix("www.").removeprefix("m.").removeprefix("music.")
    except ValueError:
        return ""
    parts = url.path.strip("/").split("/")
    if url.scheme not in ("http", "https"):
        return ""
    if host == "youtu.be":
        found = parts[0]
    elif host not in ("youtube.com", "youtube-nocookie.com"):
        return ""
    elif parts[0] in ("shorts", "live", "embed", "v"):
        found = parts[1] if len(parts) > 1 else ""
    else:
        found = parse_qs(url.query).get("v", [""])[0]
    return found if re.fullmatch(r"[\w-]{11}", found, re.ASCII) else ""


class YouTubeError(Exception):
    def __init__(self, message, status=0, reason=""):
        super().__init__(message)
        self.status, self.reason = status, reason


def sync_interval(channels: int) -> int:
    """Secondi tra due sync: una chiamata per canale più un 20% per i dettagli dei video."""
    return max(MIN_INTERVAL, round(86400 * channels * 1.2 / DAILY_BUDGET))


def parse_duration(iso):
    m = re.fullmatch(r"P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", iso or "")
    if not m:
        return None
    w, d, h, mi, s = (int(x or 0) for x in m.groups())
    return (w * 7 + d) * 86400 + h * 3600 + mi * 60 + s


def best_thumb(thumbs, *order):
    for k in order or ("maxres", "standard", "high", "medium", "default"):
        if k in (thumbs or {}):
            return thumbs[k]["url"]
    return ""


class YouTube:
    def __init__(self, auth, db, http=None):
        self.auth, self.db = auth, db
        self.http = http or httpx.Client(timeout=20, limits=httpx.Limits(keepalive_expiry=60))

    def _call(self, method, resource, params, body=None, cost=1):
        for attempt in range(2):
            token = self.auth.token(force=attempt == 1)
            try:
                r = self.http.request(method, API + resource, params=params, json=body,
                                      headers={"Authorization": f"Bearer {token}"})
            except httpx.HTTPError as e:
                raise YouTubeError(f"YouTube non raggiungibile ({type(e).__name__})") from e
            self._count(cost)
            if r.status_code != 401:
                break
        if r.status_code >= 400:
            try:
                err = r.json()["error"]
                reason = (err.get("errors") or [{}])[0].get("reason", "")
                message = re.sub(r"<[^>]+>", "", err.get("message", ""))
            except (ValueError, KeyError, TypeError, AttributeError):
                reason, message = "", ""
            if reason == "quotaExceeded":
                message = "Quota giornaliera di YouTube esaurita: riparte a mezzanotte, ora del Pacifico."
            raise YouTubeError(message or f"Errore YouTube HTTP {r.status_code}", r.status_code, reason)
        return r.json()

    def _count(self, cost):
        day = datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
        with self.db.tx() as c:
            c.execute(
                """INSERT INTO kv VALUES (?,?) ON CONFLICT(key)
                   DO UPDATE SET value=CAST(value AS INTEGER)+?""", (f"quota:{day}", str(cost), cost))
            c.execute("DELETE FROM kv WHERE key LIKE 'quota:%' AND key<>?", (f"quota:{day}",))

    def _pages(self, resource, params):
        params = params | {"maxResults": 50}
        while True:
            data = self._call("GET", resource, params)
            yield from data.get("items", [])
            if not data.get("nextPageToken"):
                return
            params = params | {"pageToken": data["nextPageToken"]}

    def subscriptions(self):
        out = {}
        for it in self._pages("subscriptions", {"part": "snippet", "mine": "true"}):
            s = it["snippet"]
            cid = s["resourceId"]["channelId"]
            out[cid] = {"id": cid, "title": s["title"],
                        "thumbnail": best_thumb(s.get("thumbnails"), "default", "medium")}
        return list(out.values())

    def account(self):
        """Nome e immagine del canale collegato, salvati in locale."""
        saved = self.db.get("account")
        if saved is None:
            items = self._call("GET", "channels", {"part": "snippet", "mine": "true"}).get("items") or [{}]
            s = items[0].get("snippet", {})
            saved = {"title": s.get("title", ""), "thumbnail": best_thumb(s.get("thumbnails"), "default", "medium")}
            self.db.set("account", saved)
        return saved

    def recent_ids(self, channel_id, since=""):
        try:
            data = self._call("GET", "playlistItems", {
                "part": "contentDetails", "playlistId": "UU" + channel_id[2:], "maxResults": 25})
        except YouTubeError as e:
            if e.status == 404:  # canale senza video
                return []
            raise
        details = [i["contentDetails"] for i in data.get("items", [])]
        return [d["videoId"] for d in details if d.get("videoPublishedAt", since) >= since]

    def videos(self, ids):
        out = []
        for i in range(0, len(ids), 50):
            data = self._call("GET", "videos", {
                "part": "snippet,contentDetails", "id": ",".join(ids[i : i + 50]), "maxResults": 50})
            for it in data.get("items", []):
                s = it["snippet"]
                out.append({
                    "id": it["id"], "channel_id": s["channelId"], "channel": s.get("channelTitle", ""), "title": s["title"],
                    "thumbnail": best_thumb(s.get("thumbnails"), "medium", "high", "default"),
                    "published_at": s["publishedAt"],
                    "duration": parse_duration(it.get("contentDetails", {}).get("duration")),
                    "live": s.get("liveBroadcastContent", "none"),
                    "category": s.get("categoryId", ""),
                })
        return out

    def sync(self, refresh_subscriptions, progress=lambda done, total: None):
        """Aggiorna il feed a gruppi di canali, salvando ogni gruppo appena pronto.

        Un canale che fallisce non blocca gli altri; restituisce gli errori.
        """
        if refresh_subscriptions:
            self.db.replace_subscriptions(self.subscriptions())
            self.db.set("subs_at", time.time())
        channels = [c["id"] for c in self.db.channels()]
        since = (datetime.now(timezone.utc) - timedelta(days=HISTORY_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
        allowed, errors = set(channels), []

        def fetch(cid):
            try:
                return self.recent_ids(cid, since)
            except YouTubeError as e:
                if e.reason == "quotaExceeded":
                    raise
                errors.append(str(e))
                return []

        progress(0, len(channels))
        pool, details = ThreadPoolExecutor(WORKERS), ThreadPoolExecutor(4)
        try:
            # Nessuna attesa tra i gruppi: una risposta lenta non ferma gli altri canali.
            pending = []
            for done, job in enumerate(as_completed([pool.submit(fetch, c) for c in channels]), 1):
                pending += job.result()
                if done % GROUP and done < len(channels):
                    continue
                ids = list(dict.fromkeys(pending))
                pending = []
                known = self.db.known_ids(ids)
                fresh = [v for v in ids if v not in known]
                parts = [fresh[n : n + 50] for n in range(0, len(fresh), 50)]
                videos = [v for part in details.map(self.videos, parts) for v in part]
                self.db.upsert_videos([v for v in videos if v["channel_id"] in allowed])
                progress(done, len(channels))
        finally:
            pool.shutdown(cancel_futures=True)
            details.shutdown(cancel_futures=True)
        return errors

    # --- playlist ---
    def playlists(self, refresh=False):
        """Elenco salvato in locale (scaricarlo è lento), con le ultime usate in cima."""
        items = None if refresh else self.db.get("playlists")
        if items is None:
            items = self._fetch_playlists()
            self.db.set("playlists", items)
        used = self.db.get("playlists_used", [])
        rank = {pid: i for i, pid in enumerate(used)}
        return sorted(items, key=lambda p: rank.get(p["id"], len(rank)))

    def _remember(self, playlist_id, title=None):
        used = [p for p in self.db.get("playlists_used", []) if p != playlist_id]
        self.db.set("playlists_used", [playlist_id, *used][:8])
        items = self.db.get("playlists")
        if items is None:
            return
        if title is not None:
            items.insert(0, {"id": playlist_id, "title": title, "count": 0})
        else:
            for p in items:
                p["count"] += p["id"] == playlist_id
        self.db.set("playlists", items)

    def _fetch_playlists(self):
        return [{"id": p["id"], "title": p["snippet"]["title"], "count": p["contentDetails"]["itemCount"]}
                for p in self._pages("playlists", {"part": "snippet,contentDetails", "mine": "true"})]

    def create_playlist(self, title):
        pid = self._call("POST", "playlists", {"part": "snippet,status"}, {
            "snippet": {"title": title}, "status": {"privacyStatus": "private"}}, cost=50)["id"]
        self._remember(pid, title)
        return pid

    def add_to_playlist(self, playlist_id, video_id):
        """False se il video c'era già (YouTube altrimenti accetterebbe il doppione)."""
        found = self._call("GET", "playlistItems", {
            "part": "id", "playlistId": playlist_id, "videoId": video_id})
        if found.get("items"):
            return False
        self._insert(playlist_id, video_id)
        self._remember(playlist_id)
        return True

    def _insert(self, playlist_id, video_id):
        self._call("POST", "playlistItems", {"part": "snippet"}, {"snippet": {
            "playlistId": playlist_id,
            "resourceId": {"kind": "youtube#video", "videoId": video_id}}}, cost=50)

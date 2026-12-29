"""Due thread: sincronizzazione del feed e coda dei riassunti (un video alla volta)."""

import logging
import random
import threading
import time
from datetime import datetime, timedelta, timezone

from . import transcript
from .db import FAVORITE
from .google_auth import AuthError
from .summarizer import LLMError, LLMRetry
from .youtube import YouTubeError, sync_interval

log = logging.getLogger("skipmost")
MAX_ATTEMPTS = 5
FETCH_GAP = 5
CAPTIONS_WAIT = timedelta(hours=24)


def backoff(attempts):
    return min(60 * 2 ** (attempts - 1), 3600)


class Worker:
    def __init__(self, db, youtube, summarizer, fetch=transcript.fetch):
        self.db, self.youtube, self.summarizer, self.fetch = db, youtube, summarizer, fetch
        self.stop, self.sync_now, self.job_ready = (threading.Event() for _ in range(3))
        self.syncing = False
        self.progress = (0, 0)
        self.yt_pause_until = 0.0
        self.yt_blocks = 0
        self.threads = []

    def start(self):
        self.db.requeue_interrupted()
        for target in (self._sync_loop, self._job_loop):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self.threads.append(t)

    def shutdown(self):
        for e in (self.stop, self.sync_now, self.job_ready):
            e.set()
        for t in self.threads:
            t.join(3)

    # --- feed ---
    def request_sync(self):
        if self.syncing:
            return
        self.db.set("subs_at", 0)
        self.sync_now.set()

    def sync_once(self):
        if not self.youtube.auth.connected:
            return
        self.syncing = True
        try:
            refresh = time.time() - self.db.get("subs_at", 0) > 86400
            errors = self.youtube.sync(refresh, self._progress)
            self.db.set("sync_error", f"{len(errors)} canali non aggiornati: {errors[0]}" if errors else "")
            self.db.set("synced_at", time.time())
            if self.db.enqueue_favorites():
                self.job_ready.set()
            self.db.refresh_picks()
            self.youtube.playlists(refresh=True)
        except (AuthError, YouTubeError) as e:
            self.db.set("sync_error", str(e))
        except Exception as e:
            log.exception("sync non riuscito")
            self.db.set("sync_error", f"Aggiornamento non riuscito ({type(e).__name__}).")
        finally:
            self.db.set("sync_tried_at", time.time())
            self.syncing = False
            self.progress = (0, 0)

    def _progress(self, done, total):
        self.progress = (done, total)

    def _sync_loop(self):
        while not self.stop.is_set():
            wait = self.db.get("sync_tried_at", 0) + sync_interval(len(self.db.channels())) - time.time()
            if self.sync_now.is_set() or wait <= 0:
                self.sync_now.clear()
                self.sync_once()
                wait = 60
            self.sync_now.wait(max(1, min(wait, 60)))

    # --- riassunti ---
    def _job_loop(self):
        while not self.stop.is_set():
            self.job_ready.clear()
            try:
                worked = self.run_job()
            except Exception:
                log.exception("errore nella coda")
                worked = False
            if not worked:
                self.job_ready.wait(5)

    def run_job(self):
        job = self.db.claim()
        if not job:
            return False
        vid, attempts = job
        v = self.db.card(vid)
        try:
            cached = self.db.transcript(vid)
            if not cached:
                if time.time() < self.yt_pause_until:
                    raise transcript.RateLimited("In pausa: YouTube sta limitando le richieste.")
                cached = self.fetch(vid)
                self.yt_blocks = 0
                self.db.save_transcript(vid, *cached)
                self.stop.wait(FETCH_GAP * random.uniform(0.8, 1.4))
            overview, points, model = self.summarizer.summarize(v["title"], v["channel"], cached[1], cached[0],
                                                                 v["published_at"])
            self.db.finish(vid, "done", overview=overview, points=points, model=model)
        except transcript.RateLimited as e:
            if time.time() >= self.yt_pause_until:
                self.yt_blocks += 1
                self.yt_pause_until = time.time() + 300 * 2 ** min(self.yt_blocks - 1, 4)
            self._again(vid, attempts, str(e), self.yt_pause_until)
        except LLMRetry as e:
            self._again(vid, attempts, str(e), time.time() + max(e.after, backoff(attempts)))
        except transcript.NoTranscript as e:
            published = datetime.fromisoformat(v["published_at"])
            if v["priority"] == FAVORITE and datetime.now(timezone.utc) - published < CAPTIONS_WAIT:
                # I sottotitoli automatici arrivano qualche ora dopo la pubblicazione.
                self.db.retry_later(vid, time.time() + 7200, "In attesa dei sottotitoli automatici.")
            else:
                self.db.finish(vid, "no_transcript", error=str(e))
        except (LLMError, transcript.TranscriptError) as e:
            self.db.finish(vid, "error", error=str(e))
        except Exception as e:
            log.exception("riassunto non riuscito: %s", vid)
            self.db.finish(vid, "error", error=f"Errore imprevisto ({type(e).__name__}).")
        return True

    def _again(self, vid, attempts, error, when):
        if attempts >= MAX_ATTEMPTS:
            self.db.finish(vid, "error", error=error)
        else:
            self.db.retry_later(vid, when, error)

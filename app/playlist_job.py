"""Copia la lista "Da vedere" in una nuova playlist, in sottofondo: con molti video serve qualche minuto."""

import logging
import threading
import time
from dataclasses import dataclass, field

import httpx

from .google_auth import AuthError
from .youtube import YouTubeError

log = logging.getLogger(__name__)
PAUSE = 1.5
FAILURES = (AuthError, YouTubeError, RuntimeError, httpx.HTTPError)


def add_video(youtube, playlist_id, video_id, fresh=False):
    """Una playlist appena creata può risultare introvabile per qualche istante; altri errori sono passeggeri."""
    for attempt in range(3):
        try:
            return youtube.add_to_playlist(playlist_id, video_id)
        except YouTubeError as e:
            unready = fresh and e.status == 404 and e.reason != "videoNotFound"
            if attempt == 2 or not (unready or e.status == 409 or e.status >= 500):
                raise
            time.sleep(PAUSE)


@dataclass
class State:
    title: str
    left: list
    total: int
    pid: str = ""
    added: int = 0
    skipped: int = 0
    error: str = ""
    running: bool = field(default=True)

    @property
    def done(self):
        return self.total - len(self.left)


class PlaylistJob:
    """Un lavoro alla volta. Se si ferma a metà riprende dai video rimasti, sulla stessa playlist."""

    def __init__(self, youtube):
        self.youtube, self.state, self.lock = youtube, None, threading.Lock()

    def start(self, title, ids):
        with self.lock:
            if self.state and self.state.running:
                return
            self.state = State(title, list(ids), len(ids))
            self._launch()

    def resume(self):
        with self.lock:
            if self.state and not self.state.running:
                self.state.running, self.state.error = True, ""
                self._launch()

    def forget(self):
        with self.lock:
            if self.state and not self.state.running:
                self.state = None

    def _launch(self):
        threading.Thread(target=self._run, args=(self.state,), daemon=True, name="playlist").start()

    def _run(self, s):
        try:
            if not s.pid:
                s.pid = self.youtube.create_playlist(s.title)
            while s.left:
                try:
                    s.added += add_video(self.youtube, s.pid, s.left[0], fresh=not s.done)
                except YouTubeError as e:
                    # Un video rimosso o privato non deve fermare gli altri.
                    if e.status != 400 and e.reason != "videoNotFound":
                        raise
                    s.skipped += 1
                s.left.pop(0)
        except FAILURES as e:
            s.error = str(e)
        except Exception as e:
            log.exception("playlist non completata")
            s.error = f"Errore imprevisto ({type(e).__name__})."
        finally:
            s.running = False

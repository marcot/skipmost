"""Trascrizioni tramite yt-dlp (canale non ufficiale: tenere aggiornato il pacchetto)."""

import json

import yt_dlp
from yt_dlp.networking.exceptions import HTTPError
from yt_dlp.utils import DownloadError

BLOCK_SECONDS = 30


class NoTranscript(Exception):
    pass


class RateLimited(Exception):
    pass


class TranscriptError(Exception):
    pass


def choose_track(info):
    """Sottotitoli manuali in lingua originale, poi automatici originali, poi qualsiasi manuale."""
    manual = {k: v for k, v in (info.get("subtitles") or {}).items() if k != "live_chat"}
    auto = info.get("automatic_captions") or {}
    # I video doppiati hanno una traccia "-orig" per ogni doppiaggio: vale solo quella della lingua parlata.
    origs = [k for k in auto if k.endswith("-orig")]
    lang = info.get("language") or (origs[0] if origs else "").removesuffix("-orig")
    base = lang.split("-")[0]
    orig = next((k for k in origs if k.split("-")[0] == base), origs[0] if len(origs) == 1 else None)

    def match(tracks):
        return next((k for k in tracks if k == lang), None) or next(
            (k for k in tracks if base and k.split("-")[0] == base), None)

    for tracks, key in ((manual, match(manual)), (auto, orig or match(auto)),
                        (manual, next(iter(manual), None))):
        if key:
            url = next((f["url"] for f in tracks[key] if f.get("ext") == "json3"), None)
            if url:
                return key.removesuffix("-orig"), url
    raise NoTranscript("Questo video non ha sottotitoli.")


def parse_json3(raw):
    """Eventi json3 -> blocchi [secondo_iniziale, testo] di circa 30 secondi."""
    blocks = []
    for ev in json.loads(raw).get("events", []):
        text = " ".join("".join(s.get("utf8", "") for s in ev.get("segs") or []).split())
        if not text:
            continue
        start = int(ev.get("tStartMs", 0)) // 1000
        if blocks and start - blocks[-1][0] < BLOCK_SECONDS:
            blocks[-1][1] += " " + text
        else:
            blocks.append([start, text])
    return blocks


def fetch(video_id):
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "socket_timeout": 20,
            "ignore_no_formats_error": True, "cachedir": False}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
            track, url = choose_track(info)
            lang = info.get("language") or track  # la lingua del video, anche se i sottotitoli sono tradotti
            raw = ydl.urlopen(url).read()
    except HTTPError as e:
        if e.status == 429:
            raise RateLimited("YouTube sta limitando le richieste.") from e
        raise TranscriptError(f"Sottotitoli non scaricabili (HTTP {e.status}).") from e
    except DownloadError as e:
        msg = str(e)
        if "429" in msg or "not a bot" in msg:
            raise RateLimited("YouTube sta limitando le richieste.") from e
        raise TranscriptError(msg.removeprefix("ERROR: ")[:300]) from e
    if not raw.strip():
        raise RateLimited("YouTube ha restituito sottotitoli vuoti.")
    blocks = parse_json3(raw)
    if not blocks:
        raise NoTranscript("I sottotitoli di questo video sono vuoti.")
    return lang, blocks

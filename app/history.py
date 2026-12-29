"""Cronologia di YouTube dal file di Google Takeout: l'API non la fornisce."""

import html
import json
import re
import zipfile
from datetime import datetime, timedelta, timezone

MAX_BYTES = 300_000_000
WATCH = re.compile(r"[?&]v=([\w-]{11})(?:&|$)")
# Una voce della pagina HTML: video, canale e data; pubblicità e video rimossi non hanno il canale.
CELL = re.compile(r'body-1">[^<]*<a href="(https://www\.youtube\.com/watch[^"]*)">[^<]*</a><br>'
                  r'<a href="([^"]*/channel/[^"]*)">([^<]*)</a><br>([^<]{1,80})<')
MONTHS = {m: i for i, names in enumerate((
    "gen jan", "feb", "mar", "apr", "mag may", "giu jun", "lug jul", "ago aug", "set sep", "ott oct", "nov", "dic dec",
), 1) for m in names.split()}
ZONES = {"CET": 1, "CEST": 2, "BST": 1, "EST": -5, "EDT": -4, "CST": -6, "CDT": -5, "MST": -7, "MDT": -6, "PST": -8, "PDT": -7}


class HistoryError(Exception):
    pass


def _utc(value):
    """Data nel formato del database; vuota se non è valida o plausibile."""
    try:
        at = datetime.fromisoformat(str(value)[:40])
        at = at.astimezone(timezone.utc) if at.tzinfo else at.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError):
        return ""
    ok = 2005 <= at.year and at <= datetime.now(timezone.utc) + timedelta(days=1)
    return at.strftime("%Y-%m-%dT%H:%M:%S") if ok else ""


def _when(text):
    """"29 dic 2026, 08:52:22 CET" o "Dec 29, 2026, 8:52:22 AM CET" in ora UTC."""
    text = " ".join(html.unescape(text).split())
    month = next((MONTHS[w[:3].lower()] for w in re.findall(r"[^\W\d_]+", text) if w[:3].lower() in MONTHS), None)
    m = re.search(r"\b(\d{1,2})\b.*?\b(\d{4})\D+(\d{1,2}):(\d\d):(\d\d)(?: ([AP])M)?(?: (\w+))?", text)
    if not month or not m:
        return ""
    hour = int(m[3]) % 12 + 12 * (m[6] == "P") if m[6] else int(m[3])
    try:
        at = datetime(int(m[2]), month, int(m[1]), hour, int(m[4]), int(m[5]))
    except ValueError:
        return ""
    return (at - timedelta(hours=ZONES.get(m[7], 0))).isoformat()


def _html_entries(raw):
    for cell in raw.decode("utf-8", "replace").split('<div class="outer-cell')[1:]:
        m = CELL.search(cell)
        if m:
            yield {"titleUrl": html.unescape(m[1]), "time": _when(m[4]),
                   "subtitles": [{"name": m[3], "url": m[2]}],
                   "details": "Google Ads" in cell[m.end():]}


def _entries(raw):
    if b'class="outer-cell' in raw[:1_000_000]:
        return _rows(list(_html_entries(raw)))
    try:
        data = json.loads(raw)
    except ValueError:  # comprende un testo non UTF-8
        return []
    return _rows(data)


def _rows(data):
    out = {}
    for e in data if isinstance(data, list) else []:
        if not isinstance(e, dict):
            continue
        m = WATCH.search(str(e.get("titleUrl") or ""))
        channel = (e.get("subtitles") or [{}])[0] if isinstance(e.get("subtitles"), list) else {}
        # Senza canale il video è stato rimosso; con "details" è una pubblicità.
        if not m or not isinstance(channel, dict) or not channel.get("name") or e.get("details"):
            continue
        if "music.youtube.com" in e["titleUrl"]:
            continue
        row = {"video_id": m[1], "channel_id": str(channel.get("url") or "").rstrip("/").rpartition("/")[2],
               "watched_at": _utc(e.get("time"))}
        if row["channel_id"] and row["watched_at"] > out.get(m[1], row | {"watched_at": ""})["watched_at"]:
            out[m[1]] = row
    return list(out.values())


def read(file):
    """Accetta la cronologia in JSON o HTML, oppure direttamente l'archivio .zip di Takeout."""
    if zipfile.is_zipfile(file):
        best, room = [], MAX_BYTES  # limite sul totale dei byte estratti, non sulla dimensione dichiarata
        with zipfile.ZipFile(file) as z:
            for i in z.infolist():
                # Con bzip2 e LZMA zipfile può espandere in memoria più di quanto richiesto: Takeout non li usa.
                if i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    continue
                if i.filename.endswith((".json", ".html")) and room > 0:
                    with z.open(i) as f:
                        raw = f.read(room + 1)
                    room -= len(raw)
                    if room >= 0:
                        best = max(best, _entries(raw), key=len)
    else:
        file.seek(0)
        best = _entries(file.read(MAX_BYTES + 1))
    if best:
        return best
    raise HistoryError("In questo file non c'è la cronologia di YouTube.")

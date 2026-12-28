"""Persistenza SQLite. Una connessione per operazione: semplice e sicura tra thread."""

import json
import os
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS channels (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  thumbnail TEXT NOT NULL DEFAULT '',
  subscribed INTEGER NOT NULL DEFAULT 1,
  favorite_since TEXT
);
CREATE TABLE IF NOT EXISTS videos (
  id TEXT PRIMARY KEY,
  channel_id TEXT NOT NULL REFERENCES channels(id),
  title TEXT NOT NULL,
  thumbnail TEXT NOT NULL DEFAULT '',
  published_at TEXT NOT NULL,
  duration INTEGER,
  live TEXT NOT NULL DEFAULT 'none',
  hidden INTEGER NOT NULL DEFAULT 0,
  category TEXT,                   -- NULL = da scaricare
  opened_at TEXT,
  seen_at TEXT                     -- aperto su YouTube o riassunto letto
);
CREATE INDEX IF NOT EXISTS videos_by_date ON videos(published_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS videos_by_channel ON videos(channel_id, published_at DESC, id DESC);
CREATE TABLE IF NOT EXISTS transcripts (
  video_id TEXT PRIMARY KEY REFERENCES videos(id),
  lang TEXT NOT NULL,
  segments TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS summaries (
  video_id TEXT PRIMARY KEY REFERENCES videos(id),
  status TEXT NOT NULL,            -- queued | running | done | error | no_transcript
  priority INTEGER NOT NULL DEFAULT 0,
  queued_at REAL NOT NULL,
  not_before REAL NOT NULL DEFAULT 0,
  attempts INTEGER NOT NULL DEFAULT 0,
  overview TEXT NOT NULL DEFAULT '',
  points TEXT NOT NULL DEFAULT '[]',
  model TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

CLICK, FAVORITE = 1, 0
PAGE_SIZE = 24
VISIT_GAP = 1800  # ricaricare la pagina entro mezz'ora è la stessa visita
NOT_SHORT = "({0}.duration IS NULL OR {0}.duration=0 OR {0}.duration>180)"
GROUPS = {
    "short": "NOT " + NOT_SHORT,
    "summarized": "EXISTS (SELECT 1 FROM summaries x WHERE x.video_id={0}.id AND x.status='done')",
    "hidden": "1",
}

CARD_SQL = """
SELECT v.*, c.title AS channel, c.thumbnail AS channel_thumb, c.favorite_since,
       s.status, s.priority, s.overview, s.points, s.model, s.error
FROM videos v JOIN channels c ON c.id = v.channel_id
LEFT JOIN summaries s ON s.video_id = v.id
"""


def iso_ago(**delta):
    return (datetime.now(timezone.utc) - timedelta(**delta)).strftime("%Y-%m-%dT%H:%M:%SZ")


class DB:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        # Il file contiene il refresh token: leggibile solo dal proprietario.
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        os.chmod(path, 0o600)
        with self.tx() as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA)
            columns = {r["name"] for r in c.execute("PRAGMA table_info(videos)")}
            for name in ("category", "opened_at"):
                if name not in columns:
                    c.execute(f"ALTER TABLE videos ADD COLUMN {name} TEXT")
            if c.execute("PRAGMA user_version").fetchone()[0] < 1:
                # Per i video doppiati poteva esserci la trascrizione di un doppiaggio: si riscaricano al bisogno.
                c.execute("DELETE FROM transcripts")
                c.execute("PRAGMA user_version=1")
            if "seen_at" not in columns:
                c.execute("ALTER TABLE videos ADD COLUMN seen_at TEXT")
                # opened_at vale anche per chi ha solo chiesto il riassunto: quelli non contano come visti.
                c.execute("""UPDATE videos SET seen_at=opened_at
                             WHERE id NOT IN (SELECT video_id FROM summaries)""")

    @contextmanager
    def tx(self):
        c = sqlite3.connect(self.path, timeout=15)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA synchronous=NORMAL")  # sicuro con WAL, evita un fsync per ogni scrittura
        try:
            with c:
                yield c
        finally:
            c.close()

    # --- chiave/valore ---
    def get(self, key, default=None):
        with self.tx() as c:
            row = c.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key, value):
        with self.tx() as c:
            c.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (key, json.dumps(value)))

    def delete(self, key):
        with self.tx() as c:
            c.execute("DELETE FROM kv WHERE key=?", (key,))

    # --- canali ---
    def replace_subscriptions(self, channels):
        with self.tx() as c:
            c.execute("UPDATE channels SET subscribed=0")
            c.executemany(
                """INSERT INTO channels(id,title,thumbnail) VALUES (:id,:title,:thumbnail)
                   ON CONFLICT(id) DO UPDATE SET title=excluded.title,
                   thumbnail=excluded.thumbnail, subscribed=1""",
                channels,
            )

    def channels(self):
        with self.tx() as c:
            return c.execute(
                "SELECT * FROM channels WHERE subscribed=1 ORDER BY title COLLATE NOCASE"
            ).fetchall()

    def toggle_favorite(self, channel_id, now_iso):
        with self.tx() as c:
            c.execute(
                "UPDATE channels SET favorite_since=CASE WHEN favorite_since IS NULL THEN ? END WHERE id=?",
                (now_iso, channel_id),
            )

    # --- video ---
    def known_ids(self, ids):
        """Video già completi: esclude quelli senza categoria o con diretta non conclusa."""
        ids = list(ids)
        found = set()
        with self.tx() as c:
            for i in range(0, len(ids), 500):
                part = ids[i : i + 500]
                marks = ",".join("?" * len(part))
                found |= {
                    r[0]
                    for r in c.execute(
                        f"SELECT id FROM videos WHERE id IN ({marks}) AND live='none' AND category IS NOT NULL", part
                    )
                }
        return found

    def upsert_videos(self, videos):
        with self.tx() as c:
            c.executemany(
                """INSERT INTO videos(id,channel_id,title,thumbnail,published_at,duration,live,category)
                   VALUES (:id,:channel_id,:title,:thumbnail,:published_at,:duration,:live,:category)
                   ON CONFLICT(id) DO UPDATE SET title=excluded.title, thumbnail=excluded.thumbnail,
                   published_at=excluded.published_at, duration=excluded.duration, live=excluded.live,
                   category=excluded.category""",
                videos,
            )

    def hide(self, video_id, hidden=True):
        with self.tx() as c:
            c.execute("UPDATE videos SET hidden=? WHERE id=?", (int(hidden), video_id))

    def mark_opened(self, video_id):
        with self.tx() as c:
            c.execute("UPDATE videos SET opened_at=? WHERE id=?", (iso_ago(), video_id))

    def mark_seen(self, video_id):
        with self.tx() as c:
            c.execute("UPDATE videos SET seen_at=? WHERE id=?", (iso_ago(), video_id))

    def visit(self, now=None):
        """Registra una visita e restituisce la precedente: fin dove arrivava il feed e quando."""
        now = now or time.time()
        v = self.get("visit") or {}
        if now - v.get("at", 0) > VISIT_GAP:
            v = {"mark": v.get("reach"), "last": v.get("at")}
        # Il margine copre i video usciti mentre l'aggiornamento era in corso.
        reach = datetime.fromtimestamp((self.get("synced_at") or 0) - 600, timezone.utc) \
            if self.get("synced_at") else None
        self.set("visit", v | {"at": now, "reach": reach and reach.strftime("%Y-%m-%dT%H:%M:%SZ")})
        return v

    def categories(self):
        """Categorie presenti nel feed, dalla più frequente."""
        with self.tx() as c:
            return [r[0] for r in c.execute(
                f"""SELECT v.category FROM videos v JOIN channels c ON c.id=v.channel_id
                   WHERE c.subscribed=1 AND v.hidden=0 AND v.category<>'' AND {NOT_SHORT.format('v')}
                   GROUP BY v.category ORDER BY count(*) DESC""")]

    def card(self, video_id):
        with self.tx() as c:
            return c.execute(CARD_SQL + " WHERE v.id=?", (video_id,)).fetchone()

    def feed(self, *, group="", view="", q="", cursor=""):
        """`group` dice da quali video partire, `view` cosa mostrare tra quelli."""
        # I video brevi (soprattutto Shorts) compaiono solo dove li si cerca apposta.
        pool = GROUPS.get(group, NOT_SHORT) + f" AND {{0}}.hidden={int(group == 'hidden')}"
        where, args = ["c.subscribed=1", pool.format("v")], []
        if group == "favorites":
            where.append("c.favorite_since IS NOT NULL")
        if q:
            where.append("(instr(lower(v.title), lower(?)) OR instr(lower(c.title), lower(?)))")
            args += [q, q]
        if view == "recent":
            where.append("v.published_at>=?")
            args.append(iso_ago(days=1))
        elif view == "new":
            # Un solo video per canale, l'ultimo del gruppo, se non è ancora stato aperto.
            where.append(f"""v.opened_at IS NULL AND v.published_at>=? AND v.id=(
                SELECT w.id FROM videos w WHERE w.channel_id=v.channel_id AND {pool.format('w')}
                ORDER BY w.published_at DESC, w.id DESC LIMIT 1)""")
            args.append(iso_ago(days=7))
        elif view:
            where.append("v.category=?")
            args.append(view)
        if cursor:
            date, _, vid = cursor.partition("|")
            where.append("(v.published_at, v.id) < (?, ?)")
            args += [date, vid]
        sql = f"{CARD_SQL} WHERE {' AND '.join(where)} ORDER BY v.published_at DESC, v.id DESC LIMIT ?"
        with self.tx() as c:
            rows = c.execute(sql, (*args, PAGE_SIZE + 1)).fetchall()
        page = rows[:PAGE_SIZE]
        more = len(rows) > PAGE_SIZE
        return page, (f"{page[-1]['published_at']}|{page[-1]['id']}" if more else "")

    # --- trascrizioni ---
    def transcript(self, video_id):
        with self.tx() as c:
            row = c.execute("SELECT * FROM transcripts WHERE video_id=?", (video_id,)).fetchone()
        return (row["lang"], json.loads(row["segments"])) if row else None

    def save_transcript(self, video_id, lang, segments):
        with self.tx() as c:
            c.execute(
                "INSERT OR REPLACE INTO transcripts VALUES (?,?,?)",
                (video_id, lang, json.dumps(segments, ensure_ascii=False)),
            )

    # --- coda riassunti ---
    def enqueue(self, video_id, priority=CLICK, now=None):
        """Mette in coda; un click su un job già in coda lo promuove, uno in corso resta com'è."""
        with self.tx() as c:
            c.execute(
                """INSERT INTO summaries(video_id,status,priority,queued_at) VALUES (?,'queued',?,?)
                   ON CONFLICT(video_id) DO UPDATE SET status='queued',
                   priority=max(priority,excluded.priority), queued_at=excluded.queued_at,
                   not_before=0, attempts=0, error=''
                   WHERE summaries.status<>'running'""",
                (video_id, priority, now or time.time()),
            )

    def enqueue_favorites(self):
        with self.tx() as c:
            return c.execute(
                """INSERT INTO summaries(video_id,status,priority,queued_at)
                   SELECT v.id,'queued',?,? FROM videos v JOIN channels c ON c.id=v.channel_id
                   WHERE c.subscribed=1 AND c.favorite_since IS NOT NULL
                     AND v.published_at>=c.favorite_since AND v.live='none' AND v.hidden=0
                     AND (v.duration IS NULL OR v.duration=0 OR v.duration>180)
                     AND NOT EXISTS (SELECT 1 FROM summaries s WHERE s.video_id=v.id)""",
                (FAVORITE, time.time()),
            ).rowcount

    def claim(self, now=None):
        now = now or time.time()
        with self.tx() as c:
            row = c.execute(
                """UPDATE summaries SET status='running', attempts=attempts+1 WHERE video_id=(
                     SELECT video_id FROM summaries WHERE status='queued' AND not_before<=?
                     ORDER BY priority DESC, queued_at LIMIT 1)
                   RETURNING video_id, attempts""",
                (now,),
            ).fetchone()
        return (row["video_id"], row["attempts"]) if row else None

    def requeue_interrupted(self):
        with self.tx() as c:
            c.execute(
                "UPDATE summaries SET status='queued', attempts=max(attempts-1,0) WHERE status='running'"
            )

    def retry_later(self, video_id, not_before, error):
        with self.tx() as c:
            c.execute(
                "UPDATE summaries SET status='queued', not_before=?, error=? WHERE video_id=?",
                (not_before, error, video_id),
            )

    def finish(self, video_id, status, *, overview="", points=(), model="", error=""):
        """Un errore non cancella il riassunto precedente (utile con Rigenera)."""
        with self.tx() as c:
            if status == "done":
                c.execute(
                    """UPDATE summaries SET status='done', priority=0, error='', overview=?, points=?, model=?
                       WHERE video_id=?""",
                    (overview, json.dumps(list(points), ensure_ascii=False), model, video_id),
                )
            else:
                c.execute(
                    "UPDATE summaries SET status=?, priority=0, error=? WHERE video_id=?",
                    (status, error, video_id),
                )

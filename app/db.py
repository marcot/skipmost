"""Persistenza SQLite. Una connessione per operazione: semplice e sicura tra thread."""

import json
import os
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import picks

SCHEMA = """
CREATE TABLE IF NOT EXISTS channels (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  thumbnail TEXT NOT NULL DEFAULT '',
  subscribed INTEGER NOT NULL DEFAULT 1,
  favorite_since TEXT,
  pick_views INTEGER               -- video visti o scelti in un anno; NULL = canale non segnalato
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
  seen_at TEXT,                    -- aperto su YouTube o riassunto letto
  saved_at TEXT,                   -- nella lista "Da vedere"
  picked_at TEXT,                  -- messo in lista o in una playlist: conta come scelta
  added_at TEXT                    -- aggiunto al feed incollando il link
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
  error TEXT NOT NULL DEFAULT '',
  asked INTEGER NOT NULL DEFAULT 0, -- chiesto dall'utente: l'esito si notifica
  event_at REAL                     -- quando c'è stato qualcosa da notificare: primo intoppo o fine
);
CREATE TABLE IF NOT EXISTS history (   -- cronologia importata da Google Takeout
  video_id TEXT PRIMARY KEY,
  channel_id TEXT NOT NULL,
  watched_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS history_by_channel ON history(channel_id);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

CLICK, FAVORITE = 1, 0
PAGE_SIZE = 24
VISIT_GAP = 1800  # ricaricare la pagina entro mezz'ora è la stessa visita
NOT_SHORT = "({0}.duration IS NULL OR {0}.duration=0 OR {0}.duration>180)"
# Un video aggiunto con il link resta nel feed anche se è breve o di un canale non seguito.
IN_FEED = "({0}.added_at IS NOT NULL OR " + NOT_SHORT + ")"
FOLLOWED = "(c.subscribed=1 OR v.added_at IS NOT NULL)"
# Quando un video è stato scelto: aperto, riassunto, letto, messo in lista o in una playlist, aggiunto con il link.
# Vuoto se mai.
CHOSEN_AT = "max(coalesce(opened_at,''), coalesce(picked_at,''), coalesce(seen_at,''), coalesce(added_at,''))"
GROUPS = {
    "saved": "{0}.saved_at IS NOT NULL",
    "picks": """{0}.channel_id IN (SELECT id FROM channels WHERE pick_views IS NOT NULL) AND {0}.seen_at IS NULL
                AND NOT EXISTS (SELECT 1 FROM history h WHERE h.video_id={0}.id) AND """ + NOT_SHORT,
    "summarized": "EXISTS (SELECT 1 FROM summaries x WHERE x.video_id={0}.id AND x.status='done')",
    "hidden": "1",
}

CARD_SQL = """
SELECT v.*, c.subscribed, c.title AS channel, c.thumbnail AS channel_thumb, c.favorite_since,
       CASE WHEN v.seen_at IS NULL AND NOT EXISTS (SELECT 1 FROM history h WHERE h.video_id=v.id)
            THEN c.pick_views END AS pick,
       s.status, s.priority, s.overview, s.points, s.model, s.error,
       CASE WHEN s.status='queued' THEN (SELECT count(*) FROM summaries o WHERE o.status='running'
            OR (o.status='queued' AND o.not_before<=CAST(strftime('%s','now') AS REAL)
                AND (-o.priority, o.queued_at)<(-s.priority, s.queued_at))) END AS ahead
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
            for name in ("category", "opened_at", "saved_at", "picked_at", "added_at"):
                if name not in columns:
                    c.execute(f"ALTER TABLE videos ADD COLUMN {name} TEXT")
            if "pick_views" not in {r["name"] for r in c.execute("PRAGMA table_info(channels)")}:
                c.execute("ALTER TABLE channels ADD COLUMN pick_views INTEGER")
            if "asked" not in {r["name"] for r in c.execute("PRAGMA table_info(summaries)")}:
                c.execute("ALTER TABLE summaries ADD COLUMN asked INTEGER NOT NULL DEFAULT 0")
                c.execute("ALTER TABLE summaries ADD COLUMN event_at REAL")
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

    # --- lista "Da vedere" ---
    def toggle_saved(self, video_id, on=None):
        """Mette o toglie dalla lista; restituisce se ora c'è."""
        with self.tx() as c:
            was = c.execute("SELECT saved_at FROM videos WHERE id=?", (video_id,)).fetchone()[0]
            on = not was if on is None else on
            when = (was or iso_ago()) if on else None
            c.execute("UPDATE videos SET saved_at=?, picked_at=? WHERE id=?", (when, when, video_id))
        return on

    def saved(self):
        with self.tx() as c:
            return [r[0] for r in c.execute("""SELECT id FROM videos WHERE saved_at IS NOT NULL AND hidden=0
                                               ORDER BY published_at DESC, id DESC""")]

    def clear_saved(self):
        with self.tx() as c:
            old = dict(c.execute("SELECT id, saved_at FROM videos WHERE saved_at IS NOT NULL").fetchall())
            c.execute("UPDATE videos SET saved_at=NULL WHERE saved_at IS NOT NULL")
            if old:  # per "Annulla"
                c.execute("INSERT OR REPLACE INTO kv VALUES ('cleared',?)", (json.dumps(old),))

    def restore_saved(self):
        old = self.get("cleared") or {}
        with self.tx() as c:
            c.executemany("UPDATE videos SET saved_at=? WHERE id=? AND saved_at IS NULL",
                          [(when, vid) for vid, when in old.items()])
            c.execute("DELETE FROM kv WHERE key='cleared'")

    # --- "Scelti per te" ---
    def mark_picked(self, video_id):
        with self.tx() as c:
            c.execute("UPDATE videos SET picked_at=? WHERE id=?", (iso_ago(), video_id))

    def choice_count(self):
        with self.tx() as c:
            return c.execute(f"""SELECT (SELECT count(*) FROM videos WHERE {CHOSEN_AT}<>'')
                                + (SELECT count(*) FROM history)""").fetchone()[0]

    def refresh_picks(self):
        """Sceglie i canali da segnalare in "Scelti per te"."""
        ready = self.choice_count() >= picks.MIN_CHOICES
        with self.tx() as c:
            c.create_function("weight", 1, picks.weight, deterministic=True)
            rows = [dict(r) for r in c.execute(
                f"""WITH choices AS (   -- un video scelto nell'app e presente nella cronologia conta una volta
                      SELECT channel_id, max(at) AS at FROM (
                        SELECT id, channel_id, {CHOSEN_AT} AS at FROM videos
                        UNION ALL SELECT video_id, channel_id, watched_at FROM history)
                      WHERE at>=:year GROUP BY id),
                    liked AS (
                      SELECT channel_id, count(*) AS n, sum(weight(julianday('now')-julianday(at))) AS weight
                      FROM choices GROUP BY channel_id),
                    feed AS (
                      SELECT channel_id, count(*) AS published, sum(published_at>=:fortnight) AS volume
                      FROM videos v WHERE published_at>=:month AND {NOT_SHORT.format('v')} GROUP BY channel_id)
                    SELECT c.id, c.favorite_since IS NOT NULL AS star, coalesce(liked.n, 0) AS n,
                           coalesce(liked.weight, 0) AS weight, coalesce(feed.published, 0) AS published,
                           coalesce(feed.volume, 0) AS volume
                    FROM channels c LEFT JOIN feed ON feed.channel_id=c.id LEFT JOIN liked ON liked.channel_id=c.id
                    WHERE c.subscribed=1""",
                {"year": iso_ago(days=365), "month": iso_ago(days=30), "fortnight": iso_ago(days=14)})] if ready else []
            count = {r["id"]: r["n"] for r in rows}
            c.execute("UPDATE channels SET pick_views=NULL WHERE pick_views IS NOT NULL")
            c.executemany("UPDATE channels SET pick_views=? WHERE id=?", [(count[i], i) for i in picks.rank(rows)])

    def add_history(self, rows):
        with self.tx() as c:
            c.executemany("""INSERT INTO history(video_id,channel_id,watched_at)
                             VALUES (:video_id,:channel_id,:watched_at)
                             ON CONFLICT(video_id) DO UPDATE SET channel_id=excluded.channel_id, watched_at=max(watched_at, excluded.watched_at)""", rows)

    def clear_history(self):
        with self.tx() as c:
            c.execute("DELETE FROM history")

    def history(self):
        with self.tx() as c:
            return dict(c.execute("SELECT count(*) AS n, min(watched_at) AS first, max(watched_at) AS last FROM history").fetchone())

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
                   WHERE {FOLLOWED} AND v.hidden=0 AND v.category<>'' AND {IN_FEED.format('v')}
                   GROUP BY v.category ORDER BY count(*) DESC""")]

    def in_feed(self, video_id):
        """Se il video si trova già da qualche parte nell'app: feed, "Da vedere" o nascosti."""
        with self.tx() as c:
            return c.execute(f"""SELECT 1 FROM videos v JOIN channels c ON c.id=v.channel_id WHERE v.id=? AND (
                                 v.hidden=1 OR v.saved_at IS NOT NULL OR ({FOLLOWED} AND {IN_FEED.format('v')}))""",
                             (video_id,)).fetchone() is not None

    def add_video(self, video):
        """Salva un video trovato con il link; se il canale non è seguito, resta fuori dalle iscrizioni."""
        with self.tx() as c:
            c.execute("INSERT OR IGNORE INTO channels(id,title,subscribed) VALUES (:channel_id,:channel,0)", video)
        self.upsert_videos([video])

    def mark_added(self, video_id):
        with self.tx() as c:
            c.execute("UPDATE videos SET added_at=? WHERE id=?", (iso_ago(), video_id))

    def card(self, video_id):
        with self.tx() as c:
            return c.execute(CARD_SQL + " WHERE v.id=?", (video_id,)).fetchone()

    def feed(self, *, group="", view="", q="", cursor=""):
        """`group` dice da quali video partire, `view` cosa mostrare tra quelli."""
        # I video brevi (soprattutto Shorts) restano fuori, salvo quelli scelti dall'utente.
        pool = GROUPS.get(group, IN_FEED) + f" AND {{0}}.hidden={int(group == 'hidden')}"
        where, args = [pool.format("v")], []
        if group != "saved":  # ciò che hai messo in lista resta anche se lasci il canale
            where.append(FOLLOWED)
        if group == "favorites":
            where.append("c.favorite_since IS NOT NULL")
        if q:
            where.append("(instr(lower(v.title), lower(?)) OR instr(lower(c.title), lower(?)))")
            args += [q, q]
        if view == "recent":
            where.append("v.published_at>=?")
            args.append(iso_ago(days=1))
        elif view == "yesterday":  # dalla mezzanotte di ieri, nel fuso orario di TZ
            start = (datetime.now() - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            where.append("v.published_at>=?")
            args.append(start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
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
    def enqueue(self, video_id, priority=CLICK, now=None, asked=False):
        """Mette in coda; un click su un job già in coda lo promuove, uno in corso resta com'è.

        `asked`: l'ha chiesto l'utente, quindi il video conta come aperto e l'esito va notificato."""
        with self.tx() as c:
            c.execute(
                """INSERT INTO summaries(video_id,status,priority,queued_at,asked) VALUES (?,'queued',?,?,?)
                   ON CONFLICT(video_id) DO UPDATE SET status='queued',
                   priority=max(priority,excluded.priority), queued_at=excluded.queued_at,
                   not_before=0, attempts=0, error='', asked=excluded.asked, event_at=NULL
                   WHERE summaries.status<>'running'""",
                (video_id, priority, now or time.time(), int(asked)),
            )
            if asked:
                c.execute("UPDATE videos SET opened_at=? WHERE id=?", (iso_ago(), video_id))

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
                """UPDATE summaries SET status='queued', not_before=?, error=?,
                   event_at=CASE WHEN asked THEN coalesce(event_at,?) END WHERE video_id=?""",
                (not_before, error, time.time(), video_id),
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
            c.execute("UPDATE summaries SET event_at=? WHERE video_id=? AND asked", (time.time(), video_id))

    def summary_events(self, since):
        """Riassunti chiesti dall'utente: quanti mancano e che cosa è successo dopo `since` (al massimo un giorno)."""
        with self.tx() as c:
            pending = c.execute("SELECT count(*) FROM summaries WHERE asked AND status IN ('queued','running')").fetchone()[0]
            return pending, c.execute(
                """SELECT s.video_id, v.title, s.status, s.error, s.event_at FROM summaries s JOIN videos v ON v.id=s.video_id
                   WHERE s.asked AND s.event_at>? AND s.status<>'running' ORDER BY s.event_at""",
                (max(since, time.time() - 86400),)).fetchall()

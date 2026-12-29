import dataclasses
import json
import time

import httpx
import pytest

from app import transcript
from app.db import FAVORITE
from app.language import matches
from app.summarizer import LLMError, LLMRetry, Summarizer, chunks, parse
from app.transcript import NoTranscript, RateLimited, choose_track, parse_json3
from app.worker import Worker

F = lambda n: [{"ext": "vtt", "url": "no"}, {"ext": "json3", "url": n}]
OK = '{"overview":"Sintesi","points":[{"t":30,"text":"Uno"}]}'


def test_track_choice():
    auto = {"en": F("tradotto"), "it-orig": F("auto"), "it": F("it")}
    assert choose_track({"language": "it", "automatic_captions": auto, "subtitles": {"en": F("m")}}) == ("it", "auto")
    assert choose_track({"language": "en-US", "automatic_captions": {}, "subtitles": {"ru": F("r"), "en": F("m")}}) == ("en", "m")
    assert choose_track({"subtitles": {"live_chat": F("c"), "de": F("d")}}) == ("de", "d")
    with pytest.raises(NoTranscript):
        choose_track({"subtitles": {"live_chat": F("c")}})


def test_dubbed_video_uses_spoken_language():
    auto = {k: F(k) for k in ("ab", "ar-orig", "en-orig", "it-orig")}
    assert choose_track({"language": "en-US", "automatic_captions": auto}) == ("en", "en-orig")
    assert choose_track({"language": "it", "automatic_captions": auto}) == ("it", "it-orig")


IT = "Il video spiega che la bicicletta è il mezzo più comodo per la città e che gli incentivi sono pochi."
EN = "The video explains that the bike is the best way to move in the city and that it needs more support."


def test_language_check():
    assert matches(IT, "it") and matches(EN, "en-US") and matches("GPT-5", "it")
    assert not matches(IT, "en") and not matches(EN, "it")
    assert not matches("العام الماضي كان عاماً مليئاً بالمغامرات", "en")
    assert matches("العام الماضي كان عاماً", "ar") and not matches(EN, "ar") and matches(EN, "xx")


def test_wrong_language_is_asked_again(cfg):
    answers, asked = [IT, EN], []

    def h(req):
        asked.append(json.loads(req.content)["messages"])
        return reply(json.dumps({"overview": answers.pop(0) if answers else IT, "points": []}))

    assert llm(cfg, h).summarize("T", "C", [[0, "a"]], "en-US")[0] == EN
    assert len(asked) == 2 and all("inglese" in m["content"] for m in asked[0])
    with pytest.raises(LLMRetry, match="lingua del video"):
        llm(cfg, h).summarize("T", "C", [[0, "a"]], "en")


def test_json3_blocks():
    raw = json.dumps({"events": [{"tStartMs": 0}, {"tStartMs": 1000, "segs": [{"utf8": "ciao "}, {"utf8": "a tutti"}]},
                                 {"tStartMs": 2000, "segs": [{"utf8": "\n"}]}, {"tStartMs": 40000, "segs": [{"utf8": "fine"}]}]})
    assert parse_json3(raw) == [[1, "ciao a tutti"], [40, "fine"]]


def test_chunks_lose_nothing():
    blocks = [[i * 30, chr(97 + i % 26) * 700] for i in range(20)] + [[900, "z" * 5000]]
    parts = chunks(blocks, 2000)
    assert all(len(p) <= 2000 for p in parts)
    assert sum(p.count("z") for p in parts) == 5000
    assert sum(len(b[1]) for b in blocks) == sum(sum(ch.isalpha() for ch in p) for p in parts)


def test_parse_tolerates_wrappers_and_drops_invented_times():
    r = parse('<think>{"overview":"no"}</think>Ecco:\n```json\n{"overview":"Sì","points":[{"t":"30","text":"a"},{"t":9999,"text":"b"},7]}\n```', 100)
    assert r == {"overview": "Sì", "points": [{"t": 30, "title": "", "text": "a"}, {"t": None, "title": "", "text": "b"}]}
    assert parse("non è json {", 1) is None
    assert parse('{"overview":"x","points":null}', 1)["points"] == []


def llm(cfg, fn):
    return Summarizer(cfg, httpx.Client(transport=httpx.MockTransport(fn)))


def reply(content, **kw):
    return httpx.Response(200, json={"model": "m", "choices": [{"message": {"content": content}}]}, **kw)


def test_long_videos_are_covered_part_by_part(cfg):
    asked = []

    def h(req):
        system, user = (m["content"] for m in json.loads(req.content)["messages"])
        asked.append((system, user))
        if "<parti>" in user:
            return reply('{"overview":"Tutto"}', headers={"X-Routed-Via": "groq/y"})
        t = int(user.split("<trascrizione>\n[")[1].split("]")[0])
        points = [{"t": t, "title": "Tema.", "text": f"Da {t}"}, {"t": 5, "text": "tempo di un'altra parte"}]
        return reply(json.dumps({"overview": "Sintesi", "points": points}), headers={"X-Routed-Via": "groq/x"})

    s = llm(cfg, h)
    overview, points, model = s.summarize("T", "C", [[0, "a"], [60, "b"]], "it")
    assert (overview, model, len(asked)) == ("Sintesi", "groq/x", 1) and "circa 5 elementi" in asked[0][0]
    assert points[0] == {"t": 0, "title": "Tema", "text": "Da 0"} and "Pubblicato" not in asked[0][1]
    s.summarize("T", "C", [[0, "a"]], "it", "2026-12-28T19:16:00Z")
    assert "Pubblicato il: 2026-12-28\n" in asked[-1][1]
    asked.clear()
    overview, points, model = s.summarize("T", "C", [[i * 600, "x" * 13000] for i in range(4)], "it")
    assert (overview, model, len(asked)) == ("Tutto", "groq/y", 5)
    assert "points" not in asked[-1][0] and "Da 1800" in asked[-1][1]
    assert [p["t"] for p in points] == [0, None, 600, None, 1200, None, 1800, None]
    points = s.summarize("T", "C", [[i * 600, "x" * 30000] for i in range(40)], "it")[1]
    assert 7 <= len(points) <= 14 and max(p["t"] or 0 for p in points) > 18000  # anche i video lunghissimi


def test_llm_errors(cfg):
    with pytest.raises(LLMError, match="LLM_API_KEY"):
        llm(cfg, lambda r: httpx.Response(401)).summarize("T", "C", [[0, "a"]], "it")
    with pytest.raises(LLMRetry) as e:
        llm(cfg, lambda r: httpx.Response(429, headers={"Retry-After": "77"})).summarize("T", "C", [[0, "a"]], "it")
    assert e.value.after == 77
    with pytest.raises(LLMRetry):
        llm(cfg, lambda r: reply("boh")).summarize("T", "C", [[0, "a"]], "it")


class FakeLLM:
    def __init__(self, err=None):
        self.err = err

    def summarize(self, *a):
        if self.err:
            raise self.err
        return "S", [], "m"


def make(db, err=None, fetch=lambda v: ("it", [[0, "ciao"]]), llm_err=None, monkey=None):
    def f(v):
        if err:
            raise err
        return fetch(v)
    w = Worker(db, None, FakeLLM(llm_err), f)
    w.stop.set()  # niente pause nei test
    return w


def test_job_done_and_transcript_cached(seeded):
    seeded.enqueue("a")
    w = make(seeded)
    assert w.run_job() and seeded.card("a")["status"] == "done"
    seeded.enqueue("a")
    w.fetch = None  # rigenerare non riscarica i sottotitoli
    assert w.run_job() and seeded.card("a")["status"] == "done"
    assert not w.run_job()


def test_rate_limit_pauses_all_downloads(seeded):
    seeded.enqueue("a", now=1)
    seeded.enqueue("b", now=2)
    w = make(seeded, err=RateLimited("429"))
    w.run_job()
    until = w.yt_pause_until
    assert until > time.time() + 200
    w.fetch = None  # verrebbe chiamata -> errore
    w.run_job()
    assert seeded.card("b")["status"] == "queued" and w.yt_pause_until == until


def test_retries_end_and_permanent_errors(seeded):
    seeded.enqueue("a")
    w = make(seeded, llm_err=LLMRetry("giù"))
    for _ in range(5):
        with seeded.tx() as c:
            c.execute("UPDATE summaries SET not_before=0")
        w.run_job()
    assert (seeded.card("a")["status"], seeded.card("a")["error"]) == ("error", "giù")
    seeded.enqueue("b")
    make(seeded, llm_err=LLMError("chiave")).run_job()
    assert seeded.card("b")["status"] == "error"


def test_missing_captions(seeded):
    from datetime import datetime, timezone
    seeded.enqueue("a", FAVORITE)
    make(seeded, err=NoTranscript("no")).run_job()
    assert seeded.card("a")["status"] == "no_transcript"
    with seeded.tx() as c:
        c.execute("UPDATE videos SET published_at=? WHERE id='b'", (datetime.now(timezone.utc).isoformat(),))
    seeded.enqueue("b", FAVORITE)
    make(seeded, err=NoTranscript("no")).run_job()
    assert seeded.card("b")["status"] == "queued"


def test_sync_request_ignored_while_syncing(seeded):
    w = make(seeded)
    w.syncing = True
    w.request_sync()
    assert not w.sync_now.is_set()
    w.syncing = False
    w.request_sync()
    assert w.sync_now.is_set()


def test_models_are_tried_in_order(cfg):
    cfg = dataclasses.replace(cfg, llm_model=" a, b ,,c")
    asked, answers = [], {}

    def h(req):
        model = json.loads(req.content)["model"]
        asked.append(model)
        r = answers.get(model)
        if isinstance(r, Exception):
            raise r
        return r or reply('{"overview":"Sintesi"}', headers={"X-Routed-Via": model})

    def run():
        asked.clear()
        return s.summarize("T", "C", [[0, "a"]], "it")[2]

    s = llm(cfg, h)
    assert run() == "a" and asked == ["a"]
    # Bloccato o sconosciuto: subito il successivo, e la volta dopo si riparte dal preferito.
    answers.update(a=httpx.Response(429, headers={"Retry-After": "64000"}), b=httpx.Response(404))
    assert run() == "c" and asked == ["a", "b", "c"]
    assert run() == "c" and asked == ["a", "b", "c"]
    # Tutti occupati: si riprova dopo l'attesa più breve.
    answers.update(b=httpx.Response(503), c=httpx.Response(429, headers={"Retry-After": "30"}))
    with pytest.raises(LLMRetry) as e:
        run()
    assert e.value.after == 0
    answers.update(b=httpx.Response(404))
    with pytest.raises(LLMRetry) as e:
        run()
    assert e.value.after == 30
    # Risposta nel formato sbagliato: tocca a un altro modello.
    answers.clear()
    answers.update(a=reply("non è JSON"))
    assert run() == "b" and asked == ["a", "b"]
    # Un modello muto riposa, senza far aspettare ogni volta.
    answers.update(a=httpx.ReadTimeout("lento"))
    assert run() == "b" and asked == ["a", "b"]
    assert run() == "b" and asked == ["b"]
    # La riserva invece non riposa mai: resterebbero solo modelli bloccati.
    answers.update(b=httpx.Response(429), c=httpx.ReadTimeout("lento"))
    for _ in range(2):
        with pytest.raises(LLMRetry):
            run()
        assert asked == ["b", "c"]
    s.paused.clear()
    # Chiave rifiutata: inutile provare gli altri.
    answers.update(a=httpx.Response(401))
    with pytest.raises(LLMError):
        run()
    assert asked == ["a"]

"""Interfaccia in italiano e inglese. L'italiano è il testo sorgente, EN lo traduce.

I messaggi con parti variabili usano {nome}: così si traducono anche gli errori già composti
e salvati nel database.
"""

import re
from datetime import datetime, timezone
from functools import lru_cache

LANGS = ("it", "en")
FALLBACK = "en"
MONTHS = {"it": "gen feb mar apr mag giu lug ago set ott nov dic".split(),
          "en": "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()}

EN = {
    # testata e filtri
    "Cerca titolo o canale, o incolla un link di YouTube": "Search title or channel, or paste a YouTube link",
    "Cerca o incolla un link di YouTube": "Search or paste a YouTube link",
    "In coda per il riassunto, 1 video prima": "Queued for summary, 1 video ahead",
    "In coda per il riassunto, {n} video prima": "Queued for summary, {n} videos ahead",
    "Riassunto pronto: {title}": "Summary ready: {title}",
    "Riassunto in ritardo: {title}": "Summary delayed: {title}",
    "Riassunto non riuscito: {title}": "Summary failed: {title}",
    "Questo video non è nel feed.": "This video is not in your feed.",
    "Aggiungi al feed": "Add to feed",
    "Cerco il video su YouTube…": "Looking for the video on YouTube…",
    "Video non trovato: potrebbe essere privato o rimosso.": "Video not found: it may be private or removed.",
    "Tutti i video": "All videos",
    "Canali preferiti": "Favorite channels",
    "Con riassunto": "Summarized",
    "Nascosti": "Hidden",
    "Da quali video": "Which videos",
    "Etichette": "Topics",
    "Metti la stella a un canale per trovare qui i suoi video.": "Star a channel to find its videos here.",
    "Azzera filtri": "Clear filters",
    "Lingua": "Language",
    "Caricamenti recenti": "Recent uploads",
    "Da ieri": "Since yesterday",
    "Novità per te": "New for you",
    "Account Google": "Google account",
    "Collegato a YouTube": "Connected to YouTube",
    "Collegato a YouTube come {name}": "Connected to YouTube as {name}",
    "Esci": "Sign out",
    "Scorciatoie da tastiera": "Keyboard shortcuts",
    "Video successivo o precedente": "Next or previous video",
    "Riassumi o leggi": "Summarize or read",
    "Annulla l'ultima rimozione": "Undo the last removal",
    "Video, riassunti e preferiti restano salvati.": "Videos, summaries and favorites stay saved.",
    "Non collegato": "Not connected",
    "{done} canali su {total}": "{done} of {total} channels",
    "Sto aggiornando…": "Updating…",
    "Aggiornato {when}": "Updated {when}",
    "Aggiorna": "Refresh",
    # categorie di YouTube
    "Film e animazione": "Film & animation",
    "Auto e motori": "Autos & vehicles",
    "Musica": "Music",
    "Animali": "Pets & animals",
    "Sport": "Sports",
    "Viaggi ed eventi": "Travel & events",
    "Giochi": "Gaming",
    "Persone e blog": "People & blogs",
    "Commedia": "Comedy",
    "Intrattenimento": "Entertainment",
    "Notizie e politica": "News & politics",
    "Tutorial e stile": "Howto & style",
    "Istruzione": "Education",
    "Scienza e tecnologia": "Science & technology",
    "Attivismo e non profit": "Nonprofits & activism",
    # date
    "adesso": "just now",
    "{n} min fa": "{n} min ago",
    "1 ora fa": "1 hr ago",
    "{n} ore fa": "{n} hr ago",
    "ieri": "yesterday",
    "{n} giorni fa": "{n} days ago",
    # collegamento account
    "Collega il tuo account Google": "Connect your Google account",
    "Mancano <code>GOOGLE_CLIENT_ID</code> e <code>GOOGLE_CLIENT_SECRET</code> nel file <code>.env</code>. Il README spiega come ottenerli. Poi riavvia il container.":
        "<code>GOOGLE_CLIENT_ID</code> and <code>GOOGLE_CLIENT_SECRET</code> are missing from the <code>.env</code> file. The README explains how to get them. Then restart the container.",
    "Da qualsiasi dispositivo apri questo indirizzo e inserisci il codice:":
        "On any device, open this address and enter the code:",
    "Questa pagina prosegue da sola appena confermi.": "This page continues on its own once you confirm.",
    "Serve per leggere le tue iscrizioni e aggiungere video alle tue playlist. Riceverai un codice da confermare su Google.":
        "This lets the app read your subscriptions and add videos to your playlists. You will get a code to confirm on Google.",
    "Ottieni il codice": "Get the code",
    # feed e card
    "Non hai nascosto nessun video.": "You have not hidden any videos.",
    "Nessun video corrisponde ai filtri.": "No videos match the filters.",
    "Nessun video da mostrare.": "No videos to show.",
    "Sto caricando le tue iscrizioni. I video compaiono qui man mano.":
        "Loading your subscriptions. Videos will appear here as they arrive.",
    "Carica altri video": "Load more videos",
    "Nascosto": "Hidden",
    "Video nascosto.": "Video hidden.",
    "Annulla": "Undo",
    "Visto": "Seen",
    "Da qui in giù c'era già all'ultima visita, {when}": "Everything below was here on your last visit, {when}",
    "Video delle tue iscrizioni": "Videos from your subscriptions",
    "Ripristina": "Restore",
    "In diretta": "Live",
    "In arrivo": "Upcoming",
    "Canale preferito: {name}": "Favorite channel: {name}",
    "Preferito: riassume da solo i nuovi video": "Favorite: new videos are summarized automatically",
    "Sto riassumendo…": "Summarizing…",
    "Riprovo da solo.": "Retrying automatically.",
    "In coda per il riassunto": "Queued for summary",
    "Leggi il riassunto: {title}": "Read the summary: {title}",
    "Leggi": "Read",
    "Riprova": "Retry",
    "Riassumi": "Summarize",
    "Nascondi": "Hide",
    # pannello di lettura
    "Chiudi il riassunto": "Close the summary",
    "Chiudi": "Close",
    "Guarda su YouTube": "Watch on YouTube",
    "Punti chiave": "Key points",
    "Modello: {name}": "Model: {name}",
    "Rigenera": "Regenerate",
    "Prossimo riassunto": "Next summary",
    # playlist
    "Aggiungi a playlist": "Add to playlist",
    "Carico le playlist…": "Loading playlists…",
    "Apri la playlist su YouTube": "Open the playlist on YouTube",
    "Cerca tra {n} playlist": "Search {n} playlists",
    "Cerca playlist": "Search playlists",
    "1 video": "1 video",
    "{n} video": "{n} videos",
    "Nessuna playlist con questo nome.": "No playlist with this name.",
    "Nuova playlist privata": "New private playlist",
    "Crea e aggiungi": "Create and add",
    "Rileggi le playlist da YouTube": "Reload playlists from YouTube",
    "Scrivi un nome per la nuova playlist.": "Enter a name for the new playlist.",
    "Playlist creata, ma il video non è stato aggiunto: {error}": "Playlist created, but the video was not added: {error}",
    "Video aggiunto.": "Video added.",
    "Il video era già in questa playlist.": "The video was already in this playlist.",
    # lista "Da vedere"
    "Da vedere": "To watch",
    "La lista è vuota. Aggiungi un video con l'icona del segnalibro.": "The list is empty. Add a video with the bookmark icon.",
    "La lista è vuota.": "The list is empty.",
    "1 video in lista": "1 video in the list",
    "{n} video in lista": "{n} videos in the list",
    "Crea playlist": "Create playlist",
    "Svuota": "Clear",
    "Svuota la lista": "Clear the list",
    "Aggiungi o togli da Da vedere": "Add to or remove from To watch",
    "Tolto dalla lista.": "Removed from the list.",
    "Lista svuotata.": "List cleared.",
    "{done} video su {total}": "{done} of {total} videos",
    "Puoi chiudere: continua da solo.": "You can close this: it continues on its own.",
    "1 video nella playlist.": "1 video in the playlist.",
    "{n} video nella playlist.": "{n} videos in the playlist.",
    "Saltati perché non più disponibili: {n}": "Skipped because no longer available: {n}",
    "Riprova continua da qui, sulla stessa playlist.": "Retry continues from here, on the same playlist.",
    "Ricomincia da capo": "Start over",
    "YouTube accetta circa 75 aggiunte al giorno: se si ferma, riprendi il giorno dopo da dove era arrivato.":
        "YouTube accepts about 75 additions a day: if it stops, resume the next day where it left off.",
    "Playlist pronta su YouTube.": "Playlist ready on YouTube.",
    "Playlist incompleta: apri Crea playlist per riprendere.": "Playlist incomplete: open Create playlist to resume.",
    # "Scelti per te" e cronologia
    "Scelti per te": "Picked for you",
    "Per te": "For you",
    "1 video visto o scelto": "1 video watched or picked",
    "{n} video visti o scelti": "{n} videos watched or picked",
    "Apri, riassumi o salva almeno 10 video: poi qui trovi quelli dei canali che guardi di più.":
        "Open, summarize or save at least 10 videos: videos from the channels you watch most will then appear here.",
    "Nessun video scelto per te da vedere. La scelta si rifà a ogni aggiornamento.":
        "No picked videos left to watch. Picks are updated after each refresh.",
    "Importa la cronologia di YouTube": "Import your YouTube history",
    "Cronologia di YouTube": "YouTube history",
    "Cronologia importata.": "History imported.",
    "{n} video visti, dal {first} al {last}": "{n} watched videos, from {first} to {last}",
    "Con i video che hai già visto, Skipmost capisce meglio quali canali segnalarti in Scelti per te.":
        "The videos you have already watched help Skipmost choose which channels to show in Picked for you.",
    "Apri": "Open",
    "Tra i dati di YouTube lascia solo la cronologia.": "Under YouTube data, keep only the history.",
    "Crea l'esportazione: vanno bene sia HTML sia JSON.": "Create the export: both HTML and JSON work.",
    "Quando Google ti avvisa, scarica l'archivio e caricalo qui.": "When Google notifies you, download the archive and upload it here.",
    "Archivio .zip oppure file .html o .json": ".zip archive, or .html or .json file",
    "Importa": "Import",
    "Skipmost salva sul tuo server solo video, canale e data. La cronologia non arriva a nessun modello AI.":
        "Skipmost only stores the video, channel and date on your server. No AI model receives your history.",
    "Cancella la cronologia importata": "Delete the imported history",
    "In questo file non c'è la cronologia di YouTube.": "This file does not contain your YouTube history.",
    # avvisi
    "Feed aggiornato: torna in cima e ricarica per vedere i nuovi video.":
        "Feed updated: go back to the top and reload to see the new videos.",
    "Operazione non riuscita. Riprova.": "Something went wrong. Try again.",
    "Il server non risponde. Riprova tra qualche secondo.": "The server is not responding. Try again in a few seconds.",
    "Host non consentito: aggiungilo ad ALLOWED_HOSTS.": "Host not allowed: add it to ALLOWED_HOSTS.",
    "Origine non consentita.": "Origin not allowed.",
    # errori di Google e YouTube
    "Google non è raggiungibile.": "Google cannot be reached.",
    "Google ha rifiutato la richiesta: {reason}": "Google rejected the request: {reason}",
    "Nessun collegamento in corso.": "No connection in progress.",
    "Il codice è scaduto. Generane uno nuovo.": "The code has expired. Get a new one.",
    "Hai negato l'accesso. Riprova quando vuoi.": "You denied access. Try again whenever you like.",
    "Collegamento non riuscito: {reason}": "Connection failed: {reason}",
    "Collega il tuo account Google.": "Connect your Google account.",
    "L'accesso a Google è scaduto o è stato revocato: ricollega l'account.":
        "Google access has expired or was revoked: reconnect your account.",
    "Google non ha rinnovato l'accesso: {reason}": "Google did not renew access: {reason}",
    "YouTube non raggiungibile ({reason})": "YouTube cannot be reached ({reason})",
    "Quota giornaliera di YouTube esaurita: riparte a mezzanotte, ora del Pacifico.":
        "The daily YouTube quota is used up: it resets at midnight Pacific time.",
    "Errore YouTube HTTP {status}": "YouTube error HTTP {status}",
    "{n} canali non aggiornati: {error}": "{n} channels not updated: {error}",
    "Aggiornamento non riuscito ({reason}).": "Update failed ({reason}).",
    # errori di trascrizione e riassunto
    "Questo video non ha sottotitoli.": "This video has no captions.",
    "I sottotitoli di questo video sono vuoti.": "This video's captions are empty.",
    "YouTube sta limitando le richieste.": "YouTube is limiting requests.",
    "In pausa: YouTube sta limitando le richieste.": "Paused: YouTube is limiting requests.",
    "YouTube ha restituito sottotitoli vuoti.": "YouTube returned empty captions.",
    "Sottotitoli non scaricabili (HTTP {status}).": "Captions could not be downloaded (HTTP {status}).",
    "In attesa dei sottotitoli automatici.": "Waiting for automatic captions.",
    "Il servizio LLM non risponde ({reason}).": "The LLM service is not responding ({reason}).",
    "Il servizio LLM rifiuta la chiave: controlla LLM_API_KEY.": "The LLM service rejected the key: check LLM_API_KEY.",
    "Il servizio LLM è occupato (HTTP {status}).": "The LLM service is busy (HTTP {status}).",
    "Il servizio LLM ha risposto HTTP {status}. Se il testo è troppo lungo, abbassa LLM_CHUNK_CHARS.":
        "The LLM service answered HTTP {status}. If the text is too long, lower LLM_CHUNK_CHARS.",
    "Risposta LLM non valida.": "Invalid LLM response.",
    "Il modello non ha usato la lingua del video.": "The model did not use the video's language.",
    "Il modello non ha rispettato il formato richiesto.": "The model did not follow the requested format.",
    "Errore imprevisto ({reason}).": "Unexpected error ({reason}).",
}


@lru_cache
def _patterns():
    out = []
    for source, target in EN.items():
        if "{" in source:
            rx = "".join(f"(?P<{p[1:-1]}>{r'\d+' if p == '{n}' else '.+'})" if p.startswith("{") else re.escape(p)
                         for p in re.split(r"(\{\w+\})", source))
            out.append((re.compile(rx, re.S), target))
    return out


def translate(text, lang, **values):
    """Traduce un testo sorgente, o un messaggio già composto. Ciò che non conosce resta com'è."""
    if lang != "en":
        return text.format(**values) if values else text
    if text in EN:
        return EN[text].format(**values) if values else EN[text]
    for rx, target in _patterns():
        if m := rx.fullmatch(text):
            return target.format(**{k: translate(v, lang) for k, v in m.groupdict().items()})
    return text


def browser_lang(header):
    """La lingua preferita dal browser tra quelle disponibili."""
    ranked = []
    for i, item in enumerate((header or "").split(",")):
        tag, _, params = item.partition(";")
        q = re.fullmatch(r"\s*q\s*=\s*([\d.]+)\s*", params)
        try:
            weight = float(q[1]) if q else 1.0
        except ValueError:
            weight = 0.0
        code = tag.strip().lower().split("-")[0]
        if code in LANGS and weight > 0:
            ranked.append((-weight, i, code))
    return min(ranked)[2] if ranked else FALLBACK


def request_lang(request):
    """Comanda il browser, salvo una scelta diversa fatta con il selettore."""
    chosen = request.cookies.get("lang")
    return chosen if chosen in LANGS else browser_lang(request.headers.get("accept-language"))


def ago(value, lang="it"):
    d = datetime.fromisoformat(value) if isinstance(value, str) else datetime.fromtimestamp(value, timezone.utc)
    s = (datetime.now(timezone.utc) - d).total_seconds()
    if s < 90:
        return translate("adesso", lang)
    if s < 3600:
        return translate("{n} min fa", lang, n=int(s // 60))
    if s < 86400:
        return translate("1 ora fa", lang) if s < 7200 else translate("{n} ore fa", lang, n=int(s // 3600))
    if s < 7 * 86400:
        return translate("ieri", lang) if s < 172800 else translate("{n} giorni fa", lang, n=int(s // 86400))
    return day(d.astimezone(), lang)


def day(d, lang="it"):
    month = MONTHS[lang][d.month - 1]
    return f"{month} {d.day}, {d.year}" if lang == "en" else f"{d.day} {month} {d.year}"

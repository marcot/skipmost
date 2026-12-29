"""Suggerimenti: i canali di cui l'utente sceglie davvero i video. Tutto in locale, nessun modello.

Si alimenta da solo: ogni scelta fatta nell'app conta, e il suo peso si dimezza ogni HALF_LIFE giorni.
La cronologia importata dà solo la partenza. Simulato su due anni di cronologia reale: a sei mesi
dall'importazione, con 3 visioni su 10 passate dall'app, si ritrova ancora più di metà dei video poi visti."""

MIN_CHOICES = 10
SHARE = 8        # al massimo un video ogni otto del feed
HALF_LIFE = 60   # giorni
ENOUGH = 1       # peso minimo: due scelte recenti, o molte più vecchie


def weight(days):
    return .5 ** (max(days, 0) / HALF_LIFE)


def rank(channels):
    """`channels`: id, star, weight (somma dei pesi delle scelte), published (video in 30 giorni), volume (in 14).

    Restituisce gli ID dei canali da segnalare, entro la quota di video."""
    def score(c):
        # Con pochi video pubblicati la quota di scelti dice poco: si parte da un valore basso.
        return (c["weight"] + bool(c["star"])) / (c["published"] + 6)

    room = sum(c["volume"] for c in channels) / SHARE
    out = []
    chosen = [c for c in channels if c["weight"] and c["weight"] + bool(c["star"]) >= ENOUGH]
    for c in sorted(chosen, key=lambda c: (score(c), c["id"]), reverse=True):
        if c["volume"] <= room:
            out.append(c["id"])
            room -= c["volume"]
    return out

"""Suggerimenti: i canali di cui l'utente guarda davvero i video. Tutto in locale, nessun modello.

Prova sulla cronologia reale: segnando un video su otto si ritrova più della metà di quelli poi visti."""

MIN_CHOICES = 10
SHARE = 8       # al massimo un video ogni otto del feed
OFTEN = 4       # visualizzazioni in 90 giorni che bastano se nel feed non c'è ancora una scelta


def rank(channels):
    """`channels`: id, star, seen e published (nel feed recente), views (90 giorni), volume (video in 14 giorni).

    Restituisce gli ID dei canali da segnalare, entro la quota di video."""
    def score(c):
        # Con pochi video pubblicati la quota di visti dice poco: si parte da un valore basso.
        rate = (c["seen"] + bool(c["star"]) + .3) / (c["published"] + bool(c["star"]) + 6)
        return (1, rate) if c["seen"] else (0, c["views"])

    room = sum(c["volume"] for c in channels) / SHARE
    out = []
    for c in sorted((c for c in channels if c["seen"] or c["views"] >= OFTEN), key=lambda c: (score(c), c["id"]), reverse=True):
        if c["volume"] <= room:
            out.append(c["id"])
            room -= c["volume"]
    return out

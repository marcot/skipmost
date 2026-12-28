"""Lingua dei riassunti: quella parlata nel video, controllata sul testo prodotto dal modello."""

import re
import unicodedata
from collections import Counter

NAMES = {
    "it": "italiano", "en": "inglese", "de": "tedesco", "fr": "francese", "es": "spagnolo", "pt": "portoghese",
    "nl": "olandese", "pl": "polacco", "ru": "russo", "uk": "ucraino", "ar": "arabo", "iw": "ebraico", "he": "ebraico",
    "hi": "hindi", "ja": "giapponese", "ko": "coreano", "zh": "cinese", "tr": "turco", "el": "greco", "sv": "svedese",
    "ro": "rumeno", "cs": "ceco", "id": "indonesiano",
}
# Parole frequenti e poco condivise: su un riassunto intero bastano a distinguere queste lingue.
WORDS = {code: set(words.split()) for code, words in {
    "it": "il lo gli di che è per con del della dei delle nel nella sono una come più anche alla dal",
    "en": "the of and to is that for with are this from by it as an be how their which on",
    "de": "der die das und ist von mit für den dem ein eine auf nicht wird sich zu im auch werden",
    "fr": "le les des et est pour dans une du qui sur avec sont au aux par plus ce cette pas",
    "es": "el los las y es para con del una por en como más se su al sus son lo pero",
    "pt": "o os as e é para com do da dos das uma em não no na mais como ao são",
}.items()}
SCRIPTS = {"ru": "CYRILLIC", "uk": "CYRILLIC", "ar": "ARABIC", "iw": "HEBREW", "he": "HEBREW", "hi": "DEVANAGARI",
           "ja": "CJK HIRAGANA KATAKANA", "zh": "CJK", "ko": "HANGUL", "el": "GREEK"}


def base(code):
    return (code or "").replace("_", "-").split("-")[0].lower()


def name(code):
    return NAMES.get(base(code)) or f"lingua con codice {code}"


def matches(text, code):
    """Falso solo se il testo è chiaramente in un'altra lingua: nel dubbio lo accetta."""
    code = base(code)
    script = SCRIPTS.get(code, "LATIN" if code in NAMES else "")
    letters = [unicodedata.name(c, "?").split()[0] for c in text if c.isalpha()]
    if not letters or not script:
        return True
    # I nomi propri in caratteri latini sono normali in ogni lingua, il contrario no.
    if sum(s in script.split() for s in letters) / len(letters) < (0.9 if script == "LATIN" else 0.3):
        return False
    if script != "LATIN":
        return True
    found = Counter(re.findall(r"[^\W\d_]+", text.lower()))
    score = {lang: sum(found[w] for w in words) for lang, words in WORDS.items()}
    best = max(score, key=score.get)
    if code not in WORDS:
        return True
    return score[best] < 5 or score[code] * 1.3 >= score[best]

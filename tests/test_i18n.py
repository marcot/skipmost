import ast
import re
from pathlib import Path

from app.i18n import EN, ago, browser_lang, translate
from app.main import CATEGORIES, LIBRARY
from tests.test_web import web  # noqa: F401

APP = Path(__file__).parent.parent / "app"


def test_browser_language():
    assert browser_lang("it-IT,it;q=0.9,en;q=0.8") == "it"
    assert browser_lang("en;q=0.5, it;q=0.9") == "it"
    assert browser_lang("fr-FR,fr;q=0.9,it;q=0.4") == "it"
    for other in ("de-DE,de", "", None, "it;q=0", "it;q=1.2.3"):
        assert browser_lang(other) == "en"


def test_switch_overrides_browser_until_undone(web):  # noqa: F811
    assert '<html lang="it">' in web.get("/").text
    r = web.post("/lang", data={"lang": "en"})
    assert r.headers["hx-refresh"] == "true"
    html = web.get("/").text
    assert '<html lang="en">' in html and "Recent uploads" in html and "Caricamenti" not in html
    web.post("/lang", data={"lang": "it"})
    assert "lang" not in web.cookies
    assert '<html lang="en">' in web.get("/", headers={"Accept-Language": "en-US"}).text


def test_every_template_string_is_translated():
    used = set(CATEGORIES.values()) | {name for _, name in LIBRARY}
    for f in (APP / "templates").glob("*.html"):
        for a, b in re.findall(r"""\b_\((?:"((?:[^"\\]|\\.)*)"|'([^']*)')""", f.read_text()):
            used.add(a or b)
    assert len(used) > 60 and not used - EN.keys()
    for source, target in EN.items():
        assert set(re.findall(r"\{\w+\}", source)) == set(re.findall(r"\{\w+\}", target))


def test_every_raised_message_is_translated():
    seen = 0
    for name in ("google_auth", "youtube", "transcript", "summarizer", "history"):
        for node in ast.walk(ast.parse((APP / f"{name}.py").read_text())):
            if not (isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call) and node.exc.args):
                continue
            arg = node.exc.args[0]
            if isinstance(arg, ast.BoolOp):
                arg = arg.values[-1]
            if isinstance(arg, ast.JoinedStr):
                text = "".join(p.value if isinstance(p, ast.Constant) else "42" for p in arg.values)
            elif isinstance(arg, ast.Constant):
                text = arg.value
            else:
                continue
            seen += 1
            assert translate(text, "en") != text, text
    assert seen > 15


def test_saved_errors_and_dates():
    assert translate("3 canali non aggiornati: Errore YouTube HTTP 500", "en") == \
        "3 channels not updated: YouTube error HTTP 500"
    assert translate("Backend {odd} error", "en") == "Backend {odd} error"
    assert ago("2020-01-05T12:00:00Z", "en") == "Jan 5, 2020"

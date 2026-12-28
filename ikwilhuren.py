"""ikwilhuren.nu (MVGM): nieuwe huurwoningen in de gekozen plaatsen.

De homepage toont vrijwel alles wat "Te huur" is in een keer (gemeten: 265 van ~282, 42 KB),
dus die halen we elke minuut op. Een paar woningen ontbreken daar; die vinden we via de
gewone lijst. Samen 3 verzoeken per minuut:
- de homepage;
- lijstpagina 1, 2 of 3 om de beurt;
- 1 diepere lijstpagina: 2 van de 3 keer uit "Te huur" (~40 minuten per ronde), 1 van de 3
  keer uit gereserveerd/verhuurd (~3 uur), om te zien wat later weer vrijkomt.
Weigert de site (HTTP 403/429), dan een kwartier alleen de homepage.
Live data: Cloudflare cachet deze pagina niet (cf-cache-status: DYNAMIC, no-store).
"""
import gzip
import html
import re
import time
import urllib.error
import urllib.request

SITE = "https://ikwilhuren.nu"
LIST_URL = SITE + "/aanbod/"  # standaardvolgorde = nieuwste eerst (het label "aanbodDESC" doet het omgekeerde)
SWEEP_START = 4         # na de pagina's die al vaak bekeken worden
HOME_MIN = 50           # minder woningen op de homepage = layout gewijzigd
PAUSE = 15              # controles zonder extra pagina's na een weigering
STATE = {"n": 0, "sweep": SWEEP_START, "rest": None, "start_rest": None, "last": 85, "pause": 0, "error": None}  # alleen in geheugen


class Refused(RuntimeError):
    """De site weigert het verzoek (HTTP 403/429)."""


_CARD = re.compile(r'<div class="card card-woning')
_POSTCODE = re.compile(r"^\d{4}\s?[A-Z]{2}\s+(.+)$")


def _get(url, tries=3):
    for attempt in range(1, tries + 1):
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (compatible; huur-alert/1.0)",
            "Accept": "text/html", "Accept-Encoding": "gzip"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                body = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                return body.decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code in (403, 429):  # de site weigert: niet doordrukken, volgende minuut weer
                raise Refused(f"ikwilhuren.nu weigert het verzoek (HTTP {e.code})")
            err = f"HTTP {e.code}"
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
        print(time.strftime("%H:%M:%S"), f"ikwilhuren poging {attempt} mislukt: {err}", flush=True)
        time.sleep(3 * attempt)
    raise RuntimeError(f"ikwilhuren.nu niet bereikbaar ({err})")


def _text(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def parse(page):
    """Woningkaarten op een overzichtspagina, in volgorde."""
    cards = []
    starts = [m.start() for m in _CARD.finditer(page)] + [len(page)]
    for a, b in zip(starts, starts[1:]):
        c = page[a:b]
        link = re.search(r'class="stretched-link"\s+href="(/object/[^"]+)"[^>]*>(.*?)</a>', c, re.S)
        if not link:
            continue
        after = c[link.end():]
        place = re.search(r"<span>([^<]+)</span>", after)
        place = _text(place.group(1)) if place else ""
        m = _POSTCODE.match(place)
        price = re.search(r'<span class="fw-bold">(.*?)</span>', c, re.S)
        status = re.search(r'status-dot[^>]*></span>(.*?)</span>', c, re.S)
        avail = re.search(r'fa-calendar[^>]*></i></span>(.*?)</span>', c, re.S)
        size = re.search(r"(\d+)\s*m<sup>2</sup>", c)
        rooms = re.search(r"(\d+)\s*slaapkamers?", c)
        cards.append({
            "url": SITE + link.group(1),
            "title": _text(link.group(2)),
            "place": place,
            "city": (m.group(1) if m else place).strip(),
            "price": _text(price.group(1)).replace("/mnd", "per maand") if price else "",
            "status": _text(status.group(1)) if status else "",
            "details": ", ".join(x for x in (
                place,
                size and f"{size.group(1)} m² woonoppervlak",
                rooms and f"{rooms.group(1)} slaapkamer(s)",
                avail and _text(avail.group(1))) if x),
        })
    return cards


def _page(page, tries=3):
    body = _get(LIST_URL + (f"?page={page}" if page > 1 else ""), tries)
    total = re.search(r"([\d.]+)</span>\s*huurwoningen gevonden", str(body))
    if total:
        STATE["last"] = max(1, -(-int(total.group(1).replace(".", "")) // 10))
    got = parse(body)
    if not got:
        raise RuntimeError(f"ikwilhuren gaf 0 woningen op pagina {page} (layout gewijzigd?)")
    if not any(_POSTCODE.match(c["place"]) for c in got):
        raise RuntimeError("ikwilhuren: geen plaatsnamen meer te lezen (layout gewijzigd?)")
    return [{**c, "page": page} for c in got]


def _home():
    got = parse(_get(SITE + "/"))
    if len(got) < HOME_MIN or not any(_POSTCODE.match(c["place"]) for c in got):
        raise RuntimeError(f"ikwilhuren: maar {len(got)} leesbare woningen op de homepage (layout gewijzigd?)")
    return [{**c, "page": 0} for c in got]


def _deep(n):
    """Een diepere lijstpagina; schuift de rondes door."""
    if n % 3 == 2 and STATE["rest"]:
        page = STATE["rest"]
        got = _page(page, tries=1)
        STATE["rest"] = page + 1 if page < STATE["last"] else STATE["start_rest"]
        return got
    page = STATE["sweep"]
    got = _page(page, tries=1)
    if any(c["status"] == "Te huur" for c in got) and page < STATE["last"]:
        STATE["sweep"] = page + 1
    else:  # voorbij het "Te huur"-aanbod
        STATE["sweep"], STATE["start_rest"] = SWEEP_START, page
        STATE["rest"] = STATE["rest"] or page
        print(time.strftime("%H:%M:%S"), f"ikwilhuren: ronde te huur klaar (t/m pagina {page})", flush=True)
    return got


def fetch_newest():
    """Homepage plus twee lijstpagina's. Mislukt een deel, dan melden we wat wel lukte en staat
    de fout in STATE["error"]; mislukt alles, dan een exception."""
    n, STATE["n"], STATE["error"] = STATE["n"], STATE["n"] + 1, None
    steps = [_home]
    if n < STATE["pause"]:
        STATE["error"] = "ikwilhuren.nu weigerde verzoeken; tijdelijk alleen de homepage"
    else:
        steps += [lambda: _page(1 + n % 3, tries=1), lambda: _deep(n)]
    cards = []
    for i, step in enumerate(steps):
        if i:
            time.sleep(1)
        try:
            cards += step()
        except Exception as e:
            STATE["error"] = str(e)
            print(time.strftime("%H:%M:%S"), f"WARN ikwilhuren: {e}", flush=True)
            if isinstance(e, Refused):
                STATE["pause"] = n + 1 + PAUSE
                break
    if not cards:
        raise RuntimeError(STATE["error"])
    return cards


def fetch_all(delay=0.5):
    """Hele aanbod (alle pagina's); alleen voor het eenmalig vullen van de state."""
    cards, urls, page = [], set(), 1
    while page < 500:
        got = [c for c in parse(_get(LIST_URL + f"?page={page}")) if c["url"] not in urls]
        if not got:  # voorbij de laatste pagina (leeg of herhaling)
            break
        cards += got
        urls.update(c["url"] for c in got)
        page += 1
        time.sleep(delay)
    return cards

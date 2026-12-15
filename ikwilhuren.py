"""ikwilhuren.nu (MVGM): nieuwe huurwoningen in de gekozen plaatsen.

De site heeft geen bruikbaar plaatsfilter via GET (het zoekformulier werkt met een
straal rond een punt en een sessie), maar standaard staat het nieuwste aanbod
bovenaan. Elke minuut halen we dus pagina 1 van het landelijke aanbod (10 woningen,
~11 KB gzip), en filteren zelf op plaats. Staat er op een pagina niets wat we deze
run al eerder zagen, dan zijn er >10 nieuwe tegelijk en bladeren we door.
Live data: Cloudflare cachet deze pagina niet (cf-cache-status: DYNAMIC, no-store).
"""
import gzip
import html
import re
import time
import urllib.request

SITE = "https://ikwilhuren.nu"
LIST_URL = SITE + "/aanbod/"  # standaardvolgorde = nieuwste eerst (het label "aanbodDESC" doet het omgekeerde)
MAX_PAGES = 5           # per controle doorbladeren als alles op een pagina nieuw is
START_PAGES = 3         # bij de start van een run (nog niets "eerder gezien")
TOP = set()             # alle URL's die deze run in de nieuwste-lijst stonden (geheugen)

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
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
        print(time.strftime("%H:%M:%S"), f"ikwilhuren poging {attempt} mislukt: {err}", flush=True)
        time.sleep(3 * attempt)
    raise RuntimeError("ikwilhuren.nu niet bereikbaar")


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


def fetch_newest():
    """Nieuwste woningen (landelijk), genoeg pagina's om alles sinds de vorige controle te zien."""
    cards, limit = [], (MAX_PAGES if TOP else START_PAGES)
    for page in range(1, limit + 1):
        got = parse(_get(LIST_URL + (f"?page={page}" if page > 1 else "")))
        if not got:
            if page == 1:
                raise RuntimeError("ikwilhuren gaf 0 woningen (layout gewijzigd?)")
            break
        if page == 1 and not any(_POSTCODE.match(c["place"]) for c in got):
            raise RuntimeError("ikwilhuren: geen plaatsnamen meer te lezen (layout gewijzigd?)")
        cards += got
        known = any(c["url"] in TOP for c in got)
        if TOP and known:
            break
    TOP.update(c["url"] for c in cards)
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

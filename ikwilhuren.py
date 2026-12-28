"""ikwilhuren.nu (MVGM): nieuwe huurwoningen in de gekozen plaatsen.

De site heeft geen bruikbaar plaatsfilter via GET, dus we lezen het landelijke aanbod
(eerst alles wat "Te huur" is, grofweg nieuwste eerst) en filteren zelf op plaats.
Nieuwe woningen komen NIET altijd op pagina 1: in december 2026 stond bijna 1 op de 3
alleen op pagina 2 of 3. Daarom elke minuut 5 verzoeken (~11 KB per stuk):
- pagina 1, en pagina 2 of 3 om en om: de nieuwste 30 dus binnen 2 minuten;
- 2 pagina's uit de rest van het "Te huur"-aanbod (~10 minuten per ronde);
- 1 pagina uit gereserveerd/verhuurd (~1 uur per ronde), om te zien wat weer vrijkomt.
Weigert de site (HTTP 403/429), dan een kwartier alleen pagina 1.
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
PAUSE = 15              # controles zonder extra pagina's na een weigering
STATE = {"n": 0, "sweep": SWEEP_START, "rest": None, "last": 85, "pause": 0, "error": None}  # alleen in geheugen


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


def fetch_newest():
    """Pagina 1 (een fout daar = controle mislukt) plus extra pagina's. Een fout op een extra
    pagina komt in STATE["error"], zodat de woningen van pagina 1 gewoon gemeld worden."""
    n, STATE["n"], STATE["error"] = STATE["n"], STATE["n"] + 1, None
    cards = _page(1)
    if n < STATE["pause"]:
        STATE["error"] = "ikwilhuren.nu weigerde extra pagina's; tijdelijk alleen pagina 1"
        return cards

    def extra(page):
        time.sleep(1)
        got = _page(page, tries=1)
        cards.extend(got)
        return got

    try:
        for page in ((2, 3) if n == 0 else (2 + n % 2,)):
            extra(page)
        for _ in range(2):
            page = STATE["sweep"]
            if any(c["status"] == "Te huur" for c in extra(page)) and page < STATE["last"]:
                STATE["sweep"] += 1
            else:  # voorbij het "Te huur"-aanbod
                print(time.strftime("%H:%M:%S"), f"ikwilhuren: ronde te huur klaar (t/m pagina {page})", flush=True)
                STATE["sweep"] = SWEEP_START
                STATE["rest"] = STATE["rest"] or page
                STATE["start_rest"] = page
        if STATE["rest"]:
            extra(STATE["rest"])
            STATE["rest"] += 1
            if STATE["rest"] > STATE["last"]:
                print(time.strftime("%H:%M:%S"), f"ikwilhuren: ronde overig klaar (t/m pagina {STATE['last']})", flush=True)
                STATE["rest"] = STATE["start_rest"]
    except Exception as e:
        if isinstance(e, Refused):
            STATE["pause"] = n + 1 + PAUSE
        STATE["error"] = str(e)
        print(time.strftime("%H:%M:%S"), f"WARN ikwilhuren extra pagina: {e}", flush=True)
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
